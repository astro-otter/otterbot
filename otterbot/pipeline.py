"""
One pass of otterbot: discover → triage → fetch → plan → verify → build → upload.

Every step for a paper is recorded in the ledger, so a run can be repeated at
any time: papers already handled are skipped and failures are retried.
"""

from __future__ import annotations

import datetime
import json
import logging
import traceback
from dataclasses import dataclass, field
from pathlib import Path

from .fetch import fetch_paper
from .build import build_documents
from .extract import make_plan
from .latex import read_paper
from .llm import BudgetExceeded
from .triage import TRIAGE_KEYS, triage, triage_rules

log = logging.getLogger("otterbot")


@dataclass
class PaperResult:
    status: str
    triage: dict | None = None
    docs: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    quotes: dict | None = None
    rows: int = 0
    text_chars: int = 0  # length of the paper text, before any was left out


def in_scope(t: dict) -> bool:
    return all(t.get(k) for k in TRIAGE_KEYS)


def validate(doc: dict) -> str | None:
    """The schema error for doc, or None if it is valid OTTER"""
    from otter.schema import OtterSchema

    from pydantic import ValidationError

    try:
        OtterSchema.model_validate(doc)
    except ValidationError as e:
        # one line per failing field (a union reports each branch; keep the first)
        fields = {}
        for err in e.errors():
            loc = ".".join(
                str(x) for x in err["loc"] if x not in ("str", "float", "int")
            )
            fields.setdefault(loc, err["msg"])
        return "; ".join(f"{k}: {v}" for k, v in fields.items())
    except ValueError as e:  # a model validator
        return str(e).splitlines()[0]
    return None


def process_paper(
    paper, settings, resolve, extract_model=None, triage_model=None
) -> PaperResult:
    """Run one paper (an ads.Paper) from source download to validated documents"""
    src, fetch_warnings = fetch_paper(paper, settings.work_dir, settings.user_agent)
    res = _process_source(paper, src, resolve, extract_model, triage_model)
    res.warnings = fetch_warnings + res.warnings
    return res


def _process_source(paper, src, resolve, extract_model, triage_model) -> PaperResult:
    tex = read_paper(src)
    if tex is None:
        return PaperResult("no_machine_data", warnings=["no LaTeX source"])

    if triage_model is not None:
        t = triage(triage_model, paper.title, tex.abstract, tex.tables)
    else:
        t = triage_rules(paper.title, tex.abstract or paper.abstract, tex.tables)
    if not in_scope(t):
        return PaperResult("rejected_triage", triage=t)
    if not tex.tables:
        return PaperResult(
            "no_machine_data", triage=t, warnings=["no tables in source"]
        )

    chars = len(tex.text)
    plan, warnings, quotes = make_plan(tex, paper.title, paper.bibcode, extract_model)
    docs, report = build_documents(
        tex.tables, plan, paper.bibcode, resolve, paper.first_author, tex.text
    )
    warnings += report.needs_human
    if not report.rows_built:
        # a document with only a name and position is not worth vetting; the
        # warnings say why no rows were built
        status = "no_machine_data" if not report.tables_used else "needs_human"
        return PaperResult(status, t, [], warnings, quotes, text_chars=chars)

    valid = []
    for d in docs:
        err = validate(d)
        if err:
            warnings.append(f"{d['name']['default_name']}: schema error: {err}")
        else:
            valid.append(d)
    status = "extracted" if valid else "needs_human"
    return PaperResult(status, t, valid, warnings, quotes, report.rows_built, chars)


def write_docs(out_dir: Path, docs: list[dict], quotes: dict | None = None):
    out_dir.mkdir(parents=True, exist_ok=True)
    for i, d in enumerate(docs):
        (out_dir / f"{i:03d}.json").write_text(json.dumps(d, indent=1))
    if quotes is not None:
        (out_dir / "quote_checks.json").write_text(json.dumps(quotes))


def run(
    settings,
    ads,
    ledger,
    resolve,
    since: datetime.date,
    until: datetime.date | None = None,
    extract_model=None,
    triage_model=None,
    upload=None,
    limit: int | None = None,
    discard=None,
) -> dict:
    """
    Process newly refereed papers. Every schema-valid document is uploaded to
    vetting (if `upload` is given), where a person approves it; the problems found
    along the way are kept in the ledger entry. Papers that produced no valid
    document wait in the ledger as needs_human. Documents are also written under
    work_dir/out. When a paper is processed again, discard(keys) removes the
    documents its earlier run left in vetting that nobody has approved yet.
    """
    papers = ads.new_refereed_transient_papers(since, until)
    todo = [p for p in papers if ledger.needs_reprocessing(p.arxiv_id, None)]
    log.info("%d papers found, %d to process", len(papers), len(todo))
    if limit is not None:
        todo = todo[:limit]

    for p in todo:
        if not run_paper(
            p, settings, ledger, resolve, extract_model, triage_model, upload, discard
        ):
            break
    return _summary(ledger, extract_model, triage_model)


def request_arxiv_id(entry: dict) -> str:
    """The arXiv id of a requested paper (the ledger key has "_" for "/")"""
    paper = (entry.get("request") or {}).get("paper") or {}
    return paper.get("arxiv_id") or entry.get("arxiv_id") or entry["_key"]


def run_requests(
    settings,
    ads,
    ledger,
    resolve,
    extract_model=None,
    triage_model=None,
    upload=None,
    limit: int | None = None,
    discard=None,
) -> dict:
    """
    Process the papers visitors requested on the OTTER website and an admin
    approved, like run() does for discovered papers. Each request runs once;
    one that fails, or runs out of the token budget, is left as failed.
    """
    entries = ledger.requests_to_run()
    log.info("%d paper requests to run", len(entries))
    if limit is not None:
        entries = entries[:limit]
    if entries:
        found = ads.by_arxiv([request_arxiv_id(e) for e in entries])
        # (an ADS outage stops the run here, before any request is touched)
        for e in entries:
            arxiv_id = request_arxiv_id(e)
            p = found.get(arxiv_id)
            if p is None:
                ledger.upsert(
                    arxiv_id,
                    status="failed",
                    error=f"ADS has no record for arXiv:{arxiv_id}",
                )
                continue
            if not run_paper(
                p,
                settings,
                ledger,
                resolve,
                extract_model,
                triage_model,
                upload,
                discard,
                refereed=p.refereed,
                fail_on_budget=True,
            ):
                break  # the rest wait for the next run
    return _summary(ledger, extract_model, triage_model)


def run_paper(
    p,
    settings,
    ledger,
    resolve,
    extract_model=None,
    triage_model=None,
    upload=None,
    discard=None,
    refereed: bool = True,
    fail_on_budget: bool = False,
) -> bool:
    """
    Process one paper (an ads.Paper) and record it; False if the run must stop.
    A paper that runs out of the token budget stays a candidate for the next
    weekly run, or with fail_on_budget is recorded as failed, like any error.
    """
    key = p.arxiv_id
    earlier = (ledger.get(key) or {}).get("vetting_keys") or []
    ledger.upsert(
        key, status="candidate", bibcode=p.bibcode, title=p.title, refereed=refereed
    )
    try:
        res = process_paper(p, settings, resolve, extract_model, triage_model)
    except BudgetExceeded as e:
        log.warning("stopping: %s", e)
        if fail_on_budget:
            _record_failure(ledger, key, e)
        return False
    except Exception as e:
        log.exception("failed on %s", key)
        _record_failure(ledger, key, e)
        return True

    out_dir = Path(settings.work_dir) / "out" / key.replace("/", "_")
    if res.docs:
        write_docs(out_dir, res.docs, res.quotes)
    status, uploaded = res.status, []
    if status == "extracted" and upload is not None:
        uploaded = [upload(d) for d in res.docs]
        status = "uploaded"
    ledger.upsert(
        key,
        status=status,
        triage=res.triage,
        warnings=res.warnings,
        quotes=res.quotes,
        n_documents=len(res.docs),
        n_rows=res.rows,
        text_chars=res.text_chars,
        vetting_keys=uploaded,
        extractor="model" if extract_model else "heuristic",
    )
    stale = [k for k in earlier if k not in uploaded]
    if stale and discard is not None:
        try:
            gone = discard(stale)
            log.info("%s: removed superseded vetting documents %s", key, gone)
        except Exception as e:  # an old document left behind is not fatal
            log.warning("%s: could not remove %s from vetting: %s", key, stale, e)
    log.info("%s %s: %s (%d rows)", key, p.bibcode, status, res.rows)
    return True


def _record_failure(ledger, key: str, e: Exception):
    """Mark the paper failed, with why: the error and where it happened"""
    ledger.upsert(
        key,
        status="failed",
        error=f"{type(e).__name__}: {e}",
        traceback=traceback.format_exc(limit=5),
    )


def _summary(ledger, extract_model, triage_model) -> dict:
    usage = {}
    for name, m in (("extract", extract_model), ("triage", triage_model)):
        if m is not None:
            usage[name] = vars(m.usage)
    return {"ledger": ledger.summary(), "usage": usage}
