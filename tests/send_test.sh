#!/usr/bin/env bash
# End-to-end test: start from an existing db, find one new felling, send it to the REAL Telegram channel.
# Then send a "nothing new" and an error to the dev channel.
# Needs TELEGRAM_TOKEN, TELEGRAM_CHAT_ID and TELEGRAM_DEV_CHAT_ID. Doesn't touch fellings.db or the Comune's site.
set -euo pipefail
: "${TELEGRAM_TOKEN:?not set}" "${TELEGRAM_CHAT_ID:?not set}" "${TELEGRAM_DEV_CHAT_ID:?not set}"

cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

# The existing db: the 4 rows of the page before the new notice.
uv run -m tracker.fellings --db "$tmp/test.db" --from-file tests/page_before.json

# The same page with one more row on top: exactly one new felling.
uv run -m tracker.fellings --db "$tmp/test.db" --from-file tests/page_after.json --send | tee "$tmp/log"
[ "$(grep -c '^+ NEW' "$tmp/log")" -eq 1 ]
echo "OK: 1 new felling found and sent to $TELEGRAM_CHAT_ID"

# The same page again: nothing new, reported to the dev channel.
uv run -m tracker.fellings --db "$tmp/test.db" --from-file tests/page_after.json --send

# The older page: a stored row is gone, so it must fail and tell the dev channel.
if uv run -m tracker.fellings --db "$tmp/test.db" --from-file tests/page_before.json --send; then
  echo "expected an error" >&2
  exit 1
fi
echo "OK: \"No changes\" and the error above sent to $TELEGRAM_DEV_CHAT_ID"
