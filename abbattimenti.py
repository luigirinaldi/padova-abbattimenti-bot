#!/usr/bin/env python3
"""Tracker minimo delle pubblicazioni di abbattimenti alberi del Comune di Padova.

Scarica la pagina "interventi sugli alberi in area pubblica" tramite l'API JSON
del sito, legge le due tabelle (alberature stradali / aree verdi), confronta le
righe con quelle salvate in abbattimenti.json e stampa cosa è cambiato.

Codici d'uscita: 0 = nessuna modifica, 1 = modifiche, 2 = errore.
"""
import argparse
import datetime as dt
import hashlib
import json
import re
import sys
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

API = "https://www.comune.padova.it/api/entity?path="
PATH = "/interventi-sugli-alberi-area-pubblica"
DEFAULT_DB = Path(__file__).with_name("abbattimenti.json")
FIELDS = ("section", "label", "date", "republished", "tabella_url", "relazione_url")


def fetch_page(path):
    req = urllib.request.Request(API + path, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def extract_html(page):
    """Unisce tutte le stringhe 'processed' che contengono una tabella."""
    out = []

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k == "processed" and isinstance(v, str) and "<table" in v:
                    out.append(v)
                else:
                    walk(v)
        elif isinstance(o, list):
            for x in o:
                walk(x)

    walk(page)
    return "\n".join(out)


class TableParser(HTMLParser):
    """Raccoglie le righe delle tabelle: ogni cella = (testo, [href])."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows = []          # (section_heading, [cells])
        self.heading = ""       # ultimo <strong> fuori dalle tabelle
        self.in_table = self.in_strong = False
        self.row = self.cell = None
        self._strong = []

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.in_table = True
        elif tag == "tr" and self.in_table:
            self.row = []
        elif tag == "td" and self.row is not None:
            self.cell = {"text": [], "hrefs": []}
        elif tag == "a" and self.cell is not None:
            href = dict(attrs).get("href")
            if href:
                self.cell["hrefs"].append(href)
        elif tag == "strong" and not self.in_table:
            self.in_strong, self._strong = True, []

    def handle_endtag(self, tag):
        if tag == "table":
            self.in_table = False
        elif tag == "tr" and self.row is not None:
            if self.row:
                self.rows.append((self.heading, self.row))
            self.row = None
        elif tag == "td" and self.cell is not None:
            text = re.sub(r"\s+", " ", "".join(self.cell["text"])).strip()
            self.row.append((text, self.cell["hrefs"]))
            self.cell = None
        elif tag == "strong" and self.in_strong:
            self.in_strong = False
            text = clean("".join(self._strong))
            if text:
                self.heading = text

    def handle_data(self, data):
        if self.cell is not None:
            self.cell["text"].append(data)
        if self.in_strong:
            self._strong.append(data)


def clean(s):
    s = re.sub(r"[\u200b\u00a0]", " ", s)   # zero-width space e &nbsp; del CMS
    return re.sub(r"\s+", " ", s).strip()


def section_key(heading):
    h = heading.upper()
    if "STRADAL" in h:
        return "stradali"
    if "AREE VERDI" in h:
        return "aree_verdi"
    return re.sub(r"\W+", "_", heading.lower()).strip("_") or "sconosciuta"


def iso_date(text):
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)
    if not m:
        return None
    d, mth, y = map(int, m.groups())
    try:
        return dt.date(y, mth, d).isoformat()
    except ValueError:
        return None


def normalize(heading, cells):
    col1_text, col1_hrefs = cells[0]
    col2_hrefs = cells[1][1] if len(cells) > 1 else []
    label = clean(col1_text)
    section = section_key(heading)
    tabella = col1_hrefs[0] if col1_hrefs else None
    relazione = col2_hrefs[0] if col2_hrefs else None
    rid = tabella or relazione or hashlib.sha1(f"{section}|{label}".encode()).hexdigest()[:12]
    return {
        "id": rid,
        "section": section,
        "label": label,
        "date": iso_date(label),
        "republished": "già pubblicat" in label.lower(),
        "tabella_url": tabella,
        "relazione_url": relazione,
    }


def parse_rows(html):
    p = TableParser()
    p.feed(html)
    rows = []
    for heading, cells in p.rows:
        if cells and cells[0][0].lower().startswith("elenco alberi"):
            continue  # riga d'intestazione
        if not any(text or hrefs for text, hrefs in cells):
            continue
        rows.append(normalize(heading, cells))
    return rows


def diff(old, new):
    o = {r["id"]: r for r in old}
    n = {r["id"]: r for r in new}
    added = [n[k] for k in n if k not in o]
    removed = [o[k] for k in o if k not in n]
    changed = []
    for k in n.keys() & o.keys():
        fields = {f: (o[k].get(f), n[k].get(f)) for f in FIELDS if o[k].get(f) != n[k].get(f)}
        if fields:
            changed.append((n[k], fields))
    return added, removed, changed


def fmt(r):
    return f"[{r['section']}] {r['date'] or '----------'}  {r['label']}  -> {r['relazione_url'] or r['tabella_url'] or ''}"


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", type=Path, default=DEFAULT_DB, help="file JSON di stato")
    ap.add_argument("--dry-run", action="store_true", help="non salvare lo stato")
    ap.add_argument("--from-file", type=Path, help="usa un JSON API salvato invece di scaricarlo")
    args = ap.parse_args()

    old = json.loads(args.db.read_text()) if args.db.exists() else {"rows": []}
    try:
        page = json.loads(args.from_file.read_text()) if args.from_file else fetch_page(PATH)
        new_rows = parse_rows(extract_html(page))
    except Exception as e:  # rete, JSON, HTML
        print(f"ERRORE: {e}", file=sys.stderr)
        return 2

    if not new_rows or len(new_rows) < len(old["rows"]) / 2:
        print(f"ERRORE: lette {len(new_rows)} righe (salvate {len(old['rows'])}): "
              "layout cambiato? Stato non sovrascritto.", file=sys.stderr)
        return 2

    page_changed = page.get("data", {}).get("changed")
    added, removed, changed = diff(old["rows"], new_rows)

    if not old["rows"]:
        print(f"Prima esecuzione: {len(new_rows)} righe.")
    for r in sorted(added, key=lambda r: r["date"] or ""):
        print("+ NUOVA   " + fmt(r))
    for r, fields in changed:
        what = "; ".join(f"{f}: {a!r} -> {b!r}" for f, (a, b) in fields.items())
        print("~ MODIF.  " + fmt(r) + "\n          " + what)
    for r in removed:
        print("- RIMOSSA " + fmt(r))
    if not (added or removed or changed):
        print(f"Nessuna modifica ({len(new_rows)} righe, pagina modificata il {page_changed}).")

    if not args.dry_run:
        state = {
            "page_changed": page_changed,
            "fetched_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "rows": sorted(new_rows, key=lambda r: r["id"]),
        }
        args.db.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n")

    return 1 if (added or removed or changed) else 0


if __name__ == "__main__":
    sys.exit(main())
