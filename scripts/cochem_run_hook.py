#!/usr/bin/env python3
"""Pipeline 6.0.0 Calculation Run Hook CLI (`scripts/cochem_run_hook.py`).

Wraps `orca`, `xtb`, `crest`, `mlff`, `pyscf`, `spcat`, or `spfit` subprocesses,
capturing BOTH finished (`exit==0`) AND failed/timed-out (`exit!=0`) runs,
running deterministic TargetCard + ORCA 7.0.0 PZ81 + FERPA zero-PII preflight,
stripping binaries (`<=16 MiB`), emitting `run_receipt.json` & `FAILURE_DIAGNOSIS.json`,
and uploading/spooling to Drive staging and/or GAS Portal relay.

Usage:
    python scripts/cochem_run_hook.py --slot-id S01 --target-id h2-ocs --run-id r001 \
        --engine orca --work-dir ./run_AB --target-card targets/S01_H2_OCS_TargetCard.json \
        --staging-root ./staging -- <command ...>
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
    SUPPORTED_ENGINES,
    RunHookError,
    execute_wrapped_calculation,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cochem_run_hook",
        description="Wrap a computational chemistry run and emit finished/failed Drive/Portal receipts.",
    )
    parser.add_argument("--slot-id", required=True, help="Solo slot or team ID (e.g. S01, S02, S01_H2_OCS, S02_HCOOH_OCS, TEAM_01)")
    parser.add_argument("--target-id", required=True, help="Target ID (e.g. h2-ocs, hcooh-ocs)")
    parser.add_argument("--run-id", required=True, help="Unique run identifier")
    parser.add_argument("--engine", choices=sorted(SUPPORTED_ENGINES), required=True)
    parser.add_argument("--work-dir", type=Path, default=Path("."))
    parser.add_argument("--course-id", default="CHEM490CDR")
    parser.add_argument("--term", default="2027SP")
    parser.add_argument("--tier", default="T2_DFT")
    parser.add_argument("--grid-dim", default="4D")
    parser.add_argument("--target-card", type=Path, default=None)
    parser.add_argument("--staging-root", type=Path, default=None)
    parser.add_argument("--portal-url", default=None)
    parser.add_argument("--hmac-secret-env", default=None)
    parser.add_argument("--spool-dir", type=Path, default=None)
    parser.add_argument("--timeout", type=float, default=3600.0)
    parser.add_argument("--monomer", action="store_true", help="Disable VdW dimer leg_AB/DLPNO checks for monomer runs")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="Command to run (prefix with --)")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    cmd = list(args.command)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        msg = "No command provided after `--`."
        if args.json:
            print(json.dumps({"ok": False, "error": msg}, indent=2, sort_keys=True))
        else:
            print(f"Error: {msg}", file=sys.stderr)
        return 2

    hmac_secret = os.environ.get(args.hmac_secret_env) if args.hmac_secret_env else None
    try:
        result = execute_wrapped_calculation(
            command=cmd,
            engine=args.engine,
            slot_id=args.slot_id,
            target_id=args.target_id,
            run_id=args.run_id,
            work_dir=args.work_dir,
            course_id=args.course_id,
            term=args.term,
            tier=args.tier,
            grid_dim=args.grid_dim,
            target_card_path=args.target_card,
            staging_root=args.staging_root,
            portal_url=args.portal_url,
            hmac_secret=hmac_secret,
            spool_dir=args.spool_dir,
            timeout_s=args.timeout,
            is_vdw_dimer=not args.monomer,
        )
    except RunHookError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, indent=2, sort_keys=True))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        rec = result["receipt"]
        print(
            f"[{rec['outcome']}] slot={rec['slot_id']} run={rec['run_id']} "
            f"engine={rec['engine']} oracle={rec['oracle_status']} "
            f"failure={rec['failure_code'] or 'none'}"
        )
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
