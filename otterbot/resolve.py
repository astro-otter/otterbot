"""
Resolve an object name to a default name and coordinates: first in OTTER (so the
vetter knows a merge is coming), then on the Transient Name Server.
"""

from __future__ import annotations

import functools
import json
import os
import re

import requests

_TNS = re.compile(r"^(?:AT|SN|TDE)?\s*_?((?:19|20)\d\d[a-z]{1,4})$", re.I)


def name_variants(name: str) -> list[str]:
    n = re.sub(r"\s+", " ", name.strip())
    out = {n, n.replace(" ", "")}
    m = _TNS.match(n.replace(" ", ""))
    if m:
        core = m.group(1)
        out |= {core, f"AT{core}", f"AT {core}", f"SN{core}", f"SN {core}"}
    return sorted(out)


_QUERY = """
FOR t IN transients
  FILTER t.name.default_name IN @names
      OR LENGTH(INTERSECTION(t.name.alias[*].value, @names)) > 0
  LIMIT 1
  RETURN {name: t.name, coordinate: t.coordinate, _key: t._key}
"""


class Resolver:
    def __init__(self, otter_db=None, tns=None):
        self.db = otter_db
        self.tns = tns

    @functools.lru_cache(maxsize=4096)
    def __call__(self, name: str) -> dict | None:
        names = name_variants(name)
        if self.db is not None:
            res = list(
                self.db.AQLQuery(_QUERY, bindVars={"names": names}, rawResults=True)
            )
            if res:
                return _from_otter(res[0], name)
        if self.tns is not None:
            return self.tns.resolve(name)
        return None


def _from_otter(doc: dict, matched: str) -> dict:
    from otter import Transient

    coord = Transient({"name": doc["name"], "coordinate": doc["coordinate"]})
    sc = coord.get_skycoord()
    default = next(
        (c for c in doc["coordinate"] if c.get("default")), doc["coordinate"][0]
    )
    ref = default.get("reference") or ["OTTER"]
    return {
        "default_name": doc["name"]["default_name"],
        "aliases": [a["value"] for a in doc["name"].get("alias", [])],
        "ra_deg": float(sc.ra.deg),
        "dec_deg": float(sc.dec.deg),
        "reference": ref if isinstance(ref, list) else [ref],
        "in_otter": True,
        "otter_key": doc.get("_key"),
        "source": "OTTER",
        "matched_name": matched,
    }


class TNS:
    """Minimal client for the TNS get/object API, using the bot credentials"""

    URL = "https://www.wis-tns.org/api/get/object"

    def __init__(self, bot_id=None, bot_name=None, api_key=None, session=None):
        self.bot_id = bot_id or os.environ.get("TNS_BOT_ID")
        self.bot_name = bot_name or os.environ.get("TNS_BOT_NAME")
        self.api_key = api_key or os.environ.get("TNS_API_KEY")
        self.session = session or requests.Session()

    @property
    def available(self) -> bool:
        return bool(self.bot_id and self.bot_name and self.api_key)

    def resolve(self, name: str) -> dict | None:
        m = _TNS.match(name.replace(" ", ""))
        if not m or not self.available:
            return None
        marker = json.dumps(
            {"tns_id": int(self.bot_id), "type": "bot", "name": self.bot_name}
        )
        r = self.session.post(
            self.URL,
            headers={"User-Agent": f"tns_marker{marker}"},
            data={"api_key": self.api_key, "data": json.dumps({"objname": m.group(1)})},
            timeout=60,
        )
        if r.status_code != 200:
            return None
        reply = r.json().get("data") or {}
        reply = reply.get("reply", reply)
        if not reply or "radeg" not in reply:
            return None
        prefix = reply.get("name_prefix") or "AT"
        tns_name = f"{prefix}{reply['objname']}"
        internal = [n.strip() for n in (reply.get("internal_names") or "").split(",")]
        return {
            "default_name": reply["objname"],
            "aliases": [tns_name] + [n for n in internal if n],
            "ra_deg": float(reply["radeg"]),
            "dec_deg": float(reply["decdeg"]),
            "reference": ["TNS"],
            "in_otter": False,
            "source": "TNS",
            "matched_name": name,
        }
