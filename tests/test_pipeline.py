import datetime

from otterbot import pipeline
from otterbot.ads import Paper
from otterbot.config import Settings
from otterbot.ledger import FileLedger

from .test_parsing import TEX


class FakeADS:
    def __init__(self, papers):
        self.papers = papers

    def new_refereed_transient_papers(self, since, until=None):
        return self.papers


def _resolve(name):
    return {
        "default_name": "2099abc",
        "aliases": ["AT2099abc"],
        "ra_deg": 10.0,
        "dec_deg": -5.0,
        "reference": ["TNS"],
        "in_otter": False,
        "source": "TNS",
        "matched_name": name,
    }


def test_run_end_to_end(tmp_path, monkeypatch):
    src = tmp_path / "src"
    src.mkdir()
    (src / "ms.tex").write_text(TEX)
    monkeypatch.setattr(pipeline, "fetch_paper", lambda *a: (src, []))

    papers = [
        Paper(
            bibcode="2099ApJ...900....1X",
            arxiv_id="9905.00001",
            title="Radio and optical observations of the TDE AT 2099abc",
            abstract="We present VLA observations of the tidal disruption event.",
            refereed=True,
            first_author="Doe, J.",
        ),
        Paper(
            bibcode="2099ApJ...900....2Y",
            arxiv_id="9905.00002",
            title="Simulations of tidal disruption events",
            abstract="We model the disruption with hydrodynamics.",
            refereed=True,
        ),
    ]
    settings = Settings(work_dir=tmp_path / "work")
    ledger = FileLedger(tmp_path / "ledger.json")
    uploaded = []

    def upload(doc):
        uploaded.append(doc)
        return f"key{len(uploaded)}"

    out = pipeline.run(
        settings,
        FakeADS(papers),
        ledger,
        _resolve,
        datetime.date(2099, 1, 1),
        upload=upload,
    )
    assert out["ledger"] == {"uploaded": 1, "rejected_triage": 1}
    e = ledger.get("9905.00001")
    assert e["vetting_keys"] == ["key1"] and e["n_rows"] > 0
    doc = uploaded[0]
    assert doc["name"]["default_name"] == "2099abc"
    assert all("provenance" in p for p in doc["photometry"])
    assert (settings.work_dir / "out" / "9905.00001" / "000.json").exists()

    # a second run skips both papers
    uploaded.clear()
    pipeline.run(
        settings,
        FakeADS(papers),
        ledger,
        _resolve,
        datetime.date(2099, 1, 1),
        upload=upload,
    )
    assert uploaded == []

    # processed again (here: marked failed by hand), its earlier upload is replaced
    ledger.upsert("9905.00001", status="failed")
    discarded = []
    pipeline.run(
        settings,
        FakeADS(papers),
        ledger,
        _resolve,
        datetime.date(2099, 1, 1),
        upload=lambda doc: "key-new",
        discard=lambda keys: discarded.extend(keys) or keys,
    )
    assert discarded == ["key1"]
    assert ledger.get("9905.00001")["vetting_keys"] == ["key-new"]


def test_failure_is_recorded_and_retried(tmp_path, monkeypatch):
    def boom(*a):
        raise OSError("arXiv down")

    monkeypatch.setattr(pipeline, "fetch_paper", boom)
    p = Paper("2099ApJ...900....1X", "9905.00001", "AT 2099abc", "", True)
    ledger = FileLedger(tmp_path / "ledger.json")
    pipeline.run(
        Settings(work_dir=tmp_path),
        FakeADS([p]),
        ledger,
        _resolve,
        datetime.date(2099, 1, 1),
    )
    e = ledger.get("9905.00001")
    assert e["status"] == "failed" and "arXiv down" in e["error"]
    assert ledger.needs_reprocessing("9905.00001", None)


def test_validate_lists_each_failing_field():
    err = pipeline.validate(
        {
            "name": {"default_name": "x"},
            "filter_alias": [
                {
                    "filter_key": "U_UVOT",
                    "filter_name": "U_UVOT",
                    "wave_eff": None,
                    "wave_units": "nm",
                }
            ],
        }
    )
    assert "filter_alias.0.wave_eff" in err


def test_user_agent_carries_the_contact_address(monkeypatch):
    monkeypatch.delenv("OTTERBOT_CONTACT_EMAIL", raising=False)
    assert "mailto" not in Settings().user_agent
    monkeypatch.setenv("OTTERBOT_CONTACT_EMAIL", "ops@example.org")
    assert Settings().user_agent.endswith("; mailto:ops@example.org)")


def test_claude_triage_gets_the_source_abstract_not_the_ads_one(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "ms.tex").write_text(
        TEX.replace(
            "\\begin{document}",
            "\\begin{document}\n\\begin{abstract}From the arXiv source.\\end{abstract}",
            1,
        )
    )
    asked = []

    class Model:
        def ask(self, system, user, schema, max_tokens):
            asked.append(user)
            return {}

    paper = Paper(
        bibcode="b",
        arxiv_id="9905.00003",
        title="T",
        abstract="From ADS.",
        refereed=True,
    )
    pipeline._process_source(paper, src, _resolve, None, Model())
    assert "From the arXiv source." in asked[0] and "From ADS." not in asked[0]


def test_a_paper_with_no_photometry_rows_is_not_uploaded(tmp_path, monkeypatch):
    src = tmp_path / "src"
    src.mkdir()
    (src / "ms.tex").write_text(TEX)
    # every row is skipped, but the object itself could still be built
    real = pipeline.build_documents

    def no_rows(*a, **kw):
        docs, report = real(*a, **kw)
        report.rows_built = 0
        report.needs_human.append("10 rows skipped: unknown band 'F150W'")
        return [{k: v for k, v in d.items() if k != "photometry"} for d in docs], report

    monkeypatch.setattr(pipeline, "build_documents", no_rows)
    paper = Paper(
        bibcode="b",
        arxiv_id="9905.00004",
        title="Radio and optical observations of the TDE AT 2099abc",
        abstract="We present VLA observations of the tidal disruption event.",
        refereed=True,
    )
    res = pipeline._process_source(paper, src, _resolve, None, None)
    assert res.status == "needs_human" and res.docs == []
    assert "10 rows skipped: unknown band 'F150W'" in res.warnings
