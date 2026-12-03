"""Fetch US OTC topical + dental drug labels from openFDA into data/raw/openfda_otc_labels.jsonl.gz.

openFDA is public domain. Unauthenticated limits are 240 requests/minute and 1,000/day per IP;
this makes ~27 requests. Set OPENFDA_API_KEY to use a key.

Run: uv run python fetch_openfda.py
"""

from __future__ import annotations

import gzip
import json
import os
import time
import urllib.parse
import urllib.request
from pathlib import Path

OUT = Path(__file__).resolve().parent / "data" / "raw" / "openfda_otc_labels.jsonl.gz"
BASE = "https://api.fda.gov/drug/label.json"
QUERIES = {
    "topical": 'openfda.product_type:"HUMAN OTC DRUG" AND openfda.route:"TOPICAL"',
    "dental": 'openfda.product_type:"HUMAN OTC DRUG" AND openfda.route:"DENTAL"',
}
PAGE = 1000
MAX_SKIP = 25000  # openFDA refuses larger skips
KEEP = [
    "id", "set_id", "effective_time", "active_ingredient", "inactive_ingredient", "purpose",
    "spl_product_data_elements", "indications_and_usage",
]
KEEP_OPENFDA = ["brand_name", "generic_name", "manufacturer_name", "upc", "product_ndc", "route", "substance_name"]


def get(params: dict) -> dict:
    if key := os.environ.get("OPENFDA_API_KEY"):
        params = {**params, "api_key": key}
    url = f"{BASE}?{urllib.parse.urlencode(params)}"
    for attempt in range(5):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "beauty-open-etl"}), timeout=120) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:  # openFDA's "no matches"
                return {"results": []}
            if e.code in (429, 500, 502, 503) and attempt < 4:
                time.sleep(5 * (attempt + 1))
                continue
            raise
    raise RuntimeError("unreachable")


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".tmp")
    seen: set[str] = set()
    with gzip.open(tmp, "wt", encoding="utf-8") as f:
        for label, q in QUERIES.items():
            total = get({"search": q, "limit": 1})["meta"]["results"]["total"]
            if total > MAX_SKIP + PAGE:
                print(f"warning: {label} has {total:,} labels; only the first {MAX_SKIP + PAGE:,} are reachable by skip")
            skip = n = 0
            while skip < total and skip <= MAX_SKIP:
                results = get({"search": q, "limit": PAGE, "skip": skip, "sort": "id:asc"}).get("results", [])
                if not results:
                    break
                for r in results:
                    if r["id"] in seen:
                        continue
                    seen.add(r["id"])
                    row = {k: r[k] for k in KEEP if k in r}
                    row["openfda"] = {k: r.get("openfda", {}).get(k) for k in KEEP_OPENFDA if r.get("openfda", {}).get(k)}
                    row["query"] = label
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
                    n += 1
                skip += PAGE
                print(f"  {label}: {min(skip, total):,}/{total:,}", flush=True)
                time.sleep(0.5)
            print(f"{label}: wrote {n:,} labels")
    tmp.replace(OUT)
    print(f"wrote {OUT} ({OUT.stat().st_size / 1e6:.1f} MB), {len(seen):,} labels")


if __name__ == "__main__":
    main()
