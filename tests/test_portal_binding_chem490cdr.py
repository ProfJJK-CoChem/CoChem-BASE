"""Zero-mock tests for CHEM 490CDR solo slot binding (S01/S02/SOLO/PI) and TargetCards."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
CLI_SCRIPT = REPO_ROOT / "scripts" / "cochem_portal_link.py"
REAL_TARGETS_DIR = REPO_ROOT / "targets"

if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from cochem_base.portal_binding import (
    PortalBindingError,
    assert_zero_pii_and_secrets,
    compute_binding_hmac8,
    load_and_verify_binding,
    parse_binding_uri,
    resolve_team_dossier,
    resolve_team_target_card,
    write_project_binding,
)


def _init_solo_repo(repo_dir: Path, origin_url: str) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo_dir), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "remote", "add", "origin", origin_url], check=True)
    tdir = repo_dir / "targets"
    tdir.mkdir(parents=True, exist_ok=True)
    for fname in ("S01_H2_OCS_TargetCard.json", "S02_HCOOH_OCS_TargetCard.json", "VDW01_HCOOH_HSH_TargetCard.json"):
        shutil.copy2(REAL_TARGETS_DIR / fname, tdir / fname)
    return repo_dir


def _run_cli(args: list[str], extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, str(CLI_SCRIPT), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
        check=False,
    )


def test_starter_target_cards_schema_lf_and_zero_pii() -> None:
    expected = {
        "S01_H2_OCS_TargetCard.json": ("S01", "h2-ocs", "CH2OS", "CoChem-H2-OCS", "4D"),
        "S02_HCOOH_OCS_TargetCard.json": ("S02", "hcooh-ocs", "C2H2O3S", "CoChem-HCOOH-OCS", "5D/6D"),
    }
    for fname, (slot_id, target_id, hill, repo_name, dim) in expected.items():
        path = REAL_TARGETS_DIR / fname
        raw = path.read_bytes()
        assert b"\r" not in raw, f"CR byte found in {fname}"
        data = json.loads(raw.decode("utf-8"))
        assert_zero_pii_and_secrets(data)
        assert data["schema"] == "cochem.student-target-card/1"
        assert data["course_id"] == "CHEM490CDR"
        assert data["slot_id"] == slot_id
        assert data["target_id"] == target_id
        assert data["private_repo_name"] == repo_name
        assert data["repo_visibility"] == "private"
        assert data["pes_specification"]["dimensionality"] == dim
        assert data["pes_specification"]["pi_preflight_approval_required"] is True
        assert data["targets"][0]["complex_guardrails"]["hill_formula"] == hill
        # Spring 2027 schedule & hygiene: W08 is Spring Break, CU Colloquium replaced, verified Consensus URL, zero internal leaks
        raw_text = raw.decode("utf-8")
        assert "Colloquium" not in raw_text
        assert "PENDING_VERIFIED_CONSENSUS_SEARCH" not in raw_text
        assert "8-40 GHz" not in raw_text
        assert "8-18 GHz" in data["biweekly_milestone_schedule"]["biweekly_milestones"]["B4"]
        assert "Ka-band" in data["biweekly_milestone_schedule"]["biweekly_milestones"]["B4"]
        for forbidden in (
            "routing_matrix",
            "2026.12.21-v6.0.0-plus-invariant",
            "JobEnvelopeV6",
            "auto_launch_colab",
            "gcp_compute_frozen",
            "HC-4",
            "HC-1",
            "PW-",
            "AETHERDESK",
            "OWN-118",
        ):
            assert forbidden not in raw_text, f"Internal pipeline token {forbidden!r} leaked in {fname}"
        milestone_weeks = data["biweekly_milestone_schedule"]["milestone_weeks"]
        assert "W08" not in milestone_weeks
        assert milestone_weeks == ["W03", "W05", "W07", "W10", "W12", "W14", "W15", "W16"]
        if slot_id == "S02":
            assert (
                data["targets"][0]["consensus_url"]
                == "https://consensus.app/search/comprehensive-scientific-literature-review-and-dee/icu9-XSjQFO624Eb0f-DCg/"
            )
            coord_sys = data["pes_specification"]["coordinate_system"]
            assert "chi" in coord_sys
            assert "phi_2" not in coord_sys and "phi2" not in coord_sys


@pytest.mark.parametrize(
    ("slot_id", "seat_code", "expected_seat", "repo_name", "expected_formula"),
    [
        ("S01", "SOLO", "SOLO", "CoChem-H2-OCS", "CH2OS"),
        ("S01_H2_OCS", "SOLO", "SOLO", "CoChem-H2-OCS", "CH2OS"),
        ("S01_LaneA", "PI", "PI", "CoChem-HCOOH-HSH", "CH4O2S"),
        ("S02", "SOLO", "SOLO", "CoChem-HCOOH-OCS", "C2H2O3S"),
        ("S02_HCOOH_OCS", "SOLO", "SOLO", "CoChem-HCOOH-OCS", "C2H2O3S"),
        ("S02_LaneB", "SEAT_SOLO", "SOLO", "CoChem-HCOOH-OCS", "C2H2O3S"),
    ],
)
def test_solo_chem490cdr_slots_private_binding_and_target_resolution(
    tmp_path: Path,
    slot_id: str,
    seat_code: str,
    expected_seat: str,
    repo_name: str,
    expected_formula: str,
) -> None:
    repo = _init_solo_repo(
        tmp_path / f"{slot_id}_{seat_code}",
        f"https://github.com/solo-researcher/{repo_name}.git",
    )
    secret = "chem490cdr-solo-hmac-secret-2027"
    tag = compute_binding_hmac8(secret, "2027SP", "CHEM490CDR", slot_id, seat_code, "PRJ-6DPES", "solo-researcher")
    uri = f"cochem://bind/v1/2027SP/CHEM490CDR/{slot_id}/{seat_code}/PRJ-6DPES/{tag}"

    binding = parse_binding_uri(uri)
    assert binding.slot_id == slot_id
    assert binding.canonical_seat_code == expected_seat

    # Public visibility rejected fail-closed for CHEM490CDR
    with pytest.raises(PortalBindingError, match="repo_visibility='private'"):
        write_project_binding(repo, binding, repo_visibility="public")

    # Bind cleanly as private CoChem-[target]
    out_path = write_project_binding(repo, binding)
    assert b"\r" not in out_path.read_bytes()

    verified = load_and_verify_binding(repo, expected_hmac_secret=secret)
    assert verified["ok"] is True
    assert verified["hmac_verified"] is True
    assert verified["target_card"]["formula"] == expected_formula
    assert verified["binding"]["repo_visibility"] == "private"

    # CLI target-card --slot-id works
    card_res = _run_cli(["target-card", "--repo-root", str(repo), "--slot-id", slot_id, "--json"])
    assert card_res.returncode == 0, card_res.stderr
    assert json.loads(card_res.stdout)["target_card"]["formula"] == expected_formula


def test_chem490cdr_rejects_bad_repo_name_and_drive_urls(tmp_path: Path) -> None:
    bad_repo = _init_solo_repo(
        tmp_path / "wrong_name",
        "https://github.com/solo-researcher/random-private-repo.git",
    )
    uri = "cochem://bind/v1/2027SP/CHEM490CDR/S01/SOLO/PRJ-H2OCS/deadbeef"
    binding = parse_binding_uri(uri)
    with pytest.raises(PortalBindingError, match="CoChem-\\[target\\]"):
        write_project_binding(bad_repo, binding)

    with pytest.raises(PortalBindingError):
        parse_binding_uri("https://drive.google.com/drive/folders/abc#cureBind=Y29jaGVtOi8vYmluZC92MS8=")
    with pytest.raises(PortalBindingError):
        resolve_team_target_card(bad_repo, "S99")
    with pytest.raises(PortalBindingError):
        resolve_team_target_card(bad_repo, "S01_HCOOH_OCS")
    with pytest.raises(PortalBindingError):
        parse_binding_uri("cochem://bind/v1/2027SP/CHEM490CDR/S02_H2_OCS/SOLO/PRJ-H2OCS/deadbeef")


def test_target_card_rejects_empty_and_conflicting_card_ids(tmp_path: Path) -> None:
    repo = _init_solo_repo(
        tmp_path / "card_id_checks",
        "https://github.com/solo-researcher/CoChem-H2-OCS.git",
    )
    card_path = repo / "targets" / "S01_H2_OCS_TargetCard.json"
    base_card = json.loads(card_path.read_text(encoding="utf-8"))

    # 1. Missing team_id, slot_id, and slot_alias (empty card_ids) -> fail closed
    empty_card = dict(base_card)
    empty_card.pop("team_id", None)
    empty_card.pop("slot_id", None)
    empty_card.pop("slot_alias", None)
    card_path.write_text(json.dumps(empty_card, indent=2) + "\n", encoding="utf-8", newline="\n")
    with pytest.raises(PortalBindingError, match="missing required team_id/slot_id/slot_alias"):
        resolve_team_target_card(repo, "S01_H2_OCS")

    # 2. Blank string team_id -> fail closed
    blank_card = dict(empty_card, team_id="   ")
    card_path.write_text(json.dumps(blank_card, indent=2) + "\n", encoding="utf-8", newline="\n")
    with pytest.raises(PortalBindingError, match="invalid empty/non-string"):
        resolve_team_target_card(repo, "S01_H2_OCS")

    # 3. Conflicting explicit IDs (team_id=S01 vs slot_id=S02) -> fail closed
    conflict_card = dict(base_card, team_id="S01", slot_id="S02")
    card_path.write_text(json.dumps(conflict_card, indent=2) + "\n", encoding="utf-8", newline="\n")
    with pytest.raises(PortalBindingError, match="conflicting/mismatched IDs"):
        resolve_team_target_card(repo, "S01")

    # 4. Conflicting slot_alias (team_id=S01 vs slot_alias=S02_HCOOH_OCS) -> fail closed
    alias_conflict = dict(base_card, team_id="S01", slot_id="S01_H2_OCS", slot_alias="S02_HCOOH_OCS")
    card_path.write_text(json.dumps(alias_conflict, indent=2) + "\n", encoding="utf-8", newline="\n")
    with pytest.raises(PortalBindingError, match="conflicting/mismatched IDs"):
        resolve_team_target_card(repo, "S01_H2_OCS")

    # 5. Consistent alias IDs (team_id=S01, slot_id=S01_H2_OCS) -> accepted
    consistent_card = dict(base_card, team_id="S01", slot_id="S01_H2_OCS", slot_alias="S01_H2-OCS")
    card_path.write_text(json.dumps(consistent_card, indent=2) + "\n", encoding="utf-8", newline="\n")
    resolved = resolve_team_target_card(repo, "S01_H2_OCS")
    assert resolved["slot_id"] == "S01_H2_OCS"
    assert resolved["formula"] == "CH2OS"


def test_solo_slot_dossier_and_starter_xyz_no_value_error(tmp_path: Path) -> None:
    repo = _init_solo_repo(
        tmp_path / "solo_dossier",
        "https://github.com/solo-researcher/CoChem-H2-OCS.git",
    )
    # Create examples/student_inputs so starter-XYZ fallback path is exercised
    (repo / "examples" / "student_inputs").mkdir(parents=True, exist_ok=True)
    dossiers_dir = repo / "dossiers"
    dossiers_dir.mkdir(parents=True, exist_ok=True)

    consensus_url = (
        "https://consensus.app/search/provide-a-comprehensive-peer-reviewed-scientific-l/"
        "WL9aTtB3TF-gTn1lK0bM2g/"
    )
    for slot_id in ("S01", "S01_H2_OCS", "S02", "S02_HCOOH_OCS"):
        dossier_file = dossiers_dir / f"{slot_id}_Research_Dossier.md"
        dossier_file.write_text(
            f"# {slot_id} Solo Research Dossier\n\nLiterature: {consensus_url}\n",
            encoding="utf-8",
            newline="\n",
        )
        info = resolve_team_dossier(repo, slot_id)
        assert info["team_id"] == slot_id
        assert info["consensus_url"] == consensus_url
        assert info["starter_xyz_relative_path"] is None

    with pytest.raises(PortalBindingError, match="S01_H2_OCS"):
        resolve_team_dossier(repo, "BAD_SLOT")


def test_student_facing_cli_docstrings_and_help_token_hygiene() -> None:
    run_hook_cli_text = (REPO_ROOT / "scripts" / "cochem_run_hook.py").read_text(encoding="utf-8")
    run_hook_mod_text = (REPO_ROOT / "src" / "cochem_base" / "run_hook.py").read_text(encoding="utf-8")
    assert "HC-4" not in run_hook_cli_text
    assert "HC-4" not in run_hook_mod_text
    assert "FERPA zero-PII" in run_hook_cli_text
    assert "FERPA zero-PII" in run_hook_mod_text

    portal_help = _run_cli(["target-card", "--help"])
    assert portal_help.returncode == 0
    assert "S01_H2_OCS" in portal_help.stdout
    assert "S02_HCOOH_OCS" in portal_help.stdout
    assert "S01_LaneA" not in portal_help.stdout
    assert "S02_LaneB" not in portal_help.stdout

    hook_help = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "cochem_run_hook.py"), "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert hook_help.returncode == 0
    assert "S01_H2_OCS" in hook_help.stdout
    assert "S02_HCOOH_OCS" in hook_help.stdout
    assert "S01_LaneA" not in hook_help.stdout
