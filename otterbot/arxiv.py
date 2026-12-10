"""
Download and safely unpack an arXiv source package.

Sources are untrusted: they are written into their own directory, nothing in them
is executed, archive members that are links, devices, absolute paths or escape
the directory are skipped, and total size is capped.
"""

from __future__ import annotations

import gzip
import io
import tarfile
import time
from pathlib import Path

import requests

# arXiv asks programmatic clients to use export.arxiv.org, not the main site
# (whose robots.txt disallows /e-print): https://info.arxiv.org/help/bulk_data.html
EPRINT = "https://export.arxiv.org/e-print/{}"
# arxiv.org/robots.txt sets Crawl-delay: 15; the API terms ask for >= 3 s
MIN_INTERVAL = 15.0
MAX_BYTES = 200 * 1024 * 1024  # unpacked size cap
TEXT_SUFFIXES = {".tex", ".txt", ".dat", ".csv", ".mrt", ".bbl", ".sty", ".cls"}

_last_request = 0.0


def _polite_get(url: str, user_agent: str, min_interval: float = MIN_INTERVAL):
    """One request at a time, at most one every MIN_INTERVAL seconds"""
    global _last_request
    wait = _last_request + min_interval - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    _last_request = time.monotonic()
    r = requests.get(url, headers={"User-Agent": user_agent}, timeout=120)
    r.raise_for_status()
    return r.content


def safe_extract(blob: bytes, dest: Path) -> list[Path]:
    """Unpack a tar(.gz) or a single gzipped file into dest; return files written"""
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    written, total = [], 0
    try:
        tf = tarfile.open(fileobj=io.BytesIO(blob), mode="r:*")
    except tarfile.ReadError:
        tf = None

    if tf is None:
        # a single (possibly gzipped) tex file
        try:
            data = gzip.decompress(blob)
        except OSError:
            data = blob
        if len(data) > MAX_BYTES:
            raise ValueError("source too large")
        path = dest / "main.tex"
        path.write_bytes(data)
        return [path]

    with tf:
        for m in tf.getmembers():
            if not m.isfile():
                continue  # skip dirs (created as needed), links, devices
            target = (dest / m.name).resolve()
            if not target.is_relative_to(root) or m.name.startswith("/"):
                continue
            total += m.size
            if total > MAX_BYTES:
                raise ValueError("source too large")
            if target.suffix.lower() not in TEXT_SUFFIXES:
                continue  # figures and PDFs are never needed
            target.parent.mkdir(parents=True, exist_ok=True)
            f = tf.extractfile(m)
            if f is None:
                continue
            target.write_bytes(f.read())
            written.append(target)
    return written


def fetch_source(arxiv_id: str, work_dir: Path, user_agent: str) -> Path:
    """Download (once) and unpack the source of arxiv_id; return its directory"""
    dest = Path(work_dir) / "sources" / arxiv_id.replace("/", "_")
    marker = dest / ".complete"
    if marker.exists():
        return dest
    blob = _polite_get(EPRINT.format(arxiv_id), user_agent)
    safe_extract(blob, dest)
    marker.touch()
    return dest
