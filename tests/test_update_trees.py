"""Offline tests for the command that updates the trees: download, parse and load. Run with `uv run pytest`."""

import datetime as dt
import io
import urllib.request
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from pdfs import parsers
from tracker import update_trees
from tracker.fellings import Base, Felling, Section, utc_now
from tracker.trees import ParseError, Tree
from tracker.update_trees import pdf_path

FILES = "https://www.comune.padova.it/sites/default/files/"
GOOD, SECOND, DEAD, OLD_DEAD = (FILES + f"2026-08/{name}.pdf" for name in ("a%20%281%29", "b", "dead", "old_dead"))


class Command:
  """Runs the command line on a small database, with a fake site and a fake Telegram."""

  def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    self.db, self.pdfs = tmp / "test.db", tmp / "pdfs"
    self.dev: list[str] = []  # messages to the dev channel
    self.requests: list[str] = []
    self.monkeypatch = monkeypatch

    def fake_open(request: urllib.request.Request, timeout: int) -> io.BytesIO:
      self.requests.append(request.full_url)
      if "dead" in request.full_url:
        raise OSError("404")
      return io.BytesIO(b"<html>" if "html" in request.full_url else b"%PDF-1.7")

    monkeypatch.setattr("urllib.request.urlopen", fake_open)
    monkeypatch.setattr(update_trees, "send_dev", self.dev.append)
    monkeypatch.setenv("TELEGRAM_TOKEN", "x")
    monkeypatch.setenv("TELEGRAM_DEV_CHAT_ID", "x")

  def store(self, *urls: str, age: dt.timedelta = dt.timedelta(0)) -> None:
    """Add a notice with these PDFs, first seen some time ago."""
    engine = sa.create_engine(f"sqlite:///{self.db}")
    Base.metadata.create_all(engine)
    with Session(engine) as session, session.begin():
      seq = session.scalar(sa.select(sa.func.count(Felling.id))) or 0
      felling = Felling(Section.STREET_TREES, seq, "label", "report", list(urls), [], None, False, "<tr></tr>")
      felling.page, felling.first_seen = "page", utc_now() - age
      session.add(felling)

  def run(self) -> int:
    self.monkeypatch.setattr("sys.argv", ["update_trees", "--db", str(self.db), "--pdfs", str(self.pdfs), "--send"])
    return update_trees.main()

  def write_yaml(self, name: str, *species: str) -> None:
    path = self.pdfs / "2026-08" / f"{name}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("trees:\n" + "".join(f"- {{place: Via Sorio, species: {s}}}\n" for s in species))

  def trees(self) -> list[tuple[int, int, str]]:
    with Session(sa.create_engine(f"sqlite:///{self.db}")) as session:
      rows = session.scalars(sa.select(Tree).order_by(Tree.id))
      return [(t.id, t.felling_id, t.species) for t in rows]

  def has_trees(self) -> list[bool]:
    with Session(sa.create_engine(f"sqlite:///{self.db}")) as session:
      return list(session.scalars(sa.select(Felling.has_trees).order_by(Felling.id)))


@pytest.fixture
def command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Command:
  return Command(tmp_path, monkeypatch)


def test_new_pdf(command: Command, monkeypatch: pytest.MonkeyPatch) -> None:
  monkeypatch.setattr(parsers, "parse_pdf", lambda _: ("fake", [Tree("Via Sorio", "Acer")]))
  command.store(GOOD.replace("www", "a105-prod"))  # a server that no longer exists
  assert command.run() == 0
  assert command.trees() == [(1, 1, "Acer")]
  assert f"source: {GOOD}\n" in (command.pdfs / "2026-08" / "a (1).yaml").read_text()
  assert command.run() == 0
  assert command.requests == [GOOD]
  assert command.dev == []


def test_unreadable_pdf_is_reported_once(command: Command) -> None:
  command.store(GOOD)  # the fake site's PDFs are empty
  assert command.run() == 0
  assert command.run() == 0
  assert command.has_trees() == [False]
  [message] = command.dev
  assert "no parser can read" in message and "a (1).pdf" in message


def test_failed_downloads(command: Command) -> None:
  command.store(OLD_DEAD, age=dt.timedelta(days=2))
  command.store(DEAD, FILES + "2026-08/html.pdf")
  assert command.run() == 0
  assert not command.pdfs.exists()
  [message] = command.dev
  assert DEAD in message and "html.pdf: not a PDF" in message and OLD_DEAD not in message


@pytest.mark.parametrize("path", ["../x.pdf", "%2E%2E/x.pdf", "/etc/x.pdf", "../../../other/x.pdf"])
def test_pdf_path_rejects(tmp_path: Path, path: str) -> None:
  with pytest.raises(ParseError):
    pdf_path(FILES + path, tmp_path)


def test_load(command: Command) -> None:
  command.write_yaml("a (1)", "Acer", "Tilia")
  command.write_yaml("b", "Populus")
  command.store(GOOD, SECOND)
  command.store(OLD_DEAD, age=dt.timedelta(days=2))
  assert command.run() == 0
  assert command.run() == 0
  assert command.trees() == [(1, 1, "Acer"), (2, 1, "Tilia"), (3, 1, "Populus")]
  assert command.has_trees() == [True, False]
  assert command.dev == []


def test_a_wrong_yaml_is_reported_and_the_others_are_loaded(command: Command) -> None:
  command.write_yaml("a (1)")
  command.write_yaml("b", "Populus")
  command.store(GOOD)
  command.store(SECOND)
  assert command.run() == 2
  assert command.trees() == [(1, 2, "Populus")]
  assert command.has_trees() == [False, True]
  assert len(command.dev) == 1 and "a (1).yaml" in command.dev[0]
