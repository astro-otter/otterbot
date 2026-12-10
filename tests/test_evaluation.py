from copy import deepcopy

import pytest

from otterbot.evaluation.gold import subset_to_reference
from otterbot.evaluation.score import (
    Tolerances,
    score_case,
    score_triage,
    summarize,
    unit_kind,
)

BIB = "2099TEST....1A"


def _doc(name="AT2099abc", ra=150.0, dec=2.0, phot=None, **extra):
    doc = {
        "name": {"default_name": name, "alias": [{"value": name, "reference": BIB}]},
        "coordinate": [
            {
                "ra": ra,
                "dec": dec,
                "ra_units": "deg",
                "dec_units": "deg",
                "reference": BIB,
                "default": True,
            }
        ],
        "reference_alias": [{"name": BIB, "human_readable_name": "Test"}],
        "filter_alias": [
            {
                "filter_key": "r",
                "filter_name": "r",
                "wave_eff": 620,
                "wave_units": "nm",
            },
            {
                "filter_key": "6GHz",
                "filter_name": "C",
                "freq_eff": 6,
                "freq_units": "GHz",
            },
        ],
        "photometry": phot if phot is not None else [_radio()],
    }
    doc.update(extra)
    return doc


def _radio(raw=(1.0, 2.0, 3.0), unit="mJy", dates=(60000.0, 60010.0, 60020.0), **kw):
    return {
        "reference": BIB,
        "raw": list(raw),
        "raw_err": [0.1] * len(raw),
        "raw_units": unit,
        "date": list(dates),
        "date_format": "MJD",
        "filter_key": "6GHz",
        "obs_type": "radio",
        "upperlimit": [False] * len(raw),
        **kw,
    }


def _optical(raw=(18.0, 18.5), unit="mag(AB)", dates=(60000.0, 60001.0), **kw):
    return {
        "reference": BIB,
        "raw": list(raw),
        "raw_err": [0.05] * len(raw),
        "raw_units": unit,
        "date": list(dates),
        "date_format": "MJD",
        "filter_key": "r",
        "obs_type": "uvoir",
        "upperlimit": [False] * len(raw),
        **kw,
    }


def _gold(doc):
    return {
        "identity": {
            "default_name": doc["name"]["default_name"],
            "aliases": [doc["name"]["default_name"]],
            "ra_deg": doc["coordinate"][0]["ra"],
            "dec_deg": doc["coordinate"][0]["dec"],
        },
        "otter": doc,
    }


def _score(gold_docs, pred_docs):
    return summarize(score_case([_gold(d) for d in gold_docs], pred_docs, Tolerances()))


def test_perfect_prediction_scores_one():
    d = _doc(phot=[_radio(), _optical()])
    s = _score([d], [deepcopy(d)])
    assert s["object_recall"] == 1
    assert s["row_recall"] == 1
    assert s["value_accuracy"] == 1
    assert s["extra_rows"] == 0


def test_units_are_converted_before_comparing():
    gold = _doc(phot=[_radio(raw=(1.0, 2.0, 3.0), unit="mJy")])
    pred = _doc(phot=[_radio(raw=(1000.0, 2000.0, 3000.0), unit="uJy")])
    s = _score([gold], [pred])
    assert s["row_recall"] == 1 and s["value_accuracy"] == 1


def test_missing_rows_and_wrong_values():
    gold = _doc(phot=[_radio()])
    pred = _doc(phot=[_radio(raw=(1.0, 2.5), dates=(60000.0, 60010.0))])
    s = _score([gold], [pred])
    assert s["row_recall"] == pytest.approx(2 / 3)
    assert s["value_accuracy"] == pytest.approx(1 / 2)


def test_extra_predicted_rows_are_reported_not_penalized():
    gold = _doc(phot=[_radio(raw=(1.0,), dates=(60000.0,))])
    pred = _doc(phot=[_radio()])
    s = _score([gold], [pred])
    assert s["row_recall"] == 1
    assert s["extra_rows"] == 2


def test_filter_must_match():
    gold = _doc(phot=[_optical()])
    pred = _doc(phot=[_optical(filter_key="g")])
    pred["filter_alias"].append(
        {"filter_key": "g", "filter_name": "g", "wave_eff": 480, "wave_units": "nm"}
    )
    assert _score([gold], [pred])["row_recall"] == 0


def test_mag_system_mismatch_is_not_value_scored():
    gold = _doc(phot=[_optical(unit="AB")])
    pred = _doc(phot=[_optical(unit="Vega")])
    s = _score([gold], [pred])
    assert s["row_recall"] == 1
    assert s["value_accuracy"] is None
    assert s["mag_system_accuracy"] == 0


def test_correction_flags_accuracy_and_abstention():
    gold = _doc(phot=[_optical(corr_host=True, corr_av=[True, False])])
    pred = _doc(phot=[_optical(corr_host="null", corr_av=[True, True])])
    s = _score([gold], [pred])
    assert s["corr_host_coverage"] == 0
    assert s["corr_host_accuracy"] is None
    assert s["corr_av_coverage"] == 1
    assert s["corr_av_accuracy"] == pytest.approx(1 / 2)
    # gold None (unknown) is not scored at all
    assert s["corr_k_coverage"] is None


def test_objects_match_by_coordinate_or_name():
    g1, g2 = _doc("AT2099a", ra=10.0), _doc("AT2099b", ra=20.0)
    p1 = _doc("ZTF99aaa", ra=10.0 + 1 / 3600 / 2)  # 0.5" away, other name
    p2 = _doc("2099b", ra=50.0)  # far away but same name without "AT"
    s = _score([g1, g2], [p1, p2])
    assert s["object_recall"] == 1


def test_metadata_scoring():
    z = [{"value": 0.05, "distance_type": "redshift", "reference": BIB}]
    cls = {"value": [{"object_class": "TDE", "confidence": 1, "reference": BIB}]}
    gold = _doc(distance=z, classification=cls)
    pred = _doc(
        distance=[dict(z[0], value=0.0502)],
        classification={"value": [dict(cls["value"][0], object_class="SN Ia")]},
    )
    s = _score([gold], [pred])
    assert s["coordinate_accuracy"] == 1
    assert s["redshift_accuracy"] == 1
    assert s["classification_accuracy"] == 0


def test_provenance_completeness():
    phot = _radio(
        provenance=[
            {"field": "raw", "status": "direct", "source": "Table 1"},
            {"field": "corr_host", "status": "inferred", "source": "text"},
        ]
    )
    s = _score([_doc()], [_doc(phot=[phot])])
    assert s["inferred_with_quote"] == 0
    assert 0 < s["provenance_coverage"] < 1


def test_triage_scoring():
    cases = {
        "positives": [
            {
                "id": "p",
                "triage": dict.fromkeys(
                    ("transient", "observational", "new_data", "photometry"), True
                ),
            }
        ],
        "negatives": [
            {
                "id": "n",
                "triage": {
                    "transient": True,
                    "observational": True,
                    "new_data": True,
                    "photometry": False,
                },
            }
        ],
    }
    pred = {
        "p": dict.fromkeys(cases["positives"][0]["triage"], True),
        "n": dict.fromkeys(cases["positives"][0]["triage"], True),
    }
    t = score_triage(cases, pred)
    assert t["in_scope"]["recall"] == 1
    assert t["in_scope"]["precision"] == 0.5
    assert t["photometry"]["fp"] == 1


def test_unit_kind():
    assert unit_kind("vega") == ("mag", "Vega")
    assert unit_kind("mag(AB)") == ("mag", "AB")
    assert unit_kind("mJy")[0] == "fnu"
    assert unit_kind("erg/s/cm^2")[0] == "flux"
    assert unit_kind(None)[0] == "unknown"


def test_subset_to_reference():
    other = "2000OTHER...1Z"
    doc = _doc(phot=[_radio(), _optical(reference=[other])])
    doc["coordinate"].append(dict(doc["coordinate"][0], reference=[other]))
    doc["classification"] = {
        "value": [
            {"object_class": "TDE", "confidence": 1, "reference": [BIB, other]},
            {"object_class": "SN", "confidence": 1, "reference": other},
        ]
    }
    doc["reference_alias"].append({"name": other, "human_readable_name": "O"})

    sub = subset_to_reference(doc, BIB)
    assert [p["obs_type"] for p in sub["photometry"]] == ["radio"]
    assert len(sub["coordinate"]) == 1
    assert [c["object_class"] for c in sub["classification"]["value"]] == ["TDE"]
    assert [f["filter_key"] for f in sub["filter_alias"]] == ["6GHz"]
    assert [r["name"] for r in sub["reference_alias"]] == [BIB]


def test_score_run_subset(tmp_path):
    from otterbot.evaluation.score import score_run

    full = score_run(tmp_path)
    one = score_run(tmp_path, only=["2021ApJ___919__127C"])
    assert list(one["cases"]) == ["2021ApJ___919__127C"]
    assert one["counts"]["gold_rows"] < full["counts"]["gold_rows"]
    with pytest.raises(ValueError):
        score_run(tmp_path, only=["no_such_case"])


def test_xray_bands_match_by_overlap():
    from otterbot.evaluation.score import _band_overlap

    assert _band_overlap((0.3, 10), (0.2, 12)) >= 0.7
    assert _band_overlap((0.5, 10), (0.3, 10)) >= 0.7
    assert _band_overlap((0.3, 2), (0.3, 10)) < 0.7  # soft vs broad
    assert _band_overlap((2, 10), (0.3, 10)) < 0.7  # hard vs broad
    assert _band_overlap((0.3, 2), (2, 10)) == 0
