#!/usr/bin/env python3
"""One-command student CLI to bind a personal CoChem-BASE repository to the course portal.

Usage:
    python scripts/cochem_portal_link.py bind "<URI or #cureBind= link>" [--repo-root .] [--github-user <user>] [--repo-visibility private|public] [--fork | --template-clone] [--course COURSE] [--allow-upstream] [--json]
    python scripts/cochem_portal_link.py status [--repo-root .] [--json]
    python scripts/cochem_portal_link.py verify [--repo-root .] [--allow-upstream] [--hmac-secret-env VAR] [--json]
    python scripts/cochem_portal_link.py target-card [--repo-root .] [--team-id TEAM_XX] [--json]
    python scripts/cochem_portal_link.py dossier [--repo-root .] [--team-id TEAM_XX] [--course COURSE] [--json]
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

from cochem_base.course_loader import normalize_course_selection
from cochem_base.portal_binding import (
    PortalBindingError,
    course_repo_policy,
    load_and_verify_binding,
    load_binding_file,
    parse_binding_uri,
    resolve_team_dossier,
    resolve_team_target_card,
    write_project_binding,
)


def normalize_cli_course(raw: str | None) -> str | None:
    """Normalize a typed CLI course string, silently aliasing 313/CHEM 313/CHEM313 to CHEM312."""
    if raw is None:
        return None
    try:
        return normalize_course_selection(raw)
    except ValueError as exc:
        raise PortalBindingError(str(exc)) from exc


def _safe_print(text: str = "", *, stream: Any = None) -> None:
    """Print text safely even when a piped Windows stream uses cp1252 or ASCII."""
    target = sys.stdout if stream is None else stream
    try:
        print(text, file=target)
    except UnicodeEncodeError:
        encoding = getattr(target, "encoding", None) or "ascii"
        safe_text = text.encode(encoding, errors="replace").decode(encoding, errors="replace")
        print(safe_text, file=target)


def _emit_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True))


def _emit_error(message: str, *, as_json: bool) -> int:
    if as_json:
        _emit_json({"ok": False, "error": message})
    else:
        _safe_print(f"Error: {message}", stream=sys.stderr)
    return 1


def _cmd_bind(args: argparse.Namespace) -> int:
    normalized_course = normalize_cli_course(args.course) if args.course is not None else None
    binding = parse_binding_uri(args.uri)
    if args.course is not None:
        binding_course_norm = normalize_cli_course(binding.course)
        if normalized_course != binding_course_norm:
            raise PortalBindingError(
                f"Course option {args.course!r} (normalized: {normalized_course!r}) "
                f"does not match binding URI course {binding.course!r} (normalized: {binding_course_norm!r})."
            )
    is_template_clone: bool | None = None
    if args.fork:
        is_template_clone = False
    elif args.template_clone:
        is_template_clone = True
    path = write_project_binding(
        args.repo_root,
        binding,
        github_username=args.github_user,
        allow_upstream=args.allow_upstream,
        repo_visibility=args.repo_visibility,
        is_template_clone=is_template_clone,
    )
    saved = load_binding_file(args.repo_root)
    policy = course_repo_policy(str(saved["course"]))
    if args.json:
        payload: dict[str, Any] = {
            "ok": True,
            "binding_path": str(path),
            "binding": saved,
            "repo_policy": policy.to_dict(),
        }
        if normalized_course is not None:
            payload["course_selection"] = normalized_course
        _emit_json(payload)
        return 0
    vis = saved.get("repo_visibility", policy.default_visibility)
    _safe_print("Your CoChem-BASE repository is now linked to your course assignment!")
    _safe_print(f"  Term / Course : {saved['term']} / {saved['course']}")
    _safe_print(f"  Team / Seat   : {saved['team_id']} / {saved['seat_code']} (engine seat: {saved['canonical_seat_code']})")
    _safe_print(f"  Project Code  : {saved['project_code']}")
    _safe_print(f"  GitHub Repo   : {saved['fork_url']} ({vis})")
    if saved.get("target_name"):
        formula = f" ({saved['target_formula']})" if saved.get("target_formula") else ""
        _safe_print(f"  Target        : {saved['target_name']}{formula}")
    if saved.get("dossier_path"):
        _safe_print(f"  Dossier       : {saved['dossier_path']}")
    _safe_print(f"  Saved To      : {path}")
    _safe_print("No personal info, emails, A-numbers, or secrets were saved.")
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    saved = load_binding_file(args.repo_root)
    policy = course_repo_policy(str(saved["course"]))
    if args.json:
        _emit_json({"ok": True, "linked": True, "binding": saved, "repo_policy": policy.to_dict()})
        return 0
    vis = saved.get("repo_visibility", policy.default_visibility)
    _safe_print("Portal Link Status: LINKED")
    _safe_print(f"  Term / Course : {saved['term']} / {saved['course']}")
    _safe_print(f"  Team / Seat   : {saved['team_id']} / {saved['seat_code']} (engine seat: {saved['canonical_seat_code']})")
    _safe_print(f"  Project Code  : {saved['project_code']}")
    _safe_print(f"  GitHub Repo   : {saved['fork_url']} ({vis})")
    _safe_print(f"  Target Card   : {saved['target_card_path']}")
    if saved.get("dossier_path"):
        _safe_print(f"  Dossier       : {saved['dossier_path']}")
    if saved.get("target_name"):
        formula = f" ({saved['target_formula']})" if saved.get("target_formula") else ""
        _safe_print(f"  Target        : {saved['target_name']}{formula}")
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
            "repo_policy": result["repo_policy"],
            "target_card": {
                key: value
                for key, value in result["target_card"].items()
                if key != "card"
            },
        })
        return 0
    _safe_print("Portal Link Verification: OK")
    _safe_print(f"  Fork Origin   : {result['git_origin']['owner']}/{result['git_origin']['repo']}")
    _safe_print(f"  Team / Seat   : {saved['team_id']} / {saved['seat_code']} (engine seat: {saved['canonical_seat_code']})")
    _safe_print(f"  Target Card   : {saved['target_card_path']}")
    _safe_print(f"  HMAC Checked  : {'yes' if result['hmac_verified'] else 'skipped (no secret env provided)'}")
    return 0


def _cmd_target_card(args: argparse.Namespace) -> int:
    team_id = args.team_id or getattr(args, "slot_id", None)
    if not team_id:
        saved = load_binding_file(args.repo_root)
        team_id = str(saved["team_id"])
    info = resolve_team_target_card(args.repo_root, team_id)
    if args.json:
        _emit_json({"ok": True, "target_card": info})
        return 0
    _safe_print(f"Target Card for {info['team_id']}")
    if info["target_name"]:
        _safe_print(f"  Molecule      : {info['target_name']}")
    if info["formula"]:
        _safe_print(f"  Formula       : {info['formula']}")
    if info["canonical_smiles"]:
        _safe_print(f"  SMILES        : {info['canonical_smiles']}")
    if info["inchikey_connectivity_14"]:
        _safe_print(f"  InChIKey-14   : {info['inchikey_connectivity_14']}")
    if info["family"]:
        _safe_print(f"  Family        : {info['family']}")
    _safe_print(f"  File          : {info['relative_path']}")
    if info["bench_safety_and_gcms_locks"]:
        _safe_print("  Safety Locks  :")
        for lock in info["bench_safety_and_gcms_locks"]:
            _safe_print(f"    - {lock}")
    return 0


def _cmd_dossier(args: argparse.Namespace) -> int:
    normalized_course = normalize_cli_course(args.course) if args.course is not None else None
    team_id = args.team_id or getattr(args, "slot_id", None)
    if not team_id:
        saved = load_binding_file(args.repo_root)
        team_id = str(saved["team_id"])
    info = resolve_team_dossier(args.repo_root, team_id)
    if args.json:
        payload: dict[str, Any] = {"ok": True, "dossier": info}
        if normalized_course is not None:
            payload["course_selection"] = normalized_course
        _emit_json(payload)
        return 0
    _safe_print(f"Research Dossier for {info['team_id']}")
    _safe_print(f"  Title         : {info['title']}")
    _safe_print(f"  Consensus URL : {info['consensus_url']}")
    target = info.get("target_card") or {}
    if target.get("target_name"):
        formula = f" ({target['formula']})" if target.get("formula") else ""
        _safe_print(f"  Target        : {target['target_name']}{formula}")
    if info.get("starter_xyz_relative_path"):
        _safe_print(f"  Starter XYZ   : {info['starter_xyz_relative_path']}")
    _safe_print(f"  Dossier File  : {info['relative_path']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cochem_portal_link",
        description="Link your personal CoChem-BASE GitHub repository to your course portal team assignment (zero PII).",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    bind_parser = subparsers.add_parser(
        "bind",
        help="Save your cochem://bind/v1/... URI or #cureBind= Target Dossier Link into .cochem/project_binding.json",
    )
    bind_parser.add_argument(
        "uri",
        help="Your personal cochem://bind/v1/... URI or https://...#cureBind=... Target Dossier Link",
    )
    bind_parser.add_argument("--repo-root", type=Path, default=Path("."), help="Path to your personal CoChem-BASE repository")
    bind_parser.add_argument("--github-user", default=None, help="Your GitHub username (defaults to repository owner)")
    bind_parser.add_argument(
        "--repo-visibility",
        choices=("private", "public"),
        default=None,
        help=(
            "Repository visibility (defaults by course: 'public' for CHEM312/CHEM312L "
            "Personal Public Fork; 'private' for CHEM490 Private Template)"
        ),
    )
    topology_group = bind_parser.add_mutually_exclusive_group()
    topology_group.add_argument(
        "--fork",
        action="store_true",
        help="Mark repository as a personal fork (default and required for CHEM312/CHEM312L)",
    )
    topology_group.add_argument(
        "--template-clone",
        action="store_true",
        help="Mark repository as a private template clone (default for CHEM490; rejected for CHEM312/CHEM312L)",
    )
    bind_parser.add_argument(
        "--course",
        default=None,
        help="Optional course code (313 / CHEM 313 aliases cleanly to CHEM312)",
    )
    bind_parser.add_argument("--allow-upstream", action="store_true", help="Allow ProfJJK-CoChem origin (instructor tests only)")
    bind_parser.add_argument("--json", action="store_true", help="Print machine-readable JSON output")
    bind_parser.set_defaults(func=_cmd_bind)

    status_parser = subparsers.add_parser("status", help="Show the current portal link status for this repository")
    status_parser.add_argument("--repo-root", type=Path, default=Path("."), help="Path to your personal CoChem-BASE repository")
    status_parser.add_argument("--json", action="store_true", help="Print machine-readable JSON output")
    status_parser.set_defaults(func=_cmd_status)

    verify_parser = subparsers.add_parser("verify", help="Verify your binding file, Git origin, target card, and dossier")
    verify_parser.add_argument("--repo-root", type=Path, default=Path("."), help="Path to your personal CoChem-BASE repository")
    verify_parser.add_argument("--allow-upstream", action="store_true", help="Allow ProfJJK-CoChem origin (instructor tests only)")
    verify_parser.add_argument("--hmac-secret-env", default=None, help="Name of env var holding HMAC secret for verification")
    verify_parser.add_argument("--json", action="store_true", help="Print machine-readable JSON output")
    verify_parser.set_defaults(func=_cmd_verify)

    target_parser = subparsers.add_parser("target-card", help="Display your team or solo slot's assigned molecule target card")
    target_parser.add_argument("--repo-root", type=Path, default=Path("."), help="Path to your personal CoChem-BASE repository")
    target_parser.add_argument("--team-id", default=None, help="Optional team/slot ID override (e.g. TEAM_02, S01, S02)")
    target_parser.add_argument("--slot-id", default=None, help="Optional solo slot ID alias (e.g. S01, S02, S01_H2_OCS, S02_HCOOH_OCS)")
    target_parser.add_argument("--json", action="store_true", help="Print machine-readable JSON output")
    target_parser.set_defaults(func=_cmd_target_card)

    dossier_parser = subparsers.add_parser("dossier", help="Display your team's offline research dossier and Consensus link")
    dossier_parser.add_argument("--repo-root", type=Path, default=Path("."), help="Path to your personal CoChem-BASE repository")
    dossier_parser.add_argument("--team-id", default=None, help="Optional team/slot ID override (e.g. TEAM_01, S01)")
    dossier_parser.add_argument("--slot-id", default=None, help="Optional solo slot ID alias (e.g. S01, S02)")
    dossier_parser.add_argument(
        "--course",
        default=None,
        help="Optional course code (313 / CHEM 313 aliases cleanly to CHEM312)",
    )
    dossier_parser.add_argument("--json", action="store_true", help="Print machine-readable JSON output")
    dossier_parser.set_defaults(func=_cmd_dossier)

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
