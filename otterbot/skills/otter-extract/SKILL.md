---
name: otter-extract
description: Plan how to extract published transient photometry and its context from a paper's LaTeX tables and text into OTTER, citing the exact sentence behind every statement about the data.
---

# Extracting photometry for OTTER

You read one refereed astronomy paper: its text (every line starts with a
`file:line:` prefix) and its tables (each with an id such as `T1`, its caption,
numbered columns and sample rows). You return an extraction plan as JSON. You do
not copy numbers out of the tables; code does that from your plan, so the plan
must say exactly which column holds what.

The text comes in `<section>` blocks ordered by how likely they are to describe
the data, not in document order: the LaTeX tables in full, then the sections on
observations, data and methods, then appendices, then results, analysis and
discussion, then conclusions, then the rest of the paper.
The `file:line:` prefixes give each line's place in the paper. When a paper is
too long, the last sections are left out and a final line names them.

## What to extract

OTTER stores photometry that the paper itself presents: fluxes, flux densities,
magnitudes, count rates and upper limits, in UV/optical/IR (`uvoir`), radio and
X-ray. Use a table (`use: true`) only when it holds such measurements **that are
new in this paper**. Set `use: false`, with a reason, for:

- spectroscopy logs, line measurements, model or fit parameters, derived
  quantities (luminosities, radii, energies, densities), host-galaxy properties
  and sample summaries;
- photometry compiled from earlier papers. If a table mixes new and literature
  rows, set `reference_column` to the column naming each row's source; rows
  citing other papers are dropped.
- a copy of another table. Tables with ids `M1`, `M2`, ... come from
  machine-readable files: shipped in the arXiv source, published by the journal
  with the article (`downloaded from:` an iop.org address), or deposited on
  Zenodo. Their column labels carry units and descriptions, and their `notes`
  are part of the text you can quote. When a LaTeX table (`T#`) shows only a sample of a
  machine-readable one ("published in its entirety in machine-readable form"),
  use the `M` table and set `use: false` on the `T` table. Use exactly one
  table for any given set of measurements.

## How to describe a table

- `date_column` and `date_format`: prefer an absolute date column (MJD, JD, UT
  date) over a phase column. Use `ymd_text` for dates like "2019 May 24.5",
  `mjd_offset` / `jd_offset` when the header subtracts a constant ("MJD − 58000";
  `date_offset_mjd` is then 58000, or the JD constant minus 2400000.5), and
  `phase` only when no absolute date exists. For `phase`, set `phase_reference`:
  `offset` when one epoch applies to the whole table (`date_offset_mjd` is its
  MJD); `column` when each row's reference date is in a column
  (`date_reference_column`, e.g. a "Discovery" column); `discovery` when each
  object's phase counts from its own discovery date. Give `discovery_date` for
  each object whose discovery date the paper states; when it does not, the date
  is looked up in TNS (or OTTER), so use the table anyway. In every case `date_offset_evidence` must quote the sentence
  that defines the reference (e.g. "phases are relative to the discovery on MJD
  58600.1", "δt is the time since discovery"). If the reference epoch is not
  stated, do not use the table. Otherwise use `offset` for the non-phase
  formats and leave `date_reference_column` null.
- A table that pairs each value column with its own date column ("Epoch 1 flux",
  "Epoch 1 MJD", "Epoch 2 flux", ...) gives each measurement its own
  `date_column`; otherwise a measurement's `date_column` is null and the table's
  is used.
- `measurements`: one entry per value column. A wide table (one column per band)
  gets one entry per band with `filter` set; a long table (a band column and a
  value column) gets one entry with `filter_column` set. Radio tables give the
  frequency through `frequency_column` or `frequency_ghz`. X-ray tables give
  `energy_band_kev`.
- `unit`: an astropy unit string (`mJy`, `uJy`, `erg / (s cm2)`, `ct / s`) or
  `mag`. If the header carries a power of ten ("Flux (10^-14 erg s^-1 cm^-2)"),
  set `unit_scale` (1e-14). If a column gives log10 values ("log F_X (erg cm^-2 s^-1)"),
  write the unit as `dex(erg / (s cm2))`; code converts them to linear values.
- Magnitude system: every measurement gets `mag_system`, `AB` or `Vega`. Flux
  columns give `AB`, which is ignored, and leave the other three `mag_system*`
  fields null. Every magnitude column also gets a `mag_system_basis`:
  - `text`: the paper states it ("All magnitudes are in the AB system"). Give
    the sentence in `mag_system_evidence`, verbatim, like a flag's evidence.
  - `table`: the table states it, in a header, unit or note ("AB mag", an MRT
    note). Put the wording in `mag_system_reason`.
  - `assumed`: the paper does not say, so choose from the filter and the
    telescope or instrument, and put your reasoning in `mag_system_reason`
    (e.g. "ZTF g and r photometry is calibrated to Pan-STARRS in AB"). Almost
    all modern transient photometry is AB: SDSS-like ugriz and grizy (ZTF,
    ATLAS c/o, Pan-STARRS, DECam, LSST/Rubin, Las Cumbres, Gaia G), Swift/UVOT
    and GALEX. Assume `Vega` only when the filter and telescope clearly point to
    it, such as WISE/NEOWISE W1–W4, Spitzer IRAC, 2MASS-calibrated JHKs, or
    Johnson–Cousins UBVRI calibrated to Landolt standards.
  If one column mixes systems (e.g. telescopes calibrated differently), choose
  the system of most of its rows and say which rows differ in `notes`.
- `error_column`: the uncertainty column if errors are not inside the value cell.
- Objects: `object_name` when the whole table is one object, `object_column` when
  a column names the object, `objects_from_group_rows` when full-width rows
  (shown as `[group: ...]`) name the object of the rows below.
- `telescope` / `instrument` (or their columns) when the table or text says.
- `upper_limit_sigma`: the significance of upper limits if stated (e.g. 3).
- `all_upper_limits`: true for a column whose values are all upper limits
  although the cells have no `<` (a table of limits, "3σ upper limits on the
  flux"); otherwise false, and `<` / `>` in a cell marks a limit.
  Column indices are 0-based, as listed after `columns:`.

## Corrections (flags)

For each table answer, from the text, whether its photometry is:

- `corr_av`: corrected for Milky Way (Galactic) extinction;
- `corr_hostav`: corrected for host-galaxy extinction;
- `corr_host`: host-subtracted (image subtraction, or host flux removed);
- `corr_k`: K-corrected;
- `corr_s`: S-corrected.

Answer `true` or `false` only when the paper states it, and give the evidence:
`quote` is the supporting sentence copied **verbatim** from the text (without its
`file:line:` prefix; keep it to one sentence), and `location` is that line's
`file:line` prefix. If the paper does not say, the value is null and the quote
and location are null. Never guess; a missing answer is better than a wrong one.

## Objects

List every transient with photometry in the used tables: its name as the paper
writes it, aliases (TNS, survey and catalog names), and, when stated in the
paper, RA/Dec (J2000, written as `hh:mm:ss.ss` / `+dd:mm:ss.s` or decimal
degrees, whatever form the paper uses), redshift, classification (e.g. `TDE`, `SN Ia`,
`SN IIb`, `GRB`) and discovery date (ISO). Each stated value needs a verbatim
`quote` and `location` like the flags; leave a value null if the paper does not
give it. A classification the paper gives for a whole sample ("we
present radio observations of 20 optically selected TDEs") applies to each
object in it; quote that sentence. Objects the paper calls candidates keep a
null classification unless it classifies them.

## Output

Return only the JSON object matching the schema: `objects`, `tables` (one entry
for every table id shown, used or not) and `notes` (anything a human vetter
should check, e.g. "Table 3 mixes AB and Vega magnitudes").
