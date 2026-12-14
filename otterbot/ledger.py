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

Paper requests from the OTTER website (otter-web's paper_requests.py) add:
  requested          a visitor asked for the paper; waits for an admin
  request_declined   an admin declined the request
  request_approved   an admin approved it; `python -m otterbot requests` runs it once
otter-web writes these, with a `request` field, and otterbot never sets them.
The weekly run still processes such a paper when discovery finds it: a declined
request only means the button does not start a run.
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
    "requested",
    "request_declined",
    "request_approved",
}
# statuses a run should (re)process
ACTIONABLE = {"candidate", "awaiting_refereed", "failed"}
# set by otter-web; the weekly run treats them as not processed yet
REQUEST_STATUSES = {"requested", "request_declined", "request_approved"}


class LedgerConflict(RuntimeError):
    """An entry kept changing while otterbot tried to update it"""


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
        entry = self._get(key_for(arxiv_id))
        if entry is not None:
            entry.pop("_rev", None)
        return entry

    def upsert(self, arxiv_id: str, **fields) -> dict:
        """
        Merge fields into the entry. otter-web changes entries too (an admin
        approving a request), so the write only goes through if the entry is
        unchanged since it was read; otherwise it is read and merged again.
        """
        status = fields.get("status")
        if status is not None and status not in STATUSES:
            raise ValueError(f"unknown status {status!r}")
        key = key_for(arxiv_id)
        for _ in range(5):
            stored = self._get(key)
            entry = dict(stored) if stored else {"_key": key, "arxiv_id": key}
            rev = entry.pop("_rev", None)
            entry["history"] = list(entry.get("history") or [])
            if status is not None and status != entry.get("status"):
                entry["history"].append({"status": status, "at": _now()})
            entry.update(fields)
            entry["updated"] = _now()
            if self._put(key, entry, None if stored is None else rev, stored is None):
                return entry
        raise LedgerConflict(f"ledger entry {key} kept changing; not updated")

    def actionable(self) -> list[dict]:
        return [e for e in self._all() if e.get("status") in ACTIONABLE]

    def needs_reprocessing(self, arxiv_id: str, version: str | None) -> bool:
        """True if new, to be processed, or a newer arXiv version than processed"""
        e = self.get(arxiv_id)
        if e is None or e.get("status") in ACTIONABLE | REQUEST_STATUSES:
            return True
        return bool(version) and version != e.get("arxiv_version")

    def requests_to_run(self) -> list[dict]:
        """
        Approved paper requests the requests command has not run yet. Each runs
        once: a failure would only repeat, so a failed request stays failed.
        """
        out = []
        for e in self._all():
            if e.get("request") and e.get("status") == "request_approved":
                e.pop("_rev", None)
                out.append(e)
        return sorted(out, key=lambda e: (e.get("request") or {}).get("created") or "")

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
        e = self.data.get(key)
        return json.loads(json.dumps(e)) if e is not None else None

    def _put(self, key, entry, rev=None, new=False):
        # one process owns the file: nothing else changes it between read and write
        self.data[key] = entry
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1, sort_keys=True))
        tmp.replace(self.path)
        return True

    def _all(self):
        return list(self.data.values())


class ArangoLedger(Ledger):
    """Ledger in an ArangoDB collection of the OTTER database (pyArango)"""

    def __init__(self, db, collection: str = "otterbot_ledger"):
        # created on the first run (the vetting user has read/write on the
        # otter database), so a fresh deployment needs no manual step
        if not db.hasCollection(collection):
            try:
                db.createCollection(name=collection)
            except Exception:  # otter-web may have created it meanwhile
                db.reloadCollections()
                if not db.hasCollection(collection):
                    raise
        self.db, self.name = db, collection

    def _aql(self, query: str, **bind) -> list:
        bind["@ledger"] = self.name
        return list(
            self.db.AQLQuery(query, bindVars=bind, rawResults=True, batchSize=1000)
        )

    @staticmethod
    def _clean(doc: dict) -> dict:
        # keep _key, and _rev so a write can check nothing changed since
        return {
            k: v
            for k, v in doc.items()
            if not k.startswith("_") or k in ("_key", "_rev")
        }

    def _get(self, key):
        found = self._aql("FOR l IN @@ledger FILTER l._key == @key RETURN l", key=key)
        return self._clean(found[0]) if found else None

    def _put(self, key, entry, rev=None, new=False):
        doc = {k: v for k, v in entry.items() if k not in ("_key", "_rev")}
        if new:
            try:
                self._aql(
                    "INSERT MERGE(@doc, {_key: @key}) INTO @@ledger", doc=doc, key=key
                )
            except Exception as e:
                # 1210: unique constraint violated (pyArango's AQLQueryError.errors)
                if (getattr(e, "errors", None) or {}).get("errorNum") == 1210:
                    return False  # created meanwhile (otter-web): merge again
                raise
            return True
        return bool(
            self._aql(
                "FOR l IN @@ledger FILTER l._key == @key AND l._rev == @rev "
                "REPLACE l WITH MERGE(@doc, {_key: @key}) IN @@ledger RETURN 1",
                doc=doc,
                key=key,
                rev=rev,
            )
        )

    def _all(self):
        return [self._clean(d) for d in self._aql("FOR l IN @@ledger RETURN l")]
