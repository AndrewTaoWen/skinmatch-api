"""Build data/beauty.sqlite from open data.

Sources (see README for licenses):
  - Open Beauty Facts product dump      data/raw/openbeautyfacts-products.jsonl.gz
  - openFDA OTC drug labels             data/raw/openfda_otc_labels.jsonl.gz       (fetch_openfda.py)
  - California Safe Cosmetics Program   data/raw/ca_cscp_chemicals_in_cosmetics.csv
  - Open Beauty Facts ingredient taxonomy data/raw/obf_ingredients_taxonomy.json  (INCI names, CosIng refs)
  - EU CosIng Annexes II-VI             data/raw/cosing_annex_*.csv

Run:  uv run python etl.py
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import re
import sqlite3
import sys
import time
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RAW = ROOT / "data" / "raw"
DB_PATH = ROOT / "data" / "beauty.sqlite"

ANNEXES = {
    "II": "prohibited",
    "III": "restricted",
    "IV": "colorant",
    "V": "preservative",
    "VI": "uv_filter",
}

# Annex II entries that ban a substance only in some form, use or purity ("Butane, if it contains
# > 0.1 % butadiene", "... when used as a substance in hair dye products", "(nano)").
CONDITIONAL_RE = re.compile(
    r"if (it|they) contains?|except|unless|when used|other than|\(nano\)|in hair dye|for use in|containing|impurit",
    re.I,
)
# Entries that name a class by example ("Furocoumarines (e.g. ...)") list members, not the entry itself.
EXAMPLE_RE = re.compile(r"\be\.\s?g\.", re.I)

# Everyday label words that are not INCI names, mapped to the INCI entry they stand for.
ALIASES = {
    "water": "aqua", "purified water": "aqua", "deionized water": "aqua", "demineralized water": "aqua",
    "distilled water": "aqua", "aqua water": "aqua", "eau": "aqua", "water aqua eau": "aqua",
    "aqua water eau": "aqua", "aqua eau": "aqua", "water eau": "aqua",
    "perfume": "parfum", "fragrance": "parfum", "parfum fragrance": "parfum",
    # US drug-label (USAN) names
    "vitamin e": "tocopherol", "pyrithione zinc": "zinc-pyrithione", "ensulizole": "phenylbenzimidazole-sulfonic-acid",
    "aluminium chlorohydrate": "aluminum-chlorohydrate", "white petrolatum": "petrolatum",
    "fragrance parfum": "parfum", "titanium dioxide ci 77891": "titanium-dioxide",
    "flavor": "aroma", "flavour": "aroma", "flavor aroma": "aroma", "aroma flavor": "aroma", "natural flavor": "aroma",
    "butyrospermum parkii shea butter": "butyrospermum-parkii-butter", "shea butter": "butyrospermum-parkii-butter",
    # US FD&C / D&C color names -> Colour Index
    "blue 1": "ci-42090", "fd c blue no 1": "ci-42090", "fd c blue 1": "ci-42090",
    "yellow 5": "ci-19140", "fd c yellow no 5": "ci-19140", "fd c yellow 5": "ci-19140",
    "yellow 6": "ci-15985", "fd c yellow no 6": "ci-15985", "fd c yellow 6": "ci-15985",
    "red 40": "ci-16035", "fd c red no 40": "ci-16035", "fd c red 40": "ci-16035",
    "red 33": "ci-17200", "d c red no 33": "ci-17200", "d c red 33": "ci-17200",
    "red 28": "ci-45410", "d c red no 28": "ci-45410", "d c red 28": "ci-45410",
}

# A label name missing from the dictionary becomes its own ingredient once this many products use it.
LABEL_INGREDIENT_MIN_PRODUCTS = 15

SCHEMA = """
PRAGMA journal_mode = OFF;
PRAGMA synchronous = OFF;

CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE ingredients (
    id            TEXT PRIMARY KEY,         -- slug, e.g. "glycerin"
    inci_name     TEXT NOT NULL,
    cosing_ref    TEXT,
    cas           TEXT,
    einecs        TEXT,
    inn_name      TEXT,
    functions     TEXT NOT NULL,            -- JSON array
    description   TEXT,
    restriction   TEXT,                     -- free text from taxonomy (CosIng "restriction" column)
    wikidata      TEXT,
    synonyms      TEXT NOT NULL,            -- JSON array of other names / translations
    source        TEXT NOT NULL DEFAULT 'cosing',  -- 'cosing' (OBF/CosIng dictionary) or 'label' (frequent label name, unverified)
    product_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE ingredient_names (
    name_norm     TEXT PRIMARY KEY,
    ingredient_id TEXT NOT NULL REFERENCES ingredients(id)
);

CREATE TABLE ingredient_regulations (
    ingredient_id     TEXT NOT NULL REFERENCES ingredients(id),
    annex             TEXT NOT NULL,        -- II..VI
    status            TEXT NOT NULL,        -- prohibited / restricted / colorant / preservative / uv_filter
    reference_number  TEXT,
    substance         TEXT,
    product_type      TEXT,
    max_concentration TEXT,
    other             TEXT,
    warnings          TEXT,
    cmr               TEXT,
    matched_by        TEXT NOT NULL,        -- "name" or "cas"
    PRIMARY KEY (ingredient_id, annex, reference_number)
);

CREATE TABLE products (
    id               TEXT PRIMARY KEY,      -- barcode as published, or "fda-<set id>" / "ca-<CDPH id>"
    source           TEXT NOT NULL,         -- openbeautyfacts / openfda / ca_cscp (where the record came from)
    sources          TEXT NOT NULL,         -- JSON array: every source that contributed
    source_urls      TEXT NOT NULL,         -- JSON object: source -> page for this product
    name             TEXT NOT NULL,
    brand            TEXT,
    brand_norm       TEXT,
    company          TEXT,
    quantity         TEXT,
    lang             TEXT,
    categories       TEXT NOT NULL,         -- JSON array
    countries        TEXT NOT NULL,         -- JSON array
    labels           TEXT NOT NULL,         -- JSON array
    image_url        TEXT,
    ingredients_text TEXT,
    ingredient_count INTEGER NOT NULL DEFAULT 0,
    matched_count    INTEGER NOT NULL DEFAULT 0,
    discontinued     INTEGER NOT NULL DEFAULT 0,
    last_modified    INTEGER
);
CREATE INDEX products_brand ON products(brand_norm);
CREATE INDEX products_source ON products(source);

CREATE TABLE product_barcodes (
    product_id   TEXT NOT NULL REFERENCES products(id),
    barcode_norm TEXT NOT NULL              -- digits, leading zeros stripped (UPC-A == EAN-13 with 0)
);
CREATE INDEX product_barcodes_b ON product_barcodes(barcode_norm);

-- California CSCP: chemicals a maker reported under the Safe Cosmetics Act. Not a full ingredient list.
CREATE TABLE product_reported_chemicals (
    product_id    TEXT NOT NULL REFERENCES products(id),
    chemical      TEXT NOT NULL,
    cas           TEXT,
    ingredient_id TEXT REFERENCES ingredients(id),
    reported_at   TEXT,
    removed_at    TEXT
);
CREATE INDEX product_reported_chemicals_p ON product_reported_chemicals(product_id);

CREATE TABLE product_categories (product_id TEXT NOT NULL, category TEXT NOT NULL);
CREATE TABLE product_countries  (product_id TEXT NOT NULL, country  TEXT NOT NULL);

CREATE TABLE product_ingredients (
    product_id    TEXT NOT NULL REFERENCES products(id),
    position      INTEGER NOT NULL,         -- 1-based, on-label order
    raw_text      TEXT NOT NULL,
    ingredient_id TEXT REFERENCES ingredients(id),
    may_contain   INTEGER NOT NULL DEFAULT 0,
    kind          TEXT,                     -- 'active' / 'inactive' on US drug labels, else NULL
    PRIMARY KEY (product_id, position)
);

CREATE VIRTUAL TABLE products_fts USING fts5(
    product_id UNINDEXED, name, brand, tokenize = 'unicode61 remove_diacritics 2'
);
CREATE VIRTUAL TABLE ingredients_fts USING fts5(
    ingredient_id UNINDEXED, names, tokenize = 'unicode61 remove_diacritics 2'
);
"""

POST_INDEXES = """
CREATE INDEX product_categories_cat ON product_categories(category, product_id);
CREATE INDEX product_countries_c    ON product_countries(country, product_id);
CREATE INDEX product_ingredients_ing ON product_ingredients(ingredient_id, product_id);
"""


# --------------------------------------------------------------------------- helpers

def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


_NORM_RE = re.compile(r"[^a-z0-9]+")


def norm(s: str) -> str:
    """Normalize a name for matching: lowercase, no accents, alnum tokens joined by single spaces."""
    return _NORM_RE.sub(" ", strip_accents(s).lower()).strip()


def strip_prefix(tag: str) -> str:
    return tag.split(":", 1)[1] if ":" in tag else tag


def split_top_level(text: str, seps: str = ",;") -> list[str]:
    """Split on separators that are not inside (), [] or {}."""
    out, buf, depth = [], [], 0
    for i, ch in enumerate(text):
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        # "1,2-hexanediol": a comma between digits is part of a chemical name
        between_digits = ch == "," and 0 < i < len(text) - 1 and text[i - 1].isdigit() and text[i + 1].isdigit()
        if ch in seps and depth == 0 and not between_digits:
            out.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    out.append("".join(buf))
    return [p.strip() for p in out if p.strip()]


_LEAD_RE = re.compile(
    r"^\s*(ingredients?|ingr[eé]dients?|inci|zutaten|ingredientes|composition|ingredienti)\s*[:.\-]\s*",
    re.I,
)
_MAY_CONTAIN_RE = re.compile(
    r"(\[\s*\+\s*/?\s*-\s*\]|\(\s*\+\s*/?\s*-\s*\)|\+\s*/\s*-|may contain|peut contenir|kann enthalten|puede contener)\s*:?",
    re.I,
)
_PERCENT_RE = re.compile(r"\b\d+(?:[.,]\d+)?\s*%")


def parse_ingredients_text(text: str) -> list[tuple[str, bool]]:
    """Return [(raw_item, may_contain)] in label order."""
    text = text.replace("\n", " ").replace("•", ",").replace("·", ",")
    text = _LEAD_RE.sub("", text)
    # "Titanium dioxide 9%. Zinc oxide 7%": a period after a percentage separates items
    text = re.sub(r"%\.\s+(?=[A-Z])", "%, ", text)
    items: list[tuple[str, bool]] = []
    # Split off "may contain" section; everything after the first marker is may_contain.
    m = _MAY_CONTAIN_RE.search(text)
    main, extra = (text[: m.start()], text[m.end():]) if m else (text, "")
    for chunk, flag in ((main, False), (extra, True)):
        for part in split_top_level(chunk):
            part = part.strip(" .*:\t-")
            if part and len(part) <= 200:
                items.append((part, flag))
    return items


def candidate_keys(raw: str) -> list[str]:
    """Normalized lookup keys for one label item, most specific first."""
    s = _PERCENT_RE.sub("", raw).replace("*", "")
    keys = [norm(s)]
    if "(" in s:
        outer = re.sub(r"\(.*?\)", "", s)
        keys.append(norm(outer))
        keys.extend(norm(x) for x in re.findall(r"\((.*?)\)", s))
    # "TITANIUM DIOXIDE/CI 77891" lists two names for one ingredient, but in "STYRENE/ACRYLATES
    # COPOLYMER" the slash is part of the polymer's name: its halves are other ingredients.
    if "/" in s and not re.search(r"polymer", s, re.I):
        keys.extend(norm(x) for x in s.split("/"))
    seen, out = set(), []
    for k in keys:
        if k and k not in seen:
            seen.add(k)
            out.append(k)
    return out


def image_url(d: dict) -> str | None:
    code = d.get("code") or ""
    images = d.get("images") or {}
    fronts = [k for k in images if k.startswith("front_")]
    if not code or not fronts:
        return None
    lang = d.get("lang") or d.get("lc") or ""
    key = f"front_{lang}" if f"front_{lang}" in fronts else sorted(fronts)[0]
    rev = images[key].get("rev")
    if not rev:
        return None
    if len(code) > 8:
        padded = code.zfill(13)
        path = f"{padded[0:3]}/{padded[3:6]}/{padded[6:9]}/{padded[9:]}"
    else:
        path = code
    return f"https://images.openbeautyfacts.org/images/products/{path}/{key}.{rev}.400.jpg"


def first_nonempty(d: dict, *keys: str) -> str:
    for k in keys:
        v = d.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


# --------------------------------------------------------------------------- stages

def load_ingredients(con: sqlite3.Connection) -> tuple[dict[str, str], dict[str, str]]:
    tax = json.loads((RAW / "obf_ingredients_taxonomy.json").read_text(encoding="utf-8"))
    name_index: dict[str, str] = {}
    cas_index: dict[str, str] = {}
    rows, fts_rows = [], []

    def en(v: dict | None) -> str | None:
        if not v:
            return None
        return v.get("en") or v.get("xx") or next(iter(v.values()), None)

    # First pass: English / INCI names win collisions; second pass adds translations.
    entries = []
    seen_slugs: set[str] = set()
    # "en:" keys first so they own the bare slug when another language uses the same one.
    for key, v in sorted(tax.items(), key=lambda kv: (not kv[0].startswith("en:"), kv[0])):
        names = v.get("name") or {}
        inci = en(names) or strip_prefix(key).replace("-", " ").upper()
        slug = strip_prefix(key)
        if slug in seen_slugs:
            slug = key.replace(":", "-")
        seen_slugs.add(slug)
        entries.append((slug, inci, v))
        for k in (norm(inci), norm(slug.replace("-", " "))):
            name_index.setdefault(k, slug)
        if v.get("inn-name"):
            name_index.setdefault(norm(en(v["inn-name"]) or ""), slug)
        for cas in re.split(r"[/;,\s]+", en(v.get("cas")) or ""):
            if re.fullmatch(r"\d{2,7}-\d{2}-\d", cas):
                cas_index.setdefault(cas, slug)

    for slug, inci, v in entries:
        synonyms = sorted({n.strip() for n in (v.get("name") or {}).values() if n and n.strip() and n.strip() != inci})
        for s in synonyms:
            name_index.setdefault(norm(s), slug)
        functions = [strip_prefix(f.strip()) for f in (en(v.get("inci_functions")) or "").split(",") if f.strip()]
        rows.append((
            slug, inci, en(v.get("cosing")), en(v.get("cas")), en(v.get("einecs")), en(v.get("inn-name")),
            json.dumps(functions), en(v.get("inci_description")), en(v.get("inci_restriction")),
            en(v.get("wikidata")), json.dumps(synonyms, ensure_ascii=False),
        ))
        fts_rows.append((slug, " ".join([inci, slug.replace("-", " "), *synonyms])))

    for alias, target in ALIASES.items():
        if target in seen_slugs:
            # Aliases win over dictionary stubs, e.g. a bare "fragrance" entry with no CosIng data.
            name_index[norm(alias)] = target
    # Drop keys too short to identify anything ("2", "4" from translated names like "4-...").
    for k in [k for k in name_index if len(k) < 3 or not re.search(r"[a-z]", k)]:
        del name_index[k]
    con.executemany("INSERT INTO ingredients (id, inci_name, cosing_ref, cas, einecs, inn_name, functions, description, restriction, wikidata, synonyms) VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.executemany("INSERT INTO ingredient_names VALUES (?,?)", name_index.items())
    con.executemany("INSERT INTO ingredients_fts VALUES (?,?)", fts_rows)
    print(f"  ingredients: {len(rows):,}  lookup names: {len(name_index):,}")
    return name_index, cas_index


def load_regulations(con: sqlite3.Connection, name_index: dict[str, str], cas_index: dict[str, str]) -> None:
    total = 0
    inci = dict(con.execute("SELECT id, inci_name FROM ingredients"))
    for annex, status in ANNEXES.items():
        text = (RAW / f"cosing_annex_{annex}.csv").read_text(encoding="utf-8", errors="replace")
        rows = list(csv.reader(io.StringIO(text)))
        hi = next(i for i, r in enumerate(rows) if r and r[0] == "Reference Number")
        header = rows[hi]
        col = {h: i for i, h in enumerate(header)}

        def get(r: list[str], *names: str) -> str:
            for n in names:
                if n in col and col[n] < len(r) and r[col[n]].strip():
                    return r[col[n]].strip()
            return ""

        out = {}
        for r in rows[hi + 1:]:
            if not r or not r[0].strip():
                continue
            ref = r[0].strip()
            # Prefer the glossary name; fall back to "identified ingredients" only when it is absent
            # (Annex II has no glossary column). Combined entries such as
            # "CITRIC ACID (AND) SILVER CITRATE" describe a mixture, so they are not split into parts.
            glossary = get(r, "Name of Common Ingredients Glossary", "Colour index Number / Name of Common Ingredients Glossary")
            names = glossary or get(r, "Identified INGREDIENTS or substances e.g.")
            substance = get(r, "Chemical name / INN", "Chemical name")
            if EXAMPLE_RE.search(substance):
                names = glossary  # don't link the listed examples
            row_status = "prohibited_conditional" if annex == "II" and CONDITIONAL_RE.search(substance) else status
            record = (
                annex, row_status, ref,
                substance,
                get(r, "Product Type, body parts"),
                get(r, "Maximum concentration in ready for use preparation"),
                get(r, "Other"),
                get(r, "Wording of conditions of use and warnings"),
                get(r, "CMR"),
            )
            if re.search(r"\(and\)", names, re.I):
                name_parts = [names]
            else:
                # Keep "4,4'-isopropylidenediphenol" whole. "TITANIUM DIOXIDE/CI 77891" is two names, but
                # in "STYRENE/ACRYLATES COPOLYMER" the slash is part of one polymer name.
                name_parts = []
                for part in split_top_level(names):
                    name_parts.append(part)
                    if "/" in part and not re.search(r"polymer", part, re.I):
                        name_parts.extend(re.split(r"\s*/\s*", part))
            for n in name_parts:
                key = norm(n)
                if len(key) < 4 or not re.search(r"[a-z]{2}", key):
                    continue  # fragments like "2" or "4" are not names
                ing = name_index.get(key)
                if ing:
                    out.setdefault((ing, annex, ref), (ing, *record, "name"))
            cas_numbers = re.findall(r"\d{2,7}-\d{2}-\d", get(r, "CAS Number"))
            # CAS only for single-substance rows, and only when the entry text also names the
            # ingredient: one bad CAS in the dictionary would otherwise flag an unrelated ingredient.
            if len(cas_numbers) == 1:
                ing = cas_index.get(cas_numbers[0])
                if ing and norm(inci.get(ing, "")) in norm(f"{substance} {names}"):
                    out.setdefault((ing, annex, ref), (ing, *record, "cas"))
        con.executemany("INSERT INTO ingredient_regulations VALUES (?,?,?,?,?,?,?,?,?,?,?)", out.values())
        print(f"  annex {annex:>3} ({status}): {len(rows) - hi - 1:,} entries -> {len(out):,} ingredient links")
        total += len(out)
    print(f"  regulation links: {total:,}")


# --------------------------------------------------------------------------- product sources
#
# Every loader returns records of the same shape:
#   id, barcodes, name, brand, company, quantity, lang, categories, countries, labels, image_url,
#   itext, items [(raw, may_contain, kind)], reported [(chemical, cas, reported, removed)],
#   last_modified, source, source_url, discontinued


def record(**kw) -> dict:
    base = {
        "barcodes": [], "brand": None, "company": None, "quantity": None, "lang": None, "categories": [],
        "countries": [], "labels": [], "image_url": None, "itext": None, "items": [], "reported": [],
        "last_modified": None, "source_url": None, "discontinued": False,
    }
    return {**base, **kw}


def barcode_norm(code: str) -> str | None:
    digits = re.sub(r"\D", "", code or "")
    return (digits.lstrip("0") or "0") if digits else None


def slug(s: str) -> str:
    return norm(s).replace(" ", "-")


def load_obf() -> list[dict]:
    out, seen = [], set()
    with gzip.open(RAW / "openbeautyfacts-products.jsonl.gz", "rt", encoding="utf-8") as f:
        for line in f:
            d = json.loads(line)
            code = (d.get("code") or "").strip()
            lang = d.get("lang") or d.get("lc") or "en"
            name = first_nonempty(d, "product_name", f"product_name_{lang}", "product_name_en", "generic_name")
            if not code or not name or code in seen:
                continue
            seen.add(code)
            itext = first_nonempty(d, "ingredients_text", f"ingredients_text_{lang}", "ingredients_text_en")
            out.append(record(
                id=code, source="openbeautyfacts", name=name, lang=lang,
                barcodes=[b for b in [barcode_norm(code)] if b],
                brand=(d.get("brands") or "").split(",")[0].strip() or None,
                quantity=d.get("quantity") or None,
                categories=sorted({slug(strip_prefix(t)) for t in d.get("categories_tags") or []} - {""}),
                countries=sorted({slug(strip_prefix(t)) for t in d.get("countries_tags") or []} - {""}),
                labels=sorted({slug(strip_prefix(t)) for t in d.get("labels_tags") or []} - {""}),
                image_url=image_url(d),
                itext=itext or None,
                items=[(raw, may, None) for raw, may in parse_ingredients_text(itext)] if itext else [],
                last_modified=d.get("last_modified_t"),
                source_url=f"https://world.openbeautyfacts.org/product/{code}",
            ))
    return out


def load_ca_cscp() -> list[dict]:
    """California Safe Cosmetics Program: products whose makers reported a listed hazardous chemical."""
    products: dict[str, dict] = {}
    with open(RAW / "ca_cscp_chemicals_in_cosmetics.csv", encoding="utf-8", errors="replace", newline="") as f:
        for r in csv.DictReader(f):
            pid = f"ca-{r['CDPHId']}"
            p = products.get(pid)
            if p is None:
                p = products[pid] = record(
                    id=pid, source="ca_cscp", name=r["ProductName"].strip() or "(unnamed)", lang="en",
                    brand=r["BrandName"].strip() or None, company=r["CompanyName"].strip() or None,
                    categories=[c for c in (slug(r["PrimaryCategory"]), slug(r["SubCategory"])) if c],
                    countries=["united-states"], discontinued=bool(r["DiscontinuedDate"].strip()),
                    source_url="https://cscpsearch.cdph.ca.gov/search/publicsearch",
                )
                p["_chem"] = {}
            key = (r["ChemicalName"].strip(), r["CasNumber"].strip())
            if key[0] and key not in p["_chem"]:
                p["_chem"][key] = (key[0], key[1] or None, r["InitialDateReported"] or None, r["ChemicalDateRemoved"] or None)
            if r["DiscontinuedDate"].strip():
                p["discontinued"] = True
    for p in products.values():
        p["reported"] = list(p.pop("_chem").values())
    return list(products.values())


# openFDA OTC purposes that belong in a beauty / personal-care catalog, and the category each gets.
FDA_PURPOSES = [
    (re.compile(r"sun\s?screen|\bspf\b", re.I), "sunscreen"),
    (re.compile(r"\bacne\b", re.I), "acne-treatment"),
    (re.compile(r"anti-?perspirant", re.I), "antiperspirant"),
    (re.compile(r"dandruff|seborrh", re.I), "anti-dandruff"),
    (re.compile(r"anti-?cavity|anti-?gingivitis|anti-?plaque|tooth|fluoride", re.I), "toothpaste"),
    (re.compile(r"skin protectant|lip protectant", re.I), "skin-protectant"),
]
FDA_EXCLUDE = re.compile(r"hemorrhoid|sanitiz|antiseptic|first aid|wound|insect|pain|analgesic|antifungal|diaper", re.I)
_ACTIVE_HEAD = re.compile(r"^\s*(drug facts\s*)?active ingredients?\s*(\([^)]*\))?\s*[:.]?\s*", re.I)
_INACTIVE_HEAD = re.compile(r"^\s*(other information\s*)?inactive ingredients?\s*[:.]?\s*", re.I)


def fda_actives(r: dict) -> list[str]:
    """Active ingredients as 'Name 10%' in label order, from openFDA's clean substance names."""
    text = " ".join(r.get("active_ingredient") or [])
    found = []
    for sub in r["openfda"].get("substance_name") or []:
        words = re.escape(sub.split(",")[0].split(" ")[0])
        m = re.search(rf"{words}[^%]{{0,40}}?(\d+(?:\.\d+)?)\s*%", text, re.I)
        pos = m.start() if m else len(text)
        found.append((pos, f"{sub.title()} {m.group(1)}%" if m else sub.title()))
    return [t for _, t in sorted(found)]


def load_openfda(known_brands: dict[str, str]) -> list[dict]:
    out = []
    with gzip.open(RAW / "openfda_otc_labels.jsonl.gz", "rt", encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            o = r["openfda"]
            purpose = " ".join(r.get("purpose") or r.get("indications_and_usage") or [])
            name = (o.get("brand_name") or [""])[0].strip()
            if not name or FDA_EXCLUDE.search(purpose) or FDA_EXCLUDE.search(name):
                continue
            cats = sorted({cat for rx, cat in FDA_PURPOSES if rx.search(purpose) or rx.search(name)})
            if not cats:
                continue
            upcs = [b for b in (barcode_norm(u) for u in o.get("upc") or []) if b]
            company = (o.get("manufacturer_name") or [None])[0]
            # Brand: the longest leading run of name words that is a known brand, else the manufacturer.
            words = norm(name).split()
            brand = next((known_brands[" ".join(words[:n])] for n in range(min(4, len(words)), 0, -1)
                          if " ".join(words[:n]) in known_brands), company)
            inactive = _INACTIVE_HEAD.sub("", " ".join(r.get("inactive_ingredient") or []))
            actives = fda_actives(r)
            inactives = [raw for raw, _ in parse_ingredients_text(inactive)] if inactive else []
            items = [(a, False, "active") for a in actives] + [(i, False, "inactive") for i in inactives]
            eff = r.get("effective_time") or ""
            out.append(record(
                id=(o.get("upc") or [None])[0] or f"fda-{r['set_id']}", source="openfda", name=name, lang="en",
                barcodes=upcs, brand=brand, company=company, categories=["otc-drug", *cats],
                countries=["united-states"],
                itext=("Active: " + ", ".join(actives) + ". Inactive: " + inactive) if items else None,
                items=items,
                last_modified=int(time.mktime(time.strptime(eff, "%Y%m%d"))) if re.fullmatch(r"\d{8}", eff) else None,
                source_url=f"https://dailymed.nlm.nih.gov/dailymed/lookup.cfm?setid={r['set_id']}",
            ))
    return out


def load_products(con: sqlite3.Connection, name_index: dict[str, str], cas_index: dict[str, str]) -> None:
    obf = load_obf()
    print(f"  Open Beauty Facts: {len(obf):,} named products")
    ca = load_ca_cscp()
    print(f"  California CSCP:   {len(ca):,} products")

    brand_counts: dict[str, tuple[int, str]] = {}
    for p in obf + ca:
        if p["brand"] and len(norm(p["brand"])) >= 3:
            n, _ = brand_counts.get(norm(p["brand"]), (0, p["brand"]))
            brand_counts[norm(p["brand"])] = (n + 1, p["brand"])
    known_brands = {k: v for k, (n, v) in brand_counts.items() if n >= 3}
    fda = load_openfda(known_brands)
    print(f"  openFDA OTC:       {len(fda):,} beauty/personal-care labels")

    # Merge: an FDA label whose UPC is already an OBF product enriches that product instead of duplicating it.
    by_barcode = {b: p for p in obf for b in p["barcodes"]}
    products, merged = obf + ca, 0
    for p in obf + ca:
        p["sources"] = [p["source"]]
    seen_ids = {p["id"] for p in products}
    for p in fda:
        hit = next((by_barcode[b] for b in p["barcodes"] if b in by_barcode), None)
        if hit:
            merged += 1
            hit["sources"].append("openfda")
            hit["fda_url"] = p["source_url"]
            if not hit["items"]:
                hit["items"], hit["itext"] = p["items"], p["itext"]
            hit["categories"] = sorted(set(hit["categories"]) | set(p["categories"]))
            continue
        if p["id"] in seen_ids:
            continue
        seen_ids.add(p["id"])
        p["sources"] = ["openfda"]
        products.append(p)
    print(f"  FDA labels merged into existing products by barcode: {merged:,}")

    def resolve(raw: str) -> str | None:
        return next((name_index[k] for k in candidate_keys(raw) if k in name_index), None)

    # Frequent label names the dictionary does not know become 'label' ingredients.
    unknown: dict[str, set[str]] = {}
    for p in products:
        for raw, _, _ in p["items"]:
            if resolve(raw) is None:
                key = norm(re.sub(r"\(.*?\)", "", _PERCENT_RE.sub("", raw)))
                if 3 <= len(key) <= 80 and not key.isdigit():
                    unknown.setdefault(key, set()).add(p["id"])
    label_rows = []
    for key, ids in unknown.items():
        if len(ids) >= LABEL_INGREDIENT_MIN_PRODUCTS:
            ing_id = "label-" + key.replace(" ", "-")
            name_index[key] = ing_id
            label_rows.append((ing_id, key.upper(), "[]", "[]", "label"))
    con.executemany("INSERT INTO ingredients (id, inci_name, functions, synonyms, source) VALUES (?,?,?,?,?)", label_rows)
    con.executemany("INSERT OR REPLACE INTO ingredient_names VALUES (?,?)", [(r[1].lower(), r[0]) for r in label_rows])
    con.executemany("INSERT INTO ingredients_fts VALUES (?,?)", [(r[0], r[1]) for r in label_rows])
    print(f"  label-derived ingredients (>= {LABEL_INGREDIENT_MIN_PRODUCTS} products, not in dictionary): {len(label_rows):,}")

    prods, barcodes, cats, ctrs, pings, chems, fts = [], [], [], [], [], [], []
    for p in products:
        pid = p["id"]
        matched = 0
        for pos, (raw, may, kind) in enumerate(p["items"], 1):
            ing = resolve(raw)
            matched += ing is not None
            pings.append((pid, pos, raw, ing, int(may), kind))
        for chem, cas, reported, removed in p["reported"]:
            ing = cas_index.get(cas or "") or name_index.get(norm(chem))
            chems.append((pid, chem, cas, ing, reported, removed))
        urls = {p["source"]: p["source_url"], **({"openfda": p["fda_url"]} if p.get("fda_url") else {})}
        prods.append((
            pid, p["source"], json.dumps(p["sources"]), json.dumps(urls), p["name"], p["brand"],
            norm(p["brand"]) if p["brand"] else None, p["company"], p["quantity"], p["lang"],
            json.dumps(p["categories"]), json.dumps(p["countries"]), json.dumps(p["labels"]),
            p["image_url"], p["itext"], len(p["items"]), matched, int(p["discontinued"]), p["last_modified"],
        ))
        barcodes.extend((pid, b) for b in dict.fromkeys(p["barcodes"]))
        cats.extend((pid, c) for c in p["categories"])
        ctrs.extend((pid, c) for c in p["countries"])
        fts.append((pid, p["name"], " ".join(filter(None, [p["brand"], p["company"]]))))
    con.executemany(f"INSERT INTO products VALUES ({','.join('?' * 19)})", prods)
    con.executemany("INSERT INTO product_barcodes VALUES (?,?)", barcodes)
    con.executemany("INSERT INTO product_categories VALUES (?,?)", cats)
    con.executemany("INSERT INTO product_countries VALUES (?,?)", ctrs)
    con.executemany("INSERT OR IGNORE INTO product_ingredients VALUES (?,?,?,?,?,?)", pings)
    con.executemany("INSERT INTO product_reported_chemicals VALUES (?,?,?,?,?,?)", chems)
    con.executemany("INSERT INTO products_fts VALUES (?,?,?)", fts)
    print(f"  products total: {len(prods):,}; with ingredient lists: {sum(1 for p in products if p['items']):,}")


def finish(con: sqlite3.Connection) -> None:
    con.executescript(POST_INDEXES)
    con.execute("""
        UPDATE ingredients SET product_count = (
            SELECT COUNT(DISTINCT product_id) FROM product_ingredients pi WHERE pi.ingredient_id = ingredients.id)
    """)
    stats = {
        "products": con.execute("SELECT COUNT(*) FROM products").fetchone()[0],
        "products_with_ingredients": con.execute("SELECT COUNT(*) FROM products WHERE ingredient_count > 0").fetchone()[0],
        "products_with_images": con.execute("SELECT COUNT(*) FROM products WHERE image_url IS NOT NULL").fetchone()[0],
        "products_with_barcodes": con.execute("SELECT COUNT(DISTINCT product_id) FROM product_barcodes").fetchone()[0],
        "products_by_source": dict(con.execute("SELECT source, COUNT(*) FROM products GROUP BY source").fetchall()),
        "ingredients": con.execute("SELECT COUNT(*) FROM ingredients").fetchone()[0],
        "regulated_ingredients": con.execute("SELECT COUNT(DISTINCT ingredient_id) FROM ingredient_regulations").fetchone()[0],
    }
    total, matched = con.execute("SELECT SUM(ingredient_count), SUM(matched_count) FROM products").fetchone()
    stats["ingredient_match_rate"] = round(matched / total, 4) if total else 0
    raw_dump = RAW / "openbeautyfacts-products.jsonl.gz"
    meta = {
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source_snapshot": time.strftime("%Y-%m-%d", time.gmtime(raw_dump.stat().st_mtime)),
        "stats": json.dumps(stats),
    }
    con.executemany("INSERT INTO meta VALUES (?,?)", meta.items())
    con.commit()
    con.execute("VACUUM")
    print("  stats:", stats)


def main() -> int:
    for f in ["openbeautyfacts-products.jsonl.gz", "obf_ingredients_taxonomy.json", *(f"cosing_annex_{a}.csv" for a in ANNEXES),
              "openfda_otc_labels.jsonl.gz", "ca_cscp_chemicals_in_cosmetics.csv"]:
        if not (RAW / f).exists():
            print(f"missing {RAW / f} (run ./download.sh)", file=sys.stderr)
            return 1
    tmp = DB_PATH.with_suffix(".sqlite.tmp")
    tmp.unlink(missing_ok=True)
    con = sqlite3.connect(tmp)
    con.executescript(SCHEMA)
    t0 = time.time()
    print("ingredients…")
    name_index, cas_index = load_ingredients(con)
    print("EU regulations…")
    load_regulations(con, name_index, cas_index)
    print("products…")
    load_products(con, name_index, cas_index)
    print("indexes & stats…")
    finish(con)
    con.close()
    tmp.replace(DB_PATH)
    print(f"wrote {DB_PATH} ({DB_PATH.stat().st_size / 1e6:.0f} MB) in {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
