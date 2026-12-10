import io
import tarfile

import pytest

from otterbot import heuristic
from otterbot.arxiv import safe_extract
from otterbot.build import build_documents
from otterbot.filters import normalize_band
from otterbot.latex import clean, read_paper
from otterbot.values import parse_date, parse_measurement

TEX = r"""
\documentclass{aastex631}
\newcommand{\at}{AT\,2099abc}
\begin{document}
\title{Radio and optical observations of \at}
We observed \at\ with the VLA. % a comment with & and \\
All photometry is corrected for Galactic extinction.

\begin{deluxetable}{lccc}
\tablecaption{Radio observations of \at}
\label{tab:radio}
\tablehead{\colhead{Date} & \colhead{$\nu$} & \colhead{$F_\nu$} \\
\colhead{(UTC)} & \colhead{(GHz)} & \colhead{(mJy)}}
\startdata
2099 May 24 & 5 & $0.09\pm 0.01$ \\
 & 10 & $0.47\substack{+0.06 \\ -0.09}$ \\
2099 May 29.5 & 5 & $<0.03$ \\
\enddata
\tablecomments{Upper limits are 3$\sigma$.}
\end{deluxetable}

\begin{table}
\caption{Optical photometry}
\begin{tabular}{lccc}
\toprule
MJD & $g$ & $r$ & Ref \\
\midrule
\multicolumn{4}{c}{AT2099abc} \\
60000.1 & 18.50(3) & 18.20 $\pm$ 0.02 & this work \\
60001.2 & $>$20.1 & \nodata & this work \\
59990.0 & 19.0 & 19.1 & 1 \\
\bottomrule
\end{tabular}
\end{table}
\end{document}
"""


@pytest.fixture
def paper(tmp_path):
    (tmp_path / "ms.tex").write_text(TEX)
    return read_paper(tmp_path)


def test_read_paper_tables(paper):
    assert [t.id for t in paper.tables] == ["T1", "T2"]
    radio, optical = paper.tables
    assert radio.caption == "Radio observations of AT 2099abc"
    assert radio.columns == ["Date (UTC)", "ν (GHz)", "F_ν (mJy)"]
    assert radio.rows[1] == ["", "10", "0.47 +0.06 /-0.09"]
    assert "3σ" in radio.notes
    assert optical.columns[:3] == ["MJD", "g", "r"]
    assert optical.groups == ["AT2099abc"] * 3


def test_text_has_line_numbers_and_no_comments(paper):
    assert "main.tex" not in paper.text  # file name is ms.tex
    assert (
        "ms.tex:7: All photometry is corrected for Galactic extinction." in paper.text
    )
    assert "a comment" not in paper.text


def test_clean():
    assert clean(r"$18.5^{+0.1}_{-0.2}$") == "18.5 +0.1/-0.2"
    assert clean(r"52$^{\dagger*}$") == "52"
    assert clean(r"\textbf{V}") == "V"


@pytest.mark.parametrize(
    "cell,value,err,upper,lower",
    [
        ("0.09± 0.01", 0.09, 0.01, False, False),
        ("<0.05", 0.05, None, True, False),
        (">19.5", 19.5, None, False, True),
        ("18.52(3)", 18.52, 0.03, False, False),
        ("18.5 +0.1/-0.2", 18.5, 0.15, False, False),
        ("1.2×10^-14 ± 3×10^-15", 1.2e-14, 3e-15, False, False),
    ],
)
def test_parse_measurement(cell, value, err, upper, lower):
    m = parse_measurement(cell)
    assert m.value == pytest.approx(value)
    assert (m.err is None and err is None) or m.err == pytest.approx(err)
    assert (m.upperlimit, m.lowerlimit) == (upper, lower)


def test_parse_measurement_empty():
    assert parse_measurement("—") is None
    assert parse_measurement("") is None


def test_parse_date():
    assert parse_date("2019 May 24.46", "ymd_text") == pytest.approx(58627.46)
    assert parse_date("2458627.5", "jd") == pytest.approx(58627.0)
    assert parse_date("55", "phase", 58572.0) == pytest.approx(58627.0)
    assert parse_date("55", "phase", None) is None


def test_normalize_band():
    assert normalize_band("ZTF-g") == "g"
    assert normalize_band("uvw1") == "UVW1"
    assert normalize_band("b", "Swift/UVOT") == "B_UVOT"
    assert normalize_band("nonsense") is None
    # bands OTTER's own filter table knows, such as JWST NIRCam
    assert normalize_band("F150W") == "F150W"
    assert normalize_band("JWST f444w") == "F444W"
    assert normalize_band("W1") == "W1"  # still WISE, not OTTER's UVOT W1


def test_heuristic_plan_and_build(paper):
    objs = heuristic.objects_from_title("Radio and optical observations of AT 2099abc")
    assert objs == ["AT2099abc"]
    plan = heuristic.plan(paper.tables, "", objs)
    radio, optical = plan["tables"]
    assert radio["use"] and radio["date_format"] == "ymd_text"
    assert optical["use"] and optical["reference_column"] == 3

    def resolve(name):
        return dict(
            default_name="2099abc",
            aliases=["AT2099abc"],
            ra_deg=10.0,
            dec_deg=-5.0,
            reference=["TNS"],
            in_otter=False,
            source="TNS",
            matched_name=name,
        )

    docs, report = build_documents(paper.tables, plan, "2099TEST....1A", resolve)
    assert len(docs) == 1
    from otter.schema import OtterSchema

    OtterSchema.model_validate(docs[0])
    phot = {p["obs_type"]: p for p in docs[0]["photometry"]}

    # radio: carry-down date, asymmetric error, upper limit
    r = phot["radio"]
    assert r["raw"] == [0.09, 0.47, 0.03]
    assert r["date"][:2] == [pytest.approx(r["date"][0])] * 2
    assert r["upperlimit"] == [False, False, True]
    assert r["filter_key"] == ["5.0GHz", "10.0GHz", "5.0GHz"]

    # optical: wide table, literature row skipped, '>' mag is an upper limit,
    # system assumed (AB for g/r) and recorded as derived provenance
    o = phot["uvoir"]
    assert o["raw"] == [18.5, 18.2, 20.1]
    assert o["upperlimit"] == [False, False, True]
    assert set(o["raw_units"]) == {"mag(AB)"}
    assert report.rows_skipped["literature row"] == 2
    assert any(
        p["field"] == "raw_units" and p["status"] == "derived" for p in o["provenance"]
    )


def _tar(members):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data, kind in members:
            ti = tarfile.TarInfo(name)
            if kind == "file":
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
            else:
                ti.type = tarfile.SYMTYPE
                ti.linkname = data
                tf.addfile(ti)
    return buf.getvalue()


def test_safe_extract_skips_unsafe_members(tmp_path):
    blob = _tar(
        [
            ("ms.tex", b"hello", "file"),
            ("../evil.tex", b"x", "file"),
            ("/abs.tex", b"x", "file"),
            ("link.tex", "/etc/passwd", "link"),
            ("fig.png", b"\x89PNG", "file"),
        ]
    )
    dest = tmp_path / "src"
    written = safe_extract(blob, dest)
    assert [p.name for p in written] == ["ms.tex"]
    assert not (tmp_path / "evil.tex").exists()
    assert not (dest / "link.tex").exists()


def test_safe_extract_single_gzipped_file(tmp_path):
    import gzip

    written = safe_extract(gzip.compress(b"\\documentclass{x}"), tmp_path / "s")
    assert written[0].read_text() == "\\documentclass{x}"


def test_input_files_from_a_relative_directory(tmp_path, monkeypatch):
    src = tmp_path / "src"
    (src / "tables").mkdir(parents=True)
    (src / "ms.tex").write_text(
        "\\documentclass{aastex631}\n\\begin{document}\nIntro.\n"
        "\\input{tables/radio}\n\\input{../outside}\n\\end{document}\n"
    )
    (src / "tables" / "radio.tex").write_text(
        "\\begin{table}\\caption{Radio}\\begin{tabular}{cc}\n"
        "MJD & Flux (mJy) \\\\\n58000 & 1.0 \\\\\n\\end{tabular}\\end{table}\n"
    )
    (tmp_path / "outside.tex").write_text("secret text\n")
    monkeypatch.chdir(tmp_path)
    paper = read_paper("src")
    assert [t.caption for t in paper.tables] == ["Radio"]
    assert paper.tables[0].source == "tables/radio.tex"
    assert "secret" not in paper.text


def test_unit_scale_from_header():
    from otterbot.heuristic import _unit_from_header

    assert _unit_from_header("flux (1e-13 erg / (s cm2))") == (
        "erg / (s cm2)",
        1e-13,
        None,
    )
    assert _unit_from_header("Flux (10^-14 erg s^-1 cm^-2)")[1] == 1e-14
    assert _unit_from_header("F (mJy)") == ("mJy", None, None)


def test_parse_coord_latex_minus():
    from otterbot.build import _parse_coord

    for dec in ("--44:51:53.5", "−44:51:53.5", "$-$44:51:53.5"):
        sc = _parse_coord("22:50:16.1", dec)
        assert abs(sc.dec.deg + 44.8649) < 1e-3


def test_uvot_band_wavelengths():
    from otterbot.filters import band_wavelength_nm

    for raw in ("U", "B", "V"):
        key = normalize_band(raw, "UVOT")
        assert key == f"{raw}_UVOT"
        assert band_wavelength_nm(key, "UVOT") == band_wavelength_nm(raw, "UVOT")
        assert band_wavelength_nm(key) is not None


def test_coordinates_in_astronomical_notation():
    from otterbot.build import _parse_coord

    # the forms CNSS J0019+00's paper uses, after LaTeX cleaning
    assert clean(r"$+00^\circ35'27''$") == "+00°35'27''"
    sc = _parse_coord("00h19m47s.3", "+00°35'27''")
    assert abs(sc.ra.deg - 4.94708) < 1e-4 and abs(sc.dec.deg - 0.59083) < 1e-4
    sc = _parse_coord("00:19:47.33", "+00°35'26''.81")
    assert abs(sc.dec.deg - 0.590781) < 1e-5


def test_swift_band_names_with_telescope_hint():
    from otterbot.filters import band_wavelength_nm

    assert normalize_band("W1", "Swift") == "UVW1"
    assert normalize_band("M2", "Swift UVOT") == "UVM2"
    assert normalize_band("U", "Swift") == "U_UVOT"
    assert normalize_band("W1", "WISE") == "W1"
    assert normalize_band("W1") == "W1"
    assert band_wavelength_nm("W2", "Swift") < 300


def test_wavelengths_follow_otter_except_wise():
    from otter.util import FILTER_MAP_WAVE

    from otterbot.filters import band_wavelength_nm

    assert band_wavelength_nm("UVW2", "Swift") == FILTER_MAP_WAVE["UVW2"]
    assert band_wavelength_nm("W2", "Swift") == FILTER_MAP_WAVE["UVW2"]
    assert band_wavelength_nm("I") == FILTER_MAP_WAVE["I"]
    assert band_wavelength_nm("W2", "WISE") > 4000  # WISE W2, not OTTER's UVW2


def test_find_abstract_aastex_and_aanda():
    from otterbot.latex import find_abstract

    aastex = "\\begin{abstract}\nWe present \\at\\ radio\n data.\n\\end{abstract}"
    assert (
        find_abstract(aastex, {"at": "AT2099abc"}) == "We present AT2099abc radio data."
    )
    aanda = "\\abstract\n {}\n {Aims here.}\n {Methods {nested}.}\n\\keywords{x}"
    assert find_abstract(aanda, {}) == "Aims here. Methods nested."
    assert find_abstract("no abstract here", {}) == ""


SECTIONED_TEX = r"""
\documentclass{aastex631}
\begin{document}
\title{AT 2099abc}
\begin{abstract}
We present radio data.
\end{abstract}
\section{Introduction} \label{sec:intro}
Transients are interesting.
\section{Observations and Data Reduction}
We observed with the VLA.
\subsection{Radio}
Fluxes are in mJy.
\begin{deluxetable}{lc}
\tablecaption{Radio fluxes}
\tablehead{\colhead{MJD} & \colhead{F}}
\startdata
60000 & 1.0 \\
\enddata
\end{deluxetable}
\section{Results}
It is bright.
\section{Light curve analysis}
It fades.
\section{Discussion}
It is a TDE.
\section{Conclusions}
We are done.
\begin{thebibliography}{}
\bibitem{a} Author A. 2020, ApJ, 1, 1
\end{thebibliography}
\appendix
\section{Observing log}
Weather was fine.
\end{document}
"""


def test_sections_kinds_and_tables(tmp_path):
    (tmp_path / "ms.tex").write_text(SECTIONED_TEX)
    paper = read_paper(tmp_path)
    got = [(s.kind, s.title) for s in paper.sections]
    assert got == [
        ("tables", ""),
        ("front", ""),
        ("intro", "Introduction"),
        ("methods", "Observations and Data Reduction"),
        ("results", "Results"),
        ("analysis", "Light curve analysis"),
        ("discussion", "Discussion"),
        ("conclusions", "Conclusions"),
        ("references", ""),
        ("appendix", "Observing log"),
    ]
    by_kind = {s.kind: s for s in paper.sections}
    # the table is moved out of the methods section, which keeps its subsection
    assert "Radio fluxes" in by_kind["tables"].text
    assert "Radio fluxes" not in by_kind["methods"].text
    assert "ms.tex:13: Fluxes are in mJy." in by_kind["methods"].text
    assert "Author A." in by_kind["references"].text
    # every section line is a line of the full text, which keeps document order
    for s in paper.sections:
        for line in s.text.splitlines():
            assert line in paper.text.splitlines()
