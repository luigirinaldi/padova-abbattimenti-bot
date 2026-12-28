# comune-padova-tracker

A minimal script that reports new **tree-felling notices** published by the Comune di Padova on the
[interventi sugli alberi in area pubblica](https://www.comune.padova.it/interventi-sugli-alberi-area-pubblica) page
("work on trees in public areas").

The Comune fells a tree 30 days after it publishes the notice. During those 30 days anyone can send a counter-assessment
(*contro-perizia*), signed by a qualified professional, by certified email (PEC) to verde@pec.comune.padova.it.
That is why it helps to know as soon as a new row appears.

## Usage

The project is managed with [uv](https://docs.astral.sh/uv/). `uv run` creates `.venv` the first time, using the Python version pinned in `.python-version` (3.13).

```sh
uv run fellings.py                       # fetch, compare with fellings.json, print the diff, save
uv run fellings.py --dry-run             # same, but do not save
uv run fellings.py --from-file page.json # use a saved API response (offline testing)
uv run fellings.py --db other.json       # use a different state file
```

The script uses only the standard library (Python ≥ 3.10), so `pyproject.toml` lists no dependencies. Add one with `uv add <package>`.

Exit codes:
- `0`: no changes.
- `1`: changes found.
- `2`: error. That covers network failures, 0 rows parsed, and fewer than half the saved rows parsed. In every error case the state file is **not** overwritten, so a change in the page layout is never mistaken for every row being removed.

Example output:
```
+ NEW      [green_areas] 2026-12-03  Abbattimenti (tabella pubblicata in data 3/12/2026)  -> https://…/abbattimenti%203%20dicembre%202026.pdf
~ CHANGED  [street_trees] 2026-10-21  …
           date: '2026-10-21' -> '2026-10-22'
- REMOVED  [street_trees] …
```

The labels stay in Italian, exactly as they appear on the site.

## Data source

The site is an Angular app, so its HTML pages are empty shells. The content comes from the public Drupal JSON API:

```
https://www.comune.padova.it/api/entity?path=/interventi-sugli-alberi-area-pubblica
```

- `data.changed` is the page's last-modified timestamp.
- The HTML is in `data.information_partials[*].text_body.processed`. It contains two tables:
  - **ELENCO ABBATTIMENTI ALBERATURE STRADALI** (street trees) becomes `street_trees`.
  - **ELENCO ABBATTIMENTI ALBERATURE IN AREE VERDI** (trees in parks and green areas) becomes `green_areas`.
- Each row is one publication:
  - column 1 holds the link to the list PDF (*tabella*) and the publication date, e.g. `(tabella pubblicata in data 29/10/2026)`;
  - column 2 holds the link to the technical report PDF (*relazione*).
- A republished notice reads `già pubblicato in data …` ("already published on …").

## `fellings.json` format

```json
{
  "page_changed": "2026-12-17T14:48:24+00:00",
  "fetched_at": "2026-12-28T14:12:00+00:00",
  "rows": [
    {
      "id": "<table URL, else report URL, else hash of section+label>",
      "section": "street_trees | green_areas",
      "label": "Abbattimenti alberi (tabella pubblicata in data 21/10/2026)",
      "date": "2026-10-21",
      "republished": false,
      "table_url": "https://…pdf",
      "report_url": "https://…pdf"
    }
  ]
}
```

The rows are sorted by `id`, so the file diffs cleanly under version control. Committing it after each run keeps a history of the list.

## Possible next steps
- Also track the 2025 and 2024 archive pages: `/archivio-interventi-sugli-alberi-area-pubblica-anno-2025-0` and `-anno-2024`.
- Download new PDFs and extract the individual trees (street, species, tag number).
- Send notifications by Telegram or email, and run the script on a schedule (cron or GitHub Actions).
