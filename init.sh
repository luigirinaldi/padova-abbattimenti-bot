#!/usr/bin/env bash
# Build a fresh data/fellings.db: delete it, run the tracker once per page, then add the trees listed in the PDFs.
# data/pdfs is kept: it may hold YAML files written by hand.
set -euo pipefail

PAGES=(
  interventi-sugli-alberi-area-pubblica
  archivio-interventi-sugli-alberi-area-pubblica-anno-2025-0
)

cd "$(dirname "$0")"
rm -f data/fellings.db
for page in "${PAGES[@]}"; do
  uv run -m tracker.fellings --path "$page"
done

# Special case for the older reports: the 2024 archive links padovanet.it pages that redirect to the PDFs.
uv run -m tracker.fellings --path archivio-interventi-sugli-alberi-area-pubblica-anno-2024 --follow-redirects

uv run -m tracker.update_trees
