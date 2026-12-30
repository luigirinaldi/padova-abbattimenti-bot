"""Offline tests for reading PDFs and writing the YAML files, with fake PDFs. Run with `uv run pytest`."""

from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pdfs import parsers
from pdfs.parsers import green_areas, read_rows, save_yaml, split_numbers, storm_list, street_trees
from tracker.trees import ParseError, Tree, load_yaml

HEADINGS = ["VIA / PIAZZA", "COD. AREA", "QUART.", "QUANTIT\nA' ALBERI", "SPECIE", "N. INVENT.\nALBERI", "MOTIVO"]
ROW = ["Via\nSorio", "5.010", "5", "1", "Acer negundo", "7", "Pianta morta"]


def fake_pdf(*tables: Sequence[Sequence[str | None]]) -> Any:
  """Stands in for a PDF with one table per page. A cell with a missing border (None) contains "no border"."""

  def page(cells: Sequence[Sequence[str | None]]) -> Any:
    box = (0, 0, 1, 1)
    table = SimpleNamespace(
      rows=[SimpleNamespace(bbox=box, cells=[box] * len(row)) for row in cells], extract=lambda: cells
    )
    return SimpleNamespace(
      chars=["x"],
      extract_tables=lambda: [cells],
      find_tables=lambda: [table],
      crop=lambda _: SimpleNamespace(extract_text=lambda: "no\nborder"),
    )

  return SimpleNamespace(pages=[page(t) for t in tables])


def test_read_rows() -> None:
  broken = [None, "5.010", "5", "1", "Tilia spp.", "8", None]
  rows = read_rows(fake_pdf([["Settore Verde", *[None] * 6], HEADINGS, ROW, [""] * 7], [broken]))
  assert [(r["place"], r["quantity"], r["species"], r["number"], r["reason"]) for r in rows] == [
    ("Via Sorio", "1", "Acer negundo", "7", "Pianta morta"),
    ("no border", "1", "Tilia spp.", "8", "no border"),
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


@pytest.mark.parametrize(
  ("cells", "trees"),
  [
    # place, area, district, quantity, species, numbers -> place, area, district, quantity, number
    (["Via Sorio", "5,010", "", "2", "Acer", "7-12B"], [("Via Sorio", "5.010", 5, 1, n) for n in ("7", "12b")]),
    (["4.222 - Ludoteca Ambarabà", "", "4", "1", "Acer", "1"], [("Ludoteca Ambarabà", "4.222", 4, 1, "1")]),
    (["5.119 Via Piave, 23", "", "5", "1", "Acer", "5,119 – 35"], [("Via Piave, 23", "5.119", 5, 1, "35")]),
    (
      ["Tronco Maestro", "", "1", "2", "Ficus", "1.009 / 50, 51"],
      [("Tronco Maestro", "1.009", 1, 1, n) for n in ("50", "51")],
    ),
    (["Via Fambri", "", "3,055", "1", "Acer", "4"], [("Via Fambri", "3.055", 3, 1, "4")]),
    (["Via Isonzo 70", "N.C.", "6", "5", "Acer", "N.C."], [("Via Isonzo 70", None, 6, 5, None)]),
    (["Tennis Patavium", "5.036", "6", "1", "Acer", "19"], [("Tennis Patavium", "5.036", 6, 1, "19")]),
  ],
)
def test_green_areas(cells: list[str], trees: list[tuple[Any, ...]]) -> None:
  found = green_areas(fake_pdf([HEADINGS, [*cells, "Pianta morta"]]))
  assert [(t.place, t.area, t.district, t.quantity, t.number) for t in found] == trees


@pytest.mark.parametrize(
  "cells",
  [
    ["Via Beethoven", "", "2", "3", "Acer", "2,118 – 33"],
    ["Via Beethoven", "", "2", "1", "Acer", "2,118"],
    ["2.118 - Via Beethoven", "", "2", "1", "Acer", "2,117 – 33"],
    ["Via Beethoven", "", "2", "vedi allegato", "Acer", "/"],
  ],
)
def test_green_areas_never_guesses(cells: list[str]) -> None:
  with pytest.raises(ParseError):
    green_areas(fake_pdf([HEADINGS, [*cells, "Pianta morta"]]))


def test_green_areas_rejects_street_tables() -> None:
  with pytest.raises(ParseError, match="QUART"):
    green_areas(fake_pdf([["QUARTIERE" if h == "QUART." else h for h in HEADINGS], ROW]))


STREET_HEADINGS = ["ANNO", "VIA / PIAZZA", "QUARTIERE", "QUANTITA'", "SPECIE", "N. INVENTARIO ALBERI", "MOTIVO"]


def street_pdf(place: str, district: str, quantity: str, numbers: str) -> Any:
  return fake_pdf([STREET_HEADINGS, ["2026", place, district, quantity, "Acer", numbers, "Morta"]])


@pytest.mark.parametrize(
  ("cells", "trees"),
  [
    (("Via Piave", "5 – Sud-Ovest", "2", "7b-51"), [("Via Piave", "7b", 1, 5), ("Via Piave", "51", 1, 5)]),
    (("Via Zacconi", "3", "2", "14,194"), [("Via Zacconi", "14", 1, 3), ("Via Zacconi", "194", 1, 3)]),
    (("Via Piave", "", "4", "n.c."), [("Via Piave", None, 4, None)]),
    (
      ("via Torre,via Aspetti", "2-3", "3", "Via Torre 7-17, via Aspetti 40"),
      [("Via Torre", "7", 1, None), ("Via Torre", "17", 1, None), ("via Aspetti", "40", 1, None)],
    ),
    (
      ("Albania, Carducci", "4", "2", "Albania n inv 12; via Carduccin inv 25"),
      [("Albania", "12", 1, 4), ("via Carducci", "25", 1, 4)],
    ),
  ],
)
def test_street_trees(cells: tuple[str, str, str, str], trees: list[tuple[Any, ...]]) -> None:
  assert [(t.place, t.number, t.quantity, t.district) for t in street_trees(street_pdf(*cells))] == trees


@pytest.mark.parametrize(
  "cells",
  [
    ("via Torre, via Aspetti", "2", "3", "via Torre 7, via Aspetti 40"),  # 3 trees, 2 numbers
    ("via Torre, via Aspetti", "2", "2", "7-40"),  # which street?
    ("via Torre, via Aspetti", "2", "2", "via Torre 7, via Aspetti"),
    ("Si veda la relazione", "5", "36", "-"),
    ("Via Sorio", "3", "3", "2,118 – 33"),  # area code
  ],
)
def test_street_trees_rejects(cells: tuple[str, str, str, str]) -> None:
  with pytest.raises(ParseError):
    street_trees(street_pdf(*cells))


def test_street_trees_rejects_green_areas() -> None:
  with pytest.raises(ParseError, match="QUARTIERE"):
    street_trees(fake_pdf([HEADINGS, ROW]))


def test_storm_list() -> None:
  headings = [
    "Data",
    "Codice\nLocalità",
    "Nome località",
    "Via/piazza",
    "Quartiere",
    "Specie",
    "N° inventario",
    "Motivo",
  ]
  row = ["29/08/2025", "3.165", "Grandi Aree", "Via Longhin", "3", "Salix alba", "342", "Schianto"]
  not_listed = ["10/09/2025", "nc", "Tangenziale", "Via dell'Industria", "3", "Populus nigra", "nc", "Schianto"]
  trees = storm_list(fake_pdf([headings, row, not_listed]))
  assert [(t.place, t.area, t.number, t.district, t.species) for t in trees] == [
    ("Via Longhin", "3.165", "342", 3, "Salix alba"),
    ("Via dell'Industria", None, None, 3, "Populus nigra"),
  ]
  with pytest.raises(ParseError):
    storm_list(fake_pdf([HEADINGS, ROW]))  # the green areas table has no date


def test_write_yaml_for_a_pdf_that_no_parser_can_read(tmp_path: Path) -> None:
  pdf = tmp_path / "broken.pdf"
  pdf.write_text("not a PDF")
  error = parsers.write_yaml(pdf, "https://x/broken.pdf")
  text = pdf.with_suffix(".yaml").read_text()
  assert error and "parser: none\nerror: " in text and text.endswith("trees: []\n")
  assert load_yaml(pdf.with_suffix(".yaml")) == []
