"""
Resolve an object name to a default name and coordinates: first in OTTER (so the
vetter knows a merge is coming), then on the Transient Name Server.
"""

from __future__ import annotations

import functools
import json
import logging
import os
import re
import time

import requests

log = logging.getLogger("otterbot.resolve")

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
  RETURN {name: t.name, coordinate: t.coordinate, date_reference: t.date_reference,
          _key: t._key}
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
        **_otter_discovery(doc.get("date_reference") or []),
        "source": "OTTER",
        "matched_name": matched,
    }


def _mjd(value, fmt: str = "iso") -> float | None:
    from astropy.time import Time

    try:
        if fmt.lower() == "mjd":
            return float(value)
        return float(Time(str(value).strip().replace(" ", "T"), format="isot").mjd)
    except (ValueError, TypeError):
        try:
            return float(Time(str(value).strip(), format=fmt.lower()).mjd)
        except (ValueError, TypeError):
            return None


def _otter_discovery(dates: list[dict]) -> dict:
    """The default discovery date of an OTTER object, if it has one"""
    disc = [d for d in dates if d.get("date_type") == "discovery"]
    disc.sort(key=lambda d: not d.get("default"))
    for d in disc:
        mjd = _mjd(d.get("value"), d.get("date_format") or "iso")
        if mjd is not None:
            ref = d.get("reference") or ["OTTER"]
            return {
                "discovery_mjd": mjd,
                "discovery_reference": ref if isinstance(ref, list) else [ref],
            }
    return {}


class TNS:
    """Minimal client for the TNS search and object APIs, using bot credentials"""

    API = "https://www.wis-tns.org/api/get/"

    def __init__(self, bot_id=None, bot_name=None, api_key=None, session=None):
        self.bot_id = bot_id or os.environ.get("TNS_BOT_ID")
        self.bot_name = bot_name or os.environ.get("TNS_BOT_NAME")
        self.api_key = api_key or os.environ.get("TNS_API_KEY")
        self.session = session or requests.Session()

    @property
    def available(self) -> bool:
        return bool(self.bot_id and self.bot_name and self.api_key)

    def _post(self, endpoint: str, query: dict):
        marker = json.dumps(
            {"tns_id": int(self.bot_id), "type": "bot", "name": self.bot_name}
        )
        r = None
        for attempt in range(3):
            try:
                r = self.session.post(
                    self.API + endpoint,
                    headers={"User-Agent": f"tns_marker{marker}"},
                    data={"api_key": self.api_key, "data": json.dumps(query)},
                    timeout=60,
                )
            except requests.RequestException as e:
                # a slow or unreachable TNS leaves the name unresolved rather
                # than failing the whole paper
                log.warning(
                    "TNS %s %s failed (attempt %d): %s", endpoint, query, attempt + 1, e
                )
                r = None
                continue
            # TNS allows a few dozen requests a minute; wait for the window to reset
            headers = getattr(r, "headers", {}) or {}
            reset = int(headers.get("x-rate-limit-reset", 60) or 60)
            if r.status_code == 429:
                time.sleep(reset + 1)
                continue
            if headers.get("x-rate-limit-remaining") == "0":
                time.sleep(reset + 1)
            break
        if r is None or r.status_code != 200:
            return None
        data = r.json().get("data") or {}
        return data.get("reply", data) if isinstance(data, dict) else data

    def resolve(self, name: str) -> dict | None:
        """Look up a TNS name (2018hyz, AT 2018hyz) or a survey name (ASASSN-18jd)"""
        if not self.available:
            return None
        m = _TNS.match(name.replace(" ", ""))
        if m:
            objname = m.group(1)
        else:
            hits = self._post("search", {"internal_name": name.strip()})
            if not hits or len(hits) != 1:  # unknown, or ambiguous
                return None
            objname = hits[0]["objname"]
        reply = self._post("object", {"objname": objname})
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
            "discovery_mjd": _mjd(reply.get("discoverydate")),
            "discovery_reference": ["TNS"],
        }
