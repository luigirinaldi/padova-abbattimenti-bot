# comune-padova-tracker

Reports new **tree-felling notices** on Telegram and extracts the trees they list. The Comune di Padova publishes them on the
[interventi sugli alberi in area pubblica](https://www.comune.padova.it/interventi-sugli-alberi-area-pubblica) page
("work on trees in public areas").

The Comune fells a tree 30 days after it publishes the notice. During those 30 days anyone can send a counter-assessment
(*contro-perizia*), signed by a qualified professional, by certified email (PEC) to verde@pec.comune.padova.it.
That is why it helps to know as soon as a new row appears.

| file | what it does |
|---|---|
| `tracker/fellings.py` | command: checks the page, stores and announces new notices |
| `tracker/update_trees.py` | command: downloads the notices' PDFs and fills the `trees` table |
| `tracker/trees.py` | what a tree is: the table, its checks and the `trees.yaml` files |
| `pdfs/parsers.py` | reads the trees in a PDF, with one function per layout |
| `init.sh` | rebuilds the database from the site |
| `.github/workflows/track.yml` | runs the two commands every day |

## Usage

The project is managed with [uv](https://docs.astral.sh/uv/). `uv run` creates `.venv` the first time, using the Python version pinned in `.python-version` (3.13).

```sh
uv run -m tracker.fellings                       # fetch, check, print new rows, store them in data/fellings.db
uv run -m tracker.fellings --path archivio-interventi-sugli-alberi-area-pubblica-anno-2025-0   # track another page
uv run -m tracker.fellings --path archivio-interventi-sugli-alberi-area-pubblica-anno-2024 --follow-redirects   # older reports
uv run -m tracker.fellings --send                # also send new rows to Telegram
uv run -m tracker.fellings --dry-run             # same, but store and send nothing
uv run -m tracker.fellings --from-file page.json # use a saved API response (offline testing)
uv run -m tracker.fellings --db other.db         # use a different database file
./init.sh                                        # delete data/fellings.db and rebuild it, trees included; keeps data/notices

uv run -m tracker.update_trees                   # read the new notices' PDFs and update the trees table
```
The last one is explained in [Trees](#trees).

`--path` takes the part of the page URL after `comune.padova.it/`, for any page with the same layout. The default is `interventi-sugli-alberi-area-pubblica`. Each page's rows are stored and checked separately in the same database.

| page | status (28/12/2026) |
|---|---|
| `interventi-sugli-alberi-area-pubblica` (current year) | OK, 73 rows |
| `archivio-interventi-sugli-alberi-area-pubblica-anno-2025-0` | OK, 106 rows |
| `archivio-interventi-sugli-alberi-area-pubblica-anno-2024` | OK only with `--follow-redirects`, 81 rows (see below) |

**`--follow-redirects` (special case for the older reports).** In the 2024 archive, 149 of the 161 links point to old padovanet.it pages instead of PDFs, and one link has `target="_blank"`.
- On comune.padova.it each of those pages is a redirect to the PDF. The API returns `{"is_redirected": true, "redirect": "/sites/default/files/….pdf"}` for it.
- With the flag, the script accepts padovanet.it links and `target`. For each **new** row, it makes one API request per such link and stores the resolved PDF URL; `raw_html` keeps the original link.
- A link that doesn't redirect to a PDF is an error (exit 2).
- The first run of the 2024 archive takes about a minute. Later runs make no requests unless there are new rows.

It uses [SQLAlchemy](https://www.sqlalchemy.org/) for the database and [`python-telegram-bot`](https://python-telegram-bot.org/) for `--send`.

Exit codes:
- `0`: success, with or without new rows.
- `2`: error. That covers network, database and Telegram failures and **any** page that breaks the rules below. On an error nothing is written, so the script keeps failing until someone looks at the page.

Example output:
```
+ NEW  [street_trees] 2027-01-05  Abbattimento albero (tabella pubblicata in data 05/01/2027)  -> https://…/Relazione%20test.pdf
ERROR: the page does not match the expected layout: street_trees: the stored rows are not all at the bottom of the table, unchanged: #61 edited or removed
```

The labels stay in Italian, exactly as they appear on the site.

## Telegram message

`--send` announces new rows in one Italian message, with the label and PDF links of the newest one:
```sh
TELEGRAM_TOKEN=… TELEGRAM_CHAT_ID=@channelname TELEGRAM_DEV_CHAT_ID=-100… uv run -m tracker.fellings --send
```

- Nothing goes to the public channel if there are no new rows, or on a page's first run, when every row would count as new.
- The rows are inserted, then the message is sent, then the database is committed. If the database or Telegram fails, the script exits with 2 and stores nothing, so the next run tries again.
- If there is more than one new row, the message shows the newest and then how many others there are ("… e altri N"). It always ends with a link to the page.
- The dev channel (`TELEGRAM_DEV_CHAT_ID`) gets a message when a run fails, with the error, and when a run works but finds nothing new. On GitHub Actions it includes a link to the workflow run. The same bot posts in both channels.

To test the real Telegram bot, run `tests/send_test.sh` with the same three variables. It builds a small database from a cached page, finds the one new row in a second cached page, and **really sends it** to the channel, labelled "PROVA del bot, non è un vero abbattimento". It then sends a "No changes" and an error to the dev channel. It doesn't touch `fellings.db`.

## Trees

`tracker/update_trees.py` keeps one folder per notice and fills the `trees` table from them:
```
data/notices/2026/2026-08-18 green_areas Abbattimenti/
  elenco.pdf    the "Elenco alberi" PDF, a table of the trees to fell
  trees.yaml    the trees
```
1. **Folders:** each new notice gets one, named after its date, section and text. The name is only for people, so it can be changed: a folder belongs to the notice whose first PDF link is the `source` in `trees.yaml`.
2. **PDFs:** the "Elenco alberi" is downloaded and read by `pdfs/parsers.py`, which has one parser per layout. If that isn't possible (no such PDF, a dead link, a scan), `trees.yaml` has `parser: none`, the error and no trees. Every run tries these notices again, in case the site or the parsers have changed. The reports are not downloaded.
3. **Table:** `trees` is emptied and filled again from the `trees.yaml` files, and `fellings.has_trees` is set. If a file is wrong, nothing is changed and the exit code is 2.

With `--send`, new notices without trees and wrong files are reported to the dev channel (it needs `TELEGRAM_TOKEN` and `TELEGRAM_DEV_CHAT_ID`).

**To add the trees of a notice by hand**, for example from its report, edit its `trees.yaml`: remove the `error` and change `parser: none` to `manual`.
```yaml
source: https://www.comune.padova.it/sites/default/files/2026-08/tabella.pdf
parser: manual
trees:
- place: Via Aspetti - Agostini   # required
  area: 2.093                     # code of the green area
  number: 30                      # inventory number
  district: 2                     # quartiere, 1 to 6
  species: Populus alba           # required
  reason: Pianta morta
- place: Via Sorio
  quantity: 23                    # for trees without a number
  species: Acer negundo
```
Files with trees are never overwritten, so they can also be corrected by hand. **To read a PDF again**, set `parser: none` and `trees: []`.

The daily run uses the files on the `data` branch, so make corrections there, in the `../data` workspace (see [YEARLY_ROLLOVER.md](YEARLY_ROLLOVER.md) for the jj commands). The next run loads them.

## Tests

```sh
uv run pytest
```

They run offline in under a second, with temporary databases and a fake Telegram. There is one test file per module.

## Daily run (GitHub Actions)

`.github/workflows/track.yml` checks the current page once a day. If there are new rows it sends them to Telegram. Then it updates the trees. Finally it commits the changes to the `data` branch, which holds only `fellings.db` and `notices/`.
- **Sending fails:** the rows aren't stored, so the next run finds the same rows and tries again.
- **Sending works but the push fails:** the next run sends the same message again.
- **A new notice has no trees** (no PDF, or no parser can read it): the dev channel gets one message. The run passes.
- **A `trees.yaml` is wrong, or the command for the trees crashes:** the fellings are still saved, then the run counts as failed. The next run picks up what was left.
- **The database is missing:** the run fails. Otherwise it would count as a first run and announce nothing.

Setup:
1. Create a bot with [@BotFather](https://t.me/BotFather) and add it to both channels as an admin that can post.
2. In the GitHub repository settings, add the Actions secrets `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID` and `TELEGRAM_DEV_CHAT_ID` (`@channelname`, or the numeric id of a private channel).
3. Create the `data` branch from fresh local data, using [jj](https://docs.jj-vcs.dev/) and a second workspace, `../data`:
   ```sh
   ./init.sh
   jj workspace add ../data -r 'root()'
   cp -r data/fellings.db data/notices ../data/
   cd ../data
   jj config set --workspace snapshot.max-new-file-size 20MiB   # jj skips new files over 1 MiB, and some PDFs are larger
   jj describe -m "Add the data"
   jj bookmark set data -r @
   jj git push -b data
   ```
   If the branch already exists, follow steps 2 and 3 of [YEARLY_ROLLOVER.md](YEARLY_ROLLOVER.md) instead.
4. Start the workflow once by hand from the Actions tab to check that it passes. It should report "No changes" to the dev channel. To check the public channel, run `tests/send_test.sh`.

Once a year the run fails on purpose and needs a manual step: see [YEARLY_ROLLOVER.md](YEARLY_ROLLOVER.md).

GitHub emails you when a run fails. In public repositories it also disables scheduled workflows after 60 days without repository activity.

## Data source

The site is an Angular app, so its HTML pages are empty shells. The content comes from the public Drupal JSON API, with the page path as `path`:

```
https://www.comune.padova.it/api/entity?path=/interventi-sugli-alberi-area-pubblica
```

`data.changed` is the page's last-modified timestamp. The HTML is in `data.information_partials[0].text_body.processed`; if it isn't there, the script fails with exit 2.

## Rules the page must follow

These rules match the current page and the 2025 archive as they were on 28/12/2026 (the 2024 archive also passes with `--follow-redirects`). The script fails with exit 2 if any of them is broken.

**Layout**
- There are exactly two `<table>`s, in this order, each preceded by a `<strong>` heading:
  - **ELENCO ABBATTIMENTI ALBERATURE STRADALI** (street trees) becomes `street_trees`;
  - **ELENCO ABBATTIMENTI ALBERATURE IN AREE VERDI** (trees in parks and green areas) becomes `green_areas`.
- The first row of each table is exactly
  `<tr><td><strong>Elenco alberi</strong></td><td><strong>Informazioni sugli alberi</strong></td></tr>`.
- Every other row is one publication. It has exactly 2 cells, and the only tags inside it are `td`, `a` (with only `href`) and `br`.
  - **Column 1:** non-empty text, plus 0 or more links to the list of trees (*tabella*). The text usually includes the date, e.g. `(tabella pubblicata in data 29/10/2026)`.
  - **Column 2:** one or more links to the technical reports (*relazione*, *censimento*, *parere*, …), separated by `<br>`.
- Every link is `https://…` and ends in `.pdf`.
- No two rows are identical. A row is identified by its section, the text of both columns and all its PDF links.

**Rows are only ever added on top (append-only).** For each table, every stored row must appear at the bottom of the page with **exactly the same raw HTML** and in the same order. In other words, `new == (new − old) ++ old`, because the page lists newest first. The script takes the stored rows' HTML off the bottom of each table and parses only what is left on top: the new rows.

The script stops with an error, writing nothing, if a stored row was:
- edited (even one character);
- removed;
- moved;
- had a row inserted between it and its neighbours.

A republication counts as a new row on top. For example, the poplar's notice reads `Abbattimento (già pubblicato in data 18/8/2026)`, so it is marked `republished`.

## Database (`data/fellings.db`)

A SQLite file, created on the first run and ignored by version control (`/data/` in `.gitignore`). The tables are defined by the `Felling` and `Run` classes in `tracker/fellings.py` and `Tree` in `tracker/trees.py`. There is no migration: if they change, rebuild the file with `./init.sh`.

**`fellings`**: one row per publication per page.

| column | meaning |
|---|---|
| `id` | `INTEGER PRIMARY KEY`, assigned by SQLite. New rows are inserted in date order. |
| `page` | page path the row comes from, e.g. `interventi-sugli-alberi-area-pubblica` |
| `section` | `street_trees` or `green_areas` |
| `seq` | position counted from the bottom of the table (oldest = 0). It stays stable because rows are only added on top. `UNIQUE(page, section, seq)`. |
| `label` | text of column 1, in Italian as on the site |
| `report_text` | text of column 2, with the link texts joined by ` \| ` |
| `table_urls` | JSON array of the PDF links in column 1 (may be `[]`) |
| `report_urls` | JSON array of the PDF links in column 2 (at least one) |
| `date` | first `dd/mm/yyyy` date in the label, as `YYYY-MM-DD` (may be NULL) |
| `republished` | 1 if the label says `già pubblicato in data …` |
| `raw_html` | the row's `<tr>…</tr>` exactly as published, used for the append-only check |
| `first_seen` | time of the run that added the row, in UTC |
| `has_trees` | 1 if the notice has rows in `trees`. Set when the trees are loaded. |

`UNIQUE(page, section, label, report_text, table_urls, report_urls)` makes sure the same publication can't be stored twice for one page.

**`runs`**: one row per run that wrote to the database. It records `fetched_at`, the `page` path, the page's own `page_changed` timestamp, `n_rows` and `n_added`.

**`trees`**: one row per tree in the notices' PDFs, or per group of trees without inventory numbers. A tree listed in two notices appears twice.

| column | meaning |
|---|---|
| `id` | assigned by SQLite, in the order of the notices and of their lists. It can change at the next load. |
| `felling_id` | the notice (`fellings.id`) |
| `place` | street or green area, as in the PDF |
| `species` | as in the PDF |
| `quantity` | number of trees, more than 1 only without a `number` |
| `area` | code of the green area, e.g. `2.093` (may be NULL) |
| `number` | inventory number within the area or street, e.g. `30` or `11b` (may be NULL) |
| `district` | *quartiere*, 1 to 6 (may be NULL) |
| `reason` | reason for the felling, as in the PDF (may be NULL) |

Example queries:
```sh
sqlite3 data/fellings.db "SELECT id, date, label FROM fellings WHERE page = 'interventi-sugli-alberi-area-pubblica' ORDER BY date DESC LIMIT 10"
sqlite3 data/fellings.db "SELECT page, section, count(*) FROM fellings GROUP BY page, section"
sqlite3 data/fellings.db "SELECT f.id, f.date, r.value FROM fellings f, json_each(f.report_urls) r WHERE f.id = 12"
sqlite3 data/fellings.db "SELECT id, first_seen, label FROM fellings WHERE first_seen > date('now', '-7 days')"
sqlite3 data/fellings.db "SELECT * FROM runs ORDER BY id DESC LIMIT 5"
sqlite3 data/fellings.db "SELECT id, date, table_urls FROM fellings WHERE NOT has_trees AND table_urls <> '[]'"   # still to do by hand
sqlite3 data/fellings.db "SELECT species, sum(quantity) AS n FROM trees GROUP BY species ORDER BY n DESC LIMIT 10"
sqlite3 data/fellings.db "SELECT f.date, t.* FROM trees t JOIN fellings f ON f.id = t.felling_id WHERE t.place LIKE '%Sorio%'"
```
