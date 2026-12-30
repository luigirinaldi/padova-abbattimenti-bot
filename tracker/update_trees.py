"""Bring the trees up to date with the stored notices.

Each notice has a folder, such as "data/notices/2026/2026-08-18 green_areas Abbattimenti", with its "Elenco alberi"
PDF, if it has one, and a trees.yaml file. This command creates the missing folders, has pdfs/parsers.py read the
PDFs of the notices without trees, new or old, and fills the trees table again from all the trees.yaml files.

A folder belongs to the notice whose first PDF link is the "source" in trees.yaml. Its name is only for people.

Exit codes: 0 = success, even if some notices have no trees; 2 = a trees.yaml file is wrong and nothing was changed.
"""

import argparse
import itertools
import re
import sys
from dataclasses import replace
from http.client import HTTPException
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlsplit

import sqlalchemy as sa
from sqlalchemy.orm import Session

from pdfs.parsers import try_parse
from tracker.fellings import DEFAULT_DB, DEV_CHAT, SITE, Base, Felling, check_environment, fetch, send_dev
from tracker.trees import ParseError, Tree, load_yaml, save_yaml

DEFAULT_NOTICES = DEFAULT_DB.parent / "notices"
TABLE_PDF = "elenco.pdf"
TREES_YAML = "trees.yaml"


def download_pdf(url: str, path: Path) -> None:
  # Always from the current site: a few links have the name of a server that no longer exists
  content = fetch(urljoin(SITE, quote(unquote(urlsplit(url).path))))
  if not content.startswith(b"%PDF-"):
    raise ParseError("not a PDF")
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_bytes(content)


def read_folders(notices: Path) -> dict[str, tuple[Path, list[Tree]]]:
  """The folder and the trees of each source. Raises ParseError, listing all the wrong files."""
  folders: dict[str, tuple[Path, list[Tree]]] = {}
  errors = []
  for path in sorted(notices.rglob(TREES_YAML)):
    try:
      source, trees = load_yaml(path)
      if source in folders:
        raise ParseError(f"{path}: same source as {folders[source][0]}")
      folders[source] = path.parent, trees
    except ParseError as e:
      errors.append(str(e))
  if errors:
    raise ParseError("\n".join(errors))
  return folders


def new_folder(notices: Path, felling: Felling) -> Path:
  """A free folder name for a notice: its date, section and text. A number is added if the name is taken."""
  text = re.sub(r"\(.*", "", felling.label)  # without "(tabella pubblicata in data 18/08/2026)"
  text = " ".join(re.sub(r"[^\w.,'-]", " ", text).split())[:80]
  name = f"{felling.date or ''} {felling.section} {text}".strip()
  year = notices / (str(felling.date.year) if felling.date else "undated")
  names = itertools.chain([name], (f"{name} {n}" for n in itertools.count(2)))
  return next(year / n for n in names if not (year / n).exists())


def read_trees(felling: Felling, folder: Path) -> tuple[str, list[Tree], str | None]:
  """Download and parse the "Elenco alberi" PDF of a notice. Returns the parser's name, the trees and the error."""
  if len(felling.table_urls) != 1:
    return "none", [], f'{len(felling.table_urls) or "no"} "Elenco alberi" PDFs'
  pdf = folder / TABLE_PDF
  if not pdf.exists():
    try:
      download_pdf(felling.table_urls[0], pdf)
    except (OSError, HTTPException, ParseError) as e:
      return "none", [], f"PDF not downloaded: {e}"
  return try_parse(pdf)


def update_trees(session: Session, notices: Path) -> list[str]:
  """Create the missing folders and fill the trees table again. Returns the new notices without trees."""
  folders = read_folders(notices)
  without_trees = []
  session.execute(sa.delete(Tree))
  for felling in session.scalars(sa.select(Felling).order_by(Felling.id)).all():
    source = (felling.table_urls or felling.report_urls)[0]
    is_new = source not in folders
    folder, trees = (new_folder(notices, felling), []) if is_new else folders[source]
    if not trees:  # also for old notices: a download can work again, and there can be a new parser
      parser, trees, error = read_trees(felling, folder)
      if is_new or not error:
        folder.mkdir(parents=True, exist_ok=True)
        save_yaml(folder / TREES_YAML, source, parser, trees, error)
        folders[source] = folder, trees
        print(f"{folder.relative_to(notices)}: {error or f'{len(trees)} entries read by {parser}'}")
        if error:
          without_trees.append(f"{folder.relative_to(notices)}: {error}")
    felling.has_trees = bool(trees)
    for tree in map(replace, trees):  # a copy, because two notices could have the same source
      tree.felling_id = felling.id
      session.add(tree)
  return without_trees


def main() -> int:
  ap = argparse.ArgumentParser(description="Downloads the PDFs of the stored notices and loads the trees they list.")
  ap.add_argument("--db", type=Path, default=DEFAULT_DB, help="SQLite database file")
  ap.add_argument("--notices", type=Path, default=DEFAULT_NOTICES, help="folder with one folder per notice")
  ap.add_argument(
    "--send", action="store_true", help="report new notices without trees, and errors, to the dev channel"
  )
  args = ap.parse_args()
  if args.send:
    check_environment(ap, DEV_CHAT)

  engine = sa.create_engine(f"sqlite:///{args.db}", hide_parameters=True)
  Base.metadata.create_all(engine)
  report = ""
  status = 0
  try:
    with Session(engine) as session, session.begin():
      if without_trees := update_trees(session, args.notices):
        report = "\n".join(["New notices without trees. Add them by hand to their trees.yaml:", *without_trees])
      print(f"{session.scalar(sa.select(sa.func.sum(Tree.quantity))) or 0} trees loaded.")
  except ParseError as e:
    report = f"The trees were not updated, because of wrong trees.yaml files:\n{e}"
    print(f"ERROR: {report}", file=sys.stderr)
    status = 2
  if report and args.send:
    send_dev(report)
  return status


if __name__ == "__main__":
  sys.exit(main())
