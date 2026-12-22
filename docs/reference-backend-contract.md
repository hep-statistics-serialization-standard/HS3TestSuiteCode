# Reference-backend generation contract

This document specifies what a reference-backend Docker image must provide so the
`generate` job of the fixtures repository's `.github/workflows/update-fixtures.yaml`
can use it to generate a fixture's `expected.json` and manifest entry when a PR there
adds `fixtures/<test_id>/hs3.json` + `metadata.json` and is labeled
`generate fixtures`. The job runs for every fixture of which the PR adds or changes
both files, so re-applying the label regenerates, and a PR that edits both files of a
committed fixture regenerates that one too.

It exists so that adding a new reference backend never requires touching that
workflow, and never requires the backend author to write Python. The Python
pipeline (`tools/build_manifest_and_expected.py`, driven by a `hs3suite_backend`
plugin — see *The `hs3suite_backend` plugin seam* below) remains the default,
blessed path for backend authors who are fine writing Python. This contract
exists for everyone else.

## Picking up an image

`update-fixtures.yaml`'s `determine-jobs` job reads each new fixture's
`fixtures/<test_id>/metadata.json`, and uses its `reference_backend` field directly as
the container image reference (`matrix.image`) for the `generate` job. That field must
therefore be a real, pullable image reference (e.g.
`ghcr.io/your-org/hs3testsuite-mybackend:1.0`), not just a human-readable label.
Fixtures that predate this flow carry such a label (`roofit 6.41.01`); they cannot go
through the job until it is replaced by an image reference.

## The `generate-fixtures` executable

The image must expose an executable named `generate-fixtures` on `$PATH`.

GitHub Actions' `jobs.<job>.container` never invokes the image's `ENTRYPOINT` or
`CMD` — it starts the container, keeps it alive, and runs each workflow step via
`docker exec`. So `generate-fixtures` must be a real, discoverable executable, not
something wired up only through the image's default command.

**Invocation:**

```
generate-fixtures <absolute-path-to-fixture-dir>
```

Called as, e.g.:

```
generate-fixtures "$GITHUB_WORKSPACE/fixtures/rf101_basics"
```

**Environment:** the step runs inside the already-checked-out PR branch of the
fixtures repository. Working directory is its root (`$GITHUB_WORKSPACE`). `<fixture-dir>/hs3.json` and
`<fixture-dir>/metadata.json` already exist on disk (the PR that triggers this flow
adds both).

**Required effects on success:**

- `<fixture-dir>/expected.json` is written, valid against this repository's
  `hs3suite/schemas/expected.schema.json`.
- `manifest.json` at the fixtures repository's root is *extended* (not replaced) with
  this fixture's entry, valid against `hs3suite/schemas/manifest.schema.json` — including correct
  `hashes.sha256` / `hashes.canonical_sha256` for `hs3.json` (see `raw_sha256` /
  `canonical_sha256` in `hs3suite/manifest.py`).

A non-zero exit code fails the `generate` job and nothing is committed.

**Which checks to emit:** driven by `metadata.json`. An `nll_scans` entry produces a
`twice_delta_nll_scan` check; `pdf_scans` and `function_scans` entries produce `pdf_scan`
and `function_scan` checks. A backend image is expected to support all three. The two
data-less kinds matter in particular for fixtures whose `hs3.json` has no `data` section
at all, where `twice_delta_nll_scan` cannot be built — without them such a fixture pins
no numbers.

A fixture may also declare `backend_expectations` in its `metadata.json`, keyed by
backend `name` exactly as `manifest.json` does. When the *generating* backend is the one
marked `xfail`, no numeric checks are emitted for that fixture — a backend that cannot
import a model cannot freeze values for it either — and the expectation is carried
through to the manifest entry.

For `pdf_scan`, the value written to `expected` must be the density **normalised over the
observables named in the entry**, not a raw expression value. Backends might disagree about what an unnormalised pdf value means, which is the same
reason `twice_delta_nll_scan` freezes `2ΔNLL` rather than a raw NLL.

## The `hs3suite_backend` plugin seam

Independently of `generate-fixtures`, an image may install a Python module named
`hs3suite_backend` on `PYTHONPATH` exposing a class `HS3TestSuiteBackend`. That is the
seam both the fixture generator and the **runner** (`python -m hs3suite run`) load their
backend through, so one plugin serves both: generating a fixture's frozen values, and
checking any backend against them. `--backend module:Class` and `$HS3SUITE_BACKEND`
override the default for local experiments.

The class is instantiated without arguments and carries a `name` attribute. `name` is
the key under which `manifest.json` records this backend's `backend_expectations`
(`xfail`/`reason`) — it is the backend's identity in the suite, so it must stay stable
across image rebuilds, and it is what the runner reports.

### Required methods

```python
def load_workspace(self, hs3_path: Path) -> Any
def structure(self, workspace) -> dict[str, list[str]]
def run_twice_delta_nll_scan(self, workspace, check: dict, hs3_path: Path) -> list[float]
def run_pdf_scan(self, workspace, check: dict, hs3_path: Path) -> list[float]
def run_function_scan(self, workspace, check: dict, hs3_path: Path) -> list[float]
```

In all of them, raising is how a backend reports failure: the exception's message
becomes the message of the failed check. A name the backend cannot find is a reason to
raise, never to skip.

`load_workspace` imports the HS3 file and returns whatever object the backend wants
handed back as `workspace`; the runner never looks inside it. One workspace serves all
checks of a fixture that share a parameter point, so a method must not assume it is the
first to touch it.

`structure` reports what the import produced, as the names of the pdfs, functions and
datasets under the keys `pdfs`, `functions` and `data`. The runner compares: a
`structure_import` check passes when every name in its `target` is in the matching
list. Names the check does not list are ignored, so helper objects are no problem.

The three scan methods receive one check of `expected.json` as `check` and return one
number per entry of `check["scan_points"]`, in order; the runner compares them with
`check["expected"]` under `check["tolerance"]`. Applying the points is the backend's
job, not the runner's. For every scan point: set each parameter of
`check["reference_point"]` to its value, then set the parameters named in
`check["scan_parameters"]` to the point's coordinates, then evaluate. Re-applying the
reference point each time is what keeps one point from leaking into the next. What is
evaluated depends on the kind and on `check["target"]`:

- `run_twice_delta_nll_scan` — target `{"pdf", "data"}`, or `{"likelihood"}` naming an
  entry of the file's `likelihoods` section, whose distribution/data pairs are summed.
  The value is `2 * (NLL(point) - NLL(reference_point))`.
- `run_pdf_scan` — target `{"pdf", "observables"}`. The value is the density normalised
  over those observables.
- `run_function_scan` — target `{"function"}`. The value is the function's plain value.

A scan entry in `metadata.json` may name a `parameter_point` of the HS3 file. The generated check then
carries the same key, and its `reference_point` is `default_values` overlaid with that point.

### `apply_parameter_point` (optional)

```python
def apply_parameter_point(self, workspace, name: str, hs3_path: Path) -> None
```

Set the parameters of `workspace` to the parameter point `name` of the HS3 file: the values and, where the
backend has the notion, the `const` flags of the parameters that the point lists. Raise if the file has no
such point. The runner and the generator call it for checks with a `"parameter_point"`, on a workspace
that is in the state after import, and before the `reference_point` is applied. A backend without this
method fails such checks; it must not run them as if the key were absent.

For RooFit, which imports the parameter points as snapshots, that is:

```python
def apply_parameter_point(self, workspace, name: str, hs3_path: Path) -> None:
    if not workspace.loadSnapshot(name):
        raise AssertionError(f"parameter point {name!r} not found")
```

### `upconvert` (optional)

```python
def upconvert(self, input_path: Path, output_path: Path, *, verbose: bool = False) -> None
```

Read the HS3 file at `input_path`, import it, re-export it, and write the result to
`output_path` — the round-trip that migrates a fixture to whatever HS3 revision the
backend now emits. It backs `tools/upconvert_hs3.py`, which finds the files to convert
and moves each result into place; the conversion itself is the plugin's business,
including keeping its library's diagnostics quiet. A plugin that only runs checks may
omit it — the tool then exits with a message naming the backend, rather than failing
mid-run.

`output_path` is a fresh path inside a staging directory, named exactly like the file
it will replace, so writing it cannot damage the fixture; the tool moves it over the
target only once `upconvert` returns. Raise on failure — a backend that returns
normally without writing `output_path` is reported as a failed conversion.

`verbose` carries the tool's `--verbose` flag: with it set, let the library print
whatever it normally would, since a failed import is otherwise silent. The keyword is
optional — the tool inspects the signature and omits it for a plugin that takes only
the two paths, warning that `--verbose` will not take effect.

For RooFit that is:

```python
def upconvert(
    self, input_path: Path, output_path: Path, *, verbose: bool = False
) -> None:
    workspace = self.ROOT.RooWorkspace("hs3suite_upconvert_ws")
    tool = self.ROOT.RooJSONFactoryWSTool(workspace)
    with nullcontext() if verbose else suppress_root_output():
        if not tool.importJSON(str(input_path)):
            raise RuntimeError(f"RooFit importJSON failed for {input_path}")
        if not tool.exportJSON(str(output_path)):
            raise RuntimeError(f"RooFit exportJSON failed for {output_path}")
```

The module has to work standing alone: it is installed as a top-level module, so it must
not import from the `hs3suite` package (no relative imports), and its own dependencies
are its own problem. Naming matters — a module or class under a different name is not
found, and the loader will say exactly that rather than silently substituting anything.

For the RooFit reference image, `generate-fixtures` is a thin wrapper that execs
`python3 "$GITHUB_WORKSPACE/.hs3suite/tools/build_manifest_and_expected.py" -e -f "$1"`
— i.e. it delegates to this repo's existing Python pipeline, checked out alongside the
fixtures. That pipeline imports the `hs3suite` package, so an image that uses it has to
provide the package's one dependency, `jsonschema`. The tool treats the working directory as the suite root (override with
`--root`), so `fixtures/` and `manifest.json` are resolved under `$GITHUB_WORKSPACE`
rather than next to the script. A backend author working in another
language instead ships a self-contained `generate-fixtures` that reproduces the same
effects above without depending on this repo's Python at all.

## Validating a backend container (not yet designed)

There is currently no automated check that a non-RooFit `generate-fixtures`
implementation produces numerically correct output — schema-valid isn't the same as
correct. Cross-checking each new submission against RooFit was considered and
rejected: RooFit can't import every HS3 feature, so it can't serve as ground truth for
fixtures that specifically exercise features RooFit doesn't support, which is likely
to be exactly why a non-RooFit backend was used in the first place.

The direction being considered instead is validating the *backend container itself*,
independent of any specific new fixture: run a candidate `generate-fixtures` image
against a fixed set of existing fixtures that are tagged as using only HS3 "core"
features (features every conformant backend is expected to support), and check
agreement there. This requires fixtures to be mapped to conformance classes first,
which doesn't exist yet (see the `conformance`/`semantic` fields of `metadata.json` and
`features` in `manifest.json` for the current, incomplete building blocks). Until that
mapping exists, there is no automated backend-container validation — new
non-RooFit-generated fixtures are trusted on review, not gated by CI.
