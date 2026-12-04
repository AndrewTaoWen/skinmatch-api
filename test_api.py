"""End-to-end tests against the built catalog. Run: uv run pytest -q"""

import pytest
from fastapi.testclient import TestClient

import app as api
from etl import candidate_keys, parse_ingredients_text

client = TestClient(api.app)


# ------------------------------------------------------------------ parser

def test_parser_keeps_chemical_commas_and_may_contain():
    items = parse_ingredients_text("Ingredients: Aqua (Water), 1,2-Hexanediol, Glycerin. [+/-]: CI 77891, CI 77491")
    assert [t for t, _ in items] == ["Aqua (Water)", "1,2-Hexanediol", "Glycerin", "CI 77891", "CI 77491"]
    assert [m for _, m in items] == [False, False, False, True, True]


def test_parser_splits_period_after_percentage():
    assert [t for t, _ in parse_ingredients_text("Titanium dioxide 9%. Zinc oxide 7%, water")] == [
        "Titanium dioxide 9%", "Zinc oxide 7%", "water"]


def test_candidate_keys_try_outer_and_inner_names():
    assert candidate_keys("Helianthus Annuus (Sunflower) Seed Oil 2%")[:2] == [
        "helianthus annuus sunflower seed oil",
        "helianthus annuus seed oil",
    ]


# ------------------------------------------------------------------ meta

def test_discovery_and_health():
    assert client.get("/").json()["base_url"] == "/v1"
    stats = client.get("/health").json()["stats"]
    assert stats["products"] > 100_000
    assert set(stats["products_by_source"]) == {"openbeautyfacts", "openfda", "ca_cscp"}
    assert stats["ingredients"] > 20_000
    assert stats["ingredient_match_rate"] > 0.85


# ------------------------------------------------------------------ products

def first_product_with_ingredients() -> dict:
    page = client.get("/v1/products", params={"has_ingredients_list": True, "has_image": True, "limit": 1}).json()
    return client.get(f"/v1/products/{page['data'][0]['id']}").json()


def test_search_products_prefix():
    data = client.get("/v1/products/search", params={"q": "nivea crem"}).json()["data"]
    assert data and all("nivea" in (p["brand"] or "").lower() + p["name"].lower() for p in data)


def test_product_detail_has_ordered_ingredients():
    p = first_product_with_ingredients()
    positions = [i["position"] for i in p["ingredients"]]
    assert positions == sorted(positions) and positions[0] == 1
    assert p["image_url"].startswith("https://images.openbeautyfacts.org/")
    assert any(i["ingredient"] for i in p["ingredients"])


def test_barcode_lookup_ignores_leading_zero():
    p = first_product_with_ingredients()
    assert client.get(f"/v1/products/barcode/{p['id']}").json()["id"] == p["id"]
    assert client.get(f"/v1/products/barcode/0{p['id']}").json()["id"] == p["id"]
    assert p["barcodes"] and all(len(b) >= 13 for b in p["barcodes"])


def test_batch_reports_missing_ids():
    p = first_product_with_ingredients()
    body = client.post("/v1/products/batch", json={"ids": [p["id"], "does-not-exist"]}).json()
    assert [x["id"] for x in body["data"]] == [p["id"]]
    assert body["not_found"] == ["does-not-exist"]


def test_batch_limit():
    assert client.post("/v1/products/batch", json={"ids": [str(i) for i in range(51)]}).status_code == 422


def test_filters_and_pagination():
    q = {"category": "shampoos", "has_ingredient": "glycerin", "without_eu_status": "preservative", "limit": 5}
    first = client.get("/v1/products", params=q).json()
    assert len(first["data"]) == 5 and first["next_cursor"]
    second = client.get("/v1/products", params={**q, "cursor": first["next_cursor"]}).json()
    assert not {p["id"] for p in first["data"]} & {p["id"] for p in second["data"]}
    detail = client.get(f"/v1/products/{first['data'][0]['id']}").json()
    assert "preservative" not in detail["eu_flags"]
    assert any(i["ingredient"] and i["ingredient"]["id"] == "glycerin" for i in detail["ingredients"])


def test_bad_eu_status_is_400():
    r = client.get("/v1/products", params={"without_eu_status": "toxic"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "bad_request"


def test_unknown_product_is_404():
    r = client.get("/v1/products/nope")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


# ------------------------------------------------------------------ ingredients

@pytest.mark.parametrize("q,expected", [
    ("glycerin", "glycerin"), ("water", "aqua"), ("1,2-hexanediol", "1-2-hexanediol"),
    ("fragrance", "parfum"), ("Fragrance (Parfum)", "parfum"), ("flavor", "aroma"),
])
def test_ingredient_search_exact_first(q, expected):
    assert client.get("/v1/ingredients/search", params={"q": q}).json()["data"][0]["id"] == expected


def test_ingredient_detail_with_eu_regulation():
    ing = client.get("/v1/ingredients/phenoxyethanol").json()
    assert "preservative" in ing["eu_status"]
    reg = next(r for r in ing["eu_regulations"] if r["annex"] == "V")
    assert "1" in reg["max_concentration"]
    assert ing["cosing_ref"] and ing["product_count"] > 1000


def test_citric_acid_not_flagged_as_preservative():
    assert "preservative" not in client.get("/v1/ingredients/citric-acid").json()["eu_status"]


def test_api_key_enforced_when_configured(monkeypatch):
    monkeypatch.setattr(api, "API_KEYS", {"secret"})
    assert client.get("/v1/ingredients/glycerin").status_code == 401
    assert client.get("/v1/ingredients/glycerin", headers={"x-api-key": "secret"}).status_code == 200
    assert client.get("/health").status_code == 200


def test_conditional_annex_ii_ban_is_not_a_plain_ban():
    butane = client.get("/v1/ingredients/butane").json()["eu_status"]
    assert "prohibited_conditional" in butane and "prohibited" not in butane


def test_unconditional_annex_ii_ban():
    # Butylphenyl methylpropional (Lilial) has been banned in the EU since March 2022.
    assert "prohibited" in client.get("/v1/ingredients/butylphenyl-methylpropional").json()["eu_status"]


# ------------------------------------------------------------------ extra sources

def test_openfda_sunscreen_has_active_and_inactive_ingredients():
    page = client.get("/v1/products", params={"source": "openfda", "category": "sunscreen", "has_ingredients_list": True, "limit": 20}).json()
    assert page["data"]
    p = client.get(f"/v1/products/{page['data'][0]['id']}").json()
    kinds = [i["kind"] for i in p["ingredients"]]
    assert "active" in kinds and "inactive" in kinds
    assert kinds.index("active") < kinds.index("inactive")
    assert "dailymed.nlm.nih.gov" in p["source_urls"]["openfda"]
    assert "united-states" in p["countries"] and "otc-drug" in p["categories"]


def test_openfda_known_brand_detected():
    page = client.get("/v1/products", params={"source": "openfda", "brand": "Neutrogena", "limit": 5}).json()
    assert page["data"] and all(p["brand"].lower() == "neutrogena" for p in page["data"])


def test_openfda_multi_upc_lookup():
    import sqlite3
    con = sqlite3.connect(f"file:{api.DB_PATH}?mode=ro", uri=True)
    pid, second = con.execute(
        """SELECT product_id, MAX(barcode_norm) FROM product_barcodes WHERE product_id IN
           (SELECT id FROM products WHERE source = 'openfda') GROUP BY product_id HAVING COUNT(*) > 1 LIMIT 1"""
    ).fetchone()
    assert client.get(f"/v1/products/barcode/{second}").json()["id"] == pid


def test_ca_cscp_reported_chemicals():
    page = client.get("/v1/products", params={"source": "ca_cscp", "brand": "NYX", "limit": 1}).json()
    p = client.get(f"/v1/products/{page['data'][0]['id']}").json()
    assert p["id"].startswith("ca-") and p["ingredients"] == []
    assert p["reported_chemicals"] and p["reported_chemicals"][0]["chemical"]


def test_discontinued_filter():
    for flag in (True, False):
        page = client.get("/v1/products", params={"source": "ca_cscp", "discontinued": flag, "limit": 5}).json()
        assert page["data"] and all(p["discontinued"] is flag for p in page["data"])


def test_bad_source_is_400():
    assert client.get("/v1/products", params={"source": "amazon"}).status_code == 400


def test_us_color_alias():
    assert client.get("/v1/ingredients/search", params={"q": "FD&C Yellow No. 5"}).json()["data"][0]["id"] == "ci-19140"


def test_has_eu_status_finds_products_with_banned_ingredients():
    page = client.get("/v1/products", params={"has_eu_status": "prohibited", "limit": 3}).json()
    assert page["data"]
    for summary in page["data"]:
        assert "prohibited" in client.get(f"/v1/products/{summary['id']}").json()["eu_flags"]


def test_openapi_documents_product_schema():
    schemas = client.get("/openapi.json").json()["components"]["schemas"]
    for name in ("Product", "ProductSummary", "ProductIngredient", "IngredientRef", "ReportedChemical", "Ingredient", "EuRegulation"):
        assert name in schemas
    assert "kind" in schemas["ProductIngredient"]["properties"]


@pytest.mark.parametrize("ing,status", [
    ("ci-19140", "colorant"), ("titanium-dioxide", "colorant"), ("titanium-dioxide", "uv_filter"),
    ("limonene", "restricted"), ("benzophenone-3", "uv_filter"), ("zinc-pyrithione", "prohibited"),
])
def test_eu_status_links(ing, status):
    assert status in client.get(f"/v1/ingredients/{ing}").json()["eu_status"]


@pytest.mark.parametrize("ing,wrong", [
    ("4-hydroxybenzoic-acid", "prohibited"),  # was linked to the Bisphenol A ban by a "4,4'-..." fragment
    ("2-heptylcyclopentanone", "prohibited"),  # was linked to bans by a "2" fragment
    ("citric-acid", "preservative"),  # only appears in the silver citrate mixture entry
    ("glycerin", "prohibited"),
])
def test_no_false_eu_links(ing, wrong):
    assert wrong not in client.get(f"/v1/ingredients/{ing}").json()["eu_status"]


def test_without_filters_imply_an_ingredient_list():
    page = client.get("/v1/products", params={"without_ingredient": "parfum", "limit": 100}).json()
    assert page["data"] and all(p["ingredient_count"] > 0 for p in page["data"])
    page = client.get("/v1/products", params={"without_ingredient": "parfum", "has_ingredients_list": False, "limit": 5}).json()
    assert all(p["ingredient_count"] == 0 for p in page["data"])
