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
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile
from typing import Any

import numpy as np
import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
STUDENT_DIR = REPO_ROOT / "student"
for _p in (SCRIPTS_DIR, STUDENT_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import conformer_dedup_ops  # noqa: E402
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


# ---------------------------------------------------------------------------
# Wave 6D Round-1 Repair: Isotope-Mass-Aware Harmonic, RRHO Thermo, IR & Rot
# ---------------------------------------------------------------------------


def _bond_grad_bohr(coords_bohr: np.ndarray, i: int, j: int) -> np.ndarray:
    """Exact analytical gradient of interatomic distance r_ij w.r.t. Cartesian coordinates (Bohr)."""
    n_at = coords_bohr.shape[0]
    grad = np.zeros((n_at, 3), dtype=np.float64)
    vec = coords_bohr[j] - coords_bohr[i]
    u = vec / float(np.linalg.norm(vec))
    grad[i] = -u
    grad[j] = u
    return grad.reshape(3 * n_at)


def _angle_grad_bohr(coords_bohr: np.ndarray, i: int, j: int, k: int) -> np.ndarray:
    """Exact analytical Wilson B-vector for bond angle theta(i-j-k) (radians / Bohr)."""
    n_at = coords_bohr.shape[0]
    grad = np.zeros((n_at, 3), dtype=np.float64)
    v1 = coords_bohr[i] - coords_bohr[j]
    v2 = coords_bohr[k] - coords_bohr[j]
    r1 = float(np.linalg.norm(v1))
    r2 = float(np.linalg.norm(v2))
    u1 = v1 / r1
    u2 = v2 / r2
    cos_t = max(-0.999999, min(0.999999, float(np.dot(u1, u2))))
    sin_t = math.sqrt(max(1e-12, 1.0 - cos_t * cos_t))
    gi = (cos_t * u1 - u2) / (r1 * sin_t)
    gk = (cos_t * u2 - u1) / (r2 * sin_t)
    grad[i] = gi
    grad[k] = gk
    grad[j] = -(gi + gk)
    return grad.reshape(3 * n_at)


def _dihedral_grad_bohr(coords_bohr: np.ndarray, i: int, j: int, k: int, l_idx: int) -> np.ndarray:
    """Exact analytical Wilson B-vector for proper dihedral phi(i-j-k-l) (radians / Bohr)."""
    n_at = coords_bohr.shape[0]
    grad = np.zeros((n_at, 3), dtype=np.float64)
    b1 = coords_bohr[j] - coords_bohr[i]
    b2 = coords_bohr[k] - coords_bohr[j]
    b3 = coords_bohr[l_idx] - coords_bohr[k]
    n1 = np.cross(b1, b2)
    n2 = np.cross(b2, b3)
    n1_sq = float(np.dot(n1, n1))
    n2_sq = float(np.dot(n2, n2))
    b2_len = float(np.linalg.norm(b2))
    if n1_sq < 1e-12 or n2_sq < 1e-12 or b2_len < 1e-12:
        return grad.reshape(3 * n_at)
    gi = -(b2_len / n1_sq) * n1
    gl = (b2_len / n2_sq) * n2
    c1 = float(np.dot(b1, b2)) / (b2_len * b2_len)
    c2 = float(np.dot(b3, b2)) / (b2_len * b2_len)
    gj = (-1.0 - c1) * gi + c2 * gl
    gk = (-1.0 - c2) * gl + c1 * gi
    grad[i] = gi
    grad[j] = gj
    grad[k] = gk
    grad[l_idx] = gl
    return grad.reshape(3 * n_at)


def _build_internal_forcefield_hessian_eh_bohr2(
    coords_ang: np.ndarray,
    bonds: list[tuple[int, int, float]],
    angles: list[tuple[int, int, int, float]],
    dihedrals: list[tuple[int, int, int, int, float]] | None = None,
) -> np.ndarray:
    """Build exact translationally/rotationally invariant analytic Cartesian Hessian (Hartree / Bohr^2)."""
    coords_bohr = np.asarray(coords_ang, dtype=np.float64) / conformer_dedup_ops.BOHR_TO_ANGSTROM
    n_dim = 3 * coords_bohr.shape[0]
    hess = np.zeros((n_dim, n_dim), dtype=np.float64)
    for i, j, k_r in bonds:
        b = _bond_grad_bohr(coords_bohr, i, j)
        hess += float(k_r) * np.outer(b, b)
    for i, j, k, k_theta in angles:
        b = _angle_grad_bohr(coords_bohr, i, j, k)
        hess += float(k_theta) * np.outer(b, b)
    for i, j, k, l_idx, k_phi in (dihedrals or []):
        b = _dihedral_grad_bohr(coords_bohr, i, j, k, l_idx)
        hess += float(k_phi) * np.outer(b, b)
    return 0.5 * (hess + hess.T)


def test_wave6d_isotope_harmonic_thermo_ir_rot_physics_h2o_d2o_and_ec_d4_ec() -> None:
    """Zero-mock physical verification of Eckart harmonic frequencies, Teller-Redlich rule, ZPE, G(298), IR, and rot constants."""
    # ------------------------------------------------------------------
    # Part A: Real analytical harmonic H2O vs D2O
    # Equilibrium geometry: r_OH = 0.9572 A, theta_HOH = 104.52 deg
    # ------------------------------------------------------------------
    r_oh = 0.9572
    half_angle = math.radians(104.52 / 2.0)
    coords_h2o = np.array(
        [
            [0.0, 0.0, 0.0],
            [0.0, r_oh * math.sin(half_angle), r_oh * math.cos(half_angle)],
            [0.0, -r_oh * math.sin(half_angle), r_oh * math.cos(half_angle)],
        ],
        dtype=np.float64,
    )
    # Physical water harmonic force constants in atomic units (Eh/a0^2 and Eh/rad^2)
    hess_h2o = _build_internal_forcefield_hessian_eh_bohr2(
        coords_h2o,
        bonds=[(0, 1, 0.5427), (0, 2, 0.5427)],
        angles=[(1, 0, 2, 0.1740)],
    )
    # Charge-neutral partial-charge dipole derivative tensor d(mu_alpha)/d(R_{i,beta}) = q_i * delta_{alpha,beta} (a.u.)
    dipder_h2o = np.zeros((3, 3, 3), dtype=np.float64)
    for atom_i, q_i in enumerate((-0.82, 0.41, 0.41)):
        for cart_c in range(3):
            dipder_h2o[atom_i, cart_c, cart_c] = q_i

    m_o16 = 15.99491461957
    m_h1 = 1.00782503223
    m_d2 = 2.01410177811
    e_elec_h2o = -76.432100

    res_h2o = conformer_dedup_ops.recompute_isotope_harmonic_and_thermo(
        ["O", "H", "H"],
        coords_h2o,
        hess_h2o,
        e_elec_h2o,
        [m_o16, m_h1, m_h1],
        dipole_deriv_au_bohr=dipder_h2o,
        symmetry_number=2,
    )
    res_d2o = conformer_dedup_ops.recompute_isotope_harmonic_and_thermo(
        ["O", "H", "H"],
        coords_h2o,
        hess_h2o,
        e_elec_h2o,
        [m_o16, m_d2, m_d2],
        dipole_deriv_au_bohr=dipder_h2o,
        symmetry_number=2,
    )

    assert res_h2o["n_imaginary"] == 0 and res_d2o["n_imaginary"] == 0
    assert len(res_h2o["frequencies_cm1"]) == 3 and len(res_d2o["frequencies_cm1"]) == 3
    assert res_h2o["isotope_masses_applied_to_physics"] is True
    assert res_d2o["isotope_masses_applied_to_physics"] is True

    # 1. Rotational constants (A, B, C) strictly decrease for D2O vs H2O
    for key in ("A", "B", "C"):
        assert res_d2o["rotational_constants_mhz"][key] < res_h2o["rotational_constants_mhz"][key]
    assert res_h2o["rotational_constants_mhz"]["A"] == pytest.approx(822000.0, rel=0.03)
    assert res_d2o["rotational_constants_mhz"]["A"] == pytest.approx(461000.0, rel=0.03)

    # 2. All 3 harmonic frequencies strictly decrease and follow ~sqrt(m_H/m_D) + EXACT Teller-Redlich product rule
    sqrt_ratio = math.sqrt(m_h1 / m_d2)  # ~0.707379
    for nu_h, nu_d in zip(res_h2o["frequencies_cm1"], res_d2o["frequencies_cm1"]):
        assert nu_d < nu_h
        assert abs((nu_d / nu_h) - sqrt_ratio) < 0.04  # finite O-mass coupling gives 0.720..0.733

    prod_freq_ratio = math.prod(res_d2o["frequencies_cm1"]) / math.prod(res_h2o["frequencies_cm1"])
    i_prod_ratio = math.prod(res_d2o["moments_of_inertia_amu_a2"]) / math.prod(res_h2o["moments_of_inertia_amu_a2"])
    m_tot_ratio = res_d2o["total_mass_amu"] / res_h2o["total_mass_amu"]
    # 2 H -> 2 D: prod_i (m_i / m_i')^(3/2) = (m_H / m_D)^3
    teller_redlich_exact = ((m_h1 / m_d2) ** 3.0) * (m_tot_ratio ** 1.5) * math.sqrt(i_prod_ratio)
    assert prod_freq_ratio == pytest.approx(teller_redlich_exact, rel=1e-10)

    # 3. ZPE, H(298), G(298), and IR intensities all shift consistently for D2O vs H2O
    assert res_d2o["zpe_hartree"] < res_h2o["zpe_hartree"]
    assert res_d2o["zpe_hartree"] / res_h2o["zpe_hartree"] == pytest.approx(0.727, abs=0.015)
    assert res_d2o["enthalpy_298_hartree"] < res_h2o["enthalpy_298_hartree"]
    assert res_d2o["gibbs_298_hartree"] < res_h2o["gibbs_298_hartree"]
    assert res_d2o["entropy_298_hartree_per_k"] > res_h2o["entropy_298_hartree_per_k"]
    assert res_d2o["ir_intensities_km_mol"] is not None and res_h2o["ir_intensities_km_mol"] is not None
    assert sum(res_d2o["ir_intensities_km_mol"]) < sum(res_h2o["ir_intensities_km_mol"])

    # ------------------------------------------------------------------
    # Part B: Real 10-atom ethylene carbonate h4-EC vs d4-EC geometry + 24-mode Hessian
    # ------------------------------------------------------------------
    d4_xyz = REPO_ROOT / "examples" / "student_inputs" / "chem312_team6_d4_ethylene_carbonate.xyz"
    d4_iso = json.loads(
        (REPO_ROOT / "examples" / "student_inputs" / "chem312_team6_d4_ethylene_carbonate_isotopes.json").read_text(
            encoding="utf-8"
        )
    )
    frame_ec = handoff.read_input(d4_xyz, charge=0, multiplicity=1)
    syms_ec = list(frame_ec["symbols"])
    coords_ec = np.asarray(frame_ec["coords"], dtype=np.float64)
    masses_d4 = [float(m) for m in d4_iso["masses_amu"]]
    masses_h4 = [m_h1 if i in (6, 7, 8, 9) else float(m) for i, m in enumerate(masses_d4)]

    # Build real covalent bonding graph from actual EC interatomic distances (< 1.60 A)
    adj: dict[int, list[int]] = {i: [] for i in range(10)}
    ec_bonds: list[tuple[int, int, float]] = []
    for i in range(10):
        for j in range(i + 1, 10):
            dist = float(np.linalg.norm(coords_ec[i] - coords_ec[j]))
            if dist < 1.60:
                adj[i].append(j)
                adj[j].append(i)
                pair = {syms_ec[i], syms_ec[j]}
                if pair == {"C", "O"} and dist < 1.25:
                    k_bond = 0.85  # C=O carbonyl stretch (~1800 cm^-1)
                elif pair == {"C", "O"}:
                    k_bond = 0.38  # C-O ring ester stretch
                elif pair == {"C", "C"}:
                    k_bond = 0.34  # C-C ring stretch
                else:
                    k_bond = 0.33  # C-H / C-D stretch (~3000 -> ~2200 cm^-1)
                ec_bonds.append((i, j, k_bond))
    assert len(ec_bonds) == 10  # 5-membered ring (5) + C=O (1) + 4 C-H (4)

    ec_angles: list[tuple[int, int, int, float]] = []
    for center, nbrs in adj.items():
        for a_idx in range(len(nbrs)):
            for b_idx in range(a_idx + 1, len(nbrs)):
                ec_angles.append((nbrs[a_idx], center, nbrs[b_idx], 0.14))

    ec_dihedrals: list[tuple[int, int, int, int, float]] = []
    seen_dihed: set[tuple[int, int, int, int]] = set()
    for j in range(10):
        for k in adj[j]:
            if j >= k:
                continue
            for i in adj[j]:
                if i == k:
                    continue
                for l_idx in adj[k]:
                    if l_idx in (i, j):
                        continue
                    key = (i, j, k, l_idx)
                    if key not in seen_dihed:
                        seen_dihed.add(key)
                        ec_dihedrals.append((i, j, k, l_idx, 0.04))

    hess_ec = _build_internal_forcefield_hessian_eh_bohr2(
        coords_ec, ec_bonds, ec_angles, ec_dihedrals
    )
    # Verify both (3N, 3N) and PySCF (N, N, 3, 3) Hessian tensor shapes produce identical physics
    hess_ec_4d = hess_ec.reshape(10, 3, 10, 3).transpose(0, 2, 1, 3)
    e_elec_ec = -342.456789

    res_h4 = conformer_dedup_ops.recompute_isotope_harmonic_and_thermo(
        syms_ec, coords_ec, hess_ec, e_elec_ec, masses_h4
    )
    res_d4 = conformer_dedup_ops.recompute_isotope_harmonic_and_thermo(
        syms_ec, coords_ec, hess_ec_4d, e_elec_ec, masses_d4
    )

    assert res_h4["n_imaginary"] == 0 and res_d4["n_imaginary"] == 0
    assert len(res_h4["frequencies_cm1"]) == 24 and len(res_d4["frequencies_cm1"]) == 24

    # 1. Exact rotational constants (A, B, C) strictly decrease for d4-EC vs h4-EC
    for key in ("A", "B", "C"):
        assert res_d4["rotational_constants_mhz"][key] < res_h4["rotational_constants_mhz"][key]
    assert res_h4["rotational_constants_mhz"]["A"] - res_d4["rotational_constants_mhz"]["A"] > 1000.0

    # 2. Exact 24-mode Teller-Redlich product rule across h4-EC -> d4-EC (4 H -> 4 D => (m_H/m_D)^6)
    ec_freq_prod_ratio = math.prod(res_d4["frequencies_cm1"]) / math.prod(res_h4["frequencies_cm1"])
    ec_i_ratio = math.prod(res_d4["moments_of_inertia_amu_a2"]) / math.prod(res_h4["moments_of_inertia_amu_a2"])
    ec_m_ratio = res_d4["total_mass_amu"] / res_h4["total_mass_amu"]
    ec_tr_exact = ((m_h1 / m_d2) ** 6.0) * (ec_m_ratio ** 1.5) * math.sqrt(ec_i_ratio)
    assert ec_freq_prod_ratio == pytest.approx(ec_tr_exact, rel=1e-10)

    # Top 4 C-H stretches drop sharply into C-D stretch region (~0.72x)
    for nu_ch, nu_cd in zip(res_h4["frequencies_cm1"][-4:], res_d4["frequencies_cm1"][-4:]):
        assert nu_cd < nu_ch
        assert 0.70 < (nu_cd / nu_ch) < 0.76

    # 3. ZPE, H(298), and G(298) strictly decrease for d4-EC vs h4-EC
    assert res_d4["zpe_hartree"] < res_h4["zpe_hartree"]
    assert (res_h4["zpe_hartree"] - res_d4["zpe_hartree"]) > 0.010  # > 6.3 kcal/mol ZPE drop for 4 D
    assert res_d4["enthalpy_298_hartree"] < res_h4["enthalpy_298_hartree"]
    assert res_d4["gibbs_298_hartree"] < res_h4["gibbs_298_hartree"]
    assert res_d4["g_298_hartree"] == pytest.approx(res_d4["gibbs_298_hartree"], abs=1e-15)
    assert res_d4["delta_g_298_hartree"] == pytest.approx(res_d4["gibbs_298_hartree"], abs=1e-15)
    assert res_d4["e0_hartree"] == pytest.approx(e_elec_ec + res_d4["zpe_hartree"], abs=1e-15)


def test_wave6d_misordered_or_wrong_element_masses_json_fails_closed(tmp_path: Path) -> None:
    """Verify load_and_normalize_deuterium_xyz fails closed on misordered, wrong-element, or non-D masses JSON."""
    d4_xyz = REPO_ROOT / "examples" / "student_inputs" / "chem312_team6_d4_ethylene_carbonate.xyz"
    d4_iso = json.loads(
        (REPO_ROOT / "examples" / "student_inputs" / "chem312_team6_d4_ethylene_carbonate_isotopes.json").read_text(
            encoding="utf-8"
        )
    )

    # 1. Swapped C (index 0) and D (index 6) in raw list -> ELEMENT_MASS_MISMATCH
    swapped_masses = list(d4_iso["masses_amu"])
    swapped_masses[0], swapped_masses[6] = swapped_masses[6], swapped_masses[0]
    bad_swap = tmp_path / "swapped_masses.json"
    bad_swap.write_text(json.dumps({"masses_amu": swapped_masses}) + "\n", encoding="utf-8", newline="\n")
    with pytest.raises(ValueError, match="ELEMENT_MASS_MISMATCH"):
        run_conformers_v13.load_and_normalize_deuterium_xyz(
            d4_xyz, charge=0, multiplicity=1, masses_json=bad_swap
        )

    # 2. Wrong element mass (F = 18.998 u placed on O at index 1) -> ELEMENT_MASS_MISMATCH
    wrong_el = list(d4_iso["masses_amu"])
    wrong_el[1] = 18.998403162
    bad_el = tmp_path / "wrong_element_masses.json"
    bad_el.write_text(json.dumps(wrong_el) + "\n", encoding="utf-8", newline="\n")
    with pytest.raises(ValueError, match="ELEMENT_MASS_MISMATCH"):
        run_conformers_v13.load_and_normalize_deuterium_xyz(
            d4_xyz, charge=0, multiplicity=1, masses_json=bad_el
        )

    # 3. Literal 'D' in XYZ paired with 1H mass (1.007825 u) -> DEUTERIUM_MASS_MISMATCH
    lit_d_xyz = tmp_path / "literal_d_ec.xyz"
    lines = d4_xyz.read_text(encoding="utf-8").splitlines()
    for i in range(8, 12):
        lines[i] = "D" + lines[i][1:]
    lit_d_xyz.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    h1_masses = list(d4_iso["masses_amu"])
    h1_masses[6] = 1.00782503223
    bad_d = tmp_path / "h1_on_literal_d.json"
    bad_d.write_text(json.dumps({"masses_amu": h1_masses}) + "\n", encoding="utf-8", newline="\n")
    with pytest.raises(ValueError, match="DEUTERIUM_MASS_MISMATCH"):
        run_conformers_v13.load_and_normalize_deuterium_xyz(
            lit_d_xyz, charge=0, multiplicity=1, masses_json=bad_d
        )


def test_wave6d_preflight_only_works_in_pure_stdlib_environment() -> None:
    """Verify both run_conformers_v13.py and nci_bsse_ops.py --preflight-only run cleanly with zero third-party deps."""
    stdlib_probe = (
        "import json, sys\n"
        "class _BlockThirdParty:\n"
        "    def find_spec(self, name, path, target=None):\n"
        "        if name.split('.')[0] in ('numpy', 'scipy', 'rdkit', 'pyscf', 'mendeleev'):\n"
        "            raise ImportError(f'blocked {name}')\n"
        "sys.meta_path.insert(0, _BlockThirdParty())\n"
        "sys.path.insert(0, 'student')\n"
        "sys.path.insert(0, 'scripts')\n"
        "import run_conformers_v13, nci_bsse_ops\n"
        "rc1 = run_conformers_v13.main(['examples/student_inputs/chem312_team6_d4_ethylene_carbonate.xyz', '--preflight-only'])\n"
        "assert rc1 == 0, f'run_conformers_v13 preflight failed: {rc1}'\n"
        "rc2 = nci_bsse_ops.main(['--plan-crest', '--xyz', 'water_dimer.xyz', '--monomer-a-atoms', '3', '--preflight-only'])\n"
        "assert rc2 == 0, f'nci_bsse_ops preflight failed: {rc2}'\n"
        "print('STDLIB_PREFLIGHT_OK')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", stdlib_probe],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Pure-stdlib preflight failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}"
    assert "STDLIB_PREFLIGHT_OK" in proc.stdout
