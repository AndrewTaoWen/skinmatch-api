# Products: schema and use cases

Everything here is live in the OpenAPI schema too: run the API and open `/docs`, where every field
below carries the same description (they come from [`schemas.py`](../schemas.py)).

- [The three objects](#the-three-objects)
- [Product fields](#product-fields)
- [Ingredient list items](#ingredient-list-items)
- [EU status values](#eu-status-values)
- [What each source fills in](#what-each-source-fills-in)
- [Use cases](#use-cases)
- [Pagination and errors](#pagination-and-errors)
- [Querying the SQLite file directly](#querying-the-sqlite-file-directly)

## The three objects

| Object | Returned by | What it is |
|---|---|---|
| `ProductSummary` | `GET /v1/products/search`, `GET /v1/products` | Light record for lists: name, brand, image, categories, ingredient count |
| `Product` | `GET /v1/products/{id}`, `GET /v1/products/barcode/{barcode}`, `POST /v1/products/batch` | Everything in the summary plus the ordered ingredient list, EU flags, barcodes, provenance |
| `Ingredient` | `GET /v1/ingredients/{id}` (`IngredientSummary` from search) | One INCI ingredient: identifiers, functions, EU annex entries with limits |

A full product, trimmed (the real one has 24 ingredients):

```json
{
  "id": "3600550880687",
  "name": "Crème riche apaisante pro-tolérance",
  "brand": "Mixa",
  "company": null,
  "source": "openbeautyfacts",
  "quantity": "50 ml",
  "image_url": "https://images.openbeautyfacts.org/images/products/360/055/088/0687/front_fr.7.400.jpg",
  "categories": ["face", "facial-creams"],
  "ingredient_count": 24,
  "discontinued": false,
  "barcodes": ["3600550880687"],
  "lang": "fr",
  "countries": ["france"],
  "labels": ["hypoallergenic", "non-comedogene", "sans-conservateurs", "without-paraben", "without-perfume"],
  "ingredients_text": "AQUA/WATER, SQUALANE, PROPANEDIOL, ... ISOBUTANE, POLOXAMER 338, SODIUM HYALURONATE, T-BUTYL ALCOHOL, TOCOPHEROL.",
  "ingredients": [
    {
      "position": 1, "text": "AQUA/WATER", "may_contain": false, "kind": null,
      "ingredient": {"id": "aqua", "inci_name": "AQUA", "functions": ["solvent"], "eu_status": [], "verified": true}
    },
    {
      "position": 20, "text": "ISOBUTANE", "may_contain": false, "kind": null,
      "ingredient": {"id": "isobutane", "inci_name": "ISOBUTANE", "functions": ["propellant"],
                     "eu_status": ["prohibited_conditional"], "verified": true}
    }
  ],
  "ingredient_match_rate": 1.0,
  "eu_flags": {"prohibited_conditional": ["isobutane"], "restricted": ["bht"]},
  "reported_chemicals": [],
  "last_modified": 1488796670,
  "sources": ["openbeautyfacts"],
  "source_urls": {"openbeautyfacts": "https://world.openbeautyfacts.org/product/3600550880687"}
}
```

## Product fields

`ProductSummary` fields are the first ten; `Product` adds the rest.

| Field | Type | Meaning |
|---|---|---|
| `id` | string | The barcode as published (Open Beauty Facts, FDA labels with a UPC), else `fda-<DailyMed set id>` or `ca-<CDPH id>`. Stable across rebuilds of the same source data. |
| `name` | string | Product name as captured. Crowd-entered names can be short ("cerave"). |
| `brand` | string \| null | Brand. For FDA labels it is the known brand at the start of the name (`Neutrogena`), else the manufacturer. |
| `company` | string \| null | Manufacturer or labeler (FDA, California). Null for Open Beauty Facts. |
| `source` | `openbeautyfacts` \| `openfda` \| `ca_cscp` | Where the record came from. |
| `quantity` | string \| null | Net content as written (`"50 ml"`). Not parsed. |
| `image_url` | string \| null | 400 px front image on the Open Beauty Facts CDN (CC BY-SA). Only Open Beauty Facts records have one. |
| `categories` | string[] | Lowercase slug tags. Filter with `?category=`. Common ones: `facial-creams`, `shampoos`, `sunscreen`, `toothpaste`, `antiperspirant`, `acne-treatment`, `otc-drug`, and California's `makeup-products-non-permanent`, `nail-products`. |
| `ingredient_count` | int | Items on the ingredient list. `0` means there is no list, not an empty product. |
| `discontinued` | bool | California only: the maker reported it discontinued. Always `false` elsewhere. |
| `barcodes` | string[] | Every GTIN as 13 digits (a 12-digit UPC-A gains a leading `0`). FDA products can have several. Empty when unknown. |
| `lang` | string \| null | Language of the label text (`fr`, `en`, ...). |
| `countries` | string[] | Where it is sold, slug tags (`france`, `united-states`). |
| `labels` | string[] | Claims and certifications from the packaging (`vegan`, `without-perfume`). Open Beauty Facts only; claims, not verified facts. |
| `ingredients_text` | string \| null | Raw text the list was parsed from. FDA labels read `Active: ... Inactive: ...`. |
| `ingredients` | `ProductIngredient[]` | The parsed list, in label order. See below. |
| `ingredient_match_rate` | float \| null | Share of items resolved to a dictionary ingredient (0–1). Null without a list. Use it as a confidence signal. |
| `eu_flags` | object | EU status → ids of this product's ingredients with that status, e.g. `{"preservative": ["phenoxyethanol"]}`. Empty object = nothing listed in Annexes II–VI. |
| `reported_chemicals` | `ReportedChemical[]` | California only: hazardous chemicals the maker reported (`chemical`, `cas`, `ingredient_id`, `reported_at`, `removed_at`). Not a full list. |
| `last_modified` | int \| null | Unix time the source record last changed. |
| `sources` | string[] | Every source that contributed. An FDA label with the same UPC enriches an Open Beauty Facts product: `["openbeautyfacts", "openfda"]`. |
| `source_urls` | object | Source → page for this product (Open Beauty Facts page, DailyMed label). Link to these when you show data. |

## Ingredient list items

Each entry of `ingredients`:

| Field | Type | Meaning |
|---|---|---|
| `position` | int | 1-based position on the label. EU and US rules list ingredients above 1% in descending concentration, so position is a rough strength signal. |
| `text` | string | The item exactly as on the label (`"Aqua (Water)"`, `"Zinc Oxide 15%"`). |
| `may_contain` | bool | Listed after a "may contain" / `[+/-]` marker: shade-dependent colorants in makeup. |
| `kind` | `active` \| `inactive` \| null | FDA drug labels only. Actives carry their strength in `text`. |
| `ingredient` | `IngredientRef` \| null | The dictionary match, or null when unmatched (about 9% of items). |

`IngredientRef`:

| Field | Meaning |
|---|---|
| `id` | Ingredient id. Use it in `/v1/ingredients/{id}`, `has_ingredient=` and `without_ingredient=`. |
| `inci_name` | Standard INCI name (`BUTYL METHOXYDIBENZOYLMETHANE` for avobenzone). |
| `functions` | CosIng functions: `humectant`, `preservative`, `uv-filter`, `emollient`, ... |
| `eu_status` | All EU statuses of the ingredient (see below). |
| `verified` | `true` = from the CosIng-derived dictionary. `false` = a name seen on 15+ labels but not in the dictionary; its id starts with `label-` and it has no functions or EU data. |

## EU status values

From the annexes of EU Cosmetics Regulation (EC) 1223/2009. An ingredient can have several.

| Status | Annex | Meaning | Example ids |
|---|---|---|---|
| `prohibited` | II | Banned in cosmetics sold in the EU | `butylphenyl-methylpropional` (Lilial), `zinc-pyrithione` |
| `prohibited_conditional` | II | Banned only in some form, purity or use: "if it contains > 0.1% butadiene", "(nano)", "when used in hair dye" | `isobutane`, `butane`, `styrene-acrylates-copolymer` |
| `restricted` | III | Allowed with limits on concentration, product type or labelling (includes the 26 fragrance allergens) | `limonene`, `linalool`, `salicylic-acid` |
| `colorant` | IV | Approved colorant, possibly with conditions | `ci-77891`, `ci-19140` |
| `preservative` | V | Approved preservative with a maximum concentration | `phenoxyethanol` (1.0%), `sodium-benzoate` |
| `uv_filter` | VI | Approved UV filter with a maximum concentration | `octocrylene`, `butyl-methoxydibenzoylmethane` |

A status says the ingredient appears in an annex entry. Before showing a verdict, read the entry in
`GET /v1/ingredients/{id}` → `eu_regulations`: its `substance`, `product_type`,
`max_concentration`, `warnings` and `matched_by` (`name` or `cas`). Products don't state
concentrations, so the API can't tell whether a product exceeds a limit.

## What each source fills in

| Field | Open Beauty Facts (54,839) | openFDA OTC labels (11,259) | California CSCP (36,972) |
|---|---|---|---|
| `id` | barcode | UPC, or `fda-<set id>` | `ca-<CDPH id>` |
| `barcodes` | 1 | 0–many (UPC) | none |
| `brand` / `company` | brand / – | brand (detected) / manufacturer | brand / company |
| `image_url` | ~38% | – | – |
| `ingredients` | ~41% have a list | almost all, with `kind` | – |
| `reported_chemicals` | – | – | yes |
| `labels` (claims) | yes | – | – |
| `discontinued` | – | – | yes |
| Countries | mostly EU, especially France | United States | United States |
| Freshness | daily dump | live openFDA | file from Sept 2023 |

## Use cases

Base URL in the examples is `http://127.0.0.1:8000`. If `BEAUTY_API_KEYS` is set, add `-H "x-api-key: <key>"`.

### 1. Scan a barcode in a shopping app

```bash
curl http://127.0.0.1:8000/v1/products/barcode/3600550880687
```

Returns a full `Product`. UPC-A and EAN-13 forms of the same code both work (`0`-prefix is ignored),
and every barcode an FDA product carries is searchable. Show `name`, `brand`, `image_url`, the
`ingredients` list, and `eu_flags` as badges. A `404` with `"code": "not_found"` means the product
isn't in the open data yet.

### 2. Search as the user types

```bash
curl "http://127.0.0.1:8000/v1/products/search?q=la%20roche%20eff&limit=5"
```

Every word must match the name, brand or company, and the last word matches as a prefix, so
`la roche eff` finds La Roche-Posay *Effaclar* products. Records with an ingredient list and an
image rank first. Results are `ProductSummary`. Fetch the full product when the user picks one.

### 3. "Free-from" filters: fragrance-free, preservative-free

Facial creams with niacinamide, no fragrance, and no EU-listed preservative:

```bash
curl "http://127.0.0.1:8000/v1/products?category=facial-creams&has_ingredient=niacinamide&without_ingredient=parfum&without_eu_status=preservative"
```

- `has_ingredient` takes ingredient ids, comma-separated, all required.
- `without_ingredient` excludes any product listing one of them.
- `without_eu_status=preservative` excludes products with any Annex V preservative.
- Any `without_*` filter also limits results to products that have an ingredient list. A product
  with no list can't be shown to be free of anything. Pass `has_ingredients_list=false` to override.
- "Fragrance", "Parfum", "Perfume" and "Fragrance (Parfum)" on labels all resolve to `parfum`, and
  "Flavor" to `aroma`.

Use [use case 8](#8-resolve-any-name-a-user-types-to-an-ingredient-id) to turn the words a user
types ("fragrance") into ids (`parfum`).

### 4. Find products with a specific active ingredient

```bash
curl "http://127.0.0.1:8000/v1/products?has_ingredient=salicylic-acid&category=acne-treatment"
curl "http://127.0.0.1:8000/v1/products?has_ingredient=sodium-hyaluronate,niacinamide"
```

Combine with `brand=`, `country=` or `has_image=true` to narrow it down. Ordering is by catalog
order, not relevance. Use `position` in each product's list as a rough strength signal.

### 5. Pick a US sunscreen by its active ingredients

Mineral-only (zinc oxide, no oxybenzone or octinoxate) US sunscreens from FDA labels:

```bash
curl "http://127.0.0.1:8000/v1/products?source=openfda&category=sunscreen&has_ingredient=zinc-oxide&without_ingredient=benzophenone-3,ethylhexyl-methoxycinnamate"
```

In a product from this source, the actives come first with `kind: "active"` and their strength in `text`:

```json
{"position": 1, "text": "Avobenzone 3%", "kind": "active",
 "ingredient": {"id": "butyl-methoxydibenzoylmethane", "inci_name": "BUTYL METHOXYDIBENZOYLMETHANE",
                "functions": ["uv-absorber", "uv-filter"], "eu_status": ["uv_filter"], "verified": true}}
```

US names map to INCI ids: avobenzone → `butyl-methoxydibenzoylmethane`, oxybenzone →
`benzophenone-3`, octinoxate → `ethylhexyl-methoxycinnamate`, octisalate → `ethylhexyl-salicylate`.
`source_urls.openfda` links to the official DailyMed label.

### 6. EU compliance screening

Products sold in the US that list an ingredient banned in the EU, e.g. for an import check:

```bash
curl "http://127.0.0.1:8000/v1/products?has_eu_status=prohibited&country=united-states"
```

Then read each product's `eu_flags.prohibited`. Real results include a cleanser listing
`butylphenyl-methylpropional` (Lilial, banned in the EU since 2022) and a moisturizer listing
`cyclomethicone`. Use `prohibited_conditional` as a "check the form or grade" warning, not a ban.
For the legal detail, fetch the ingredient (next use case).

### 7. Explain an ingredient

```bash
curl http://127.0.0.1:8000/v1/ingredients/phenoxyethanol
```

```json
{
  "id": "phenoxyethanol", "inci_name": "PHENOXYETHANOL", "functions": ["preservative"],
  "cas": "122-99-6", "einecs": "204-589-7", "cosing_ref": "36522", "product_count": 8176,
  "description": "2-Phenoxyethanol", "synonyms": ["phénoxyéthanol"], "verified": true,
  "eu_status": ["preservative"],
  "eu_regulations": [{"annex": "V", "status": "preservative", "reference_number": "29",
                      "substance": "2-Phenoxyethanol", "max_concentration": "1.0%", "matched_by": "name", "...": "..."}]
}
```

Good for an ingredient page or tooltip: what it does (`functions`), how common it is
(`product_count`), and the EU limit and label warnings (`eu_regulations`).

### 8. Resolve any name a user types to an ingredient id

```bash
curl "http://127.0.0.1:8000/v1/ingredients/search?q=water"            # -> aqua
curl "http://127.0.0.1:8000/v1/ingredients/search?q=FD%26C%20Yellow%20No.%205"   # -> ci-19140
curl "http://127.0.0.1:8000/v1/ingredients/search?q=hyaluro"          # -> sodium-hyaluronate, hyaluronic-acid, ...
```

An exact match on any known name (INCI, INN, translations, US color names, everyday aliases like
"fragrance") comes first. After that, results are prefix matches ordered by how many products use
them. Use the `id` in filters.

### 9. Analyze a user's shelf or routine

Fetch up to 50 products in one call, then compare them in your app:

```bash
curl -X POST http://127.0.0.1:8000/v1/products/batch \
  -H "content-type: application/json" \
  -d '{"ids": ["3600550880687", "fda-bfb1fdbe-883f-4d1d-9131-a46da9827788", "nope"]}'
```

`data` holds the found products in request order, and `not_found` lists the rest (`["nope"]`). For example,
find the ingredients that appear in more than one product, or count how many products bring a
fragrance allergen:

```python
import collections, httpx

shelf = httpx.post("http://127.0.0.1:8000/v1/products/batch", json={"ids": ids}).json()["data"]
seen = collections.defaultdict(list)
for p in shelf:
    for item in p["ingredients"]:
        if item["ingredient"]:
            seen[item["ingredient"]["id"]].append(p["name"])
repeated = {ing: names for ing, names in seen.items() if len(names) > 1}
allergens = {ing for p in shelf for ing in p["eu_flags"].get("restricted", [])}
```

The API has no rules for which ingredients should not be combined (e.g. retinoids with acids).
That is a product decision to make in your app, using these ingredient ids.

### 10. Browse a brand's catalog

```bash
curl "http://127.0.0.1:8000/v1/products?brand=cerave&has_ingredients_list=true&limit=50"
curl "http://127.0.0.1:8000/v1/products?brand=cerave&has_ingredients_list=true&limit=50&cursor=<next_cursor>"
```

`brand` is exact and case-insensitive (`cerave` = `CeraVe`). Crowd data may have duplicates of the same
product (different barcodes or regional versions). Group by normalized `name` if you need one row per product.

### 11. US products with reported hazardous chemicals (California)

```bash
curl "http://127.0.0.1:8000/v1/products?source=ca_cscp&brand=NYX&discontinued=false"
curl http://127.0.0.1:8000/v1/products/ca-2426
```

```json
"reported_chemicals": [
  {"chemical": "Titanium dioxide", "cas": "13463-67-7", "ingredient_id": "titanium-dioxide",
   "reported_at": "10/06/2009", "removed_at": null}
]
```

These are chemicals listed as causing cancer or reproductive harm that the maker had to report.
Titanium dioxide is listed only as an airborne powder, which is why so many makeup products report it.
Show these as disclosures, not as an ingredient list (`ingredients` is empty for these records). A
`removed_at` date means the maker reported reformulating.

### 12. Show provenance and confidence

Every `Product` carries what you need to credit the source and judge the data:

- `sources` and `source_urls`: credit and link to Open Beauty Facts / DailyMed / CDPH. Open Beauty
  Facts data is ODbL, so attribution is required.
- `ingredient_match_rate`: below ~0.8, show the raw `text` alongside matched names.
- `ingredient.verified: false`: the name is real label text but has no dictionary data. Don't
  present it as "safe" or "unknown risk", only as unanalyzed.
- `GET /health` gives dataset-level counts and the build date for an "About the data" page.

## Pagination and errors

- `GET /v1/products` pages with a cursor: pass the response's `next_cursor` as `?cursor=`. It is
  `null` on the last page. `limit` is 1–100 (default 20). Results keep a stable catalog order.
- Search endpoints take `limit` 1–50 and don't page.
- Errors are always `{"error": {"code": ..., "message": ...}}`:

| HTTP | `code` | When |
|---|---|---|
| 400 | `bad_request` | Unknown `source` or EU status value, a query with no letters or digits |
| 401 | `unauthorized` | Keys are configured and `x-api-key` is missing or wrong |
| 404 | `not_found` | Unknown product id, barcode or ingredient id |
| 422 | (FastAPI detail) | Wrong parameter type, a `limit` out of range, a batch over 50 ids |

## Querying the SQLite file directly

`data/beauty.sqlite` (built by `etl.py`) is a plain SQLite file. The API is a thin layer over it:

| Table | One row per |
|---|---|
| `products` | product (`categories`, `countries`, `labels`, `sources`, `source_urls` are JSON) |
| `product_barcodes` | product × barcode (`barcode_norm` has no leading zeros) |
| `product_ingredients` | product × label item (`position`, `raw_text`, `ingredient_id`, `may_contain`, `kind`) |
| `product_reported_chemicals` | California product × reported chemical |
| `product_categories`, `product_countries` | product × tag |
| `ingredients` | dictionary ingredient (`source` = `cosing` or `label`) |
| `ingredient_names` | known name (normalized) → ingredient id |
| `ingredient_regulations` | ingredient × EU annex entry |
| `products_fts`, `ingredients_fts` | full-text indexes used by search |
| `meta` | build time, source snapshot date, stats |

For example, the 10 most common preservatives in facial creams:

```sql
SELECT pi.ingredient_id, COUNT(*) AS products
FROM product_ingredients pi
JOIN product_categories c ON c.product_id = pi.product_id AND c.category = 'facial-creams'
JOIN ingredient_regulations r ON r.ingredient_id = pi.ingredient_id AND r.status = 'preservative'
GROUP BY 1 ORDER BY 2 DESC LIMIT 10;
```
