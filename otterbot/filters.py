"""
Effective wavelengths of common photometric bands, and filter_key conventions that
match how OTTER stores filters (see otter.io.otter.Otter.from_csvs).
"""

from __future__ import annotations

import re

# effective wavelengths in nm (approximate; enough to place a band)
_BANDS = {
    # Johnson-Cousins
    "U": 365.6,
    "B": 435.3,
    "V": 547.7,
    "R": 634.9,
    "I": 879.7,
    # SDSS / ZTF / PS1 / ATLAS / LSST
    "u": 355.1,
    "g": 468.6,
    "r": 616.5,
    "i": 748.1,
    "z": 893.1,
    "y": 963.0,
    "c": 533.0,
    "o": 679.0,
    "w": 608.0,
    # 2MASS / near-IR
    "J": 1235.0,
    "H": 1662.0,
    "K": 2159.0,
    "Ks": 2159.0,
    "Y": 1020.0,
    # Swift UVOT
    "UVW2": 192.8,
    "UVM2": 224.6,
    "UVW1": 260.0,
    "U_UVOT": 346.5,
    "B_UVOT": 439.2,
    "V_UVOT": 546.8,
    # GALEX
    "FUV": 151.6,
    "NUV": 226.7,
    # WISE / Spitzer
    "W1": 3368.0,
    "W2": 4618.0,
    "W3": 12082.0,
    "W4": 22194.0,
    "CH1": 3550.0,
    "CH2": 4493.0,
    # Gaia, TESS, clear
    "G": 673.0,
    "TESS": 786.5,
    "L": 620.0,
}

_ALIASES = {
    "uvw2": "UVW2",
    "w2_uvot": "UVW2",
    "uw2": "UVW2",
    "uvm2": "UVM2",
    "m2": "UVM2",
    "um2": "UVM2",
    "uvw1": "UVW1",
    "uw1": "UVW1",
    "ks": "Ks",
    "k_s": "Ks",
    "fuv": "FUV",
    "nuv": "NUV",
    "w1": "W1",
    "w2": "W2",
    "w3": "W3",
    "w4": "W4",
    "cyan": "c",
    "orange": "o",
    "tess": "TESS",
    "clear": "L",
    "[3.6]": "CH1",
    "[4.5]": "CH2",
    "irac1": "CH1",
    "irac2": "CH2",
}

_PREFIXES = (
    "ztf",
    "atlas",
    "ps1",
    "panstarrs",
    "sdss",
    "lsst",
    "des",
    "decam",
    "uvot",
    "swift",
    "2mass",
    "galex",
    "wise",
    "neowise",
    "gaia",
    "asassn",
    "asas-sn",
    "jwst",
    "hst",
)


def normalize_band(name: str, instrument: str | None = None) -> str | None:
    """Map a band name as written in a paper to a key of _BANDS"""
    if name is None:
        return None
    s = name.strip().strip("'′").replace("_", "").replace(" ", "")
    low = s.lower()
    for p in _PREFIXES:
        if low.startswith(p) and len(low) > len(p):
            s = s[len(p) :].lstrip("-:.")
            low = s.lower()
            break
    # Swift/UVOT names collide with others: W1/W2 are also WISE bands, and
    # UVOT u/b/v differ from Johnson U/B/V
    uvot = bool(instrument) and re.search(r"uvot|swift", instrument, re.I)
    if uvot and low in ("w1", "w2", "m2"):
        return "UV" + low.upper()
    if uvot and low in ("u", "b", "v"):
        return low.upper() + "_UVOT"
    if low in _ALIASES:
        return _ALIASES[low]
    if s in _BANDS:
        return s
    if s.upper() in ("U", "B", "V", "R", "I", "J", "H", "K") and len(s) == 1:
        return s.upper()
    return _otter_key(s)


def _otter_key(s: str) -> str | None:
    """A band OTTER's own filter table knows (e.g. JWST F150W), as OTTER names it"""
    from otter.util import FILTER_MAP_WAVE

    for key in (s, s.upper()):
        if key in FILTER_MAP_WAVE and key not in _NOT_OTTER:
            return key
    return None


# keys whose meaning differs between the tables: OTTER's W1/W2 are Swift UVW1/
# UVW2, here they are WISE
_NOT_OTTER = {"W1", "W2"}


def band_wavelength_nm(name: str, instrument: str | None = None) -> float | None:
    """Effective wavelength, from OTTER's own filter table where it has the band"""
    from otter.util import FILTER_MAP_WAVE

    # a name that is already normalized ("U_UVOT") does not normalize again
    key = normalize_band(name, instrument) or (name if name in _BANDS else None)
    if key is None:
        return None
    if key in FILTER_MAP_WAVE and key not in _NOT_OTTER:
        return float(FILTER_MAP_WAVE[key])
    return _BANDS.get(key)


def radio_filter_key(freq_ghz: float) -> str:
    """OTTER's from_csvs keys radio filters by frequency, e.g. '5.0GHz'"""
    return f"{float(freq_ghz)}GHz"


def parse_energy_band(s: str) -> tuple[float, float] | None:
    """'0.3-10 keV', '0.3 – 2.0 keV' -> (0.3, 10.0) keV"""
    m = re.search(r"([\d.]+)\s*[-–—to]+\s*([\d.]+)\s*keV", s or "")
    if not m:
        return None
    a, b = float(m.group(1)), float(m.group(2))
    return (min(a, b), max(a, b))
