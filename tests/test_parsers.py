"""Offline tests for reading PDFs and writing the YAML files, with fake PDFs. Run with `uv run pytest`."""

from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pdfs import parsers
from pdfs.parsers import read_rows, save_yaml, split_numbers
from tracker.trees import ParseError, Tree, load_yaml

HEADINGS = ["VIA / PIAZZA", "COD. AREA", "QUART.", "QUANTIT\nA' ALBERI", "SPECIE", "N. INVENT.\nALBERI", "MOTIVO"]
ROW = ["Via\nSorio", "5.010", "5", "1", "Acer negundo", "7", "Pianta morta"]


def fake_pdf(*tables: Sequence[Sequence[str | None]]) -> Any:
  """Stands in for a PDF with one table per page."""
  return SimpleNamespace(pages=[SimpleNamespace(chars=["x"], extract_tables=lambda t=t: [t]) for t in tables])


def test_read_rows() -> None:
  merged = [None, "5.010", "5", "1", "Tilia spp.", "8", None]
  rows = read_rows(fake_pdf([["Settore Verde", *[None] * 6], HEADINGS, ROW, [""] * 7], [merged]))
  assert [(r["place"], r["quantity"], r["species"], r["number"], r["reason"]) for r in rows] == [
    ("Via Sorio", "1", "Acer negundo", "7", "Pianta morta"),
    ("Via Sorio", "1", "Tilia spp.", "8", "Pianta morta"),
  ]


@pytest.mark.parametrize("table", [[], [HEADINGS], [ROW], [HEADINGS, ROW[:-1]]])
def test_read_rows_rejects(table: Sequence[Sequence[str | None]]) -> None:
  with pytest.raises(ParseError):
    read_rows(fake_pdf(table))


@pytest.mark.parametrize(
  ("text", "quantity", "numbers"),
  [
    ("30", 1, ["30"]),
    ("66-78", 2, ["66", "78"]),
    ("7b, 40 – 51", 3, ["7b", "40", "51"]),
    ("85_96", 2, ["85", "96"]),
    ("n.c.", 23, [None]),
    ("non censito", 1, [None]),
    ("/", 2, [None]),
  ],
)
def test_split_numbers(text: str, quantity: int, numbers: list[str | None]) -> None:
  assert split_numbers(text, quantity) == numbers


def test_split_numbers_must_match_the_quantity() -> None:
  with pytest.raises(ParseError):
    split_numbers("71-98", 1)


def test_yaml_round_trip(tmp_path: Path) -> None:
  path = tmp_path / "x.yaml"
  trees = [
    Tree('Città: "Giardino"', "Acer", area="2.090", number="007", district=2, reason="È morta"),
    Tree("Via Sorio", "Tilia", quantity=23),
  ]
  save_yaml(path, "https://x/y.pdf", "some_parser", trees)

  def fields(ts: list[Tree]) -> list[tuple[Any, ...]]:
    return [(t.place, t.species, t.quantity, t.area, t.number, t.district, t.reason) for t in ts]

  assert fields(load_yaml(path)) == fields(trees)
  with pytest.raises(FileExistsError):
    save_yaml(path, "https://x/y.pdf", "some_parser", trees)


def test_parse_pdf_uses_the_first_parser_that_works(monkeypatch: pytest.MonkeyPatch) -> None:
  def wrong_layout(pdf: Any) -> list[Tree]:
    raise ParseError("not mine")

  def fails_the_checks(pdf: Any) -> list[Tree]:
    return []

  def works(pdf: Any) -> list[Tree]:
    return [Tree("Via Sorio", "Acer")]

  class Open:
    def __enter__(self) -> Any:
      return fake_pdf([])

    def __exit__(self, *_: object) -> None: ...

  monkeypatch.setattr(parsers.pdfplumber, "open", lambda _: Open())
  monkeypatch.setattr(parsers, "PARSERS", [wrong_layout, fails_the_checks, works])
  assert parsers.parse_pdf(Path("x.pdf"))[0] == "works"
  monkeypatch.setattr(parsers, "PARSERS", [wrong_layout])
  with pytest.raises(ParseError, match="wrong_layout: not mine"):
    parsers.parse_pdf(Path("x.pdf"))
