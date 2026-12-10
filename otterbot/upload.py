"""
Upload documents to the OTTER vetting collection as a non-root user. Merging with
existing objects happens when a human approves them in otter-web.
"""

from __future__ import annotations

import contextlib
import io


class VettingUploader:
    def __init__(self, url: str, username: str, password: str | None):
        if not password:
            raise ValueError("OTTER_PASSWORD is required to upload")
        if username == "root":
            raise ValueError("otterbot must not upload as root; use the vetting user")
        from otter import Otter

        with contextlib.redirect_stdout(io.StringIO()):  # keep credentials out of logs
            self.db = Otter(url=url, username=username, password=password)

    def __call__(self, doc: dict) -> str | None:
        saved = self.db.upload(doc, collection="vetting")
        return getattr(saved, "_key", None)

    def discard(self, keys: list[str]) -> list[str]:
        """
        Remove otterbot's earlier documents from vetting, unless a person has
        approved them (otter-web tags those '| approved' and keeps them).
        Returns the keys removed.
        """
        query = """
            FOR k IN @keys
              LET d = DOCUMENT(CONCAT("vetting/", k))
              FILTER d != null
              FILTER NOT REGEX_TEST(d.schema_version.comment || "", @approved, true)
              REMOVE d IN vetting
              RETURN OLD._key
        """
        return list(
            self.db.AQLQuery(
                query,
                bindVars={"keys": list(keys), "approved": "\\|\\s*approved\\s*$"},
                rawResults=True,
            )
        )
