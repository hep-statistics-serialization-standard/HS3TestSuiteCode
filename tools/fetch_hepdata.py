"""Fetch the HS3 documents published on HEPData into a fixtures checkout.

A HEPData suite (``HS3HEPDataFixtures``) has the layout of any suite root, but does not
contain the HS3 documents: they stay on HEPData and are pinned by hash.

    <root>/hepdata.json                              where each document comes from
    <root>/patches/<test_id>.json                    optional JSON Patch of a document
    <root>/fixtures/ins<inspire>/<test_id>/hs3.json  written here, not committed

``fetch`` downloads the documents listed in ``hepdata.json`` and writes each ``hs3.json``.
``scrape`` asks HEPData for HS3 resources that ``hepdata.json`` does not list yet, adds
them and writes a skeleton ``metadata.json`` for each; existing fixtures are not touched.

HEPData refuses generic scripted clients, so it is accessed with its own client,
``hepdata-cli`` (``pip install 'hs3testsuite[hepdata]'``).

Ported from ``hs3hepdata_common.py`` of root-project/root#24228 by Carsten Burgard.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import sys
import tarfile
import time
import zipfile
from pathlib import Path
from typing import Any, Callable

CODE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE_ROOT))

from hs3suite.manifest import load_json, raw_sha256, write_json  # noqa: E402

HEPDATA_URL = "https://www.hepdata.net"
SEARCH_QUERY = "analysis:hs3"
# HEPData is asked for one page of records and one resource at a time, with a pause
# between the resources.
PAGE_SIZE = 25
PAUSE_SECONDS = 1.0
# The image that generates expected.json for a newly scraped fixture.
REFERENCE_BACKEND = "ghcr.io/hep-statistics-serialization-standard/hs3testsuite-roofit:v6-42-00"
# At most this many parameters of interest of an analysis get a default scan.
MAX_SCANNED_PARAMETERS = 3

Download = Callable[[str], bytes]
Query = Callable[[], list[dict[str, Any]]]


# --------------------------------------------------------------------------------------
# HEPData
# --------------------------------------------------------------------------------------


def hepdata_client():
    try:
        # hepdata-cli replaces sys.excepthook when it is imported, which is undone here.
        excepthook = sys.excepthook
        try:
            import hepdata_cli.api
            import hepdata_cli.resilient_requests
        finally:
            sys.excepthook = excepthook
    except ImportError as exc:
        raise SystemExit(f"hepdata-cli is needed to access HEPData: pip install hepdata-cli ({exc})")
    return hepdata_cli.api, hepdata_cli.resilient_requests


def download_url(url: str) -> bytes:
    # resilient_requests is not a documented interface of hepdata-cli; its public
    # download command only covers tables, not resource files.
    return hepdata_client()[1].resilient_requests("get", url, allow_redirects=True).content


def safe_name(name: str) -> str:
    """A file name from HEPData as a single path component."""
    return re.sub(r"[^A-Za-z0-9._+-]", "_", name).lstrip(".") or "resource"


def query_resources() -> list[dict[str, Any]]:
    """The HS3 resources of all HEPData records that have any, sorted by record and resource."""
    resources = {}
    for record in hepdata_client()[0].Client().find(SEARCH_QUERY, matches_per_page=PAGE_SIZE):
        for analysis in record.get("analyses", []):
            if str(analysis.get("type", "")).lower() != "hs3":
                continue
            match = re.search(r"/record/resource/(\d+)", str(analysis.get("analysis", "")))
            if not match:
                continue
            resource_id = int(match.group(1))
            resources[resource_id] = {
                "inspire_id": str(record.get("inspire_id")),
                "resource_id": resource_id,
                "filename": safe_name(str(analysis.get("filename") or resource_id)),
                "title": str(record.get("title") or ""),
            }
    return sorted(resources.values(), key=lambda r: (r["inspire_id"], r["resource_id"]))


# --------------------------------------------------------------------------------------
# Cache: <cache>/<inspire>_<resource>/<filename> and, for archives, .../extracted/
# --------------------------------------------------------------------------------------


def extract_archive(archive: Path, target: Path) -> None:
    """Extract the regular files of a tar or zip archive below ``target``.

    The archives are not trusted: members are written by this function, only if they are
    regular files, and only to paths below ``target``.
    """

    def destination(member_name: str) -> Path | None:
        parts = [p for p in Path(member_name).parts if p not in ("", ".")]
        if not parts or Path(member_name).is_absolute() or ".." in parts:
            return None
        return target.joinpath(*parts)

    def write(path: Path, source) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as out:
            shutil.copyfileobj(source, out, 1 << 20)

    if tarfile.is_tarfile(archive):
        with tarfile.open(archive) as tar:
            for member in tar:
                path = destination(member.name)
                if member.isfile() and path is not None:
                    with tar.extractfile(member) as source:
                        write(path, source)
    elif zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as zipped:
            for info in zipped.infolist():
                path = destination(info.filename)
                if not info.is_dir() and path is not None:
                    with zipped.open(info) as source:
                        write(path, source)
    else:
        raise ValueError(f"{archive.name} is neither a JSON document nor a tar or zip archive")


def is_archive(filename: str) -> bool:
    return filename.lower().endswith((".tar.gz", ".tgz", ".tar", ".tar.bz2", ".tar.xz", ".zip"))


def resource_directory(cache: Path, resource: dict[str, Any]) -> Path:
    return cache / f"{resource['inspire_id']}_{resource['resource_id']}"


def prepare_resource(cache: Path, resource: dict[str, Any], download: Download | None) -> bool:
    """Download and unpack a resource unless the cache has it. ``download=None`` is offline."""
    directory = resource_directory(cache, resource)
    downloaded = directory / resource["filename"]
    if not downloaded.is_file():
        if download is None:
            return False
        directory.mkdir(parents=True, exist_ok=True)
        partial = directory / (resource["filename"] + ".part")
        partial.write_bytes(download(f"{HEPDATA_URL}/record/resource/{resource['resource_id']}?view=true"))
        partial.rename(downloaded)
        time.sleep(PAUSE_SECONDS)
    if is_archive(resource["filename"]):
        marker = directory / "extracted.done"
        if not marker.is_file():
            extract_archive(downloaded, directory / "extracted")
            marker.touch()
    return True


def is_hs3_document(path: Path) -> bool:
    """Archives can contain other JSON files."""
    try:
        document = load_json(path)
    except (OSError, ValueError):
        return False
    return isinstance(document, dict) and "hs3_version" in (document.get("metadata") or {})


def resource_documents(cache: Path, resource: dict[str, Any]) -> list[tuple[str, Path]]:
    """The HS3 documents of a cached resource as (member, path); member is "" for a plain document."""
    directory = resource_directory(cache, resource)
    if not is_archive(resource["filename"]):
        return [("", directory / resource["filename"])]
    extracted = directory / "extracted"
    return [
        (path.relative_to(extracted).as_posix(), path)
        for path in sorted(extracted.rglob("*.json"))
        if path.is_file() and is_hs3_document(path)
    ]


def make_test_id(resource: dict[str, Any], member: str) -> str:
    name = re.sub(r"\.json$", "", member or resource["filename"])
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", name)
    return f"ins{resource['inspire_id']}_r{resource['resource_id']}_{name}"


def document_path(cache: Path, document: dict[str, Any]) -> Path:
    directory = resource_directory(cache, document)
    if document.get("member"):
        return directory / "extracted" / document["member"]
    return directory / document["filename"]


# --------------------------------------------------------------------------------------
# JSON Patch (RFC 6902): add, remove, replace, test
# --------------------------------------------------------------------------------------


def _pointer(document: Any, pointer: str) -> tuple[Any, str | int]:
    if not pointer.startswith("/"):
        raise ValueError(f"invalid JSON pointer {pointer!r}")
    tokens = [token.replace("~1", "/").replace("~0", "~") for token in pointer[1:].split("/")]
    for token in tokens[:-1]:
        document = document[int(token) if isinstance(document, list) else token]
    key = tokens[-1]
    if isinstance(document, list):
        return document, (len(document) if key == "-" else int(key))
    return document, key


def apply_json_patch(document: Any, operations: list[dict[str, Any]]) -> None:
    """Patch in place. A failed "test" is an error, so a patch can state what it expects to change."""
    for i, operation in enumerate(operations):
        op, path = operation["op"], operation["path"]
        try:
            container, key = _pointer(document, path)
            if op == "test":
                if container[key] != operation["value"]:
                    raise ValueError(f"is {container[key]!r}, not {operation['value']!r}")
            elif op == "replace":
                container[key]  # the location must exist
                container[key] = operation["value"]
            elif op == "remove":
                del container[key]
            elif op == "add":
                if isinstance(container, list):
                    container.insert(key, operation["value"])
                else:
                    container[key] = operation["value"]
            else:
                raise ValueError(f"unsupported operation {op!r}")
        except (KeyError, IndexError, ValueError, TypeError) as exc:
            raise ValueError(f"operation {i} ({op} {path}) of the patch failed: {exc}") from None


# --------------------------------------------------------------------------------------
# Suite root
# --------------------------------------------------------------------------------------


def fixture_dir(root: Path, document: dict[str, Any]) -> Path:
    return root / "fixtures" / f"ins{document['inspire_id']}" / document["test_id"]


def patch_path(root: Path, test_id: str) -> Path:
    return root / "patches" / f"{test_id}.json"


def stage_document(root: Path, cache: Path, document: dict[str, Any]) -> None:
    """Write the fixture's hs3.json from the cache, patched if the suite has a patch.

    ``source_sha256`` pins the document as it is on HEPData; the manifest pins hs3.json as
    it is written here, which for a patched document is a different file.
    """
    source = document_path(cache, document)
    if not source.is_file():
        raise ValueError("not found in the downloaded resource")
    pinned = document.get("source_sha256")
    actual = raw_sha256(source)
    if pinned and actual != pinned:
        raise ValueError(f"the published document changed: sha256 {actual}, pinned {pinned}")
    target = fixture_dir(root, document) / "hs3.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.unlink(missing_ok=True)
    patch = patch_path(root, document["test_id"])
    if patch.is_file():
        payload = load_json(source)
        apply_json_patch(payload, load_json(patch)["patch"])
        target.write_text(json.dumps(payload), encoding="utf-8")
        return
    try:
        os.link(source, target)  # the documents are ~250 MB in total
    except OSError:
        shutil.copyfile(source, target)


def scan_points(value: float, low: float | None, high: float | None) -> list[float]:
    """Five points around the value, inside the range."""
    low = low if low is not None and math.isfinite(low) and abs(low) < 1e29 else None
    high = high if high is not None and math.isfinite(high) and abs(high) < 1e29 else None
    step = 0.1 * abs(value) if value != 0 else 0.1
    if low is not None and high is not None:
        step = min(step, (high - low) / 6.0)
    first = -2
    while low is not None and value + first * step <= low and first < 0:
        first += 1
    while high is not None and value + (first + 4) * step >= high and first > -4:
        first -= 1
    return [float(f"{value + k * step:.12g}") for k in range(first, first + 5)]


def default_scans(document: dict[str, Any]) -> list[dict[str, Any]]:
    """NLL scans along the parameters of interest of each analysis, read from the document alone.

    ponytail: only documents written by RooFit (misc.ROOT_internal.ModelConfigs names the
    pdf) get scans; others get none and need them added to metadata.json by hand.
    """
    configs = document.get("misc", {}).get("ROOT_internal", {}).get("ModelConfigs", {})
    values = {
        p["name"]: p
        for point in document.get("parameter_points", [])
        if point.get("name") == "default_values"
        for p in point.get("parameters", [])
    }
    ranges: dict[str, tuple[Any, Any]] = {}
    for domain in document.get("domains", []):
        for axis in domain.get("axes", []):
            ranges.setdefault(axis["name"], (axis.get("min"), axis.get("max")))
    scans: dict[str, dict[str, Any]] = {}
    for analysis in document.get("analyses", []):
        pdf = configs.get(analysis.get("name"), {}).get("pdfName")
        likelihood = str(analysis.get("likelihood", ""))
        if not pdf or not likelihood.startswith(pdf + "_"):
            continue
        data = likelihood[len(pdf) + 1 :]
        free = [n for n in analysis.get("parameters_of_interest", []) if n in values and not values[n].get("const")]
        for name in free[:MAX_SCANNED_PARAMETERS]:
            scan_id = "nll_scan_" + re.sub(r"[^A-Za-z0-9_.-]", "_", f"{data}_{name}")
            points = scan_points(float(values[name]["value"]), *ranges.get(name, (None, None)))
            scans[scan_id] = {
                "id": scan_id,
                "pdf": pdf,
                "data": data,
                "parameters": [name],
                "points": [[point] for point in points],
            }
    # An analysis of asimov data is left out if there is one of observed data.
    observed = [s for s in scans.values() if not re.search("asimov|hybrid", s["data"], re.IGNORECASE)]
    return observed or list(scans.values())


def skeleton_metadata(root: Path, document: dict[str, Any]) -> dict[str, Any]:
    payload = load_json(fixture_dir(root, document) / "hs3.json")
    version = (payload.get("metadata") or {}).get("hs3_version", "?")
    name = document["member"] or document["filename"]
    return {
        "schema_version": 1,
        "test_id": document["test_id"],
        "title": document["title"],
        "source": (
            f"HEPData, INSPIRE {document['inspire_id']}: "
            f"{HEPDATA_URL}/record/resource/{document['resource_id']} ({name})"
        ),
        "description": f"HS3 {version} document published on HEPData.",
        "notes": [
            "The expected values are the ones the reference backend computed when the fixture was "
            "generated. They have not been compared with the published results of the analysis."
        ],
        "modified_from_source": patch_path(root, document["test_id"]).is_file(),
        "reference_backend": REFERENCE_BACKEND,
        "tags": ["hepdata", f"ins{document['inspire_id']}"],
        "conformance": ["published"],
        "nll_scans": default_scans(payload),
    }


# --------------------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------------------


def fetch(root: Path, cache: Path, select: str | None = None, download: Download | None = download_url) -> int:
    documents = load_json(root / "hepdata.json")["documents"]
    if select:
        documents = [d for d in documents if re.search(select, d["test_id"])]
    prepared: dict[int, str | None] = {}  # resource_id -> error
    failed = 0
    for document in documents:
        resource_id = document["resource_id"]
        if resource_id not in prepared:
            try:
                available = prepare_resource(cache, document, download)
                prepared[resource_id] = None if available else "not in the cache (offline)"
            except Exception as exc:  # network, archive: report per document, keep going
                prepared[resource_id] = f"download failed: {exc}"
        error = prepared[resource_id]
        if error is None:
            try:
                stage_document(root, cache, document)
            except ValueError as exc:
                error = str(exc)
        if error is None:
            print(f"FETCHED {document['test_id']}")
        else:
            failed += 1
            print(f"ERROR   {document['test_id']}: {error}")
    print(f"{len(documents) - failed} fetched, {failed} failed")
    return 1 if failed else 0


def scrape(root: Path, cache: Path, query: Query = query_resources, download: Download = download_url) -> int:
    listing_path = root / "hepdata.json"
    listing = load_json(listing_path) if listing_path.is_file() else {"documents": []}
    known_resources = {d["resource_id"] for d in listing["documents"]}
    known_tests = {d["test_id"] for d in listing["documents"]}
    added = 0
    for resource in query():
        if resource["resource_id"] in known_resources:
            continue
        prepare_resource(cache, resource, download)
        for member, path in resource_documents(cache, resource):
            document = dict(resource, member=member, test_id=make_test_id(resource, member))
            if document["test_id"] in known_tests or not is_hs3_document(path):
                continue
            document["source_sha256"] = raw_sha256(path)
            stage_document(root, cache, document)
            metadata_path = fixture_dir(root, document) / "metadata.json"
            if not metadata_path.exists():
                write_json(metadata_path, skeleton_metadata(root, document))
            listing["documents"].append(document)
            added += 1
            print(f"NEW     {document['test_id']}")
    listing["documents"].sort(key=lambda d: (d["inspire_id"], d["resource_id"], d["member"]))
    write_json(listing_path, listing)
    print(f"{added} new documents")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("command", choices=["fetch", "scrape"])
    parser.add_argument("--root", "-r", type=Path, default=Path.cwd(), help="suite root holding hepdata.json")
    parser.add_argument("--cache", type=Path, help="download cache (default: <root>/.cache)")
    parser.add_argument("--select", help="fetch: regular expression for the test_ids to fetch")
    parser.add_argument("--offline", action="store_true", help="fetch: use only what is in the cache")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    cache = (args.cache or root / ".cache").resolve()
    if args.command == "scrape":
        return scrape(root, cache)
    return fetch(root, cache, args.select, None if args.offline else download_url)


if __name__ == "__main__":
    raise SystemExit(main())
