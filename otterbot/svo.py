"""
Pivot wavelengths of filters that neither otterbot nor OTTER knows, from the SVO
Filter Profile Service (https://svo2.cab.inta-csic.es/theory/fps/).

One request lists a facility's filters (e.g. every HST filter) and is cached for
the rest of the run. A filter name can belong to several instruments (HST F160W
is on WFC3 and on NICMOS, 4% apart), so the instrument is taken from the table
plan or the paper text; without one, only names whose candidates agree within 1%
are accepted.

The service's robots.txt answers 403, which RFC 9309 treats as no restrictions.
"""

from __future__ import annotations

import io
import logging
import re
import time
from functools import lru_cache

import requests

log = logging.getLogger("otterbot.svo")

URL = "https://svo2.cab.inta-csic.es/theory/fps/fps.php"
MIN_INTERVAL = 2.0  # seconds between requests
TOLERANCE = 0.01  # candidates closer than this are the same filter for OTTER

_last = 0.0


@lru_cache(maxsize=None)
def facility_filters(facility: str) -> tuple[tuple[str, str, float], ...]:
    """(filter ID, instrument, pivot wavelength in nm) for every filter of a facility"""
    from astropy.io.votable import parse_single_table

    from .config import Settings

    global _last
    wait = _last + MIN_INTERVAL - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    _last = time.monotonic()
    try:
        r = requests.get(
            URL,
            params={"Facility": facility, "VERB": 0},
            headers={"User-Agent": Settings().user_agent},
            timeout=60,
        )
        r.raise_for_status()
        table = parse_single_table(io.BytesIO(r.content)).to_table()
    except Exception as e:  # no listing just leaves the band unknown
        log.warning("SVO filter list for %s not available: %s", facility, e)
        return ()
    if "WavelengthPivot" not in table.colnames:
        return ()  # an unknown facility returns an empty table
    return tuple(
        (
            str(row["filterID"]),
            str(row["Instrument"]),
            float(row["WavelengthPivot"]) / 10,
        )
        for row in table
    )


def _agree(waves: list[float]) -> bool:
    return max(waves) <= min(waves) * (1 + TOLERANCE)


def lookup(band: str, facility: str, hints: str = "") -> tuple[float, str] | str:
    """
    (pivot wavelength in nm, how it was chosen) for band on facility, or the
    reason it could not be chosen. hints is text that may name the instrument
    (the table's instrument, the paper text).
    """
    found = [
        f
        for f in facility_filters(facility)
        if f[0].rsplit(".", 1)[-1].lower() == band.lower()
    ]
    if not found:
        return f"SVO lists no {facility} filter {band!r}"
    instruments = sorted({inst for _, inst, _ in found})
    if len(instruments) > 1:
        named = [
            inst
            for inst in instruments
            if re.search(rf"\b{re.escape(inst)}\b", hints or "", re.I)
        ]
        if len(named) == 1:
            found = [f for f in found if f[1] == named[0]]
    waves = [w for _, _, w in found]
    ids = ", ".join(i for i, _, _ in found)
    if not _agree(waves):
        return f"ambiguous band {band!r}: SVO lists {ids}"
    how = f"pivot wavelength of {ids} (SVO Filter Profile Service)"
    return sum(waves) / len(waves), how
