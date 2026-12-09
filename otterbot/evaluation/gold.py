"""
Freeze the evaluation gold standard from the OTTER database.

For every positive case in eval/cases.yaml, fetch the OTTER transients that have
photometry citing the case's bibcode and keep only the parts of each document that
cite it. Each object is written to eval/gold/<case id>/<object>.json as

    {"identity": {...}, "otter": {...subset of the OTTER document...}}

The gold set is a snapshot: it is regenerated only on purpose (pass --force), so
scores stay comparable across pipeline versions.

Usage: python -m otterbot.evaluation.gold [--cases eval/cases.yaml]
                                           [--out eval/gold] [--force]
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import io
import json
import re
from copy import deepcopy
from pathlib import Path

import yaml

# keys of reference-bearing lists at the top level of an OTTER document
_REF_LISTS = ("coordinate", "distance", "date_reference", "host", "photometry")


def cites(entry: dict, bibcode: str) -> bool:
    """True if a reference-bearing OTTER entry cites bibcode"""
    ref = entry.get("reference")
    if isinstance(ref, list):
        return bibcode in ref
    return ref == bibcode


def subset_to_reference(doc: dict, bibcode: str) -> dict:
    """
    Keep only the parts of an OTTER document that cite bibcode.

    The default name is always kept. filter_alias entries are kept if a kept
    photometry dataset uses them.
    """
    out = {"name": {"default_name": doc["name"]["default_name"], "alias": []}}
    out["name"]["alias"] = [
        deepcopy(a) for a in doc["name"].get("alias", []) if cites(a, bibcode)
    ]

    for key in _REF_LISTS:
        kept = [deepcopy(e) for e in doc.get(key) or [] if cites(e, bibcode)]
        if kept:
            out[key] = kept

    classes = (doc.get("classification") or {}).get("value", [])
    kept = [deepcopy(c) for c in classes if cites(c, bibcode)]
    if kept:
        out["classification"] = {"value": kept}

    if "photometry" in out:
        used = set()
        for p in out["photometry"]:
            fk = p["filter_key"]
            used.update(fk if isinstance(fk, list) else [fk])
        out["filter_alias"] = [
            deepcopy(f) for f in doc.get("filter_alias", []) if f["filter_key"] in used
        ]

    out["reference_alias"] = [
        deepcopy(r) for r in doc.get("reference_alias", []) if r["name"] == bibcode
    ]
    return out


def identity(doc: dict) -> dict:
    """The default name and coordinate used to match predicted objects to gold"""
    from otter import Transient

    coord = Transient(deepcopy(doc)).get_skycoord()
    return {
        "default_name": doc["name"]["default_name"],
        "aliases": sorted({a["value"] for a in doc["name"].get("alias", [])}),
        "ra_deg": float(coord.ra.deg),
        "dec_deg": float(coord.dec.deg),
        "otter_key": doc.get("_key"),
        "otter_rev": doc.get("_rev"),
    }


def safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.+-]+", "_", name).strip("_")


_QUERY = """
FOR t IN transients
  FILTER LENGTH(
    FOR p IN (t.photometry || [])
      FILTER IS_ARRAY(p.reference) ? POSITION(p.reference, @bibcode)
                                   : p.reference == @bibcode
      LIMIT 1
      RETURN 1
  ) > 0
  RETURN t
"""


def fetch_docs(db, bibcode: str) -> list[dict]:
    res = db.AQLQuery(
        _QUERY, bindVars={"bibcode": bibcode}, rawResults=True, batchSize=1000
    )
    return list(res)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cases", default="eval/cases.yaml")
    parser.add_argument("--out", default="eval/gold")
    parser.add_argument(
        "--force", action="store_true", help="overwrite existing gold cases"
    )
    args = parser.parse_args(argv)

    from otter import Otter

    with contextlib.redirect_stdout(io.StringIO()):  # Otter() prints credentials
        db = Otter()

    cases = yaml.safe_load(open(args.cases))["positives"]
    snapshot = datetime.date.today().isoformat()
    for case in cases:
        outdir = Path(args.out) / case["id"]
        if outdir.exists() and not args.force:
            print(f"skip {case['id']} (exists)")
            continue
        outdir.mkdir(parents=True, exist_ok=True)
        for old in outdir.glob("*.json"):
            old.unlink()

        docs = fetch_docs(db, case["bibcode"])
        for doc in docs:
            ident = identity(doc) | {"snapshot_date": snapshot}
            gold = {
                "identity": ident,
                "otter": subset_to_reference(doc, case["bibcode"]),
            }
            path = outdir / f"{safe_name(ident['default_name'])}.json"
            with open(path, "w") as f:
                json.dump(gold, f, indent=1, sort_keys=True, default=str)
        print(f"{case['id']}: {len(docs)} objects")


if __name__ == "__main__":
    main()
