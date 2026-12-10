"""Journal MRT and Zenodo fetching, with fake HTTP sessions (no network)"""

import io
import json
import zipfile
from types import SimpleNamespace

import pytest

from otterbot import journal
from otterbot.datafiles import read_datafiles
from otterbot.journal import aas_journal, fetch_aas_mrts
from otterbot.zenodo import fetch_zenodo, record_ids

from .test_datafiles import MRT

UA = "otterbot-test"
CC_BY = "https://creativecommons.org/licenses/by/4.0/"


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(journal, "MIN_INTERVAL", 0)
    monkeypatch.setattr(journal, "CRAWL_DELAY", {})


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


def test_aas_journal_names():
    assert aas_journal("10.3847/2041-8213/add7de") == ("apjl", "2041-8205", "add7de")
    assert aas_journal("10.3847/1538-4357/ac74bc") == ("apj", "0004-637X", "ac74bc")
    assert aas_journal("10.1093/mnras/stz1234") is None
    assert aas_journal(None) is None


def test_fetch_aas_mrts_builds_urls_and_skips_missing_tables(tmp_path):
    base = (
        "https://content.cld.iop.org/journals/2041-8205/985/2/L48/revision1/apjladd7de"
    )
    session = FakeSession(
        {
            "https://api.crossref.org/works/10.3847/2041-8213/add7de": {
                "message": {
                    "volume": "985",
                    "issue": "2",
                    "page": "L48",
                    "license": [{"URL": CC_BY, "content-version": "vor"}],
                }
            },
            f"{base}t3_mrt.txt": MRT.encode(),  # only Table 3 is an MRT
            f"{base}t4_mrt.txt": b"<html>not an MRT</html>",
        }
    )
    got = fetch_aas_mrts("10.3847/2041-8213/add7de", tmp_path / "journal", UA, session)
    assert [p.name for p in got] == ["apjladd7det3_mrt.txt"]
    # never touches iopscience.iop.org, whose robots.txt disallows bots
    assert not any("iopscience" in url for _, url, _ in session.calls)
    assert all(ua == UA for _, _, ua in session.calls)

    tables, _ = read_datafiles(tmp_path)
    assert tables[0].url == f"{base}t3_mrt.txt"


def test_non_aas_doi_makes_no_requests(tmp_path):
    session = FakeSession({})
    assert fetch_aas_mrts("10.1093/mnras/stz1234", tmp_path, UA, session) == []
    assert session.calls == []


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


def test_polite_waits_for_the_hosts_crawl_delay(monkeypatch):
    sleeps = []
    clock = iter([100.0, 100.0, 101.0, 101.0])
    monkeypatch.setattr(journal, "CRAWL_DELAY", {"zenodo.org": 10.0})
    monkeypatch.setattr(journal, "_last", {})
    monkeypatch.setattr(journal.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(journal.time, "sleep", sleeps.append)
    session = FakeSession({})
    journal._polite(session, "GET", "https://zenodo.org/records/1/export/json", UA)
    journal._polite(session, "GET", "https://zenodo.org/records/2/export/json", UA)
    assert sleeps == [9.0]


def test_journal_tables_only_for_cc_by_articles(tmp_path):
    crossref = "https://api.crossref.org/works/10.3847/1538-4357/aaa001"
    tdm = "https://iopscience.iop.org/info/page/text-and-data-mining"
    session = FakeSession(
        {
            crossref: {
                "message": {
                    "volume": "900",
                    "issue": "1",
                    "page": "1",
                    "license": [{"URL": tdm, "content-version": "tdm"}],
                }
            }
        }
    )
    assert fetch_aas_mrts("10.3847/1538-4357/aaa001", tmp_path, UA, session) == []
    assert [url for _, url, _ in session.calls] == [crossref]  # no table requests
    assert journal.is_cc_by({"license": [{"URL": CC_BY}]})
    nc = "https://creativecommons.org/licenses/by-nc/4.0/"
    assert not journal.is_cc_by({"license": [{"URL": nc}]})
