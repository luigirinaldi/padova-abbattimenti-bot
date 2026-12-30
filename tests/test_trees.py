"""Offline tests for the checks on trees and for their YAML files. Run with `uv run pytest`."""

from pathlib import Path
from typing import Any

import pytest

from tracker.trees import ParseError, Tree, check_trees, load_yaml, save_yaml


@pytest.mark.parametrize(
  "wrong",
  [
    [],
    [Tree("", "Acer")],
    [Tree("Via Sorio", "")],
    [Tree("Via Sorio", "Acer", quantity=0)],
    [Tree("Via Sorio", "Acer", quantity=2, number="7")],
    [Tree("Via Sorio", "Acer", number="vedi allegato")],
    [Tree("Via Sorio", "Acer", area="2,093")],
    [Tree("Via Sorio", "Acer", district=7)],
  ],
)
def test_check_trees_rejects(wrong: list[Tree]) -> None:
  with pytest.raises(ParseError):
    check_trees(wrong)


def test_yaml_written_by_hand(tmp_path: Path) -> None:
  path = tmp_path / "x.yaml"
  path.write_text("source: x\ntrees:\n- {place: Via Sorio, species: Acer, area: 2.090, number: 30}\n")
  _, [tree] = load_yaml(path)
  assert (tree.area, tree.number, tree.quantity) == ("2.090", "30", 1)


@pytest.mark.parametrize(
  "text", ["", "trees:", "trees: []", "trees: [x]", "trees: [{place: A, specie: B}]", "trees: [{place: A"]
)
def test_bad_yaml(tmp_path: Path, text: str) -> None:
  path = tmp_path / "x.yaml"
  path.write_text("source: x\n" + text)
  with pytest.raises(ParseError):
    load_yaml(path)


def test_yaml_round_trip(tmp_path: Path) -> None:
  path = tmp_path / "x.yaml"
  trees = [
    Tree('Città: "Giardino"', "Acer", area="2.090", number="007", district=2, reason="È morta"),
    Tree("Via Sorio", "Tilia", quantity=23),
  ]
  save_yaml(path, "https://x/y.pdf", "some_parser", trees)

  def fields(ts: list[Tree]) -> list[tuple[Any, ...]]:
    return [(t.place, t.species, t.quantity, t.area, t.number, t.district, t.reason) for t in ts]

  source, loaded = load_yaml(path)
  assert source == "https://x/y.pdf"
  assert fields(loaded) == fields(trees)


def test_yaml_without_trees(tmp_path: Path) -> None:
  path = tmp_path / "x.yaml"
  save_yaml(path, "https://x/y.pdf", "none", [], "only images")
  assert "parser: none\nerror: only images\n" in path.read_text()
  assert load_yaml(path) == ("https://x/y.pdf", [])
