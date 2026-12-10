"""
Collect everything otterbot reads for one paper into its source directory:

  work/sources/<arXiv id>/          the arXiv e-print (LaTeX, ancillary files)
  work/sources/<arXiv id>/journal/  AAS machine-readable tables
  work/sources/<arXiv id>/zenodo/   tabular files from linked Zenodo records

read_paper() then finds the extra tables like any other data file. A failure to
get the extras never stops the paper; it becomes a warning.
"""

from __future__ import annotations

import logging
from pathlib import Path

from .arxiv import fetch_source
from .journal import fetch_aas_mrts
from .zenodo import fetch_zenodo, record_ids

log = logging.getLogger("otterbot.fetch")


def fetch_paper(paper, work_dir: Path, user_agent: str) -> tuple[Path, list[str]]:
    """(source directory, warnings) for an ads.Paper"""
    src = fetch_source(paper.arxiv_id, work_dir, user_agent)
    marker = src / ".extras-complete"
    warnings = []
    if marker.exists():
        return src, warnings
    try:
        got = fetch_aas_mrts(paper.doi, src / "journal", user_agent)
        if got:
            log.info("%s: %d journal MRT(s)", paper.arxiv_id, len(got))
    except Exception as e:  # network trouble must not lose the paper
        warnings.append(f"journal MRTs not fetched: {type(e).__name__}: {e}")
    for rid in record_ids(paper.data_links):
        try:
            got = fetch_zenodo(rid, src / "zenodo" / rid, user_agent)
            if got:
                log.info("%s: %d file(s) from Zenodo %s", paper.arxiv_id, len(got), rid)
        except Exception as e:
            warnings.append(f"Zenodo record {rid} not fetched: {type(e).__name__}: {e}")
    if not warnings:
        marker.touch()  # otherwise retry the extras next time
    return src, warnings
