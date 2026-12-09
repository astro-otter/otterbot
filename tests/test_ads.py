import datetime
from types import SimpleNamespace

from otterbot.ads import ADS


class FakeSession:
    def __init__(self, docs):
        self.docs, self.params = docs, []

    def get(self, url, params, headers, timeout):
        self.params.append(params)
        resp = {"numFound": len(self.docs), "docs": self.docs[params["start"] :]}
        return SimpleNamespace(
            raise_for_status=lambda: None, json=lambda: {"response": resp}
        )


def test_discovery_query_and_arxiv_filter():
    docs = [
        {
            "bibcode": "2026ApJ...1....1A",
            "identifier": ["arXiv:2606.00001"],
            "title": ["A TDE"],
            "property": ["REFEREED"],
            "first_author": "A, B.",
        },
        {
            "bibcode": "2026ApJ...1....2B",
            "identifier": ["10.1/x"],
            "title": ["No eprint"],
        },
    ]
    s = FakeSession(docs)
    papers = ADS("tok", session=s).new_refereed_transient_papers(
        datetime.date(2026, 12, 1)
    )
    q = s.params[0]["q"]
    # identifier:arXiv matches nothing in ADS; eprint_openaccess is what works
    assert "property:eprint_openaccess" in q and "identifier:arXiv" not in q
    assert "entdate:[2026-12-01 TO *]" in q and "pubdate:[2024-12 TO *]" in q
    assert [(p.arxiv_id, p.refereed, p.first_author) for p in papers] == [
        ("2606.00001", True, "A, B.")
    ]
