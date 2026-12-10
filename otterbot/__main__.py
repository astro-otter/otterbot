"""
otterbot command line.

  python -m otterbot run [--since YYYY-MM-DD] [--no-upload] [--no-model]
  python -m otterbot eval --out runs/NAME [--no-model] [--case ID ...]

The schedule is not in the code: the CronJob (or cron) decides how often `run`
happens, and `run` looks back OTTERBOT_LOOKBACK_DAYS (default 8) unless --since
is given, so a missed week is caught up by passing --since.
"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
from pathlib import Path

from .config import Settings


def _models(settings: Settings, use_model: bool):
    if not use_model:
        return None, None
    from .llm import JSONModel

    extract = JSONModel(
        settings.extract_model,
        settings.extract_effort,
        settings.max_run_tokens,
        workspace_id=settings.anthropic_workspace_id,
    )
    # share one budget across both models
    triage = JSONModel(
        settings.triage_model,
        settings.triage_effort,
        settings.max_run_tokens,
        workspace_id=settings.anthropic_workspace_id,
    )
    triage.usage = extract.usage
    return extract, triage


def _resolver(settings: Settings, use_otter: bool = True):
    from .resolve import TNS, Resolver

    db = None
    if use_otter:
        import contextlib
        import io

        from otter import Otter

        with contextlib.redirect_stdout(io.StringIO()):
            db = Otter(url=settings.otter_url)  # read-only guest access
    tns = TNS()
    return Resolver(db, tns if tns.available else None)


def cmd_run(args, settings: Settings):
    from .ads import ADS
    from .ledger import ArangoLedger, FileLedger
    from .pipeline import run

    if args.no_upload:
        ledger = FileLedger(settings.work_dir / "ledger.json")
        upload = None
    else:
        from .upload import VettingUploader

        upload = VettingUploader(
            settings.otter_url, settings.otter_username, settings.otter_password
        )
        ledger = ArangoLedger(upload.db, settings.ledger_collection)

    since = args.since or (
        datetime.date.today() - datetime.timedelta(days=settings.lookback_days)
    )
    extract, triage = _models(settings, not args.no_model)
    summary = run(
        settings,
        ADS(settings.ads_token),
        ledger,
        _resolver(settings),
        since,
        args.until,
        extract,
        triage,
        upload,
        args.limit,
        upload.discard if upload is not None else None,
    )
    print(json.dumps(summary, indent=1))


def cmd_eval(args, settings: Settings):
    from .evaluation.run import run_eval

    extract, triage = _models(settings, not args.no_model)
    # Resolving against OTTER would copy the gold coordinates, so evaluation
    # resolves with TNS only unless asked.
    run_eval(
        Path(args.out),
        settings,
        _resolver(settings, use_otter=args.resolve_otter),
        extract,
        triage,
        args.cases,
        set(args.case) if args.case else None,
    )
    if extract is not None:
        print(json.dumps(vars(extract.usage)))


def main(argv=None):
    p = argparse.ArgumentParser(prog="otterbot", description=__doc__.split("\n")[1])
    sub = p.add_subparsers(dest="cmd", required=True)
    date = datetime.date.fromisoformat

    r = sub.add_parser("run", help="one pass over newly refereed papers")
    r.add_argument("--since", type=date, help="ADS entry date to start from")
    r.add_argument("--until", type=date)
    r.add_argument(
        "--no-upload",
        action="store_true",
        help="write documents and a file ledger under the work dir only",
    )
    r.add_argument(
        "--no-model",
        action="store_true",
        help="keyword triage and heuristic extraction, no Claude calls",
    )
    r.add_argument("--limit", type=int, help="process at most this many papers")

    e = sub.add_parser("eval", help="predict the evaluation cases")
    e.add_argument("--out", required=True)
    e.add_argument("--cases", default="eval/cases.yaml")
    e.add_argument("--case", action="append", help="only this case id (repeatable)")
    e.add_argument("--no-model", action="store_true")
    e.add_argument(
        "--resolve-otter",
        action="store_true",
        help="also resolve names in OTTER (leaks gold coordinates)",
    )

    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    settings = Settings()
    {"run": cmd_run, "eval": cmd_eval}[args.cmd](args, settings)


if __name__ == "__main__":
    main()
