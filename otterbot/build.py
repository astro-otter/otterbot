"""
Apply an extraction plan to a paper's tables and produce OTTER documents.

Every value is copied from a table cell ("direct") or computed from one by a stated
method ("derived"). Statements about the data (corrections, magnitude system,
reference epoch) come from the plan with a verified quote ("inferred") or are left
unknown. Anything the builder had to assume is recorded in the document's
provenance and in the report's needs_human list.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

import astropy.units as u
from astropy.coordinates import SkyCoord

from . import svo
from .config import VERSION
from .filters import band_wavelength_nm, normalize_band, radio_filter_key
from .latex import Table
from .plan import FLAG_KEYS
from .values import is_missing, parse_date, parse_measurement

EXTRACTOR = f"otterbot {VERSION}"
# a source cell naming this paper: "This work", "ATLAS (this work)",
# "re-reduced in this work", or a bare "TW" / "new"
_THIS_WORK = re.compile(
    r"\bthis (work|paper|study)\b|\bpresent (work|paper|study)\b|^\s*(tw|new)\s*$",
    re.I,
)
# conventional magnitude systems, used only when a paper does not say
_DEFAULT_SYSTEM = {
    **dict.fromkeys(["U", "B", "V", "R", "I", "J", "H", "K", "Ks", "Y"], "Vega"),
    **dict.fromkeys(["u", "g", "r", "i", "z", "y", "c", "o", "w", "G", "L"], "AB"),
    **dict.fromkeys(["UVW2", "UVM2", "UVW1", "U_UVOT", "B_UVOT", "V_UVOT"], "AB"),
    **dict.fromkeys(["FUV", "NUV", "TESS"], "AB"),
    **dict.fromkeys(["W1", "W2", "W3", "W4", "CH1", "CH2"], "Vega"),
}


@dataclass
class Row:
    obj: str
    obs_type: str
    filter_key: str
    filter_alias: dict
    mjd: float
    raw: float
    raw_err: float
    raw_units: str
    upperlimit: bool
    telescope: str | None
    instrument: str | None
    table_id: str
    extra_errors: bool = False
    year_carried: bool = False
    reference_source: str | None = None


@dataclass
class BuildReport:
    rows_built: int = 0
    rows_skipped: dict = field(default_factory=lambda: defaultdict(int))
    needs_human: list = field(default_factory=list)
    notes: set = field(default_factory=set)  # for the vetter, not problems
    tables_used: list = field(default_factory=list)


def _cell(row: list[str], j: int | None) -> str:
    if j is None or j < 0 or j >= len(row):
        return ""
    return row[j].strip()


def _carry(rows: list[list[str]], cols: list[int | None]) -> list[list[str]]:
    """Fill empty cells from the row above in identifier columns (dates, names...)"""
    out, last = [], {}
    for r in rows:
        r = list(r)
        for j in cols:
            if j is None or j >= len(r):
                continue
            if r[j].strip():
                last[j] = r[j]
            elif j in last:
                r[j] = last[j]
        out.append(r)
    return out


_LOG_UNIT = re.compile(r"^\s*(dex|log)\s*\((.*)\)\s*$", re.I)


def _linear(m, spec: dict):
    """Values given as log10 (unit 'dex(erg / (s cm2))'): (linear spec, value, err)"""
    lm = _LOG_UNIT.match(spec.get("unit") or "")
    if not lm:
        return spec, m.value, m.err
    value = 10.0**m.value
    eu = m.err_upper if m.err_upper is not None else m.err
    el = m.err_lower if m.err_lower is not None else m.err
    err = None
    if eu is not None and el is not None:
        err = (10.0 ** (m.value + eu) - 10.0 ** (m.value - el)) / 2
    return {**spec, "unit": lm.group(2)}, value, err


def _unit(spec: dict) -> tuple[str, float, str | None]:
    """(raw_units string, multiplicative scale, magnitude system)"""
    unit = (spec.get("unit") or "").strip()
    scale = spec.get("unit_scale") or 1.0
    if is_magnitude(spec):
        return "mag", 1.0, mag_system(spec)[0]
    return str(u.Unit(unit)), scale, None


_MAG_UNITS = ("mag", "mag(ab)", "ab", "abmag", "vega", "mag(vega)", "")


def is_magnitude(spec: dict) -> bool:
    return (spec.get("unit") or "").strip().lower() in _MAG_UNITS


def mag_system(spec: dict) -> tuple[str | None, str | None, str | None]:
    """(system, basis, reason) for a magnitude column, before any band default"""
    unit = (spec.get("unit") or "").strip().lower()
    if unit in ("mag(ab)", "ab", "abmag"):
        return "AB", "table", f"unit given as {spec['unit']!r}"
    if unit in ("vega", "mag(vega)"):
        return "Vega", "table", f"unit given as {spec['unit']!r}"
    system = spec.get("mag_system")
    if system is None:
        return None, None, None
    return (
        system,
        spec.get("mag_system_basis") or "assumed",
        spec.get("mag_system_reason"),
    )


def _filter_for(
    spec: dict,
    row: list[str],
    instrument: str | None,
    telescope: str | None = None,
    context: str = "",
    notes: set | None = None,
):
    """
    (filter_key, filter_alias dict) or (None, reason). A band neither otterbot
    nor OTTER knows is looked up in the SVO Filter Profile Service under the
    telescope, using the instrument and the paper text (context) to choose
    between instruments; notes collects what the vetter should check.
    """
    if spec["obs_type"] == "radio":
        f = spec.get("frequency_ghz")
        if spec.get("frequency_column") is not None:
            m = parse_measurement(_cell(row, spec["frequency_column"]))
            f = m.value if m else None
        if not f:
            return None, "no frequency"
        key = radio_filter_key(f)
        try:
            from otter.util import freq_to_band

            name = freq_to_band(f * u.GHz)
        except Exception:
            name = key
        return key, {
            "filter_key": key,
            "filter_name": name,
            "freq_eff": float(f),
            "freq_units": "GHz",
        }
    if spec["obs_type"] == "xray":
        band = spec.get("energy_band_kev")
        if not band or len(band) != 2:
            return None, "no X-ray energy band"
        lo, hi = sorted(band)
        key = f"{lo} - {hi}"
        wmin = (hi * u.keV).to(u.nm, equivalencies=u.spectral()).value
        wmax = (lo * u.keV).to(u.nm, equivalencies=u.spectral()).value
        weff = (((lo + hi) / 2) * u.keV).to(u.nm, equivalencies=u.spectral()).value
        return key, {
            "filter_key": key,
            "filter_name": key,
            "wave_eff": weff,
            "wave_min": wmin,
            "wave_max": wmax,
            "wave_units": "nm",
        }
    name = spec.get("filter")
    if spec.get("filter_column") is not None:
        name = _cell(row, spec["filter_column"])
    tel_hint = telescope
    if name and "/" in name:
        # "Swift/UVW1", "LCO/g": the telescope then the band
        tel, name = (x.strip() for x in name.rsplit("/", 1))
        instrument = " ".join(x for x in (instrument, tel) if x)
        tel_hint = tel.split("/")[0]
    band = normalize_band(name, instrument) if name else None
    if band is None and name and re.fullmatch(r"[A-Za-z0-9_.-]+", name) and tel_hint:
        found = svo.lookup(name, tel_hint, f"{instrument or ''}\n{context}")
        if isinstance(found, str):
            return None, found
        wave, how = found
        if notes is not None:
            notes.add(f"band {name} ({tel_hint}): {how}, {wave:.1f} nm")
        return name, {
            "filter_key": name,
            "filter_name": name,
            "wave_eff": wave,
            "wave_units": "nm",
        }
    if band is None:
        return None, f"unknown band {name!r}"
    return band, {
        "filter_key": band,
        "filter_name": band,
        "wave_eff": band_wavelength_nm(band, instrument),
        "wave_units": "nm",
    }


def _reference_mjd(cell: str) -> float | None:
    """A reference date written as MJD, ISO, or '2019 May 24'"""
    for fmt in ("iso", "ymd_text", "mjd"):
        mjd = parse_date(cell, fmt)
        if mjd is not None and 30000 < mjd < 80000:
            return mjd
    return None


class _Dates:
    """MJDs for the date cells of one table, carrying a missing year forward"""

    def __init__(self, tp: dict, discovery_mjd):
        self.tp = tp
        self.discovery_mjd = discovery_mjd or (lambda obj: (None, None))
        self.reference_source = None
        self.last_year = {}
        self.year_carried = False

    def __call__(self, row: list[str], column: int, obj: str):
        tp, fmt = self.tp, self.tp["date_format"]
        cell = _cell(row, column)
        offset = tp.get("date_offset_mjd")
        if fmt == "phase":
            ref = tp.get("phase_reference") or "offset"
            if ref == "column":
                offset = _reference_mjd(_cell(row, tp.get("date_reference_column")))
            elif ref == "discovery":
                offset, self.reference_source = self.discovery_mjd(obj)
            if offset is None:
                return None, "no reference epoch"
        year = re.search(r"\b(1[89]|20)\d\d\b", cell)
        if year:
            self.last_year[column] = int(year.group(0))
        # tables often give the year only on the first date of a run of dates
        default = None
        if fmt == "ymd_text" and not year and self.last_year.get(column):
            default = self.last_year[column]
        mjd = parse_date(cell, fmt, offset, default_year=default)
        if mjd is None:
            return None, "unparsed date"
        self.year_carried |= default is not None
        return mjd, None


def table_rows(
    t: Table,
    tp: dict,
    report: BuildReport,
    default_obj: str | None,
    discovery_mjd=None,
    context: str = "",
):
    """Yield Row objects for one table plan; context is the paper text"""
    id_cols = (
        [
            tp.get("date_column"),
            tp.get("date_reference_column"),
            tp.get("object_column"),
            tp.get("telescope_column"),
            tp.get("instrument_column"),
        ]
        + [m.get("frequency_column") for m in tp["measurements"]]
        + [m.get("filter_column") for m in tp["measurements"]]
    )
    rows = _carry(t.rows, id_cols)
    dates = _Dates(tp, discovery_mjd)
    for i, row in enumerate(rows):
        ref = _cell(row, tp.get("reference_column"))
        if ref and not _THIS_WORK.search(ref):
            report.rows_skipped["literature row"] += len(tp["measurements"])
            continue
        obj = (
            _cell(row, tp.get("object_column"))
            or (t.groups[i] if tp.get("objects_from_group_rows") else None)
            or tp.get("object_name")
            or default_obj
        )
        if not obj:
            report.rows_skipped["no object"] += len(tp["measurements"])
            continue
        tel = _cell(row, tp.get("telescope_column")) or tp.get("telescope")
        inst = _cell(row, tp.get("instrument_column")) or tp.get("instrument")
        for spec in tp["measurements"]:
            cell = _cell(row, spec["value_column"])
            m = parse_measurement(cell)
            if m is None or m.value is None:
                if m is None and not is_missing(cell):  # else: not observed
                    report.rows_skipped["unparsed value"] += 1
                continue
            date_col = spec.get("date_column")
            mjd, why = dates(
                row, tp["date_column"] if date_col is None else date_col, obj
            )
            if mjd is None:
                report.rows_skipped[why] += 1
                continue
            if spec.get("error_column") is not None:
                e = parse_measurement(_cell(row, spec["error_column"]))
                if e is not None and e.value is not None and m.err is None:
                    m.err = abs(e.value)
            # the telescope helps name a band: Swift "W1" is UVW1, not WISE W1
            hint = " ".join(x for x in (inst, tel) if x) or None
            key, alias = _filter_for(spec, row, hint, tel, context, report.notes)
            if key is None:
                report.rows_skipped[alias] += 1
                continue
            lin_spec, value, err = _linear(m, spec)
            raw_units, scale, system = _unit(lin_spec)
            is_mag = raw_units == "mag"
            if is_mag:
                band = normalize_band(alias["filter_name"], hint) or ""
                system = system or _DEFAULT_SYSTEM.get(band)
                raw_units = "vega" if system == "Vega" else "mag(AB)"
            # a faint magnitude limit is written '>', a flux limit '<'
            upper = (m.lowerlimit if is_mag else m.upperlimit) or bool(
                spec.get("all_upper_limits")
            )
            yield Row(
                obj=obj.strip(),
                obs_type=spec["obs_type"],
                filter_key=key,
                filter_alias=alias,
                mjd=mjd,
                raw=value * scale,
                raw_err=(err or 0.0) * scale,
                raw_units=raw_units,
                upperlimit=bool(upper or m.upperlimit),
                telescope=tel or None,
                instrument=inst or None,
                table_id=t.id,
                extra_errors=bool(m.extra_errors),
                year_carried=dates.year_carried,
                reference_source=dates.reference_source,
            )


def _evidence_prov(fieldname: str, ev: dict, source: str) -> dict:
    return {
        "field": fieldname,
        "status": "inferred",
        "source": source,
        "quote": ev.get("quote"),
        "location": ev.get("location"),
        "extractor": EXTRACTOR,
    }


def _dataset_provenance(t: Table, tp: dict, rows: list[Row]) -> list[dict]:
    where = f"Table {t.id} ({t.label or t.caption[:60]}), {t.source} line {t.line}"
    if t.url:
        where += f", downloaded from {t.url}"
    prov = [
        {
            "field": "raw",
            "status": "direct",
            "source": where,
            "location": f"{t.source}:{t.line}",
            "method": "columns "
            + ", ".join(str(m["value_column"]) for m in tp["measurements"]),
            "extractor": EXTRACTOR,
        }
    ]
    if tp["date_format"] in ("phase", "mjd_offset", "jd_offset"):
        ref = tp.get("phase_reference") or "offset"
        if tp["date_format"] != "phase" or ref == "offset":
            how = f"column {tp['date_column']} + {tp['date_offset_mjd']}"
        elif ref == "column":
            how = (
                f"column {tp['date_column']} (days) + the date in column "
                f"{tp.get('date_reference_column')} of the same row"
            )
        else:
            sources = sorted({r.reference_source for r in rows if r.reference_source})
            how = (
                f"column {tp['date_column']} (days) + the object's discovery date"
                f" (from {', '.join(sources) or 'the paper'})"
            )
        prov.append(
            {
                "field": "date",
                "status": "derived",
                "source": where,
                "method": f"MJD = {how} ({tp['date_format']})",
                "quote": tp["date_offset_evidence"].get("quote"),
                "location": tp["date_offset_evidence"].get("location"),
                "extractor": EXTRACTOR,
            }
        )
    elif tp["date_format"] in ("ymd_text", "iso", "jd", "decimal_year"):
        prov.append(
            {
                "field": "date",
                "status": "derived",
                "source": where,
                "method": f"converted {tp['date_format']} dates to MJD with astropy"
                + (
                    "; dates without a year take it from the nearest row above"
                    if any(r.year_carried for r in rows)
                    else ""
                ),
                "extractor": EXTRACTOR,
            }
        )
    else:
        prov.append(
            {
                "field": "date",
                "status": "direct",
                "source": where,
                "extractor": EXTRACTOR,
            }
        )
    if any(r.raw_units in ("mag(AB)", "vega") for r in rows):
        prov += _mag_system_provenance(tp, where)
    log_cols = [
        m["value_column"]
        for m in tp["measurements"]
        if _LOG_UNIT.match(m.get("unit") or "")
    ]
    if log_cols:
        prov.append(
            {
                "field": "raw",
                "status": "derived",
                "source": where,
                "method": f"column(s) {', '.join(map(str, log_cols))} give log10 values; "
                "stored as 10**value, with raw_err half the linear interval "
                "10**(value+upper) - 10**(value-lower)",
                "extractor": EXTRACTOR,
            }
        )
    limit_cols = [
        m["value_column"] for m in tp["measurements"] if m.get("all_upper_limits")
    ]
    if limit_cols:
        prov.append(
            {
                "field": "upperlimit",
                "status": "derived",
                "source": where,
                "method": f"every value in column(s) {', '.join(map(str, limit_cols))} "
                "is an upper limit, as the table states, though its cells have no '<'",
                "extractor": EXTRACTOR,
            }
        )
    if any(r.extra_errors for r in rows):
        prov.append(
            {
                "field": "raw_err",
                "status": "derived",
                "source": where,
                "method": "cells give several ± terms; raw_err is the first "
                "(statistical) one and the others (e.g. systematic) are not stored",
                "extractor": EXTRACTOR,
            }
        )
    for k in FLAG_KEYS:
        f = tp["flags"][k]
        if f["value"] is not None:
            prov.append(_evidence_prov(k, f["evidence"], "paper text"))
    return prov


def _mag_system_provenance(tp: dict, where: str) -> list[dict]:
    """One line per magnitude column saying where its AB/Vega system came from"""
    out = []
    for m in tp["measurements"]:
        if not is_magnitude(m):
            continue
        band = m.get("filter") or f"bands in column {m.get('filter_column')}"
        label = f"column {m['value_column']} ({band})"
        system, basis, reason = mag_system(m)
        entry = {"field": "raw_units", "source": where, "extractor": EXTRACTOR}
        if basis == "text":
            ev = m.get("mag_system_evidence") or {}
            entry |= {
                "status": "inferred",
                "source": "paper text",
                "quote": ev.get("quote"),
                "location": ev.get("location"),
                "method": f"{label}: {system} magnitudes",
            }
        elif basis == "table":
            entry |= {
                "status": "direct",
                "method": f"{label}: {system} magnitudes, {reason or 'from the table'}",
            }
        elif basis == "assumed":
            entry |= {
                "status": "derived",
                "method": f"ASSUMED {system} magnitudes for {label}; the paper does "
                f"not state the system. Reason: {reason or 'not given'}",
            }
        else:  # no model: the conventional system for each band
            entry |= {
                "status": "derived",
                "method": f"ASSUMED the conventional system for each band in {label}"
                " (Vega for Johnson-Cousins UBVRI, JHK and WISE; AB otherwise); the "
                "paper does not state the system",
            }
        if entry not in out:
            out.append(entry)
    return out


def _hrn(bibcode: str, first_author: str | None) -> str:
    year = bibcode[:4]
    if first_author:
        return f"{first_author.split(',')[0].strip()} et al. ({year})"
    return bibcode


def build_documents(
    paper_tables: list[Table],
    plan: dict,
    bibcode: str,
    resolve,
    first_author: str | None = None,
    text: str = "",
) -> tuple[list[dict], BuildReport]:
    """
    resolve(name) -> dict(default_name, aliases, ra_deg, dec_deg, reference,
    in_otter) or None. text is the paper text, used to name instruments.
    """
    report = BuildReport()
    tables = {t.id: t for t in paper_tables}
    objects = {o["name"]: o for o in plan.get("objects", [])}
    default_obj = next(iter(objects)) if len(objects) == 1 else None

    def discovery_mjd(obj):
        """(MJD, source) of obj's discovery: the paper's date, else TNS or OTTER"""
        meta = objects.get(obj) or _match_object(obj, objects)
        date = (meta or {}).get("discovery_date")
        mjd = parse_date(date, "iso") if date else None
        if mjd is not None:
            return mjd, "the paper"
        for name in [obj] + ((meta or {}).get("aliases") or []):
            found = resolve(name) if resolve else None
            if found and found.get("discovery_mjd") is not None:
                return found["discovery_mjd"], ", ".join(
                    found.get("discovery_reference") or ["TNS"]
                )
        return None, None

    per_obj = defaultdict(list)  # obj -> [(table, plan, rows)]
    for tp in plan.get("tables", []):
        if not tp.get("use") or tp["table_id"] not in tables:
            continue
        t = tables[tp["table_id"]]
        rows = list(table_rows(t, tp, report, default_obj, discovery_mjd, text))
        report.tables_used.append(t.id)
        by_obj = defaultdict(list)
        for r in rows:
            by_obj[r.obj].append(r)
        for obj, rs in by_obj.items():
            per_obj[obj].append((t, tp, rs))

    for name, meta in objects.items():
        # an object listed in the plan but named differently in the tables is the
        # same object, not a second one without photometry
        if not any(_match_object(row_obj, {name: meta}) for row_obj in per_obj):
            per_obj.setdefault(name, [])

    docs = []
    for obj, chunks in per_obj.items():
        meta = objects.get(obj) or _match_object(obj, objects)
        doc, problems = _document(obj, meta, chunks, bibcode, resolve, first_author)
        if doc is None:
            report.needs_human += [f"{obj}: {p}" for p in problems]
            continue
        report.needs_human += [f"{obj}: {p}" for p in problems]
        report.rows_built += sum(len(r) for _, _, r in chunks)
        docs.append(doc)
    report.needs_human += [
        f"{n} rows skipped: {why}" for why, n in sorted(report.rows_skipped.items())
    ]
    report.needs_human += sorted(report.notes)
    return docs, report


_DESIGNATION = re.compile(r"j\d{4}[\d.]*[+-]\d{2,}[\d.]*")


def _name_keys(name: str) -> set[str]:
    """A name, normalized, plus its J2000 designation ('VAST J0111-02' ~ 'J0111-02')"""
    n = re.sub(r"[\s_]", "", name).lower()
    d = _DESIGNATION.search(n)
    return {n} | ({d.group(0)} if d and len(d.group(0)) >= 10 else set())


def _match_object(name: str, objects: dict) -> dict | None:
    keys = _name_keys(name)
    for k, v in objects.items():
        for x in [k] + (v.get("aliases") or []):
            if keys & _name_keys(x):
                return v
    return None


def _document(obj, meta, chunks, bibcode, resolve, first_author):
    problems = []
    # the plan may name the object differently from the table ("VAST J0111..."
    # vs "J0111..."): keep both
    names = [obj] + [n for n in [(meta or {}).get("name")] if n and n != obj]
    names += (meta or {}).get("aliases") or []
    resolved = None
    for n in names:
        resolved = resolve(n) if resolve else None
        if resolved:
            break

    coord = None
    if meta and meta.get("ra") and meta.get("dec"):
        try:
            sc = _parse_coord(meta["ra"], meta["dec"])
            coord = {
                "ra": float(sc.ra.deg),
                "dec": float(sc.dec.deg),
                "ra_units": "deg",
                "dec_units": "deg",
                "reference": [bibcode],
                "coordinate_type": "equatorial",
                "default": resolved is None,
                "provenance": [
                    {
                        "field": "ra",
                        "status": "direct",
                        "source": "paper text",
                        "quote": meta["coord_evidence"].get("quote"),
                        "location": meta["coord_evidence"].get("location"),
                        "extractor": EXTRACTOR,
                    }
                ],
            }
        except (ValueError, TypeError):
            problems.append(
                f"could not parse coordinates {meta['ra']!r} {meta['dec']!r}"
            )
    coords = [coord] if coord else []
    if resolved:
        coords.append(
            {
                "ra": resolved["ra_deg"],
                "dec": resolved["dec_deg"],
                "ra_units": "deg",
                "dec_units": "deg",
                "reference": resolved["reference"],
                "coordinate_type": "equatorial",
                "default": True,
                "provenance": [
                    {
                        "field": "ra",
                        "status": "derived",
                        "source": resolved["source"],
                        "method": f"resolved the name {resolved['matched_name']!r}",
                        "extractor": EXTRACTOR,
                    }
                ],
            }
        )
    if not coords:
        coord = _coord_from_designation(names, bibcode)
        if coord:
            coords.append(coord)
            problems.append(
                f"position taken from the designation in the name "
                f"({coord['provenance'][0]['method'].split(chr(39))[1]}); check it"
            )
    if not coords:
        return None, problems + [
            "no coordinates: name not resolved, none usable in the paper"
        ]

    default_name = resolved["default_name"] if resolved else obj
    aliases = {default_name, obj, *names, *((resolved or {}).get("aliases") or [])}
    doc = {
        "schema_version": {
            "value": "0",
            "comment": f"{EXTRACTOR}; from {bibcode}"
            + (
                "; object already in OTTER" if resolved and resolved["in_otter"] else ""
            ),
        },
        "name": {
            "default_name": default_name,
            "alias": [
                {"value": a, "reference": [bibcode]} for a in sorted(aliases) if a
            ],
        },
        "coordinate": coords,
        "reference_alias": [
            {"name": bibcode, "human_readable_name": _hrn(bibcode, first_author)}
        ],
    }
    refs = {bibcode}
    for c in coords:
        refs.update(c["reference"])

    if meta:
        _add_meta(doc, meta, bibcode)

    if chunks:
        doc["photometry"], doc["filter_alias"] = _photometry(chunks, bibcode)
    for r in sorted(refs - {bibcode}):
        doc["reference_alias"].append({"name": r, "human_readable_name": r})
    return doc, problems


_JNAME = re.compile(
    r"J(\d{2})(\d{2})(\d{2}(?:\.\d+)?)\s*([+-−])(\d{2})(\d{2})(\d{2}(?:\.\d+)?)"
)


def _coord_from_designation(names: list[str], bibcode: str) -> dict | None:
    """A J2000 position from a name like 'eRASSt J234402.9-352640' (last resort)"""
    for name in names:
        m = _JNAME.search(name or "")
        if not m:
            continue
        h, mi, se, sign, d, dm, ds = m.groups()
        sc = _parse_coord(
            f"{h}:{mi}:{se}", f"{'-' if sign != '+' else '+'}{d}:{dm}:{ds}"
        )
        return {
            "ra": float(sc.ra.deg),
            "dec": float(sc.dec.deg),
            "ra_units": "deg",
            "dec_units": "deg",
            "reference": [bibcode],
            "coordinate_type": "equatorial",
            "default": True,
            "provenance": [
                {
                    "field": "ra",
                    "status": "derived",
                    "source": "object name",
                    "method": f"J2000 position encoded in the designation '{name}'; "
                    "designations are truncated, so it is good to about an arcsecond",
                    "extractor": EXTRACTOR,
                }
            ],
        }
    return None


def _parse_coord(ra, dec) -> SkyCoord:
    ra, dec = str(ra).strip(), str(dec).strip()
    # LaTeX writes a minus as -- or $-$; text may carry a Unicode minus or dash
    dec = re.sub(r"^(--|−|–|—)", "-", dec.replace("$", ""))
    # "47s.3" and "26''.8" put the decimal after the unit: make them "47.3s"
    ra, dec = (re.sub(r"(\d)([hms°'\"″′]+)\.(\d+)", r"\1.\3\2", x) for x in (ra, dec))
    dec = dec.replace("''", '"')
    if re.fullmatch(r"[-+]?\d+(\.\d+)?", ra) and re.fullmatch(r"[-+]?\d+(\.\d+)?", dec):
        return SkyCoord(float(ra), float(dec), unit="deg")
    for c in "hmsd°'\"′″":
        ra = ra.replace(c, " ")
        dec = dec.replace(c, " ")
    return SkyCoord(ra, dec, unit=(u.hourangle, u.deg))


def _add_meta(doc: dict, meta: dict, bibcode: str):
    def prov(fieldname, ev):
        return [_evidence_prov(fieldname, ev, "paper text") | {"status": "direct"}]

    if meta.get("redshift") is not None:
        doc.setdefault("distance", []).append(
            {
                "value": float(meta["redshift"]),
                "distance_type": "redshift",
                "reference": [bibcode],
                "computed": False,
                "provenance": prov("value", meta["redshift_evidence"]),
            }
        )
    if meta.get("classification"):
        doc["classification"] = {
            "value": [
                {
                    "object_class": meta["classification"],
                    "confidence": 1.0,
                    "reference": [bibcode],
                    "default": True,
                    "provenance": prov("object_class", meta["classification_evidence"]),
                }
            ]
        }
    if meta.get("discovery_date"):
        doc["date_reference"] = [
            {
                "value": meta["discovery_date"],
                "date_format": "iso",
                "date_type": "discovery",
                "reference": [bibcode],
                "computed": False,
                "provenance": prov("value", meta["discovery_evidence"]),
            }
        ]


def _photometry(chunks, bibcode):
    datasets, aliases = [], {}
    for t, tp, rows in chunks:
        groups = defaultdict(list)
        for r in rows:
            groups[(r.obs_type, r.telescope)].append(r)
        prov = _dataset_provenance(t, tp, rows)
        for (obs_type, tel), rs in groups.items():
            rs.sort(key=lambda r: r.mjd)
            ds = {
                "reference": bibcode,
                "raw": [r.raw for r in rs],
                "raw_err": [r.raw_err for r in rs],
                "raw_units": [r.raw_units for r in rs],
                "date": [r.mjd for r in rs],
                "date_format": "mjd",
                "filter_key": [r.filter_key for r in rs],
                "obs_type": obs_type,
                "upperlimit": [r.upperlimit for r in rs],
                "provenance": list(prov),
            }
            if tel:
                ds["telescope"] = tel
            insts = {r.instrument for r in rs if r.instrument}
            if insts:
                ds["instrument"] = [r.instrument or "null" for r in rs]
            for k in FLAG_KEYS:
                v = tp["flags"][k]["value"]
                if v is not None:
                    ds[k] = bool(v)
                elif obs_type == "radio":
                    # OTTER convention: these optical/IR corrections do not apply
                    # to radio flux densities
                    ds[k] = False
                    ds["provenance"].append(
                        {
                            "field": k,
                            "status": "derived",
                            "source": "otterbot convention",
                            "method": f"{k} = False: the paper does not say, and "
                            "extinction, host-subtraction, K- and S-corrections do "
                            "not apply to radio flux densities",
                            "extractor": EXTRACTOR,
                        }
                    )
            if tp.get("upper_limit_sigma") and any(r.upperlimit for r in rs):
                ds["sigma"] = [
                    tp["upper_limit_sigma"] if r.upperlimit else "null" for r in rs
                ]
            datasets.append(ds)
            for r in rs:
                aliases[r.filter_key] = r.filter_alias
    return datasets, list(aliases.values())
