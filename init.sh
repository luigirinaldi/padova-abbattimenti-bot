#!/usr/bin/env bash
# Build a fresh fellings.db: delete it, then run the tracker once per page.
set -euo pipefail

PAGES=(
  interventi-sugli-alberi-area-pubblica
  archivio-interventi-sugli-alberi-area-pubblica-anno-2025-0
)

cd "$(dirname "$0")"
rm -f fellings.db
for page in "${PAGES[@]}"; do
  uv run fellings.py --path "$page" || [ $? -eq 1 ]   # 1 = new rows, expected on a fresh db
done

# Special case for the older reports: the 2024 archive links padovanet.it pages that redirect to the PDFs.
uv run fellings.py --path archivio-interventi-sugli-alberi-area-pubblica-anno-2024 --follow-redirects || [ $? -eq 1 ]
