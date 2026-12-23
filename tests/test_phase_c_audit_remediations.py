"""Zero-Mock Wave D Phase C Audit Remediation Suite for CoChem-BASE (PC-01-GITHUB-BASE).

Verifies every P0/P1/P2 finding adjudicated in Wave D Phase B (#125 / #126):
  - POD6-01, POD6-03, POD6-06, POD6-12, POD6-15, POD6-16, POD4-13 (lead_preflight_signoff.py)
  - POD4-03 (purity_efactor_card.py --card-variant d2o_control & TargetCard deuterium_count==0)
  - POD1-08, POD5-05, POD5-17 (kraitchman_rs.py multi-sub guard, near-axis, H/D ZPVE, planar defect)
  - POD5-07, POD5-12, POD5-14 (nci_bsse_ops.py nozzle-T weighting, Ar relaxation, D2O masses_amu, basis_downgrade)
  - POD5-06, POD5-14 (gvpt2_shard_runner.py missing shard 11 PENDING, deuterium masses_amu)
  - POD5-13, POD1-20 (spcat_runner.py Pickett codes 200/1100/2000/40100/41000/50000, no A<->S alias, T=2.0 K)
  - POD4-05, POD4-26 (build_student_xyz.py [2H] isotope JSON & check-nas TS1/TS2 validation)
  - POD2-09 (stage_si_archive_candidate.py public Zenodo SI handle scrubbing)
  - POD5-04/05/06/08/15/16/18 (targets/TEAM_01..06_TargetCard.json)
  - POD4-29/5-09/5-12/5-13 (.github/workflows 90-day retention, basis_downgrade/gate_overridden, 07 quartics)
"""
from __future__ import annotations

import json
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

import numpy as np
import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
if str(REPO_ROOT / "student") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "student"))

import build_student_xyz  # noqa: E402
import fact_ledger  # noqa: E402
import gvpt2_shard_runner  # noqa: E402
import handoff  # noqa: E402
import kraitchman_rs  # noqa: E402
import lead_preflight_signoff  # noqa: E402
import nci_bsse_ops  # noqa: E402
import purity_efactor_card  # noqa: E402
import spcat_runner  # noqa: E402
import stage_si_archive_candidate  # noqa: E402
import vdw_titration_diff  # noqa: E402


def _make_monomer_bundle(
    tmp_path: Path,
    *,
    name: str,
    repository: str,
    extra_files: dict[str, str | bytes] | None = None,
) -> Path:
    t1_xyz = (REPO_ROOT / "examples" / "student_inputs" / "chem312_team1_propargyl_formate.xyz").read_text(
        encoding="utf-8"
    )
    manifest = handoff.StudentHandoffV2Manifest(
        workflow_type="conformer",
        input_name="chem312_team1_propargyl_formate.xyz",
        charge=0,
        multiplicity=1,
        method="r2SCAN-D4",
        basis="def2-TZVP",
        solvation="gas",
        solvent_name=None,
        hessian_calculated=True,
        n_imaginary_modes=0,
        course_id="CHEM312",
        collaborator_institution="Tennessee Tech University",
        target_continuation="workstation",
        starting_xyz="input.xyz",
        primary_xyz="refined.xyz",
        ensemble_xyz=None,
        candidate_count=1,
        selected="refined.xyz",
        student_id="chem312_team1",
        repository=repository,
        commit="1" * 40,
        run_id="9201",
        attempt="1",
        metadata={"energy_hartree": -305.06},
    )
    files: dict[str, str | bytes] = {
        "input.xyz": t1_xyz,
        "refined.xyz": t1_xyz,
        "handoff_manifest.json": json.dumps({"workflow_type": "conformer", "metadata": {}}) + "\n",
    }
    if extra_files:
        files.update(extra_files)
    z_in, _, _, _ = handoff.build_student_handoff_v2_zip(files, manifest, tmp_path / name)
    return z_in


def _make_minimal_png_with_text(text_keyword: str, text_val: str) -> bytes:
    """Build a valid minimal 1x1 PNG containing a tEXt chunk (pure stdlib, zero mocks)."""
    import zlib

    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = _chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
    txt = _chunk(b"tEXt", text_keyword.encode("latin-1") + b"\x00" + text_val.encode("latin-1"))
    idat = _chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00"))
    iend = _chunk(b"IEND", b"")
    return sig + ihdr + txt + idat + iend


def test_pod6_signoff_empty_team_forks_omission_4fork_g1_pii_ai_log_parity_and_schedule(tmp_path: Path) -> None:
    """Verify POD6-01, POD6-03, POD6-06, POD6-12, POD6-15, POD6-16, and POD4-13."""
    # POD6-16: Biweekly Saturday 23:59 CT schedule in docstring & CLI help
    src = (REPO_ROOT / "scripts" / "lead_preflight_signoff.py").read_text(encoding="utf-8")
    assert "Biweekly Saturday 23:59 CT staging->checked promotion" in src
    assert "Fri 23:59 CT -> Sun 06:00 CT sweep" in src

    filled_ai = "# AI Usage Log\nTEAM_01: Zero generative AI used.\nContact: 12345+seatl@users.noreply.github.com\n"
    t1_card = REPO_ROOT / "targets" / "TEAM_01_TargetCard.json"

    # POD6-01: Single-fork compat omits "team_forks" from COMMIT_SHAS_REGISTRY.json & handoff metadata!
    z_single = _make_monomer_bundle(
        tmp_path,
        name="single",
        repository="ansacs/CoChem-BASE",
        extra_files={"AI_Usage_Log.md": filled_ai},
    )
    z_signed, _, _ = lead_preflight_signoff.signoff_weekly_bundle(
        team_id="TEAM_01",
        week_id="W03",
        target_card_path=t1_card,
        bundle_zip_path=z_single,
        pillar_commits={
            "PILLAR-5-COMPUTATIONAL": "a" * 40,
            "PILLAR-8-PROVENANCE-ARCHIVAL": "b" * 40,
        },
        out_dir=tmp_path / "out_single",
    )
    with zipfile.ZipFile(z_signed, "r") as zf:
        reg = json.loads(zf.read("COMMIT_SHAS_REGISTRY.json").decode("utf-8"))
        hj = json.loads(zf.read("handoff.json").decode("utf-8"))
        hm = json.loads(zf.read("handoff_manifest.json").decode("utf-8"))
        assert "team_forks" not in reg
        assert "team_forks" not in hj["metadata"]
        assert "team_forks" not in hm["metadata"]
        assert hj["metadata"]["ai_usage_log_injected_from_repo_root"] is False
        assert hj["metadata"]["pre_seal_pii_secret_scan_passed"] is True

    # POD6-12: Missing AI_Usage_Log.md fails closed without --allow-root-ai-log; flags when allowed
    z_no_ai = _make_monomer_bundle(tmp_path, name="no_ai", repository="ansacs/CoChem-BASE")
    with pytest.raises(ValueError, match="MISSING_AI_USAGE_LOG"):
        lead_preflight_signoff.signoff_weekly_bundle(
            team_id="TEAM_01",
            week_id="W03",
            target_card_path=t1_card,
            bundle_zip_path=z_no_ai,
            pillar_commits={"PILLAR-5-COMPUTATIONAL": "a" * 40},
            out_dir=tmp_path / "out_no_ai",
        )
    z_root_ai, _, _ = lead_preflight_signoff.signoff_weekly_bundle(
        team_id="TEAM_01",
        week_id="W03",
        target_card_path=t1_card,
        bundle_zip_path=z_no_ai,
        pillar_commits={"PILLAR-5-COMPUTATIONAL": "a" * 40},
        out_dir=tmp_path / "out_root_ai",
        allow_root_ai_log=True,
    )
    with zipfile.ZipFile(z_root_ai, "r") as zf:
        hj_inj = json.loads(zf.read("handoff.json").decode("utf-8"))
        hm_inj = json.loads(zf.read("handoff_manifest.json").decode("utf-8"))
        assert hj_inj["metadata"]["ai_usage_log_injected_from_repo_root"] is True
        assert hm_inj["metadata"]["ai_usage_log_injected_from_repo_root"] is True

    # POD6-03 & POD6-15: 4-fork G1 mirror checks
    forks_str = "L=lead/CoChem-BASE,A=alice/CoChem-BASE,B=bob/CoChem-BASE,C=carol/CoChem-BASE"
    z_fork = _make_monomer_bundle(
        tmp_path,
        name="fork_alice",
        repository="alice/CoChem-BASE",
        extra_files={"AI_Usage_Log.md": filled_ai},
    )
    # Reject bare SHA when --team-forks is supplied
    with pytest.raises(ValueError, match="PILLAR_COMMIT_REPO_REQUIRED"):
        lead_preflight_signoff.signoff_weekly_bundle(
            team_id="TEAM_01",
            week_id="W03",
            target_card_path=t1_card,
            bundle_zip_path=z_fork,
            pillar_commits={"PILLAR-5-COMPUTATIONAL": "a" * 40},
            team_forks=forks_str,
            out_dir=tmp_path / "out_bare_sha",
        )
    # Reject upstream repo in --team-forks
    with pytest.raises(ValueError, match="UPSTREAM_FORK_REJECTED"):
        lead_preflight_signoff.signoff_weekly_bundle(
            team_id="TEAM_01",
            week_id="W03",
            target_card_path=t1_card,
            bundle_zip_path=z_fork,
            pillar_commits={"PILLAR-5-COMPUTATIONAL": f"alice/CoChem-BASE@{'a' * 40}"},
            team_forks="L=ProfJJK-CoChem/CoChem-BASE,A=alice/CoChem-BASE",
            out_dir=tmp_path / "out_upstream",
        )
    # Reject undeclared pillar fork
    with pytest.raises(ValueError, match="UNDECLARED_PILLAR_FORK"):
        lead_preflight_signoff.signoff_weekly_bundle(
            team_id="TEAM_01",
            week_id="W03",
            target_card_path=t1_card,
            bundle_zip_path=z_fork,
            pillar_commits={"PILLAR-5-COMPUTATIONAL": f"stranger/CoChem-BASE@{'a' * 40}"},
            team_forks=forks_str,
            out_dir=tmp_path / "out_undecl",
        )
    # Reject duplicate pillar fork without exemption
    with pytest.raises(ValueError, match="DUPLICATE_PILLAR_FORK_OR_AUTHOR"):
        lead_preflight_signoff.signoff_weekly_bundle(
            team_id="TEAM_01",
            week_id="W03",
            target_card_path=t1_card,
            bundle_zip_path=z_fork,
            pillar_commits={
                "PILLAR-5-COMPUTATIONAL": f"alice/CoChem-BASE@{'a' * 40}",
                "PILLAR-8-PROVENANCE-ARCHIVAL": f"alice/CoChem-BASE@{'b' * 40}",
            },
            team_forks=forks_str,
            out_dir=tmp_path / "out_dup_fork",
        )
    # Reject missing Seat L fork commit when 4-fork team_forks is active without exemption
    with pytest.raises(ValueError, match="MISSING_SEAT_L_FORK_COMMIT"):
        lead_preflight_signoff.signoff_weekly_bundle(
            team_id="TEAM_01",
            week_id="W03",
            target_card_path=t1_card,
            bundle_zip_path=z_fork,
            pillar_commits={
                "PILLAR-5-COMPUTATIONAL": f"alice/CoChem-BASE@{'a' * 40}",
                "PILLAR-8-PROVENANCE-ARCHIVAL": f"bob/CoChem-BASE@{'b' * 40}",
            },
            team_forks=forks_str,
            out_dir=tmp_path / "out_missing_seat_l",
        )
    # Reject undeclared bundle repository
    z_bad_bundle_repo = _make_monomer_bundle(
        tmp_path,
        name="bad_repo",
        repository="ProfJJK-CoChem/CoChem-BASE",
        extra_files={"AI_Usage_Log.md": filled_ai},
    )
    with pytest.raises(ValueError, match="UNDECLARED_BUNDLE_FORK"):
        lead_preflight_signoff.signoff_weekly_bundle(
            team_id="TEAM_01",
            week_id="W03",
            target_card_path=t1_card,
            bundle_zip_path=z_bad_bundle_repo,
            pillar_commits={"PILLAR-5-COMPUTATIONAL": f"alice/CoChem-BASE@{'a' * 40}"},
            team_forks=forks_str,
            out_dir=tmp_path / "out_bad_repo",
        )

    # POD6-06: Pre-seal PII & secret scanner (text + PNG metadata)
    for tag, bad_files in (
        ("anum", {"AI_Usage_Log.md": "Student ID A12345678 submitted\n"}),
        ("email", {"AI_Usage_Log.md": "Contact alice.smith@cumberland.edu\n"}),
        ("ghp", {"AI_Usage_Log.md": "token=ghp_1234567890abcdef123456\n"}),
        ("png_exif", {"AI_Usage_Log.md": filled_ai, "lab_photo.png": _make_minimal_png_with_text("Author", "alice@cumberland.edu")}),
    ):
        z_pii = _make_monomer_bundle(tmp_path, name=f"pii_{tag}", repository="ansacs/CoChem-BASE", extra_files=bad_files)
        with pytest.raises(ValueError, match="PRE_SEAL_PII_OR_SECRET_BLOCKED"):
            lead_preflight_signoff.signoff_weekly_bundle(
                team_id="TEAM_01",
                week_id="W03",
                target_card_path=t1_card,
                bundle_zip_path=z_pii,
                pillar_commits={"PILLAR-5-COMPUTATIONAL": "a" * 40},
                out_dir=tmp_path / f"out_pii_{tag}",
            )

    # POD4-13: Absent-seat swap path accepted when Seat_Redistribution_Parity_Log.md is present
    parity_case_payload = json.dumps({"absent_seat": "SEAT_A", "covering_seat": "SEAT_C", "week_id": "W05"}) + "\n"
    z_parity = _make_monomer_bundle(
        tmp_path,
        name="parity_ok",
        repository="ansacs/CoChem-BASE",
        extra_files={
            "AI_Usage_Log.md": filled_ai,
            "Seat_Redistribution_Parity_Log.md": "# Parity Log\nW05: SEAT_C covered bench; SEAT_A ran parity swap.\n",
            "results/seat_A/parity/W05_for_seat_C/parity_case.json": parity_case_payload,
        },
    )
    z_par_out, _, _ = lead_preflight_signoff.signoff_weekly_bundle(
        team_id="TEAM_01",
        week_id="W05",
        target_card_path=t1_card,
        bundle_zip_path=z_parity,
        pillar_commits={"PILLAR-5-COMPUTATIONAL": "d" * 40},
        out_dir=tmp_path / "out_parity",
    )
    with zipfile.ZipFile(z_par_out, "r") as zf:
        hj_p = json.loads(zf.read("handoff.json").decode("utf-8"))
        assert hj_p["metadata"]["seat_redistribution_parity_log_present"] is True
        assert len(hj_p["metadata"]["absent_seat_parity_cases"]) == 1
        assert hj_p["metadata"]["absent_seat_parity_cases"][0]["path"] == "results/seat_A/parity/W05_for_seat_C/parity_case.json"


def test_pod4_03_purity_card2_d2o_control_for_teams_04_05_and_strict_for_deuterated(tmp_path: Path) -> None:
    """Verify POD4-03: Teams 04/05 succeed on purity_card_2 with --card-variant d2o_control or TargetCard auto-detect."""
    out4 = tmp_path / "t4_pc2.json"
    # Auto-allowed via TEAM_04_TargetCard.json (deuterium_count == 0)
    p4 = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "purity_efactor_card.py"),
            "--team-id", "TEAM_04",
            "--card-kind", "purity_card_2",
            "--target-card", str(REPO_ROOT / "targets" / "TEAM_04_TargetCard.json"),
            "--product-mass-g", "0.40",
            "--total-input-mass-g", "1.20",
            "--gcms-purity-pct", "99.1",
            "--water-ppm", "22.0",
            "--parent-mz", "88.02",
            "--output-json", str(out4),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p4.returncode == 0, p4.stderr
    d4 = json.loads(out4.read_text(encoding="utf-8"))
    assert d4["card_variant"] == "d2o_control"
    assert d4["analytical_purity"]["expected_delta_da"] == 0
    assert d4["analytical_purity"]["isotopologue_ion_mz"] is None
    assert d4["analytical_purity"]["isotopologue_shift_verified"] is None
    assert d4["analytical_purity"]["isotopologue_verification_state"] == "NOT_APPLICABLE_D2O_CONTROL"
    assert d4["analytical_purity"]["d2o_control_mode"] is True

    # When measured --isotopologue-mz matching expected_delta_da=0 IS provided, verification becomes True
    d4_meas = purity_efactor_card.build_purity_card(
        team_id="TEAM_04",
        card_kind="purity_card_2",
        product_mass_g=0.40,
        total_input_mass_g=1.20,
        gcms_purity_pct=99.1,
        gcms_site="CU",
        solvent_lock="HPLC_MeOH",
        water_ppm=22.0,
        parent_mz=88.02,
        isotopologue_mz=88.02,
        target_card_path=REPO_ROOT / "targets" / "TEAM_04_TargetCard.json",
    )
    assert d4_meas["analytical_purity"]["isotopologue_shift_verified"] is True
    assert d4_meas["analytical_purity"]["isotopologue_verification_state"] == "MEASURED_D2O_CONTROL_PASS"

    # Explicit --card-variant d2o_control works for TEAM_05 even without --target-card
    out5 = tmp_path / "t5_pc2.json"
    p5 = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "purity_efactor_card.py"),
            "--team-id", "TEAM_05",
            "--card-kind", "purity_card_2",
            "--card-variant", "d2o_control",
            "--product-mass-g", "0.45",
            "--total-input-mass-g", "1.30",
            "--gcms-purity-pct", "98.8",
            "--water-ppm", "19.0",
            "--parent-mz", "102.03",
            "--output-json", str(out5),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p5.returncode == 0, p5.stderr
    assert json.loads(out5.read_text(encoding="utf-8"))["card_variant"] == "d2o_control"

    # Deuterated TEAM_01 MUST reject --card-variant d2o_control when paired with TEAM_01_TargetCard.json
    p1_bad = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "purity_efactor_card.py"),
            "--team-id", "TEAM_01",
            "--card-kind", "purity_card_2",
            "--card-variant", "d2o_control",
            "--target-card", str(REPO_ROOT / "targets" / "TEAM_01_TargetCard.json"),
            "--product-mass-g", "0.40",
            "--total-input-mass-g", "1.20",
            "--gcms-purity-pct", "99.0",
            "--water-ppm", "20.0",
            "--parent-mz", "84.02",
            "--output-json", str(tmp_path / "t1_bad.json"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p1_bad.returncode == 2
    assert "D2O_CONTROL_NOT_ALLOWED_FOR_DEUTERATED_TARGET" in p1_bad.stderr


def test_pod1_08_pod5_05_pod5_17_kraitchman_multisub_near_axis_zpve_and_planar_guard() -> None:
    """Verify Kraitchman refuses d4-EC (delta_m=4.025 u), stamps diagnostic override, flags near-axis & non-planar."""
    parent_abc = (7722.6, 3970.3, 2698.6)
    iso_abc = (6850.0, 3620.0, 2490.0)
    # 1. Fail closed on d4-EC 4.025 u
    with pytest.raises(ValueError, match="MULTI_ATOM_SUBSTITUTION_REJECTED"):
        kraitchman_rs.compute_kraitchman_rs(
            parent_abc_mhz=parent_abc,
            iso_abc_mhz=iso_abc,
            delta_mass_amu=4.025107,
            parent_mass_amu=88.016044,
        )
    # 2. Fail closed on n_substituted=2 even with small dm
    with pytest.raises(ValueError, match="MULTI_ATOM_SUBSTITUTION_REJECTED"):
        kraitchman_rs.compute_kraitchman_rs(
            parent_abc_mhz=parent_abc,
            iso_abc_mhz=iso_abc,
            delta_mass_amu=1.0,
            parent_mass_amu=88.016044,
            n_substituted=2,
        )
    # 3. Diagnostic override stamps kraitchman_single_sub_valid: False + recommendation
    diag = kraitchman_rs.compute_kraitchman_rs(
        parent_abc_mhz=parent_abc,
        iso_abc_mhz=iso_abc,
        delta_mass_amu=4.025107,
        parent_mass_amu=88.016044,
        n_substituted=4,
        allow_multi_sub_diagnostic=True,
    )
    assert diag["kraitchman_single_sub_valid"] is False
    assert "r0/rm" in str(diag["multi_substitution_recommendation"])

    # 3b. Single-atom 16O -> 18O substitution (dm = 2.004245 u) MUST PASS with kraitchman_single_sub_valid == True!
    m_o16 = np.array([12.0, 15.99491461957, 15.99491461957, 1.007825, 18.998403], dtype=np.float64)
    c_o16 = np.array(
        [[0.0, 0.0, 0.0], [1.4, 0.1, -0.4], [-1.3, -0.2, 0.5], [0.05, 1.25, 0.95], [0.2, -1.1, 1.85]],
        dtype=np.float64,
    )
    com_o0 = np.sum(m_o16[:, None] * c_o16, axis=0) / np.sum(m_o16)
    rc_o0 = c_o16 - com_o0
    in_o0 = sum(m * (float(np.dot(r, r)) * np.eye(3) - np.outer(r, r)) for m, r in zip(m_o16, rc_o0))
    ev_o0, _ = np.linalg.eigh(in_o0)
    abc_o0 = tuple(float(kraitchman_rs.ROT_CONST_CONVERSION_MHZ_AMU_A2 / v) for v in ev_o0)
    dm_o18 = 17.99915961286 - 15.99491461957  # +2.004245 u
    m_o18 = m_o16.copy()
    m_o18[1] += dm_o18
    com_o1 = np.sum(m_o18[:, None] * c_o16, axis=0) / np.sum(m_o18)
    rc_o1 = c_o16 - com_o1
    in_o1 = sum(m * (float(np.dot(r, r)) * np.eye(3) - np.outer(r, r)) for m, r in zip(m_o18, rc_o1))
    ev_o1, _ = np.linalg.eigh(in_o1)
    abc_o1 = tuple(float(kraitchman_rs.ROT_CONST_CONVERSION_MHZ_AMU_A2 / v) for v in ev_o1)
    res_o18 = kraitchman_rs.compute_kraitchman_rs(
        parent_abc_mhz=abc_o0,
        iso_abc_mhz=abc_o1,
        delta_mass_amu=dm_o18,
        parent_mass_amu=float(np.sum(m_o16)),
        label="EC_18O_carbonyl",
    )
    assert res_o18["kraitchman_single_sub_valid"] is True
    assert res_o18["any_imaginary_coordinate"] is False

    # 4. Non-planar parent (|Delta_parent| >= 0.5 u*A^2) requesting planar falls back to 3D nonplanar + near-axis & H/D caveat
    masses = np.array([12.0, 15.994915, 15.994915, 1.007825, 18.998403], dtype=np.float64)
    coords = np.array(
        [[0.0, 0.0, 0.0], [1.4, 0.1, -0.4], [-1.3, -0.2, 0.5], [0.05, 1.25, 0.95], [0.2, -1.1, 1.85]],
        dtype=np.float64,
    )
    com = np.sum(masses[:, None] * coords, axis=0) / np.sum(masses)
    rc = coords - com
    inertia = sum(m * (float(np.dot(r, r)) * np.eye(3) - np.outer(r, r)) for m, r in zip(masses, rc))
    evals, _ = np.linalg.eigh(inertia)
    abc0 = tuple(float(kraitchman_rs.ROT_CONST_CONVERSION_MHZ_AMU_A2 / v) for v in evals)
    m_iso = masses.copy()
    m_iso[3] += 1.006277
    com1 = np.sum(m_iso[:, None] * coords, axis=0) / np.sum(m_iso)
    rc1 = coords - com1
    inertia1 = sum(m * (float(np.dot(r, r)) * np.eye(3) - np.outer(r, r)) for m, r in zip(m_iso, rc1))
    evals1, _ = np.linalg.eigh(inertia1)
    abc1 = tuple(float(kraitchman_rs.ROT_CONST_CONVERSION_MHZ_AMU_A2 / v) for v in evals1)

    res_np = kraitchman_rs.compute_kraitchman_rs(
        parent_abc_mhz=abc0,
        iso_abc_mhz=abc1,
        delta_mass_amu=1.006277,
        parent_mass_amu=float(np.sum(masses)),
        mode="planar",
    )
    assert res_np["kraitchman_single_sub_valid"] is True
    assert res_np["effective_mode"] == "nonplanar"
    assert "NONPLANAR_FALLBACK" in str(res_np["planar_mode_diagnostic"])
    assert res_np["hd_zpve_caveat"] is not None
    # Verify near-axis warning fires when an axis has |r_s| < 0.15 A
    small_ax = kraitchman_rs._summarize_axis("a", 0.08 ** 2)
    assert small_ax["near_axis_warning"] is True
    assert "NEAR_AXIS_WARNING" in str(small_ax["note"])


def test_pod5_06_pod5_14_gvpt2_missing_shard_11_pending_and_isotope_masses(tmp_path: Path) -> None:
    """Verify deleting shard_11.json triggers PENDING and deuterium mode requires explicit masses_amu."""
    src_gv = (REPO_ROOT / "scripts" / "gvpt2_shard_runner.py").read_text(encoding="utf-8")
    assert "DEFAULT_N_SHARDS = 12" in src_gv
    assert "shard_id in 0..n_shards-1" in src_gv

    eq_xyz = tmp_path / "d2o.xyz"
    eq_xyz.write_text("3\nD2O\nO 0.0 0.0 0.117\nH 0.0 0.757 -0.469\nH 0.0 -0.757 -0.469\n", encoding="utf-8", newline="\n")

    # POD5-14: deuterium_count=2 without masses_amu MUST fail closed
    with pytest.raises(ValueError, match="EXPLICIT_ISOTOPE_MASSES_REQUIRED"):
        gvpt2_shard_runner.build_gvpt2_plan(
            xyz_path=eq_xyz, output_dir=tmp_path / "no_mass", n_shards=12, step_size=0.04, deuterium_count=2
        )
    # Passing 1H masses when deuterium_count=2 MUST also fail closed
    with pytest.raises(ValueError, match="DEUTERIUM_MASS_MISMATCH"):
        gvpt2_shard_runner.build_gvpt2_plan(
            xyz_path=eq_xyz,
            output_dir=tmp_path / "wrong_mass",
            n_shards=12,
            step_size=0.04,
            deuterium_count=2,
            masses_amu=[15.99491461957, 1.00782503223, 1.00782503223],
        )

    # Valid D2O masses_amu passes & hashes into plan and manifest; deleting shard_11 -> PENDING!
    d2o_masses = [15.99491461957, 2.01410177812, 2.01410177812]
    pdir = tmp_path / "plan12_d2o"
    sdir = tmp_path / "shards12_d2o"
    sdir.mkdir()
    plan = gvpt2_shard_runner.build_gvpt2_plan(
        xyz_path=eq_xyz,
        output_dir=pdir,
        n_shards=12,
        step_size=0.04,
        deuterium_count=2,
        masses_amu=d2o_masses,
        write_xyz_files=False,
    )
    assert plan["masses_amu_sha256"] == gvpt2_shard_runner.compute_masses_sha256(d2o_masses)

    h_eye = np.eye(9, dtype=np.float64).tolist()
    for sid in range(12):
        disp = {e["displacement_id"]: {"mode_index": e["mode_index"], "sign": e["sign"], "hessian": h_eye} for e in plan["shards"][str(sid)]}
        (sdir / f"shard_{sid}.json").write_text(json.dumps({"shard_id": sid, "displacements": disp}), encoding="utf-8", newline="\n")

    # Delete shard_11.json -> MUST fail closed with PENDING and missing_shards == [11]!
    (sdir / "shard_11.json").unlink()
    agg = gvpt2_shard_runner.aggregate_shards(
        plan_path=pdir / "gvpt2_plan.json",
        shards_dir=sdir,
        output_dir=tmp_path / "agg_missing_11",
    )
    assert agg["status"] == "PENDING"
    assert agg["complete"] is False
    assert agg["missing_shards"] == [11]
    assert agg["gvpt2_results"]["status"] == "PENDING"
    assert agg["masses_amu_sha256"] == plan["masses_amu_sha256"]
    assert "manifest_sha256" in agg


def test_pod5_07_pod5_12_pod5_14_nci_bsse_nozzle_temp_d2o_masses_and_downgrade(tmp_path: Path) -> None:
    """Verify nozzle-T weighting (never 2.0 K), Ar relaxation tag, D2O masses_amu guard, and basis_downgrade stamp."""
    ec_mon = tmp_path / "ec.xyz"
    build_student_xyz.build_monomer_from_smiles(smiles="O=C1OCCO1", out_path=ec_mon)
    ec_d2o = tmp_path / "ec_d2o.xyz"
    dim_info = build_student_xyz.build_dimer_with_partner(monomer_a_path=ec_mon, partner="D2O", out_path=ec_d2o)
    assert dim_info["deuterium_count"] == 2
    assert dim_info["isotopes_json"] is not None

    # POD5-14: D2O preflight WITHOUT masses_amu MUST fail closed
    with pytest.raises(ValueError, match="EXPLICIT_MASSES_AMU_REQUIRED"):
        nci_bsse_ops.plan_crest_nci(xyz=str(ec_d2o), monomer_a_atoms=10, partner_id="D2O", preflight_only=True)

    # With emitted *_isotopes.json it passes and hashes masses_amu_sha256
    pf = nci_bsse_ops.plan_crest_nci(
        xyz=str(ec_d2o),
        monomer_a_atoms=10,
        partner_id="D2O",
        masses_json=Path(dim_info["isotopes_json"]),
        preflight_only=True,
    )
    assert pf["partner_id"] == "D2O"
    assert pf["masses_amu_sha256"] == dim_info["masses_amu_sha256"]

    # POD5-07 & POD5-12: Aggregate shards at nozzle_temp_k=363.15 K with downgraded def2-SVP basis
    pdir = tmp_path / "p_d2o"
    sdir = tmp_path / "s_d2o"
    odir = tmp_path / "o_d2o"
    pdir.mkdir()
    (sdir / "shard_1").mkdir(parents=True)
    (sdir / "shard_2").mkdir(parents=True)
    (pdir / "input.xyz").write_bytes(ec_d2o.read_bytes())
    syms, coords, _ = build_student_xyz.read_xyz(ec_d2o)
    (pdir / "nci_plan.json").write_text(
        json.dumps(
            {
                "schema": "cochem.nci-bsse-plan/1",
                "input_name": ec_d2o.name,
                "monomer_a_atoms": 10,
                "monomer_b_atoms": 3,
                "partner_id": "D2O",
                "deuterium_count": 2,
                "masses_amu": dim_info["masses_amu"],
                "masses_amu_sha256": dim_info["masses_amu_sha256"],
                "charge": 0,
                "multiplicity": 1,
                "monomer_a_charge": 0,
                "monomer_a_multiplicity": 1,
                "monomer_b_charge": 0,
                "monomer_b_multiplicity": 1,
                "max_refine_conformers": 2,
                "crest_total_candidates": 2,
                "conformer_indices": [1, 2],
                "candidates": [],
            }
        ),
        encoding="utf-8",
        newline="\n",
    )
    # Conformer 2 is 0.001 Ha (~0.627 kcal/mol < 1.144 kcal/mol) above conformer 1 -> relaxes_in_ar == True!
    for idx, e_val in ((1, -418.7000), (2, -418.6990)):
        sd = sdir / f"shard_{idx}"
        (sd / f"shard_{idx}_refined.xyz").write_bytes(ec_d2o.read_bytes())
        bsse = vdw_titration_diff.compute_counterpoise_bsse(
            {
                "method": "wB97M-V",
                "basis": "def2-SVP",
                "solvation": "gas",
                "e_dimer_hartree": e_val,
                "e_monomer_a_hartree": -342.26,
                "e_monomer_b_hartree": -76.43,
                "e_monomer_a_dcbs_hartree": -342.2605,
                "e_monomer_b_dcbs_hartree": -76.4304,
            }
        )
        bsse["e_int_counterpoise_kcal_mol"] = bsse["delta_e_int_cp_kcal_mol"]
        bsse["bsse_correction_kcal_mol"] = bsse["bsse_kcal_mol"]
        (sd / f"shard_{idx}.json").write_text(
            json.dumps(
                {
                    "schema": "cochem.nci-bsse-shard/1",
                    "conformer_index": idx,
                    "partner_id": "D2O",
                    "status": "COMPLETE",
                    "opt_method": "r2SCAN-D4",
                    "opt_basis": "def2-SVP",
                    "bsse_method": "wB97M-V",
                    "bsse_basis": "def2-SVP",
                    "e_dimer_opt_hartree": e_val,
                    "g_298_hartree": e_val + 0.05,
                    "zpe_hartree": 0.07,
                    "hessian_calculated": True,
                    "n_imaginary_modes": 0,
                    "symbols": syms,
                    "coords": (coords + np.array([0.0, 0.0, 0.5 * idx])).tolist(),
                    "refined_xyz_name": f"shard_{idx}_refined.xyz",
                    "pyscf_log_name": f"shard_{idx}_pyscf.log",
                    "bsse_report": bsse,
                }
            ),
            encoding="utf-8",
            newline="\n",
        )
    # Refuses T_nozzle = 2.0 K!
    with pytest.raises(ValueError, match="INVALID_NOZZLE_TEMP_K"):
        nci_bsse_ops.aggregate_nci_shards(
            plan_path=pdir / "nci_plan.json", shards_dir=sdir, output_dir=odir, nozzle_temp_k=2.0
        )

    agg = nci_bsse_ops.aggregate_nci_shards(
        plan_path=pdir / "nci_plan.json", shards_dir=sdir, output_dir=odir, nozzle_temp_k=363.15
    )
    assert agg["basis_downgrade"] is True
    assert agg["masses_amu_sha256"] == dim_info["masses_amu_sha256"]
    bsse_out = json.loads((odir / "bsse_counterpoise.json").read_text(encoding="utf-8"))
    assert "delta_e_int_cp_2K" not in bsse_out["boltzmann_weighted_cp_kcal_mol"]
    assert bsse_out["boltzmann_weighted_cp_kcal_mol"]["nozzle_temp_k"] == pytest.approx(363.15)
    assert bsse_out["basis_downgrade"] is True
    assert bsse_out["publication_eligible"] is False
    cands = {c["conformer_index"]: c for c in bsse_out["dimer_conformer_refinement"]["candidates"]}
    assert "boltzmann_weight_2K" not in cands[1]
    assert cands[2]["relaxes_in_ar"] is True
    assert cands[2]["energy_gap_below_400cm1_ar_relaxation_candidate"] is True
    assert cands[2]["ar_relaxation_caveat"] == "barrier_height_not_computed_energy_gap_proxy"


def test_pod5_13_pod1_20_spcat_pickett_sign_codes_no_alias_and_default_2k(tmp_path: Path) -> None:
    """Verify exact Pickett codes (A: 200/1100/2000/40100/41000; S: 40100/50000), zero A<->S alias, T=2.0 K."""
    cfg_a = spcat_runner.SPCATDeckConfig(
        a_mhz=7722.6,
        b_mhz=3970.3,
        c_mhz=2698.6,
        reduction="A",
        dj_khz=0.50,
        djk_khz=1.25,
        dk_khz=2.50,
        delta_j_khz=0.12,
        delta_k_khz=0.65,
        mu_a=4.9,
    )
    assert cfg_a.temperature_k == pytest.approx(2.0)
    var_a_p, int_a_p = spcat_runner.write_pickett_decks(cfg_a, tmp_path / "a_red")
    var_a = var_a_p.read_text(encoding="utf-8")
    assert "200      -0.000500000" in var_a
    assert "1100      -0.001250000" in var_a
    assert "2000      -0.002500000" in var_a
    assert "40100      -0.000120000" in var_a
    assert "41000      -0.000650000" in var_a
    assert "2.000" in int_a_p.read_text(encoding="utf-8")

    # S-reduction exact Pickett codes: 40100=+d1, 50000=+d2
    cfg_s = spcat_runner.SPCATDeckConfig(
        a_mhz=7722.6,
        b_mhz=3970.3,
        c_mhz=2698.6,
        reduction="S",
        dj_khz=0.48,
        djk_khz=1.30,
        dk_khz=2.45,
        d1_khz=-0.12,
        d2_khz=-0.02,
        mu_a=4.9,
    )
    var_s_p, _ = spcat_runner.write_pickett_decks(cfg_s, tmp_path / "s_red")
    var_s = var_s_p.read_text(encoding="utf-8")
    assert "40100      -0.000120000" in var_s
    assert "50000      -0.000020000" in var_s
    assert "41000" not in var_s

    # Fail closed on unsafe A<->S aliasing (Pydantic wraps MethodologyViolationError as ValidationError subclass of ValueError)
    with pytest.raises(ValueError, match="WATSON_REDUCTION_MISMATCH"):
        spcat_runner.SPCATDeckConfig(
            a_mhz=7722.6, b_mhz=3970.3, c_mhz=2698.6, reduction="A", d1_khz=-0.12
        )
    with pytest.raises(ValueError, match="WATSON_REDUCTION_MISMATCH"):
        spcat_runner.SPCATDeckConfig(
            a_mhz=7722.6, b_mhz=3970.3, c_mhz=2698.6, reduction="S", delta_j_khz=0.12
        )


def test_pod4_05_pod4_26_build_student_xyz_isotopes_and_check_nas_ts1_ts2(tmp_path: Path) -> None:
    """Verify [2H] SMILES isotope mass JSON emission and check-nas validation of TS1.xyz & TS2.xyz."""
    # d4-EC SMILES -> 10 atoms, C3D4O3, 4 D atoms at 2.01410177812 u
    d4_out = tmp_path / "d4_ethylene_carbonate.xyz"
    d4_res = build_student_xyz.build_monomer_from_smiles(
        smiles="[2H]C1([2H])OC(=O)OC1([2H])[2H]",
        out_path=d4_out,
    )
    assert d4_res["n_atoms"] == 10
    assert d4_res["deuterium_count"] == 4
    assert d4_res["isotopic_hill_formula"] == "C3D4O3"
    assert Path(d4_res["isotopes_json"]).is_file()
    iso_doc = json.loads(Path(d4_res["isotopes_json"]).read_text(encoding="utf-8"))
    assert sum(1 for m in iso_doc["masses_amu"] if abs(m - 2.01410177812) < 1e-6) == 4

    # DCOOR (Team 1 formyl-d1) -> C4H3DO2, 1 D atom
    d1_out = tmp_path / "propargyl_formate_d1.xyz"
    d1_res = build_student_xyz.build_monomer_from_smiles(smiles="[2H]C(=O)OCC#C", out_path=d1_out)
    assert d1_res["n_atoms"] == 10
    assert d1_res["deuterium_count"] == 1
    assert d1_res["isotopic_hill_formula"] == "C4H3DO2"

    # check-nas validates optional TS1.xyz & TS2.xyz and fails closed if TS1.xyz has swapped atom order
    t4_rxn = REPO_ROOT / "examples" / "student_inputs" / "chem312_team4_rxn"
    ok_nas = build_student_xyz.check_nas_directory(input_dir=t4_rxn)
    assert ok_nas["valid"] is True
    assert set(ok_nas["optional_ts_checked"]) == {"TS1.xyz", "TS2.xyz"}

    bad_ts_dir = tmp_path / "bad_ts"
    bad_ts_dir.mkdir()
    for fname in ("R.xyz", "Int_tet.xyz", "P.xyz", "TS1.xyz", "TS2.xyz"):
        (bad_ts_dir / fname).write_bytes((t4_rxn / fname).read_bytes())
    ts1_lines = (bad_ts_dir / "TS1.xyz").read_text(encoding="utf-8").splitlines()
    for idx in range(3, len(ts1_lines)):
        if ts1_lines[2].split()[0] != ts1_lines[idx].split()[0]:
            ts1_lines[2], ts1_lines[idx] = ts1_lines[idx], ts1_lines[2]
            break
    (bad_ts_dir / "TS1.xyz").write_text("\n".join(ts1_lines) + "\n", encoding="utf-8", newline="\n")
    bad_nas = build_student_xyz.check_nas_directory(input_dir=bad_ts_dir)
    assert bad_nas["valid"] is False
    assert any("ELEMENT_ORDER_MISMATCH (TS1.xyz" in err for err in bad_nas["errors"])


def test_pod2_09_stage_si_scrubs_personal_fork_handles(tmp_path: Path) -> None:
    """Verify public Zenodo SI outputs scrub personal GitHub fork handles and keep only TEAM_0X, SEAT_Y, and SHAs."""
    res_dir = tmp_path / "m4_results"
    res_dir.mkdir()
    art = res_dir / "spcat_summary.json"
    art.write_text(json.dumps({"schema": "cochem.spcat-catalog/1", "status": "COMPLETE"}) + "\n", encoding="utf-8", newline="\n")
    fl_path = res_dir / "FactLedger.json"
    ledger = fact_ledger.build_fact_ledger(artifact_paths=[art], base_dir=res_dir)
    fl_path.write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8", newline="\n")

    # Stage raw COMMIT_SHAS_REGISTRY.json with personal handles inside results_dir
    raw_reg = {
        "schema": "cochem.commit-shas-registry/2",
        "team_id": "TEAM_03",
        "week_id": "W14",
        "default_repository": "alice_personal/CoChem-BASE",
        "team_forks": {
            "L": "lead_student/CoChem-BASE",
            "A": "alice_personal/CoChem-BASE",
            "B": "bob_handle/CoChem-BASE",
            "C": "carol_dev/CoChem-BASE",
        },
        "pillars": {
            "PILLAR-5-COMPUTATIONAL": {"repository": "alice_personal/CoChem-BASE", "commit": "a" * 40, "seat": "A"},
            "PILLAR-8-PROVENANCE-ARCHIVAL": {"repository": "bob_handle/CoChem-BASE", "commit": "b" * 40, "seat": "B"},
        },
    }
    (res_dir / "COMMIT_SHAS_REGISTRY.json").write_text(json.dumps(raw_reg, indent=2) + "\n", encoding="utf-8", newline="\n")
    (res_dir / "handoff.json").write_text(
        json.dumps(
            {
                "schema": "cochem.student-handoff/2",
                "repository": "alice_personal/CoChem-BASE",
                "metadata": {
                    "team_id": "TEAM_03",
                    "team_forks": raw_reg["team_forks"],
                    "pillar_owner_repositories": {"PILLAR-5-COMPUTATIONAL": "alice_personal/CoChem-BASE"},
                    "pillar_owner_records": raw_reg["pillars"],
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )

    si_out = res_dir / "si_release_candidate"
    dc = stage_si_archive_candidate.stage_release_candidate("TEAM_03", res_dir, fl_path, si_out)
    assert dc["personal_fork_handles_scrubbed"] is True
    pub_reg_path = si_out / "COMMIT_SHAS_REGISTRY_PUBLIC.json"
    pub_handoff_path = si_out / "handoff_public.json"
    assert pub_reg_path.is_file()
    assert pub_handoff_path.is_file()
    pub_reg_text = pub_reg_path.read_text(encoding="utf-8")
    pub_handoff_text = pub_handoff_path.read_text(encoding="utf-8")
    readme_text = (si_out / "README_DATA_DICTIONARY.md").read_text(encoding="utf-8")
    dc_text = (si_out / "datacite_candidate.json").read_text(encoding="utf-8")
    sums_text = (si_out / "SHA256SUMS.txt").read_text(encoding="utf-8")

    for leaked in ("alice_personal", "bob_handle", "lead_student", "carol_dev"):
        assert leaked not in pub_reg_text
        assert leaked not in pub_handoff_text
        assert leaked not in readme_text
        assert leaked not in dc_text
        assert leaked not in sums_text

    pub_reg = json.loads(pub_reg_text)
    assert pub_reg["team_id"] == "TEAM_03"
    assert pub_reg["seats"] == ["SEAT_A", "SEAT_B", "SEAT_C", "SEAT_L"]
    assert pub_reg["pillars"]["PILLAR-5-COMPUTATIONAL"] == {"commit": "a" * 40, "seat": "SEAT_A"}
    assert "COMMIT_SHAS_REGISTRY_PUBLIC.json" in sums_text
    assert "COMMIT_SHAS_REGISTRY.json" not in sums_text
    assert "handoff_public.json" in sums_text
    assert "  handoff.json" not in sums_text


def test_pod5_target_cards_and_workflows_phase_c_invariants() -> None:
    """Verify TEAM_01..06 TargetCards and all 5 GitHub workflows match Phase C invariants & pure LF."""
    expected_iso_formulas = {
        "TEAM_01": "C4H3DO2",
        "TEAM_02": "C3H3DF2O2",
        "TEAM_03": "C3H2DF3O2",
        "TEAM_04": "C3H4O3",
        "TEAM_05": "C4H6O3",
        "TEAM_06": "C3D4O3",
    }
    for tid, exp_iso in expected_iso_formulas.items():
        tp = REPO_ROOT / "targets" / f"{tid}_TargetCard.json"
        assert b"\r\n" not in tp.read_bytes(), f"CRLF in {tp.name}"
        card = json.loads(tp.read_text(encoding="utf-8"))
        assert card["isotopologue_guardrails"]["isotopic_hill_formula"] == exp_iso
        assert "12-Shard" in card["weekly_checkpoint_schedule"]["compute_trigger_weeks"]["W07"]
        nr = card["ttu_nozzle_regime"]
        for k in ("bp_C", "dHvap_kJ_mol", "P_25C_torr", "reservoir_T_C", "seed_fraction_target", "valve_T_limit_check", "regime_class"):
            assert k in nr, f"{tid} missing ttu_nozzle_regime.{k}"

    t1 = json.loads((REPO_ROOT / "targets" / "TEAM_01_TargetCard.json").read_text(encoding="utf-8"))
    t1_locks = " ".join(t1["bench_safety_and_gcms_locks"])
    assert "HARD SAFETY LOCK" in t1_locks and "Cu/Ag/brass" in t1_locks and "acetylide" in t1_locks

    t4 = json.loads((REPO_ROOT / "targets" / "TEAM_04_TargetCard.json").read_text(encoding="utf-8"))
    t4_d2o = next(g for g in t4["vdw_1to1_complex_guardrails"] if g["partner_id"] == "D2O")
    assert t4_d2o["isotopic_hill_formula"] == "C3H4D2O4"

    t6 = json.loads((REPO_ROOT / "targets" / "TEAM_06_TargetCard.json").read_text(encoding="utf-8"))
    assert "r0/rm" in t6["isotopologue_guardrails"]["label"]
    assert "13C/18O" in t6["isotopologue_guardrails"]["label"]
    assert t6["secondary_monomer_guardrails"]["n_atoms_total"] == 15
    assert any(g["partner_id"] == "EC_EMC_heterodimer" and g["complex_n_atoms_total"] == 25 for g in t6["vdw_1to1_complex_guardrails"])
    assert not any(g["partner_id"] == "EMC_monomer" for g in t6["vdw_1to1_complex_guardrails"])

    # Workflows: retention-days: 90 on EVERY actions/upload-artifact step + provenance stamps + 05 name + 06 markers + 07 quartics
    wf_names = [
        "student_conformers.yml",
        "04_crest_nci_dimer_bsse.yml",
        "05_gvpt2_6shard_anharmonic.yml",
        "06_aimnet2_neb_pyscf_rxn_profile.yml",
        "07_spcat_8_18ghz_prediction.yml",
    ]
    for wfn in wf_names:
        wfp = REPO_ROOT / ".github" / "workflows" / wfn
        raw = wfp.read_bytes()
        assert b"\r\n" not in raw, f"CRLF in {wfn}"
        text = raw.decode("utf-8")
        doc = yaml.safe_load(text)
        upload_count = 0
        for job in (doc.get("jobs") or {}).values():
            for step in job.get("steps") or []:
                uses = str(step.get("uses") or "")
                if uses.startswith("actions/upload-artifact@"):
                    upload_count += 1
                    assert (step.get("with") or {}).get("retention-days") == 90, f"{wfn} upload missing retention-days: 90"
        assert upload_count >= 1

    wf04_doc = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "04_crest_nci_dimer_bsse.yml").read_text(encoding="utf-8"))
    wf04_in = wf04_doc.get("on", wf04_doc.get(True))["workflow_dispatch"]["inputs"]
    assert "masses_json" in wf04_in
    wf04_txt = (REPO_ROOT / ".github" / "workflows" / "04_crest_nci_dimer_bsse.yml").read_text(encoding="utf-8")
    assert "--masses-json" in wf04_txt

    wf05 = (REPO_ROOT / ".github" / "workflows" / "05_gvpt2_6shard_anharmonic.yml").read_text(encoding="utf-8")
    assert "basis_downgrade" in wf05 and "downgrade_reason" in wf05
    wf06 = (REPO_ROOT / ".github" / "workflows" / "06_aimnet2_neb_pyscf_rxn_profile.yml").read_text(encoding="utf-8")
    assert wf06.count("CoChem-KINETIC.git@3e79f4dab80a3b9b9f1e430d794860f0647dd374") == 3
    assert "gate_overridden" in wf06 and "basis_downgrade" in wf06 and "downgrade_reason" in wf06 and "anion_lacks_diffuse" in wf06
    wf07_doc = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "07_spcat_8_18ghz_prediction.yml").read_text(encoding="utf-8"))
    wf07_in = wf07_doc.get("on", wf07_doc.get(True))["workflow_dispatch"]["inputs"]
    for k in ("dj_khz", "djk_khz", "dk_khz", "delta_j_khz", "delta_k_khz", "d1_khz", "d2_khz"):
        assert k in wf07_in
    assert wf07_in["t_rot_k"]["default"] == "2.0"
