"""
The ledger records every paper otterbot has seen and where it is in the pipeline,
so a weekly run never processes a paper twice and picks up papers that became
refereed or got a new arXiv version since the last run.

Statuses:
  candidate          found by discovery, not yet triaged
  awaiting_refereed  added by arXiv id before it was refereed; rechecked each run
  rejected_triage    out of scope
  no_machine_data    in scope, but no machine-readable photometry in the source
  extracted          documents built, not yet uploaded
  needs_human        built, but with problems a human must look at first
  uploaded           sent to the OTTER vetting collection
  failed             an error stopped processing; retried next run
"""

from __future__ import annotations

import datetime
import json
from pathlib import Path

STATUSES = {
    "candidate",
    "awaiting_refereed",
    "rejected_triage",
    "no_machine_data",
    "extracted",
    "needs_human",
    "uploaded",
    "failed",
}
# statuses a run should (re)process
ACTIONABLE = {"candidate", "awaiting_refereed", "failed"}


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def key_for(arxiv_id: str) -> str:
    """Ledger key: the arXiv id without version, safe for an ArangoDB _key"""
    return (
        arxiv_id.split("v")[0].replace("/", "_")
        if "." in arxiv_id
        else arxiv_id.replace("/", "_")
    )


class Ledger:
    """Storage-agnostic ledger logic; subclasses implement _get/_put/_all"""

    def get(self, arxiv_id: str) -> dict | None:
        return self._get(key_for(arxiv_id))

    def upsert(self, arxiv_id: str, **fields) -> dict:
        key = key_for(arxiv_id)
        entry = self._get(key) or {"_key": key, "arxiv_id": key, "history": []}
        status = fields.get("status")
        if status is not None:
            if status not in STATUSES:
                raise ValueError(f"unknown status {status!r}")
            if status != entry.get("status"):
                entry["history"].append({"status": status, "at": _now()})
        entry.update(fields)
        entry["updated"] = _now()
        self._put(key, entry)
        return entry

    def actionable(self) -> list[dict]:
        return [e for e in self._all() if e.get("status") in ACTIONABLE]

    def needs_reprocessing(self, arxiv_id: str, version: str | None) -> bool:
        """True if new, actionable, or a newer arXiv version than last processed"""
        e = self.get(arxiv_id)
        if e is None or e.get("status") in ACTIONABLE:
            return True
        return bool(version) and version != e.get("arxiv_version")

    def summary(self) -> dict:
        out = {}
        for e in self._all():
            out[e.get("status")] = out.get(e.get("status"), 0) + 1
        return out


class FileLedger(Ledger):
    """JSON file ledger, for local runs and the evaluation harness"""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.data = json.loads(self.path.read_text()) if self.path.exists() else {}

    def _get(self, key):
        return self.data.get(key)

    def _put(self, key, entry):
        self.data[key] = entry
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1, sort_keys=True))
        tmp.replace(self.path)

    def _all(self):
        return list(self.data.values())


class ArangoLedger(Ledger):
    """Ledger in an ArangoDB collection of the OTTER database (pyArango)"""

    def __init__(self, db, collection: str = "otterbot_ledger"):
        # created on the first run (the vetting user has read/write on the
        # otter database), so a fresh deployment needs no manual step
        if not db.hasCollection(collection):
            db.createCollection(name=collection)
        self.coll = db[collection]

    def _get(self, key):
        try:
            doc = self.coll[key]
        except KeyError:
            return None
        except Exception as e:  # pyArango raises DocumentNotFoundError
            if type(e).__name__ == "DocumentNotFoundError":
                return None
            raise
        return {
            k: v
            for k, v in doc.getStore().items()
            if not k.startswith("_") or k == "_key"
        }

    def _put(self, key, entry):
        existing = None
        try:
            existing = self.coll[key]
        except Exception as e:
            if type(e).__name__ not in ("DocumentNotFoundError", "KeyError"):
                raise
        if existing is None:
            doc = self.coll.createDocument(entry)
            doc._key = key
            doc.save()
        else:
            existing.set({k: v for k, v in entry.items() if k != "_key"})
            existing.save()

    def _all(self):
        return [
            {k: v for k, v in d.items() if not k.startswith("_") or k == "_key"}
            for d in self.coll.fetchAll(rawResults=True)
        ]
