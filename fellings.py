#!/usr/bin/env python3
"""Minimal tracker for tree-felling notices published by the Comune di Padova.

Fetches the "interventi sugli alberi in area pubblica" page through the site's
JSON API, parses its two tables (street trees / green areas), compares the rows
with those stored in a SQLite database (fellings.db) and prints what changed.

Exit codes: 0 = no changes, 1 = changes found, 2 = error.
"""
import argparse
import datetime as dt
import json
import re
import sqlite3
import sys
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

API = "https://www.comune.padova.it/api/entity?path="
PATH = "/interventi-sugli-alberi-area-pubblica"
DEFAULT_DB = Path(__file__).with_name("fellings.db")
FIELDS = ("section", "label", "date", "republished", "table_url", "report_url")

SCHEMA = """
CREATE TABLE IF NOT EXISTS fellings (
    id          INTEGER PRIMARY KEY,   -- SQLite rowid alias, assigned automatically
    key         TEXT NOT NULL UNIQUE,  -- PDF link that identifies the row across runs
    section     TEXT NOT NULL,         -- street_trees | green_areas
    label       TEXT NOT NULL,         -- original Italian text of column 1
    date        TEXT,                  -- publication date, YYYY-MM-DD
    republished INTEGER NOT NULL,      -- 1 if "già pubblicato in data ..."
    table_url   TEXT,                  -- "Elenco alberi" PDF (list of trees)
    report_url  TEXT,                  -- "Relazione sugli alberi" PDF (technical report)
    first_seen  TEXT NOT NULL,         -- UTC time of the run that first saw the row
    last_seen   TEXT NOT NULL,         -- UTC time of the last run that saw the row
    removed_at  TEXT                   -- UTC time the row disappeared from the page
);
CREATE TABLE IF NOT EXISTS runs (
    id           INTEGER PRIMARY KEY,
    fetched_at   TEXT NOT NULL,
    page_changed TEXT,                 -- the page's own last-modified timestamp
    n_rows       INTEGER NOT NULL,
    n_added      INTEGER NOT NULL,
    n_changed    INTEGER NOT NULL,
    n_removed    INTEGER NOT NULL
);
"""

UPSERT = """
INSERT INTO fellings (key, section, label, date, republished, table_url, report_url, first_seen, last_seen)
VALUES (:key, :section, :label, :date, :republished, :table_url, :report_url, :now, :now)
ON CONFLICT(key) DO UPDATE SET
    section = excluded.section, label = excluded.label, date = excluded.date,
    republished = excluded.republished, table_url = excluded.table_url,
    report_url = excluded.report_url, last_seen = excluded.last_seen, removed_at = NULL
"""


def fetch_page(path):
    req = urllib.request.Request(API + path, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def extract_html(page):
    """Join every 'processed' HTML string in the API JSON that contains a table."""
    out = []

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k == "processed" and isinstance(v, str) and "<table" in v:
                    out.append(v)
                else:
                    walk(v)
        elif isinstance(o, list):
            for x in o:
                walk(x)

    walk(page)
    return "\n".join(out)


class TableParser(HTMLParser):
    """Collect table rows; each cell is (text, [hrefs])."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows = []          # (section_heading, [cells])
        self.heading = ""       # last <strong> text seen outside a table
        self.in_table = self.in_strong = False
        self.row = self.cell = None
        self._strong = []

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.in_table = True
        elif tag == "tr" and self.in_table:
            self.row = []
        elif tag == "td" and self.row is not None:
            self.cell = {"text": [], "hrefs": []}
        elif tag == "a" and self.cell is not None:
            href = dict(attrs).get("href")
            if href:
                self.cell["hrefs"].append(href)
        elif tag == "strong" and not self.in_table:
            self.in_strong, self._strong = True, []

    def handle_endtag(self, tag):
        if tag == "table":
            self.in_table = False
        elif tag == "tr" and self.row is not None:
            if self.row:
                self.rows.append((self.heading, self.row))
            self.row = None
        elif tag == "td" and self.cell is not None:
            self.row.append((clean("".join(self.cell["text"])), self.cell["hrefs"]))
            self.cell = None
        elif tag == "strong" and self.in_strong:
            self.in_strong = False
            text = clean("".join(self._strong))
            if text:
                self.heading = text

    def handle_data(self, data):
        if self.cell is not None:
            self.cell["text"].append(data)
        if self.in_strong:
            self._strong.append(data)


def clean(s):
    s = re.sub(r"[\u200b\u00a0]", " ", s)   # zero-width spaces and &nbsp; from the CMS
    return re.sub(r"\s+", " ", s).strip()


def section_key(heading):
    """Map the Italian table heading to a stable English key."""
    h = heading.upper()
    if "STRADAL" in h:        # "ELENCO ABBATTIMENTI ALBERATURE STRADALI"
        return "street_trees"
    if "AREE VERDI" in h:     # "ELENCO ABBATTIMENTI ALBERATURE IN AREE VERDI"
        return "green_areas"
    return re.sub(r"\W+", "_", heading.lower()).strip("_") or "unknown"


def iso_date(text):
    """First dd/mm/yyyy date in the text, as YYYY-MM-DD (or None)."""
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)
    if not m:
        return None
    d, mth, y = map(int, m.groups())
    try:
        return dt.date(y, mth, d).isoformat()
    except ValueError:
        return None


def normalize(heading, cells):
    label, col1_hrefs = cells[0]
    col2_hrefs = cells[1][1] if len(cells) > 1 else []
    section = section_key(heading)
    table = col1_hrefs[0] if col1_hrefs else None
    report = col2_hrefs[0] if col2_hrefs else None
    return {
        "key": table or report or f"{section}|{label}",
        "section": section,
        "label": label,
        "date": iso_date(label),
        "republished": "già pubblicat" in label.lower(),
        "table_url": table,
        "report_url": report,
    }


def parse_rows(html):
    p = TableParser()
    p.feed(html)
    rows = []
    for heading, cells in p.rows:
        if cells and cells[0][0].lower().startswith("elenco alberi"):
            continue  # header row
        if not any(text or hrefs for text, hrefs in cells):
            continue
        rows.append(normalize(heading, cells))
    return rows


def load_rows(db):
    """Rows currently on the page according to the database (read-only)."""
    if not db.exists():
        return []
    con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        cur = con.execute("SELECT id, key, " + ", ".join(FIELDS) +
                          " FROM fellings WHERE removed_at IS NULL")
        rows = [dict(r) for r in cur]
    except sqlite3.OperationalError:  # file exists but has no schema yet
        rows = []
    finally:
        con.close()
    for r in rows:
        r["republished"] = bool(r["republished"])
    return rows


def save(db, new_rows, added, changed, removed, page_changed):
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    con = sqlite3.connect(db)
    try:
        con.executescript(SCHEMA)
        with con:  # one transaction
            # Insert in date order so first-run ids roughly follow publication order.
            for r in sorted(new_rows, key=lambda r: r["date"] or ""):
                con.execute(UPSERT, {**r, "now": now})
            con.executemany("UPDATE fellings SET removed_at = ? WHERE id = ?",
                            [(now, r["id"]) for r in removed])
            con.execute("INSERT INTO runs (fetched_at, page_changed, n_rows, n_added, n_changed, n_removed)"
                        " VALUES (?, ?, ?, ?, ?, ?)",
                        (now, page_changed, len(new_rows), len(added), len(changed), len(removed)))
        for r in added:  # report the ids SQLite assigned
            r["id"] = con.execute("SELECT id FROM fellings WHERE key = ?", (r["key"],)).fetchone()[0]
    finally:
        con.close()


def diff(old, new):
    o = {r["key"]: r for r in old}
    n = {r["key"]: r for r in new}
    added = [n[k] for k in n if k not in o]
    removed = [o[k] for k in o if k not in n]
    changed = []
    for k in n.keys() & o.keys():
        n[k]["id"] = o[k]["id"]
        fields = {f: (o[k][f], n[k][f]) for f in FIELDS if o[k][f] != n[k][f]}
        if fields:
            changed.append((n[k], fields))
    return added, removed, changed


def fmt(r):
    rid = f"#{r['id']:<4} " if r.get("id") else ""
    return (f"{rid}[{r['section']}] {r['date'] or '----------'}  {r['label']}"
            f"  -> {r['report_url'] or r['table_url'] or ''}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", type=Path, default=DEFAULT_DB, help="SQLite database file")
    ap.add_argument("--dry-run", action="store_true", help="do not write to the database")
    ap.add_argument("--from-file", type=Path, help="use a saved API JSON instead of fetching")
    args = ap.parse_args()

    try:
        old_rows = load_rows(args.db)
        page = json.loads(args.from_file.read_text()) if args.from_file else fetch_page(PATH)
        new_rows = parse_rows(extract_html(page))
    except Exception as e:  # database, network, JSON, HTML
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    if not new_rows or len(new_rows) < len(old_rows) / 2:
        print(f"ERROR: parsed {len(new_rows)} rows (stored: {len(old_rows)}); "
              "has the page layout changed? Database not modified.", file=sys.stderr)
        return 2

    dupes = len(new_rows) - len({r["key"] for r in new_rows})
    if dupes:
        print(f"WARNING: {dupes} row(s) link the same PDF; only one of each is tracked.",
              file=sys.stderr)

    page_changed = page.get("data", {}).get("changed")
    added, removed, changed = diff(old_rows, new_rows)

    if not args.dry_run:
        try:
            save(args.db, new_rows, added, changed, removed, page_changed)
        except sqlite3.Error as e:
            print(f"ERROR: database: {e}", file=sys.stderr)
            return 2

    if not old_rows:
        print(f"First run: {len(new_rows)} rows.")
    for r in sorted(added, key=lambda r: r["date"] or ""):
        print("+ NEW      " + fmt(r))
    for r, fields in changed:
        what = "; ".join(f"{f}: {a!r} -> {b!r}" for f, (a, b) in fields.items())
        print("~ CHANGED  " + fmt(r) + "\n           " + what)
    for r in removed:
        print("- REMOVED  " + fmt(r))
    if not (added or removed or changed):
        print(f"No changes ({len(new_rows)} rows, page last modified {page_changed}).")

    return 1 if (added or removed or changed) else 0


if __name__ == "__main__":
    sys.exit(main())
