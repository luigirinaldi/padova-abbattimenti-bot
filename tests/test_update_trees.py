"""Offline tests for the command that updates the trees, with a fake site and a fake Telegram."""

import datetime as dt
import io
import urllib.request
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from pdfs import parsers
from tracker import update_trees
from tracker.fellings import Base, Felling, Section
from tracker.trees import ParseError, Tree

FILES = "https://www.comune.padova.it/sites/default/files/"
GOOD, SCAN, REPORT = (FILES + f"2026-08/{name}.pdf" for name in ("a%20%281%29", "scan", "report"))
FOLDER = "2026/2026-08-18 green_areas Abbattimenti"


class Command:
  """Runs the command line on a small database."""

  def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    self.db, self.notices = tmp / "test.db", tmp / "notices"
    self.dev: list[str] = []  # messages to the dev channel
    self.requests: list[str] = []
    self.down = False  # the site doesn't answer
    self.monkeypatch = monkeypatch

    def fake_open(request: urllib.request.Request, timeout: int) -> io.BytesIO:
      self.requests.append(request.full_url)
      if self.down:
        raise OSError("404")
      return io.BytesIO(b"%PDF-scan" if "scan" in request.full_url else b"%PDF-1.7")

    def fake_parse(pdf: Path) -> tuple[str, list[Tree]]:
      if pdf.read_bytes() == b"%PDF-scan":
        raise ParseError("only images")
      return "fake", [Tree("Via Sorio", "Acer"), Tree("Via Sorio", "Tilia")]

    monkeypatch.setattr("urllib.request.urlopen", fake_open)
    monkeypatch.setattr(parsers, "parse_pdf", fake_parse)
    monkeypatch.setattr(update_trees, "send_dev", self.dev.append)
    monkeypatch.setenv("TELEGRAM_TOKEN", "x")
    monkeypatch.setenv("TELEGRAM_DEV_CHAT_ID", "x")

  def store(
    self,
    *table_urls: str,
    report: str = REPORT,
    label: str = "Abbattimenti (tabella pubblicata in data 18/08/2026)",
    date: dt.date | None = dt.date(2026, 8, 18),
  ) -> None:
    """Add a notice."""
    engine = sa.create_engine(f"sqlite:///{self.db}")
    Base.metadata.create_all(engine)
    with Session(engine) as session, session.begin():
      seq = session.scalar(sa.select(sa.func.count(Felling.id))) or 0
      felling = Felling(Section.GREEN_AREAS, seq, label, "report", list(table_urls), [report], date, False, "<tr></tr>")
      felling.page = "page"
      session.add(felling)

  def run(self) -> int:
    self.monkeypatch.setattr(
      "sys.argv", ["update_trees", "--db", str(self.db), "--notices", str(self.notices), "--send"]
    )
    return update_trees.main()

  def folders(self) -> list[str]:
    return sorted(str(p.parent.relative_to(self.notices)) for p in self.notices.rglob("trees.yaml"))

  def trees(self) -> list[tuple[int, str]]:
    with Session(sa.create_engine(f"sqlite:///{self.db}")) as session:
      return [(t.felling_id, t.species) for t in session.scalars(sa.select(Tree).order_by(Tree.id))]

  def has_trees(self) -> list[bool]:
    with Session(sa.create_engine(f"sqlite:///{self.db}")) as session:
      return list(session.scalars(sa.select(Felling.has_trees).order_by(Felling.id)))


@pytest.fixture
def command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Command:
  return Command(tmp_path, monkeypatch)


def test_new_pdf(command: Command) -> None:
  command.store(GOOD.replace("www", "a105-prod"))  # a server that no longer exists
  assert command.run() == 0
  assert command.run() == 0
  assert command.trees() == [(1, "Acer"), (1, "Tilia")]
  assert command.has_trees() == [True]
  assert sorted(p.name for p in (command.notices / FOLDER).iterdir()) == ["elenco.pdf", "trees.yaml"]
  assert command.requests == [GOOD]
  assert command.dev == []


def test_notices_without_trees_are_reported_once(command: Command) -> None:
  command.store(SCAN)
  command.store(report=REPORT, label="Abbattimento per SIR 2", date=None)
  assert command.run() == 0
  assert command.run() == 0
  assert command.has_trees() == [False, False]
  assert command.folders() == [FOLDER, "undated/green_areas Abbattimento per SIR 2"]
  [message] = command.dev
  assert "only images" in message and 'SIR 2: no "Elenco alberi" PDFs' in message


def test_a_failed_download_is_tried_again(command: Command) -> None:
  command.store(GOOD)
  command.down = True
  assert command.run() == 0
  assert command.run() == 0
  assert len(command.dev) == 1 and "PDF not downloaded: 404" in command.dev[0]
  command.down = False
  assert command.run() == 0
  assert command.folders() == [FOLDER]
  assert command.has_trees() == [True]


def test_a_new_parser_reads_old_pdfs(command: Command, monkeypatch: pytest.MonkeyPatch) -> None:
  command.store(SCAN)
  command.run()
  monkeypatch.setattr(parsers, "parse_pdf", lambda _: ("new_parser", [Tree("Via Sorio", "Quercus")]))
  assert command.run() == 0
  assert command.trees() == [(1, "Quercus")]
  assert command.requests == [SCAN]


def test_trees_added_by_hand(command: Command) -> None:
  command.store()
  command.run()
  path = command.notices / FOLDER / "trees.yaml"
  path.write_text(f"source: {REPORT}\nparser: manual\ntrees: [{{place: Via Sorio, species: Populus}}]\n")
  assert command.run() == 0
  assert command.trees() == [(1, "Populus")]


def test_folders_are_found_by_source(command: Command) -> None:
  command.store(SCAN)
  command.store(GOOD)  # same date, section and text
  command.run()
  assert command.folders() == [FOLDER, FOLDER + " 2"]
  (command.notices / FOLDER).rename(command.notices / "renamed")
  command.db.unlink()  # rebuilt with the notices in another order
  command.store(GOOD)
  command.store(SCAN)
  assert command.run() == 0
  assert command.has_trees() == [True, False]
  assert command.folders() == [FOLDER + " 2", "renamed"]


@pytest.mark.parametrize("wrong", ["trees: [", f"source: {GOOD}\nparser: none\ntrees: []\n"])  # broken, duplicate
def test_a_wrong_yaml_changes_nothing(command: Command, wrong: str) -> None:
  command.store(GOOD)
  command.run()
  command.store(SCAN)
  (command.notices / "wrong").mkdir()
  (command.notices / "wrong" / "trees.yaml").write_text(wrong)
  assert command.run() == 2
  assert command.trees() == [(1, "Acer"), (1, "Tilia")]
  assert command.folders() == [FOLDER, "wrong"]
  assert len(command.dev) == 1 and "wrong/trees.yaml" in command.dev[0]
