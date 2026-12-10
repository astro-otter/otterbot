"""Zenodo fetching, with fake HTTP sessions (no network)"""

import io
import json
import zipfile
from types import SimpleNamespace

import pytest

from otterbot import zenodo
from otterbot.datafiles import read_datafiles
from otterbot.zenodo import fetch_zenodo, record_ids


UA = "otterbot-test"


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(zenodo, "MIN_INTERVAL", 0)


class FakeSession:
    """Serves a dict of url -> bytes (or a dict for JSON); everything else 404s"""

    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def request(self, method, url, headers, timeout, **kw):
        self.calls.append((method, url, headers["User-Agent"]))
        body = self.pages.get(url)
        if body is None:
            return SimpleNamespace(status_code=404, content=b"", json=lambda: {})
        if isinstance(body, dict):
            data = json.dumps(body).encode()
            return SimpleNamespace(status_code=200, content=data, json=lambda: body)
        return SimpleNamespace(status_code=200, content=body, json=lambda: {})


def test_zenodo_record_ids():
    links = [
        "https://doi.org/10.5281/zenodo.15390460",
        "https://zenodo.org/records/123",
        "https://archive.stsci.edu/x",
    ]
    assert record_ids(links) == ["15390460", "123"]


def test_fetch_zenodo_takes_tabular_files_and_safe_zip_members(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("tables/phot.csv", "mjd,flux\n58000,1.0\n")
        z.writestr("../escape.csv", "a,b\n1,2\n")
        z.writestr("/abs.csv", "a,b\n1,2\n")
        z.writestr("spectrum.fits", "not tabular")
        z.writestr("__MACOSX/tables/._phot.csv", "junk")
    record = {
        "files": {
            "entries": {
                "radio.csv": {"key": "radio.csv", "size": 30},
                "data.zip": {"key": "data.zip", "size": len(buf.getvalue())},
                "notebook.ipynb": {"key": "notebook.ipynb", "size": 10},
            }
        }
    }
    files = "https://zenodo.org/records/42/files/{}?download=1"
    session = FakeSession(
        {
            "https://zenodo.org/records/42/export/json": record,
            files.format("radio.csv"): b"mjd,freq_ghz,flux_mjy\n58000,6,1.2\n",
            files.format("data.zip"): buf.getvalue(),
        }
    )
    dest = tmp_path / "zenodo" / "42"
    got = fetch_zenodo("42", dest, UA, session)
    assert sorted(p.relative_to(dest).as_posix() for p in got) == [
        "data/tables/phot.csv",
        "radio.csv",
    ]
    assert not (tmp_path / "escape.csv").exists()
    assert not any("/api/" in url for _, url, _ in session.calls)  # robots.txt
    assert not any("notebook" in url for _, url, _ in session.calls)

    tables, _ = read_datafiles(tmp_path)
    urls = sorted(t.url for t in tables)
    assert urls == [files.format("data.zip"), files.format("radio.csv")]


def test_fetch_zenodo_skips_software_records(tmp_path):
    record = {
        "metadata": {"resource_type": {"id": "software"}},
        "files": {"entries": {"a.csv": {"key": "a.csv", "size": 5}}},
    }
    session = FakeSession({"https://zenodo.org/records/7/export/json": record})
    assert fetch_zenodo("7", tmp_path, UA, session) == []
    assert len(session.calls) == 1


def test_zenodo_requests_wait_for_its_crawl_delay(monkeypatch):
    sleeps = []
    clock = iter([100.0, 100.0, 101.0, 101.0])
    monkeypatch.setattr(zenodo, "MIN_INTERVAL", 10.0)
    monkeypatch.setattr(zenodo, "_last", 0.0)
    monkeypatch.setattr(zenodo.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(zenodo.time, "sleep", sleeps.append)
    session = FakeSession({})
    zenodo._polite(session, "GET", "https://zenodo.org/records/1/export/json", UA)
    zenodo._polite(session, "GET", "https://zenodo.org/records/2/export/json", UA)
    assert sleeps == [9.0]
