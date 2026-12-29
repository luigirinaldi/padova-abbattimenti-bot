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
import sys
import urllib.parse
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from html import escape, unescape
from pathlib import Path
from typing import Any, NoReturn

import sqlalchemy as sa
from sqlalchemy.orm import DeclarativeBase, Mapped, MappedAsDataclass, Session, mapped_column
from telegram import Bot, LinkPreviewOptions

API = "https://www.comune.padova.it/api/entity?path=/"
SITE = "https://www.comune.padova.it/"
DEFAULT_PATH = "interventi-sugli-alberi-area-pubblica"
DEFAULT_DB = Path(__file__).with_name("fellings.db")


class Section(Enum):
    """The two tables, in page order."""
    STREET_TREES = "street_trees", "Alberature stradali"
    GREEN_AREAS = "green_areas", "Aree verdi"

    def __init__(self, key: str, title: str) -> None:
        self.key = key       # name in the database and the log
        self.title = title   # name in the Telegram message and, in capitals, in the page's heading

    def __str__(self) -> str:
        return self.key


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


class SpecError(Exception):
    """The page does not match the expected layout."""


# --- The Comune's site ---

def is_pdf(url: str) -> bool:
    return url.startswith("https://") and url.lower().endswith(".pdf")


def fetch_page(path: str) -> dict[str, Any]:
    """The API's JSON for a page of the site."""
    req = urllib.request.Request(API + path, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        answer: dict[str, Any] = json.load(r)
    return answer


def last_modified(page: dict[str, Any]) -> dt.datetime:
    """The page's own last-modified time, in UTC."""
    return dt.datetime.fromisoformat(page["data"]["changed"]).astimezone(dt.timezone.utc)


def extract_html(page: dict[str, Any]) -> str:
    """The HTML with the two tables, from its fixed place in the API JSON."""
    try:
        html: str = page["data"]["information_partials"][0]["text_body"]["processed"]
        return html
    except (KeyError, IndexError, TypeError) as e:
        raise SpecError("no HTML at data.information_partials[0].text_body.processed in the API JSON "
                        f"({type(e).__name__}: {e}); has the page structure changed?") from e


def resolve_redirect(url: str) -> str:
    """Special case for the older reports: return the PDF a padovanet.it page link redirects to."""
    if is_pdf(url):
        return url
    answer = fetch_page(urllib.parse.urlsplit(url).path.lstrip("/"))
    target = urllib.parse.urljoin(SITE, answer.get("redirect") or "")
    if not (answer.get("is_redirected") and is_pdf(target)):
        raise SpecError(f"{url} does not redirect to a PDF (API answer: {json.dumps(answer)[:200]})")
    return target


# --- Parsing: page -> RawTable -> Felling ---

def clean(s: str) -> str:
    """Plain text: entities decoded, zero-width spaces and &nbsp; from the CMS turned into spaces."""
    return " ".join(unescape(s).replace("\u200b", " ").split())


def find_date(text: str) -> dt.date | None:
    """First dd/mm/yyyy date in the text (or None)."""
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)
    try:
        return dt.date(int(m[3]), int(m[2]), int(m[1])) if m else None
    except ValueError:
        return None


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


class Base(MappedAsDataclass, DeclarativeBase):
    """Subclasses are both dataclasses and database tables.

    SQLite has no time zones: store every datetime in UTC, it is read back without one.
    """
    type_annotation_map = {
        Section: sa.Enum(Section, values_callable=lambda sections: [s.key for s in sections]),
        list[str]: sa.JSON,
    }


class Felling(Base):
    """One published notice: a row of one of the page's tables."""
    __tablename__ = "fellings"
    __table_args__ = (
        sa.UniqueConstraint("page", "section", "seq"),
        sa.UniqueConstraint("page", "section", "label", "report_text", "table_urls", "report_urls"),
    )

    # Set when the row is stored
    id: Mapped[int] = mapped_column(init=False, primary_key=True)
    page: Mapped[str] = mapped_column(init=False)   # page path, as in --path
    first_seen: Mapped[dt.datetime] = mapped_column(init=False, insert_default=utc_now)

    section: Mapped[Section]
    seq: Mapped[int]                 # position from the bottom of the table (oldest = 0)
    label: Mapped[str]               # text of column 1, Italian as on the site
    report_text: Mapped[str]         # text of column 2, link texts joined with " | "
    table_urls: Mapped[list[str]]    # PDF links in column 1 (may be empty)
    report_urls: Mapped[list[str]]   # PDF links in column 2 (at least one)
    date: Mapped[dt.date | None]     # publication date from the label
    republished: Mapped[bool]        # the label says "già pubblicato in data ..."
    raw_html: Mapped[str]            # the row's <tr>...</tr> exactly as published

    @classmethod
    def from_html(cls, section: Section, seq: int, tr: str, follow_redirects: bool = False) -> "Felling":
        """Parse one <tr>...</tr>; anything but two cells of text, PDF links and <br> is a SpecError."""
        def fail(why: str) -> NoReturn:
            raise SpecError(f"{section}: {why}: {tr[:300]!r}")

        def parse_cell(html: str) -> tuple[str, list[str]]:
            """The cell's plain text and its links."""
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
        label, table_urls = parse_cell(cells[1])
        report_text, report_urls = parse_cell(cells[2])
        if not label:
            fail("empty first column")
        if not report_urls:
            fail("no report link in the second column")
        return cls(section=section, seq=seq, label=label, report_text=report_text,
                   table_urls=table_urls, report_urls=report_urls, date=find_date(label),
                   republished="già pubblicat" in label.lower(), raw_html=tr)

    def to_message(self) -> str:
        """This row's part of the Telegram message (HTML): label and PDF links."""
        def links(name: str, urls: list[str]) -> list[str]:
            return [f'<a href="{escape(u)}">{name}{f" {i}" if len(urls) > 1 else ""}</a>'
                    for i, u in enumerate(urls, 1)]

        return (f"<b>{self.section.title}</b>: {escape(self.label)}\n"
                + " | ".join(links("Elenco alberi", self.table_urls) + links("Relazione", self.report_urls)))

    def __str__(self) -> str:
        return f"[{self.section}] {self.date or '----------'}  {self.label}  -> {'  '.join(self.report_urls)}"


class Run(Base):
    """One run that stored its results."""
    __tablename__ = "runs"

    id: Mapped[int] = mapped_column(init=False, primary_key=True)
    fetched_at: Mapped[dt.datetime] = mapped_column(init=False, insert_default=utc_now)
    page: Mapped[str]                   # page path, as in --path
    page_changed: Mapped[dt.datetime]   # the page's own last-modified timestamp
    n_rows: Mapped[int]
    n_added: Mapped[int]


@dataclass
class RawTable:
    """Consecutive rows of one table as raw HTML, newest first, without the header row."""
    section: Section
    html: str

    @classmethod
    def from_html(cls, section: Section, before: str, table: str) -> "RawTable":
        """Check the heading (the last one in the HTML before the table) and the header row."""
        headings = [h for h in map(clean, re.findall(r"<strong>(.*?)</strong>", before, re.S)) if h]
        if not headings or section.title.upper() not in headings[-1].upper():
            raise SpecError(f"{section}: expected a heading with {section.title.upper()!r} before the table, "
                            f"found {headings[-1:]}")
        if not table.startswith(HEADER_ROW):
            raise SpecError(f"{section}: first row is not the expected header: {table[:200]!r}")
        return cls(section, table.removeprefix(HEADER_ROW))

    def strip_stored(self, stored: Sequence[Felling]) -> "RawTable":
        """The append-only check, on the literal HTML: new == (new - old) ++ old.

        Takes the stored rows (oldest first) off the bottom; the table returned has only the new ones.
        """
        old = "".join(row.raw_html for row in reversed(stored))   # the page lists newest first
        new = self.html.removesuffix(old)
        if self.html != new + old:
            missing = [f"#{row.id}" for row in stored if row.raw_html not in self.html]
            raise SpecError(f"{self.section}: the stored rows are not all at the bottom of the table, unchanged: "
                            + (f"{', '.join(missing)} edited or removed" if missing else "rows moved or inserted"))
        return RawTable(self.section, new)

    def parse(self, first_seq: int, follow_redirects: bool = False) -> list[Felling]:
        """The rows as fellings, newest first; the bottom one gets seq = first_seq."""
        rows = ROW.findall(self.html)
        if "".join(rows) != self.html:
            raise SpecError(f"{self.section}: unexpected content between rows: {ROW.sub('', self.html)[:200]!r}")
        top_seq = first_seq + len(rows) - 1
        return [Felling.from_html(self.section, top_seq - i, tr, follow_redirects) for i, tr in enumerate(rows)]


def split_tables(html: str) -> tuple[RawTable, RawTable]:
    """The page's two tables: street trees, green areas."""
    parts = TABLE.split(html)
    if len(parts) != 5 or html.count("<table") != 2:
        raise SpecError(f"expected 2 plain tables, found {len(parts) // 2} (<table> tags: {html.count('<table')})")
    before_street, street, before_green, green, _ = parts
    return (RawTable.from_html(Section.STREET_TREES, before_street, street),
            RawTable.from_html(Section.GREEN_AREAS, before_green, green))


# --- Telegram ---

def telegram_message(added: list[Felling], path: str) -> str:
    """One Italian message (Telegram HTML): the newest felling, how many others, and a link to the page."""
    *others, newest = added   # oldest first
    parts = ["<b>Nuovi abbattimenti di alberi pubblicati</b>", newest.to_message()]
    if others:
        parts.append(f"… e altri {len(others)}" if len(others) > 1 else "… e un altro")
    parts.append(f'<a href="{escape(SITE + path)}">Pagina del Comune</a>')
    return "\n\n".join(parts)


async def send_telegram(text: str) -> None:
    async with Bot(os.environ["TELEGRAM_TOKEN"]) as bot:
        await bot.send_message(os.environ["TELEGRAM_CHAT_ID"], text, parse_mode="HTML",
                               link_preview_options=LinkPreviewOptions(is_disabled=True))


# --- Command line ---

def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Tracks tree-felling notices published by the Comune di Padova.")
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
    return args


def main() -> int:
    args = parse_args()
    try:
        page = json.loads(args.from_file.read_text()) if args.from_file else fetch_page(args.path)
        tables = split_tables(extract_html(page))

        engine = sa.create_engine(f"sqlite:///{args.db}", hide_parameters=True)
        Base.metadata.create_all(engine)
        # One transaction: committed at the end of the block, undone if anything in it fails.
        with Session(engine, expire_on_commit=False) as session, session.begin():
            stored = session.scalars(sa.select(Felling).where(Felling.page == args.path).order_by(Felling.seq)).all()
            added: list[Felling] = []
            for table in tables:
                old = [f for f in stored if f.section is table.section]
                added += table.strip_stored(old).parse(len(old), args.follow_redirects)
            added.sort(key=lambda f: (f.date or dt.date.min, f.seq))   # oldest first, so ids roughly follow publication order
            for f in added:
                f.page = args.path
                if args.follow_redirects:  # older reports: one API request per legacy link
                    f.table_urls = [resolve_redirect(u) for u in f.table_urls]
                    f.report_urls = [resolve_redirect(u) for u in f.report_urls]

            n_rows = len(stored) + len(added)
            page_changed = last_modified(page)
            if not args.dry_run:
                session.add_all([*added, Run(args.path, page_changed, n_rows, len(added))])
                session.flush()   # insert now, so that database errors come before sending
                if args.send and stored and added:
                    asyncio.run(send_telegram(telegram_message(added, args.path)))
    except SpecError as e:
        print(f"ERROR: the page does not match the expected layout: {e}", file=sys.stderr)
        return 2
    except Exception as e:  # database, network, JSON, Telegram
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    if not stored:
        print(f"First run for {args.path}: {n_rows} rows.")
    for f in added:
        print(f"+ NEW  {f}")
    if not added:
        print(f"No changes in {args.path} ({n_rows} rows, page last modified {page_changed}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
