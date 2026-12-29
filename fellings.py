#!/usr/bin/env python3
"""Minimal tracker for tree-felling notices published by the Comune di Padova.

Fetches the "interventi sugli alberi in area pubblica" page (or another page
with the same layout, chosen with --path, e.g. a yearly archive) through the
site's JSON API, parses its two tables (street trees / green areas) and stores
the rows in a SQLite database (fellings.db), separately for each page.

The page is expected to only grow on top: for each table, the stored rows must
reappear unchanged (same raw HTML, same order) at the bottom, and only the rows
above them are new. Anything outside that, or outside the expected page layout,
is an error and nothing is written.

With --send, new rows are also announced in one Telegram message.

Exit codes: 0 = success (with or without new rows), 2 = error (network, database, layout).
"""
import argparse
import asyncio
import datetime as dt
import json
import os
import re
import sqlite3
import sys
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from html import escape, unescape
from pathlib import Path

from telegram import Bot, LinkPreviewOptions

API = "https://www.comune.padova.it/api/entity?path=/"
SITE = "https://www.comune.padova.it/"
DEFAULT_PATH = "interventi-sugli-alberi-area-pubblica"
DEFAULT_DB = Path(__file__).with_name("fellings.db")

# The two tables, in page order: section -> (text in its heading, name in the message)
SECTIONS = {"street_trees": ("ALBERATURE STRADALI", "Alberature stradali"),
            "green_areas": ("AREE VERDI", "Aree verdi")}
HEADER_ROW = ("<tr><td><strong>Elenco alberi</strong></td>"
              "<td><strong>Informazioni sugli alberi</strong></td></tr>")

# Regexes are enough because the layout is fixed: whatever they don't match is an error.
TABLE = re.compile(r"<table[^>]*><tbody>(.*?)</tbody></table>", re.S)
ROW = re.compile(r"<tr>.*?</tr>", re.S)
CELLS = re.compile(r"<tr><td>(.*?)</td><td>(.*?)</td></tr>", re.S)
LINK = re.compile(r'<a href="([^"]+)">(.*?)</a>', re.S)

# Special case for the older reports (the 2024 archive): their links point to old
# padovanet.it pages instead of PDFs, and one link has target="_blank". On
# comune.padova.it those pages are redirects to the PDF; the API returns them as
# {"is_redirected": true, "redirect": "/sites/default/files/....pdf"}.
# Only with --follow-redirects are such links accepted, and each one is resolved to
# its PDF before a new row is stored. Without the flag the rules stay strict.
LEGACY_HOSTS = {"padovanet.it", "www.padovanet.it"}

MESSAGE_LIMIT = 4096   # Telegram's maximum message length

SCHEMA = """
CREATE TABLE IF NOT EXISTS fellings (
    id          INTEGER PRIMARY KEY,   -- assigned by SQLite
    page        TEXT NOT NULL,         -- page path, e.g. interventi-sugli-alberi-area-pubblica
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
    UNIQUE (page, section, seq),
    UNIQUE (page, section, label, report_text, table_urls, report_urls)
);
CREATE TABLE IF NOT EXISTS runs (
    id           INTEGER PRIMARY KEY,
    fetched_at   TEXT NOT NULL,
    page         TEXT NOT NULL,        -- page path that was fetched
    page_changed TEXT,                 -- the page's own last-modified timestamp
    n_rows       INTEGER NOT NULL,
    n_added      INTEGER NOT NULL
);
"""


class SpecError(Exception):
    """The page does not match the expected layout."""


def is_pdf(url):
    return url.startswith("https://") and url.lower().endswith(".pdf")


def resolve_redirect(url):
    """Special case for the older reports: return the PDF a padovanet.it page link redirects to."""
    if is_pdf(url):
        return url
    d = fetch_page(urllib.parse.urlsplit(url).path.lstrip("/"))
    target = urllib.parse.urljoin(SITE, d.get("redirect") or "")
    if not (d.get("is_redirected") and is_pdf(target)):
        raise SpecError(f"{url} does not redirect to a PDF (API answer: {json.dumps(d)[:200]})")
    return target


def fetch_page(path):
    req = urllib.request.Request(API + path, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def extract_html(page):
    """The HTML with the two tables, from its fixed place in the API JSON."""
    try:
        return page["data"]["information_partials"][0]["text_body"]["processed"]
    except (KeyError, IndexError, TypeError) as e:
        raise SpecError("no HTML at data.information_partials[0].text_body.processed in the API JSON "
                        f"({type(e).__name__}: {e}); has the page structure changed?") from e


def clean(s):
    """Plain text: entities decoded, zero-width spaces and &nbsp; from the CMS turned into spaces."""
    return " ".join(unescape(s).replace("\u200b", " ").split())


def iso_date(text):
    """First dd/mm/yyyy date in the text, as YYYY-MM-DD (or None)."""
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)
    try:
        return dt.date(int(m[3]), int(m[2]), int(m[1])).isoformat() if m else None
    except ValueError:
        return None


@dataclass
class Felling:
    """One published notice: a row of the page and, with the same field names, of the database."""
    section: str
    seq: int
    label: str
    report_text: str
    table_urls: list[str]
    report_urls: list[str]
    date: str | None
    republished: bool
    raw_html: str

    @classmethod
    def from_html(cls, section, seq, tr, follow_redirects=False):
        """Parse one <tr>...</tr>; anything but two cells of text, PDF links and <br> is a SpecError."""
        def fail(why):
            raise SpecError(f"{section}: {why}: {tr[:300]!r}")

        def cell(html):
            text = re.sub(r"<br ?/?>", " | ", LINK.sub(r"\2", html))
            if "<" in text:
                fail(f"unexpected HTML {text[text.index('<'):][:60]!r}")
            urls = [unescape(url) for url, _ in LINK.findall(html)]
            for url in urls:
                legacy = follow_redirects and urllib.parse.urlsplit(url).hostname in LEGACY_HOSTS
                if not (is_pdf(url) or legacy):
                    fail(f"link is not an https PDF: {url!r}")
            return clean(text), urls

        cells = CELLS.fullmatch(tr.replace(' target="_blank"', "") if follow_redirects else tr)
        if not cells:
            fail("row doesn't have two plain cells")
        (label, table_urls), (report_text, report_urls) = map(cell, cells.groups())
        if not label:
            fail("empty first column")
        if not report_urls:
            fail("no report link in the second column")
        return cls(section, seq, label, report_text, table_urls, report_urls,
                   iso_date(label), "già pubblicat" in label.lower(), tr)

    def to_message(self):
        """This row's part of the Telegram message (HTML): label and PDF links."""
        def links(name, urls):
            return [f'<a href="{escape(u)}">{name}{f" {i}" if len(urls) > 1 else ""}</a>'
                    for i, u in enumerate(urls, 1)]

        return (f"<b>{SECTIONS[self.section][1]}</b>: {escape(self.label)}\n"
                + " | ".join(links("Elenco alberi", self.table_urls) + links("Relazione", self.report_urls)))

    def __str__(self):
        return f"[{self.section}] {self.date or '----------'}  {self.label}  -> {'  '.join(self.report_urls)}"


def split_tables(html):
    """Check the page layout; return {section: HTML of its rows}, without the header rows."""
    parts = TABLE.split(html)   # [before, table 1, between, table 2, after]
    if len(parts) != 5 or html.count("<table") != 2:
        raise SpecError(f"expected 2 plain tables, found {len(parts) // 2} (<table> tags: {html.count('<table')})")

    tables = {}
    for (section, (title, _)), before, table in zip(SECTIONS.items(), parts[::2], parts[1::2]):
        headings = [h for h in map(clean, re.findall(r"<strong>(.*?)</strong>", before, re.S)) if h]
        if not headings or title not in headings[-1].upper():
            raise SpecError(f"{section}: expected a heading with {title!r} before the table, found {headings[-1:]}")
        if not table.startswith(HEADER_ROW):
            raise SpecError(f"{section}: first row is not the expected header: {table[:200]!r}")
        tables[section] = table.removeprefix(HEADER_ROW)
    return tables


def strip_stored(section, html, stored):
    """The append-only check, on the literal HTML: new == (new - old) ++ old.

    Takes the stored rows (oldest first) off the bottom of the table; what is left is new.
    """
    for id, raw in stored:
        if not html.endswith(raw):
            raise SpecError(f"{section}: stored row #{id} was edited, moved or removed\n"
                            f"  stored:        {raw[:300]}\n  page has here: {(ROW.findall(html) or ['nothing'])[-1][:300]}")
        html = html.removesuffix(raw)
    return html


def parse_rows(section, html, first_seq, follow_redirects=False):
    """Parse the HTML of consecutive rows, newest first; seq counts up from the last one."""
    rows = ROW.findall(html)
    if "".join(rows) != html:
        raise SpecError(f"{section}: unexpected content between rows: {ROW.sub('', html)[:200]!r}")
    return [Felling.from_html(section, first_seq + i, tr, follow_redirects)
            for i, tr in reversed(list(enumerate(reversed(rows))))]


def load_rows(db, page):
    """Stored (id, raw_html) of one page per section, oldest first (read-only)."""
    stored = {section: [] for section in SECTIONS}
    if not db.exists():
        return stored
    con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        if con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'fellings'").fetchone():
            for section, id, raw in con.execute(
                    "SELECT section, id, raw_html FROM fellings WHERE page = ? ORDER BY seq", (page,)):
                stored[section].append((id, raw))
        return stored
    finally:
        con.close()


def save(db, page, added, n_rows, page_changed, message=None):
    """Insert the new rows, send the message, then commit: if anything fails, nothing is stored."""
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    con = sqlite3.connect(db)
    try:
        con.executescript(SCHEMA)
        with con:  # one transaction, rolled back on any exception
            for f in added:
                row = {"page": page, **asdict(f), "first_seen": now}
                row |= {k: json.dumps(row[k], ensure_ascii=False) for k in ("table_urls", "report_urls")}
                con.execute(f"INSERT INTO fellings ({', '.join(row)}) VALUES (:{', :'.join(row)})", row)
            con.execute("INSERT INTO runs (fetched_at, page, page_changed, n_rows, n_added)"
                        " VALUES (?, ?, ?, ?, ?)", (now, page, page_changed, n_rows, len(added)))
            if message:
                asyncio.run(send_telegram(message))
    finally:
        con.close()


def telegram_message(added, path):
    """One Italian message (Telegram HTML); fellings that don't fit in MESSAGE_LIMIT become a count."""
    head = "<b>Nuovi abbattimenti di alberi pubblicati</b>"
    foot = f'<a href="{escape(SITE + path)}">Pagina del Comune</a>'
    blocks = [f.to_message() for f in added]
    for shown in range(len(blocks), -1, -1):
        rest = len(blocks) - shown
        more = [f"… e altri {rest}"] if rest else []
        text = "\n\n".join([head, *blocks[:shown], *more, foot])
        if len(text) <= MESSAGE_LIMIT:
            return text


async def send_telegram(text):
    async with Bot(os.environ["TELEGRAM_TOKEN"]) as bot:
        await bot.send_message(os.environ["TELEGRAM_CHAT_ID"], text, parse_mode="HTML",
                               link_preview_options=LinkPreviewOptions(is_disabled=True))


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--path", default=DEFAULT_PATH,
                    help="page to track, the part after comune.padova.it/, e.g. "
                         f"archivio-interventi-sugli-alberi-area-pubblica-anno-2025-0 (default: {DEFAULT_PATH})")
    ap.add_argument("--db", type=Path, default=DEFAULT_DB, help="SQLite database file")
    ap.add_argument("--dry-run", action="store_true", help="do not write to the database or send anything")
    ap.add_argument("--follow-redirects", action="store_true",
                    help="special case for the older reports (2024 archive): accept links to "
                         "padovanet.it pages and store the PDF each one redirects to")
    ap.add_argument("--send", action="store_true",
                    help="send new rows to Telegram, except on a page's first run; "
                         "needs TELEGRAM_TOKEN and TELEGRAM_CHAT_ID in the environment")
    ap.add_argument("--from-file", type=Path, help="use a saved API JSON instead of fetching")
    args = ap.parse_args()
    if args.send and not (os.environ.get("TELEGRAM_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID")):
        ap.error("--send needs TELEGRAM_TOKEN and TELEGRAM_CHAT_ID in the environment")

    try:
        stored = load_rows(args.db, args.path)
        page = json.loads(args.from_file.read_text()) if args.from_file else fetch_page(args.path)
        added = []
        for section, html in split_tables(extract_html(page)).items():
            new_html = strip_stored(section, html, stored[section])
            added += parse_rows(section, new_html, len(stored[section]), args.follow_redirects)
        if args.follow_redirects:  # older reports: one API request per legacy link of a new row
            for f in added:
                f.table_urls = [resolve_redirect(u) for u in f.table_urls]
                f.report_urls = [resolve_redirect(u) for u in f.report_urls]

        n_stored = sum(map(len, stored.values()))
        n_rows = n_stored + len(added)
        page_changed = page["data"].get("changed")
        message = telegram_message(added, args.path) if args.send and n_stored and added else None
        added.sort(key=lambda f: (f.date or "", f.seq))   # so ids roughly follow publication order
        if not args.dry_run:
            save(args.db, args.path, added, n_rows, page_changed, message)
    except SpecError as e:
        print(f"ERROR: the page does not match the expected layout: {e}", file=sys.stderr)
        return 2
    except Exception as e:  # database, network, JSON, Telegram
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    if not n_stored:
        print(f"First run for {args.path}: {n_rows} rows.")
    for f in added:
        print(f"+ NEW  {f}")
    if not added:
        print(f"No changes in {args.path} ({n_rows} rows, page last modified {page_changed}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
