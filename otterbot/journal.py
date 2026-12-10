"""
Machine-readable tables (MRTs) that AAS journals publish with an article but
that are often missing from the arXiv source.

IOPscience article pages disallow automated clients in robots.txt, so otterbot
never reads them. The MRT files are served from content.cld.iop.org under
predictable names, built from the article's Crossref metadata:

  https://content.cld.iop.org/journals/<print ISSN>/<volume>/<issue>/<page>/
      revision1/<journal code><DOI suffix>t<N>_mrt.txt

Only articles that Crossref lists under a CC BY licence are fetched: IOP's text
and data mining policy leaves gold open access content to its Creative Commons
licence, but restricts automated use of subscription content
(https://ioppublishing.org/legal/textanddataminingpolicy/). AAS articles
accepted after 11 October 2021 are CC BY.

Table numbers need not be contiguous (a paper may publish only t3 as an MRT), so
t1..t{MAX_TABLES} are each checked with a HEAD request, slowly.
"""

from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path

import requests

log = logging.getLogger("otterbot.journal")

CROSSREF = "https://api.crossref.org/works/{doi}"
CONTENT = "https://content.cld.iop.org/journals/{issn}/{volume}/{issue}/{page}"
MAX_TABLES = 10
MAX_BYTES = 20 * 1024 * 1024
MIN_INTERVAL = 1.0  # seconds between requests to one host
# hosts whose robots.txt asks for a longer Crawl-delay
CRAWL_DELAY = {"zenodo.org": 10.0}

# DOI journal part -> (file-name code, print ISSN used in the content paths)
AAS = {
    "1538-4357": ("apj", "0004-637X"),
    "2041-8213": ("apjl", "2041-8205"),
    "1538-4365": ("apjs", "0067-0049"),
    "1538-3881": ("aj", "0004-6256"),
    "2632-3338": ("psj", "2632-3338"),
}

_last = {}


def _polite(session, method: str, url: str, user_agent: str, **kw):
    host = url.split("/")[2]
    wait = _last.get(host, 0) + CRAWL_DELAY.get(host, MIN_INTERVAL) - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    _last[host] = time.monotonic()
    return session.request(
        method, url, headers={"User-Agent": user_agent}, timeout=60, **kw
    )


def aas_journal(doi: str | None):
    """(code, ISSN, DOI suffix) for an AAS journal DOI, else None"""
    m = re.fullmatch(r"10\.3847/([0-9X-]+)/([a-z0-9]+)", (doi or "").strip(), re.I)
    if not m or m.group(1) not in AAS:
        return None
    code, issn = AAS[m.group(1)]
    return code, issn, m.group(2).lower()


def is_cc_by(crossref: dict) -> bool:
    """Whether Crossref lists a CC BY licence (not BY-NC etc.) for the article"""
    return any(
        re.search(r"creativecommons\.org/licenses/by/", lic.get("URL", ""))
        for lic in crossref.get("license") or []
    )


def mrt_base_urls(doi: str, crossref: dict) -> list[str]:
    """Directory URLs (one per revision) where the article's MRTs would be"""
    code, issn, suffix = aas_journal(doi)
    page = crossref.get("page") or crossref.get("article-number")
    base = CONTENT.format(
        issn=issn, volume=crossref["volume"], issue=crossref.get("issue"), page=page
    )
    return [f"{base}/revision{r}/{code}{suffix}" for r in (1, 2)]


def fetch_aas_mrts(doi: str, dest: Path, user_agent: str, session=None) -> list[Path]:
    """
    Download the MRTs of an AAS article into dest. Records each file's URL in
    dest/SOURCES.json so provenance can cite it. Returns the files written.
    """
    if aas_journal(doi) is None:
        return []
    session = session or requests.Session()
    r = _polite(session, "GET", CROSSREF.format(doi=doi), user_agent)
    if r.status_code != 200:
        log.warning("Crossref has no record for %s (%s)", doi, r.status_code)
        return []
    meta = r.json()["message"]
    if not meta.get("volume") or not (meta.get("page") or meta.get("article-number")):
        return []  # not yet in an issue
    if not is_cc_by(meta):
        log.info("%s is not CC BY; its journal tables are not fetched", doi)
        return []

    written, sources = [], {}
    for base in mrt_base_urls(doi, meta):
        for n in range(1, MAX_TABLES + 1):
            url = f"{base}t{n}_mrt.txt"
            head = _polite(session, "HEAD", url, user_agent)
            if head.status_code != 200:
                continue
            body = _polite(session, "GET", url, user_agent)
            if body.status_code != 200 or len(body.content) > MAX_BYTES:
                continue
            text = body.content.decode("utf-8", errors="replace")
            if "Byte-by-byte Description" not in text[:5000]:
                continue  # not an MRT (e.g. an error page)
            dest.mkdir(parents=True, exist_ok=True)
            path = dest / url.rsplit("/", 1)[1]
            path.write_text(text)
            written.append(path)
            sources[path.name] = url
        if written:
            break  # the first revision that has tables
    if sources:
        (dest / "SOURCES.json").write_text(json.dumps(sources, indent=1))
    return written
