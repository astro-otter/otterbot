"""
Runtime settings, read from environment variables so the same image runs locally,
in the evaluation harness, and as the SciServer CronJob.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

VERSION = "0.1.0"


def _env(name: str, default: str | None = None) -> str | None:
    val = os.environ.get(name)
    return val if val not in (None, "") else default


@dataclass
class Settings:
    # where downloaded paper sources and intermediate files go
    work_dir: Path = field(
        default_factory=lambda: Path(_env("OTTERBOT_WORK_DIR", "work"))
    )
    # Claude models (extraction needs care; triage is many short calls)
    extract_model: str = field(
        default_factory=lambda: _env("OTTERBOT_EXTRACT_MODEL", "claude-opus-5-5")
    )
    extract_effort: str = field(
        default_factory=lambda: _env("OTTERBOT_EXTRACT_EFFORT", "high")
    )
    triage_model: str = field(
        default_factory=lambda: _env("OTTERBOT_TRIAGE_MODEL", "claude-opus-5-5")
    )
    triage_effort: str = field(
        default_factory=lambda: _env("OTTERBOT_TRIAGE_EFFORT", "low")
    )
    # needed when the API key is not scoped to a workspace
    anthropic_workspace_id: str | None = field(
        default_factory=lambda: _env("ANTHROPIC_WORKSPACE_ID")
    )
    # stop calling the model once a run has used this many tokens
    max_run_tokens: int = field(
        default_factory=lambda: int(_env("OTTERBOT_MAX_RUN_TOKENS", "5000000"))
    )
    # discovery
    lookback_days: int = field(
        default_factory=lambda: int(_env("OTTERBOT_LOOKBACK_DAYS", "8"))
    )
    ads_token: str | None = field(default_factory=lambda: _env("ADS_DEV_KEY"))
    # OTTER database; uploads go to the vetting collection as a non-root user
    otter_url: str = field(
        default_factory=lambda: _env("OTTER_URL", "https://otter.idies.jhu.edu/api")
    )
    otter_username: str = field(
        default_factory=lambda: _env("OTTER_USERNAME", "user-guest")
    )
    otter_password: str | None = field(default_factory=lambda: _env("OTTER_PASSWORD"))
    ledger_collection: str = field(
        default_factory=lambda: _env("OTTERBOT_LEDGER_COLLECTION", "otterbot_ledger")
    )
    # sent to every site otterbot reads; a contact address lets operators reach
    # us instead of blocking, and puts Crossref requests in its "polite" pool
    user_agent: str = field(
        default_factory=lambda: _user_agent(_env("OTTERBOT_CONTACT_EMAIL"))
    )


def _user_agent(contact: str | None) -> str:
    about = "+https://github.com/astro-otter/otterbot"
    if contact:
        about += f"; mailto:{contact}"
    return f"otterbot/{VERSION} ({about})"
