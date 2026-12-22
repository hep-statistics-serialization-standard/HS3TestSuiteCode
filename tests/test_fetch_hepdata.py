"""tools/fetch_hepdata.py against a fake HEPData: no network, no hepdata-cli."""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path

import jsonschema
import pytest

from conftest import load_tool
from hs3suite.validation import load_schema

DOCUMENT = {
    "metadata": {"hs3_version": "0.2"},
    "analyses": [{"name": "ana", "likelihood": "simPdf_obsData", "parameters_of_interest": ["mu", "fixed"]}],
    "domains": [{"axes": [{"name": "mu", "min": 0.0, "max": 5.0}]}],
    "parameter_points": [
        {
            "name": "default_values",
            "parameters": [{"name": "mu", "value": 1.0}, {"name": "fixed", "value": 1.0, "const": True}],
        }
    ],
    "misc": {"ROOT_internal": {"ModelConfigs": {"ana": {"pdfName": "simPdf"}}}},
}
RESOURCE = {"inspire_id": "42", "resource_id": 7, "filename": "likelihoods.tar.gz", "title": "A measurement"}
TEST_ID = "ins42_r7_dir_model"


def archive() -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, payload in (
            ("dir/model.json", DOCUMENT),
            ("dir/not_hs3.json", {"some": "json"}),
            ("../escaped.json", DOCUMENT),
        ):
            data = json.dumps(payload).encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


@pytest.fixture
def tool(monkeypatch):
    module = load_tool("fetch_hepdata")
    monkeypatch.setattr(module, "PAUSE_SECONDS", 0)
    return module


@pytest.fixture
def scraped(tool, tmp_path) -> tuple[Path, Path]:
    root, cache = tmp_path / "root", tmp_path / "cache"
    root.mkdir()
    assert tool.scrape(root, cache, query=lambda: [RESOURCE], download=lambda url: archive()) == 0
    return root, cache


def test_scrape_adds_only_hs3_documents_inside_the_archive(tool, scraped):
    root, cache = scraped
    (document,) = json.loads((root / "hepdata.json").read_text())["documents"]
    assert document["test_id"] == TEST_ID and document["member"] == "dir/model.json"
    fixture = root / "fixtures" / "ins42" / TEST_ID
    assert json.loads((fixture / "hs3.json").read_text()) == DOCUMENT
    assert not list(cache.parent.rglob("escaped.json"))

    metadata = json.loads((fixture / "metadata.json").read_text())
    jsonschema.validate(metadata, load_schema("metadata"))
    (scan,) = metadata["nll_scans"]  # the constant parameter of interest gets none
    assert (scan["pdf"], scan["data"], scan["parameters"]) == ("simPdf", "obsData", ["mu"])
    assert scan["points"] == [[0.8], [0.9], [1.0], [1.1], [1.2]]

    # A second scrape finds nothing new and leaves the fixture alone.
    (fixture / "metadata.json").write_text("{}")
    assert tool.scrape(root, cache, query=lambda: [RESOURCE], download=lambda url: 1 / 0) == 0
    assert (fixture / "metadata.json").read_text() == "{}"


def test_fetch_restores_from_cache_and_refuses_a_changed_document(tool, scraped):
    root, cache = scraped
    hs3 = root / "fixtures" / "ins42" / TEST_ID / "hs3.json"
    hs3.unlink()
    assert tool.fetch(root, cache, download=None) == 0
    assert json.loads(hs3.read_text()) == DOCUMENT

    hs3.unlink()
    (cache / "42_7" / "extracted" / "dir" / "model.json").write_text(json.dumps(dict(DOCUMENT, extra=1)))
    assert tool.fetch(root, cache, download=None) == 1
    assert not hs3.exists()


def test_fetch_offline_without_cache_fails(tool, scraped, tmp_path):
    assert tool.fetch(scraped[0], tmp_path / "empty", download=None) == 1


def test_patch_is_applied_and_a_failed_test_operation_is_an_error(tool, scraped):
    root, cache = scraped
    hs3 = root / "fixtures" / "ins42" / TEST_ID / "hs3.json"
    patch = root / "patches" / f"{TEST_ID}.json"
    patch.parent.mkdir()
    operations = [
        {"op": "test", "path": "/domains/0/axes/0/max", "value": 5.0},
        {"op": "replace", "path": "/domains/0/axes/0/max", "value": 10.0},
    ]
    patch.write_text(json.dumps({"reason": "test", "patch": operations}))
    assert tool.fetch(root, cache, download=None) == 0
    assert json.loads(hs3.read_text())["domains"][0]["axes"][0]["max"] == 10.0
    # The cached document, which the hash pins, is untouched.
    assert json.loads((cache / "42_7" / "extracted" / "dir" / "model.json").read_text()) == DOCUMENT

    operations[0]["value"] = 6.0
    patch.write_text(json.dumps({"reason": "test", "patch": operations}))
    assert tool.fetch(root, cache, download=None) == 1
    assert not hs3.exists()
