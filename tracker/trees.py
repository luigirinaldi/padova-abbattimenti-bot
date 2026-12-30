"""The trees of each notice, read from the YAML files next to the PDFs.

The files are written by pdfs/parsers.py. If no parser can read a PDF, its file has "parser: none" and no trees,
which can then be added by hand:

  source: https://www.comune.padova.it/sites/default/files/2026-08/tabella.pdf
  parser: manual
  trees:
  - place: Via Aspetti - Agostini
    area: 2.093
    number: 30
    district: 2
    species: Populus alba
    reason: Pianta morta

place and species are required. Trees without an inventory number can share one entry, with a quantity.
"""

import re
from pathlib import Path
from typing import Any

import sqlalchemy as sa
import yaml
from sqlalchemy.orm import Mapped, mapped_column

from tracker.fellings import Base


class ParseError(Exception):
  """The PDF, or its YAML file, is not as expected."""


class Tree(Base):
  """One tree listed in a notice, or a group of trees without inventory numbers."""

  __tablename__ = "trees"

  # Set when the tree is stored
  id: Mapped[int] = mapped_column(init=False, primary_key=True)  # changes when the table is filled again
  felling_id: Mapped[int] = mapped_column(sa.ForeignKey("fellings.id"), init=False)

  place: Mapped[str]  # street or green area, as written in the PDF
  species: Mapped[str]
  quantity: Mapped[int] = mapped_column(default=1)  # more than 1 only without a number
  area: Mapped[str | None] = mapped_column(default=None)  # code of the green area, e.g. 2.093
  number: Mapped[str | None] = mapped_column(default=None)  # inventory number within the area or street, e.g. 30 or 11b
  district: Mapped[int | None] = mapped_column(default=None)  # quartiere, 1 to 6
  reason: Mapped[str | None] = mapped_column(default=None)


def check_trees(trees: list[Tree]) -> None:
  """Raise ParseError if the trees can't be right. Also used for YAML files written by hand."""
  if not trees:
    raise ParseError("no trees")
  for t in trees:
    if not t.place or not t.species:
      raise ParseError(f"place or species missing: {t}")
    if t.quantity < 1 or (t.number and t.quantity != 1):
      raise ParseError(f"wrong quantity: {t}")
    if t.number and not re.fullmatch(r"\d+[a-z]?", t.number):
      raise ParseError(f"wrong inventory number: {t}")
    if t.area and not re.fullmatch(r"[1-6]\.\d{3,5}[a-z]?", t.area):
      raise ParseError(f"wrong area code: {t}")
    if t.district is not None and t.district not in range(1, 7):
      raise ParseError(f"wrong district: {t}")


def load_yaml(path: Path) -> list[Tree]:
  """The trees in a YAML file. Only a file with "parser: none" can have no trees."""
  try:
    # BaseLoader keeps every value as text: otherwise an unquoted area 2.090 would become the number 2.09
    data = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
    entries: list[dict[str, Any]] = data["trees"]
    if data.get("parser") == "none" and entries == []:
      return []
    for e in entries:
      e.update({k: int(e[k]) for k in ("district", "quantity") if k in e})
    trees = [Tree(**e) for e in entries]
    check_trees(trees)
  except (yaml.YAMLError, ParseError, KeyError, TypeError, ValueError, AttributeError) as e:
    raise ParseError(f"{path}: {e}") from e
  return trees
