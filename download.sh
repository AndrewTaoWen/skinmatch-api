#!/usr/bin/env bash
# Fetch the open source data into data/raw (about 160 MB). Re-run to refresh, then `uv run python etl.py`.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p data/raw
OBF=https://static.openbeautyfacts.org/data
curl -fSL -o data/raw/openbeautyfacts-products.jsonl.gz "$OBF/openbeautyfacts-products.jsonl.gz"
curl -fSL -o data/raw/obf_ingredients_taxonomy.json   "$OBF/taxonomies/ingredients.json"
for a in II III IV V VI; do
  curl -fSL -o "data/raw/cosing_annex_$a.csv" "https://api.tech.ec.europa.eu/cosing20/1.0/api/annexes/$a/export-csv"
done
curl -fSL -o data/raw/ca_cscp_chemicals_in_cosmetics.csv \
  "https://data.chhs.ca.gov/dataset/596b5eed-31de-4fd8-a645-249f3f9b19c4/resource/57da6c9a-41a7-44b0-ab8d-815ff2cd5913/download/cscpopendata.csv"
uv run python fetch_openfda.py   # ~27 openFDA API calls, ~8 MB saved
ls -lh data/raw
