from otterbot.datafiles import read_datafiles
from otterbot.latex import read_paper
from otterbot.verify import TextIndex

MRT = """Title: Observations of AT 2099abc
Authors: Doe J.
Table: Photometry of AT 2099abc
================================================================================
Byte-by-byte Description of file: phot_mr.txt
--------------------------------------------------------------------------------
   Bytes Format Units   Label   Explanations
--------------------------------------------------------------------------------
   1-  9 F9.3   d       MJD     Modified Julian Date
  11- 11 A1     ---     Filter  Photometric filter
      13 A1     ---   l_mag     Upper limit flag on mag
  15- 19 F5.2   mag     mag     AB magnitude (1)
  21- 24 F4.2   mag   e_mag     [?] Uncertainty in mag
--------------------------------------------------------------------------------
Note (1): Magnitudes have not been corrected for Galactic extinction.
--------------------------------------------------------------------------------
58000.123 g   18.20 0.05
58001.456 r > 19.50
"""


def test_mrt_csv_and_headerless(tmp_path):
    (tmp_path / "anc").mkdir()
    (tmp_path / "anc" / "phot_mr.txt").write_text(MRT)
    (tmp_path / "radio.csv").write_text("mjd,freq_ghz,flux_mjy,err\n58000,6,1.2,0.1\n")
    (tmp_path / "lc.dat").write_text("58000 1.2 0.1\n58001 1.3 0.1\n")
    tables, text = read_datafiles(tmp_path)
    assert [t.id for t in tables] == ["M1", "M2"]
    mrt, radio = tables
    assert mrt.caption == "Photometry of AT 2099abc"
    assert mrt.columns[2].startswith("mag (mag)")
    assert mrt.rows == [
        ["58000.123", "g", "18.2", "0.05"],
        ["58001.456", "r", ">19.5", ""],
    ]
    assert "not been corrected for Galactic extinction" in mrt.notes
    assert radio.columns == ["mjd", "freq_ghz", "flux_mjy", "err"]

    # the MRT notes are citable text
    paper = read_paper(tmp_path)
    loc = TextIndex(paper.text).find(
        "Magnitudes have not been corrected for Galactic extinction."
    )
    assert loc == "anc/phot_mr.txt:15"
