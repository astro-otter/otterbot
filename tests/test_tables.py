"""Table shapes found in the evaluation papers"""

import pytest

from otterbot import heuristic
from otterbot.build import build_documents
from otterbot.latex import read_paper
from otterbot.values import parse_measurement

LONGTABLE = r"""
\documentclass{aastex631}
\begin{document}
Text.
\begin{longtable}{|c|c|c|}
\caption{VLA observations of X.}\\
\hline \multicolumn{1}{|c|}{UT Date} & \multicolumn{1}{c|}{Frequency (GHz)} & \multicolumn{1}{c|}{Flux Density (mJy)} \\ \hline
\endfirsthead
\multicolumn{3}{c}{continued from previous page} \\
\hline \multicolumn{1}{|c|}{UT Date} & Frequency (GHz) & Flux Density (mJy) \\ \hline
\endhead
\multicolumn{3}{r}{continued on next page} \\
\endfoot
\endlastfoot
\multicolumn{1}{|l|}{(E1) 2013 Dec 29} & 2.9 & <0.296 \\
2015 May 10.53 & 1.5 & 1.2 \pm 0.1 \\
May 10.55 & 3.0 & 2.2 \pm 0.1 \\
\end{longtable}
\end{document}
"""

PAIRED = r"""
\documentclass{aastex631}
\begin{document}
Flux densities are from the survey catalogues. $\delta t$ is the time since discovery.
\begin{deluxetable}{lccccc}
\tablecaption{Radio flux densities}
\tablehead{\colhead{Name} & \colhead{Discovery} & \colhead{VLASS (mJy)} & \colhead{VLASS (MJD)} & \colhead{RACS (mJy)} & \colhead{RACS $\delta t$ (days)}}
\startdata
J0111 & 2020-01-01 & -- & -- & 3.4 \pm 0.3 & 100 \\
J0936 & 2019-05-01 & 4.2 \pm 0.3 & 58619 & 3.7 \pm 0.3 & 10.5 \\
\enddata
\end{deluxetable}
\end{document}
"""


def _resolve(name):
    return {
        "default_name": name,
        "aliases": [],
        "ra_deg": 1.0,
        "dec_deg": 1.0,
        "reference": ["TNS"],
        "in_otter": False,
        "source": "TNS",
        "matched_name": name,
    }


def _paper(tmp_path, tex):
    (tmp_path / "ms.tex").write_text(tex)
    return read_paper(tmp_path)


def _rows(doc):
    out = []
    for ph in doc.get("photometry", []):
        for d, v in zip(ph["date"], ph["raw"]):
            out.append((round(float(d), 2), v))
    return sorted(out)


def test_longtable_headers_labels_and_carried_years(tmp_path):
    paper = _paper(tmp_path, LONGTABLE)
    (t,) = paper.tables
    assert t.columns == ["UT Date", "Frequency (GHz)", "Flux Density (mJy)"]
    assert [r[0] for r in t.rows] == ["(E1) 2013 Dec 29", "2015 May 10.53", "May 10.55"]

    plan = heuristic.plan(paper.tables, "X", ["X"])
    docs, report = build_documents(paper.tables, plan, "2099ApJ...1....1X", _resolve)
    assert report.rows_built == 3 and not report.rows_skipped
    assert [d for d, _ in _rows(docs[0])] == [56655.0, 57152.53, 57152.55]
    methods = [p.get("method", "") for p in docs[0]["photometry"][0]["provenance"]]
    assert any("take it from the nearest row above" in m for m in methods)


_NO_EVIDENCE = {"quote": None, "location": None}


def _radio(col, ghz, date_column=None):
    return {
        "value_column": col,
        "date_column": date_column,
        "error_column": None,
        "filter": None,
        "filter_column": None,
        "frequency_ghz": ghz,
        "frequency_column": None,
        "energy_band_kev": None,
        "unit": "mJy",
        "unit_scale": None,
        "mag_system": "AB",
        "mag_system_basis": None,
        "mag_system_evidence": _NO_EVIDENCE,
        "mag_system_reason": None,
        "obs_type": "radio",
    }


def _paired_plan(paper):
    """VLASS: value column 2 with MJDs in column 3; RACS: column 4"""
    plan = heuristic.plan(paper.tables, "Radio", [])
    t = plan["tables"][0]
    t.update(
        use=True,
        object_column=0,
        date_column=3,
        date_format="mjd",
        measurements=[_radio(2, 3.0), _radio(4, 1.367)],
    )
    plan["objects"] = [
        {
            "name": name,
            "aliases": [],
            "ra": None,
            "dec": None,
            "coord_evidence": _NO_EVIDENCE,
            "redshift": None,
            "redshift_evidence": _NO_EVIDENCE,
            "classification": None,
            "classification_evidence": _NO_EVIDENCE,
            "discovery_date": date,
            "discovery_evidence": _NO_EVIDENCE,
        }
        for name, date in (("J0111", "2020-01-01"), ("J0936", "2019-05-01"))
    ]
    return plan, t


@pytest.mark.parametrize("reference", ["column", "discovery"])
def test_phase_reference_per_row(tmp_path, reference):
    paper = _paper(tmp_path, PAIRED)
    plan, t = _paired_plan(paper)
    # RACS counts days (column 5) from each object's discovery: the date in
    # column 1, or the discovery_date of the object
    t.update(
        measurements=[_radio(4, 1.367)],
        date_column=5,
        date_format="phase",
        phase_reference=reference,
        date_reference_column=1 if reference == "column" else None,
    )
    docs, report = build_documents(paper.tables, plan, "2099ApJ...1....1X", _resolve)
    got = {d["name"]["default_name"]: _rows(d) for d in docs}
    assert got == {"J0111": [(58949.0, 3.4)], "J0936": [(58614.5, 3.7)]}
    methods = [p.get("method", "") for p in docs[0]["photometry"][0]["provenance"]]
    assert any("days) +" in m for m in methods)


def test_per_measurement_date_column(tmp_path):
    paper = _paper(tmp_path, PAIRED)
    plan, t = _paired_plan(paper)
    # VLASS uses the table's MJD column; RACS gets its own (here a phase column
    # read as MJD would be wrong, so point it at the VLASS MJDs to test routing)
    t["measurements"] = [_radio(2, 3.0), _radio(4, 1.367, date_column=3)]
    docs, report = build_documents(paper.tables, plan, "2099ApJ...1....1X", _resolve)
    got = {d["name"]["default_name"]: _rows(d) for d in docs}
    # J0111 has no VLASS date, so its RACS value has no date either
    assert report.rows_skipped["unparsed date"] == 1
    assert got["J0936"] == [(58619.0, 3.7), (58619.0, 4.2)]


def test_value_with_two_error_terms():
    m = parse_measurement("552±28±11.04")
    assert (m.value, m.err, m.extra_errors) == (552.0, 28.0, (11.04,))


def test_phase_from_discovery_date_looked_up_in_tns(tmp_path):
    paper = _paper(tmp_path, PAIRED)
    plan, t = _paired_plan(paper)
    for o in plan["objects"]:
        o["discovery_date"] = None  # the paper does not give them
    t.update(
        measurements=[_radio(4, 1.367)],
        date_column=5,
        date_format="phase",
        phase_reference="discovery",
    )

    def resolve(name):
        return _resolve(name) | {
            "discovery_mjd": 58000.25,
            "discovery_reference": ["TNS"],
        }

    docs, report = build_documents(paper.tables, plan, "2099ApJ...1....1X", resolve)
    got = {d["name"]["default_name"]: _rows(d) for d in docs}
    assert got == {"J0111": [(58100.25, 3.4)], "J0936": [(58010.75, 3.7)]}
    methods = [p.get("method", "") for p in docs[0]["photometry"][0]["provenance"]]
    assert any("discovery date (from TNS)" in m for m in methods)

    # without a discovery date anywhere, the rows are skipped and reported
    docs, report = build_documents(paper.tables, plan, "2099ApJ...1....1X", _resolve)
    assert report.rows_skipped["no reference epoch"] == 2


def test_radio_correction_flags_default_false(tmp_path):
    paper = _paper(tmp_path, PAIRED)
    plan, t = _paired_plan(paper)
    t["flags"]["corr_host"] = {
        "value": True,
        "evidence": {"quote": "stated", "location": "ms.tex:1"},
    }
    docs, _ = build_documents(paper.tables, plan, "2099ApJ...1....1X", _resolve)
    ds = docs[0]["photometry"][0]
    assert ds["obs_type"] == "radio"
    assert ds["corr_host"] is True  # stated by the paper: kept
    for k in ("corr_av", "corr_hostav", "corr_k", "corr_s"):
        assert ds[k] is False
    conv = [p for p in ds["provenance"] if p.get("source") == "otterbot convention"]
    assert sorted(p["field"] for p in conv) == [
        "corr_av",
        "corr_hostav",
        "corr_k",
        "corr_s",
    ]


def test_survey_prefix_does_not_split_an_object(tmp_path):
    paper = _paper(tmp_path, PAIRED)
    plan, t = _paired_plan(paper)
    for o in plan["objects"]:
        o["name"] = "VAST " + o["name"] + "48.1-025539"
    paper.tables[0].rows[0][0] = "J011148.1-025539"
    paper.tables[0].rows[1][0] = "J093634.7-054755"
    plan["objects"][1]["name"] = "VAST J093634.7-054755"
    docs, _ = build_documents(paper.tables, plan, "2099ApJ...1....1X", _resolve)
    # one document per object; before, "VAST J0936..." from the plan and
    # "J0936..." from the table were two
    assert len(docs) == 2
    j0936 = [d for d in docs if "093634" in d["name"]["default_name"]]
    assert len(j0936) == 1 and j0936[0].get("photometry")
    aliases = {x["value"] for x in j0936[0]["name"]["alias"]}
    assert "VAST J093634.7-054755" in aliases  # the plan's name is kept


@pytest.mark.parametrize(
    "cell, new",
    [
        ("This work", True),
        ("ATLAS (This work)", True),
        (", re-reduced in this work", True),
        ("TW", True),
        ("PS", False),
        ("P48 (TNS)", False),
        ("Smith et al. 2020", False),
        ("networks", False),
    ],
)
def test_this_work_sources(cell, new):
    from otterbot.build import _THIS_WORK

    assert bool(_THIS_WORK.search(cell)) is new


def test_position_from_designation_when_nothing_else(tmp_path):
    from otterbot.build import _coord_from_designation

    c = _coord_from_designation(
        ["J2344", "eRASSt J234402.9-352640"], "2024MNRAS.528.7123G"
    )
    assert abs(c["ra"] - 356.01208) < 1e-4 and abs(c["dec"] + 35.44444) < 1e-4
    assert c["provenance"][0]["status"] == "derived"
    assert _coord_from_designation(["CNSS J0019+00", "AT2019dsg"], "x") is None

    paper = _paper(tmp_path, PAIRED)
    plan, t = _paired_plan(paper)
    plan["objects"][1]["aliases"] = ["VAST J093634.7-054755"]
    docs, report = build_documents(
        paper.tables, plan, "2099ApJ...1....1X", lambda n: None
    )
    assert [d["name"]["default_name"] for d in docs] == ["J0936"]
    assert any("designation" in w for w in report.needs_human)


def test_log_values_become_linear(tmp_path):
    tex = r"""
\documentclass{aastex631}
\begin{document}
\begin{deluxetable}{lcc}
\tablecaption{XMM-Newton observations}
\tablehead{\colhead{Source} & \colhead{MJD} & \colhead{log F_X}}
\startdata
\multirow{2}*{AT2018zr} & 58220 & $-13.5^{+0.1}_{-0.1}$ \\
 & 58241 & $<-14$ \\
\enddata
\end{deluxetable}
\end{document}
"""
    paper = _paper(tmp_path, tex)
    assert paper.tables[0].rows[0][0] == "AT2018zr"
    plan, t = _paired_plan(paper)
    plan["objects"] = []
    t.update(
        object_column=0,
        date_column=1,
        measurements=[
            _radio(2, None)
            | {
                "obs_type": "xray",
                "energy_band_kev": [0.3, 10.0],
                "unit": "dex(erg / (s cm2))",
            }
        ],
    )
    docs, report = build_documents(paper.tables, plan, "2099ApJ...1....1X", _resolve)
    ds = docs[0]["photometry"][0]
    assert ds["raw"][0] == pytest.approx(10**-13.5)
    assert ds["raw_err"][0] == pytest.approx((10**-13.4 - 10**-13.6) / 2)
    assert ds["raw"][1] == pytest.approx(1e-14) and ds["upperlimit"][1] is True
    assert ds["raw_units"][0] == "erg / (s cm2)"
    assert any("log10" in p.get("method", "") for p in ds["provenance"])
