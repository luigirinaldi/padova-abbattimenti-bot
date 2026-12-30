"""Read the trees listed in an "Elenco alberi" PDF and write them to a YAML file. Never opens the database.

The PDFs come in several layouts. Each layout has a function (a Parser) that turns the open PDF into
a list of trees, or raises ParseError if the PDF isn't in its layout. parse_pdf() tries the PARSERS in
order and keeps the first result that passes check_trees().

To support a new layout, write its function and add it to PARSERS.
"""

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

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
  "data": "date",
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
  boxes: list[Any] = []  # position of each heading
  lines = [
    (page, line, cells)
    for page in pdf.pages
    for table in page.find_tables()
    for line, cells in zip(table.rows, table.extract(), strict=True)
  ]
  for page, line, cells in lines:
    headings = [re.sub(r"[^a-z]", "", clean(c).lower()) for c in cells]
    if "specie" in headings:
      columns = [next((name for start, name in HEADINGS.items() if h.startswith(start)), None) for h in headings]
      boxes = line.cells
    elif columns and any(clean(c) for c in cells):
      if len(cells) != len(columns):
        raise ParseError(f"row with {len(cells)} cells under {len(columns)} headings: {cells}")
      # None is a cell with a missing border: its text is under the heading, at the height of this row
      _, top, _, bottom = line.bbox
      texts = [
        page.crop((box[0], top, box[2], bottom)).extract_text() if c is None and box else c
        for c, box in zip(cells, boxes, strict=True)
      ]
      rows.append({name: clean(text) for name, text in zip(columns, texts, strict=True) if name})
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


def split_area(text: str) -> tuple[str | None, str]:
  """The area code at the start of a cell, and the rest: "3,109/41" -> "3.109", "41"."""
  match = re.fullmatch(r"([1-6])[.,](\d{3,5}[a-z]?)\b[\s/–-]*(.*)", text)
  return (f"{match[1]}.{match[2]}", match[3]) if match else (None, text)


def green_areas(pdf: PDF) -> list[Tree]:
  """Trees in parks, gardens and schools. The area code can be in its own column or at the start of another one."""
  cells = [cell for page in pdf.pages for table in page.extract_tables() for row in table for cell in row]
  if not any(re.fullmatch(r"quart ?\.", clean(c).lower()) for c in cells):
    raise ParseError("no QUART. heading (street tables have QUARTIERE)")
  trees = []
  for row in read_rows(pdf):
    split = {name: split_area(row.get(name, "")) for name in ("place", "area", "district", "number")}
    areas = {area for area, _ in split.values() if area}
    area = next(iter(areas), None)
    numbers = split["number"][1]
    district = split["district"][1] or (area or "")[:1]
    quantity = row.get("quantity", "")
    if len(areas) > 1 or (split["number"][0] and not numbers):
      raise ParseError(f"different area codes, or a code without a number: {row}")
    if not re.fullmatch(r"\d?", district) or not re.fullmatch(r"\d+", quantity):
      raise ParseError(f"wrong district or quantity: {row}")
    for number in split_numbers(numbers, int(quantity)):
      trees.append(
        Tree(
          split["place"][1],
          row["species"],
          quantity=1 if number else int(quantity),
          area=area,
          number=number.lower() if number else None,
          district=int(district) if district else None,
          reason=row.get("reason") or None,
        )
      )
  return trees


def split_streets(text: str) -> list[tuple[str, str]]:
  """The street and number of each tree: "via Torre 7-17, via Eulero 155" -> (via Torre, 7), (via Torre, 17), ..."""
  trees = []
  for part in re.split(r"[,;]\s*(?=[^\W\d])", text):  # separators followed by a letter
    match = re.fullmatch(r"(\D+?)\s*(\d.*)", part)
    if not match:
      raise ParseError(f"not a street and its inventory numbers: {part!r}")
    trees += [(match[1], number) for number in re.findall(r"[^\W_]+", match[2])]
  return trees


def street_trees(pdf: PDF) -> list[Tree]:
  """The street trees (ALBERI STRADALI): one street per row, or several, repeated next to their numbers."""
  cells = [clean(c) for page in pdf.pages for table in page.extract_tables() for row in table for c in row]
  if "QUARTIERE" not in cells:  # the green areas have QUART.
    raise ParseError("no QUARTIERE column")
  trees = []
  for row in read_rows(pdf):
    place, district, species = row.get("place", ""), row.get("district", ""), row["species"]
    if "area" in row or re.search(r"\b[1-6][.,]\d{3}", f"{place} {district} {row.get('number')}"):
      raise ParseError(f"has area codes, not a street: {row}")
    if "number" not in row or not row.get("quantity", "").isdecimal():
      raise ParseError(f"no quantity or no inventory number column: {row}")
    quantity = int(row["quantity"])
    # "Carduccin inv 25": the space before "n inv" can be missing
    numbers = re.sub(r"\s*n\.? ?inv\.?\s*", " ", row["number"]).strip()
    if re.match(r"[^\W\d].*\d", numbers):
      places = split_streets(numbers)
      if len(places) != quantity:
        raise ParseError(f"{quantity} trees but {len(places)} inventory numbers: {numbers!r}")
    elif re.search(r"[,;]|\bved[ai]\b", place.lower()):
      raise ParseError(f"not a single street: {place!r}")
    else:
      places = [(place, number) for number in split_numbers(numbers, quantity)]
    districts = {int(d) for d in re.findall(r"\d", district)}
    for street, number in places:
      trees.append(
        Tree(
          street,
          species,
          quantity=1 if number else quantity,
          number=number,
          district=min(districts) if len(districts) == 1 else None,
          reason=row.get("reason") or None,
        )
      )
  return trees


def storm_list(pdf: PDF) -> list[Tree]:
  """Trees felled by a storm: one per row, with the date and the code of the area or street."""
  trees = []
  for r in read_rows(pdf):
    missing = {"date", "place", "area", "district", "species", "number", "reason"} - r.keys()
    if missing:
      raise ParseError(f"no column for {', '.join(sorted(missing))}")
    if r.get("quantity", "1") != "1" or not r["district"].isdecimal():
      raise ParseError(f"wrong quantity or district: {r}")
    [number] = split_numbers(r["number"], 1)
    area = None if r["area"].lower() == "nc" else r["area"].replace(",", ".")
    trees.append(
      Tree(r["place"], r["species"], area=area, number=number, district=int(r["district"]), reason=r["reason"])
    )
  return trees


PARSERS: list[Parser] = [green_areas, street_trees, storm_list]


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


def save_yaml(path: Path, source: str, parser: str, trees: list[Tree], error: str | None = None) -> None:
  """Write a new file. Fails if it exists, so that corrections made by hand are never lost."""
  entries = [{f: getattr(t, f) for f in FIELDS if getattr(t, f) is not None} for t in trees]
  data = {"source": source, "parser": parser, **({"error": error} if error else {}), "trees": entries}
  text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=120)
  with path.open("x") as file:
    file.write(text)


def write_yaml(pdf: Path, source: str) -> str | None:
  """Write the YAML file of a PDF, even if no parser can read it. In that case, returns the error."""
  error = None
  try:
    parser, trees = parse_pdf(pdf)
  except Exception as e:  # noqa: BLE001 - a broken PDF can make pdfplumber fail in many ways
    parser, trees, error = "none", [], f"{type(e).__name__}: {e}"
  save_yaml(pdf.with_suffix(".yaml"), source, parser, trees, error)
  return error
