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


# --- ledger ---------------------------------------------------------------------


def test_request_statuses_are_known_and_not_processed_yet(tmp_path):
    assert ledger_mod.REQUEST_STATUSES <= ledger_mod.STATUSES
    led = _ledger(
        tmp_path,
        _entry("9905.00001", "requested"),
        _entry("9905.00002", "request_declined", history=["requested"]),
        _entry("9905.00003", "request_approved"),
    )
    for i in ("9905.00001", "9905.00002", "9905.00003"):
        assert led.needs_reprocessing(i, None)


def test_upsert_keeps_what_otter_web_wrote(tmp_path):
    led = _ledger(tmp_path, _entry("9905.00001", "request_approved"))
    led.upsert("9905.00001", status="candidate")
    e = led.get("9905.00001")
    assert e["request"]["decided_by"] == "admin"
    assert [h["status"] for h in e["history"]] == [
        "requested",
        "request_approved",
        "candidate",
    ]


def test_requests_to_run(tmp_path):
    weekly = _entry("9905.00007", "request_approved")
    del weekly["request"]
    led = _ledger(
        tmp_path,
        _entry("9905.00001", "request_approved", created="2099-01-02T00:00:00+00:00"),
        _entry("9905.00002", "requested"),
        _entry("9905.00003", "request_declined", history=["requested"]),
        _entry("9905.00004", "request_approved", created="2099-01-01T00:00:00+00:00"),
        # already run once: not again
        _entry("9905.00005", "failed"),
        _entry("9905.00006", "candidate"),
        weekly,
        _entry("9905.00009", "uploaded"),
    )
    assert [e["_key"] for e in led.requests_to_run()] == ["9905.00004", "9905.00001"]


# --- the requests command -------------------------------------------------------


def test_an_approved_request_is_processed_and_uploaded(tmp_path, source):
    led = _ledger(tmp_path, _entry("9905.00001", "request_approved"))
    uploaded = []
    out = _run(
        tmp_path,
        led,
        FakeADS([TDE]),
        upload=lambda d: uploaded.append(d) or f"key{len(uploaded)}",
    )
    assert out["ledger"] == {"uploaded": 1}
    e = led.get("9905.00001")
    assert e["vetting_keys"] == ["key1"]
    assert e["request"]["decided_by"] == "admin"
    assert [h["status"] for h in e["history"]][-2:] == ["candidate", "uploaded"]

    # done: the next run has nothing to do and does not ask ADS
    ads = FakeADS([TDE])
    _run(tmp_path, led, ads, upload=lambda d: "x")
    assert ads.asked == []


def test_nothing_to_do_without_approved_requests(tmp_path):
    led = _ledger(tmp_path, _entry("9905.00001", "requested"))
    ads = FakeADS([TDE])
    out = _run(tmp_path, led, ads)
    assert ads.asked == [] and out["ledger"] == {"requested": 1}


def test_a_paper_ads_does_not_know_fails(tmp_path):
    led = _ledger(tmp_path, _entry("9905.00001", "request_approved"))
    _run(tmp_path, led, FakeADS([]))
    e = led.get("9905.00001")
    assert e["status"] == "failed" and "no record" in e["error"]


def test_a_failing_request_is_run_only_once(tmp_path, monkeypatch):
    calls = []

    def boom(*a):
        calls.append(1)
        raise OSError("arXiv down")

    monkeypatch.setattr(pipeline, "fetch_paper", boom)
    led = _ledger(tmp_path, _entry("9905.00001", "request_approved"))
    for _ in range(3):
        _run(tmp_path, led, FakeADS([TDE]))
    assert len(calls) == 1
    e = led.get("9905.00001")
    assert e["status"] == "failed" and e["error"] == "OSError: arXiv down"
    assert "boom" in e["traceback"]


def test_a_request_that_runs_out_of_budget_fails(tmp_path, monkeypatch):
    def broke(*a):
        raise pipeline.BudgetExceeded("run token budget of 100 used (120)")

    monkeypatch.setattr(pipeline, "fetch_paper", broke)
    led = _ledger(
        tmp_path,
        _entry("9905.00001", "request_approved", created="2099-01-01T00:00:00+00:00"),
        _entry("9905.00002", "request_approved", created="2099-01-02T00:00:00+00:00"),
    )
    other = Paper(**{**vars(TDE), "arxiv_id": "9905.00002"})
    _run(tmp_path, led, FakeADS([TDE, other]))
    e = led.get("9905.00001")
    assert e["error"] == "BudgetExceeded: run token budget of 100 used (120)"
    assert e["status"] == "failed" and "broke" in e["traceback"]
    # the run stopped there: the next request waits for the next run
    assert led.get("9905.00002")["status"] == "request_approved"
    assert [e["_key"] for e in led.requests_to_run()] == ["9905.00002"]


def test_old_style_arxiv_ids_are_looked_up_as_written(tmp_path, source):
    e = _entry("astro-ph_0601001", "request_approved")
    e["arxiv_id"] = "astro-ph_0601001"
    e["request"]["paper"]["arxiv_id"] = "astro-ph/0601001"
    led = _ledger(tmp_path, e)
    old = Paper(**{**vars(TDE), "arxiv_id": "astro-ph/0601001"})
    ads = FakeADS([old])
    _run(tmp_path, led, ads, upload=lambda d: "k")
    assert ads.asked == [["astro-ph/0601001"]]
    assert led.get("astro-ph/0601001")["status"] == "uploaded"


def test_the_weekly_run_processes_requested_and_declined_papers(tmp_path, source):
    led = _ledger(
        tmp_path,
        _entry("9905.00001", "requested"),
        _entry("9905.00002", "request_declined", history=["requested"]),
    )
    other = Paper(**{**vars(TDE), "arxiv_id": "9905.00002"})
    pipeline.run(
        Settings(work_dir=tmp_path / "work"),
        FakeADS([], discovered=[TDE, other]),
        led,
        _resolve,
        datetime.date(2099, 1, 1),
        upload=lambda d: "k",
    )
    for i in ("9905.00001", "9905.00002"):
        e = led.get(i)
        assert e["status"] == "uploaded" and e["request"]["submitted_text"]


def test_cli_requests_exits_early_with_nothing_to_do(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OTTERBOT_WORK_DIR", str(tmp_path))
    monkeypatch.delenv("ADS_DEV_KEY", raising=False)
    monkeypatch.setattr(cli, "_models", lambda *a: pytest.fail("no models needed"))
    cli.main(["requests", "--no-upload"])
    assert json.loads(capsys.readouterr().out) == {"requests": 0}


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


# --- ArangoDB -------------------------------------------------------------------


class FakeArango:
    """Just enough of pyArango's AQLQuery for ArangoLedger's queries"""

    def __init__(self, docs=()):
        self.docs = {}
        self.rev = 0
        self.before_write = None  # called once before the next write
        for d in docs:
            self._store(dict(d))

    def _store(self, doc):
        self.rev += 1
        doc["_rev"] = str(self.rev)
        doc["_id"] = f"otterbot_ledger/{doc['_key']}"
        self.docs[doc["_key"]] = doc

    def hasCollection(self, name):
        return True

    def _hook(self):
        hook, self.before_write = self.before_write, None
        if hook:
            hook(self)

    def AQLQuery(self, query, bindVars, rawResults, batchSize):
        assert rawResults and bindVars["@ledger"] == "otterbot_ledger"
        if query.startswith("INSERT"):
            self._hook()
            doc = {**bindVars["doc"], "_key": bindVars["key"]}
            if doc["_key"] in self.docs:
                err = RuntimeError("unique constraint violated")
                err.errors = {"errorNum": 1210}
                raise err
            self._store(doc)
            return []
        if "REPLACE" in query:
            self._hook()
            cur = self.docs.get(bindVars["key"])
            if cur is None or cur["_rev"] != bindVars["rev"]:
                return []
            self._store({**bindVars["doc"], "_key": bindVars["key"]})
            return [1]
        if "FILTER l._key == @key" in query:
            d = self.docs.get(bindVars["key"])
            return [copy.deepcopy(d)] if d else []
        return [copy.deepcopy(d) for d in self.docs.values()]


def _approve(db):
    """otter-web approving the request in between otterbot's read and write"""
    d = db.docs["9905.00001"]
    db._store(
        {
            **d,
            "status": "request_approved",
            "history": d["history"] + [{"status": "request_approved", "at": "t"}],
        }
    )


def test_arango_upsert_does_not_lose_a_concurrent_change():
    db = FakeArango([_entry("9905.00001", "requested")])
    led = ArangoLedger(db)
    db.before_write = _approve
    led.upsert("9905.00001", status="candidate")
    assert [h["status"] for h in db.docs["9905.00001"]["history"]] == [
        "requested",
        "request_approved",
        "candidate",
    ]
    assert "_rev" not in led.get("9905.00001")


def test_arango_insert_merges_an_entry_created_meanwhile():
    db = FakeArango()
    led = ArangoLedger(db)

    def otter_web_inserts(db):
        db._store(_entry("9905.00001", "requested"))

    db.before_write = otter_web_inserts
    led.upsert("9905.00001", status="candidate")
    d = db.docs["9905.00001"]
    assert d["status"] == "candidate" and d["request"]["decided_by"] == "admin"


def test_arango_gives_up_on_an_entry_that_keeps_changing():
    db = FakeArango([_entry("9905.00001", "requested")])
    led = ArangoLedger(db)

    class Always:
        def __call__(self, db):
            _approve(db)
            db.before_write = self

    db.before_write = Always()
    with pytest.raises(ledger_mod.LedgerConflict):
        led.upsert("9905.00001", status="candidate")


def test_arango_requests_to_run():
    db = FakeArango(
        [_entry("9905.00001", "request_approved"), _entry("9905.00002", "requested")]
    )
    assert [e["_key"] for e in ArangoLedger(db).requests_to_run()] == ["9905.00001"]
