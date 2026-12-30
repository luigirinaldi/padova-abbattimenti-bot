"""Bring the trees up to date with the stored notices.

Downloads the missing PDFs, has pdfs/parsers.py write a YAML file for each PDF that has none, and fills the trees
table again from all the YAML files. It can be run at any time, for example after editing a YAML file by hand.

Exit codes: 0 = success, even if some PDFs could not be downloaded or read; 2 = a YAML file is wrong.
"""

import argparse
import datetime as dt
import sys
import urllib.request
from http.client import HTTPException
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlsplit

import sqlalchemy as sa
from sqlalchemy.orm import Session

from pdfs.parsers import write_yaml
from tracker.fellings import DEFAULT_DB, DEV_CHAT, SITE, Base, Felling, check_environment, send_dev, utc_now
from tracker.trees import ParseError, Tree, load_yaml

DEFAULT_PDFS = DEFAULT_DB.parent / "pdfs"
SITE_FOLDER = "/sites/default/files/"  # where the site keeps its PDFs


def pdf_path(url: str, folder: Path) -> Path:
  """Where a PDF is stored: .../sites/default/files/2026-08/tabella%20(1).pdf -> folder/2026-08/tabella (1).pdf"""
  site_path = unquote(urlsplit(url).path)
  path = folder / site_path.removeprefix(SITE_FOLDER)
  if not site_path.startswith(SITE_FOLDER) or not path.resolve().is_relative_to(folder.resolve()):
    raise ParseError(f"unexpected PDF address: {url!r}")
  return path


def download_pdf(url: str, path: Path) -> None:
  # Always from the current site: a few links have the name of a server that no longer exists
  address = urljoin(SITE, quote(unquote(urlsplit(url).path)))
  request = urllib.request.Request(address, headers={"User-Agent": "Mozilla/5.0"})
  with urllib.request.urlopen(request, timeout=60) as r:
    content: bytes = r.read()
  if not content.startswith(b"%PDF-"):
    raise ParseError("not a PDF")
  path.parent.mkdir(parents=True, exist_ok=True)
  partial = path.with_name(path.name + ".part")
  partial.write_bytes(content)
  partial.rename(path)


def download(session: Session, folder: Path) -> list[str]:
  """Download the missing PDFs. Returns the errors to report.

  Those are only the errors of notices found in the last day: a few old links are dead for good.
  """
  yesterday = utc_now().replace(tzinfo=None) - dt.timedelta(days=1)
  errors = []
  for felling in session.scalars(sa.select(Felling).order_by(Felling.id)):
    for url in felling.table_urls:
      try:
        path = pdf_path(url, folder)
        if not path.exists():
          download_pdf(url, path)
          print(f"Downloaded {path}")
      except (OSError, HTTPException, ParseError) as e:
        error = f"{url}: {e}"
        print(f"ERROR: notice {felling.id}: {error}", file=sys.stderr)
        if felling.first_seen > yesterday:
          errors.append(error)
  return errors


def parse(folder: Path) -> list[str]:
  """Write a YAML file next to each PDF that has none. Returns the errors of the PDFs that no parser can read."""
  errors = []
  for pdf in sorted(folder.rglob("*")):
    if pdf.suffix.lower() == ".pdf" and not pdf.with_suffix(".yaml").exists():
      source = urljoin(SITE, SITE_FOLDER) + quote(pdf.relative_to(folder).as_posix())
      if error := write_yaml(pdf, source):
        errors.append(f"{pdf}: {error}")
        print(f"ERROR: {errors[-1]}", file=sys.stderr)
  return errors


def load(session: Session, folder: Path) -> list[str]:
  """Fill the trees table again from the YAML files. Returns the errors; the other files are still loaded."""
  errors = []
  session.execute(sa.delete(Tree))
  for felling in session.scalars(sa.select(Felling).order_by(Felling.id)).all():
    trees: list[Tree] = []
    for url in felling.table_urls:
      try:
        path = pdf_path(url, folder).with_suffix(".yaml")
        if path.exists():
          trees += load_yaml(path)
      except ParseError as e:
        errors.append(str(e))
        print(f"ERROR: notice {felling.id}: {e}", file=sys.stderr)
    for tree in trees:
      tree.felling_id = felling.id
    felling.has_trees = bool(trees)
    session.add_all(trees)
  return errors


def main() -> int:
  ap = argparse.ArgumentParser(description="Downloads the PDFs of the stored notices and loads the trees they list.")
  ap.add_argument("--db", type=Path, default=DEFAULT_DB, help="SQLite database file")
  ap.add_argument("--pdfs", type=Path, default=DEFAULT_PDFS, help="folder of the PDFs and YAML files")
  ap.add_argument("--send", action="store_true", help="report problems to the Telegram dev channel")
  args = ap.parse_args()
  if args.send:
    check_environment(ap, DEV_CHAT)

  engine = sa.create_engine(f"sqlite:///{args.db}", hide_parameters=True)
  Base.metadata.create_all(engine)
  with Session(engine) as session, session.begin():
    problems = {
      "PDFs not downloaded": download(session, args.pdfs),
      "PDFs that no parser can read (add the trees to their YAML files by hand)": parse(args.pdfs),
      "Wrong YAML files": (wrong := load(session, args.pdfs)),
    }
    print(f"{session.scalar(sa.select(sa.func.sum(Tree.quantity))) or 0} trees loaded.")
  report = "\n\n".join("\n".join([f"{title}:", *errors]) for title, errors in problems.items() if errors)
  if report and args.send:
    send_dev(report)
  return 2 if wrong else 0


if __name__ == "__main__":
  sys.exit(main())
