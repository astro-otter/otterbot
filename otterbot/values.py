"""
Parse table cells into numbers: measurements with uncertainties and limits, and
dates.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from astropy.time import Time

_NUM = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
_SCI = rf"({_NUM})\s*(?:×|x|\\times)\s*10\s*\^?\s*\{{?\s*([-+−]?\d+)\s*\}}?"


@dataclass
class Measurement:
    value: float | None
    err: float | None = None
    err_upper: float | None = None
    err_lower: float | None = None
    upperlimit: bool = False
    lowerlimit: bool = False
    # further ± terms after the first (e.g. a systematic error), not used
    extra_errors: tuple = ()


_MISSING = {"", "-", "--", "---", "…", "...", "n/a", "na", "nan", "null", "–", "—"}


def is_missing(cell: str | None) -> bool:
    """True for an empty cell or a 'no data' marker such as -- or n/a"""
    return cell is None or cell.strip().lower() in _MISSING


def _to_float(s: str) -> float | None:
    s = s.replace("−", "-").strip()
    m = re.fullmatch(_SCI, s)
    if m:
        return float(m.group(1)) * 10 ** int(m.group(2).replace("−", "-"))
    try:
        return float(s)
    except ValueError:
        return None


def parse_measurement(cell: str) -> Measurement | None:
    """
    '0.09±0.01', '<0.05', '18.52 (0.03)', '18.5 +0.1/-0.2', '18.52(3)',
    '1.2×10^-14 ± 3×10^-15', '>19.5'. Returns None for empty/unparseable cells.
    """
    if cell is None:
        return None
    s = cell.strip().replace("−", "-").replace("–", "-")
    s = re.sub(r"[*†‡§a-df-zA-DF-Z]+$", "", s).strip()  # trailing note marks
    if s.lower() in _MISSING:
        return None
    upper = lower = False
    if s.startswith(("<", "≤", "≲")):
        upper, s = True, s.lstrip("<≤≲= ").strip()
    elif s.startswith((">", "≥", "≳")):
        lower, s = True, s.lstrip(">≥≳= ").strip()

    # value ± err, or value ± stat ± sys ...: the first term is the uncertainty
    m = re.fullmatch(rf"({_NUM}|{_SCI})(\s*±\s*({_NUM}|{_SCI}))+", s)
    if m:
        parts = [_to_float(p) for p in re.split(r"±", s)]
        v, e = parts[0], parts[1]
        return Measurement(v, e, e, e, upper, lower, tuple(parts[2:]))

    # value +eu/-el (asymmetric)
    m = re.fullmatch(rf"({_NUM})\s*\+\s*({_NUM})\s*/\s*-\s*({_NUM})", s)
    if m:
        v, eu, el = (float(m.group(k)) for k in (1, 2, 3))
        return Measurement(v, (eu + el) / 2, eu, el, upper, lower)

    # value (err)  with err either absolute or in last-digit units
    m = re.fullmatch(rf"({_NUM})\s*\(\s*({_NUM})\s*\)", s)
    if m:
        v, e = m.group(1), m.group(2)
        err = float(e)
        if "." not in e and "." in v:
            # 18.52(3) -> 0.03
            err = int(e) * 10 ** -(len(v.split(".")[1]))
        return Measurement(float(v), err, err, err, upper, lower)

    v = _to_float(s)
    if v is not None:
        return Measurement(v, None, None, None, upper, lower)
    return None


# ---------------------------------------------------------------------------
# dates

_MONTHS = {
    m: i + 1
    for i, m in enumerate(
        [
            "jan",
            "feb",
            "mar",
            "apr",
            "may",
            "jun",
            "jul",
            "aug",
            "sep",
            "oct",
            "nov",
            "dec",
        ]
    )
}


def parse_date(
    cell: str,
    fmt: str,
    offset_mjd: float | None = None,
    default_year: int | None = None,
) -> float | None:
    """
    Convert a date cell to MJD.

    fmt: 'mjd', 'jd', 'mjd_offset' (MJD minus a constant, e.g. 'MJD-58000'),
         'jd_offset', 'iso', 'ymd_text' ('2019 May 24.5'), 'phase' (days relative
         to offset_mjd), 'decimal_year'
    """
    if cell is None:
        return None
    s = cell.strip().replace("−", "-")
    if s.lower() in _MISSING:
        return None
    try:
        if fmt in ("mjd", "jd", "mjd_offset", "jd_offset", "phase"):
            v = parse_measurement(s)
            if v is None or v.value is None:
                return None
            x = v.value
            if fmt == "mjd":
                return x
            if fmt == "jd":
                return x - 2400000.5
            if fmt in ("mjd_offset", "phase"):
                return None if offset_mjd is None else x + offset_mjd
            if fmt == "jd_offset":
                return None if offset_mjd is None else x + offset_mjd
        if fmt == "decimal_year":
            return float(Time(float(s), format="decimalyear").mjd)
        if fmt == "iso":
            return float(
                Time(s.replace(" ", "T") if "T" not in s and ":" in s else s).mjd
            )
        if fmt == "ymd_text":
            return _ymd_text(s, default_year)
    except (ValueError, TypeError):
        return None
    return None


def _ymd_text(s: str, default_year: int | None = None) -> float | None:
    """'2019 May 24', '2019 May 24.46', '2019-05-24', '24 May 2019', '2019/05/24'"""
    s = s.replace(",", " ").replace("/", " ").replace("-", " ").replace(".", " . ")
    toks = [t for t in s.split() if t]
    # re-join the fractional day
    clean, k = [], 0
    while k < len(toks):
        if toks[k] == "." and clean and k + 1 < len(toks):
            clean[-1] = clean[-1] + "." + toks[k + 1]
            k += 2
            continue
        clean.append(toks[k])
        k += 1
    year = month = day = None
    for t in clean:
        tl = t.lower()[:3]
        if tl in _MONTHS and month is None:
            month = _MONTHS[tl]
        elif re.fullmatch(r"\d{4}", t) and year is None:
            year = int(t)
        elif re.fullmatch(r"\d{1,2}(\.\d+)?", t):
            if month is None and year is not None and day is None and float(t) <= 12:
                month = int(float(t))
            elif day is None:
                day = float(t)
    year = year if year is not None else default_year
    if None in (year, month, day):
        return None
    frac = day - math.floor(day)
    t = Time(f"{year:04d}-{month:02d}-{int(math.floor(day)):02d}", format="iso")
    return float(t.mjd + frac)
