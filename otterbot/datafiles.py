"""
Machine-readable tables shipped with the arXiv source: AAS byte-by-byte (MRT/CDS)
files and CSV files with a header row. They become Tables like the LaTeX ones
(ids M1, M2, ...), so the planner and builder treat them the same way.

Headerless numeric files (usually data behind a figure) are skipped: nothing in
them says what the columns are.
"""

from __future__ import annotations

import csv
import json
import io
import re
import warnings
from pathlib import Path

from .latex import Table

SUFFIXES = {".txt", ".dat", ".csv", ".mrt", ".tsv"}
MAX_FILE_BYTES = 20 * 1024 * 1024


def _is_number(s: str) -> bool:
    try:
        float(s)
        return True
    except ValueError:
        return False


def _str(v) -> str:
    if v is None or getattr(v, "mask", False) is True:
        return ""
    s = str(v).strip()
    return "" if s in ("--", "nan") else s


def read_mrt(path: Path, rel: str) -> tuple[Table, list[str]] | None:
    """An MRT file as a Table, plus its header lines (title and notes) as text"""
    from astropy.io import ascii

    raw = path.read_text(errors="replace")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            t = ascii.read(raw, format="mrt")
        except Exception:
            return None
    title = re.search(r"^Table:\s*(.+)$", raw, re.M)
    names = list(t.colnames)
    # fold limit flags (l_X: '<' or '>') into the value column they qualify
    limits = {n[2:]: n for n in names if n.startswith("l_") and n[2:] in names}
    keep = [n for n in names if n not in limits.values()]
    header = []
    for n in keep:
        unit = t[n].unit
        desc = (t[n].description or "").strip()
        label = n + (f" ({unit})" if unit else "")
        header.append(f"{label}: {desc}" if desc else label)
    rows = []
    for r in t:
        cells = []
        for n in keep:
            v = _str(r[n])
            if n in limits and v:
                v = _str(r[limits[n]]) + v
            cells.append(v)
        rows.append(cells)
    lines = raw.splitlines()
    rules = [i for i, s in enumerate(lines) if re.match(r"^-{20,}\s*$", s)]
    head = lines[: rules[-1]] if rules else []
    notes = "\n".join(head)
    notes = notes[notes.find("Note") :] if "Note" in notes else ""
    table = Table(
        id="",
        caption=title.group(1).strip() if title else path.name,
        label=None,
        header=[header],
        rows=rows,
        groups=[None] * len(rows),
        source=rel,
        line=1,
        notes=" ".join(notes.split())[:4000],
    )
    return table, head


def read_csv(path: Path, rel: str) -> Table | None:
    text = path.read_text(errors="replace")
    first = text.splitlines()[0] if text.strip() else ""
    delim = "," if "," in first else ("\t" if "\t" in first else None)
    if delim is None:
        return None
    rows = list(csv.reader(io.StringIO(text), delimiter=delim))
    header = [c.strip().lstrip("#").strip() for c in rows[0]]
    # a header row must name columns, not be data
    if not header or sum(_is_number(c) for c in header) > len(header) / 2:
        return None
    body = [[c.strip() for c in r] for r in rows[1:] if any(c.strip() for c in r)]
    if not body:
        return None
    return Table(
        id="",
        caption=path.name,
        label=None,
        header=[header],
        rows=body,
        groups=[None] * len(body),
        source=rel,
        line=1,
    )


def _download_url(path: Path, src_dir: Path) -> str | None:
    """The URL a fetched file came from, from the SOURCES.json beside it"""
    for d in [path.parent, *path.parent.parents]:
        sources = d / "SOURCES.json"
        if sources.exists():
            try:
                urls = json.loads(sources.read_text())
            except ValueError:
                return None
            return urls.get(path.relative_to(d).as_posix())
        if d == src_dir:
            return None
    return None


def read_datafiles(src_dir: Path) -> tuple[list[Table], list[str]]:
    """Tables from data files, and text lines ('file:line: ...') from MRT headers"""
    src_dir = Path(src_dir)
    tables, text = [], []
    for p in sorted(src_dir.rglob("*")):
        if p.suffix.lower() not in SUFFIXES or not p.is_file() or p.is_symlink():
            continue
        if p.stat().st_size > MAX_FILE_BYTES:
            continue
        rel = p.relative_to(src_dir).as_posix()
        head = p.read_text(errors="replace")[:5000]
        if "Byte-by-byte Description" in head:
            got = read_mrt(p, rel)
            if got:
                tables.append(got[0])
                text += [f"{rel}:{i}: {s.strip()}" for i, s in enumerate(got[1], 1)]
        elif "\\\\" not in head and "&" not in head:  # LaTeX rows are \input'd
            t = read_csv(p, rel)
            if t:
                tables.append(t)
    for i, t in enumerate(tables, 1):
        t.id = f"M{i}"
        t.url = _download_url(src_dir / t.source, src_dir)
    return tables, text
