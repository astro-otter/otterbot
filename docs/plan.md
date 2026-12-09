# OTTER auto-ingestion pipeline ("otterbot")

## Context
Getting published transient photometry into OTTER is blocked on people: someone has to find each paper, download its tables, and reformat them for upload. Part of that is reading the paper text to set flags such as host-subtracted, extinction-corrected, the magnitude system and the time reference. The goal is a weekly pipeline that:
1. Finds new observational transient papers that present new data.
2. Converts their data to OTTER JSON, recording where every value came from.
3. Uploads the result to the `vetting` collection for a person to approve.

`otterbot/` already exists and is empty, so that is where the code goes.

## Verdict on the proposed process
The three-stage shape is right. Six changes are needed.

1. **Valency is good for discovery only.**
   - It returns arXiv metadata and abstracts.
   - It does not return full text or tables.
   - Its `doi` and `journal_ref` fields are often empty, so it cannot tell whether a paper is refereed.
   - **Add NASA ADS** for three things:
     - Refereed status (`property:refereed`).
     - The canonical bibcode. OTTER `reference` values are bibcodes; see `util.bibcode_to_hrn`.
     - Data links (`esources`, `data`: VizieR/CDS, Zenodo).
2. **Getting the data is the hard part, so try sources in order of reliability.**
   1. CDS/VizieR tables and AAS machine-readable tables. These have typed columns and units.
   2. The arXiv LaTeX source tarball, parsing the `deluxetable`/`tabular` environments. This is far better than working from the PDF.
   3. Zenodo or GitHub data links mentioned in the paper.
   4. PDF table extraction, only as a last resort.

   Papers whose data appear only in figures or are "available on request" get the status `no_machine_data` and are not processed further.
3. **Running weekly needs a state ledger.** Preprints usually appear months before they are refereed, so OTTER's "published only" rule needs a queue:
   - Status flow: `candidate` → `awaiting_refereed` → `ready` → `extracted` → `uploaded` → `approved` or `rejected`.
   - Each run re-checks ADS for papers still waiting.
   - Each run re-checks arXiv versions, because the tables in a v2 can differ from v1.
   - A bibcode that has already been processed is never processed again.
4. **The schema has no per-value provenance.** `computed` exists only on coordinate, distance and date_reference.
   - **Decision: add an optional `provenance` field to the schema.**
   - Attach it to each reference-bearing entry, not to the top level:
     - `PhotometrySchema`, `CoordinateSchema`, `DistanceSchema`.
     - The classification value, `DateSchema`, and name aliases.
   - Attaching it per entry means provenance moves with its entry when `Transient.__add__` merges documents. A top-level list keyed by JSON path would break when merging reindexes entries.
   - Each `provenance` is a list of `{field, status: direct|derived|inferred, source, quote, location, method, extractor}`, where:
     - `field` is the field it describes, such as `corr_host` or `date`.
     - `source` is e.g. `"arXiv tex: Table 2, col 4"`.
     - `quote` is the exact sentence from the paper.
     - `location` is the section and line.
     - `method` is the conversion or code applied.
     - `extractor` records the model name and pipeline version.
   - `provenance` is optional for every entry.
     - Pipeline-extracted data must always have it.
     - Hand-curated data may have it. Curators can fill it in through the `from_csvs` provenance columns, or later in the vetting UI.
     - Its `extractor` is then `"human:<curator>"`.
   - Pydantic's default is `extra="ignore"`, so the field must be declared in `otter/src/otter/schema.py`.
   - Code to update:
     - `_merge_photometry`/`_merge_arbitrary` must keep it.
     - The schema docs (`otter_schema/zmain*.tex`) and `otter/docs` must describe it.
   - **A script checks every quote against the paper's source text**, after normalizing whitespace and LaTeX. Any item whose quote doesn't match gets `NEEDS_HUMAN`. This is the main protection against citations the model made up.
5. **Extraction is mostly scripts, with the agent only where needed.**
   - Scripts do the table parsing, column mapping into the `Otter.from_csvs` CSV format, unit conversion, and validation with `OtterSchema`.
   - The agent does two jobs:
     - Map ambiguous columns.
     - Answer a fixed list of questions from the text, each with a quote or an explicit "not stated":
       - Is the photometry host-subtracted? Is it MW-extinction corrected? Host-extinction corrected? K-corrected?
       - AB or Vega magnitudes?
       - What time system and reference epoch? (Values like "days since discovery" become derived MJDs.)
       - For each row: telescope and instrument, upper-limit sigma, and whether the data are new or compiled from earlier papers.
     - Compiled rows are dropped or tagged with their original bibcode.
6. **Holes in the existing code that this pipeline depends on.**
   - `Otter.from_csvs` (`otter/src/otter/io/otter.py:929`) does not read `corr_*`/`val_*` columns. Extend it so the flags from step 5 actually reach the JSON.
   - `Transient._merge_photometry` (`otter/src/otter/io/transient.py:~1583`) appears to fill `refs` with photometry dicts instead of their reference strings, so photometry with a repeated reference may get appended twice when a document is approved. Confirm this with a test and fix it before automated volume arrives.
   - `upload_private(collection="vetting")` (`otter.py:733`) does not merge, by design. Merging happens in `otter-web` `vetting.approve()`, which is fine. The vetting UI should also show the `provenance` entries and the pipeline confidence.

## Proposed architecture (`otterbot/`)
```
otterbot/
  pyproject.toml            # depends on astro-otter
  otterbot/
    ledger.py               # state machine in ArangoDB collection `otterbot_ledger`, keyed by arXiv id / bibcode
    resolve.py              # TNS + OTTER cone-search identity resolution; per-object split
    triage.py               # structured LLM classifier on title+abstract+table captions
    discover.py             # Valency query → candidates; LLM triage (structured output)
    ads.py                  # refereed check, bibcode, data links
    fetch.py                # VizieR/MRT → arXiv tex → Zenodo → PDF; isolated extraction dir
    tables.py               # tex/MRT/VOTable → DataFrame; column heuristics
    extract_agent.py        # Claude call(s) with the skill below; returns mapping + flag answers + quotes
    verify_quotes.py        # verbatim-quote check against source text
    build.py                # → from_csvs CSVs → OtterSchema validate → JSON with inline `provenance`
    upload.py               # upload_private(collection="vetting") as vetting-user
    run.py                  # one weekly pass over the ledger; cadence set by cron, not by code
  skills/otter-extract/SKILL.md   # agent instructions: questions, provenance rules, output schema
  eval/                     # gold set + scorer
```
- **Deployment on SciServer: a separate Kubernetes `CronJob`, not part of the web or API container.**
  - Add `otter-docker/otter-helm-chart/templates/cronjobs/cronjob-otterbot.yaml`, built from its own `otterbot` image.
  - Values in `values.yaml`:
    - `otterbot.schedule` (default `"0 6 * * 1"`). Changing the cadence is a one-line change followed by `helm upgrade`.
    - `otterbot.enabled`.
    - `otterbot.image`.
  - The job connects to `otterdb` through the in-cluster service as `vetting-user`.
  - Secrets go in a Kubernetes Secret: the Anthropic API key, the ADS token, and the vetting-user password.
  - `concurrencyPolicy: Forbid`, so a slow run never overlaps the next one.
  - Why not inside otter-web: a batch job that runs for hours and calls LLMs would then share restarts, resources and failures with the user-facing site. A CronJob also gives job history and logs for free.
  - **Ledger:** an ArangoDB collection `otterbot_ledger` in the existing database. This avoids a new PVC, and otter-web can display pipeline status later.
  - **To verify with IDIES:** that pods are allowed outbound access to arxiv.org, the ADS API, CDS/VizieR, Zenodo and api.anthropic.com.
  - `run.py` can be run again safely at any time; `kubectl create job --from=cronjob/otterbot` runs it manually.
- **Agent:** uses the Claude API with structured outputs (recommended model `claude-opus-5-5` for extraction, a cheaper model for triage). Its only inputs are the paper text and the parsed tables; it has no shell access.

## Build order
0. **Build the evaluation set first.**
   - Choose 20–30 papers that are already curated by hand, taking ground truth from `otter-data-stage/` and the papers behind `otter/scripts/*_to_otter.py` (ridley23, goldtooth_2023, guolo24, hajela24, masterson24, …).
   - Include a mix of:
     - Radio, X-ray and UVOIR data.
     - Single-object and sample papers.
     - VizieR, tex-only and PDF-only papers.
     - Negative cases for triage: theory papers, and compilations with no new data.
   - `eval/score.py` reports per-field accuracy for:
     - Photometry values, units, filters and dates.
     - Each `corr_*` flag.
     - Upper limits.
     - Coordinate, redshift and class.
     - Whether each quote verifies.
   - Every later step is measured against this set. The point at which vetting can relax to spot-checks is set from these numbers.
1. **Ledger, discovery and triage.**
   - Set up the `otterbot_ledger` collection with these statuses: `candidate` → `rejected_triage` | `no_machine_data` | `awaiting_refereed` → `ready` → `extracted` → `needs_human` | `uploaded` → `approved`/`rejected`. Store the arXiv version on each entry.
   - `discover.py`: Valency semantic search over astro-ph.HE/SR/GA since the last run.
   - `triage.py`: classifies each paper on title, abstract, and the table captions from the TeX. It returns structured answers to (a) transient? (b) observational? (c) new data?, each with a confidence and a reason. The reasons are stored in the ledger.
   - `ads.py`: refereed status, bibcode and data links. Papers marked `awaiting_refereed` are re-checked every run, and an arXiv version change on any paper sends it back to processing.
   - A `--since YYYY-MM-DD` flag gives a backfill mode (e.g. 2020 onward).
   - Verify on the evaluation negatives and on one hand-checked month of papers, measuring triage precision and recall.
2. Fetch and table parsing for the MRT/VizieR and arXiv tex paths. Verify on the eval papers, checking that tables come out intact.
3. Extract with the agent, then verify quotes, then build. Verify by scoring against the gold set.
4. `otter` changes:
   - Add the `provenance` schema field.
   - Extend `from_csvs` for `corr_*` and provenance.
   - Fix or verify `_merge_photometry`, and make sure merges keep provenance.

   Verify with new tests in `otter/tests`.
4b. **Object identity and scope** (`resolve.py`, `build.py`):
   - Split sample tables by object; `from_csvs` already groups rows by name.
   - Resolve each object to its TNS name and aliases.
   - Cone-search OTTER (`Otter.cone_search`) and record whether the object already exists, so the vetter knows a merge is coming.
   - Extract coordinates, redshift and distance, classification, discovery date and aliases in addition to photometry, all with provenance.
   - Drop rows compiled from earlier papers, or re-tag them with their original bibcode, as the agent's answer to the "new or compiled" question indicates.
   - Verify against the evaluation set's object counts and identities.
4c. **Safety and cost:**
   - Extract tarballs into a fresh temporary directory, without following symlinks and without executing anything.
   - The extraction agent gets text and tables only, with no tools and no DB credentials.
   - `upload.py` is the only component that writes, and it uses `vetting-user` only.
   - Set per-paper token budgets and a per-run cost cap, and log usage to the ledger.
   - Separately, change the top-level `upload-json.py` so it no longer uses root.
5. Upload to vetting, and show provenance in `otter-web` vetting (each quote shown next to its value). Verify end to end with the minikube setup (`otter-docker/configure-minikube.sh`).
6. Add the Helm CronJob and otterbot image, check outbound network access on SciServer, then run the backfill.
