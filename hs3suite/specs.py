from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, ClassVar


@dataclass(frozen=True, kw_only=True)
class ScanSpec:
    """Base for a check that evaluates something over a list of points.

    Subclasses differ only in *what* is evaluated, and each carries the wiring for its
    own check kind: ``kind`` names the runner implementation and the backend method
    (``run_<kind>``), ``target()`` builds the check's target dict, and ``tolerance()``
    supplies the default comparison tolerance.
    """

    parameters: tuple[str, ...]
    points: tuple[tuple[float, ...], ...]
    id: str = "scan"
    # Name of a parameter point of the HS3 file that the scan starts from, instead of the
    # backend's state after import (the point "default_values").
    parameter_point: str | None = None

    kind: ClassVar[str] = ""

    def __post_init__(self) -> None:
        if not self.parameters:
            raise ValueError(f"{type(self).__name__} {self.id!r}: parameters must be non-empty")
        for point in self.points:
            if len(point) != len(self.parameters):
                raise ValueError(
                    f"{type(self).__name__} {self.id!r}: point {point!r} has {len(point)} "
                    f"coords, expected {len(self.parameters)}"
                )

    def target(self) -> dict[str, Any]:
        raise NotImplementedError

    @classmethod
    def tolerance(cls) -> dict[str, float]:
        return {"rtol": 1e-8, "atol": 1e-7}


@dataclass(frozen=True, kw_only=True)
class NLLScanSpec(ScanSpec):
    """Scan 2*(NLL(point) - NLL(reference)). Needs data."""

    pdf: str | None = None
    data: str | None = None
    likelihood: str | None = None
    id: str = "twice_delta_nll_scan"

    kind: ClassVar[str] = "twice_delta_nll_scan"

    def __post_init__(self) -> None:
        super().__post_init__()
        has_pdf = self.pdf is not None
        has_data = self.data is not None
        if has_pdf != has_data:
            raise ValueError(
                f"NLLScanSpec {self.id!r}: pdf and data must both be set or both omitted"
            )
        has_pdf_data = has_pdf and has_data
        has_likelihood = self.likelihood is not None
        if has_pdf_data == has_likelihood:
            raise ValueError(
                f"NLLScanSpec {self.id!r}: specify exactly one of (pdf and data) or likelihood"
            )

    def target(self) -> dict[str, Any]:
        if self.likelihood is not None:
            return {"likelihood": self.likelihood}
        return {"pdf": self.pdf, "data": self.data}


@dataclass(frozen=True, kw_only=True)
class PdfScanSpec(ScanSpec):
    """Scan a pdf's density, normalised over ``observables``. Needs no data."""

    pdf: str | None = None
    observables: tuple[str, ...] | None = None
    id: str = "pdf_scan"

    kind: ClassVar[str] = "pdf_scan"

    def __post_init__(self) -> None:
        super().__post_init__()
        if not self.pdf:
            raise ValueError(f"PdfScanSpec {self.id!r}: pdf is required")
        if not self.observables:
            raise ValueError(f"PdfScanSpec {self.id!r}: observables must be non-empty")

    def target(self) -> dict[str, Any]:
        return {"pdf": self.pdf, "observables": list(self.observables)}

    @classmethod
    def tolerance(cls) -> dict[str, float]:
        # rtol-dominated: densities across a scan can span many orders of magnitude, so
        # the NLL scan's atol of 1e-7 would be far too slack.
        return {"rtol": 1e-8, "atol": 1e-12}


@dataclass(frozen=True, kw_only=True)
class FunctionScanSpec(ScanSpec):
    """Scan a plain function value. Needs no data and no normalisation."""

    function: str | None = None
    id: str = "function_scan"

    kind: ClassVar[str] = "function_scan"

    def __post_init__(self) -> None:
        super().__post_init__()
        if not self.function:
            raise ValueError(f"FunctionScanSpec {self.id!r}: function is required")

    def target(self) -> dict[str, Any]:
        return {"function": self.function}

    @classmethod
    def tolerance(cls) -> dict[str, float]:
        return {"rtol": 1e-8, "atol": 1e-12}


@dataclass(frozen=True)
class FixtureSpec:
    """What generation takes from a fixture's ``metadata.json``."""

    test_id: str
    nll_scans: tuple[NLLScanSpec, ...] = ()
    semantic: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    conformance: tuple[str, ...] = ()
    backend_expectations: dict[str, dict[str, Any]] = field(default_factory=dict)
    pdf_scans: tuple[PdfScanSpec, ...] = ()
    function_scans: tuple[FunctionScanSpec, ...] = ()

    def __post_init__(self) -> None:
        ids = [check.id for check in self.all_scans()]
        dupes = {i for i in ids if ids.count(i) > 1}
        if dupes:
            raise ValueError(f"FixtureSpec {self.test_id!r}: duplicate check ids {sorted(dupes)}")

    def all_scans(self) -> tuple[ScanSpec, ...]:
        """Every check-producing spec, in the order their checks are emitted."""
        return (*self.nll_scans, *self.pdf_scans, *self.function_scans)
