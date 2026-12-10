"""SVO Filter Profile Service lookups, with a fake facility listing (no network)"""

import pytest

from otterbot import svo
from otterbot.build import _filter_for

HST = (
    ("HST/WFC3_IR.F160W", "WFC3", 1537.0),
    ("HST/NICMOS1.F160W", "NICMOS", 1603.7),
    ("HST/NICMOS2.F160W", "NICMOS", 1603.0),
    ("HST/WFC3_UVIS1.F275W", "WFC3", 270.4),
    ("HST/WFC3_UVIS2.F275W", "WFC3", 271.0),
)


@pytest.fixture(autouse=True)
def fake_svo(monkeypatch):
    monkeypatch.setattr(svo, "facility_filters", lambda f: HST if f == "HST" else ())
    monkeypatch.setattr(svo, "facilities", lambda: ("HST", "JWST", "Swift"))


def test_facility_named_in_a_telescope_description():
    assert svo.facility_in("Hubble WFC3/IR (PI: Troja; This work)") == "HST"
    assert svo.facility_in("HST/WFC3") == "HST"
    assert svo.facility_in("Keck") is None


def test_instrument_named_in_the_paper_settles_an_ambiguous_band():
    wave, how = svo.lookup("F160W", "HST", "We used HST/WFC3 F160W imaging")
    assert wave == 1537.0 and "HST/WFC3_IR.F160W" in how
    assert svo.lookup("F160W", "HST", "").startswith("ambiguous band")
    # two detectors of one instrument that agree within 1% are one band
    wave, _ = svo.lookup("F275W", "HST", "")
    assert wave == pytest.approx(270.7)
    assert svo.lookup("F999W", "HST", "") == "SVO lists no HST filter 'F999W'"


def test_unknown_band_with_telescope_is_looked_up_in_svo():
    spec = {"obs_type": "uvoir", "filter_column": 0}
    notes = set()
    key, alias = _filter_for(spec, ["HST/F160W"], None, None, "HST/WFC3", notes)
    assert key == "F160W" and alias["wave_eff"] == 1537.0
    assert any("SVO" in n for n in notes)
    # without a telescope there is nothing to look up
    key, why = _filter_for(spec, ["F160W"], None)
    assert key is None and why == "unknown band 'F160W'"
