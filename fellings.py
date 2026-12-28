#!/usr/bin/env python3
"""Minimal tracker for tree-felling notices published by the Comune di Padova.

Fetches the "interventi sugli alberi in area pubblica" page through the site's
JSON API, parses its two tables (street trees / green areas) and stores the rows
in a SQLite database (fellings.db).

The page is expected to only grow on top: for each table, the stored rows must
reappear unchanged (same raw HTML, same order) at the bottom, and only the rows
above them are new. Anything outside that, or outside the expected page layout,
is an error and nothing is written.

Exit codes: 0 = no new rows, 1 = new rows, 2 = error (network, database, layout).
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

SECTIONS = ("street_trees", "green_areas")
HEADER_ROW = ("<tr><td><strong>Elenco alberi</strong></td>"
              "<td><strong>Informazioni sugli alberi</strong></td></tr>")
ROW_TAGS = {"td", "a", "br"}   # the only tags allowed inside a data row

SCHEMA = """
CREATE TABLE IF NOT EXISTS fellings (
    id          INTEGER PRIMARY KEY,   -- assigned by SQLite
    section     TEXT NOT NULL,         -- street_trees | green_areas
    seq         INTEGER NOT NULL,      -- position from the bottom of the table (oldest = 0)
    label       TEXT NOT NULL,         -- text of column 1, Italian as on the site
    report_text TEXT NOT NULL,         -- text of column 2, link texts joined with " | "
    table_urls  TEXT NOT NULL,         -- JSON array of the PDF links in column 1 (may be [])
    report_urls TEXT NOT NULL,         -- JSON array of the PDF links in column 2 (at least one)
    date        TEXT,                  -- publication date from the label, YYYY-MM-DD
    republished INTEGER NOT NULL,      -- 1 if the label says "già pubblicato in data ..."
    raw_html    TEXT NOT NULL,         -- the row's <tr>...</tr> exactly as published
    first_seen  TEXT NOT NULL,         -- UTC time of the run that added the row
    UNIQUE (section, seq),
    UNIQUE (section, label, report_text, table_urls, report_urls)
);
CREATE TABLE IF NOT EXISTS runs (
    id           INTEGER PRIMARY KEY,
    fetched_at   TEXT NOT NULL,
    page_changed TEXT,                 -- the page's own last-modified timestamp
    n_rows       INTEGER NOT NULL,
    n_added      INTEGER NOT NULL
);
"""
COLUMNS = ("section", "seq", "label", "report_text", "table_urls", "report_urls",
           "date", "republished", "raw_html")


class SpecError(Exception):
    """The page does not match the expected layout."""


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


def clean(s):
    s = re.sub(r"[\u200b\u00a0]", " ", s)   # zero-width spaces and &nbsp; from the CMS
    return re.sub(r"\s+", " ", s).strip()


class TableParser(HTMLParser):
    """Collect the tables of the page, each with its rows' raw HTML, cells and links.

    tables: [(heading, [row])], row = {"raw_html", "tags", "cells": [(text, [(url, link_text)])]}
    Raises SpecError on any structure it does not expect.
    """

    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.html = html
        self.line_starts = [0] + [m.end() for m in re.finditer("\n", html)]
        self.tables = []
        self.heading = ""          # last <strong> text seen outside a table
        self.table = self.row = self.cell = self.link = None
        self.strong = None         # text parts of a <strong> outside a table

    def abs_pos(self):
        """Absolute position in self.html of the tag being handled (HTMLParser.offset is its column)."""
        line, col = self.getpos()
        return self.line_starts[line - 1] + col

    def fail(self, msg):
        at = self.abs_pos()
        raise SpecError(f"{msg} near {self.html[at:at + 150]!r}")

    def handle_starttag(self, tag, attrs):
        if self.table is None:
            if tag == "table":
                self.table = []
                self.tables.append((self.heading, self.table))
            elif tag in ("tr", "td", "tbody"):
                self.fail(f"<{tag}> outside a table")
            elif tag == "strong":
                self.strong = []
            return
        if self.row is None:
            if tag == "tr":
                start = self.abs_pos()
                if self.html[start:start + 3].lower() != "<tr":
                    self.fail("internal error: <tr> offset mismatch")
                self.row = {"start": start, "tags": set(), "cells": []}
            elif tag != "tbody":
                self.fail(f"<{tag}> inside a table but outside a row")
            return
        self.row["tags"].add(tag)
        if tag in ("table", "tr"):
            self.fail(f"<{tag}> inside a row")
        elif tag == "td":
            if self.cell is not None:
                self.fail("<td> inside an open cell")
            self.cell = {"text": [], "links": []}
        elif self.cell is None:
            self.fail(f"<{tag}> inside a row but outside a cell")
        elif tag == "a":
            if self.link is not None:
                self.fail("nested <a>")
            if [k for k, _ in attrs] != ["href"]:
                self.fail(f"<a> with attributes {[k for k, _ in attrs]}, expected only href")
            self.link = {"url": dict(attrs)["href"], "text": []}
        elif tag == "br":
            self.cell["text"].append(" | ")

    def handle_endtag(self, tag):
        if self.table is None:
            if tag == "strong" and self.strong is not None:
                text = clean("".join(self.strong))
                if text:
                    self.heading = text
                self.strong = None
            return
        if tag == "a" and self.link is not None:
            self.cell["links"].append((self.link["url"], clean("".join(self.link["text"]))))
            self.link = None
        elif tag == "td" and self.cell is not None:
            if self.link is not None:
                self.fail("unclosed <a>")
            self.row["cells"].append((clean("".join(self.cell["text"])), self.cell["links"]))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            if self.cell is not None:
                self.fail("unclosed <td>")
            at = self.abs_pos()
            if self.html[at:at + 4].lower() != "</tr":
                self.fail("internal error: </tr> offset mismatch")
            self.row["raw_html"] = self.html[self.row.pop("start"):self.html.index(">", at) + 1]
            self.table.append(self.row)
            self.row = None
        elif tag == "table":
            if self.row is not None:
                self.fail("unclosed <tr>")
            self.table = None

    def handle_data(self, data):
        if self.cell is not None:
            self.cell["text"].append(data)
            if self.link is not None:
                self.link["text"].append(data)
        elif self.table is not None:
            if clean(data):
                self.fail(f"text {data!r} inside a table but outside a cell")
        elif self.strong is not None:
            self.strong.append(data)

    def close(self):
        super().close()
        if self.table is not None:
            raise SpecError("unclosed <table>")


def section_key(heading):
    """Map the Italian table heading to a stable English key."""
    h = heading.upper()
    if "STRADAL" in h:        # "ELENCO ABBATTIMENTI ALBERATURE STRADALI"
        return "street_trees"
    if "AREE VERDI" in h:     # "ELENCO ABBATTIMENTI ALBERATURE IN AREE VERDI"
        return "green_areas"
    return heading or "(no heading)"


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


def identity(r):
    return (r["section"], r["label"], r["report_text"], tuple(r["table_urls"]), tuple(r["report_urls"]))


def parse_rows(html):
    """Parse and validate the page; rows are returned in page order (newest first)."""
    p = TableParser(html)
    p.feed(html)
    p.close()

    sections = [section_key(h) for h, _ in p.tables]
    if sorted(sections) != sorted(SECTIONS):
        raise SpecError(f"expected one table each for {list(SECTIONS)}, found {sections}")

    rows = []
    for heading, table in p.tables:
        section = section_key(heading)
        if not table or table[0]["raw_html"] != HEADER_ROW:
            got = table[0]["raw_html"][:200] if table else "(empty table)"
            raise SpecError(f"{section}: first row is not the expected header: {got!r}")
        data = table[1:]
        for i, r in enumerate(data):
            where = f"{section}, row {i} from the top"
            extra = r["tags"] - ROW_TAGS
            if extra:
                raise SpecError(f"{where}: unexpected tag(s) {sorted(extra)}: {r['raw_html'][:200]!r}")
            if len(r["cells"]) != 2:
                raise SpecError(f"{where}: {len(r['cells'])} cells, expected 2: {r['raw_html'][:200]!r}")
            (label, table_links), (report_text, report_links) = r["cells"]
            if not label:
                raise SpecError(f"{where}: empty first column: {r['raw_html'][:200]!r}")
            if not report_links:
                raise SpecError(f"{where}: no report link in the second column: {r['raw_html'][:200]!r}")
            for url, _ in table_links + report_links:
                if not (url.startswith("https://") and url.lower().endswith(".pdf")):
                    raise SpecError(f"{where}: link is not an https PDF: {url!r}")
            rows.append({
                "section": section,
                "seq": len(data) - 1 - i,
                "label": label,
                "report_text": report_text,
                "table_urls": [u for u, _ in table_links],
                "report_urls": [u for u, _ in report_links],
                "date": iso_date(label),
                "republished": "già pubblicat" in label.lower(),
                "raw_html": r["raw_html"],
            })

    seen = set()
    for r in rows:
        if identity(r) in seen:
            raise SpecError(f"{r['section']}: duplicate row: {r['raw_html'][:200]!r}")
        seen.add(identity(r))
    return rows


def check_append_only(old, new):
    """new == (new - old) ++ old, per section, comparing raw HTML. Returns the new rows."""
    added = []
    for section in SECTIONS:
        o = [r for r in old if r["section"] == section]   # page order (seq DESC)
        n = [r for r in new if r["section"] == section]
        k = len(n) - len(o)
        if k < 0:
            raise SpecError(f"{section}: page has {len(n)} rows but {len(o)} are stored; rows were removed")
        for i, (a, b) in enumerate(zip(o, n[k:])):
            if a["raw_html"] != b["raw_html"]:
                raise SpecError(f"{section}: stored row #{a['id']} should be at position {k + i} from the top, "
                                f"but the HTML differs\n  stored: {a['raw_html'][:300]}\n  page:   {b['raw_html'][:300]}")
        added += n[:k]
    return added


def load_rows(db):
    """Stored rows in page order (read-only); [] if there is no database yet."""
    if not db.exists():
        return []
    con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'fellings'").fetchone():
            return []
        rows = [dict(r) for r in con.execute(
            "SELECT id, " + ", ".join(COLUMNS) + " FROM fellings ORDER BY section, seq DESC")]
    finally:
        con.close()
    for r in rows:
        r["table_urls"] = json.loads(r["table_urls"])
        r["report_urls"] = json.loads(r["report_urls"])
        r["republished"] = bool(r["republished"])
    return rows


def save(db, added, n_rows, page_changed):
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    insert = (f"INSERT INTO fellings ({', '.join(COLUMNS)}, first_seen) "
              f"VALUES ({', '.join(':' + c for c in COLUMNS)}, :first_seen)")
    con = sqlite3.connect(db)
    try:
        con.executescript(SCHEMA)
        with con:  # one transaction
            # Insert in date order so ids roughly follow publication order.
            for r in sorted(added, key=lambda r: (r["date"] or "", r["seq"])):
                params = {**r, "first_seen": now,
                          "table_urls": json.dumps(r["table_urls"], ensure_ascii=False),
                          "report_urls": json.dumps(r["report_urls"], ensure_ascii=False)}
                r["id"] = con.execute(insert, params).lastrowid
            con.execute("INSERT INTO runs (fetched_at, page_changed, n_rows, n_added) VALUES (?, ?, ?, ?)",
                        (now, page_changed, n_rows, len(added)))
    finally:
        con.close()


def fmt(r):
    rid = f"#{r['id']:<4} " if r.get("id") else ""
    return (f"{rid}[{r['section']}] {r['date'] or '----------'}  {r['label']}"
            f"  -> {'  '.join(r['report_urls'])}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", type=Path, default=DEFAULT_DB, help="SQLite database file")
    ap.add_argument("--dry-run", action="store_true", help="do not write to the database")
    ap.add_argument("--from-file", type=Path, help="use a saved API JSON instead of fetching")
    args = ap.parse_args()

    try:
        old = load_rows(args.db)
        page = json.loads(args.from_file.read_text()) if args.from_file else fetch_page(PATH)
        new = parse_rows(extract_html(page))
        added = check_append_only(old, new)
    except SpecError as e:
        print(f"ERROR: the page does not match the expected layout: {e}", file=sys.stderr)
        return 2
    except Exception as e:  # database, network, JSON
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    page_changed = page.get("data", {}).get("changed")
    if not args.dry_run:
        try:
            save(args.db, added, len(new), page_changed)
        except sqlite3.Error as e:
            print(f"ERROR: database: {e}", file=sys.stderr)
            return 2

    if not old:
        print(f"First run: {len(new)} rows.")
    for r in sorted(added, key=lambda r: (r["date"] or "", r["seq"])):
        print("+ NEW  " + fmt(r))
    if not added:
        print(f"No changes ({len(new)} rows, page last modified {page_changed}).")
    return 1 if added else 0


if __name__ == "__main__":
    sys.exit(main())
