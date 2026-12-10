"""
Check that every quote in a plan appears in the paper text.

A quote that cannot be found is treated as if it were never given: its value is
set back to unknown (null) and the failure is reported for the human vetter. This
is what stops the model from supporting a claim with a sentence it made up.
"""

from __future__ import annotations

import re
import unicodedata

from .plan import FLAG_KEYS

_PREFIX = re.compile(r"^[^:\n]+:\d+: ", re.M)


def normalize(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "")
    s = s.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
    s = s.replace("–", "-").replace("—", "-").replace("−", "-")
    s = re.sub(r"\s+", " ", s)
    return s.strip().lower()


class TextIndex:
    """The paper text with line prefixes removed, normalized, and joined"""

    def __init__(self, text: str):
        lines = text.splitlines()
        self.locations = []
        parts, pos = [], 0
        for line in lines:
            m = _PREFIX.match(line)
            loc = m.group(0)[:-2] if m else None
            content = normalize(line[m.end() :] if m else line)
            self.locations.append((pos, loc))
            parts.append(content)
            pos += len(content) + 1
        self.joined = " ".join(parts)

    def find(self, quote: str) -> str | None:
        """Location ('file:line') where the quote starts, or None if absent"""
        q = normalize(quote)
        if len(q) < 12:
            return None  # too short to be meaningful evidence
        i = self.joined.find(q)
        if i < 0:
            return None
        loc = None
        for start, location in self.locations:
            if start > i:
                break
            loc = location
        return loc or "text"


def _check(evidence: dict, index: TextIndex) -> bool:
    quote = evidence.get("quote")
    if not quote:
        return False
    loc = index.find(quote)
    if loc is None:
        return False
    evidence["location"] = loc  # trust our location, not the model's
    return True


def verify_plan(plan: dict, text: str) -> tuple[dict, list[str]]:
    """Null out claims whose quotes are not in the text. Returns (plan, failures)"""
    index = TextIndex(text)
    failed = []
    for t in plan.get("tables", []):
        for k in FLAG_KEYS:
            f = t["flags"][k]
            if f["value"] is not None and not _check(f["evidence"], index):
                failed.append(f"{t['table_id']} {k}: {f['evidence'].get('quote')!r}")
                f["value"] = None
                f["evidence"] = {"quote": None, "location": None}
        for m in t.get("measurements", []) if t.get("use") else []:
            # a system said to be stated in the text needs its quote; without
            # one it is only an assumption
            if m.get("mag_system_basis") == "text" and not _check(
                m["mag_system_evidence"], index
            ):
                failed.append(
                    f"{t['table_id']} column {m['value_column']} magnitude system:"
                    f" {m['mag_system_evidence'].get('quote')!r}"
                )
                m["mag_system_basis"] = "assumed"
                m["mag_system_evidence"] = {"quote": None, "location": None}
                m["mag_system_reason"] = (
                    "the quoted statement was not found in the paper"
                    + (
                        f"; {m['mag_system_reason']}"
                        if m.get("mag_system_reason")
                        else ""
                    )
                )
        if t.get("use") and t.get("date_format") == "phase":
            if not _check(t["date_offset_evidence"], index):
                failed.append(f"{t['table_id']} phase reference epoch")
                t["use"] = False
                t["reason"] = "phase table without a verifiable reference epoch"
    for o in plan.get("objects", []):
        for value_key, ev_key in (
            ("redshift", "redshift_evidence"),
            ("classification", "classification_evidence"),
            ("discovery_date", "discovery_evidence"),
        ):
            if o.get(value_key) is not None and not _check(o[ev_key], index):
                failed.append(f"{o['name']} {value_key}: {o[ev_key].get('quote')!r}")
                o[value_key] = None
                o[ev_key] = {"quote": None, "location": None}
        if o.get("ra") and not _check(o["coord_evidence"], index):
            failed.append(f"{o['name']} coordinates")
            o["ra"] = o["dec"] = None
    return plan, failed


def count_quotes(plan: dict) -> int:
    n = 0
    for t in plan.get("tables", []):
        n += sum(t["flags"][k]["evidence"].get("quote") is not None for k in FLAG_KEYS)
        if t.get("use"):
            n += sum(
                (m.get("mag_system_evidence") or {}).get("quote") is not None
                for m in t.get("measurements", [])
            )
    for o in plan.get("objects", []):
        n += sum(
            o[k].get("quote") is not None
            for k in (
                "coord_evidence",
                "redshift_evidence",
                "classification_evidence",
                "discovery_evidence",
            )
        )
    return n
