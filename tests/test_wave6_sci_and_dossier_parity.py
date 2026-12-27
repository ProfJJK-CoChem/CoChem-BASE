"""Zero-mock Wave 6B scientific & parity regression suite for CoChem-BASE.

Covers:
  - SCI-P0-02 / SYS-P0-05 / SYS-P1-12: Workflow 06 seals effective_dft_basis (def2-TZVPPD for Q=-1)
    into handoff.json['basis'] and metadata['dft_basis'] instead of raw DFT_BASIS, and defaults
    input_dir to neutral chem312_team1_nas_rxn matching charge='0'.
  - SYS-P0-06: Permanent 2-seat single-survivor emergency_pause_2_to_1 + SEAT_A2 in
    scripts/lead_preflight_signoff.py without weakening INVALID_MISSING_SEAT_SELF_L or
    3/4-seat < 2 active-seat guards, plus W08_Catchup and single_click_4b parity mode.
  - SCI-P1-01: d4-EC deuterium D->H geometry normalization preserving AME2020 masses_json in
    scripts/run_conformers_v13.py, examples/student_inputs/chem312_team6_d4_ethylene_carbonate.xyz,
    scripts/nci_bsse_ops.py, and .github/workflows/04_crest_nci_dimer_bsse.yml.
  - SYS-P0-07/10 & SCI-P0-03: Dossiers & dossiers/manifest.json SHA-256s, purged v1.3.1/Paper B1/
    r2SCAN-3c/DLPNO-CCSD(T)/CBS/unescaped <1|4> pipe, and pure LF endings.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
STUDENT_DIR = REPO_ROOT / "student"
for _p in (SCRIPTS_DIR, STUDENT_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import handoff  # noqa: E402
import lead_preflight_signoff  # noqa: E402
import nci_bsse_ops  # noqa: E402
import run_conformers_v13  # noqa: E402

FILLED_AI_LOG = (
    "# AI Usage Log\n"
    "TEAM_04: Zero unauthorized generative AI used for raw data.\n"
    "Contact: 12345+seatl@users.noreply.github.com\n"
)


def _extract_heredoc_py(step_run: str) -> str:
    marker = "python - <<'PY'\n"
    assert marker in step_run
    body = step_run.split(marker, 1)[1]
    assert "\nPY" in body
    return body.split("\nPY", 1)[0] + "\n"


def _seal_ec_bundle(tmp_path: Path, *, name: str, repository: str) -> Path:
    ec_xyz = (REPO_ROOT / "examples" / "student_inputs" / "chem312_team4_ethylene_carbonate.xyz").read_text(
        encoding="utf-8"
    )
    src = tmp_path / f"src_{name}"
    src.mkdir(parents=True, exist_ok=True)
    (src / "input.xyz").write_text(ec_xyz, encoding="utf-8", newline="\n")
    (src / "refined.xyz").write_text(ec_xyz, encoding="utf-8", newline="\n")
    (src / "handoff_manifest.json").write_text(
        json.dumps({"workflow_type": "conformer", "metadata": {}}) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (src / "AI_Usage_Log.md").write_text(FILLED_AI_LOG, encoding="utf-8", newline="\n")
    manifest: dict[str, Any] = {
        "workflow_type": "conformer",
        "input_name": f"{name}.xyz",
        "charge": 0,
        "multiplicity": 1,
        "length_unit": "angstrom",
        "method": "r2SCAN-D4",
        "basis": "def2-TZVP",
        "solvation": "gas",
        "solvent_name": None,
        "hessian_calculated": True,
        "n_imaginary_modes": 0,
        "course_id": "CHEM312",
        "collaborator_institution": "Tennessee Tech University",
        "target_continuation": "workstation",
        "starting_xyz": "input.xyz",
        "primary_xyz": "refined.xyz",
        "ensemble_xyz": None,
        "candidate_count": 1,
        "selected": "refined.xyz",
        "student_id": f"chem312_{name}",
        "repository": repository,
        "commit": "a" * 40,
        "run_id": "9600",
        "attempt": "1",
        "metadata": {},
    }
    zip_path, _, _, _ = handoff.seal(src, tmp_path / f"sealed_{name}", manifest)
    return zip_path


# ---------------------------------------------------------------------------
# SCI-P0-02 / SYS-P0-05 / SYS-P1-12: Workflow 06 effective_dft_basis & defaults
# ---------------------------------------------------------------------------


def test_wf06_seals_effective_dft_basis_for_anion_and_neutral_defaults(tmp_path: Path) -> None:
    wf06_path = REPO_ROOT / ".github" / "workflows" / "06_aimnet2_neb_pyscf_rxn_profile.yml"
    wf06_raw = wf06_path.read_text(encoding="utf-8")
    wf06 = yaml.safe_load(wf06_raw)
    inputs = wf06.get("on", wf06.get(True))["workflow_dispatch"]["inputs"]
    assert inputs["input_dir"]["default"] == "examples/student_inputs/chem312_team1_nas_rxn"
    assert inputs["charge"]["default"] == "0"

    # Execute real aggregate_and_seal heredoc with Q=-1 auto-upgraded def2-TZVPPD
    seal_steps = {s.get("name"): s.get("run", "") for s in wf06["jobs"]["aggregate_and_seal"]["steps"]}
    seal_script = _extract_heredoc_py(
        seal_steps["Seal and verify cochem.student-handoff/2 reaction profile bundle"]
    )
    runner_temp = tmp_path / "runner_temp"
    rxn_in = runner_temp / "rxn_input"
    rxn_out = runner_temp / "rxn_out"
    rxn_geom = rxn_out / "geometries"
    rxn_in.mkdir(parents=True)
    rxn_geom.mkdir(parents=True)

    t4_dir = REPO_ROOT / "examples" / "student_inputs" / "chem312_team4_rxn"
    for st in ("R", "TS1", "Int_tet", "TS2", "P"):
        shutil.copyfile(t4_dir / f"{st}.xyz", rxn_in / f"{st}.xyz")
        shutil.copyfile(t4_dir / f"{st}.xyz", rxn_geom / f"{st}.xyz")

    mlff_payload = {
        "pathway_mode": "stepwise_5pt",
        "input_mode": "5pt_explicit",
        "dft_gate_passed": True,
        "gate_overridden": False,
        "hessians": {"TS2": {"thermo": {"n_imag": 1}}},
    }
    results_payload = {
        "pathway_mode": "stepwise_5pt",
        "dft_method": "DF-wB97M-V",
        "dft_basis": "def2-TZVPPD",
        "standard_state": "1 M",
        "standard_state_shift_1atm_to_1M_kcal_mol": 1.894,
        "ts_n_imaginary_modes": {"TS1": 1, "TS2": 1},
        "states": {
            st: {"dft": {"basis": "def2-TZVPPD", "method_label": "DF-wB97M-V"}}
            for st in ("R", "TS1", "Int_tet", "TS2", "P")
        },
    }
    (rxn_out / "mlff_stage.json").write_text(json.dumps(mlff_payload) + "\n", encoding="utf-8", newline="\n")
    (rxn_out / "results.json").write_text(json.dumps(results_payload) + "\n", encoding="utf-8", newline="\n")

    env = dict(os.environ)
    env.update(
        {
            "RUNNER_TEMP": str(runner_temp),
            "RESOLVED_INPUT_NAME": "chem312_team4_rxn",
            "CHARGE": "-1",
            "MULTIPLICITY": "1",
            "SOLVENT_NAME": "acetonitrile",
            "TEMP_K": "298.15",
            "DFT_BASIS": "def2-TZVPP",
            "STAGE": "all",
            "DFT_GATE_PASSED": "true",
            "ALLOW_UNCONVERGED_DFT": "false",
            "COURSE_ID": "CHEM312",
            "TARGET_CONTINUATION": "workstation",
            "GITHUB_REPOSITORY": "student-a/CoChem-BASE",
            "GITHUB_SHA": "b" * 40,
            "GITHUB_RUN_ID": "60601",
            "GITHUB_RUN_ATTEMPT": "1",
        }
    )
    proc = subprocess.run(
        [sys.executable, "-c", seal_script],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"WF06 seal script failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}"
    zips = list((runner_temp / "handoff").glob("*.zip"))
    assert len(zips) == 1
    with zipfile.ZipFile(zips[0], "r") as zf:
        hj = json.loads(zf.read("handoff.json").decode("utf-8"))
    assert hj["basis"] == "def2-TZVPPD"
    assert hj["metadata"]["dft_basis"] == "def2-TZVPPD"
    assert hj["metadata"]["requested_dft_basis"] == "def2-TZVPP"
    assert hj["metadata"]["basis_downgrade"] is False
    assert hj["metadata"]["publication_eligible"] is True


# ---------------------------------------------------------------------------
# SYS-P0-06: Permanent 2-seat single-survivor emergency_pause_2_to_1
# ---------------------------------------------------------------------------


def test_sys_p0_06_emergency_pause_2_to_1_and_strict_3_4_seat_guards(tmp_path: Path) -> None:
    t4_path = REPO_ROOT / "targets" / "TEAM_04_TargetCard.json"
    z_in = _seal_ec_bundle(tmp_path, name="two_to_one", repository="lead2-org/CoChem-BASE")
    two_seat_forks = "SEAT_L2=lead2-org/CoChem-BASE,SEAT_A2=seata2-org/CoChem-BASE"
    lead_only_commits = {
        "PILLAR-5-COMPUTATIONAL": f"lead2-org/CoChem-BASE@{'1' * 40}",
        "PILLAR-6-WRITING": f"lead2-org/CoChem-BASE@{'2' * 40}",
    }

    # 1. Permanent 2-seat single-survivor (SEAT_A2 missing -> SEAT_L sole survivor) succeeds
    out_2_to_1 = tmp_path / "out_2_to_1"
    signed_zip, _, _ = lead_preflight_signoff.signoff_weekly_bundle(
        team_id="TEAM_04",
        week_id="W08_Catchup",
        target_card_path=t4_path,
        bundle_zip_path=z_in,
        pillar_commits=lead_only_commits,
        team_forks=two_seat_forks,
        missing_seats=["SEAT_A2"],
        out_dir=out_2_to_1,
        emergency_pause_2_to_1=True,
    )
    with zipfile.ZipFile(signed_zip, "r") as zf:
        delinq = json.loads(zf.read("SEAT_DELINQUENCY_MANIFEST.json").decode("utf-8"))
    assert delinq["missing_seats"] == ["SEAT_A"]
    assert delinq["compliant_active_seats"] == ["SEAT_L"]
    assert delinq["emergency_pause_2_to_1"] is True
    assert delinq["wet_synthesis_paused"] is True
    assert delinq["instructor_escalation_required"] is True

    # 2. INVALID_MISSING_SEAT_SELF_L remains strictly enforced even on 2-seat teams
    with pytest.raises(ValueError, match="INVALID_MISSING_SEAT_SELF_L"):
        lead_preflight_signoff.signoff_weekly_bundle(
            team_id="TEAM_04",
            week_id="W07",
            target_card_path=t4_path,
            bundle_zip_path=z_in,
            pillar_commits=lead_only_commits,
            team_forks=two_seat_forks,
            missing_seats=["SEAT_L2"],
            out_dir=tmp_path / "out_self_l2",
            emergency_pause_2_to_1=True,
        )

    # 3. 3-seat and 4-seat teams STILL enforce >= 2 active seats (never weakened!)
    three_seat_forks = "SEAT_L=lead2-org/CoChem-BASE,SEAT_A3=seata3-org/CoChem-BASE,SEAT_B3=seatb3-org/CoChem-BASE"
    with pytest.raises(ValueError, match="TOO_FEW_ACTIVE_SEATS"):
        lead_preflight_signoff.signoff_weekly_bundle(
            team_id="TEAM_04",
            week_id="W07",
            target_card_path=t4_path,
            bundle_zip_path=z_in,
            pillar_commits=lead_only_commits,
            team_forks=three_seat_forks,
            missing_seats=["SEAT_A3", "SEAT_B3"],
            out_dir=tmp_path / "out_3seat_fail",
        )
    with pytest.raises(ValueError, match="INVALID_EMERGENCY_PAUSE_2_TO_1"):
        lead_preflight_signoff.signoff_weekly_bundle(
            team_id="TEAM_04",
            week_id="W07",
            target_card_path=t4_path,
            bundle_zip_path=z_in,
            pillar_commits=lead_only_commits,
            team_forks=three_seat_forks,
            missing_seats=["SEAT_A3", "SEAT_B3"],
            out_dir=tmp_path / "out_3seat_flag_fail",
            emergency_pause_2_to_1=True,
        )

    # 4. single_click_4b parity mode allows 1 confirming seat while standard mode still requires >= 2
    p_dir = tmp_path / "parity_4b"
    p_dir.mkdir()
    (p_dir / "W08_Catchup_Seat_Redistribution_Parity_Log.md").write_text(
        "---\n"
        "team_id: TEAM_04\n"
        "block_id: B3_W06_W07\n"
        "week_id: W08_Catchup\n"
        "excused_absent_seat: SEAT_A2\n"
        "instructor_and_lead_notified_in_advance: true\n"
        "redistribution_case_applied: Case_2Seat_Pause\n"
        "parity_mode: single_click_4b\n"
        "parity_commit_path: results/seat_A/parity/W08_Catchup_for_seat_L/\n"
        "confirming_seats: [SEAT_L2]\n"
        "---\n",
        encoding="utf-8",
        newline="\n",
    )
    p_res = lead_preflight_signoff.validate_absent_seat_parity_paths(p_dir)
    assert p_res["parity_log_present"] is True
    assert p_res["parity_cases"][0]["confirming_seats"] == ["SEAT_L"]


# ---------------------------------------------------------------------------
# SCI-P1-01: d4-EC deuterium D->H normalization & WF04 masses_json wiring
# ---------------------------------------------------------------------------


def test_sci_p1_01_d4_ec_deuterium_normalization_and_wf04_masses_json(tmp_path: Path) -> None:
    d4_xyz = REPO_ROOT / "examples" / "student_inputs" / "chem312_team6_d4_ethylene_carbonate.xyz"
    d4_iso = REPO_ROOT / "examples" / "student_inputs" / "chem312_team6_d4_ethylene_carbonate_isotopes.json"
    iso_doc = json.loads(d4_iso.read_text(encoding="utf-8"))

    # 1. Starter d4-EC XYZ writes 'H' symbols (RDKit + handoff compatible) while preserving companion isotopes JSON
    frame = handoff.read_input(d4_xyz, charge=0, multiplicity=1)
    assert "D" not in frame["symbols"]
    assert frame["symbols"].count("H") == 4

    from rdkit import Chem

    mol = Chem.MolFromXYZBlock(d4_xyz.read_text(encoding="utf-8"))
    assert mol is not None and mol.GetNumAtoms() == 10

    # 2. run_conformers_v13 --preflight-only auto-discovers companion isotopes JSON
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "run_conformers_v13.py"),
            str(d4_xyz),
            "--preflight-only",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    pf = json.loads(proc.stdout)
    assert pf["status"] == "PREFLIGHT_OK"
    assert pf["deuterium_count"] == 4
    assert pf["masses_amu_sha256"] == iso_doc["masses_amu_sha256"]

    # 3. Literal 'D' symbols in a student-uploaded XYZ are mapped D->H while preserving AME2020 masses
    lit_d_xyz = tmp_path / "literal_d4_ec.xyz"
    lit_lines = d4_xyz.read_text(encoding="utf-8").splitlines()
    for i in range(8, 12):
        lit_lines[i] = "D" + lit_lines[i][1:]
    lit_d_xyz.write_text("\n".join(lit_lines) + "\n", encoding="utf-8", newline="\n")
    norm_frame, norm_text, masses_amu, masses_sha, deut_idx = run_conformers_v13.load_and_normalize_deuterium_xyz(
        lit_d_xyz, charge=0, multiplicity=1
    )
    assert "D" not in norm_frame["symbols"]
    assert deut_idx == [6, 7, 8, 9]
    assert masses_amu is not None and len(masses_amu) == 10
    assert all(abs(masses_amu[i] - 2.01410177811) < 1e-9 for i in deut_idx)
    assert masses_sha == iso_doc["masses_amu_sha256"]
    assert Chem.MolFromXYZBlock(norm_text) is not None

    # 4. WF04 nci_bsse_ops handles literal 'D' dimer XYZ cleanly with --masses-json and fails closed without it
    d2o_dimer = tmp_path / "literal_d2o_dimer.xyz"
    d2o_dimer.write_text(
        "6\nwater-d2o dimer\n"
        "O 0.000 0.000 0.000\n"
        "H 0.960 0.000 0.000\n"
        "H -0.240 0.927 0.000\n"
        "O 2.910 0.000 0.000\n"
        "D 3.300 0.750 0.000\n"
        "D 3.300 -0.750 0.000\n",
        encoding="utf-8",
        newline="\n",
    )
    d2o_masses = tmp_path / "d2o_masses.json"
    d2o_masses.write_text(
        json.dumps({"masses_amu": [15.99491462, 1.00782503, 1.00782503, 15.99491462, 2.01410178, 2.01410178]}) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    with pytest.raises(ValueError, match="EXPLICIT_MASSES_AMU_REQUIRED"):
        nci_bsse_ops.plan_crest_nci(
            xyz=str(d2o_dimer),
            monomer_a_atoms=3,
            partner_id="D2O",
            preflight_only=True,
        )
    nci_pf = nci_bsse_ops.plan_crest_nci(
        xyz=str(d2o_dimer),
        monomer_a_atoms=3,
        partner_id="D2O",
        masses_json=d2o_masses,
        preflight_only=True,
    )
    assert nci_pf["status"] == "PREFLIGHT_OK"
    assert nci_pf["partner_id"] == "D2O"
    assert nci_pf["masses_amu_sha256"] is not None

    wf04_raw = (REPO_ROOT / ".github" / "workflows" / "04_crest_nci_dimer_bsse.yml").read_text(encoding="utf-8")
    assert "validate_nci_isotope_masses" in wf04_raw
    assert "--masses-json" in wf04_raw


# ---------------------------------------------------------------------------
# SYS-P0-07/10 & SCI-P0-03: Dossiers, manifest.json SHA-256s, and README.md
# ---------------------------------------------------------------------------


def test_dossiers_manifest_sha256_and_banned_method_purge() -> None:
    manifest_path = REPO_ROOT / "dossiers" / "manifest.json"
    assert b"\r" not in manifest_path.read_bytes()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for idx in range(1, 7):
        team_id = f"TEAM_0{idx}"
        entry = manifest["teams"][team_id]
        dp = REPO_ROOT / entry["dossier_rel_path"]
        raw = dp.read_bytes()
        assert b"\r" not in raw, f"CRLF detected in {dp.name}"
        assert hashlib.sha256(raw).hexdigest() == entry["sha256"], f"manifest.json SHA mismatch for {dp.name}"
        text = raw.decode("utf-8")
        for forbidden in ("v1.3.1", "Paper B1", "r2SCAN-3c", "DLPNO-CCSD(T)/CBS", "ORCA DLPNO-CCSD(T)", "<1|4>"):
            assert forbidden not in text, f"Forbidden token {forbidden!r} still in {dp.name}"

    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "Friday 5:00 PM CT" in readme
    assert "Saturday 11:59 PM CT" in readme
    assert "Friday 17:00 CT" not in readme
    assert "3-leg Boys" not in readme
    assert "6-shard Barone" not in readme
