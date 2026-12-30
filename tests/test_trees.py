"""Offline tests for the checks on trees and for reading their YAML files. Run with `uv run pytest`."""

from pathlib import Path

import pytest

from tracker.trees import ParseError, Tree, check_trees, load_yaml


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
  path.write_text("trees:\n- {place: Via Sorio, species: Acer, area: 2.090, number: 30}\n")
  [tree] = load_yaml(path)
  assert (tree.area, tree.number, tree.quantity) == ("2.090", "30", 1)


@pytest.mark.parametrize("text", ["", "trees:", "trees: [x]", "trees: [{place: A, specie: B}]", "trees: [{place: A"])
def test_bad_yaml(tmp_path: Path, text: str) -> None:
  path = tmp_path / "x.yaml"
  path.write_text(text)
  with pytest.raises(ParseError):
    load_yaml(path)
