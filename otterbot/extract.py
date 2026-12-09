"""
Produce an extraction plan for a paper, with Claude (extraction agent) or with the
heuristic planner, and verify every quote the plan relies on.
"""

from __future__ import annotations

from importlib import resources

from . import heuristic
from .plan import PLAN_SCHEMA
from .verify import count_quotes, verify_plan

# Papers are long; keep the request well inside the context window and tell a
# human when text had to be cut.
MAX_TEXT_CHARS = 600_000


def system_prompt() -> str:
    text = (
        resources.files("otterbot")
        .joinpath("skills/otter-extract/SKILL.md")
        .read_text()
    )
    # drop the YAML front matter
    if text.startswith("---"):
        text = text.split("---", 2)[2]
    return text.strip()


def user_message(title: str, bibcode: str, text: str, tables) -> tuple[str, bool]:
    truncated = len(text) > MAX_TEXT_CHARS
    body = text[:MAX_TEXT_CHARS]
    tables_txt = "\n\n".join(t.describe(max_rows=12) for t in tables) or "(no tables)"
    msg = (
        f"Paper: {title} ({bibcode})\n\n"
        f"<tables>\n{tables_txt}\n</tables>\n\n"
        f"<text>\n{body}\n</text>"
    )
    return msg, truncated


def plan_with_model(model, paper, title: str, bibcode: str) -> tuple[dict, list[str]]:
    msg, truncated = user_message(title, bibcode, paper.text, paper.tables)
    # the plan schema is too large for constrained decoding, so it is validated
    # after the fact
    plan = model.ask(system_prompt(), msg, PLAN_SCHEMA, max_tokens=64000, strict=False)
    warnings = ["paper text was truncated for the model"] if truncated else []
    return plan, warnings


def make_plan(paper, title: str, bibcode: str, model=None):
    """Return (verified plan, warnings for a human vetter, quote counts)"""
    if model is None:
        plan = heuristic.plan(paper.tables, title, heuristic.objects_from_title(title))
        warnings = ["no model: heuristic plan, correction flags left unknown"]
    else:
        plan, warnings = plan_with_model(model, paper, title, bibcode)
    total = count_quotes(plan)
    plan, failed = verify_plan(plan, paper.text)
    warnings += [f"unverified quote dropped: {f}" for f in failed]
    return plan, warnings, {"verified": count_quotes(plan), "total": total}
