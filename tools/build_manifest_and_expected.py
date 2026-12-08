from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

CODE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE_ROOT))

from hs3suite.backends import (  # noqa: E402
    DEFAULT_CLASS,
    DEFAULT_MODULE,
    ENV_VAR,
    backend_name,
    build_backend,
)
from hs3suite.manifest import (  # noqa: E402
    canonical_sha256,
    extract_features,
    load_json,
    raw_sha256,
    write_json,
)
from hs3suite.runner import apply_parameter_point  # noqa: E402
from hs3suite.specs import FIXTURES as LEGACY_FIXTURES  # noqa: E402
from hs3suite.specs import (  # noqa: E402
    FixtureSpec,
    FunctionScanSpec,
    NLLScanSpec,
    PdfScanSpec,
)


def relative_path(path: Path, root: Path) -> str:
    """Manifest-style path of ``path``, always relative to the suite root."""
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        raise SystemExit(f"fixture {path} is outside the suite root {root}") from None


def parameter_point_values(payload: dict[str, Any], name: str) -> dict[str, float] | None:
    for point in payload.get("parameter_points", []):
        if point.get("name") == name:
            return {
                parameter["name"]: float(parameter["value"])
                for parameter in point.get("parameters", [])
                if "name" in parameter and "value" in parameter
            }
    return None


def default_parameter_point(payload: dict[str, Any]) -> dict[str, float]:
    return parameter_point_values(payload, "default_values") or {}


def reference_point(payload: dict[str, Any], name: str | None) -> dict[str, float]:
    """The reference point of a scan: "default_values", overridden by the named parameter point.

    A parameter point need not list every parameter, so the named one is laid over the
    default: that is the state of a backend that loads it after import.
    """
    values = default_parameter_point(payload)
    if name is not None:
        named = parameter_point_values(payload, name)
        if named is None:
            raise SystemExit(f"parameter point {name!r} is not in the HS3 file")
        values.update(named)
    return values


def structure_targets(payload: dict[str, Any]) -> dict[str, list[str]]:
    def public_function_name(item: dict[str, Any]) -> bool:
        name = item.get("name", "")
        return isinstance(name, str) and not name.endswith("_exponential_inverted")

    return {
        "pdfs": sorted(
            item["name"] for item in payload.get("distributions", []) if "name" in item
        ),
        "functions": sorted(
            item["name"]
            for item in payload.get("functions", [])
            if "name" in item and public_function_name(item)
        ),
        "data": sorted(
            item["name"] for item in payload.get("data", []) if "name" in item
        ),
    }


def comparison() -> dict[str, str]:
    return {
        "type": "pointwise_comp",
        "rule": "|evaluated - expected| <= atol + rtol * |expected|",
    }


def build_expected(
    spec,
    payload: dict[str, Any],
    backend: Any,
    fixture_dir: Path,
    backend_spec: str | None = None,
) -> dict[str, Any]:
    checks: list[dict[str, Any]] = [
        {"id": "static_integrity", "kind": "static_integrity"},
        {
            "id": "structure_import",
            "kind": "structure_import",
            "target": structure_targets(payload),
        },
    ]
    scans = spec.all_scans()
    # Keyed by the generating plugin's own name, exactly as the runner looks up
    # backend_expectations: a backend that cannot import this fixture cannot freeze
    # numbers for it either, whichever backend that happens to be.
    name = backend_name(backend, backend_spec)
    is_xfail = bool(spec.backend_expectations.get(name, {}).get("xfail", False))
    if scans and is_xfail:
        # expected.json is overwritten either way, so say that the numbers are gone.
        print(
            f"NOTE    {spec.test_id}: backend {name!r} is marked xfail; "
            f"{len(scans)} numeric check(s) not generated"
        )
    if scans and not is_xfail:
        hs3_path = fixture_dir / "hs3.json"
        workspace = backend.load_workspace(hs3_path)
        loaded_point = None
        for scan in scans:
            if scan.parameter_point != loaded_point:
                # Like the runner: a parameter point is loaded into a fresh import.
                if loaded_point is not None:
                    workspace = backend.load_workspace(hs3_path)
                if scan.parameter_point is not None:
                    apply_parameter_point(backend, workspace, scan.parameter_point, hs3_path)
                loaded_point = scan.parameter_point
            check = {
                "id": scan.id,
                "kind": scan.kind,
                "target": scan.target(),
                "reference_point": reference_point(payload, scan.parameter_point),
                "scan_parameters": list(scan.parameters),
                "scan_points": [list(point) for point in scan.points],
                "expected": [],
                "tolerance": scan.tolerance(),
                "comparison": comparison(),
            }
            if scan.parameter_point is not None:
                check["parameter_point"] = scan.parameter_point
            # Each kind's backend entry point is run_<kind> by construction.
            run = getattr(backend, f"run_{scan.kind}")
            check["expected"] = run(workspace, check, hs3_path)
            checks.append(check)
    return {"schema_version": 1, "test_id": spec.test_id, "checks": checks}


def build_metadata(spec) -> dict[str, Any]:
    metadata = {
        "schema_version": 1,
        "test_id": spec.test_id,
        "title": spec.title,
        "source": spec.source,
        "description": spec.description,
        "notes": list(spec.notes),
        "modified_from_source": spec.modified_from_source,
        "reference_backend": spec.reference_backend,
    }
    if spec.backend_expectations:
        metadata["backend_expectations"] = spec.backend_expectations
    return metadata


def build_manifest_entry(
    spec, payload: dict[str, Any], fixture_dir: Path, root: Path
) -> dict[str, Any]:
    hs3_path = fixture_dir / "hs3.json"
    features = extract_features(payload)
    features["semantic"] = sorted(spec.semantic)
    expected = load_json(fixture_dir / "expected.json")
    entry = {
        "test_id": spec.test_id,
        "path": relative_path(fixture_dir, root),
        "hashes": {
            "sha256": raw_sha256(hs3_path),
            "canonical_sha256": canonical_sha256(hs3_path),
        },
        "features": features,
        "tags": sorted(spec.tags),
        "conformance": sorted(spec.conformance),
        "checks": [check["id"] for check in expected["checks"]],
    }
    if spec.backend_expectations:
        entry["backend_expectations"] = spec.backend_expectations
    return entry


def _specs(md: dict[str, Any], key: str, cls) -> tuple[Any, ...]:
    """Translate a metadata scan list into specs of ``cls``.

    Ids default to the class default for a single entry and are suffixed otherwise, so a
    fixture with one scan gets a clean ``pdf_scan`` rather than ``pdf_scan_0``.
    """
    entries = md.get(key, ())
    default_id = cls.id
    return tuple(
        cls(
            parameters=tuple(entry["parameters"]),
            points=tuple(tuple(point) for point in entry["points"]),
            id=entry.get("id", default_id if len(entries) == 1 else f"{default_id}_{i}"),
            **{
                field: (tuple(entry[field]) if field == "observables" else entry[field])
                for field in ("pdf", "data", "likelihood", "observables", "function", "parameter_point")
                if field in entry
            },
        )
        for i, entry in enumerate(entries)
    )


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--fixtures",
        "-f",
        nargs="+",
        default=[],
        type=Path,
        help=(
            "fixture directories to build, relative to the working directory; their "
            "entries are added to or replaced in an existing manifest.json "
            "(default: all legacy specs under <root>/fixtures)"
        ),
    )
    parser.add_argument(
        "--extend-manifest",
        "-e",
        action="store_true",
        help=(
            "keep the manifest entries of fixtures that are not being built; always the "
            "case with --fixtures, so only the legacy run without it needs the flag"
        ),
    )
    parser.add_argument(
        "--root",
        "-r",
        type=Path,
        default=Path.cwd(),
        help="suite root holding fixtures/ and manifest.json (default: current directory)",
    )
    parser.add_argument(
        "--backend",
        "-b",
        default=None,
        help=(
            "backend plugin as 'module' or 'module:Class' "
            f"(default: ${ENV_VAR}, else {DEFAULT_MODULE}:{DEFAULT_CLASS})"
        ),
    )

    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        backend = build_backend(args.backend)
    except RuntimeError as exc:
        print(f"ERROR   {exc}", file=sys.stderr)
        return 2

    # (spec, fixture directory) pairs; the directory is where hs3.json and the generated
    # metadata.json/expected.json live.
    FIXTURES: list[tuple[Any, Path]] = []
    if len(args.fixtures) > 0:
        print("generate fixtures for the test cases:")
        print("\n".join(str(path) for path in args.fixtures))
        for testcase_path in args.fixtures:
            fixture_dir = testcase_path.resolve()
            md = load_json(fixture_dir / "metadata.json")
            md["nll_scans"] = _specs(md, "nll_scans", NLLScanSpec)
            md["pdf_scans"] = _specs(md, "pdf_scans", PdfScanSpec)
            md["function_scans"] = _specs(md, "function_scans", FunctionScanSpec)
            spec = FixtureSpec(
                test_id=md["test_id"],
                title=md["title"],
                source=md["source"],
                description=md["description"],
                nll_scans=md.get("nll_scans", ()),
                pdf_scans=md.get("pdf_scans", ()),
                function_scans=md.get("function_scans", ()),
                semantic=md.get("semantic", ()),
                tags=md.get("tags", ()),
                conformance=md.get("conformance", ()),
                # Optional in metadata.schema.json, so absent means "not modified"
                # rather than a fixture that cannot be generated.
                modified_from_source=md.get("modified_from_source", False),
                notes=md.get("notes", ""),
                backend_expectations=md.get("backend_expectations", {}),
                reference_backend=md["reference_backend"],
            )
            FIXTURES.append((spec, fixture_dir))
    else:
        FIXTURES = [
            (spec, root / "fixtures" / spec.test_id) for spec in LEGACY_FIXTURES
        ]
    for spec, fixture_dir in FIXTURES:
        payload = load_json(fixture_dir / "hs3.json")
        metadata_path = fixture_dir / "metadata.json"
        if not metadata_path.exists():
            write_json(metadata_path, build_metadata(spec))
        write_json(
            fixture_dir / "expected.json",
            build_expected(spec, payload, backend, fixture_dir, args.backend),
        )

    manifest_path = root / "manifest.json"
    # Naming fixtures means "these ones": dropping every other entry from the index is
    # never what that asks for, with or without --extend-manifest.
    if (args.extend_manifest or args.fixtures) and manifest_path.exists():
        manifest = load_json(manifest_path)
        manifest["schema_version"] = 1
        manifest["generated_by"] = "tools/build_manifest_and_expected.py"
    else:
        manifest = {
            "schema_version": 1,
            "generated_by": "tools/build_manifest_and_expected.py",
            "fixtures": [],
        }

    entries = {entry["test_id"]: entry for entry in manifest["fixtures"]}
    for spec, fixture_dir in FIXTURES:
        payload = load_json(fixture_dir / "hs3.json")
        entries[spec.test_id] = build_manifest_entry(spec, payload, fixture_dir, root)
    manifest["fixtures"] = list(entries.values())
    write_json(manifest_path, manifest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
