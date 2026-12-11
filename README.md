# otterbot

Automated ingestion of published transient photometry into
[OTTER](https://github.com/astro-otter/otter).

On a schedule, otterbot:

1. finds newly refereed papers about transients in NASA ADS, and decides whether
   each one presents new photometry;
2. reads the paper's arXiv source (LaTeX tables and any machine-readable data
   files) and converts its photometry to OTTER JSON. Every value carries
   `provenance` (`direct`, `derived`, or `inferred`), and each quote used as
   evidence is checked against the paper text;
3. uploads the result to the OTTER `vetting` collection for a person to approve.

See [docs/plan.md](docs/plan.md) for the design and
[eval/README.md](eval/README.md) for the evaluation set.

Status: in development. The `otter` package changes this depends on (the
`provenance` schema field, corr_* and provenance columns in `from_csvs`, and the
photometry merge fix) are on the `dev` branch of
`astro-otter/otter`.

## How it works

```
ADS ─▶ ledger ─▶ triage ─▶ arXiv source ─▶ tables ─▶ plan ─▶ quote check ─▶ build ─▶ vetting
```

| step | module | what it does |
|---|---|---|
| discover | `ads.py` | Refereed astronomy articles that have an arXiv e-print, entered in ADS during the look-back window, with transient terms in the abstract. Also gives the bibcode and first author. |
| ledger | `ledger.py` | One entry per paper, keyed by arXiv id, in the `otterbot_ledger` ArangoDB collection (or a JSON file for local runs). Holds the status history, triage answers, warnings, quote counts and vetting keys. Papers already handled are skipped; `failed` papers are retried next run. When a paper is processed again, the documents its earlier run left in vetting are removed, unless someone has approved them. |
| triage | `triage.py` | Claude answers four questions from the title, the abstract (read from the arXiv source, whose metadata arXiv releases as CC0, rather than the publisher-copyrighted copy in ADS) and the table captions: transient? observational? new data? photometry? Only papers with four yeses go on. Without a model, keyword rules are used. |
| fetch | `arxiv.py` | Downloads the e-print from export.arxiv.org, the host arXiv sets aside for programmatic access (the main site's robots.txt disallows `/e-print`), at most one request every 15 s, the main site's crawl delay. Each source goes into its own directory. Links, absolute paths, path escapes and oversized archives are refused, and nothing in the source is executed. |
| Zenodo data | `zenodo.py`, `fetch.py` | Tables that are not in the arXiv source: tabular files from Zenodo records ADS links to the paper, through Zenodo's allowed `/records` paths, 10 s apart (Zenodo's crawl delay), skipping records marked as software. Each table keeps the URL it came from for provenance. A failure here is a warning, never a lost paper. |
| tables | `latex.py`, `datafiles.py` | Inlines `\input` files, expands simple macros, and parses `deluxetable`/`tabular` into tables `T1, T2, ...`. AAS byte-by-byte (MRT) files and CSVs with a header row become `M1, M2, ...`; MRT notes become part of the citable text. |
| plan | `extract.py`, `skills/otter-extract/SKILL.md` | Claude describes *how* to read each table: which column holds the date, band, value, error and units, and which object. It also answers the correction questions (`corr_av`, `corr_host`, ...), the coordinates, redshift, classification and discovery date, each with a verbatim quote. It never types numbers: code copies them from the tables. Without a model, `heuristic.py` plans tables from header keywords. |
| quote check | `verify.py` | Every quote must appear in the paper text. A claim whose quote is not found is reset to unknown, and the model's line reference is replaced with the real `file:line`. |
| build | `build.py`, `resolve.py`, `filters.py`, `svo.py` | Builds one OTTER document per object, with provenance on every entry, and validates it against `OtterSchema`. Names are resolved in OTTER first (so the vetter knows a merge is coming), then in TNS, by TNS name or survey name. Band names are matched to otterbot's and OTTER's filter tables; a band neither knows (e.g. HST F160W) gets its pivot wavelength from the [SVO Filter Profile Service](https://svo2.cab.inta-csic.es/theory/fps/), one listing per telescope per run, with the instrument taken from the table or the paper text when a name is shared (HST F160W is on WFC3 and NICMOS). The vetter is told which SVO filter was used. |
| upload | `upload.py` | `Otter.upload(doc, collection="vetting")` as the vetting user. Also removes otterbot's own superseded, unapproved vetting documents. Refuses to run as root. |

Statuses in the ledger: `candidate`, `rejected_triage`, `no_machine_data`,
`extracted`, `needs_human` (no valid document, or no photometry rows, could be built; nothing is uploaded), `uploaded`, and
`failed`. Warnings for the vetter (unverified quotes, unresolved names, rows
skipped) are kept on the ledger entry.

Papers requested on the OTTER website add three statuses, which otter-web
writes: `requested` (waiting for an admin), `request_declined` and
`request_approved`. The weekly `run` still processes such a paper if discovery
finds it.

## Install

```bash
pip install "astro-otter @ git+https://github.com/astro-otter/otter@dev"
pip install -e ".[dev]"
```

## Configuration

All settings come from environment variables (`otterbot/config.py`):

| variable | default | purpose |
|---|---|---|
| `ADS_DEV_KEY` | (required) | NASA ADS API token |
| `ANTHROPIC_API_KEY` | | Claude API key; not needed with `--no-model` |
| `ANTHROPIC_WORKSPACE_ID` | | workspace to bill (`wrkspc_...`); required when the API key is not scoped to a workspace |
| `TNS_BOT_ID`, `TNS_BOT_NAME`, `TNS_API_KEY` | | TNS bot credentials for name resolution; without them only OTTER is searched |
| `OTTER_URL` | `https://otter.idies.jhu.edu/api` | OTTER database (in the cluster: the otterdb service) |
| `OTTER_USERNAME` | `user-guest` | set to the vetting user for uploads |
| `OTTER_PASSWORD` | | password for `OTTER_USERNAME`; required to upload |
| `OTTERBOT_LEDGER_COLLECTION` | `otterbot_ledger` | ledger collection; the vetting user needs read/write on it |
| `OTTERBOT_WORK_DIR` | `work` | downloaded sources and output documents |
| `OTTERBOT_LOOKBACK_DAYS` | `8` | how far back `run` looks when `--since` is not given |
| `OTTERBOT_EXTRACT_MODEL` / `OTTERBOT_EXTRACT_EFFORT` | `claude-opus-5-5` / `high` | model and effort for extraction plans |
| `OTTERBOT_TRIAGE_MODEL` / `OTTERBOT_TRIAGE_EFFORT` | `claude-opus-5-5` / `low` | model and effort for triage |
| `OTTERBOT_CONTACT_EMAIL` | | contact address added to the User-Agent (`mailto:`), so sites can reach the operator instead of blocking |
| `OTTERBOT_MAX_RUN_TOKENS` | `5000000` | a run stops calling Claude once triage and extraction together have used this many tokens |

## Usage

Process newly refereed papers:

```bash
python -m otterbot run                       # last OTTERBOT_LOOKBACK_DAYS days
python -m otterbot run --since 2026-01-01    # backfill, or catch up after a missed week
```

Options:

- `--no-upload` writes documents to `work/out/<arXiv id>/` and keeps the ledger
  in `work/ledger.json`, with no database writes. Use it for trying things out.
- `--no-model` uses keyword triage and the heuristic planner, with no Claude
  calls.
- `--limit N` processes at most N papers.
- `--until YYYY-MM-DD` ends the discovery window.

`run` prints the ledger summary and token usage at the end. It can be repeated
at any time: papers already in the ledger are skipped.

Process the paper requests an admin approved on the OTTER website:

```bash
python -m otterbot requests
```

It takes the same options as `run` except `--since` and `--until`, and exits
without connecting to Claude when no request is waiting. Each request runs
once: one that fails (an error, or the token budget running out) stays
`failed`, since running it again would fail the same way. It is meant to run every 4 hours, except on the weekly
`run`'s day.

Evaluate against the hand-curated papers in `eval/`:

```bash
python -m otterbot eval --out runs/opus              # Claude triage and extraction
python -m otterbot eval --out runs/heuristic --no-model
python -m otterbot.evaluation.score --pred runs/opus --json runs/opus/report.json
```

`eval` runs extraction on every positive case, whatever triage says, so the two
steps are scored separately. It resolves names with TNS only; `--resolve-otter`
would copy the gold coordinates out of OTTER. `--case ID` (repeatable) limits it
to some cases. Each case directory also gets `extra/plan.json` and
`extra/warnings.json`, which show what Claude planned and what a vetter would be
told.

## Deployment

otterbot runs on SciServer as a Kubernetes CronJob from the Helm chart in
[otter-docker](https://github.com/astro-otter/otter-docker)
(`templates/cronjobs/cronjob-otterbot.yaml`), not inside the web or database
containers.

1. Build and push the image:

   ```bash
   docker build -t noahfranz13/otterbot:v0.1.0 .
   docker push noahfranz13/otterbot:v0.1.0
   ```

   The image installs `otter` from its `dev` branch (`--build-arg OTTER_REF=...`
   to change it). Its entry point is `python -m otterbot`, and its default
   command is `run`.
2. Nothing to create in ArangoDB: the `otterbot_ledger` collection is created
   on the first run. The vetting user needs read/write on the `otter` database,
   which otterdb's `init-db.js` grants.
3. In the chart's `values.yaml`, set `secret.anthropic_api_key` and the
   `secret.tns_*` keys (and `otterbot.anthropicWorkspaceId` if the API key is
   not scoped to a workspace), then set `otterbot.enabled: true`. `otterbot.schedule`
   sets the cadence (cron syntax; default `"0 6 * * 1"`, Mondays at 06:00), and
   `otterbot.env` passes any setting from the table above.
4. `helm upgrade`. To start a run by hand:

   ```bash
   kubectl create job --from=cronjob/otterbot otterbot-manual
   kubectl logs -f job/otterbot-manual
   ```

The job connects to otterdb as the vetting user and needs outbound access to
api.adsabs.harvard.edu, export.arxiv.org, zenodo.org, www.wis-tns.org,
svo2.cab.inta-csic.es and api.anthropic.com. Only one run happens at a time (`concurrencyPolicy: Forbid`).

## Development

```bash
pytest
ruff check otterbot tests && ruff format otterbot tests
```

The tests need no network or API keys: Claude, ADS, TNS and the database are
replaced with fakes.

## Limitations

- Data in the arXiv source and Zenodo tables are read. Tables only on VizieR,
  at the journal (AAS machine-readable tables, MNRAS and A&A supplementary
  data), or only in a figure are not extracted yet. Fetching AAS tables waits
  on permission from IOP Publishing; the code is on the `aas-journal-tables`
  branch.
- Headerless data files (often the numbers behind a figure) are skipped,
  because nothing says what their columns are.
- A paper that changes on arXiv after it has been processed is not reprocessed.
