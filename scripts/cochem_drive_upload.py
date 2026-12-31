#!/usr/bin/env python3
"""Dual Zero-Secret Drive Staging & Portal Relay Upload CLI (`scripts/cochem_drive_upload.py`).

Supports:
- `upload`: Stage a finished/failed run bundle to local Drive mount (`staging/<SLOT>/runs/<run_id>/`
  + `LATEST_STAGED.json`) and/or POST signed `apiStudentCureUploadRunReceipt` (`<=16 MiB`) to a
  non-GAS HTTPS/loopback relay endpoint, automatically spooling to `.cochem/upload_queue/` on any
  network/mount failure. Direct HTTP POST to `script.google.com` fails closed
  (`GAS_DOPOST_RELAY_UNSUPPORTED`): use the Portal browser uploader (`apiStudentCureUploadRunReceipt`)
  or local Drive `--staging-root` / GitHub Actions artifact mirror instead.
- `flush`: Retry all pending items in `.cochem/upload_queue/` and delete only on confirmed delivery.
- `status`: Report count and metadata of any queued offline spool items.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Sequence

_SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from cochem_base.run_hook import (
    RunHookError,
    flush_upload_queue,
    upload_run_bundle,
)


def _cmd_upload(args: argparse.Namespace) -> int:
    receipt = json.loads(args.receipt.read_text(encoding="utf-8"))
    diagnosis = json.loads(args.diagnosis.read_text(encoding="utf-8")) if args.diagnosis else None
    hmac_secret = os.environ.get(args.hmac_secret_env) if args.hmac_secret_env else None
    res = upload_run_bundle(
        receipt=receipt,
        archive_path=args.bundle_zip,
        diagnosis=diagnosis,
        staging_root=args.staging_root,
        portal_url=args.portal_url,
        hmac_secret=hmac_secret,
        spool_dir=args.spool_dir,
    )
    if args.json:
        print(json.dumps(res, indent=2, sort_keys=True))
    else:
        state = "UPLOADED" if res["ok"] else f"SPOOLED ({res['spooled_path']})"
        print(f"{state}: run_id={receipt.get('run_id')} slot={receipt.get('slot_id')}")
    return 0 if res["ok"] else 1


def _cmd_flush(args: argparse.Namespace) -> int:
    hmac_secret = os.environ.get(args.hmac_secret_env) if args.hmac_secret_env else None
    res = flush_upload_queue(
        spool_dir=args.spool_dir,
        staging_root=args.staging_root,
        portal_url=args.portal_url,
        hmac_secret=hmac_secret,
    )
    if args.json:
        print(json.dumps(res, indent=2, sort_keys=True))
    else:
        print(f"Flushed={res['flushed']} Remaining={res['remaining']}")
    return 0 if res["ok"] else 1


def _cmd_status(args: argparse.Namespace) -> int:
    qdir = args.spool_dir.resolve()
    spools = sorted(p.name for p in qdir.glob("*.spool.json")) if qdir.is_dir() else []
    payload = {"ok": True, "spool_dir": str(qdir), "pending_count": len(spools), "pending_files": spools}
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(f"Upload queue ({qdir}): {len(spools)} pending item(s)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cochem_drive_upload",
        description=(
            "Zero-secret Drive staging, non-GAS HTTP relay upload (script.google.com doPost fails "
            "closed with GAS_DOPOST_RELAY_UNSUPPORTED — use Portal browser uploader or --staging-root), "
            "and offline spool flusher."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_up = sub.add_parser("upload", help="Upload a run receipt + <=16 MiB archive ZIP (spools on failure).")
    p_up.add_argument("--receipt", type=Path, required=True)
    p_up.add_argument("--bundle-zip", type=Path, required=True)
    p_up.add_argument("--diagnosis", type=Path, default=None)
    p_up.add_argument("--staging-root", type=Path, default=None, help="Local Drive staging root (recommended).")
    p_up.add_argument(
        "--portal-url",
        default=None,
        help="Optional non-GAS HTTPS/loopback relay URL (script.google.com fails closed with GAS_DOPOST_RELAY_UNSUPPORTED).",
    )
    p_up.add_argument("--hmac-secret-env", default=None)
    p_up.add_argument("--spool-dir", type=Path, default=Path(".cochem") / "upload_queue")
    p_up.add_argument("--json", action="store_true")
    p_up.set_defaults(func=_cmd_upload)

    p_fl = sub.add_parser("flush", help="Retry and flush pending items in .cochem/upload_queue/.")
    p_fl.add_argument("--spool-dir", type=Path, default=Path(".cochem") / "upload_queue")
    p_fl.add_argument("--staging-root", type=Path, default=None)
    p_fl.add_argument("--portal-url", default=None)
    p_fl.add_argument("--hmac-secret-env", default=None)
    p_fl.add_argument("--json", action="store_true")
    p_fl.set_defaults(func=_cmd_flush)

    p_st = sub.add_parser("status", help="Inspect pending items in .cochem/upload_queue/.")
    p_st.add_argument("--spool-dir", type=Path, default=Path(".cochem") / "upload_queue")
    p_st.add_argument("--json", action="store_true")
    p_st.set_defaults(func=_cmd_status)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    try:
        return int(args.func(args))
    except RunHookError as exc:
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": str(exc)}, indent=2, sort_keys=True))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
