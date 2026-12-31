#!/usr/bin/env python3
"""CLI entrypoint to generate, validate, and stage a CHEM 490CDR escalation packet."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Sequence

_SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from cochem_base.escalation_packet import EscalationPacketError, build_escalation_packet


def _parse_int_csv(raw: str | None) -> list[int] | None:
    if raw is None or not raw.strip():
        return None
    out: list[int] = []
    for part in raw.split(","):
        tok = part.strip()
        if not tok:
            continue
        out.append(int(tok))
    return out


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="build_escalation_packet",
        description=(
            "Generate, validate, and stage ORCA 7.0.0, NBO 7.0, Psi4 SAPT2+(3)dMP2, "
            "Multiwfn QTAIM/IGMH, and TTU GruLab Pickett escalation packets from a dimer XYZ."
        ),
    )
    parser.add_argument("--xyz", type=Path, required=True, help="Path to dimer (or monomer) XYZ geometry file.")
    parser.add_argument(
        "--slot-id",
        required=True,
        help="Slot or team ID (VDW01_HCOOH_HSH, VDW02_HCOOH_NNO, VDW03_H2_SO2, S01_H2_OCS, S02_HCOOH_OCS, aliases, or TEAM_01..TEAM_99).",
    )
    parser.add_argument("--target-id", required=True, help="Target system identifier (e.g. H2_OCS).")
    parser.add_argument("--run-id", required=True, help="Run identifier (e.g. b3_escalation_001).")
    parser.add_argument("--out-dir", type=Path, required=True, help="Directory where packet files and ZIP are written.")
    parser.add_argument("--staging-root", type=Path, default=None, help="Optional staging root for append-only runs/ and LATEST_STAGED.json.")
    parser.add_argument("--charge", type=int, default=0, help="Total formal charge (default: 0).")
    parser.add_argument("--multiplicity", type=int, default=1, help="Total spin multiplicity 2S+1 (default: 1).")
    parser.add_argument("--monomer-a-atoms", default=None, help="Optional comma-separated 0-based atom indices for Monomer A.")
    parser.add_argument("--target-card", type=Path, default=None, help="Optional TargetCard JSON path for formula/charge/spin check.")
    parser.add_argument("--monomer", action="store_true", help="Allow single-monomer geometry (skip 2-fragment dimer requirement).")
    parser.add_argument("--week-id", default="B3", help="Checkpoint/week ID (B1..B6 or W01..W16, default: B3).")
    parser.add_argument("--monomer-a-charge", type=int, default=0, help="Monomer A charge for Psi4 SAPT (default: 0).")
    parser.add_argument("--monomer-a-multiplicity", type=int, default=1, help="Monomer A spin multiplicity for Psi4 SAPT (default: 1).")
    parser.add_argument("--monomer-b-charge", type=int, default=0, help="Monomer B charge for Psi4 SAPT (default: 0).")
    parser.add_argument("--monomer-b-multiplicity", type=int, default=1, help="Monomer B spin multiplicity for Psi4 SAPT (default: 1).")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON summary to stdout.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    try:
        result = build_escalation_packet(
            args.xyz,
            slot_id=args.slot_id,
            target_id=args.target_id,
            run_id=args.run_id,
            out_dir=args.out_dir,
            staging_root=args.staging_root,
            charge=args.charge,
            multiplicity=args.multiplicity,
            monomer_a_atoms=_parse_int_csv(args.monomer_a_atoms),
            target_card_path=args.target_card,
            monomer=args.monomer,
            week_id=args.week_id,
            monomer_a_charge=args.monomer_a_charge,
            monomer_a_multiplicity=args.monomer_a_multiplicity,
            monomer_b_charge=args.monomer_b_charge,
            monomer_b_multiplicity=args.monomer_b_multiplicity,
        )
    except (EscalationPacketError, ValueError, OSError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, indent=2, sort_keys=True))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        rot = result["rotational_constants_mhz"]
        print(
            f"Escalation packet ready: {result['zip_path']} "
            f"(sha256={result['archive_sha256'][:12]}..., "
            f"A={rot['A']:.2f} MHz, B={rot['B']:.2f} MHz, C={rot['C']:.2f} MHz)"
        )
        if result["staged_zip_path"]:
            print(f"Staged bundle: {result['staged_zip_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
