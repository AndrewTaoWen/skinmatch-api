"""Tests against a tiny catalog built from fixture data, so they run without ./download.sh.

Run: uv run pytest -q test_small_catalog.py
"""

import concurrent.futures
import csv
import gzip
import json
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

import app as api
import etl

TAXONOMY = {
    "en:aqua": {"name": {"en": "AQUA"}},
    "en:glycerin": {"name": {"en": "GLYCERIN"}, "inci_functions": {"en": "humectant"}},
    "en:phenoxyethanol": {"name": {"en": "PHENOXYETHANOL"}, "cas": {"en": "122-99-6"}},
    # A monomer whose name starts a polymer name below; given an Annex II entry so a false link shows up
    "en:styrene": {"name": {"en": "STYRENE"}, "cas": {"en": "100-42-5"}},
    "en:titanium-dioxide": {"name": {"en": "TITANIUM DIOXIDE"}},
    "en:ci-77891": {"name": {"en": "CI 77891"}},
}
ANNEX_COLUMNS = [
    "Reference Number", "Chemical name / INN", "Name of Common Ingredients Glossary", "CAS Number",
    "Product Type, body parts", "Maximum concentration in ready for use preparation", "Other",
    "Wording of conditions of use and warnings", "CMR", "Identified INGREDIENTS or substances e.g.",
]
ANNEX_ROWS = {
    "II": [["1", "Styrene", "", "100-42-5", "", "", "", "", "", "STYRENE"]],
    "V": [["29", "2-Phenoxyethanol", "PHENOXYETHANOL", "122-99-6", "", "1 %", "", "", "", ""]],
}
PRODUCTS = [
    {"code": "3000000000001", "product_name": "Gel Cream", "brands": "Fixture", "lang": "en",
     "ingredients_text": "Aqua, Styrene/Acrylates Copolymer, Titanium Dioxide/CI 77891, Glycerin, Phenoxyethanol",
     "categories_tags": ["en:face-creams"]},
]


def write_raw(raw):
    raw.mkdir(parents=True)
    (raw / "obf_ingredients_taxonomy.json").write_text(json.dumps(TAXONOMY))
    for annex in etl.ANNEXES:
        with open(raw / f"cosing_annex_{annex}.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow([f"Annex {annex}"])
            w.writerow(ANNEX_COLUMNS)
            w.writerows(ANNEX_ROWS.get(annex, []))
    with gzip.open(raw / "openbeautyfacts-products.jsonl.gz", "wt") as f:
        f.writelines(json.dumps(p) + "\n" for p in PRODUCTS)
    with gzip.open(raw / "openfda_otc_labels.jsonl.gz", "wt") as f:
        pass
    with open(raw / "ca_cscp_chemicals_in_cosmetics.csv", "w", newline="") as f:
        csv.writer(f).writerow([
            "CDPHId", "ProductName", "BrandName", "CompanyName", "PrimaryCategory", "SubCategory",
            "DiscontinuedDate", "ChemicalName", "CasNumber", "InitialDateReported", "ChemicalDateRemoved",
        ])


@pytest.fixture(scope="module")
def small_db(tmp_path_factory):
    root = tmp_path_factory.mktemp("catalog")
    raw, db_path = root / "raw", root / "beauty.sqlite"
    write_raw(raw)
    mp = pytest.MonkeyPatch()
    mp.setattr(etl, "RAW", raw)
    mp.setattr(etl, "DB_PATH", db_path)
    assert etl.main() == 0
    mp.setattr(api, "DB_PATH", db_path)
    yield db_path
    mp.undo()


@pytest.fixture(scope="module")
def client(small_db):
    return TestClient(api.app)


def test_polymer_name_is_not_resolved_to_its_monomer(client):
    p = client.get("/v1/products/3000000000001").json()
    resolved = {i["text"]: (i["ingredient"] or {}).get("id") for i in p["ingredients"]}
    assert resolved["Styrene/Acrylates Copolymer"] is None
    assert "prohibited" not in p["eu_flags"]


def test_slash_still_splits_alternative_names(client):
    p = client.get("/v1/products/3000000000001").json()
    resolved = {i["text"]: (i["ingredient"] or {}).get("id") for i in p["ingredients"]}
    assert resolved["Titanium Dioxide/CI 77891"] == "titanium-dioxide"


@pytest.mark.parametrize("method,path,kwargs", [
    ("post", "/v1/products/batch", {"json": {"ids": []}}),
    ("get", "/v1/products", {"params": {"limit": 0}}),
    ("get", "/v1/products/search", {}),
])
def test_validation_errors_use_the_error_shape(client, method, path, kwargs):
    r = getattr(client, method)(path, **kwargs)
    assert r.status_code == 422
    body = r.json()
    assert body["error"]["code"] == "invalid_request"
    assert body["error"]["message"]


def test_openapi_documents_validation_errors_as_error(client):
    responses = client.get("/openapi.json").json()["paths"]["/v1/products"]["get"]["responses"]
    assert responses["422"]["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/Error"}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_concurrent_requests_do_not_fail(small_db):
    """The connection is opened in one worker thread and used in another; that must not error."""
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(api.app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)
        urls = [f"http://127.0.0.1:{port}/v1/products/3000000000001",
                f"http://127.0.0.1:{port}/v1/products?limit=5",
                f"http://127.0.0.1:{port}/v1/ingredients/glycerin"] * 100
        with httpx.Client(timeout=20) as http, concurrent.futures.ThreadPoolExecutor(32) as pool:
            statuses = list(pool.map(lambda u: http.get(u).status_code, urls))
        assert statuses.count(200) == len(urls)
    finally:
        server.should_exit = True
        thread.join(timeout=10)
