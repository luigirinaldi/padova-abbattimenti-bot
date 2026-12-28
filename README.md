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
uv run fellings.py                       # fetch, compare with fellings.db, print the diff, update the db
uv run fellings.py --dry-run             # same, but open the db read-only and write nothing
uv run fellings.py --from-file page.json # use a saved API response (offline testing)
uv run fellings.py --db other.db         # use a different database file
```

The script uses only the standard library (Python ≥ 3.10, including `sqlite3`), so `pyproject.toml` lists no dependencies. Add one with `uv add <package>`.

Exit codes:
- `0`: no changes.
- `1`: changes found.
- `2`: error. That covers network or database failures, 0 rows parsed, and fewer than half the stored rows parsed. In every error case the database is **not** modified, so a change in the page layout is never mistaken for every row being removed.

Example output (`#n` is the row's id in the database):
```
+ NEW      #74   [green_areas] 2026-12-03  Abbattimenti (tabella pubblicata in data 3/12/2026)  -> https://…/abbattimenti%203%20dicembre%202026.pdf
~ CHANGED  #5    [street_trees] 2026-10-21  …
           date: '2026-10-21' -> '2026-10-22'
- REMOVED  #12   [street_trees] …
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

## Database (`fellings.db`)

A SQLite file, created on the first run. It is ignored by version control (`*.db` in `.gitignore`); the history lives in the database itself.

**`fellings`**: one row per publication, ever seen.

| column | meaning |
|---|---|
| `id` | `INTEGER PRIMARY KEY`, assigned by SQLite (1, 2, 3, …). On the first run, rows are inserted in date order. |
| `key` | `UNIQUE`. The PDF link that identifies the row between runs: the list PDF, else the report PDF, else `section\|label`. |
| `section` | `street_trees` or `green_areas` |
| `label` | text of column 1, in Italian as on the site |
| `date` | publication date, `YYYY-MM-DD` (may be NULL) |
| `republished` | 1 if the label says `già pubblicato in data …` |
| `table_url`, `report_url` | links to the list PDF and the technical report PDF |
| `first_seen`, `last_seen` | UTC time of the first and the latest run that saw the row |
| `removed_at` | UTC time the row disappeared from the page; NULL while it is still listed |

Rows are never deleted. A row that disappears gets `removed_at`. If it comes back, it keeps its `id` and `removed_at` is cleared.

**`runs`**: one row per run that wrote to the database. It records `fetched_at`, the page's own `page_changed` timestamp, and counts of rows, added, changed and removed.

Example queries:
```sh
sqlite3 fellings.db "SELECT id, date, label FROM fellings WHERE removed_at IS NULL ORDER BY date DESC LIMIT 10"
sqlite3 fellings.db "SELECT id, first_seen, report_url FROM fellings WHERE first_seen > date('now', '-7 days')"
sqlite3 fellings.db "SELECT * FROM runs ORDER BY id DESC LIMIT 5"
```

## Possible next steps
- Also track the 2025 and 2024 archive pages: `/archivio-interventi-sugli-alberi-area-pubblica-anno-2025-0` and `-anno-2024`.
- Download new PDFs and extract the individual trees (street, species, tag number).
- Send notifications by Telegram or email, and run the script on a schedule (cron or GitHub Actions).
