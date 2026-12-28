#!/usr/bin/env bash
# End-to-end test: start from an existing db, find one new felling, send it to the REAL Telegram channel.
# Needs TELEGRAM_TOKEN and TELEGRAM_CHAT_ID. Doesn't touch fellings.db or the Comune's site.
set -euo pipefail
: "${TELEGRAM_TOKEN:?not set}" "${TELEGRAM_CHAT_ID:?not set}"

cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

# The existing db: the 4 rows of the page before the new notice.
uv run fellings.py --db "$tmp/test.db" --from-file tests/page_before.json

# The same page with one more row on top: exactly one new felling.
uv run fellings.py --db "$tmp/test.db" --from-file tests/page_after.json --message "$tmp/msg.txt" | tee "$tmp/log"
[ "$(grep -c '^+ NEW' "$tmp/log")" -eq 1 ]

uv run send.py "$tmp/msg.txt"
echo "OK: 1 new felling found and sent to $TELEGRAM_CHAT_ID"
