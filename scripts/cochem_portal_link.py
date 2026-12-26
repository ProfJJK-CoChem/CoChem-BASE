#!/usr/bin/env python3
"""One-command student CLI to bind a CoChem-BASE fork to the course portal.

Usage:
    python scripts/cochem_portal_link.py bind "<URI>" [--repo-root .] [--github-user <user>] [--allow-upstream] [--json]
    python scripts/cochem_portal_link.py status [--repo-root .] [--json]
    python scripts/cochem_portal_link.py verify [--repo-root .] [--allow-upstream] [--hmac-secret-env VAR] [--json]
    python scripts/cochem_portal_link.py target-card [--repo-root .] [--team-id TEAM_XX] [--json]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

_SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from cochem_base.portal_binding import (
    PortalBindingError,
    load_and_verify_binding,
    load_binding_file,
    parse_binding_uri,
    resolve_team_target_card,
    write_project_binding,
)


def _emit_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True))


def _emit_error(message: str, *, as_json: bool) -> int:
    if as_json:
        _emit_json({"ok": False, "error": message})
    else:
        print(f"Error: {message}", file=sys.stderr)
    return 1


def _cmd_bind(args: argparse.Namespace) -> int:
    binding = parse_binding_uri(args.uri)
    path = write_project_binding(
        args.repo_root,
        binding,
        github_username=args.github_user,
        allow_upstream=args.allow_upstream,
    )
    saved = load_binding_file(args.repo_root)
    if args.json:
        _emit_json({"ok": True, "binding_path": str(path), "binding": saved})
        return 0
    print("Your CoChem-BASE fork is now linked to your course assignment!")
    print(f"  Term / Course : {saved['term']} / {saved['course']}")
    print(f"  Team / Seat   : {saved['team_id']} / {saved['seat_code']} (engine seat: {saved['canonical_seat_code']})")
    print(f"  Project Code  : {saved['project_code']}")
    print(f"  GitHub Fork   : {saved['fork_url']}")
    if saved.get("target_name"):
        formula = f" ({saved['target_formula']})" if saved.get("target_formula") else ""
        print(f"  Target        : {saved['target_name']}{formula}")
    print(f"  Saved To      : {path}")
    print("No personal info, emails, A-numbers, or secrets were saved.")
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    saved = load_binding_file(args.repo_root)
    if args.json:
        _emit_json({"ok": True, "linked": True, "binding": saved})
        return 0
    print("Portal Link Status: LINKED")
    print(f"  Term / Course : {saved['term']} / {saved['course']}")
    print(f"  Team / Seat   : {saved['team_id']} / {saved['seat_code']} (engine seat: {saved['canonical_seat_code']})")
    print(f"  Project Code  : {saved['project_code']}")
    print(f"  GitHub Fork   : {saved['fork_url']}")
    print(f"  Target Card   : {saved['target_card_path']}")
    if saved.get("target_name"):
        formula = f" ({saved['target_formula']})" if saved.get("target_formula") else ""
        print(f"  Target        : {saved['target_name']}{formula}")
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    secret: str | None = None
    if args.hmac_secret_env:
        secret = os.environ.get(args.hmac_secret_env)
        if not secret:
            raise PortalBindingError(
                f"Environment variable {args.hmac_secret_env!r} is not set or empty."
            )
    result = load_and_verify_binding(
        args.repo_root,
        expected_hmac_secret=secret,
        allow_upstream=args.allow_upstream,
    )
    saved = result["binding"]
    if args.json:
        _emit_json({
            "ok": True,
            "schema": result["schema"],
            "hmac_verified": result["hmac_verified"],
            "git_origin": result["git_origin"],
            "binding": saved,
            "target_card": {
                key: value
                for key, value in result["target_card"].items()
                if key != "card"
            },
        })
        return 0
    print("Portal Link Verification: OK")
    print(f"  Fork Origin   : {result['git_origin']['owner']}/{result['git_origin']['repo']}")
    print(f"  Team / Seat   : {saved['team_id']} / {saved['seat_code']} (engine seat: {saved['canonical_seat_code']})")
    print(f"  Target Card   : {saved['target_card_path']}")
    print(f"  HMAC Checked  : {'yes' if result['hmac_verified'] else 'skipped (no secret env provided)'}")
    return 0


def _cmd_target_card(args: argparse.Namespace) -> int:
    team_id = args.team_id
    if not team_id:
        saved = load_binding_file(args.repo_root)
        team_id = str(saved["team_id"])
    info = resolve_team_target_card(args.repo_root, team_id)
    if args.json:
        _emit_json({"ok": True, "target_card": info})
        return 0
    print(f"Target Card for {info['team_id']}")
    if info["target_name"]:
        print(f"  Molecule      : {info['target_name']}")
    if info["formula"]:
        print(f"  Formula       : {info['formula']}")
    if info["canonical_smiles"]:
        print(f"  SMILES        : {info['canonical_smiles']}")
    if info["inchikey_connectivity_14"]:
        print(f"  InChIKey-14   : {info['inchikey_connectivity_14']}")
    if info["family"]:
        print(f"  Family        : {info['family']}")
    print(f"  File          : {info['relative_path']}")
    if info["bench_safety_and_gcms_locks"]:
        print("  Safety Locks  :")
        for lock in info["bench_safety_and_gcms_locks"]:
            print(f"    - {lock}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cochem_portal_link",
        description="Link your CoChem-BASE GitHub fork to your course portal team assignment (zero PII).",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    bind_parser = subparsers.add_parser(
        "bind",
        help="Save your cochem://bind/v1/... URI into .cochem/project_binding.json",
    )
    bind_parser.add_argument("uri", help="Your personal cochem://bind/v1/... binding URI from the course portal")
    bind_parser.add_argument("--repo-root", type=Path, default=Path("."), help="Path to your CoChem-BASE fork")
    bind_parser.add_argument("--github-user", default=None, help="Your GitHub username (defaults to fork owner)")
    bind_parser.add_argument("--allow-upstream", action="store_true", help="Allow ProfJJK-CoChem origin (instructor tests only)")
    bind_parser.add_argument("--json", action="store_true", help="Print machine-readable JSON output")
    bind_parser.set_defaults(func=_cmd_bind)

    status_parser = subparsers.add_parser("status", help="Show the current portal link status for this fork")
    status_parser.add_argument("--repo-root", type=Path, default=Path("."), help="Path to your CoChem-BASE fork")
    status_parser.add_argument("--json", action="store_true", help="Print machine-readable JSON output")
    status_parser.set_defaults(func=_cmd_status)

    verify_parser = subparsers.add_parser("verify", help="Verify your binding file, Git fork origin, and target card")
    verify_parser.add_argument("--repo-root", type=Path, default=Path("."), help="Path to your CoChem-BASE fork")
    verify_parser.add_argument("--allow-upstream", action="store_true", help="Allow ProfJJK-CoChem origin (instructor tests only)")
    verify_parser.add_argument("--hmac-secret-env", default=None, help="Name of env var holding HMAC secret for verification")
    verify_parser.add_argument("--json", action="store_true", help="Print machine-readable JSON output")
    verify_parser.set_defaults(func=_cmd_verify)

    target_parser = subparsers.add_parser("target-card", help="Display your team's assigned molecule target card")
    target_parser.add_argument("--repo-root", type=Path, default=Path("."), help="Path to your CoChem-BASE fork")
    target_parser.add_argument("--team-id", default=None, help="Optional team ID override (e.g. TEAM_02)")
    target_parser.add_argument("--json", action="store_true", help="Print machine-readable JSON output")
    target_parser.set_defaults(func=_cmd_target_card)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except PortalBindingError as exc:
        return _emit_error(str(exc), as_json=bool(getattr(args, "json", False)))


if __name__ == "__main__":
    raise SystemExit(main())
