# Evaluation set

Measures how well otterbot finds papers (triage) and extracts their data, against
data curated into OTTER by hand. Every pipeline change is scored against this set,
and these numbers decide when human vetting can relax to spot checks.

## Contents

- `cases.yaml`: the cases.
  - **28 positives**: refereed papers published 2019–2025 with hand-curated OTTER
    photometry. They cover radio, X-ray, UV/optical/IR and multi-wavelength data,
    single objects, and samples of 6–44 objects.
  - **8 negatives**: theory, review, methods, archival reanalysis, spectra-only,
    software, and non-transient papers.
  - Each case has four triage labels: `transient`, `observational`, `new_data`
    and `photometry`.
  - The negatives' labels were assigned from their abstracts. They are marked
    `reviewed: false` until a person confirms them.
- `gold/<case id>/<object>.json`: a frozen snapshot of the OTTER content that
  cites each positive's bibcode. Each file is `{"identity": ..., "otter": ...}`.
  The identity holds the object's default name, aliases and default coordinate;
  the scorer uses it to match predicted objects to gold.

## Commands

Refreeze gold. Do this only on purpose, because it changes the baseline:

```bash
python -m otterbot.evaluation.gold --force
```

Score a run. Predictions are OTTER JSON documents in `<run>/<case id>/*.json`.
Two files are optional: `<run>/triage.json` with triage labels per case, and
`<run>/<case id>/quote_checks.json` with quote verification results.

```bash
python -m otterbot.evaluation.score --pred <run> --json report.json
```

## What is scored

- **Objects:** matched by position (within 3″) or by normalized name or alias.
- **Photometry rows:** matched within the same object and observation type, on a
  filter with the same effective wavelength (within 5%; 25% for X-ray), at the
  closest date within 0.5 days.
  - Reported:
    - Row recall against gold.
    - "Extra" rows. Gold can be incomplete, so these are reported but not
      counted against the run.
    - Value and error accuracy. Values are converted to uJy or erg/s/cm² first;
      magnitudes must agree within 0.02 mag.
    - Whether dates are exact (within 0.01 d).
    - Magnitude system (AB vs Vega).
    - Upper limits.
  - Rows in different magnitude systems are counted as incomparable rather than
    wrong.
- **Correction flags** (`corr_*`): scored only where gold says True or False.
  An unknown prediction counts as an abstention, so each flag has both a
  coverage and an accuracy.
- **Metadata:** coordinate (within 1″), redshift (within 5e-4), classification
  root, and discovery date (within 1 day).
- **Provenance:** the share of entries that have provenance; whether inferred
  items quote the paper and derived items give a method; and the share of quotes
  verified, when `quote_checks.json` is present.
- **Triage:** precision and recall for each label, and for "in scope" (all four
  labels true).

## Known gold caveats

- OTTER may hold only part of a paper's data, so treat recall as a lower bound on
  quality and look at the extra rows by hand.
- Three photometry datasets for `2019MNRAS.490.2799D` have no `raw_units` in
  OTTER. Their values are compared as-is.
- Correction flags in gold are often `None` (unknown). The number of scored
  flags is small, especially `corr_k` and `corr_s`.
- `2024ApJ.974..241A`: gold labels the VAST limits (ASKAP, about 888 MHz) as
  VLASS at 3 GHz, so about 50 correct predictions at 887.5 MHz go unmatched.
- `2020ApJ.903..116A`: gold rounds MJDs to whole days (57152 for "2015 May
  10.53"), so dates within the 0.5 d match window score as not exact.
- `2024ApJ.973..104D`: gold coordinates come from a table column rounded to
  0.01° (about 36″), so positions taken from the J2000 designations (about 0.1″)
  are 9–17″ away and score as wrong.
- `2019MNRAS.488.4816W`: the paper's UVOT table is "host unsubtracted"; gold
  stores host-subtracted fluxes the curator derived, so `corr_host` disagrees.
- Gold sets every `corr_*` flag of radio photometry to False by convention. The
  extractor answers only what a paper states, so radio flags lower its coverage
  without being wrong.

## Producing a run

```bash
python -m otterbot eval --out runs/NAME              # Claude triage and extraction
python -m otterbot eval --out runs/NAME --no-model   # keyword triage, heuristic plan
python -m otterbot.evaluation.score --pred runs/NAME
```

The harness resolves object names with TNS only (set `TNS_BOT_ID`,
`TNS_BOT_NAME`, `TNS_API_KEY`). `--resolve-otter` also looks names up in OTTER,
which copies the gold coordinates into the prediction, so coordinate scores from
such a run mean nothing. Each case also gets `extra/plan.json` and
`extra/warnings.json`, which show what a vetter would see.

## Baselines

| run | date | object recall | row recall (overall / mean per case) | value acc. | triage in-scope P / R |
|---|---|---|---|---|---|
| heuristic, no model | 2026-12-09 | 0.151 | 0.021 / 0.143 | 0.992 | 1.00 / 0.50 |

The heuristic is the floor the Claude extractor has to beat. It builds rows for 7
of the 28 papers. Where it does build rows they are accurate: value accuracy is
0.99, dates match to within 0.01 d for 94% of rows, and upper-limit accuracy is
0.99. It leaves correction flags, redshift, classification and discovery date
unknown, because those come only from text that has been read. Overall row
recall is dominated by `2021ApJ...908....4V`, which has 24,413 gold rows that
are not in the arXiv source as tables, and by other papers whose data are only
in VizieR or at the journal.

## Cases whose gold data otterbot cannot reach

otterbot reads the arXiv source and Zenodo tables, so these cases measure data
availability, not extraction quality. In the first full Claude run, the plan
correctly found no usable table, or only a sample of one:

- no photometry tables in the paper: `2022ApJ.930L...4W`, `2024ApJ.964L..22H`,
  `2024ApJ.977..258N`, `2025ApJ.985..175S` (X-ray only as luminosities),
  `2025MNRAS.540..871C`
- data in headerless files or elsewhere: `2021ApJ...908....4V` (24,413 gold
  rows), `2019MNRAS.490.2799D`, `2021MNRAS.500.1673H`
- a single epoch dated only by rest-frame phase: `2020MNRAS.497.1925G`
- partly: `2024ApJ.966..160G` (Swift data not in the tables)
- online-only AAS machine-readable tables: `2022ApJ.933..176S`,
  `2025ApJ.985L..48Y`, `2025ApJ.992L..18S`. Fetching them waits on permission
  from IOP Publishing (branch `aas-journal-tables`).

Report recall on the remaining cases separately; the overall row recall is
dominated by `2021ApJ...908....4V`.
