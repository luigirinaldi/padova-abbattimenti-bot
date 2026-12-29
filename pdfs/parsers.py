"""Read the trees listed in an "Elenco alberi" PDF and write them to a YAML file. Never opens the database.

The PDFs come in several layouts. Each layout has a function (a Parser) that turns the open PDF into
a list of trees, or raises ParseError if the PDF isn't in its layout. parse_pdf() tries the PARSERS in
order and keeps the first result that passes check_trees().

To support a new layout, write its function and add it to PARSERS.
"""

import re
from collections.abc import Callable
from pathlib import Path

import pdfplumber
import yaml
from pdfplumber.pdf import PDF

from tracker.trees import ParseError, Tree, check_trees

# The fields of a tree in the YAML file, in order
FIELDS = ("place", "area", "number", "district", "quantity", "species", "reason")


# --- Helpers shared by the parsers ---

# How the headings we need start, once reduced to lowercase letters. They vary a little between PDFs
# and are often broken across lines ("QUANTIT A' ALBERI"). Columns with other headings are left out.
HEADINGS = {
  "viapiazza": "place",
  "codarea": "area",
  "codicelocalit": "area",
  "quart": "district",
  "quantit": "quantity",
  "specie": "species",
  "ninvent": "number",
  "viaeninvent": "number",
  "motivo": "reason",
}

Row = dict[str, str]  # column name (a value of HEADINGS) -> text of the cell


def clean(cell: str | None) -> str:
  return " ".join((cell or "").split())


def read_rows(pdf: PDF) -> list[Row]:
  """The rows of the PDF's tables, below the heading row (the one with SPECIE)."""
  columns: list[str | None] = []
  rows: list[Row] = []
  above: list[str] = []
  for cells in [cells for page in pdf.pages for table in page.extract_tables() for cells in table]:
    headings = [re.sub(r"[^a-z]", "", clean(c).lower()) for c in cells]
    if "specie" in headings:
      columns = [next((name for start, name in HEADINGS.items() if h.startswith(start)), None) for h in headings]
      above = [""] * len(cells)
    elif columns and any(clean(c) for c in cells):
      if len(cells) != len(columns):
        raise ParseError(f"row with {len(cells)} cells under {len(columns)} headings: {cells}")
      # None is a cell merged with the one above
      above = [a if c is None else clean(c) for c, a in zip(cells, above, strict=True)]
      rows.append({name: text for name, text in zip(columns, above, strict=True) if name})
  if not rows:
    raise ParseError("no table with a SPECIE column")
  return rows


def split_numbers(text: str, quantity: int) -> list[str | None]:
  """The inventory numbers in a cell: "53-54-136" -> 53, 54, 136. [None] if the trees have no number.

  "66-78" is two trees, not a range, so there must be exactly as many numbers as trees.
  """
  if re.sub(r"[\W_]", "", text.lower()) in ("", "nc", "noncensito"):
    return [None]
  numbers = re.split(r"[\s,;_–-]+", text)
  if len(numbers) != quantity:
    raise ParseError(f"{quantity} trees but {len(numbers)} inventory numbers: {text!r}")
  return [*numbers]


# --- One parser per layout ---

Parser = Callable[[PDF], list[Tree]]

PARSERS: list[Parser] = []


def parse_pdf(path: Path) -> tuple[str, list[Tree]]:
  """The name of the parser that worked, and the trees it found."""
  errors = []
  with pdfplumber.open(path) as pdf:
    if not any(page.chars for page in pdf.pages):
      raise ParseError("no text, only images")
    for parser in PARSERS:
      name = getattr(parser, "__name__", "?")
      try:
        trees = parser(pdf)
        check_trees(trees)
        return name, trees
      except ParseError as e:
        errors.append(f"{name}: {e}")
  raise ParseError("no parser works: " + "; ".join(errors))


def save_yaml(path: Path, source: str, parser: str, trees: list[Tree]) -> None:
  """Write a new file. Fails if it exists, so that corrections made by hand are never lost."""
  entries = [{f: getattr(t, f) for f in FIELDS if getattr(t, f) is not None} for t in trees]
  text = yaml.safe_dump(
    {"source": source, "parser": parser, "trees": entries}, sort_keys=False, allow_unicode=True, width=120
  )
  with path.open("x") as file:
    file.write(text)
