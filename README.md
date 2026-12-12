# Open Beauty Catalog API

A skincare & cosmetics product and ingredient API built entirely from open data:
products with on-label ingredient lists (EU/global from Open Beauty Facts, US OTC products from
FDA drug labels, US brands from California's Safe Cosmetics Program), an INCI ingredient
dictionary, and EU regulatory status for each ingredient. Same endpoint shape as a commercial beauty-data API, none of its data.

## Run it

```bash
./download.sh                 # ~160 MB of open data into data/raw (already done in this folder)
uv run python etl.py          # builds data/beauty.sqlite (~210 MB) in ~15 s
uv run uvicorn app:app        # http://127.0.0.1:8000/docs
uv run pytest -q              # end-to-end tests against the built catalog
uv run pytest -q test_small_catalog.py   # tests on a tiny built-in catalog, no download needed
```

Set `BEAUTY_API_KEYS="k1,k2"` to require an `x-api-key` header on `/v1` routes.

**Field reference and 12 worked use cases** (barcode scanning, free-from filters, US sunscreen
actives, EU compliance screening, routine analysis, ...): [docs/products.md](docs/products.md).
The same field descriptions are in the OpenAPI schema at `/docs`.

## Endpoints

| Method | Path | What it does |
|---|---|---|
| GET | `/` , `/health` | Discovery, build stats, sources and licenses |
| GET | `/v1/products/search?q=` | Brand, company and name search, last word is a prefix (autocomplete) |
| GET | `/v1/products` | Filter: `brand`, `category`, `country`, `source`, `has_ingredient`, `without_ingredient`, `has_eu_status`, `without_eu_status`, `has_ingredients_list`, `has_image`, `discontinued`; cursor pagination |
| GET | `/v1/products/{id}` | Full product: ordered ingredients (`kind: active/inactive` on US drug labels), each linked to the dictionary with EU status, `eu_flags`, `reported_chemicals` (California), `sources` and `source_urls` |
| GET | `/v1/products/barcode/{barcode}` | GTIN/EAN/UPC lookup across every barcode a product has (UPC-A and EAN-13 with a leading 0 are the same) |
| POST | `/v1/products/batch` | Up to 50 ids in one call, with `not_found` |
| GET | `/v1/ingredients/search?q=` | INCI name, synonym or translation; exact match first |
| GET | `/v1/ingredients/{id}` | CosIng ref, CAS/EC, functions, description, EU annex entries with max concentration and warnings |

Example: fragrance-free facial creams with niacinamide and no EU-listed preservatives

```
/v1/products?category=facial-creams&has_ingredient=niacinamide&without_ingredient=parfum&without_eu_status=preservative
```

US sunscreens without oxybenzone, from FDA labels

```
/v1/products?source=openfda&category=sunscreen&without_ingredient=benzophenone-3
```

## What's in it (snapshot 2026-12-03)

| | |
|---|---|
| Products | **103,070** in total: 33,783 with ingredient lists, 58,196 with barcodes, 20,976 with images |
| • Open Beauty Facts | 54,839 (global, mostly EU), with images |
| • openFDA OTC labels | 11,259 US sunscreens, acne, antiperspirant, anti-dandruff, toothpaste and skin-protectant products, plus 149 labels merged into Open Beauty Facts products by barcode |
| • California CSCP | 36,972 US products (brand, company, category, reported chemicals) |
| Ingredients | 22,286 dictionary entries (CosIng-derived) + 757 frequent label names not in it (`verified: false`) |
| Label items resolved to an ingredient | 91% |
| Ingredients with EU annex entries | 770 |

## Sources and licenses

| Source | Used for | License |
|---|---|---|
| [Open Beauty Facts](https://world.openbeautyfacts.org) product dump | Products, ingredient lists, images | ODbL 1.0 (database), images CC BY-SA 3.0 |
| Open Beauty Facts ingredient taxonomy | INCI dictionary, CosIng refs, CAS, functions | ODbL 1.0 |
| [EU CosIng](https://ec.europa.eu/growth/tools-databases/cosing/) Annexes II–VI, Reg. (EC) 1223/2009 | Prohibited / restricted / colorant / preservative / UV-filter status | Reuse under Commission Decision 2011/833/EU, with acknowledgement |
| [openFDA drug labels](https://open.fda.gov/apis/drug/label/) (`fetch_openfda.py`) | US OTC products: UPCs, active + inactive ingredients | Public domain (CC0) |
| [California Chemicals in Cosmetics](https://data.chhs.ca.gov/dataset/chemicals-in-cosmetics) (CDPH) | US brands, products, categories, reported hazardous chemicals | California open data; file last updated Sept 2023 |

**ODbL is share-alike.** If you publicly use a database derived from this (including this
SQLite file), you must attribute Open Beauty Facts and offer the derived database under ODbL.
Your app's code and its own data stay yours. `/health` and `/` carry the attribution.

## How the pipeline works

1. **Dictionary**: every taxonomy entry becomes an ingredient (slug id like `glycerin`); its INCI
   name, translations, INN name and a few everyday aliases (`water` → `aqua`, `fragrance` → `parfum`)
   go into a name index.
2. **EU status**: each CosIng annex row is linked to dictionary entries by glossary name, or by CAS
   when the row has exactly one CAS number and its text also names the ingredient (a wrong CAS in
   the dictionary can't create a false link). Annex II rows that ban a substance only in some form
   ("if it contains > 0.1 % butadiene", "when used in hair dye", "(nano)") get
   `prohibited_conditional`, not `prohibited`.
3. **Products**: ingredient text is split on top-level commas (not `1,2-hexanediol`), "may contain"
   sections are flagged, and each item is matched by its full name, then without the parenthetical,
   then the parenthetical alone. Label names seen in 15+ products that the dictionary lacks become
   `label-*` ingredients so they are filterable.
4. **openFDA**: only labels whose purpose is sunscreen, acne, antiperspirant, dandruff, anticavity
   or skin/lip protectant are kept (sanitizers, antiseptics, pain relief, antifungals are dropped).
   Actives come from FDA's clean substance names with the strength found in the label text, then
   inactives in label order. Brand is the longest leading run of name words that is a known brand
   from the other sources (`Neutrogena`, `Dove`), else the manufacturer. A label whose UPC is already
   an Open Beauty Facts product enriches that product instead of duplicating it.
5. **California CSCP**: one product per CDPH id. Its chemicals go to `reported_chemicals`, never to
   `ingredients`, because they are only the listed hazardous chemicals the maker had to report.

## Limits compared to a paid catalog

- **Coverage**: ~103k products vs ~430k, and only ~34k have a full ingredient list. Open Beauty
  Facts is crowd-sourced and skews European; US coverage with full lists is limited to OTC drug
  products (sunscreens etc.), since ordinary US cosmetics have no public ingredient registry.
- **California records are thin**: no barcode, no image, no full list, often one row per product
  line with shades collapsed, and the file has not been refreshed since Sept 2023. They are not
  deduplicated against the other sources (no shared key). Use `source=` to include or exclude them.
- **No comedogenic or irritancy ratings.** There is no open, authoritative dataset for them; the
  commonly quoted scales come from small 1980s studies and copyrighted compilations.
- **Data quality**: crowd-entered names, brands and categories are inconsistent (e.g. a product
  named just "cerave"). Search ranks complete records first but does not dedupe.
- **EU status is entry-level**: a link means "this ingredient appears in this annex entry"; read
  `substance`, `product_type`, `max_concentration` and `matched_by` before treating it as a verdict.
  Group entries (e.g. cyclomethicone ↔ D4) are approximate.
- **Images** point at Open Beauty Facts' CDN; cache or mirror them under CC BY-SA if you ship them.

## Ways to grow it

- Fuzzy-match California products to barcoded records by brand + normalized name.
- FDA's Cosmetics Direct product listings (MoCRA) if FDA publishes them as open data.
- Contribute fixes back to Open Beauty Facts so the next dump is better for everyone.
