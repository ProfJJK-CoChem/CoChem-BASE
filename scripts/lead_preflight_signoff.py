#!/usr/bin/env python3
"""Group Project Lead (Seat L) Weekly Friday Google Drive Sign-Off & TargetCard Gatekeeper.

Verifies a team's `cochem.student-handoff/2` calculation bundle against the assigned
`targets/TEAM_0X_TargetCard.json` (formula/element counts, formal charge Q, multiplicity 2S+1),
enforces distinct 40-hex GitHub commit SHAs from rotating 8-pillar teammates (Rulings 5a/6a),
checks zero-PII hygiene (HC-4), embeds `seat_l_signoff: true` + `pillar_owner_commits` into
`handoff.json`, and emits `TEAM_0X_W<NN>_<sha8>.zip` + `.sha256` ready for the Friday 17:00 CT
Google Drive drop.
"""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys
import tempfile
import zipfile

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "student") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "student"))
import handoff  # noqa: E402

HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
WEEK_RE = re.compile(r"^W(?:0[1-9]|1[0-5])$")
VALID_PILLARS = frozenset(
    {
        "PILLAR-1-SYNTHESIS",
        "PILLAR-2-PURIFICATION",
        "PILLAR-3-SPECTROSCOPY",
        "PILLAR-4-LITERATURE",
        "PILLAR-5-COMPUTATIONAL",
        "PILLAR-6-WRITING",
        "PILLAR-7-SAFETY-GREEN-QA",
        "PILLAR-8-PROVENANCE-ARCHIVAL",
    }
)
STARTER_AI_LOG_MARKERS: tuple[str, ...] = (
    "_(fill in your name and Team ID",
    "_(fill in your assigned molecule",
    "_`<Your Name>, <YYYY-MM-DD>`_",
    "https://github.com/<your-username>/CoChem-BASE",
)


def parse_team_forks(raw: str | dict[str, str] | None) -> dict[str, str]:
    """Parse optional 4-fork mapping from JSON string, CSV `L=owner/repo,A=owner/repo,...`, or dict."""
    if raw is None:
        return {}
    if isinstance(raw, dict):
        items = raw.items()
    else:
        text = str(raw).strip()
        if not text:
            return {}
        if text.startswith("{"):
            parsed = json.loads(text)
            if not isinstance(parsed, dict):
                raise ValueError("--team-forks JSON must be an object mapping seat -> owner/repo.")
            items = parsed.items()
        else:
            pairs: list[tuple[str, str]] = []
            for part in text.split(","):
                tok = part.strip()
                if not tok:
                    continue
                if "=" not in tok:
                    raise ValueError(f"Invalid --team-forks entry {tok!r}; expected SEAT=owner/repo.")
                k, v = tok.split("=", 1)
                pairs.append((k.strip(), v.strip()))
            items = pairs
    out: dict[str, str] = {}
    for seat, repo in items:
        s_key = str(seat).strip().upper()
        r_val = str(repo).strip()
        if not s_key:
            raise ValueError("Team fork seat identifier cannot be empty.")
        if not REPO_SLUG_RE.match(r_val):
            raise ValueError(f"Invalid GitHub repository slug for seat {s_key}: {r_val!r} (expected owner/repo).")
        out[s_key] = r_val
    return dict(sorted(out.items()))


def parse_pillar_commit_spec(pillar_name: str, spec: str, default_repo: str) -> tuple[str, str]:
    """Parse `repo_owner/repo@40hex_sha` OR plain `40hex_sha` into `(repository, sha40)`."""
    raw = str(spec).strip()
    if "@" in raw:
        repo_part, sha_part = raw.rsplit("@", 1)
        repo_clean = repo_part.strip()
        sha_clean = sha_part.strip().lower()
        if not REPO_SLUG_RE.match(repo_clean):
            raise ValueError(
                f"Invalid repository slug in --pillar-commit for {pillar_name}: {repo_clean!r} (expected owner/repo@sha)."
            )
    else:
        repo_clean = str(default_repo).strip()
        sha_clean = raw.lower()
    if not HEX40_RE.match(sha_clean):
        raise ValueError(f"Invalid 40-hex commit SHA for {pillar_name}: {spec!r}")
    return repo_clean, sha_clean


def is_untouched_starter_ai_usage_log(ai_log_bytes: bytes) -> bool:
    """Return True if bundled AI_Usage_Log.md matches the untouched repo starter template (`UX-08`)."""
    repo_template = REPO_ROOT / "AI_Usage_Log.md"
    if repo_template.is_file():
        norm_in = ai_log_bytes.replace(b"\r\n", b"\n")
        norm_tpl = repo_template.read_bytes().replace(b"\r\n", b"\n")
        if hashlib.sha256(norm_in).hexdigest() == hashlib.sha256(norm_tpl).hexdigest():
            return True
    text = ai_log_bytes.decode("utf-8", errors="replace")
    return any(marker in text for marker in STARTER_AI_LOG_MARKERS)


def _match_vdw_guardrail(
    card: dict[str, object],
    *,
    actual_counts: dict[str, int],
    charge: int,
    multiplicity: int,
    explicit_partner_id: str | None = None,
) -> dict[str, object]:
    """Match an NCI dimer across ALL `vdw_1to1_complex_guardrails` entries (fail closed on 0 or >1)."""
    guardrails = card.get("vdw_1to1_complex_guardrails")
    if not isinstance(guardrails, list) or not guardrails:
        raise ValueError("TargetCard is missing vdw_1to1_complex_guardrails entries.")

    if explicit_partner_id and explicit_partner_id.strip().lower() != "auto":
        req = explicit_partner_id.strip().lower()
        by_id = [g for g in guardrails if str(g.get("partner_id", "")).strip().lower() == req]
        if len(by_id) != 1:
            valid_ids = [str(g.get("partner_id")) for g in guardrails]
            raise ValueError(
                f"UNKNOWN_VDW_PARTNER_ID: partner_id={explicit_partner_id!r} not found in TargetCard "
                f"vdw_1to1_complex_guardrails (expected one of {valid_ids})."
            )
        chosen = by_id[0]
        exp_counts = chosen["complex_element_counts"]
        exp_q, exp_m = int(chosen["charge"]), int(chosen["multiplicity"])
        if actual_counts != exp_counts or charge != exp_q or multiplicity != exp_m:
            raise ValueError(
                f"TARGET_CARD_MISMATCH for partner_id={chosen['partner_id']}: bundle has {actual_counts} "
                f"(Q={charge}, M={multiplicity}), expected {exp_counts} (Q={exp_q}, M={exp_m})."
            )
        return chosen

    matches = [
        g
        for g in guardrails
        if g.get("complex_element_counts") == actual_counts
        and int(g.get("charge", 0)) == charge
        and int(g.get("multiplicity", 1)) == multiplicity
    ]
    if len(matches) == 0:
        expected_desc = [
            f"{g.get('partner_id')}: {g.get('complex_element_counts')} (Q={g.get('charge')}, M={g.get('multiplicity')})"
            for g in guardrails
        ]
        raise ValueError(
            f"TARGET_CARD_MISMATCH (nci_dimer): bundle stoichiometry {actual_counts} (Q={charge}, M={multiplicity}) "
            f"matched 0 vdw_1to1_complex_guardrails entries; expected one of {expected_desc}."
        )
    if len(matches) > 1:
        ambig_ids = [str(g.get("partner_id")) for g in matches]
        raise ValueError(
            f"AMBIGUOUS_VDW_PARTNER_ID: bundle stoichiometry {actual_counts} (Q={charge}, M={multiplicity}) "
            f"matched {len(matches)} TargetCard entries ({ambig_ids}); pass --partner-id explicitly to disambiguate."
        )
    return matches[0]


def signoff_weekly_bundle(
    *,
    team_id: str,
    week_id: str,
    target_card_path: Path,
    bundle_zip_path: Path,
    pillar_commits: dict[str, str],
    out_dir: Path,
    ai_usage_log_path: Path | None = None,
    seat_l_exemption: bool = False,
    partner_id: str | None = None,
    team_forks: dict[str, str] | str | None = None,
    strict_ai_log: bool = False,
) -> tuple[Path, Path, str]:
    week_norm = week_id.upper()
    if not WEEK_RE.match(week_norm):
        raise ValueError(f"Invalid week_id {week_id!r}; expected W01..W15.")
    if not pillar_commits:
        raise ValueError("At least one --pillar-commit PILLAR-X=[owner/repo@]40hex_sha is required.")

    parsed_forks = parse_team_forks(team_forks)

    card = json.loads(target_card_path.read_text(encoding="utf-8"))
    if card.get("team_id") != team_id.upper():
        raise ValueError(f"TargetCard team_id {card.get('team_id')} != requested {team_id.upper()}")

    # Fail-closed integrity check on the incoming bundle BEFORE extracting or resealing
    incoming_sidecar = Path(f"{bundle_zip_path}.sha256")
    handoff.verify(
        bundle_zip_path,
        sidecar_path=incoming_sidecar if incoming_sidecar.is_file() else None,
    )

    with tempfile.TemporaryDirectory() as td:
        stage = Path(td) / "stage"
        stage.mkdir()
        with zipfile.ZipFile(bundle_zip_path, "r") as zf:
            zf.extractall(stage)

        h_file = stage / "handoff.json"
        if not h_file.is_file():
            raise FileNotFoundError("Input bundle is missing handoff.json")
        manifest = json.loads(h_file.read_text(encoding="utf-8"))

        default_repo = str(manifest.get("repository") or "ansacs/CoChem-BASE")
        norm_commits: dict[str, str] = {}
        norm_repos: dict[str, str] = {}
        pillar_records: dict[str, dict[str, str]] = {}
        for p_name, p_spec in pillar_commits.items():
            if p_name not in VALID_PILLARS:
                raise ValueError(f"Unknown pillar {p_name!r}; expected one of {sorted(VALID_PILLARS)}.")
            p_repo, sha_low = parse_pillar_commit_spec(p_name, p_spec, default_repo)
            norm_commits[p_name] = sha_low
            norm_repos[p_name] = p_repo
            pillar_records[p_name] = {"repository": p_repo, "commit": sha_low}

        if len(norm_commits) >= 2 and not seat_l_exemption:
            if len(set(norm_commits.values())) < len(norm_commits):
                raise ValueError(
                    "DUPLICATE_PILLAR_COMMIT_SHA: Distinct 40-hex GitHub commit SHAs are required across "
                    "rotated pillars unless --seat-l-exemption is explicitly authorized."
                )

        # Ensure AI_Usage_Log.md is included & check starter template hygiene (UX-08)
        ai_dest = stage / "AI_Usage_Log.md"
        if not ai_dest.is_file():
            src_ai = ai_usage_log_path or (REPO_ROOT / "AI_Usage_Log.md")
            if src_ai.is_file():
                ai_dest.write_bytes(src_ai.read_bytes())
            else:
                raise FileNotFoundError("AI_Usage_Log.md missing from bundle and repo root.")

        warnings_list: list[str] = []
        ai_untouched = is_untouched_starter_ai_usage_log(ai_dest.read_bytes())
        if ai_untouched:
            warn_msg = (
                "AI_USAGE_LOG_UNTOUCHED_STARTER_TEMPLATE: Bundled AI_Usage_Log.md still matches the "
                "untouched starter template; fill in your team details and milestone disclosures before final submission."
            )
            if strict_ai_log:
                raise ValueError(warn_msg)
            print(f"WARNING: {warn_msg}", file=sys.stderr)
            warnings_list.append(warn_msg)

        # Local TargetCard guardrail check before Seat L uploads to Google Drive
        wf_type = str(manifest.get("workflow_type", "conformer"))
        prim_xyz = stage / str(manifest.get("primary_xyz", "refined.xyz"))
        fr = handoff.frames(
            prim_xyz.read_text(encoding="utf-8"),
            charge=int(manifest["charge"]),
            multiplicity=int(manifest["multiplicity"]),
        )[0]
        actual_counts = dict(sorted(Counter(fr["symbols"]).items()))
        matched_partner_id: str | None = None

        if wf_type == "rxn_profile":
            exp_guard = card["wk10_track_b_nas_guardrails"]
            exp_counts = exp_guard["conserved_element_counts"]
            exp_q, exp_m = int(exp_guard["charge"]), int(exp_guard["multiplicity"])
            if actual_counts != exp_counts or int(manifest["charge"]) != exp_q or int(manifest["multiplicity"]) != exp_m:
                raise ValueError(
                    f"TARGET_CARD_MISMATCH for {team_id.upper()} ({wf_type}): bundle has {actual_counts} "
                    f"(Q={manifest['charge']}, M={manifest['multiplicity']}), expected {exp_counts} (Q={exp_q}, M={exp_m})."
                )
        elif wf_type == "nci_dimer":
            eff_partner = partner_id or (manifest.get("metadata") or {}).get("partner_id")
            match_g = _match_vdw_guardrail(
                card,
                actual_counts=actual_counts,
                charge=int(manifest["charge"]),
                multiplicity=int(manifest["multiplicity"]),
                explicit_partner_id=str(eff_partner) if eff_partner else None,
            )
            matched_partner_id = str(match_g["partner_id"])
        else:
            mono_g = card["monomer_guardrails"]
            exp_counts = mono_g["element_counts"]
            exp_q, exp_m = int(mono_g["charge"]), int(mono_g["multiplicity"])
            if actual_counts != exp_counts or int(manifest["charge"]) != exp_q or int(manifest["multiplicity"]) != exp_m:
                raise ValueError(
                    f"TARGET_CARD_MISMATCH for {team_id.upper()} ({wf_type}): bundle has {actual_counts} "
                    f"(Q={manifest['charge']}, M={manifest['multiplicity']}), expected {exp_counts} (Q={exp_q}, M={exp_m})."
                )

        meta = dict(manifest.get("metadata") or {})
        meta["home_institution"] = "Cumberland University"
        meta["team_id"] = team_id.upper()
        meta["week_id"] = week_norm
        meta["target_card_sha256"] = hashlib.sha256(target_card_path.read_bytes()).hexdigest()
        meta["seat_l_signoff"] = True
        if seat_l_exemption:
            meta["seat_l_exemption"] = True
        if matched_partner_id is not None:
            meta["partner_id"] = matched_partner_id
        meta["pillar_owner_commits"] = {k: v for k, v in sorted(norm_commits.items())}
        meta["pillar_owner_repositories"] = {k: v for k, v in sorted(norm_repos.items())}
        meta["pillar_owner_records"] = {k: v for k, v in sorted(pillar_records.items())}
        if parsed_forks:
            meta["team_forks"] = parsed_forks
        meta["ai_usage_log_starter_template_untouched"] = bool(ai_untouched)
        if warnings_list:
            meta["preflight_warnings"] = warnings_list
        manifest["metadata"] = meta

        # Update sibling handoff_manifest.json inside bundle if present (UX-66/UX-74)
        hm_file = stage / "handoff_manifest.json"
        if hm_file.is_file():
            hm_doc = json.loads(hm_file.read_text(encoding="utf-8"))
            hm_meta = dict(hm_doc.get("metadata") or {})
            if matched_partner_id is not None:
                hm_meta["partner_id"] = matched_partner_id
            if parsed_forks:
                hm_meta["team_forks"] = parsed_forks
            hm_meta["pillar_owner_records"] = meta["pillar_owner_records"]
            hm_doc["metadata"] = hm_meta
            hm_file.write_text(json.dumps(hm_doc, indent=2) + "\n", encoding="utf-8", newline="\n")

        # Write 2a 4-Fork COMMIT_SHAS_REGISTRY.json into bundle (pure LF)
        registry_doc = {
            "schema": "cochem.commit-shas-registry/2",
            "team_id": team_id.upper(),
            "week_id": week_norm,
            "default_repository": default_repo,
            "fork_protocol": "4_fork_2a" if parsed_forks or len(set(norm_repos.values())) > 1 else "single_fork_compat",
            "team_forks": parsed_forks,
            "pillars": {k: v for k, v in sorted(pillar_records.items())},
        }
        (stage / "COMMIT_SHAS_REGISTRY.json").write_text(
            json.dumps(registry_doc, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )

        manifest.pop("files_sha256", None)
        h_file.unlink()

        out_dir.mkdir(parents=True, exist_ok=True)
        tmp_out = Path(td) / "sealed"
        z_tmp, s_tmp, sha_full, _ = handoff.seal(stage, tmp_out, manifest)
        final_name = f"{team_id.upper()}_{week_norm}_{sha_full[:8]}.zip"
        final_zip = out_dir / final_name
        final_sha = out_dir / f"{final_name}.sha256"
        shutil.copyfile(z_tmp, final_zip)
        final_sha.write_text(f"{sha_full}  {final_name}\n", encoding="utf-8", newline="\n")
        handoff.verify(final_zip, sidecar_path=final_sha)
        return final_zip, final_sha, sha_full


def main() -> int:
    ap = argparse.ArgumentParser(description="Seat-L Weekly Preflight Sign-Off & TargetCard Verification CLI.")
    ap.add_argument("--team-id", required=True, help="e.g. TEAM_01..TEAM_06")
    ap.add_argument("--week-id", required=True, help="W01..W15")
    ap.add_argument("--target-card", type=Path, required=True)
    ap.add_argument("--bundle-zip", type=Path, required=True)
    ap.add_argument(
        "--pillar-commit",
        action="append",
        default=[],
        help="PILLAR-X=[owner/repo@]<40hex_sha> (repeatable; supports 4-fork 2a & single-fork compat)",
    )
    ap.add_argument(
        "--team-forks",
        default=None,
        help="Optional 4-fork mapping as JSON or CSV (e.g. L=handleL/CoChem-BASE,A=handleA/CoChem-BASE,...)",
    )
    ap.add_argument(
        "--partner-id",
        default=None,
        help="Optional explicit NCI dimer partner_id (e.g. H2O, CO2, D2O) to disambiguate identical stoichiometries.",
    )
    ap.add_argument("--ai-usage-log", type=Path, default=None)
    ap.add_argument(
        "--strict-ai-log",
        action="store_true",
        help="Fail closed if bundled AI_Usage_Log.md matches the untouched starter template (UX-08).",
    )
    ap.add_argument("--seat-l-exemption", action="store_true", help="Explicitly authorize identical pillar SHAs (e.g. approved makeup/solo exemption).")
    ap.add_argument("--output-dir", type=Path, required=True)
    args = ap.parse_args()

    commits: dict[str, str] = {}
    for item in args.pillar_commit:
        if "=" not in item:
            raise ValueError(f"Expected PILLAR-ID=[owner/repo@]40hex_sha, got {item!r}")
        k, v = item.split("=", 1)
        commits[k.strip()] = v.strip()

    z_out, s_out, digest = signoff_weekly_bundle(
        team_id=args.team_id,
        week_id=args.week_id,
        target_card_path=args.target_card,
        bundle_zip_path=args.bundle_zip,
        pillar_commits=commits,
        out_dir=args.output_dir,
        ai_usage_log_path=args.ai_usage_log,
        seat_l_exemption=bool(args.seat_l_exemption),
        partner_id=args.partner_id,
        team_forks=args.team_forks,
        strict_ai_log=bool(args.strict_ai_log),
    )
    print(json.dumps({"signed_zip": str(z_out), "sidecar": str(s_out), "sha256": digest}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
