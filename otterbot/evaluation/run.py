"""
Run otterbot over the evaluation cases and write predictions in the layout that
otterbot.evaluation.score reads:

  <out>/triage.json                    {case id: triage answers}
  <out>/<case id>/NNN.json             one OTTER document per object
  <out>/<case id>/quote_checks.json    {"verified": n, "total": n}
  <out>/<case id>/extra/               the plan and what a vetter would be told

Extraction runs on every positive case whatever triage says, so the two steps
are scored independently.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import yaml

from ..ads import ADS, Paper
from ..fetch import fetch_paper
from ..build import build_documents
from ..config import Settings
from ..extract import make_plan
from ..latex import read_paper
from ..pipeline import validate, write_docs
from ..triage import triage, triage_rules

log = logging.getLogger("otterbot.eval")


def case_papers(cases: dict, ads: ADS | None) -> dict[str, Paper]:
    """Title/abstract/bibcode per case id, from ADS when a token is available"""
    all_cases = cases["positives"] + cases["negatives"]
    found = ads.by_arxiv([c["arxiv"] for c in all_cases]) if ads else {}
    out = {}
    for c in all_cases:
        p = found.get(c["arxiv"])
        out[c["id"]] = p or Paper(
            bibcode=c.get("bibcode", c["id"]),
            arxiv_id=c["arxiv"],
            title=c["title"],
            abstract="",
            refereed=True,
        )
    return out


def run_eval(
    out: Path,
    settings: Settings,
    resolve,
    extract_model=None,
    triage_model=None,
    cases_path="eval/cases.yaml",
    only=None,
):
    cases = yaml.safe_load(open(cases_path))
    ads = ADS(settings.ads_token) if settings.ads_token else None
    papers = case_papers(cases, ads)
    out.mkdir(parents=True, exist_ok=True)
    # a rerun of some cases adds to (or replaces) their answers, keeping the rest
    triage_path = out / "triage.json"
    triage_out = json.loads(triage_path.read_text()) if triage_path.exists() else {}
    positives = {c["id"] for c in cases["positives"]}

    for cid, p in papers.items():
        if only and cid not in only:
            continue
        try:
            src, fetch_warnings = fetch_paper(p, settings.work_dir, settings.user_agent)
            tex = read_paper(src)
        except Exception as e:
            log.warning("%s: could not read source: %s", cid, e)
            continue
        if tex is None:
            log.warning("%s: no LaTeX source", cid)
            continue
        if triage_model is not None:
            triage_out[cid] = triage(triage_model, p.title, tex.abstract, tex.tables)
        else:
            triage_out[cid] = triage_rules(
                p.title, tex.abstract or p.abstract, tex.tables
            )
        if cid not in positives:
            continue

        try:
            plan, warnings, quotes = make_plan(tex, p.title, p.bibcode, extract_model)
            docs, report = build_documents(
                tex.tables, plan, p.bibcode, resolve, p.first_author, tex.text
            )
        except Exception as e:
            log.exception("%s: extraction failed", cid)
            docs, warnings, quotes = [], [f"extraction failed: {e}"], None
            report = None
        valid = []
        for d in docs:
            err = validate(d)
            if err:
                warnings.append(f"schema error: {err}")
            else:
                valid.append(d)
        if report is not None:
            warnings += report.needs_human
        warnings = fetch_warnings + warnings
        write_docs(out / cid, valid, quotes)
        extra = out / cid / "extra"
        extra.mkdir(exist_ok=True)
        (extra / "warnings.json").write_text(json.dumps(warnings, indent=1))
        if report is not None:
            (extra / "plan.json").write_text(json.dumps(plan, indent=1))
        log.info(
            "%s: %d documents, %d rows",
            cid,
            len(valid),
            report.rows_built if report else 0,
        )

    triage_path.write_text(json.dumps(triage_out, indent=1))
