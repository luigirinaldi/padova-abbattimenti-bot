"""Offline tests: no network, no Telegram, temporary databases. Run with `uv run pytest`.

page_before.json is a small cached page with 2 rows per table; page_after.json has one more row on top.
"""

import datetime as dt
import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from telegram.error import TelegramError

from tracker import fellings
from tracker.fellings import DEV_CHAT, HEADER_ROW, PUBLIC_CHAT, ROW, Felling, RawTable, Section, SpecError

HERE = Path(__file__).parent
PDF = "https://www.comune.padova.it/sites/default/files/x"


def page_html(name: str) -> str:
  return fellings.extract_html(json.loads((HERE / f"page_{name}.json").read_text()))


BEFORE, AFTER = page_html("before"), page_html("after")
STREET_NEW, STREET_OLD, GREEN_NEW, GREEN_OLD = [r for r in ROW.findall(BEFORE) if r != HEADER_ROW]
ADDED = ROW.findall(AFTER)[1]


class Tracker:
  """Runs the command line on a given page, with a temporary database and a fake Telegram."""

  def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    self.db, self.page = tmp / "test.db", tmp / "page.json"
    self.sent: list[str] = []  # to the public channel
    self.dev: list[str] = []  # to the dev channel
    self.down: set[str] = set()  # channels that fail
    self.monkeypatch = monkeypatch

    async def fake_send(chat: str, text: str) -> None:
      if chat in self.down:
        raise TelegramError("Telegram is down")
      {PUBLIC_CHAT: self.sent, DEV_CHAT: self.dev}[chat].append(text)

    monkeypatch.setattr(fellings, "send_telegram", fake_send)
    monkeypatch.setenv("TELEGRAM_TOKEN", "x")
    monkeypatch.setenv(PUBLIC_CHAT, "x")
    monkeypatch.setenv(DEV_CHAT, "x")
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)

  def run(self, html: str, *options: str) -> int:
    self.page.write_text(
      json.dumps(
        {"data": {"changed": "2026-12-17T15:48:24+01:00", "information_partials": [{"text_body": {"processed": html}}]}}
      )
    )
    self.monkeypatch.setattr(
      "sys.argv", ["fellings.py", "--db", str(self.db), "--from-file", str(self.page), "--send", *options]
    )
    return fellings.main()

  def rows(self) -> list[tuple[Any, ...]]:
    con = sqlite3.connect(self.db)
    try:
      return con.execute("SELECT * FROM fellings ORDER BY id").fetchall()
    finally:
      con.close()


@pytest.fixture
def tracker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Tracker:
  return Tracker(tmp_path, monkeypatch)


# --- Whole runs ---


def test_first_run_stores_everything_and_sends_nothing(tracker: Tracker) -> None:
  assert tracker.run(BEFORE) == 0
  assert len(tracker.rows()) == 4
  assert tracker.sent == []


def test_dates_are_stored_as_dates_and_utc_times(tracker: Tracker) -> None:
  tracker.run(BEFORE)
  con = sqlite3.connect(tracker.db)
  dates = con.execute("SELECT date FROM fellings ORDER BY id").fetchall()
  changed, fetched_at = con.execute("SELECT page_changed, fetched_at FROM runs").fetchone()
  con.close()
  assert dates == [("2026-08-18",), ("2026-10-21",), ("2026-10-29",), ("2026-12-03",)]
  assert changed == "2026-12-17 14:48:24.000000"
  age = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.datetime.fromisoformat(fetched_at)
  assert abs(age) < dt.timedelta(minutes=1)


def test_new_row_is_stored_and_sent_once(tracker: Tracker) -> None:
  tracker.run(BEFORE)
  old = tracker.rows()
  assert tracker.run(AFTER) == 0
  assert tracker.run(AFTER) == 0
  assert tracker.rows()[:4] == old and len(tracker.rows()) == 5
  assert len(tracker.sent) == 1
  assert "PROVA del bot" in tracker.sent[0] and "Alberature stradali" in tracker.sent[0]


def test_first_row_after_an_empty_page_is_sent(tracker: Tracker) -> None:
  """In January the page may be empty when the database is rebuilt."""
  empty = BEFORE
  for tr in (STREET_NEW, STREET_OLD, GREEN_NEW, GREEN_OLD):
    empty = empty.replace(tr, "")
  assert tracker.run(empty) == 0
  assert tracker.run(empty.replace(HEADER_ROW, HEADER_ROW + ADDED, 1)) == 0
  assert len(tracker.rows()) == 1 and len(tracker.sent) == 1


def test_failed_send_stores_nothing_and_is_retried(tracker: Tracker) -> None:
  tracker.run(BEFORE)
  tracker.down = {PUBLIC_CHAT}
  assert tracker.run(AFTER) == 2
  assert len(tracker.rows()) == 4
  assert len(tracker.dev) == 1 and "Telegram is down" in tracker.dev[0]
  tracker.down = set()
  assert tracker.run(AFTER) == 0
  assert len(tracker.rows()) == 5 and len(tracker.sent) == 1


def test_dry_run_changes_nothing(tracker: Tracker) -> None:
  assert tracker.run(BEFORE, "--dry-run") == 0
  assert tracker.rows() == []
  tracker.run(BEFORE)
  assert tracker.run(AFTER, "--dry-run") == 0
  assert len(tracker.rows()) == 4 and tracker.sent == []


def test_pages_are_tracked_separately(tracker: Tracker) -> None:
  tracker.run(BEFORE)
  assert tracker.run(AFTER, "--path", "another-page") == 0
  assert tracker.run(BEFORE) == 0
  assert len(tracker.rows()) == 9 and tracker.sent == []


@pytest.mark.parametrize("variable", ["TELEGRAM_TOKEN", PUBLIC_CHAT, DEV_CHAT])
def test_send_needs_all_variables(tracker: Tracker, variable: str) -> None:
  tracker.monkeypatch.delenv(variable)
  with pytest.raises(SystemExit) as e:
    tracker.run(BEFORE)
  assert e.value.code == 2


def test_dev_channel_hears_when_nothing_is_new(tracker: Tracker) -> None:
  tracker.run(BEFORE)
  tracker.run(AFTER)
  assert tracker.dev == []  # first run and new fellings: nothing to report
  tracker.run(AFTER, "--dry-run")
  assert tracker.dev == []
  assert tracker.run(AFTER) == 0
  assert len(tracker.dev) == 1 and tracker.dev[0].startswith("No changes in")


def test_dev_channel_hears_about_errors(tracker: Tracker) -> None:
  assert tracker.run(BEFORE.replace(STREET_OLD, "<tr><td>x</td></tr>")) == 2
  assert "two plain cells" in tracker.dev[0] and "&lt;tr&gt;&lt;td&gt;x" in tracker.dev[0]
  assert tracker.sent == []


def test_long_error_is_cut(tracker: Tracker) -> None:
  tracker.down = {PUBLIC_CHAT}
  fellings.send_dev("x" * 9000)
  assert tracker.dev == ["x" * 4000]


def test_dev_channel_down(tracker: Tracker) -> None:
  tracker.run(BEFORE)
  tracker.down = {DEV_CHAT}
  assert tracker.run("<p>niente</p>") == 2
  assert tracker.run(AFTER) == 0  # new fellings don't depend on it
  assert len(tracker.sent) == 1
  assert tracker.run(AFTER) == 2  # but a broken dev channel is noticed


@pytest.mark.parametrize(
  "html",
  [
    pytest.param(BEFORE.replace(STREET_OLD, STREET_OLD.replace("Abbattimenti", "Abbattimento")), id="old row edited"),
    pytest.param(BEFORE.replace(STREET_OLD, ""), id="oldest row removed"),
    pytest.param(BEFORE.replace(GREEN_NEW, ""), id="newest row removed"),
    pytest.param(BEFORE.replace(STREET_NEW + STREET_OLD, STREET_OLD + STREET_NEW), id="rows swapped"),
    pytest.param(BEFORE.replace(STREET_OLD, ADDED + STREET_OLD), id="row inserted in the middle"),
    pytest.param(BEFORE.replace(STREET_OLD, STREET_OLD + ADDED), id="row added at the bottom"),
    pytest.param(BEFORE.replace(HEADER_ROW, HEADER_ROW + STREET_OLD, 1), id="new row duplicates an old one"),
    pytest.param(AFTER.replace("</a> (tabella", "</a><b>x</b> (tabella", 1), id="malformed new row"),
    pytest.param(AFTER.replace(ADDED, ADDED + "text"), id="text after the new row"),
    pytest.param(AFTER.replace(ADDED, ADDED.replace("<tr>", '<tr class="x">')), id="attribute on the new tr"),
  ],
)
def test_unexpected_page_stores_and_sends_nothing(tracker: Tracker, html: str) -> None:
  assert html not in (BEFORE, AFTER)
  tracker.run(BEFORE)
  old = tracker.rows()
  assert tracker.run(html) == 2
  assert tracker.rows() == old and tracker.sent == [] and len(tracker.dev) == 1


# --- The append-only check ---


def stored_row(id: int, raw_html: str) -> Felling:
  f = Felling(
    section=Section.STREET_TREES,
    seq=id - 1,
    label="x",
    report_text="x",
    table_urls=[],
    report_urls=[],
    date=None,
    republished=False,
    raw_html=raw_html,
  )
  f.id = id
  return f


STORED = [stored_row(1, "<tr>a</tr>"), stored_row(2, "<tr>b</tr>")]  # oldest first; on the page: b, a


def strip(html: str) -> str:
  return RawTable(Section.STREET_TREES, html).strip_stored(STORED).html


def test_only_the_new_rows_are_left() -> None:
  assert strip("<tr>b</tr><tr>a</tr>") == ""
  assert strip("<tr>d</tr><tr>c</tr><tr>b</tr><tr>a</tr>") == "<tr>d</tr><tr>c</tr>"


@pytest.mark.parametrize(
  "html, message",
  [
    ("<tr>b</tr><tr>A</tr>", "#1 edited or removed"),
    ("<tr>b</tr>", "#1 edited or removed"),
    ("<tr>a</tr>", "#2 edited or removed"),
    ("", "#1, #2 edited or removed"),
    ("<tr>a</tr><tr>b</tr>", "rows moved or inserted"),
    ("<tr>b</tr><tr>c</tr><tr>a</tr>", "rows moved or inserted"),
    ("<tr>b</tr><tr>a</tr><tr>c</tr>", "rows moved or inserted"),
  ],
)
def test_changed_old_rows_are_rejected(html: str, message: str) -> None:
  with pytest.raises(SpecError, match=message):
    strip(html)


# --- Page layout ---

GREEN_START = BEFORE.index("<p><strong>ELENCO ABBATTIMENTI ALBERATURE IN AREE VERDI")


@pytest.mark.parametrize(
  "html",
  [
    pytest.param("<p>niente</p>", id="no tables"),
    pytest.param(BEFORE[:GREEN_START], id="one table"),
    pytest.param(BEFORE + "<table><tbody></tbody></table>", id="three tables"),
    pytest.param(BEFORE[GREEN_START:] + BEFORE[:GREEN_START], id="tables swapped"),
    pytest.param(BEFORE.replace("STRADALI", "ALTRE"), id="wrong heading"),
    pytest.param(BEFORE.replace(HEADER_ROW, "", 1), id="no header row"),
    pytest.param(BEFORE.replace("<tbody>", "", 1), id="no tbody"),
  ],
)
def test_wrong_layout_is_rejected(html: str) -> None:
  with pytest.raises(SpecError):
    fellings.split_tables(html)


@pytest.mark.parametrize(
  "page", [{}, {"data": {"information_partials": []}}, {"data": {"information_partials": [{"text_body": None}]}}]
)
def test_missing_html_is_rejected(page: dict[str, Any]) -> None:
  with pytest.raises(SpecError, match="has the page structure changed"):
    fellings.extract_html(page)


@pytest.mark.parametrize("data", [{}, {"changed": None}, {"changed": "yesterday"}])
def test_missing_last_modified_is_rejected(data: dict[str, Any]) -> None:
  with pytest.raises(SpecError, match=r"data\.changed"):
    fellings.last_modified({"data": data})


# --- One row ---


def row(col1: str, col2: str) -> str:
  return f"<tr><td>{col1}</td><td>{col2}</td></tr>"


REPORT = f'<a href="{PDF}.pdf">Relazione</a>'


def parse(tr: str, follow_redirects: bool = False) -> Felling:
  return Felling.from_html(Section.GREEN_AREAS, 0, tr, follow_redirects)


def test_row_with_all_fields() -> None:
  tr = row(
    f'<a href="{PDF}%20t.pdf">Abbattimenti</a>&nbsp;\u200b(tabella pubblicata in data 3/12/2026)',
    f'<a href="{PDF}1.pdf">Censimento</a><br><a href="{PDF}2.pdf">Parere</a>',
  )
  assert parse(tr) == Felling(
    section=Section.GREEN_AREAS,
    seq=0,
    label="Abbattimenti (tabella pubblicata in data 3/12/2026)",
    report_text="Censimento | Parere",
    table_urls=[f"{PDF}%20t.pdf"],
    report_urls=[f"{PDF}1.pdf", f"{PDF}2.pdf"],
    date=dt.date(2026, 12, 3),
    republished=False,
    raw_html=tr,
  )


def test_row_without_table_link_or_date() -> None:
  f = parse(row("Abbattimenti SIR 2", REPORT))
  assert (f.table_urls, f.date, f.republished) == ([], None, False)


def test_republished_row() -> None:
  f = parse(row("Abbattimento (già pubblicato in data 18/8/2026)", REPORT))
  assert (f.date, f.republished) == (dt.date(2026, 8, 18), True)


@pytest.mark.parametrize(
  "tr",
  [
    pytest.param("<tr><td>x</td></tr>", id="one cell"),
    pytest.param(row("x", f"{REPORT}</td><td>y"), id="three cells"),
    pytest.param(row("", REPORT), id="empty label"),
    pytest.param(row("x", "y"), id="no report link"),
    pytest.param(row("x", REPORT).replace("<td>", '<td colspan="2">', 1), id="attribute on td"),
    pytest.param(row("<strong>x</strong>", REPORT), id="other tag"),
    pytest.param(row("x", REPORT.replace("Relazione", "<span>R</span>")), id="tag inside a link"),
    pytest.param(row("x", REPORT.replace("<a ", '<a class="y" ')), id="other attribute on a link"),
    pytest.param(row("x", REPORT.replace("</a>", "")), id="unclosed link"),
    pytest.param(row("x", REPORT.replace("https:", "http:")), id="link is not https"),
    pytest.param(row("x", REPORT.replace(".pdf", ".docx")), id="link is not a pdf"),
  ],
)
def test_malformed_row_is_rejected(tr: str) -> None:
  with pytest.raises(SpecError):
    parse(tr)


# --- Older reports (--follow-redirects) ---

LEGACY = "https://padovanet.it/relazione-x"
LEGACY_ROW = row("x", f'<a href="{LEGACY}" target="_blank">Relazione</a>')


def test_legacy_links_need_the_flag() -> None:
  with pytest.raises(SpecError):
    parse(LEGACY_ROW)
  assert parse(LEGACY_ROW, follow_redirects=True).report_urls == [LEGACY]
  with pytest.raises(SpecError):
    parse(LEGACY_ROW.replace("padovanet.it", "example.com"), follow_redirects=True)


def test_redirect_is_resolved_to_the_pdf(monkeypatch: pytest.MonkeyPatch) -> None:
  answers = {"relazione-x": {"is_redirected": True, "redirect": "/sites/default/files/x.pdf"}, "a-page": {"data": {}}}
  fake_fetch: Callable[[str], Any] = answers.__getitem__
  monkeypatch.setattr(fellings, "fetch_page", fake_fetch)
  assert fellings.resolve_redirect(LEGACY) == f"{PDF}.pdf"
  with pytest.raises(SpecError):
    fellings.resolve_redirect("https://padovanet.it/a-page")


# --- Telegram message ---


def test_message_links_and_escaping() -> None:
  f = parse(row("a &lt; b &amp; c", f'<a href="{PDF}1.pdf">R</a><br><a href="{PDF}2.pdf">S</a>'))
  assert f.to_message() == (
    f'<b>Aree verdi</b>: a &lt; b &amp; c\n<a href="{PDF}1.pdf">Relazione 1</a> | <a href="{PDF}2.pdf">Relazione 2</a>'
  )


@pytest.mark.parametrize("others, more", [(0, ""), (1, "… e un altro\n\n"), (2, "… e altri 2\n\n")])
def test_message_shows_the_newest_and_counts_the_others(others: int, more: str) -> None:
  newest = parse(row("Nuovo", REPORT))
  message = fellings.telegram_message([parse(row("Vecchio", REPORT))] * others + [newest], "p")
  assert message == (
    "<b>Nuovi abbattimenti di alberi pubblicati</b>\n\n"
    f"{newest.to_message()}\n\n{more}"
    '<a href="https://www.comune.padova.it/p">Pagina del Comune</a>'
  )
