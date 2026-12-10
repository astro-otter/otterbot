"""
Decide whether a paper is in scope for OTTER: about transients, observational,
presenting new data, and that new data including photometry.
"""

from __future__ import annotations

import re

from .plan import TRIAGE_SCHEMA

TRIAGE_KEYS = ("transient", "observational", "new_data", "photometry")

SYSTEM = """You screen astronomy papers for OTTER, a curated database of published \
photometry of astronomical transients (supernovae, tidal disruption events, \
gamma-ray bursts and afterglows, kilonovae, fast blue optical transients, novae, \
and similar events).

Answer four questions about the paper:
- transient: is it about one or more astronomical transients?
- observational: is it an observational study of those transients (not theory, \
simulation, a review, a method or software paper, or a population analysis of \
published data)?
- new_data: does it present new observations or new reductions of observations \
that were not published before?
- photometry: does that new data include photometry (fluxes, flux densities, \
magnitudes, count rates, or upper limits) in UV/optical/IR, radio, or X-ray? A \
paper whose new data is only spectra answers false.

Use the title, the abstract, and the table captions. Give a one-sentence reason."""


def captions_text(tables) -> str:
    if not tables:
        return "(no tables found in the source)"
    return "\n".join(
        f"- {t.id}: {t.caption} [columns: {', '.join(t.columns)}]" for t in tables
    )


def triage(model, title: str, abstract: str, tables) -> dict:
    user = f"Title: {title}\n\nAbstract: {abstract}\n\nTable captions:\n{captions_text(tables)}"
    return model.ask(SYSTEM, user, TRIAGE_SCHEMA, max_tokens=2000)


_OBS = re.compile(
    r"\bwe (present|report|obtained|observed)\b|\bobservations? of\b", re.I
)
_THEORY = re.compile(
    r"\bsimulat|\breview\b|\bwe (model|propose|derive|develop)\b|\bframework\b|"
    r"\bbroker\b|\bclassifier",
    re.I,
)
_TRANSIENT = re.compile(
    r"tidal disruption|\bTDEs?\b|supernova|\bSNe?\b|gamma-ray burst|\bGRB|kilonova|transient|"
    r"\bnova\b|afterglow|\bFBOT",
    re.I,
)
_SPECTRA_ONLY = re.compile(r"\bspectr(a|um|oscopic)\b", re.I)
_PHOT = re.compile(r"photometr|light curve|flux|magnitude|radio|x-ray|band", re.I)


def triage_rules(title: str, abstract: str, tables) -> dict:
    """Keyword rules: the no-model baseline"""
    text = f"{title} {abstract}"
    captions = " ".join(t.caption for t in tables or [])
    transient = bool(_TRANSIENT.search(text))
    observational = bool(_OBS.search(text)) and not _THEORY.search(text)
    phot_tables = [t for t in tables or [] if _PHOT.search(t.caption)]
    photometry = bool(phot_tables) or (
        bool(_PHOT.search(text))
        and not (_SPECTRA_ONLY.search(captions) and not phot_tables)
    )
    return {
        "transient": transient,
        "observational": observational,
        "new_data": observational,
        "photometry": photometry and observational,
        "reason": "keyword rules",
    }
