"""
A rule-based extraction planner. It needs no model, so it is the baseline the
extraction agent is compared against, and the fallback when no API key is set.

It reads column headers and captions only, so it never sets correction flags and
never infers anything from the paper text.
"""

from __future__ import annotations

import re

from .filters import normalize_band, parse_energy_band
from .latex import Table
from .plan import empty_evidence, unknown_flags
from .values import parse_date, parse_measurement

_PHOT_CAPTION = re.compile(
    r"photometr|observations|light ?curve|flux|magnitude|radio|x-ray|uvot|"
    r"follow-?up|monitoring|detections",
    re.I,
)
_NOT_PHOT_CAPTION = re.compile(
    r"spectr(a|oscop)|fit(s|ted)? param|model param|best-fit|posterior|"
    r"host.galaxy prop|properties of the sample|summary of|derived",
    re.I,
)
_FLUX_UNIT = re.compile(
    r"\b(μJy|uJy|mJy|Jy|erg\s*/?\s*s|erg cm|ct\s*/\s*s|counts|mag|AB|Vega)", re.I
)


def _unit_from_header(h: str) -> tuple[str | None, float | None, str | None]:
    """(unit, scale, mag_system) from a header like 'F_ν (mJy)' or 'Flux (10^-13 ...)'"""
    scale = None
    m = re.search(r"10\s*\^?\s*\{?\s*([-−]?\d+)\s*\}?|\b1e([-−+]?\d+)\b", h)
    if m:
        scale = 10.0 ** int((m.group(1) or m.group(2)).replace("−", "-"))
    hl = h.lower()
    if "μjy" in hl or "ujy" in hl or "microjy" in hl:
        return "uJy", scale, None
    if "mjy" in hl:
        return "mJy", scale, None
    if re.search(r"\bjy\b", hl):
        return "Jy", scale, None
    if "erg" in hl:
        if "hz" in hl:
            return "erg / (s cm2 Hz)", scale, None
        return "erg / (s cm2)", scale, None
    if "vega" in hl:
        return "mag", None, "Vega"
    if "ab" in re.findall(r"[a-z]+", hl) or "mag" in hl:
        return "mag", None, "AB" if "ab" in hl else None
    return None, scale, None


def _date_column(cols: list[str], t: Table):
    for j, c in enumerate(cols):
        cl = c.lower()
        if re.search(r"\bmjd\b", cl):
            off = re.search(r"mjd\s*[-−]\s*(\d+(\.\d+)?)", cl)
            if off:
                return j, "mjd_offset", float(off.group(1))
            return j, "mjd", None
        if re.search(r"\b(hjd|bjd|jd)\b", cl):
            off = re.search(r"jd\s*[-−]\s*(\d+(\.\d+)?)", cl)
            if off:
                return j, "jd_offset", float(off.group(1)) - 2400000.5
            return j, "jd", None
    for j, c in enumerate(cols):
        cl = c.lower()
        if re.search(r"\b(date|ut|utc|epoch|time)\b", cl) and not re.search(
            r"δ|delta|phase|since|rest", cl
        ):
            sample = next((r[j] for r in t.rows if j < len(r) and r[j]), "")
            if parse_date(sample, "ymd_text") is not None and re.search(
                r"[A-Za-z]{3}|-|/", sample
            ):
                return j, "ymd_text", None
            try:
                v = float(sample)
                if v > 2400000:
                    return j, "jd", None
                if 40000 < v < 80000:
                    return j, "mjd", None
            except ValueError:
                pass
    return None, None, None


def _band_columns(cols: list[str]) -> list[tuple[int, str]]:
    out = []
    for j, c in enumerate(cols):
        name = re.split(r"[\s(]", c.strip())[0] if c.strip() else ""
        if name and normalize_band(name) and not re.search(r"err|σ|unc", c, re.I):
            out.append((j, name))
    return out


def _error_column_after(cols: list[str], j: int) -> int | None:
    if j + 1 < len(cols) and re.search(r"err|σ|unc|δ", cols[j + 1], re.I):
        return j + 1
    return None


def _find(cols, pattern) -> int | None:
    for j, c in enumerate(cols):
        if re.search(pattern, c, re.I):
            return j
    return None


def plan_table(t: Table, default_object: str | None) -> dict:
    cols = t.columns
    caption = t.caption + " " + " ".join(cols)
    base = {
        "table_id": t.id,
        "use": False,
        "reason": "",
        "object_name": default_object,
        "object_column": None,
        "objects_from_group_rows": any(t.groups),
        "date_column": 0,
        "date_format": "mjd",
        "date_offset_mjd": None,
        "phase_reference": "offset",
        "date_reference_column": None,
        "date_offset_evidence": empty_evidence(),
        "measurements": [],
        "telescope": None,
        "telescope_column": _find(cols, r"telescope|facility|observatory"),
        "instrument": None,
        "instrument_column": _find(cols, r"instrument|camera"),
        "reference_column": _find(cols, r"^ref|reference"),
        "upper_limit_sigma": None,
        "flags": unknown_flags(),
    }
    if _NOT_PHOT_CAPTION.search(t.caption) or not _PHOT_CAPTION.search(caption):
        base["reason"] = "caption does not look like a photometry table"
        return base

    dj, dfmt, doff = _date_column(cols, t)
    if dj is None:
        base["reason"] = "no absolute date column found"
        return base
    base.update(date_column=dj, date_format=dfmt, date_offset_mjd=doff)

    obj_col = _find(cols, r"^(name|object|source|target|transient|tde|sn|id)\b")
    if obj_col is not None and obj_col != dj:
        base["object_column"] = obj_col

    sigma = re.search(r"(\d)\s*σ", t.caption + " " + t.notes)
    if sigma:
        base["upper_limit_sigma"] = float(sigma.group(1))

    meas = []
    # radio: a frequency column and a flux density column
    fj = _find(cols, r"ν|freq|ghz")
    if fj is not None and fj != dj:
        vj = None
        for j, c in enumerate(cols):
            if j in (fj, dj):
                continue
            unit, scale, _ = _unit_from_header(c)
            if unit and unit.endswith("Jy"):
                vj = j
                break
        if vj is not None:
            unit, scale, _ = _unit_from_header(cols[vj])
            meas.append(
                dict(
                    value_column=vj,
                    error_column=_error_column_after(cols, vj),
                    filter=None,
                    filter_column=None,
                    frequency_ghz=None,
                    frequency_column=fj,
                    energy_band_kev=None,
                    unit=unit,
                    unit_scale=scale,
                    mag_system=None,
                    obs_type="radio",
                )
            )

    # long format: a filter/band column and one magnitude/flux column
    bj = _find(cols, r"^(filter|band|passband)")
    if not meas and bj is not None:
        for j, c in enumerate(cols):
            if j in (bj, dj) or re.search(r"err|σ|unc", c, re.I):
                continue
            unit, scale, system = _unit_from_header(c)
            if unit is None and re.search(r"^(mag|magnitude|m)\b", c, re.I):
                unit = "mag"
            if unit:
                meas.append(
                    dict(
                        value_column=j,
                        error_column=_error_column_after(cols, j),
                        filter=None,
                        filter_column=bj,
                        frequency_ghz=None,
                        frequency_column=None,
                        energy_band_kev=None,
                        unit=unit,
                        unit_scale=scale,
                        mag_system=system,
                        obs_type="uvoir",
                    )
                )
                break

    # wide format: one column per band
    if not meas:
        _, _, system = _unit_from_header(t.caption)
        for j, name in _band_columns(cols):
            if j == dj:
                continue
            meas.append(
                dict(
                    value_column=j,
                    error_column=_error_column_after(cols, j),
                    filter=name,
                    filter_column=None,
                    frequency_ghz=None,
                    frequency_column=None,
                    energy_band_kev=None,
                    unit="mag",
                    unit_scale=None,
                    mag_system=system,
                    obs_type="uvoir",
                )
            )

    # X-ray: a flux column and an energy band in the caption or header
    if not meas:
        band = parse_energy_band(caption)
        for j, c in enumerate(cols):
            unit, scale, _ = _unit_from_header(c)
            if unit == "erg / (s cm2)" and band:
                meas.append(
                    dict(
                        value_column=j,
                        error_column=_error_column_after(cols, j),
                        filter=None,
                        filter_column=None,
                        frequency_ghz=None,
                        frequency_column=None,
                        energy_band_kev=list(band),
                        unit=unit,
                        unit_scale=scale,
                        mag_system=None,
                        obs_type="xray",
                    )
                )
                break

    # keep measurement columns that actually hold numbers
    good = []
    for m in meas:
        vals = [r[m["value_column"]] for r in t.rows if m["value_column"] < len(r)]
        parsed = [parse_measurement(v) for v in vals]
        if sum(p is not None for p in parsed) >= max(1, len(vals) // 3):
            good.append(m)
    if not good:
        base["reason"] = "no measurement columns recognized"
        return base
    for m in good:
        m["date_column"] = None
        m["all_upper_limits"] = False
        # a system named in the header or caption; otherwise the builder assumes
        stated = m["mag_system"] is not None
        m["mag_system_basis"] = "table" if stated else None
        m["mag_system_evidence"] = empty_evidence()
        m["mag_system_reason"] = (
            "named in the column header or caption" if stated else None
        )
    base.update(use=True, measurements=good, reason="heuristic")
    return base


def plan(tables: list[Table], title: str, known_objects: list[str]) -> dict:
    default = known_objects[0] if len(known_objects) == 1 else None
    return {
        "objects": [
            {
                "name": n,
                "aliases": [],
                "ra": None,
                "dec": None,
                "coord_evidence": empty_evidence(),
                "redshift": None,
                "redshift_evidence": empty_evidence(),
                "classification": None,
                "classification_evidence": empty_evidence(),
                "discovery_date": None,
                "discovery_evidence": empty_evidence(),
            }
            for n in known_objects
        ],
        "tables": [plan_table(t, default) for t in tables],
        "notes": "heuristic plan",
    }


_NAME = re.compile(
    r"\b(AT\s?20\d\d[a-z]{1,3}|SN\s?(?:19|20)\d\d[a-zA-Z]{1,3}|ASASSN-\d\d[a-z]{1,3}"
    r"|ZTF\d\d[a-z]{7}|PS1-\d\d[a-z]+|iPTF\d\d[a-z]+|PTF\d\d[a-z]+|Gaia\d\d[a-z]+"
    r"|GRB\s?\d{6}[A-Z]?|eRASSt\sJ\d{6}[-+]\d{6}|Swift\sJ\d{4}\.?\d?[+-]\d{2,4}"
    r"|AT\d{4}[a-z]{2,3})\b"
)


def objects_from_title(title: str) -> list[str]:
    """Transient names in a title, e.g. 'AT 2019dsg' -> ['AT2019dsg']"""
    seen = []
    for m in _NAME.finditer(title or ""):
        n = (
            re.sub(r"\s+", "", m.group(1))
            if not m.group(1).startswith(("eRASSt", "Swift"))
            else m.group(1)
        )
        if n not in seen:
            seen.append(n)
    return seen
