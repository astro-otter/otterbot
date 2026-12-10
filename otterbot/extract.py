"""
Produce an extraction plan for a paper, with Claude (extraction agent) or with the
heuristic planner, and verify every quote the plan relies on.
"""

from __future__ import annotations

from importlib import resources

from . import heuristic
from .latex import Section
from .plan import PLAN_SCHEMA
from .verify import count_quotes, verify_plan

# Papers are long; keep the request well inside the context window. Sections go
# in priority order (latex.SECTION_PRIORITY) and the last ones are left out when
# the paper is longer than this, and a human is told which.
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


def ordered_text(paper, budget: int = MAX_TEXT_CHARS) -> tuple[str, list[str]]:
    """
    The paper's sections, best first (latex.SECTION_PRIORITY: LaTeX tables,
    methods and data, appendices, results/analysis/discussion, conclusions, then
    the rest; document order within each), as <section> blocks up to `budget`
    characters, and the names of the sections left out. The section that crosses
    the budget is cut at a line; every section after it is left out.
    """
    sections = sorted(paper.sections, key=lambda s: (s.priority, s.number))
    if not sections:  # nothing was split up: the whole text as one block
        sections = [Section("", "other", paper.text, 0)]
    blocks, omitted, used = [], [], 0
    for s in sections:
        head = f'<section kind="{s.kind}" title="{_attr(s.name)}">\n'
        tail = "\n</section>"
        room = budget - used - len(head) - len(tail)
        if omitted or room <= 0:
            omitted.append(s.name)
            continue
        text = s.text
        if len(text) > room:
            text = text[: max(text.rfind("\n", 0, room + 1), 0)]  # whole lines
            omitted.append(f"the rest of {s.name}" if text else s.name)
            if not text:
                continue
        blocks.append(head + text + tail)
        used += len(blocks[-1]) + 1
    return "\n".join(blocks), omitted


def _attr(s: str) -> str:
    return s.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")


def user_message(title: str, bibcode: str, paper) -> tuple[str, list[str]]:
    """The request text, and the sections left out of it for length"""
    body, omitted = ordered_text(paper)
    tables_txt = "\n\n".join(t.describe(max_rows=12) for t in paper.tables)
    msg = (
        f"Paper: {title} ({bibcode})\n\n"
        f"<tables>\n{tables_txt or '(no tables)'}\n</tables>\n\n"
        f"<text>\n{body}\n</text>"
    )
    if omitted:
        msg += "\n\nLeft out of <text> for length: " + "; ".join(omitted)
    return msg, omitted


def plan_with_model(model, paper, title: str, bibcode: str) -> tuple[dict, list[str]]:
    msg, omitted = user_message(title, bibcode, paper)
    # the plan schema is too large for constrained decoding, so it is validated
    # after the fact
    plan = model.ask(system_prompt(), msg, PLAN_SCHEMA, max_tokens=64000, strict=False)
    warnings = []
    if omitted:
        warnings.append(
            f"paper text ({len(paper.text)} characters) was too long for the model; "
            "left out: " + "; ".join(omitted)
        )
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
