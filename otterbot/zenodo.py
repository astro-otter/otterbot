"""
Tabular data files from Zenodo records that ADS links to a paper.

Zenodo's robots.txt disallows /api for automated clients, so otterbot uses the
allowed /records paths: the record's JSON export for the file list, and the
download links. Only small tabular files are taken (and tabular files inside
small zip archives), into their own directory, with nothing executed.
"""

from __future__ import annotations

import io
import json
import logging
import re
import time
import zipfile
from pathlib import Path, PurePosixPath

import requests

log = logging.getLogger("otterbot.zenodo")

RECORD = "https://zenodo.org/records/{id}/export/json"
FILE = "https://zenodo.org/records/{id}/files/{key}?download=1"
TABULAR = {".csv", ".txt", ".dat", ".mrt", ".tsv", ".ecsv"}
MAX_FILE = 20 * 1024 * 1024
MAX_ZIP = 50 * 1024 * 1024
MIN_INTERVAL = 10.0  # zenodo.org/robots.txt sets Crawl-delay: 10

_last = 0.0


def _polite(session, method: str, url: str, user_agent: str):
    """One request at a time, at most one every MIN_INTERVAL seconds"""
    global _last
    wait = _last + MIN_INTERVAL - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    _last = time.monotonic()
    return session.request(method, url, headers={"User-Agent": user_agent}, timeout=60)


def record_ids(urls: list[str]) -> list[str]:
    """Zenodo record ids in links such as https://doi.org/10.5281/zenodo.15390460"""
    ids = []
    for url in urls or []:
        m = re.search(r"zenodo\.(\d+)|zenodo\.org/(?:records?|record)/(\d+)", url, re.I)
        rid = m and (m.group(1) or m.group(2))
        if rid and rid not in ids:
            ids.append(rid)
    return ids


def _files(meta: dict) -> list[dict]:
    files = meta.get("files") or {}
    if isinstance(files, dict):
        files = list((files.get("entries") or files).values())
    return [f for f in files if isinstance(f, dict) and f.get("key")]


def _safe_zip_members(blob: bytes, dest: Path) -> list[Path]:
    """Extract only tabular members, refusing absolute or escaping paths"""
    out, total = [], 0
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        for info in z.infolist():
            name = PurePosixPath(info.filename)
            if info.is_dir() or name.is_absolute() or ".." in name.parts:
                continue
            if any(p.startswith((".", "__MACOSX")) for p in name.parts):
                continue  # macOS resource forks and hidden files
            if name.suffix.lower() not in TABULAR or info.file_size > MAX_FILE:
                continue
            total += info.file_size
            if total > MAX_ZIP:
                break
            path = dest / "/".join(name.parts)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(z.read(info))
            out.append(path)
    return out


def fetch_zenodo(
    record_id: str, dest: Path, user_agent: str, session=None
) -> list[Path]:
    """Download a record's tabular files into dest; returns the files written"""
    session = session or requests.Session()
    r = _polite(session, "GET", RECORD.format(id=record_id), user_agent)
    if r.status_code != 200:
        log.warning("Zenodo record %s: HTTP %s", record_id, r.status_code)
        return []
    meta = r.json()
    kind = (meta.get("metadata") or {}).get("resource_type") or {}
    kind = kind.get("id") or kind.get("type") or ""
    if kind.startswith("software"):
        return []  # code archives (e.g. GitHub releases), not data
    written, sources = [], {}
    for f in _files(meta):
        key, size = f["key"], f.get("size") or 0
        suffix = PurePosixPath(key).suffix.lower()
        is_zip = suffix == ".zip"
        if not (suffix in TABULAR and size <= MAX_FILE) and not (
            is_zip and size <= MAX_ZIP
        ):
            continue
        url = FILE.format(id=record_id, key=key)
        body = _polite(session, "GET", url, user_agent)
        if body.status_code != 200:
            continue
        dest.mkdir(parents=True, exist_ok=True)
        if is_zip:
            try:
                paths = _safe_zip_members(body.content, dest / PurePosixPath(key).stem)
            except zipfile.BadZipFile:
                continue
        else:
            path = dest / PurePosixPath(key).name
            path.write_bytes(body.content)
            paths = [path]
        for p in paths:
            written.append(p)
            sources[p.relative_to(dest).as_posix()] = url
    if sources:
        (dest / "SOURCES.json").write_text(json.dumps(sources, indent=1))
    return written
