import json
from types import SimpleNamespace

import pytest

from otterbot import heuristic
from otterbot.extract import make_plan, system_prompt, user_message
from otterbot.ledger import FileLedger, key_for
from otterbot.llm import BudgetExceeded, InvalidOutput, JSONModel, ModelRefused
from otterbot.plan import TRIAGE_SCHEMA
from otterbot.resolve import TNS, Resolver, name_variants
from otterbot.triage import triage, triage_rules
from otterbot.verify import TextIndex, verify_plan

from .test_parsing import TEX


# --- a fake Anthropic client -------------------------------------------------


class FakeStream:
    def __init__(self, message):
        self.message = message

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_final_message(self):
        return self.message


class FakeClient:
    """Records requests and replies with canned JSON text"""

    def __init__(self, replies, stop_reason="end_turn"):
        self.replies = list(replies)
        self.stop_reason = stop_reason
        self.requests = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))

    def _stream(self, **kw):
        self.requests.append(kw)
        text = json.dumps(self.replies.pop(0))
        return FakeStream(
            SimpleNamespace(
                content=[
                    SimpleNamespace(type="thinking", thinking=""),
                    SimpleNamespace(type="text", text=text),
                ],
                stop_reason=self.stop_reason,
                usage=SimpleNamespace(input_tokens=100, output_tokens=20),
            )
        )


def test_jsonmodel_request_and_usage():
    client = FakeClient([{"a": 1}])
    m = JSONModel("claude-opus-5-5", "high", 10_000, client=client)
    assert m.ask("sys", "user", {"type": "object"}) == {"a": 1}
    req = client.requests[0]
    assert req["model"] == "claude-opus-5-5"
    assert req["output_config"]["effort"] == "high"
    assert req["output_config"]["format"]["type"] == "json_schema"
    assert req["fallbacks"] == "default"
    assert m.usage.total == 120 and m.usage.calls == 1


def test_jsonmodel_budget_and_refusal():
    m = JSONModel("x", "low", 100, client=FakeClient([{}, {}]))
    m.ask("s", "u", {})
    with pytest.raises(BudgetExceeded):
        m.ask("s", "u", {})
    m = JSONModel("x", "low", 1000, client=FakeClient([{}], stop_reason="refusal"))
    with pytest.raises(ModelRefused):
        m.ask("s", "u", {})


def test_triage_with_model_and_rules():
    reply = {k: True for k in TRIAGE_SCHEMA["required"][:-1]} | {"reason": "ok"}
    m = JSONModel("x", "low", 10_000, client=FakeClient([reply]))
    assert triage(m, "Radio observations of AT2099abc", "We present ...", [])[
        "photometry"
    ]
    r = triage_rules("A simulation of tidal disruption events", "We model ...", [])
    assert r["transient"] and not r["observational"]
    r = triage_rules(
        "Radio observations of the TDE AT2099abc", "We present VLA observations of", []
    )
    assert r["transient"] and r["observational"] and r["photometry"]


# --- extraction and quote verification ---------------------------------------


@pytest.fixture
def paper(tmp_path):
    from otterbot.latex import read_paper

    (tmp_path / "ms.tex").write_text(TEX)
    return read_paper(tmp_path)


def test_system_prompt_and_message(paper):
    assert system_prompt().startswith("# Extracting photometry for OTTER")
    msg, omitted = user_message("T", "2099ApJ...1....1X", paper)
    assert "<tables>" in msg and "T1" in msg and not omitted
    assert '<section kind="tables"' in msg


def test_textindex_finds_quotes_with_locations(paper):
    idx = TextIndex(paper.text)
    loc = idx.find("All photometry is corrected for   Galactic extinction.")
    assert loc is not None and loc.startswith("ms.tex:")
    assert idx.find("All photometry is host subtracted.") is None
    assert idx.find("photometry") is None  # too short to count as evidence


def _model_plan(paper, flag_quote):
    p = heuristic.plan(paper.tables, "AT 2099abc", ["AT2099abc"])
    for t in p["tables"]:  # a model always names a system
        for m in t["measurements"]:
            if m["mag_system"] is None:
                m["mag_system"] = "AB"
                if m["unit"] == "mag":
                    m["mag_system_basis"] = "assumed"
                    m["mag_system_reason"] = "modern optical photometry"
    p["tables"][0]["flags"]["corr_av"] = {
        "value": True,
        "evidence": {"quote": flag_quote, "location": "ms.tex:1"},
    }
    p["objects"][0]["redshift"] = 0.05
    p["objects"][0]["redshift_evidence"] = {
        "quote": "at a redshift of z = 0.05",  # not in the text
        "location": "ms.tex:2",
    }
    return p


def test_verify_plan_keeps_real_and_drops_invented(paper):
    plan = _model_plan(paper, "All photometry is corrected for Galactic extinction.")
    plan, failed = verify_plan(plan, paper.text)
    f = plan["tables"][0]["flags"]["corr_av"]
    assert f["value"] is True and f["evidence"]["location"].startswith("ms.tex:")
    assert f["evidence"]["location"] != "ms.tex:1"  # replaced by the real line
    assert plan["objects"][0]["redshift"] is None
    assert len(failed) == 1 and "redshift" in failed[0]


def test_make_plan_with_model_counts_quotes(paper):
    plan = _model_plan(paper, "The photometry was K-corrected by us.")
    m = JSONModel("x", "high", 10**6, client=FakeClient([plan]))
    out, warnings, quotes = make_plan(paper, "AT 2099abc", "2099ApJ...1....1X", m)
    assert quotes == {"verified": 0, "total": 2}
    assert out["tables"][0]["flags"]["corr_av"]["value"] is None
    assert sum("unverified quote" in w for w in warnings) == 2


def test_make_plan_heuristic(paper):
    out, warnings, quotes = make_plan(paper, "AT 2099abc", "2099ApJ...1....1X")
    assert quotes["total"] == 0 and any("heuristic" in w for w in warnings)
    assert any(t["use"] for t in out["tables"])


# --- ledger -------------------------------------------------------------------


def test_file_ledger(tmp_path):
    led = FileLedger(tmp_path / "ledger.json")
    assert key_for("2103.06299v2") == "2103.06299"
    led.upsert("2103.06299v1", status="candidate", arxiv_version="v1")
    led.upsert("2103.06299v1", status="uploaded", arxiv_version="v1")
    led.upsert("2104.00001", status="rejected_triage")
    with pytest.raises(ValueError):
        led.upsert("2104.00001", status="bogus")

    led = FileLedger(tmp_path / "ledger.json")  # reload from disk
    e = led.get("2103.06299")
    assert [h["status"] for h in e["history"]] == ["candidate", "uploaded"]
    assert not led.needs_reprocessing("2103.06299", "v1")
    assert led.needs_reprocessing("2103.06299", "v2")
    assert led.needs_reprocessing("2201.00001", None)
    assert led.summary() == {"uploaded": 1, "rejected_triage": 1}
    assert led.actionable() == []


# --- resolution ---------------------------------------------------------------


def test_name_variants():
    v = name_variants("AT 2018hyz")
    assert {"2018hyz", "AT2018hyz", "SN 2018hyz", "AT 2018hyz"} <= set(v)
    assert name_variants("ASASSN-14li") == ["ASASSN-14li"]


class FakeDB:
    def __init__(self, docs):
        self.docs = docs
        self.queries = 0

    def AQLQuery(self, q, bindVars, rawResults):
        self.queries += 1
        names = set(bindVars["names"])
        return [
            d
            for d in self.docs
            if d["name"]["default_name"] in names
            or names & {a["value"] for a in d["name"].get("alias", [])}
        ]


def test_resolver_prefers_otter_and_caches():
    doc = {
        "_key": "123",
        "name": {"default_name": "2018hyz", "alias": [{"value": "AT2018hyz"}]},
        "coordinate": [
            {
                "ra": "10:06:50.871",
                "dec": "+01:41:34.08",
                "ra_units": "hour",
                "dec_units": "deg",
                "reference": ["2018TNSTR"],
                "coordinate_type": "equatorial",
                "default": True,
            }
        ],
    }
    db = FakeDB([doc])
    r = Resolver(db, None)
    out = r("AT 2018hyz")
    assert out["in_otter"] and out["default_name"] == "2018hyz"
    assert out["ra_deg"] == pytest.approx(151.712, abs=1e-3)
    r("AT 2018hyz")
    assert db.queries == 1
    assert r("AT 2099zzz") is None


OBJECT_REPLY = {
    "objname": "2099abc",
    "name_prefix": "TDE",
    "radeg": 10.5,
    "decdeg": -20.25,
    "internal_names": "ZTF99aaaaaaa, ATLAS99abc",
}


class FakeTNSSession:
    """search knows one survey name; object knows one object"""

    def __init__(self):
        self.calls = []

    def post(self, url, **kw):
        query = json.loads(kw["data"]["data"])
        self.calls.append((url.rsplit("/", 1)[1], query, kw["headers"]))
        if url.endswith("search"):
            hits = (
                [{"objname": "2099abc"}]
                if query["internal_name"] == "ZTF99aaaaaaa"
                else []
            )
            reply = hits
        else:
            reply = OBJECT_REPLY if query["objname"] == "2099abc" else {}
        return SimpleNamespace(status_code=200, json=lambda: {"data": {"reply": reply}})


def test_tns_resolve():
    session = FakeTNSSession()
    tns = TNS(bot_id="1", bot_name="otterbot", api_key="k", session=session)
    out = tns.resolve("AT 2099abc")
    assert out["default_name"] == "2099abc"
    assert out["aliases"] == ["TDE2099abc", "ZTF99aaaaaaa", "ATLAS99abc"]
    assert session.calls[0][:2] == ("object", {"objname": "2099abc"})
    assert session.calls[0][2]["User-Agent"].startswith("tns_marker")
    # survey names go through the search API first
    assert tns.resolve("ZTF99aaaaaaa")["default_name"] == "2099abc"
    assert session.calls[1][0] == "search"
    assert tns.resolve("ASASSN-14li") is None


def test_jsonmodel_sends_workspace_header(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    m = JSONModel("x", "low", 100, workspace_id="wrkspc_test")
    assert m.client.default_headers["anthropic-workspace-id"] == "wrkspc_test"
    assert (
        "anthropic-workspace-id"
        not in JSONModel("x", "low", 100).client.default_headers
    )


def test_schemas_avoid_patterns_the_api_rejects():
    """Structured outputs reject enum beside a type list, and constraints it ignores"""
    from otterbot.plan import PLAN_SCHEMA, TRIAGE_SCHEMA

    bad = []

    def walk(node, path):
        if isinstance(node, dict):
            if "enum" in node and isinstance(node.get("type"), list):
                bad.append(f"{path}: enum with a type list")
            if (
                node.get("type") == "object"
                and node.get("additionalProperties") is not False
            ):
                bad.append(f"{path}: object without additionalProperties: false")
            for k in ("minimum", "maximum", "minLength", "maxLength", "multipleOf"):
                if k in node:
                    bad.append(f"{path}: {k}")
            for k, v in node.items():
                walk(v, f"{path}.{k}")
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, f"{path}[{i}]")

    walk(PLAN_SCHEMA, "plan")
    walk(TRIAGE_SCHEMA, "triage")
    assert bad == []


def _resolve(name):
    return {
        "default_name": "2099abc",
        "aliases": [],
        "ra_deg": 10.0,
        "dec_deg": -5.0,
        "reference": ["TNS"],
        "in_otter": False,
        "source": "TNS",
        "matched_name": name,
    }


def _optical_plan(paper, **system):
    p = heuristic.plan(paper.tables, "AT 2099abc", ["AT2099abc"])
    optical = next(t for t in p["tables"] if t["table_id"] == "T2")
    for m in optical["measurements"]:
        m.update(system)
    return p


def _mag_provenance(paper, plan):
    from otterbot.build import build_documents
    from otterbot.pipeline import validate

    plan, failed = verify_plan(plan, paper.text)
    docs, _ = build_documents(paper.tables, plan, "2099ApJ...1....1X", _resolve)
    assert validate(docs[0]) is None
    prov = [
        p
        for ph in docs[0]["photometry"]
        if "mag(AB)" in ph["raw_units"] or "vega" in ph["raw_units"]
        for p in ph["provenance"]
        if p["field"] == "raw_units"
    ]
    return prov, failed


def test_assumed_magnitude_system_is_recorded(paper):
    plan = _optical_plan(
        paper,
        mag_system="AB",
        mag_system_basis="assumed",
        mag_system_reason="g and r from a modern survey are AB",
    )
    prov, failed = _mag_provenance(paper, plan)
    assert failed == []
    assert {p["status"] for p in prov} == {"derived"}
    assert all(p["method"].startswith("ASSUMED AB magnitudes") for p in prov)
    assert any(
        "Reason: g and r from a modern survey are AB" in p["method"] for p in prov
    )


def test_stated_magnitude_system_needs_a_real_quote(paper):
    # the fixture does not state a system, so any quote is invented
    plan = _optical_plan(
        paper,
        mag_system="AB",
        mag_system_basis="text",
        mag_system_evidence={
            "quote": "All magnitudes are in the AB system.",
            "location": "x",
        },
        mag_system_reason=None,
    )
    prov, failed = _mag_provenance(paper, plan)
    assert any("magnitude system" in f for f in failed)
    assert {p["status"] for p in prov} == {"derived"}  # downgraded to an assumption
    assert all("quoted statement was not found" in p["method"] for p in prov)

    # a sentence that is in the text is kept, with its real location
    plan = _optical_plan(
        paper,
        mag_system="AB",
        mag_system_basis="text",
        mag_system_evidence={
            "quote": "All photometry is corrected for Galactic extinction.",
            "location": "x",
        },
        mag_system_reason=None,
    )
    prov, failed = _mag_provenance(paper, plan)
    assert failed == []
    assert {p["status"] for p in prov} == {"inferred"}
    assert all(p["location"].startswith("ms.tex:") for p in prov)


def test_unconstrained_reply_is_validated_and_retried(paper):
    good = _model_plan(paper, "All photometry is corrected for Galactic extinction.")
    bad = json.loads(json.dumps(good))
    del bad["notes"]
    client = FakeClient([bad, good])
    m = JSONModel("x", "high", 10**6, client=client)
    out, warnings, quotes = make_plan(paper, "AT 2099abc", "2099ApJ...1....1X", m)
    assert quotes == {"verified": 1, "total": 2}
    first, second = client.requests
    assert "output_config" in first and "format" not in first["output_config"]
    assert "JSON schema" in first["system"]
    retry = second["messages"][-1]["content"]
    assert "'notes' is a required property" in retry

    client = FakeClient([bad, bad])
    with pytest.raises(InvalidOutput):
        make_plan(paper, "T", "B", JSONModel("x", "high", 10**6, client=client))


def test_parse_json_accepts_a_fenced_reply():
    from otterbot.llm import parse_json

    assert parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    with pytest.raises(ValueError):
        parse_json("no json here")


def test_tns_network_error_leaves_name_unresolved():
    import requests

    def post(url, **kw):
        raise requests.ReadTimeout("slow")

    tns = TNS(bot_id="1", bot_name="b", api_key="k", session=SimpleNamespace(post=post))
    assert tns.resolve("AT 2099abc") is None


def test_ordered_text_priority_and_budget():
    from otterbot.extract import ordered_text
    from otterbot.latex import Paper, Section

    def sec(kind, title, n, lines=3):
        text = "\n".join(f"ms.tex:{n}{i}: {title} line {i}" for i in range(lines))
        return Section(title, kind, text, n)

    sections = [
        sec("front", "", 1),
        sec("intro", "Introduction", 2),
        sec("methods", "Observations", 3),
        sec("results", "Results", 4),
        sec("conclusions", "Conclusions", 5),
        sec("discussion", "Discussion", 6),
        sec("appendix", "Log", 7),
        sec("references", "", 8),
        sec("tables", "", 0),
    ]
    paper = Paper(text="", sections=sections)
    text, omitted = ordered_text(paper)
    kinds = [
        line.split('"')[1] for line in text.splitlines() if line.startswith("<section")
    ]
    assert kinds == [
        "tables",
        "methods",
        "appendix",
        "results",
        "discussion",
        "conclusions",
        "front",
        "intro",
        "references",
    ]
    assert not omitted

    # room for the tables and methods blocks and part of the appendix
    first_two = text.split("</section>")[:2]
    budget = sum(len(b) for b in first_two) + len("</section>") * 2 + 80
    text, omitted = ordered_text(paper, budget)
    assert len(text) <= budget
    assert "Observations line 2" in text and "Introduction" not in text
    assert "Log line 0" in text and "Log line 2" not in text
    assert omitted == [
        "the rest of Log",
        "Results",
        "Discussion",
        "Conclusions",
        "front matter",
        "Introduction",
        "references",
    ]


def test_ordered_text_without_sections():
    from otterbot.extract import ordered_text
    from otterbot.latex import Paper

    text, omitted = ordered_text(Paper(text="a.txt:1: note"))
    assert "a.txt:1: note" in text and not omitted


def test_arango_ledger_creates_its_collection():
    from otterbot.ledger import ArangoLedger

    class FakeDB(dict):
        def hasCollection(self, name):
            return name in self

        def createCollection(self, name):
            self[name] = object()

    db = FakeDB()
    ArangoLedger(db, "otterbot_ledger")
    assert "otterbot_ledger" in db
