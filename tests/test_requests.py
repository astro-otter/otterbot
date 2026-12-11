"""Paper requests from the OTTER website: ledger statuses and the requests command"""

import copy
import datetime
import json

import pytest

from otterbot import __main__ as cli
from otterbot import ledger as ledger_mod
from otterbot import pipeline
from otterbot.ads import ADS, Paper
from otterbot.config import Settings
from otterbot.ledger import ArangoLedger, FileLedger

from .test_ads import FakeSession
from .test_parsing import TEX
from .test_pipeline import _resolve

TDE = Paper(
    bibcode="2099ApJ...900....1X",
    arxiv_id="9905.00001",
    title="Radio and optical observations of the TDE AT 2099abc",
    abstract="We present VLA observations of the tidal disruption event.",
    refereed=True,
    first_author="Doe, J.",
)


class FakeADS:
    def __init__(self, papers, discovered=()):
        self.papers = {p.arxiv_id: p for p in papers}
        self.discovered = list(discovered)
        self.asked = []

    def by_arxiv(self, ids):
        self.asked.append(list(ids))
        return {i: self.papers[i] for i in ids if i in self.papers}

    def new_refereed_transient_papers(self, since, until=None):
        return self.discovered


def _entry(arxiv_id, status, created="2099-01-01T00:00:00+00:00", history=None):
    """A ledger entry as otter-web writes it"""
    steps = history or ["requested"] + (
        ["request_approved"] if status != "requested" else []
    )
    if status not in steps:
        steps = steps + [status]
    return {
        "_key": arxiv_id,
        "arxiv_id": arxiv_id,
        "bibcode": "2099ApJ...900....1X",
        "title": "A paper",
        "refereed": True,
        "status": status,
        "history": [{"status": s, "at": created, "by": "admin"} for s in steps],
        "updated": created,
        "request": {
            "submitted_text": arxiv_id,
            "paper": {"arxiv_id": arxiv_id, "bibcode": "2099ApJ...900....1X"},
            "created": created,
            "decided_by": "admin",
        },
    }


def _ledger(tmp_path, *entries):
    path = tmp_path / "ledger.json"
    path.write_text(json.dumps({e["_key"]: e for e in entries}))
    return FileLedger(path)


@pytest.fixture
def source(tmp_path, monkeypatch):
    src = tmp_path / "src"
    src.mkdir()
    (src / "ms.tex").write_text(TEX)
    monkeypatch.setattr(pipeline, "fetch_paper", lambda *a: (src, []))
    return src


def _run(tmp_path, ledger, ads, upload=None):
    return pipeline.run_requests(
        Settings(work_dir=tmp_path / "work"), ads, ledger, _resolve, upload=upload
    )


# --- ADS ----------------------------------------------------------------------


def test_by_arxiv_prefers_the_refereed_record():
    docs = [
        {"bibcode": "2099ApJ...900....1X", "identifier": ["arXiv:9905.00001"],
         "title": ["T"], "property": ["REFEREED"]},
        {"bibcode": "2099arXiv990500001X", "identifier": ["arXiv:9905.00001"],
         "title": ["T"], "property": []},
    ]
    found = ADS("tok", session=FakeSession(docs)).by_arxiv(["9905.00001"])
    assert found["9905.00001"].bibcode == "2099ApJ...900....1X"

