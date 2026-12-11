"""
NASA ADS: discovery of newly refereed transient papers, and bibcode / arXiv /
refereed-status / data-link lookups.

otter-web looks papers up for its paper requests with its own copy of _paper and
the ADS query (otter_web/paper_requests.py); keep the two aligned.
"""

from __future__ import annotations

import datetime
import json
from dataclasses import dataclass, field

import requests

API = "https://api.adsabs.harvard.edu/v1/search"
FIELDS = (
    "bibcode,first_author,identifier,title,abstract,property,data,links_data,"
    "doctype,entdate,pub,doi"
)

# Broad on purpose: triage decides what is in scope, discovery should not miss.
TRANSIENT_TERMS = (
    '"tidal disruption" OR supernova OR supernovae OR "gamma-ray burst" OR GRB '
    'OR transient OR transients OR kilonova OR "fast blue optical" OR FBOT '
    'OR "luminous fast" OR nova OR "nuclear transient" OR afterglow OR "X-ray flash"'
)


@dataclass
class Paper:
    bibcode: str
    arxiv_id: str | None
    title: str
    abstract: str
    refereed: bool
    data_links: list[str] = field(default_factory=list)
    entdate: str | None = None
    pub: str | None = None
    doi: str | None = None
    first_author: str | None = None


def _data_urls(links: list) -> list[str]:
    """URLs of the 'data' links ADS lists for a paper (archives, Zenodo, ...)"""
    out = []
    for link in links:
        try:
            d = json.loads(link) if isinstance(link, str) else link
        except ValueError:
            continue
        if d.get("type") == "data" and d.get("url"):
            out.append(d["url"])
    return out


def _paper(doc: dict) -> Paper:
    arxiv = [i for i in doc.get("identifier", []) if i.startswith("arXiv:")]
    return Paper(
        bibcode=doc["bibcode"],
        arxiv_id=arxiv[0].removeprefix("arXiv:") if arxiv else None,
        title=(doc.get("title") or [""])[0],
        abstract=doc.get("abstract", ""),
        refereed="REFEREED" in doc.get("property", []),
        data_links=_data_urls(doc.get("links_data") or []),
        entdate=doc.get("entdate"),
        pub=doc.get("pub"),
        # the journal DOI, not the arXiv one (10.48550/...)
        doi=next(
            (d for d in doc.get("doi") or [] if not d.startswith("10.48550/")), None
        ),
        first_author=doc.get("first_author"),
    )


class ADS:
    def __init__(self, token: str, session: requests.Session | None = None):
        if not token:
            raise ValueError("An ADS API token (ADS_DEV_KEY) is required")
        self.session = session or requests.Session()
        self.headers = {"Authorization": f"Bearer {token}"}

    def search(self, q: str, rows: int = 200) -> list[Paper]:
        out, start = [], 0
        while True:
            r = self.session.get(
                f"{API}/query",
                params={"q": q, "fl": FIELDS, "rows": rows, "start": start},
                headers=self.headers,
                timeout=60,
            )
            r.raise_for_status()
            resp = r.json()["response"]
            out += [_paper(d) for d in resp["docs"]]
            start += len(resp["docs"])
            if not resp["docs"] or start >= resp["numFound"]:
                return out

    def new_refereed_transient_papers(
        self, since: datetime.date, until: datetime.date | None = None
    ) -> list[Paper]:
        """Refereed astronomy papers with an arXiv version, entered since `since`"""
        until_s = until.isoformat() if until else "*"
        # entdate also moves when ADS re-indexes an old record, so bound the
        # publication date too; refereed versions appear within ~2 years of arXiv
        oldest = (since - datetime.timedelta(days=730)).strftime("%Y-%m")
        q = (
            "collection:astronomy property:refereed property:eprint_openaccess "
            f"doctype:article entdate:[{since.isoformat()} TO {until_s}] "
            f"pubdate:[{oldest} TO *] abs:({TRANSIENT_TERMS})"
        )
        return [p for p in self.search(q) if p.arxiv_id]

    def by_arxiv(self, arxiv_ids: list[str]) -> dict[str, Paper]:
        """Look up papers by arXiv id (base id, no version)"""
        out = {}
        for i in range(0, len(arxiv_ids), 50):
            chunk = arxiv_ids[i : i + 50]
            q = " OR ".join(f'identifier:"arXiv:{a}"' for a in chunk)
            for p in self.search(q):
                # keep the refereed record if ADS returns the preprint too
                if p.arxiv_id and (p.arxiv_id not in out or p.refereed):
                    out[p.arxiv_id] = p
        return out
