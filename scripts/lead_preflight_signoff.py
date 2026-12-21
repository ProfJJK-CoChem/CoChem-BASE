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
) -> tuple[Path, Path, str]:
    week_norm = week_id.upper()
    if not WEEK_RE.match(week_norm):
        raise ValueError(f"Invalid week_id {week_id!r}; expected W01..W15.")
    if not pillar_commits:
        raise ValueError("At least one --pillar-commit PILLAR-X=40hex_sha is required.")
    norm_commits: dict[str, str] = {}
    for p_name, p_sha in pillar_commits.items():
        if p_name not in VALID_PILLARS:
            raise ValueError(f"Unknown pillar {p_name!r}; expected one of {sorted(VALID_PILLARS)}.")
        sha_low = p_sha.lower()
        if not HEX40_RE.match(sha_low):
            raise ValueError(f"Invalid 40-hex commit SHA for {p_name}: {p_sha!r}")
        norm_commits[p_name] = sha_low

    if len(norm_commits) >= 2 and not seat_l_exemption:
        if len(set(norm_commits.values())) < len(norm_commits):
            raise ValueError(
                "DUPLICATE_PILLAR_COMMIT_SHA: Distinct 40-hex GitHub commit SHAs are required across "
                "rotated pillars unless --seat-l-exemption is explicitly authorized."
            )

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

        # Ensure AI_Usage_Log.md is included
        if not (stage / "AI_Usage_Log.md").is_file():
            src_ai = ai_usage_log_path or (REPO_ROOT / "AI_Usage_Log.md")
            if src_ai.is_file():
                (stage / "AI_Usage_Log.md").write_bytes(src_ai.read_bytes())
            else:
                raise FileNotFoundError("AI_Usage_Log.md missing from bundle and repo root.")

        # Local TargetCard guardrail check before Seat L uploads to Google Drive
        wf_type = str(manifest.get("workflow_type", "conformer"))
        prim_xyz = stage / str(manifest.get("primary_xyz", "refined.xyz"))
        fr = handoff.frames(
            prim_xyz.read_text(encoding="utf-8"),
            charge=int(manifest["charge"]),
            multiplicity=int(manifest["multiplicity"]),
        )[0]
        actual_counts = dict(sorted(Counter(fr["symbols"]).items()))

        if wf_type == "rxn_profile":
            exp_guard = card["wk10_track_b_nas_guardrails"]
            exp_counts = exp_guard["conserved_element_counts"]
            exp_q, exp_m = int(exp_guard["charge"]), int(exp_guard["multiplicity"])
        elif wf_type == "nci_dimer":
            partner = str(manifest.get("metadata", {}).get("partner_id", card["vdw_1to1_complex_guardrails"][0]["partner_id"]))
            match_g = next((g for g in card["vdw_1to1_complex_guardrails"] if g["partner_id"] == partner), card["vdw_1to1_complex_guardrails"][0])
            exp_counts = match_g["complex_element_counts"]
            exp_q, exp_m = int(match_g["charge"]), int(match_g["multiplicity"])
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
        meta["pillar_owner_commits"] = {k: v for k, v in sorted(norm_commits.items())}
        manifest["metadata"] = meta
        manifest.pop("files_sha256", None)
        h_file.unlink()

        out_dir.mkdir(parents=True, exist_ok=True)
        tmp_out = Path(td) / "sealed"
        z_tmp, s_tmp, sha_full, _ = handoff.seal(stage, tmp_out, manifest)
        final_name = f"{team_id.upper()}_{week_norm}_{sha_full[:8]}.zip"
        final_zip = out_dir / final_name
        final_sha = out_dir / f"{final_name}.sha256"
        shutil.copyfile(z_tmp, final_zip)
        final_sha.write_text(f"{sha_full}  {final_name}\n", encoding="utf-8")
        handoff.verify(final_zip, sidecar_path=final_sha)
        return final_zip, final_sha, sha_full


def main() -> int:
    ap = argparse.ArgumentParser(description="Seat-L Weekly Preflight Sign-Off & TargetCard Verification CLI.")
    ap.add_argument("--team-id", required=True, help="e.g. TEAM_01..TEAM_06")
    ap.add_argument("--week-id", required=True, help="W01..W15")
    ap.add_argument("--target-card", type=Path, required=True)
    ap.add_argument("--bundle-zip", type=Path, required=True)
    ap.add_argument("--pillar-commit", action="append", default=[], help="PILLAR-X=<40hex_sha> (repeatable)")
    ap.add_argument("--ai-usage-log", type=Path, default=None)
    ap.add_argument("--seat-l-exemption", action="store_true", help="Explicitly authorize identical pillar SHAs (e.g. approved makeup/solo exemption).")
    ap.add_argument("--output-dir", type=Path, required=True)
    args = ap.parse_args()

    commits: dict[str, str] = {}
    for item in args.pillar_commit:
        if "=" not in item:
            raise ValueError(f"Expected PILLAR-ID=40hex_sha, got {item!r}")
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
    )
    print(json.dumps({"signed_zip": str(z_out), "sidecar": str(s_out), "sha256": digest}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
