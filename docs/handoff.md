# otterbot handoff (2026-12-10)

Compact context from the session that built otterbot, for the session that
continues it. Read this first, then `README.md`, `docs/plan.md`,
`eval/README.md`.

## Repos (all under /home/nfranz/research/astro-otter)
- `otterbot/`: this repo, public `astro-otter/otterbot`. Work is on branch
  `pipeline`, open PR https://github.com/astro-otter/otterbot/pull/2 (all
  pushed, working tree clean except this file).
- `otter/`: the API. Provenance schema (`ProvenanceSchema`, statuses
  direct|derived|inferred), merge fixes and `from_csvs` changes are merged on
  `dev` (not yet on `main`/PyPI). The otterbot Dockerfile installs otter from
  `dev`.
- `otter-docker/`: Helm chart. Open PR https://github.com/astro-otter/otter-docker/pull/6
  (branch `otterbot-cronjob`) adds `templates/cronjobs/cronjob-otterbot.yaml`,
  values `otterbot.enabled/schedule/image/env/anthropicWorkspaceId`, and
  secrets `anthropic_api_key`, `tns_*`. The user has uncommitted changes to
  `Dockerfile` and the `otter` submodule on `main` there: never stage them.
  `otter-helm-chart/values.yaml` holds real secrets and is gitignored.

## How the user works
- Commit incrementally in logical pieces, push to the PR branch; never one big
  commit. Never stage the user's own uncommitted edits.
- Respect robots.txt: IOPscience article pages are disallowed (never read);
  Zenodo `/api` is disallowed (use `/records/...`). Ask before any new
  publisher/site access pattern.
- Uploads only to the `vetting` collection as the vetting user, never root.
- The user runs anything that calls Claude (their API key; no key here). Give
  them exact commands; rebuild from saved plans locally to test fixes without
  API calls (pattern below).

## Pipeline (python -m otterbot run | eval)
ADS discovery (refereed, `property:eprint_openaccess`, pubdate bound) → ledger
(`otterbot_ledger` ArangoDB collection, or `work/ledger.json` with
`--no-upload`) → triage (Claude strict structured output) → fetch (`fetch.py`:
arXiv source + AAS journal MRTs from content.cld.iop.org via Crossref-built
URLs + Zenodo tabular files) → tables (`latex.py`, `datafiles.py`: LaTeX
tables T#, MRT/CSV files M#) → plan (Claude; schema in prompt, validated with
jsonschema, one corrective retry; constrained decoding fails: grammar too
large) → quote verification (`verify.py`) → build (`build.py`) → schema
validation → upload.

Key decisions already made:
- Claude only plans how to read tables; code copies values (direct/derived).
- Unverified quotes reset the claim to unknown.
- Magnitude system: Claude always picks AB/Vega (`mag_system` required string)
  with basis text|table|assumed + reason; provenance line per column.
- Radio datasets: unstated corr_* flags = False (OTTER convention), provenance
  "otterbot convention".
- Phase dates: `phase_reference` offset|column|discovery; discovery dates fall
  back to TNS/OTTER; reference still needs a verified quote.
- Per-measurement `date_column`; `all_upper_limits`; log10 units `dex(...)`
  converted to linear.
- Filter wavelengths from `otter.util.FILTER_MAP_WAVE` (except W1/W2, which
  OTTER uses for UVOT; WISE keeps otterbot values). Swift W1/W2/M2/U/B/V map to
  UVOT bands using telescope or instrument.
- Position fallback: J2000 designation in a name (derived, warned).
- Env: `ANTHROPIC_API_KEY`, `ANTHROPIC_WORKSPACE_ID` (user's key is not
  workspace-scoped), `ADS_DEV_KEY`, `TNS_BOT_ID/NAME/API_KEY`, `OTTER_*`.

## Evaluation (eval/cases.yaml: 28 positives, 8 negatives; gold in eval/gold)
- `python -m otterbot eval --out runs/NAME [--case ID ...]` then
  `python -m otterbot.evaluation.score --pred runs/NAME [--case ID ...]`.
- Latest full Claude run `runs/opus-all` (before the last fixes). Rebuilt from
  its plans with current code (`runs/opus-all-rb`): the 15 papers with data in
  the arXiv source reach objects 0.99, rows 0.61; values ~0.98; triage
  precision 1.00; all quotes verified. Gold caveats are listed in
  `eval/README.md` (rounded MJDs, VAST labelled VLASS, 973 coords rounded,
  4816W host-subtracted by curator, X-ray wave_eff convention).
- Journal MRT fetch (newest, not yet run with Claude): finds full tables for
  933, 971, 974, 985L, 992L, 994L; five match gold row counts exactly. Next
  step for the user:
  `python -m otterbot eval --out runs/opus-journal --case 2022ApJ___933__176S --case 2024ApJ___971__185C --case 2024ApJ___974__241A --case 2025ApJ___985L__48Y --case 2025ApJ___992L__18S --case 2025ApJ___994L__45F`
- Rebuild-from-plans pattern (no API): copy a run dir, then for each case
  `read_paper(work/sources/<arxiv>)`, load `extra/plan.json`,
  `build_documents(tex.tables, plan, bibcode, Resolver(None, TNS()))`,
  `validate`, `write_docs`, then score.

## Open items
- Score the journal-table run; then a fresh full run.
- 2024ApJ...971..185C: pre-2016 objects not in TNS (OTTER resolution is off in
  eval to avoid gold leaks; fine in production).
- Not covered: VizieR (down), MNRAS/A&A supplementary data, figure-only data.
- Deployment: build/push image, create `otterbot_ledger` with vetting-user
  read/write, outbound 443 to api.adsabs.harvard.edu, arxiv.org,
  www.wis-tns.org, api.anthropic.com, api.crossref.org, content.cld.iop.org,
  zenodo.org (plus DNS 53); end-to-end test on minikube.
- otter-web vetting UI should display provenance quotes (follow-up).
