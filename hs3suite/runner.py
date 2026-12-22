from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
from typing import Any

from .backends import backend_name as resolve_backend_name
from .backends import build_backend
from .manifest import load_json, verify_hashes
from .validation import manifest_errors, validate_suite


@dataclass
class CheckResult:
    test_id: str
    check_id: str
    status: str
    message: str = ""


def compare_vectors(actual: list[float], expected: list[float], tolerance: dict[str, float]) -> None:
    if len(actual) != len(expected):
        raise AssertionError(f"length mismatch: {len(actual)} != {len(expected)}")
    rtol = float(tolerance["rtol"])
    atol = float(tolerance["atol"])
    for index, (got, want) in enumerate(zip(actual, expected, strict=True)):
        allowed = atol + rtol * abs(want)
        delta = abs(got - want)
        # NaN compares false to everything and an infinite expectation allows everything,
        # so a non-finite value on either side is a failure in its own right.
        if not (math.isfinite(got) and math.isfinite(want) and delta <= allowed):
            raise AssertionError(
                f"point {index}: got {got:.17g}, expected {want:.17g}, "
                f"delta {delta:.3g} > {allowed:.3g}"
            )


def check_structure(actual: dict[str, list[str]], target: dict[str, list[str]]) -> None:
    """Every name the check lists must be among the objects the backend imported.

    A subset test, not equality: a backend is free to create helper objects of its own.
    """
    for key in ("pdfs", "functions", "data"):
        missing = sorted(set(target.get(key, [])) - set(actual.get(key, [])))
        if missing:
            raise AssertionError(f"missing {key}: {missing}")


def apply_parameter_point(backend: Any, workspace: Any, name: str, hs3_path: Path) -> None:
    """Have the backend load the named parameter point of the HS3 file.

    A check with a "parameter_point" starts from that point instead of the backend's state
    after import. A backend that cannot load parameter points must not run such a check as
    if the key were absent, so the check fails.
    """
    apply = getattr(backend, "apply_parameter_point", None)
    if apply is None:
        raise AssertionError(
            f"the backend does not implement apply_parameter_point, needed for parameter_point {name!r}"
        )
    apply(workspace, name, hs3_path)


def run_suite(
    root: Path,
    backend_spec: str | None = None,
    selected: set[str] | None = None,
    backend: Any = None,
) -> list[CheckResult]:
    if backend is None:
        backend = build_backend(backend_spec)
    backend_name = resolve_backend_name(backend, backend_spec)
    # An unreadable or schema-invalid manifest leaves nothing to iterate over, so it is
    # reported on its own before anything else looks inside it.
    try:
        manifest = load_json(root / "manifest.json")
    except (OSError, ValueError) as exc:
        return [CheckResult("<suite>", "schema_validation", "failed", f"manifest.json: {exc}")]
    results = [
        CheckResult("<suite>", "schema_validation", "failed", error)
        for error in manifest_errors(manifest)
    ]
    if results:
        return results

    # Only what is run is validated: a selection must not need the rest of the suite on disk.
    chosen = [f for f in manifest["fixtures"] if not selected or f["test_id"] in selected]
    for error in validate_suite(root, selected):
        results.append(CheckResult("<suite>", "schema_validation", "failed", error))
    for error in verify_hashes(root, {"fixtures": chosen}):
        results.append(CheckResult("<suite>", "hash_validation", "failed", error))
    known = {fixture["test_id"] for fixture in manifest["fixtures"]}
    for test_id in sorted((selected or set()) - known):
        results.append(
            CheckResult("<suite>", "selection", "failed", f"no fixture with test_id {test_id!r}")
        )
    if any(result.status == "failed" for result in results):
        return results

    for fixture in manifest["fixtures"]:
        test_id = fixture["test_id"]
        if selected and test_id not in selected:
            continue
        expected = load_json(root / fixture["path"] / "expected.json")
        backend_expectation = fixture.get("backend_expectations", {}).get(backend_name, {})
        is_xfail = bool(backend_expectation.get("xfail", False))
        reason = backend_expectation.get("reason", "expected backend failure")

        try:
            fixture_results = _run_fixture(root, backend, fixture, expected)
        except Exception as exc:
            status = "xfail" if is_xfail else "failed"
            results.append(CheckResult(test_id, "<fixture>", status, f"{reason}: {exc}" if is_xfail else str(exc)))
            continue

        if is_xfail:
            failures = [result for result in fixture_results if result.status == "failed"]
            if failures:
                results.append(CheckResult(test_id, "<fixture>", "xfail", f"{reason}: {failures[0].message}"))
            else:
                results.append(CheckResult(test_id, "<fixture>", "failed", f"XPASS: {reason}"))
        else:
            results.extend(fixture_results)

    return results


def _run_fixture(root: Path, backend, fixture: dict[str, Any], expected: dict[str, Any]) -> list[CheckResult]:
    test_id = fixture["test_id"]
    hs3_path = root / fixture["path"] / "hs3.json"
    workspace = None
    # The parameter point that a check loaded into the workspace, if any.
    loaded_point: str | None = None
    results: list[CheckResult] = []

    for check in expected["checks"]:
        check_id = check["id"]
        kind = check["kind"]
        try:
            if kind == "static_integrity":
                load_json(hs3_path)
            else:
                if workspace is None:
                    workspace = backend.load_workspace(hs3_path)
                wanted_point = check.get("parameter_point")
                if kind != "structure_import" and wanted_point != loaded_point:
                    # A parameter point need not list every parameter, so it cannot be undone
                    # by loading another one: start from a fresh import.
                    if loaded_point is not None:
                        loaded_point = None
                        workspace = backend.load_workspace(hs3_path)
                    if wanted_point is not None:
                        apply_parameter_point(backend, workspace, wanted_point, hs3_path)
                        loaded_point = wanted_point
                if kind == "structure_import":
                    check_structure(backend.structure(workspace), check.get("target", {}))
                elif kind == "twice_delta_nll_scan":
                    actual = backend.run_twice_delta_nll_scan(workspace, check, hs3_path)
                    compare_vectors(actual, check["expected"], check["tolerance"])
                elif kind == "pdf_scan":
                    actual = backend.run_pdf_scan(workspace, check, hs3_path)
                    compare_vectors(actual, check["expected"], check["tolerance"])
                elif kind == "function_scan":
                    actual = backend.run_function_scan(workspace, check, hs3_path)
                    compare_vectors(actual, check["expected"], check["tolerance"])
                else:
                    raise AssertionError(f"unsupported check kind {kind!r}")
        except Exception as exc:
            results.append(CheckResult(test_id, check_id, "failed", str(exc)))
        else:
            results.append(CheckResult(test_id, check_id, "passed"))
    return results


def summarize(results: list[CheckResult]) -> dict[str, int]:
    summary = {"passed": 0, "failed": 0, "xfail": 0}
    for result in results:
        summary[result.status] = summary.get(result.status, 0) + 1
    return summary
