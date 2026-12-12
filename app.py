"""Open beauty catalog API over data/beauty.sqlite (built by etl.py).

Run:  uv run uvicorn app:app --reload
Docs: http://127.0.0.1:8000/docs  (OpenAPI at /openapi.json)

Set BEAUTY_API_KEYS="key1,key2" to require an x-api-key header on /v1 routes.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from schemas import (
    BatchResponse, Error, Ingredient, IngredientSearchResponse, Product, ProductPage, ProductSearchResponse,
)

DB_PATH = Path(os.environ.get("BEAUTY_DB", Path(__file__).resolve().parent / "data" / "beauty.sqlite"))
API_KEYS = {k.strip() for k in os.environ.get("BEAUTY_API_KEYS", "").split(",") if k.strip()}
EU_STATUSES = ("prohibited", "prohibited_conditional", "restricted", "colorant", "preservative", "uv_filter")

SOURCES = [
    {
        "name": "Open Beauty Facts",
        "url": "https://world.openbeautyfacts.org",
        "license": "Open Database License (ODbL) 1.0; product images CC BY-SA 3.0",
        "used_for": "products, ingredient lists, images, ingredient dictionary (INCI names, CosIng references)",
    },
    {
        "name": "European Commission CosIng, Annexes II-VI of Regulation (EC) 1223/2009",
        "url": "https://ec.europa.eu/growth/tools-databases/cosing/",
        "license": "Reuse authorised under Commission Decision 2011/833/EU, source acknowledged",
        "used_for": "EU regulatory status (prohibited, restricted, colorant, preservative, UV filter)",
    },
    {
        "name": "openFDA drug labels (U.S. Food and Drug Administration)",
        "url": "https://open.fda.gov/apis/drug/label/",
        "license": "Public domain (CC0)",
        "used_for": "U.S. OTC sunscreens, acne, antiperspirant, anti-dandruff, toothpaste and skin-protectant products "
        "with UPCs and active/inactive ingredients",
    },
    {
        "name": "California Safe Cosmetics Program, Chemicals in Cosmetics (CDPH)",
        "url": "https://data.chhs.ca.gov/dataset/chemicals-in-cosmetics",
        "license": "California open data, public use",
        "used_for": "U.S. brands, products and categories with the hazardous chemicals their makers reported "
        "(not full ingredient lists)",
    },
]
PRODUCT_SOURCES = ("openbeautyfacts", "openfda", "ca_cscp")

app = FastAPI(
    title="Open Beauty Catalog API",
    version="0.1.0",
    description="Skincare & cosmetics products and INCI ingredients built from open data "
    "(Open Beauty Facts, openFDA, California CSCP, EU CosIng). Data is ODbL: attribute and share alike. "
    "Field reference and use cases: docs/products.md.",
)
ERRORS = {400: {"model": Error}, 401: {"model": Error}, 404: {"model": Error}, 422: {"model": Error}}


# --------------------------------------------------------------------------- plumbing

@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    # FastAPI may run this dependency and the endpoint on different worker threads. Each request
    # still gets its own read-only connection, so sharing it across those threads is safe.
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, check_same_thread=False)
    con.row_factory = sqlite3.Row
    try:
        yield con
    finally:
        con.close()


def db() -> Iterator[sqlite3.Connection]:
    with connect() as con:
        yield con


def require_key(x_api_key: str | None = Header(default=None)) -> None:
    if API_KEYS and x_api_key not in API_KEYS:
        raise HTTPException(401, "missing or invalid x-api-key header")


@app.exception_handler(HTTPException)
async def http_error(_: Request, exc: HTTPException) -> JSONResponse:
    code = {400: "bad_request", 401: "unauthorized", 404: "not_found", 422: "invalid_request"}.get(exc.status_code, "error")
    return JSONResponse({"error": {"code": code, "message": exc.detail}}, status_code=exc.status_code)


@app.exception_handler(RequestValidationError)
async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
    # Same {"error": ...} shape as every other error, instead of FastAPI's default {"detail": [...]}
    problems = "; ".join(
        f"{'.'.join(str(part) for part in e['loc'][1:]) or e['loc'][0]}: {e['msg']}" for e in exc.errors()
    )
    return JSONResponse({"error": {"code": "invalid_request", "message": problems}}, status_code=422)


def fts_query(q: str) -> str:
    """Turn free text into a safe FTS5 query: every word must match, last word as a prefix."""
    words = re.findall(r"\w+", q, flags=re.UNICODE)
    if not words:
        raise HTTPException(400, "q must contain at least one letter or digit")
    parts = [f'"{w}"' for w in words[:-1]] + [f'"{words[-1]}"*']
    return " ".join(parts)


def split_csv(v: str | None) -> list[str]:
    return [x.strip() for x in (v or "").split(",") if x.strip()]


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


# --------------------------------------------------------------------------- serializers

def product_summary(r: sqlite3.Row) -> dict:
    return {
        "id": r["id"],
        "name": r["name"],
        "brand": r["brand"],
        "company": r["company"],
        "source": r["source"],
        "quantity": r["quantity"],
        "image_url": r["image_url"],
        "categories": json.loads(r["categories"]),
        "ingredient_count": r["ingredient_count"],
        "discontinued": bool(r["discontinued"]),
    }


def regulations_for(con: sqlite3.Connection, ids: list[str]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    if not ids:
        return out
    marks = ",".join("?" * len(ids))
    for r in con.execute(f"SELECT * FROM ingredient_regulations WHERE ingredient_id IN ({marks}) ORDER BY annex, reference_number", ids):
        out.setdefault(r["ingredient_id"], []).append({
            "annex": r["annex"],
            "status": r["status"],
            "reference_number": r["reference_number"],
            "substance": r["substance"],
            "product_type": r["product_type"] or None,
            "max_concentration": r["max_concentration"] or None,
            "other_conditions": r["other"] or None,
            "warnings": r["warnings"] or None,
            "cmr": r["cmr"] or None,
            "matched_by": r["matched_by"],
        })
    return out


def product_full(con: sqlite3.Connection, r: sqlite3.Row) -> dict:
    rows = con.execute(
        """SELECT pi.position, pi.raw_text, pi.may_contain, pi.kind, i.id, i.inci_name, i.functions, i.source
           FROM product_ingredients pi LEFT JOIN ingredients i ON i.id = pi.ingredient_id
           WHERE pi.product_id = ? ORDER BY pi.position""",
        (r["id"],),
    ).fetchall()
    regs = regulations_for(con, sorted({x["id"] for x in rows if x["id"]}))
    ingredients, flagged = [], {}
    for x in rows:
        ing = None
        if x["id"]:
            statuses = sorted({g["status"] for g in regs.get(x["id"], [])})
            ing = {
                "id": x["id"],
                "inci_name": x["inci_name"],
                "functions": json.loads(x["functions"]),
                "eu_status": statuses,
                "verified": x["source"] == "cosing",
            }
            for s in statuses:
                flagged.setdefault(s, []).append(x["id"])
        ingredients.append({
            "position": x["position"], "text": x["raw_text"], "may_contain": bool(x["may_contain"]),
            "kind": x["kind"], "ingredient": ing,
        })
    reported = [
        {"chemical": c["chemical"], "cas": c["cas"], "ingredient_id": c["ingredient_id"],
         "reported_at": c["reported_at"], "removed_at": c["removed_at"]}
        for c in con.execute("SELECT * FROM product_reported_chemicals WHERE product_id = ? ORDER BY chemical", (r["id"],))
    ]
    # Stored without leading zeros; shown as GTIN-13 (a UPC-A gains a leading 0).
    barcodes = [b[0].zfill(13) for b in con.execute("SELECT barcode_norm FROM product_barcodes WHERE product_id = ?", (r["id"],))]
    return {
        **product_summary(r),
        "barcodes": barcodes,
        "lang": r["lang"],
        "countries": json.loads(r["countries"]),
        "labels": json.loads(r["labels"]),
        "ingredients_text": r["ingredients_text"],
        "ingredients": ingredients,
        "ingredient_match_rate": round(r["matched_count"] / r["ingredient_count"], 3) if r["ingredient_count"] else None,
        "eu_flags": {k: sorted(set(v)) for k, v in sorted(flagged.items())},
        # California CSCP only: chemicals the maker reported under the Safe Cosmetics Act (not a full list)
        "reported_chemicals": reported,
        "last_modified": r["last_modified"],
        "sources": json.loads(r["sources"]),
        "source_urls": json.loads(r["source_urls"]),
    }


def ingredient_summary(r: sqlite3.Row) -> dict:
    return {
        "id": r["id"],
        "inci_name": r["inci_name"],
        "functions": json.loads(r["functions"]),
        "cas": r["cas"],
        "product_count": r["product_count"],
        "verified": r["source"] == "cosing",
    }


# --------------------------------------------------------------------------- discovery

@app.get("/", tags=["meta"])
def discovery() -> dict:
    return {
        "name": app.title,
        "version": "v1",
        "base_url": "/v1",
        "docs_url": "/docs",
        "openapi_url": "/openapi.json",
        "authentication": {"header": "x-api-key", "required": bool(API_KEYS)},
        "endpoints": [
            f"{m} {r.path}" for r in app.routes if getattr(r, "include_in_schema", False) for m in sorted(r.methods - {"HEAD"})
        ],
        "sources": SOURCES,
    }


@app.get("/health", tags=["meta"])
def health(con: sqlite3.Connection = Depends(db)) -> dict:
    meta = {r["key"]: r["value"] for r in con.execute("SELECT key, value FROM meta")}
    return {
        "status": "ok",
        "built_at": meta.get("built_at"),
        "source_snapshot": meta.get("source_snapshot"),
        "stats": json.loads(meta.get("stats", "{}")),
        "sources": SOURCES,
    }


# --------------------------------------------------------------------------- products

v1 = Depends(require_key)


@app.get("/v1/products/search", tags=["products"], dependencies=[v1], response_model=ProductSearchResponse, responses=ERRORS)
def search_products(
    q: str = Query(..., min_length=1, description="Brand, company and/or product name words; last word matches as a prefix"),
    limit: int = Query(10, ge=1, le=50),
    con: sqlite3.Connection = Depends(db),
) -> dict:
    rows = con.execute(
        """SELECT p.* FROM products_fts f JOIN products p ON p.id = f.product_id
           WHERE products_fts MATCH ?
           -- complete records first: an ingredient list, then an image, then text relevance
           ORDER BY (p.ingredient_count > 0) DESC, (p.image_url IS NOT NULL) DESC, bm25(products_fts, 0, 1.0, 2.0)
           LIMIT ?""",
        (fts_query(q), limit),
    ).fetchall()
    return {"data": [product_summary(r) for r in rows]}


@app.get("/v1/products", tags=["products"], dependencies=[v1], response_model=ProductPage, responses=ERRORS)
def list_products(
    brand: str | None = Query(None, description="Exact brand, case-insensitive"),
    category: str | None = Query(None, description="Category tag, e.g. 'shampoos', 'facial-creams', 'sunscreen'"),
    country: str | None = Query(None, description="Country tag, e.g. 'france', 'united-states'"),
    has_ingredient: str | None = Query(None, description="Comma-separated ingredient ids that must all be present"),
    without_ingredient: str | None = Query(None, description="Comma-separated ingredient ids that must be absent"),
    has_eu_status: str | None = Query(None, description=f"Comma-separated EU statuses; product must contain an ingredient with any of them: {', '.join(EU_STATUSES)}"),
    without_eu_status: str | None = Query(None, description=f"Comma-separated EU statuses to exclude: {', '.join(EU_STATUSES)}"),
    has_ingredients_list: bool | None = Query(None, description="Only products with (true) or without (false) an ingredient list. "
                                              "Defaults to true when a without_* filter is used."),
    has_image: bool | None = Query(None),
    source: str | None = Query(None, description=f"Comma-separated sources: {', '.join(PRODUCT_SOURCES)}"),
    discontinued: bool | None = Query(None, description="Only discontinued (true) or current (false) products"),
    limit: int = Query(20, ge=1, le=100),
    cursor: int | None = Query(None, ge=0, description="next_cursor from the previous page"),
    con: sqlite3.Connection = Depends(db),
) -> dict:
    where, args = [], []
    if brand:
        where.append("p.brand_norm = ?")
        args.append(norm(brand))
    if category:
        where.append("p.id IN (SELECT product_id FROM product_categories WHERE category = ?)")
        args.append(category.lower())
    if country:
        where.append("p.id IN (SELECT product_id FROM product_countries WHERE country = ?)")
        args.append(country.lower())
    for ing in split_csv(has_ingredient):
        where.append("p.id IN (SELECT product_id FROM product_ingredients WHERE ingredient_id = ?)")
        args.append(ing)
    for ing in split_csv(without_ingredient):
        where.append("p.id NOT IN (SELECT product_id FROM product_ingredients WHERE ingredient_id = ?)")
        args.append(ing)
    for value, op in ((has_eu_status, "IN"), (without_eu_status, "NOT IN")):
        statuses = split_csv(value)
        if bad := [s for s in statuses if s not in EU_STATUSES]:
            raise HTTPException(400, f"unknown eu status {bad}; expected one of {list(EU_STATUSES)}")
        if statuses:
            marks = ",".join("?" * len(statuses))
            where.append(f"""p.id {op} (SELECT pi.product_id FROM product_ingredients pi
                             JOIN ingredient_regulations r ON r.ingredient_id = pi.ingredient_id
                             WHERE r.status IN ({marks}))""")
            args.extend(statuses)
    if has_ingredients_list is None and (without_ingredient or without_eu_status):
        # A product with no ingredient list would pass every "without" filter; "free from X" needs a list.
        has_ingredients_list = True
    if has_ingredients_list is not None:
        where.append("p.ingredient_count > 0" if has_ingredients_list else "p.ingredient_count = 0")
    if has_image is not None:
        where.append("p.image_url IS NOT NULL" if has_image else "p.image_url IS NULL")
    sources = split_csv(source)
    if bad := [x for x in sources if x not in PRODUCT_SOURCES]:
        raise HTTPException(400, f"unknown source {bad}; expected one of {list(PRODUCT_SOURCES)}")
    if sources:
        where.append(f"p.source IN ({','.join('?' * len(sources))})")
        args.extend(sources)
    if discontinued is not None:
        where.append("p.discontinued = ?")
        args.append(int(discontinued))
    if cursor is not None:
        where.append("p.rowid > ?")
        args.append(cursor)
    sql = "SELECT p.rowid AS _rowid, p.* FROM products p"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY p.rowid LIMIT ?"
    rows = con.execute(sql, [*args, limit + 1]).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    return {"data": [product_summary(r) for r in rows], "next_cursor": rows[-1]["_rowid"] if more else None}


@app.get("/v1/products/barcode/{barcode}", tags=["products"], dependencies=[v1], response_model=Product, responses=ERRORS)
def product_by_barcode(barcode: str, con: sqlite3.Connection = Depends(db)) -> dict:
    digits = re.sub(r"\D", "", barcode)
    if not digits:
        raise HTTPException(400, "barcode must contain digits (GTIN/EAN/UPC)")
    # UPC-A (12) and EAN-13 with a leading 0 are the same GTIN: compare without leading zeros.
    r = con.execute(
        """SELECT p.* FROM product_barcodes b JOIN products p ON p.id = b.product_id
           WHERE b.barcode_norm = ? ORDER BY p.ingredient_count DESC LIMIT 1""",
        (digits.lstrip("0") or "0",),
    ).fetchone()
    if not r:
        raise HTTPException(404, f"no product with barcode {barcode}")
    return product_full(con, r)


class BatchRequest(BaseModel):
    ids: list[str] = Field(..., min_length=1, max_length=50)


@app.post("/v1/products/batch", tags=["products"], dependencies=[v1], response_model=BatchResponse, responses=ERRORS)
def products_batch(body: BatchRequest, con: sqlite3.Connection = Depends(db)) -> dict:
    ids = list(dict.fromkeys(body.ids))
    marks = ",".join("?" * len(ids))
    found = {r["id"]: r for r in con.execute(f"SELECT * FROM products WHERE id IN ({marks})", ids)}
    return {
        "data": [product_full(con, found[i]) for i in ids if i in found],
        "not_found": [i for i in ids if i not in found],
    }


@app.get("/v1/products/{product_id}", tags=["products"], dependencies=[v1], response_model=Product, responses=ERRORS)
def get_product(product_id: str, con: sqlite3.Connection = Depends(db)) -> dict:
    r = con.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    if not r:
        raise HTTPException(404, f"no product with id {product_id}")
    return product_full(con, r)


# --------------------------------------------------------------------------- ingredients

@app.get("/v1/ingredients/search", tags=["ingredients"], dependencies=[v1], response_model=IngredientSearchResponse, responses=ERRORS)
def search_ingredients(
    q: str = Query(..., min_length=1, description="INCI name, synonym or translation; last word matches as a prefix"),
    limit: int = Query(10, ge=1, le=50),
    con: sqlite3.Connection = Depends(db),
) -> dict:
    exact = con.execute(
        "SELECT i.* FROM ingredient_names n JOIN ingredients i ON i.id = n.ingredient_id WHERE n.name_norm = ?", (norm(q),)
    ).fetchone()
    rows = con.execute(
        """SELECT i.* FROM ingredients_fts f JOIN ingredients i ON i.id = f.ingredient_id
           WHERE ingredients_fts MATCH ? ORDER BY i.product_count DESC, bm25(ingredients_fts) LIMIT ?""",
        (fts_query(q), limit),
    ).fetchall()
    ordered = ([exact] if exact else []) + [r for r in rows if not exact or r["id"] != exact["id"]]
    return {"data": [ingredient_summary(r) for r in ordered[:limit]]}


@app.get("/v1/ingredients/{ingredient_id}", tags=["ingredients"], dependencies=[v1], response_model=Ingredient, responses=ERRORS)
def get_ingredient(ingredient_id: str, con: sqlite3.Connection = Depends(db)) -> dict:
    r = con.execute("SELECT * FROM ingredients WHERE id = ?", (ingredient_id,)).fetchone()
    if not r:
        raise HTTPException(404, f"no ingredient with id {ingredient_id}")
    regs = regulations_for(con, [r["id"]]).get(r["id"], [])
    return {
        **ingredient_summary(r),
        "cosing_ref": r["cosing_ref"],
        "einecs": r["einecs"],
        "inn_name": r["inn_name"],
        "description": r["description"],
        "restriction": r["restriction"],
        "wikidata": r["wikidata"],
        "synonyms": json.loads(r["synonyms"]),
        "eu_status": sorted({g["status"] for g in regs}),
        "eu_regulations": regs,
        "source": r["source"],
    }
