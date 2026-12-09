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
  machine-readable files shipped with the paper (AAS byte-by-byte or CSV); their
  column labels carry units and descriptions, and their `notes` are part of the
  text you can quote. When a LaTeX table (`T#`) shows only a sample of a
  machine-readable one ("published in its entirety in machine-readable form"),
  use the `M` table and set `use: false` on the `T` table. Use exactly one
  table for any given set of measurements.

## How to describe a table

- `date_column` and `date_format`: prefer an absolute date column (MJD, JD, UT
  date) over a phase column. Use `ymd_text` for dates like "2019 May 24.5",
  `mjd_offset` / `jd_offset` when the header subtracts a constant ("MJD − 58000";
  `date_offset_mjd` is then 58000, or the JD constant minus 2400000.5), and
  `phase` only when no absolute date exists. For `phase`, `date_offset_mjd` is the
  MJD of the reference epoch and `date_offset_evidence` must quote the sentence
  that defines it (e.g. "phases are relative to the discovery on MJD 58600.1").
  If the reference epoch is not stated, do not use the table.
- `measurements`: one entry per value column. A wide table (one column per band)
  gets one entry per band with `filter` set; a long table (a band column and a
  value column) gets one entry with `filter_column` set. Radio tables give the
  frequency through `frequency_column` or `frequency_ghz`. X-ray tables give
  `energy_band_kev`.
- `unit`: an astropy unit string (`mJy`, `uJy`, `erg / (s cm2)`, `ct / s`) or
  `mag`. If the header carries a power of ten ("Flux (10^-14 erg s^-1 cm^-2)"),
  set `unit_scale` (1e-14).
- `mag_system`: `AB` or `Vega` only if the paper says so; otherwise null.
- `error_column`: the uncertainty column if errors are not inside the value cell.
- Objects: `object_name` when the whole table is one object, `object_column` when
  a column names the object, `objects_from_group_rows` when full-width rows
  (shown as `[group: ...]`) name the object of the rows below.
- `telescope` / `instrument` (or their columns) when the table or text says.
- `upper_limit_sigma`: the significance of upper limits if stated (e.g. 3).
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
paper, RA/Dec (as written), redshift, classification (e.g. `TDE`, `SN Ia`,
`SN IIb`, `GRB`) and discovery date (ISO). Each stated value needs a verbatim
`quote` and `location` like the flags; leave a value null if the paper does not
give it.

## Output

Return only the JSON object matching the schema: `objects`, `tables` (one entry
for every table id shown, used or not) and `notes` (anything a human vetter
should check, e.g. "Table 3 mixes AB and Vega magnitudes").
