# HS3TestSuite

Backend-neutral HS3 conformance checks.

This repository holds the runner, the schemas, and the fixture-generation
tooling. The fixtures themselves — frozen HS3 JSON files with per-test expected
results — live in their own repository, and each backend ships as a plugin. The
suite is designed so backends can be compared on the same HS3 input files and
the same machine-readable expectations.

## How to Run

The runner needs two things it does not contain: a **fixtures repository** to
run against (`--root`) and a **backend plugin** to run with (`--backend`).

Run all checks against a fixtures checkout:

```bash
python -m hs3suite run --root ../HS3TestFixtures
```

Run one fixture:

```bash
python -m hs3suite run --root ../HS3TestFixtures --test-id rf101_basics
```

`--root` defaults to the current directory, so from inside a fixtures checkout
that has this repository as `.hs3suite/` it is just:

```bash
PYTHONPATH=.hs3suite python3 -m hs3suite run
```

In practice a run happens inside a reference-backend image, which supplies both
the plugin and its runtime (ROOT, for the RooFit backend):

```bash
docker run --rm -v "$PWD":/work -w /work "$IMAGE" \
  sh -c 'PYTHONPATH=/work/.hs3suite:$PYTHONPATH python3 -m hs3suite run --root /work'
```

The image's own `PYTHONPATH` is extended, not replaced: it is how the image finds
its plugin and, for RooFit, ROOT itself, so `docker run -e PYTHONPATH=...` would
hide both. The runner's one dependency, `jsonschema`, has to be importable in
the image too.

A fixtures repository whose documents are published on HEPData
(`HS3HEPDataFixtures`) does not contain them. Download them first; a selection
runs without the rest of the suite on disk:

```bash
pip install -e '.[hepdata]'
python tools/fetch_hepdata.py fetch --root ../HS3HEPDataFixtures --select ins2616326
python -m hs3suite run --root ../HS3HEPDataFixtures --test-id ins2616326_r3620702_ratio_likelihood
```

`python tools/fetch_hepdata.py scrape --root ...` adds HS3 documents that are new
on HEPData.

Validate the runner itself — no fixtures, no plugin, no ROOT required:

```bash
pip install -e '.[test]'
pytest
```

## Backend Plugins

There is no builtin backend. `--backend` names a plugin as `module` or
`module:Class`, defaulting to `$HS3SUITE_BACKEND`, then to
`hs3suite_backend:HS3TestSuiteBackend` — the module a reference-backend image
installs on `PYTHONPATH`. The generator (`tools/build_manifest_and_expected.py`)
resolves its backend exactly the same way, so a plugin that generates fixtures
can also run them.

A backend class implements `load_workspace`, `structure`,
`run_twice_delta_nll_scan`, `run_pdf_scan`, and `run_function_scan`, and
carries a `name` attribute. It may also implement
`apply_parameter_point`, which checks with a `parameter_point` need, and
`upconvert`, which is what `tools/upconvert_hs3.py` round-trips fixtures
through. That `name` — not the
string passed to `--backend` — is the key used to look up
`backend_expectations` in the manifest, so the same fixture keeps its known
failures however the plugin was addressed on the command line. The full
contract is in `docs/reference-backend-contract.md`.

## Repository Layout

- `hs3suite/`: the runner, the manifest/validation helpers, and the plugin seam.
- `hs3suite/schemas/*.schema.json`: JSON schemas for manifest, metadata, and
  expected files, shipped with the package so an installed `hs3suite` can
  validate any fixtures repository without a local copy.
- `tools/`: fixture generation (`build_manifest_and_expected.py`) and HS3
  upconversion (`upconvert_hs3.py`). Both take `--root` and `--backend`.
- `tests/`: pytest coverage for the plugin seam, the scan specs, schema
  validation, hashes, feature extraction, runner and CLI behavior, xfail
  handling, and the scripts in `tools/` — every one of them against a synthetic
  suite built in a temporary directory and a fake in-process backend, so the
  whole suite runs with no fixtures checkout, no plugin, and no ROOT. The
  scripts in `tools/` are not discovered automatically: each is loaded by name
  through a fixture in `tests/conftest.py` and tested in `tests/test_tools.py`,
  so a new script needs its own fixture and tests.

Checks that need real fixtures belong to the repository that holds them: a
fixtures repository verifies itself with `validate_suite` and `verify_hashes`
from `hs3suite`, and a backend repository verifies its plugin by running
`python -m hs3suite run` against a fixtures checkout.

A fixtures repository holds `manifest.json` at its root and, per fixture:

- `fixtures/<test_id>/hs3.json`: frozen HS3 model file.
- `fixtures/<test_id>/metadata.json`: hand-written provenance and notes, and the
  scans from which `expected.json` is generated.
- `fixtures/<test_id>/expected.json`: machine-readable checks and frozen
  expected values.

## IDs

There are several IDs with different meanings:

- `test_id`: identifies one fixture, for example `rf101_basics`. It ties
  together the manifest entry and the files under `fixtures/rf101_basics/`.
- check `id`: identifies one check inside `expected.json`, for example
  `static_integrity`, `structure_import`, `twice_delta_nll_scan`, `pdf_scan`, or
  `function_scan`.
- check `kind`: tells the runner how to execute a check. The current kinds are
  `static_integrity`, `structure_import`, `twice_delta_nll_scan`, `pdf_scan`, and
  `function_scan`.
- schema `$id`: JSON Schema identifier only; it is not a fixture or check ID.

Runner output uses `test_id::check_id`, for example:

```text
PASSED  rf101_basics::twice_delta_nll_scan
```

## Manifest

`manifest.json` is the suite index. For each fixture it records:

- `test_id`: fixture name.
- `path`: directory containing `hs3.json`, `metadata.json`, and `expected.json`.
- `hashes.sha256`: byte-for-byte SHA-256 of `hs3.json`.
- `hashes.canonical_sha256`: SHA-256 after canonical JSON serialization.
- `features.sections`: HS3 top-level list sections present in the file, such
  as `data`, `distributions`, `domains`, `functions`, or `parameter_points`.
- `features.types`: HS3 `type` values found in relevant sections, such as
  `gaussian_dist`, `product_domain`, or `unbinned`.
- `features.semantic`: manually assigned higher-level feature tags, such as
  `gaussian`, `integral`, `fft_convolution`, or `product_pdf`.
- `tags`: general labels, currently `roofit_tutorial`.
- `conformance`: conformance grouping labels.
- `checks`: check IDs present in the fixture's `expected.json`.
- `backend_expectations`: known backend-specific behavior, such as expected
  failures.

The hashes make fixture changes explicit. If `hs3.json` changes, expected
values and manifest hashes should be updated together.

## Fixture Files

Each fixture directory contains three files.

`hs3.json` is the actual HS3 input file consumed by backends. It is the thing
under test.

`metadata.json` is written by hand and is the generator's input. It records the
source, title, description, reference backend, and notes about any intentional
modifications from the source. It also lists the scans to freeze, under
`nll_scans`, `pdf_scans` and `function_scans`; each entry becomes one check of
the matching kind in `expected.json`:

```json
"nll_scans":      [{ "id": "mean", "pdf": "gauss", "data": "gaussData",
                     "parameters": ["mean"], "points": [[-1.0], [0.0], [1.0]] }],
"pdf_scans":      [{ "pdf": "gauss", "observables": ["x"],
                     "parameters": ["x"], "points": [[-2.0], [0.0], [2.0]] }],
"function_scans": [{ "function": "bias",
                     "parameters": ["truth"], "points": [[103.0], [113.0]] }]
```

An `nll_scans` entry names either `pdf` and `data` or a `likelihood`. `id` is
optional: a single scan of a kind is named after the kind, several are numbered.
The optional `semantic`, `tags`, `conformance` and `backend_expectations` are
copied into the fixture's manifest entry. A fixture whose `metadata.json` lists
no scans gets no numeric checks. The schema is
`hs3suite/schemas/metadata.schema.json`.

`expected.json` defines the checks. A typical file has:

```json
{
  "schema_version": 1,
  "test_id": "rf101_basics",
  "checks": [
    { "id": "static_integrity", "kind": "static_integrity" },
    {
      "id": "structure_import",
      "kind": "structure_import",
      "target": {
        "pdfs": ["gauss"],
        "functions": [],
        "data": ["gaussData"]
      }
    },
    {
      "id": "twice_delta_nll_scan",
      "kind": "twice_delta_nll_scan",
      "target": { "pdf": "gauss", "data": "gaussData" },
      "reference_point": { "mean": 1.0, "sigma": 3.0, "x": 0.0 },
      "scan_parameters": ["mean"],
      "scan_points": [[-1.0], [0.0], [1.0], [2.0], [3.0]],
      "expected": [888.0456117195517, 224.26202740723056, 0.0, 213.06114567253644, 856.1426350606562],
      "tolerance": { "atol": 1e-7, "rtol": 1e-8 }
    }
  ]
}
```

`scan_parameters` is a list and each entry of `scan_points` is a list of the same length, so a scan can vary several parameters at once.

A scan check of any kind can carry an optional `"parameter_point": "<name>"`, the name of one of the
`parameter_points` of the HS3 file. The check then starts from that point instead of from the state of the
backend after import (which is the point `default_values`): the backend loads it, with the values and,
where it has the notion, the `const` flags of its parameters, before the `reference_point` is applied.
Files with several parameter points need this when `default_values` is not the point a check is meant
for, e.g. when it holds the result of a conditional fit. A parameter point need not list all parameters,
so it cannot be undone by loading another one: once a check has loaded a parameter point, the next
check that wants a different one, or none, gets a fresh import of the file. Consecutive checks with the
same parameter point share one import, and so do all checks up to and including the first that loads a
point; what resets the values between them is the `reference_point` every scan re-applies. A backend that cannot load parameter
points fails such a check instead of ignoring the key.

A `pdf_scan` check has the same shape but needs no dataset, so it also works on an `hs3.json` with no `data` section at all:

```json
{
  "id": "pdf_scan",
  "kind": "pdf_scan",
  "target": { "pdf": "gauss", "observables": ["x"] },
  "reference_point": { "mean": 0.0, "sigma": 1.0, "x": 0.0 },
  "scan_parameters": ["x"],
  "scan_points": [[-2.0], [-1.0], [0.0], [1.0], [2.0]],
  "expected": [0.05399096651318806, 0.24197072451914337, 0.3989422804014327, 0.24197072451914337, 0.05399096651318806],
  "tolerance": { "atol": 1e-12, "rtol": 1e-8 }
}
```

## Check Types

`static_integrity` parses `hs3.json` as JSON. This catches malformed files
before any backend is involved.

`structure_import` imports the HS3 file into the backend, asks it which PDFs,
functions, and datasets it now holds, and verifies that the expected ones are
among them. The comparison is the runner's, like the numeric one; extra objects
a backend creates for itself are fine. In the RooFit backend this
means loading the file into a `RooWorkspace` using `RooJSONFactoryWSTool`.

`twice_delta_nll_scan` is the main quantitative check. It:

1. Imports the HS3 model.
2. Finds the target PDF and dataset.
3. Loads the `parameter_point`, if the check names one, and applies the `reference_point`.
4. Builds an NLL.
5. Evaluates `2 * (NLL(scan point) - NLL(reference point))` at each scan point.
6. Compares pointwise with `abs(actual - expected) <= atol + rtol * abs(expected)`.

The suite prefers `2DeltaNLL` rather than raw NLL because raw NLL can include
backend-dependent constants or offsets.

`pdf_scan` and `function_scan` are the quantitative checks for models that carry no data.  
Each:

1. Imports the HS3 model.
2. Finds the target PDF or function.
3. At each scan point, re-applies the `reference_point` and then overwrites the
   scanned names.
4. Evaluates the target.
5. Compares pointwise with the same rule as `twice_delta_nll_scan`.

They differ only in the target. `pdf_scan` takes
`{ "pdf": ..., "observables": [...] }` and evaluates a probability density
**normalised over the listed observables**. `function_scan` takes
`{ "function": ... }` and evaluates a plain function value.

The `observables` list is required for `pdf_scan` for the same reason the suite
prefers `2DeltaNLL` over raw NLL: an unnormalised pdf value carries an arbitrary
backend-dependent constant. Declaring the observables in the fixture makes the normalisation domain
part of the frozen contract rather than an implicit backend convention.

`function_scan` needs no normalisation set: a plain function has no normalisation
to apply, so its raw value is already comparable across backends.

## Backend Imports

The word "import" in this suite usually means backend import of an HS3 model,
not a Python import.

For RooFit, backend import is:

```python
ws = ROOT.RooWorkspace("hs3suite_ws")
tool = ROOT.RooJSONFactoryWSTool(ws)
tool.importJSON("fixtures/<test_id>/hs3.json")
```

After import, the backend plugin exposes common operations to the runner:

- list PDFs/functions/data for structural checks
- build an NLL from a PDF and dataset
- evaluate fixed scan points

Every plugin implements the same operations; how it gets there is its own
business. A plugin backed by a Python HS3 implementation typically loads the
model natively and evaluates the frozen scan points on its own graph. Whatever
it does, the `hs3.json` files and the manifest hashes stay untouched: a backend
reads fixtures, it never rewrites them.

## Expected Failures

Known backend-specific failures are represented in `manifest.json` under
`backend_expectations`, keyed by the plugin's `name`. A fixture declares them in its
`metadata.json` under the same key, and generation carries them into the manifest.

For example, `rf209_anaconv` is marked as an expected `roofit` failure because
ROOT 6.41.01 exports internal analytical-convolution names that
`RooJSONFactoryWSTool.importJSON()` rejects on import.

Expected failures count as `XFAIL`, not as failed tests. If an expected-failing
fixture unexpectedly passes, the runner reports `XPASS` as a failure so the
manifest can be reviewed.

When the backend that *generates* a fixture is the one marked `xfail`, it cannot
freeze numbers for it, so the fixture's `expected.json` holds no numeric checks
at all — for any backend. Such a fixture tests import only.

Marking a gap as `xfail` is a choice a backend makes per fixture. A backend
under active development is better off leaving its gaps unmarked, so that
unsupported HS3 features and numerical disagreements surface as plain `FAILED`
checks and a run shows directly what still needs implementing.

## Runner Flow

The runner does the following:

1. Load the backend plugin named by `--backend` (or its default) and instantiate
   it.
2. Load `manifest.json` from `--root`.
3. Validate the manifest, and every fixture it registers, against the schemas
   bundled with `hs3suite`. A fixture directory that the manifest does not
   register is not validated and not run.
4. Verify `hs3.json` hashes from the manifest.
5. For each selected fixture, load `expected.json`.
6. Execute each check according to its `kind`, loading the workspace once per
   fixture rather than once per check.
7. Report `PASSED`, `FAILED`, or `XFAIL`.

Validation and hash failures abort the run before any check executes, because a
fixture whose model no longer matches its frozen hash cannot be meaningfully
compared. The command exits with 0 if nothing failed, with 1 if a check or the
suite validation failed, and with 2 if the backend plugin could not be loaded.

## Updating Tests

The fixture files are the source of truth for the suite. If a fixture or
expected value is changed, keep these pieces consistent:

- `fixtures/<test_id>/hs3.json`
- `fixtures/<test_id>/expected.json`
- `fixtures/<test_id>/metadata.json`
- `manifest.json` hashes and check list

`tools/build_manifest_and_expected.py -e -f fixtures/<test_id>` regenerates
`expected.json` and the fixture's manifest entry from `hs3.json` and
`metadata.json`, through the same backend plugin the runner uses.
`metadata.json` is only read: the scans it lists are the checks that get
generated, so regenerating a fixture whose `metadata.json` lists none removes
its numeric checks.

The pytest coverage in this repository checks the plugin seam, the scan specs,
schemas, hashes, feature extraction, runner dispatch, CLI exit codes,
expected-failure handling, and both tools — against synthetic suites and a fake
backend, never against a fixtures checkout. Keeping real fixtures out of it is
deliberate: the runner's tests must not start failing because fixture data
moved, and the fixtures repository is where its own data is checked.
