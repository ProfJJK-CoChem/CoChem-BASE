"""Comprehensive Zero-Mock Verification Suite for CHEM 312 Pipeline 6.0.0 v1.3 Remediations.

Covers every item in w3a-base-ops scope with zero mocks (OWN-118):
  1. Conformer Dedup (Hungarian + reflection heavy-atom Kabsch, relaxed rot_const_rel_tol=0.01,
     post-DFT dedup with chiral C_1 g=2 degeneracy), IR intensities (km/mol), dynamic
     wave2_gpu_mlff_note, and scripts/run_conformers_v13.py preflight + fuzzy suggestions.
  2. Parallel decoupled NCI dimer BSSE helper (scripts/nci_bsse_ops.py: H2O/CO2/D2O partner_id
     auto-detection, decoupled opt_basis/bsse_basis, shard aggregation, handoff_manifest.json).
  3. Zero-install student 3D builder (scripts/build_student_xyz.py: monomer, dimer H2O/CO2/D2O,
     check-nas valid & fail-closed).
  4. Seat-L preflight signoff (H2O + CO2 multi-entry matching, ambiguous H2O/D2O fail-closed,
     2a 4-fork team_forks + owner/repo@sha + COMMIT_SHAS_REGISTRY.json, single-fork compat,
     untouched AI_Usage_Log.md warning & --strict-ai-log fail-closed).
  5. Purity/E-factor card (purity_card_2 fail-closed exit 2, dynamic --target-card for TEAM_01..06
     and TEAM_99, gcms_purity_pct & water_ppm bounds).
  6. GVPT2 shard runner (unconditional step_q validation, 12-shard partitioning,
     lam_modes_below_120cm1 & B_0_excluding_lam_mhz sensitivity check).
  7. SPCAT runner (Watson A/S reductions, delta_j/delta_k + d1/d2 warning, --gvpt2-json &
     --pyscf-json auto-import, ethanol-default mismatch guard, Cumberland University header,
     geom_opt_provenance).
  8. vdw_titration_diff (always hashes --monomer-json, graceful frequency-window fallback),
     fact_ledger (relative POSIX paths by default, JSON schema/workflow_type classification),
     stage_si_archive_candidate (dual canonical + file SHA-256 matching SHA256SUMS.txt,
     dynamic matrix version), kraitchman_rs docstring 505379.009141, .gitignore negations,
     targets/TEAM_01..06 compute_trigger_weeks, .devcontainer Port 8866 openBrowserOnce,
     ui/voila_layout dropdown/fetch/PySCF badge, and pure LF across all modified/created files.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys
import zipfile

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
if str(REPO_ROOT / "student") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "student"))

import build_student_xyz  # noqa: E402
import conformer_dedup_ops  # noqa: E402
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


# ---------------------------------------------------------------------------
# 1. Conformer Dedup (Hungarian + Reflection), Post-DFT g=2, IR Intensities & v13 CLI
# ---------------------------------------------------------------------------


def test_hungarian_reflection_heavy_atom_rmsd_and_post_dft_chiral_degeneracy() -> None:
    """Verify UX-51: atom-permuted + mirror-image Kabsch RMSD, 1% xTB tol, and chiral g=2 preservation."""
    # Chiral C1 molecule: C(F)(Cl)(O)(H) with asymmetric bond lengths
    syms_chiral = ["C", "F", "Cl", "O", "C", "H"]
    coords_r = np.array(
        [
            [0.00, 0.00, 0.00],
            [1.35, 0.00, 0.00],
            [-0.55, 1.65, 0.00],
            [-0.45, -0.75, 1.15],
            [-0.48, -0.60, -1.30],
            [-1.50, -0.60, -1.55],
        ],
        dtype=np.float64,
    )
    # 1. Rigid rotation + translation + swapping the two C atoms (index 0 <-> 4)
    theta = 1.1
    rot = np.array(
        [
            [math.cos(theta), -math.sin(theta), 0.0],
            [math.sin(theta), math.cos(theta), 0.0],
            [0.0, 0.0, 1.0],
        ]
    )
    coords_rot_perm = (coords_r @ rot.T) + np.array([2.5, -1.2, 0.8])
    coords_rot_perm[[0, 4]] = coords_rot_perm[[4, 0]]
    rmsd_perm = conformer_dedup_ops.kabsch_hungarian_heavy_atom_rmsd(
        syms_chiral, coords_r, coords_rot_perm, check_enantiomer_reflection=False
    )
    assert rmsd_perm < 1e-10

    # 2. Enantiomer mirror image (-coords_r): proper RMSD > 0.3 A, reflected RMSD ~ 0.0 A!
    coords_s = -coords_r
    rmsd_proper_only = conformer_dedup_ops.kabsch_hungarian_heavy_atom_rmsd(
        syms_chiral, coords_r, coords_s, check_enantiomer_reflection=False
    )
    rmsd_with_refl = conformer_dedup_ops.kabsch_hungarian_heavy_atom_rmsd(
        syms_chiral, coords_r, coords_s, check_enantiomer_reflection=True
    )
    assert rmsd_proper_only > 0.30
    assert rmsd_with_refl < 1e-10

    is_chiral, _ = conformer_dedup_ops.is_conformer_chiral(syms_chiral, coords_r)
    assert is_chiral is True

    # Planar achiral molecule (formic acid-like) -> is_chiral == False (g=1)
    syms_achiral = ["C", "O", "O", "H", "H"]
    coords_achiral = np.array(
        [
            [0.00, 0.00, 0.0],
            [1.20, 0.00, 0.0],
            [-0.65, 1.15, 0.0],
            [-0.55, -0.95, 0.0],
            [-1.60, 0.98, 0.0],
        ],
        dtype=np.float64,
    )
    is_achiral_chiral, _ = conformer_dedup_ops.is_conformer_chiral(syms_achiral, coords_achiral)
    assert is_achiral_chiral is False

    # 3. Relaxed xTB Stage-B dedup (rot_const_rel_tol=0.01):
    # Slightly stretch coords_r by 0.25% -> |dB|/B ~ 0.5% (< 1%, > 0.1%), RMSD < 0.02 A -> MUST merge!
    coords_xtb_jitter = coords_r * 1.0025
    e0 = -600.123456
    xtb_dedup = conformer_dedup_ops.deduplicate_conformers_xtb_v13(
        [
            {"symbols": syms_chiral, "coords": coords_r.tolist(), "energy_hartree": e0, "seed_id": 0},
            {"symbols": syms_chiral, "coords": coords_xtb_jitter.tolist(), "energy_hartree": e0 + 1e-5, "seed_id": 1},
            {"symbols": syms_chiral, "coords": coords_s.tolist(), "energy_hartree": e0 + 1e-5, "seed_id": 2},
        ]
    )
    assert xtb_dedup["thresholds"]["rot_const_rel_tol"] == pytest.approx(0.01)
    assert xtb_dedup["unique_count"] == 1
    assert xtb_dedup["enantiomer_copies_collapsed"] == 1
    assert xtb_dedup["unique_conformers"][0]["degeneracy_g"] == 2

    # 4. Post-DFT dedup preserves g=2 for chiral C1 conformer & eliminates both symmetry & mirror duplicates
    # Also test Boltzmann weighting: chiral conformer (g=2) vs achiral conformer (g=1) at equal energy -> 2/3 vs 1/3!
    post = conformer_dedup_ops.deduplicate_conformers_post_dft(
        [
            {"conformer_index": 1, "symbols": syms_chiral, "coords": coords_r.tolist(), "dft_energy_hartree": e0, "n_imaginary_modes": 0},
            {"conformer_index": 2, "symbols": syms_chiral, "coords": coords_rot_perm.tolist(), "dft_energy_hartree": e0 + 1e-6, "n_imaginary_modes": 0},
            {"conformer_index": 3, "symbols": syms_chiral, "coords": coords_s.tolist(), "dft_energy_hartree": e0 + 1e-6, "n_imaginary_modes": 0},
        ]
    )
    assert post["unique_count"] == 1
    assert post["symmetry_copies_removed"] == 1
    assert post["enantiomer_pairs_merged"] == 1
    assert post["unique_records"][0]["degeneracy_g"] == 2
    assert post["unique_records"][0]["is_chiral_c1"] is True

    boltz = conformer_dedup_ops.compute_boltzmann_ensemble_with_degeneracy(
        [
            {"conformer_index": 1, "dft_energy_hartree": -100.0, "degeneracy_g": 2, "n_imaginary_modes": 0},
            {"conformer_index": 2, "dft_energy_hartree": -100.0, "degeneracy_g": 1, "n_imaginary_modes": 0},
        ]
    )
    by_i = {r["conformer_index"]: r for r in boltz["conformers"]}
    assert by_i[1]["boltzmann_weight_298K"] == pytest.approx(2.0 / 3.0, abs=1e-12)
    assert by_i[2]["boltzmann_weight_298K"] == pytest.approx(1.0 / 3.0, abs=1e-12)


def test_ir_intensities_km_mol_and_dynamic_wave2_note_and_v13_preflight() -> None:
    """Verify UX-68 dipole-derivative IR math, UX-83 dynamic method note, and run_conformers_v13 preflight."""
    # Analytical check on HCl-like 2-atom stretch along z:
    # m_H = 1.0, m_Cl = 35.0; dipole derivative d(mu_z)/dz = +1.0 D/A on H, -1.0 D/A on Cl
    # Mode vector: dr_H = +35, dr_Cl = -1 -> mw_norm = sqrt(1*35^2 + 35*1^2) = sqrt(35*36)
    # dmu/dQ = (1.0*35 - 1.0*(-1)) / sqrt(35*36) = 36 / sqrt(35*36) = sqrt(36/35) D/(A*sqrt(amu))
    # I = 42.256133 * (36 / 35) km/mol
    dipder = np.zeros((3, 2, 3), dtype=np.float64)
    dipder[2, 0, 2] = 1.0
    dipder[2, 1, 2] = -1.0
    mode_vec = np.array([[[0.0, 0.0, 35.0], [0.0, 0.0, -1.0]]], dtype=np.float64)
    ints = conformer_dedup_ops.ir_intensities_from_dipole_derivatives(dipder, mode_vec, [1.0, 35.0])
    expected_i = conformer_dedup_ops.DIPOLE_DERIV_DEBYE_ANG_SQRT_AMU_TO_KM_MOL * (36.0 / 35.0)
    assert ints[0] == pytest.approx(expected_i, rel=1e-10)

    # Dynamic wave2_gpu_mlff_note (UX-83)
    note_wb = conformer_dedup_ops.wave2_gpu_mlff_note("wB97M-V")
    assert "wB97M-V" in note_wb
    assert "r2SCAN-D4" not in note_wb

    # run_conformers_v13.py --preflight-only passes on ethanol.xyz
    p_ok = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "run_conformers_v13.py"),
            "ethanol.xyz",
            "--method",
            "wB97M-V",
            "--frequencies",
            "--preflight-only",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_ok.returncode == 0, p_ok.stderr
    pf = json.loads(p_ok.stdout)
    assert pf["status"] == "PREFLIGHT_OK"
    assert pf["rot_const_rel_tol"] == pytest.approx(0.01)
    assert "wB97M-V" in pf["wave2_gpu_mlff_note"]

    # Typo filename fails closed (exit 2) with fuzzy suggestion
    p_typo = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "run_conformers_v13.py"),
            "ethnol.xyz",
            "--preflight-only",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_typo.returncode == 2
    assert "ethanol.xyz" in p_typo.stderr


# ---------------------------------------------------------------------------
# 2 & 3. build_student_xyz.py (UX-14) + nci_bsse_ops.py (UX-63/64/66/74)
# ---------------------------------------------------------------------------


def test_build_student_xyz_monomer_dimer_and_check_nas(tmp_path: Path) -> None:
    """Verify UX-14: RDKit ETKDGv3+MMFF94s monomer, H2O/CO2/D2O dimers, and check-nas."""
    mon_xyz = tmp_path / "team1_monomer.xyz"
    p_mon = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "build_student_xyz.py"),
            "--mode",
            "monomer",
            "--smiles",
            "C#CCOC=O",
            "--out",
            str(mon_xyz),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_mon.returncode == 0, p_mon.stderr
    mon_info = json.loads(p_mon.stdout)
    assert mon_info["n_atoms"] == 10
    assert mon_info["formula"] == "C4H4O2"
    assert b"\r\n" not in mon_xyz.read_bytes()

    for partner, expected_total in (("H2O", 13), ("CO2", 13), ("D2O", 13)):
        dim_xyz = tmp_path / f"team1_{partner}.xyz"
        p_dim = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "scripts" / "build_student_xyz.py"),
                "--mode",
                "dimer",
                "--monomer-a",
                str(mon_xyz),
                "--partner",
                partner,
                "--out",
                str(dim_xyz),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert p_dim.returncode == 0, p_dim.stderr
        assert "monomer_a_atoms=10" in p_dim.stdout
        assert b"\r\n" not in dim_xyz.read_bytes()
        syms, _, comment = build_student_xyz.read_xyz(dim_xyz)
        assert len(syms) == expected_total
        assert f"partner_id={partner}" in comment
        # Verify monomer A atoms come strictly first
        mon_syms, _, _ = build_student_xyz.read_xyz(mon_xyz)
        assert syms[:10] == mon_syms

    # check-nas valid directory (real Team 4 example geometries)
    t4_rxn = REPO_ROOT / "examples" / "student_inputs" / "chem312_team4_rxn"
    p_nas_ok = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "build_student_xyz.py"),
            "--mode",
            "check-nas",
            "--input-dir",
            str(t4_rxn),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_nas_ok.returncode == 0, p_nas_ok.stderr
    assert json.loads(p_nas_ok.stdout)["valid"] is True

    # check-nas fail-closed on swapped atom order in P.xyz
    bad_nas = tmp_path / "bad_nas"
    bad_nas.mkdir()
    for name in ("R.xyz", "Int_tet.xyz", "P.xyz"):
        (bad_nas / name).write_bytes((t4_rxn / name).read_bytes())
    p_lines = (bad_nas / "P.xyz").read_text(encoding="utf-8").splitlines()
    # Swap atom 0 and atom 1 (different elements C vs O/H)
    for idx_swap in range(3, len(p_lines)):
        if p_lines[2].split()[0] != p_lines[idx_swap].split()[0]:
            p_lines[2], p_lines[idx_swap] = p_lines[idx_swap], p_lines[2]
            break
    (bad_nas / "P.xyz").write_text("\n".join(p_lines) + "\n", encoding="utf-8", newline="\n")
    p_nas_bad = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "build_student_xyz.py"),
            "--mode",
            "check-nas",
            "--input-dir",
            str(bad_nas),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_nas_bad.returncode != 0
    bad_rep = json.loads(p_nas_bad.stdout)
    assert bad_rep["valid"] is False
    assert any("ELEMENT_ORDER_MISMATCH" in err for err in bad_rep["errors"])


def test_nci_bsse_ops_partner_detection_preflight_and_shard_aggregation(tmp_path: Path) -> None:
    """Verify UX-63/64/66/74: H2O/CO2/D2O partner_id detection, decoupled basis, and shard aggregation."""
    assert nci_bsse_ops.detect_partner_id(["O", "H", "H"]) == "H2O"
    assert nci_bsse_ops.detect_partner_id(["C", "O", "O"]) == "CO2"
    assert nci_bsse_ops.detect_partner_id(["O", "H", "H"], comment_hint="EC...D2O partner_id=D2O") == "D2O"
    assert nci_bsse_ops.detect_partner_id(["O", "H", "H"], explicit_partner_id="D2O") == "D2O"

    # Build real Team 1 H2O and CO2 dimers and verify preflight + shard aggregation -> handoff_manifest.json
    mon_xyz = tmp_path / "t1_mon.xyz"
    build_student_xyz.build_monomer_from_smiles(smiles="C#CCOC=O", out_path=mon_xyz)

    for partner in ("H2O", "CO2"):
        dim_xyz = tmp_path / f"t1_{partner}.xyz"
        build_student_xyz.build_dimer_with_partner(monomer_a_path=mon_xyz, partner=partner, out_path=dim_xyz)

        p_pf = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "scripts" / "nci_bsse_ops.py"),
                "--plan-crest",
                "--xyz",
                str(dim_xyz),
                "--monomer-a-atoms",
                "10",
                "--preflight-only",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert p_pf.returncode == 0, p_pf.stderr
        pf_json = json.loads(p_pf.stdout[p_pf.stdout.index("{") :])
        assert pf_json["partner_id"] == partner
        assert pf_json["monomer_a_atoms"] == 10

        # Stage plan + 2 decoupled shard results and run --aggregate-shards
        plan_dir = tmp_path / f"plan_{partner}"
        shards_dir = tmp_path / f"shards_{partner}"
        bundle_dir = tmp_path / f"bundle_{partner}"
        handoff_dir = tmp_path / f"handoff_{partner}"
        plan_dir.mkdir()
        (shards_dir / "shard_1").mkdir(parents=True)
        (shards_dir / "shard_2").mkdir(parents=True)
        (plan_dir / "input.xyz").write_bytes(dim_xyz.read_bytes())
        dim_raw_txt = dim_xyz.read_text(encoding="utf-8")
        (plan_dir / "crest_conformers.xyz").write_text(dim_raw_txt + dim_raw_txt, encoding="utf-8", newline="\n")
        syms, coords, _ = build_student_xyz.read_xyz(dim_xyz)

        plan_doc = {
            "schema": "cochem.nci-bsse-plan/1",
            "input_name": dim_xyz.name,
            "monomer_a_atoms": 10,
            "monomer_b_atoms": 3,
            "partner_id": partner,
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
        (plan_dir / "nci_plan.json").write_text(json.dumps(plan_doc, indent=2) + "\n", encoding="utf-8", newline="\n")

        for idx, e_dimer in ((1, -381.500000), (2, -381.498000)):
            sdir = shards_dir / f"shard_{idx}"
            (sdir / f"shard_{idx}_refined.xyz").write_bytes(dim_xyz.read_bytes())
            (sdir / f"shard_{idx}_pyscf.log").write_text("PySCF converged\n", encoding="utf-8", newline="\n")
            bsse_raw = vdw_titration_diff.compute_counterpoise_bsse(
                {
                    "method": "wB97M-V",
                    "basis": "def2-TZVPD",
                    "solvation": "gas",
                    "e_dimer_hartree": e_dimer,
                    "e_monomer_a_hartree": -305.060000,
                    "e_monomer_b_hartree": -76.430000,
                    "e_monomer_a_dcbs_hartree": -305.060500,
                    "e_monomer_b_dcbs_hartree": -76.430400,
                    "e_monomer_a_relaxed_hartree": -305.060200,
                    "e_monomer_b_relaxed_hartree": -76.430100,
                }
            )
            bsse_raw["e_int_counterpoise_kcal_mol"] = bsse_raw["delta_e_int_cp_kcal_mol"]
            bsse_raw["bsse_correction_kcal_mol"] = bsse_raw["bsse_kcal_mol"]
            shard_doc = {
                "schema": "cochem.nci-bsse-shard/1",
                "conformer_index": idx,
                "partner_id": partner,
                "status": "COMPLETE",
                "opt_method": "r2SCAN-D4",
                "opt_basis": "def2-TZVP",
                "bsse_method": "wB97M-V",
                "bsse_basis": "def2-TZVPD",
                "dimer_opt_method": "r2SCAN-D4/def2-TZVP",
                "e_dimer_opt_hartree": e_dimer + 0.001,
                "g_298_hartree": e_dimer + 0.050,
                "e0_hartree": e_dimer + 0.070,
                "zpe_hartree": 0.070,
                "hessian_calculated": True,
                "n_imaginary_modes": 0,
                "symbols": syms,
                "coords": coords.tolist(),
                "refined_xyz_name": f"shard_{idx}_refined.xyz",
                "pyscf_log_name": f"shard_{idx}_pyscf.log",
                "bsse_report": bsse_raw,
            }
            (sdir / f"shard_{idx}.json").write_text(json.dumps(shard_doc, indent=2) + "\n", encoding="utf-8", newline="\n")

        agg = nci_bsse_ops.aggregate_nci_shards(
            plan_path=plan_dir / "nci_plan.json",
            shards_dir=shards_dir,
            output_dir=bundle_dir,
            handoff_dir=handoff_dir,
            commit="a" * 40,
            run_id="9001",
            attempt="1",
        )
        assert agg["partner_id"] == partner
        hm = json.loads((bundle_dir / "handoff_manifest.json").read_text(encoding="utf-8"))
        assert hm["metadata"]["partner_id"] == partner
        assert hm["metadata"]["opt_basis"] == "def2-TZVP"
        assert hm["metadata"]["bsse_basis"] == "def2-TZVPD"
        assert Path(agg["handoff_zip"]).is_file()


# ---------------------------------------------------------------------------
# 4. lead_preflight_signoff.py (H2O+CO2, 2a 4-Fork, AI_Usage_Log UX-08)
# ---------------------------------------------------------------------------


def test_lead_preflight_signoff_h2o_co2_4fork_and_ai_log_guard(tmp_path: Path) -> None:
    """Verify UX-66/74 H2O+CO2 matching, 2a 4-fork COMMIT_SHAS_REGISTRY, and UX-08 AI log guard."""
    mon_xyz = tmp_path / "t1_mon.xyz"
    build_student_xyz.build_monomer_from_smiles(smiles="C#CCOC=O", out_path=mon_xyz)
    filled_ai = tmp_path / "AI_Usage_Log.md"
    filled_ai.write_text("# CHEM 312L AI Usage Log\nTeam 1: Used None for M3.\nSigned: Alice, 2027-03-15\n", encoding="utf-8", newline="\n")

    # Both H2O and CO2 dimers pass TEAM_01 TargetCard WITHOUT passing --partner-id, and persist metadata.partner_id!
    for partner in ("H2O", "CO2"):
        dim_xyz = tmp_path / f"t1_{partner}.xyz"
        build_student_xyz.build_dimer_with_partner(monomer_a_path=mon_xyz, partner=partner, out_path=dim_xyz)
        dim_txt = dim_xyz.read_text(encoding="utf-8")
        manifest = handoff.StudentHandoffV2Manifest(
            workflow_type="nci_dimer",
            input_name=dim_xyz.name,
            charge=0,
            multiplicity=1,
            method="CREST-NCI + wB97M-V",
            basis="def2-TZVPD",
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
            repository="alice/CoChem-BASE",
            commit="1" * 40,
            run_id="9101",
            attempt="1",
            metadata={"energy_hartree": -381.5},  # deliberately omit partner_id!
        )
        z_in, _, _, _ = handoff.build_student_handoff_v2_zip(
            {
                "input.xyz": dim_txt,
                "refined.xyz": dim_txt,
                "handoff_manifest.json": json.dumps({"workflow_type": "nci_dimer", "metadata": {}}),
            },
            manifest,
            tmp_path / f"in_{partner}",
        )
        z_out, s_out, _ = lead_preflight_signoff.signoff_weekly_bundle(
            team_id="TEAM_01",
            week_id="W11",
            target_card_path=REPO_ROOT / "targets" / "TEAM_01_TargetCard.json",
            bundle_zip_path=z_in,
            pillar_commits={
                "PILLAR-5-COMPUTATIONAL": f"alice/CoChem-BASE@{'a' * 40}",
                "PILLAR-8-PROVENANCE-ARCHIVAL": f"lead/CoChem-BASE@{'b' * 40}",
            },
            team_forks="L=lead/CoChem-BASE,A=alice/CoChem-BASE,B=bob/CoChem-BASE,C=carol/CoChem-BASE",
            out_dir=tmp_path / f"out_{partner}",
            ai_usage_log_path=filled_ai,
            strict_ai_log=True,
        )
        assert b"\r\n" not in s_out.read_bytes()
        with zipfile.ZipFile(z_out, "r") as zf:
            hj = json.loads(zf.read("handoff.json").decode("utf-8"))
            hm = json.loads(zf.read("handoff_manifest.json").decode("utf-8"))
            reg = json.loads(zf.read("COMMIT_SHAS_REGISTRY.json").decode("utf-8"))
            assert hj["metadata"]["partner_id"] == partner
            assert hm["metadata"]["partner_id"] == partner
            assert hj["metadata"]["team_forks"]["A"] == "alice/CoChem-BASE"
            assert hj["metadata"]["pillar_owner_repositories"]["PILLAR-5-COMPUTATIONAL"] == "alice/CoChem-BASE"
            assert reg["fork_protocol"] == "4_fork_2a"
            assert reg["pillars"]["PILLAR-8-PROVENANCE-ARCHIVAL"]["repository"] == "lead/CoChem-BASE"
            assert b"\r\n" not in zf.read("COMMIT_SHAS_REGISTRY.json")

    # Ambiguous TEAM_04 H2O/D2O (both C3H6O4) fails closed without --partner-id, passes with --partner-id D2O
    t4_mon = tmp_path / "t4_mon.xyz"
    build_student_xyz.build_monomer_from_smiles(smiles="O=C1OCCO1", out_path=t4_mon)
    t4_d2o = tmp_path / "t4_d2o.xyz"
    build_student_xyz.build_dimer_with_partner(monomer_a_path=t4_mon, partner="D2O", out_path=t4_d2o)
    t4_txt = t4_d2o.read_text(encoding="utf-8")
    t4_manifest = handoff.StudentHandoffV2Manifest(
        workflow_type="nci_dimer",
        input_name="t4_d2o.xyz",
        charge=0,
        multiplicity=1,
        method="CREST-NCI + wB97M-V",
        basis="def2-TZVPD",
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
        student_id="chem312_team4",
        repository="ansacs/CoChem-BASE",
        commit="2" * 40,
        run_id="9104",
        attempt="1",
        metadata={},
    )
    z_t4, _, _, _ = handoff.build_student_handoff_v2_zip(
        {"input.xyz": t4_txt, "refined.xyz": t4_txt},
        t4_manifest,
        tmp_path / "in_t4",
    )
    with pytest.raises(ValueError, match="AMBIGUOUS_VDW_PARTNER_ID"):
        lead_preflight_signoff.signoff_weekly_bundle(
            team_id="TEAM_04",
            week_id="W11",
            target_card_path=REPO_ROOT / "targets" / "TEAM_04_TargetCard.json",
            bundle_zip_path=z_t4,
            pillar_commits={"PILLAR-5-COMPUTATIONAL": "c" * 40},
            out_dir=tmp_path / "out_t4_fail",
            ai_usage_log_path=filled_ai,
        )

    # Disambiguated with partner_id="D2O" + single-fork compat + untouched AI_Usage_Log strict failure
    with pytest.raises(ValueError, match="AI_USAGE_LOG_UNTOUCHED_STARTER_TEMPLATE"):
        lead_preflight_signoff.signoff_weekly_bundle(
            team_id="TEAM_04",
            week_id="W11",
            target_card_path=REPO_ROOT / "targets" / "TEAM_04_TargetCard.json",
            bundle_zip_path=z_t4,
            pillar_commits={"PILLAR-5-COMPUTATIONAL": "c" * 40},
            partner_id="D2O",
            out_dir=tmp_path / "out_t4_ai_fail",
            strict_ai_log=True,
            allow_root_ai_log=True,
        )

    z_t4_ok, _, _ = lead_preflight_signoff.signoff_weekly_bundle(
        team_id="TEAM_04",
        week_id="W11",
        target_card_path=REPO_ROOT / "targets" / "TEAM_04_TargetCard.json",
        bundle_zip_path=z_t4,
        pillar_commits={"PILLAR-5-COMPUTATIONAL": "c" * 40},
        partner_id="D2O",
        out_dir=tmp_path / "out_t4_ok",
        ai_usage_log_path=filled_ai,
    )
    with zipfile.ZipFile(z_t4_ok, "r") as zf:
        hj4 = json.loads(zf.read("handoff.json").decode("utf-8"))
        assert hj4["metadata"]["partner_id"] == "D2O"
        assert hj4["metadata"]["pillar_owner_repositories"]["PILLAR-5-COMPUTATIONAL"] == "ansacs/CoChem-BASE"


# ---------------------------------------------------------------------------
# 5. purity_efactor_card.py (UX-36, UX-37, UX-42)
# ---------------------------------------------------------------------------


def test_purity_efactor_card_v13_guards_and_dynamic_target_card(tmp_path: Path) -> None:
    """Verify purity_card_2 fail-closed (exit 2), dynamic --target-card (incl TEAM_99), and bounds."""
    out_j = tmp_path / "pc2.json"
    # purity_card_2 missing --isotopologue-mz / --expected-delta-da -> MUST exit 2!
    p_missing = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "purity_efactor_card.py"),
            "--team-id",
            "TEAM_01",
            "--card-kind",
            "purity_card_2",
            "--product-mass-g",
            "0.5",
            "--total-input-mass-g",
            "1.5",
            "--gcms-purity-pct",
            "98.5",
            "--water-ppm",
            "20.0",
            "--parent-mz",
            "84.02",
            "--output-json",
            str(out_j),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_missing.returncode == 2

    # Out-of-range gcms_purity_pct > 100 and water_ppm < 0 -> exit 2
    for bad_flag, bad_val in (("--gcms-purity-pct", "105.0"), ("--water-ppm", "-2.0")):
        cmd = [
            sys.executable,
            str(REPO_ROOT / "scripts" / "purity_efactor_card.py"),
            "--team-id",
            "TEAM_01",
            "--card-kind",
            "purity_card_1",
            "--product-mass-g",
            "0.5",
            "--total-input-mass-g",
            "1.5",
            "--gcms-purity-pct",
            "98.5",
            "--water-ppm",
            "20.0",
            "--parent-mz",
            "84.02",
            "--output-json",
            str(out_j),
        ]
        cmd[cmd.index(bad_flag) + 1] = bad_val
        p_bad = subprocess.run(cmd, capture_output=True, text=True, check=False)
        assert p_bad.returncode == 2

    # Dynamic --target-card for TEAM_99 enforcing solvent lock + expected +2 Da shift
    t99_card = tmp_path / "TEAM_99_TargetCard.json"
    t99_card.write_text(
        json.dumps(
            {
                "team_id": "TEAM_99",
                "isotopologue_guardrails": {"expected_parent_mass_shift_da": 2},
                "bench_safety_and_gcms_locks": [
                    "MANDATORY GC-MS SOLVENT LOCK: Dilute strictly in HPLC-grade Methanol (Ethyl Acetate co-elutes!)."
                ],
            }
        ),
        encoding="utf-8",
        newline="\n",
    )
    # Wrong solvent fails closed dynamically for TEAM_99!
    with pytest.raises(ValueError, match="TEAM_99_SOLVENT_LOCK_VIOLATION"):
        purity_efactor_card.build_purity_card(
            team_id="TEAM_99",
            card_kind="purity_card_2",
            product_mass_g=0.5,
            total_input_mass_g=1.2,
            gcms_purity_pct=99.0,
            gcms_site="CU",
            solvent_lock="Ethyl_Acetate",
            water_ppm=15.0,
            parent_mz=100.0,
            isotopologue_mz=102.01,
            expected_delta_da=2,
            target_card_path=t99_card,
        )
    # Valid TEAM_99 purity_card_2 via CLI -> exit 0 + pure LF
    p_t99 = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "purity_efactor_card.py"),
            "--team-id",
            "TEAM_99",
            "--card-kind",
            "purity_card_2",
            "--target-card",
            str(t99_card),
            "--product-mass-g",
            "0.5",
            "--total-input-mass-g",
            "1.5",
            "--gcms-purity-pct",
            "99.2",
            "--solvent-lock",
            "HPLC_MeOH",
            "--water-ppm",
            "18.0",
            "--parent-mz",
            "100.0",
            "--isotopologue-mz",
            "102.01",
            "--expected-delta-da",
            "2",
            "--output-json",
            str(out_j),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_t99.returncode == 0, p_t99.stderr
    assert b"\r\n" not in out_j.read_bytes()
    doc99 = json.loads(out_j.read_text(encoding="utf-8"))
    assert doc99["target_card_expected_delta_da"] == 2
    assert doc99["analytical_purity"]["isotopologue_shift_verified"] is True


# ---------------------------------------------------------------------------
# 6. gvpt2_shard_runner.py (UX-38, UX-77, 12-Shard Support)
# ---------------------------------------------------------------------------


def test_gvpt2_unconditional_step_q_12_shards_and_lam_sensitivity(tmp_path: Path) -> None:
    """Verify unconditional validate_gvpt2_step_q, 12-shard partition, and LAM <120 cm^-1 sensitivity."""
    ethanol_xyz = REPO_ROOT / "examples" / "student_inputs" / "ethanol.xyz"
    # Unconditional step_q validation even without normal_modes_json
    with pytest.raises(ValueError, match="0.025"):
        gvpt2_shard_runner.build_gvpt2_plan(
            xyz_path=ethanol_xyz, output_dir=tmp_path / "bad_step", n_shards=12, step_size=0.01
        )

    plan12 = gvpt2_shard_runner.build_gvpt2_plan(
        xyz_path=ethanol_xyz, output_dir=tmp_path / "plan12", n_shards=12, step_size=0.04, write_xyz_files=False
    )
    assert plan12["n_shards"] == 12
    assert len(plan12["shards"]) == 12
    all_ids = [e["displacement_id"] for sid in range(12) for e in plan12["shards"][str(sid)]]
    assert len(all_ids) == 54 and len(set(all_ids)) == 54
    assert b"\r\n" not in (tmp_path / "plan12" / "gvpt2_plan.json").read_bytes()

    # LAM (<120 cm^-1) sensitivity check inside compute_rovibrational_constants & aggregate_shards
    syms = ["O", "H", "H"]
    coords = np.array([[0.0, 0.0, 0.117], [0.0, 0.757, -0.469], [0.0, -0.757, -0.469]], dtype=np.float64)
    masses = [15.994915, 1.007825, 1.007825]
    # Mode 0 = 85 cm^-1 (LAM < 120 cm^-1!), Mode 1 = 1600 cm^-1, Mode 2 = 3800 cm^-1
    omega = [85.0, 1600.0, 3800.0]
    dx = np.array(
        [
            [0.0, 0.0, 0.02, 0.0, 0.10, -0.10, 0.0, -0.10, -0.10],
            [0.0, 0.0, -0.05, 0.0, 0.20, 0.15, 0.0, -0.20, 0.15],
            [0.0, 0.0, 0.04, 0.0, -0.15, 0.25, 0.0, 0.15, 0.25],
        ],
        dtype=np.float64,
    )
    phi3 = np.zeros((3, 3, 3), dtype=np.float64)
    phi3[0, 0, 0] = -40.0
    phi3[1, 1, 1] = -80.0
    rovib = gvpt2_shard_runner.compute_rovibrational_constants(
        syms, coords, omega, dx, phi3, masses_amu=masses
    )
    assert len(rovib["lam_modes_below_120cm1"]) == 1
    assert rovib["lam_modes_below_120cm1"][0]["mode_index"] == 0
    assert rovib["lam_modes_below_120cm1"][0]["omega_cm1"] == pytest.approx(85.0)
    assert rovib["B_0_excluding_lam_mhz"]["A"] != pytest.approx(rovib["B_0_mhz"]["A"])

    # Full 12-shard aggregate_shards emits lam_modes_below_120cm1 & B_0_excluding_lam_mhz in manifest
    eq_xyz = tmp_path / "h2o.xyz"
    eq_xyz.write_text("3\nH2O\nO 0.0 0.0 0.117\nH 0.0 0.757 -0.469\nH 0.0 -0.757 -0.469\n", encoding="utf-8", newline="\n")
    nm_json = tmp_path / "nm.json"
    nm_json.write_text(
        json.dumps(
            {
                "harmonic_cm1": omega,
                "displacement_vectors": dx.reshape(3, 3, 3).tolist(),
                "eq_hessian_q": np.diag(omega).tolist(),
                "dx_bohr": dx.tolist(),
                "masses_amu": masses,
            }
        ),
        encoding="utf-8",
        newline="\n",
    )
    pdir = tmp_path / "p_lam"
    sdir = tmp_path / "s_lam"
    odir = tmp_path / "o_lam"
    sdir.mkdir()
    p_lam = gvpt2_shard_runner.build_gvpt2_plan(
        xyz_path=eq_xyz, output_dir=pdir, n_shards=12, step_size=0.04, normal_modes_json=nm_json, write_xyz_files=False
    )
    h0 = np.diag(omega)
    for sid in range(12):
        disp = {
            e["displacement_id"]: {"mode_index": e["mode_index"], "sign": e["sign"], "hessian": h0.tolist()}
            for e in p_lam["shards"][str(sid)]
        }
        (sdir / f"shard_{sid}.json").write_text(json.dumps({"shard_id": sid, "displacements": disp}), encoding="utf-8", newline="\n")
    manifest = gvpt2_shard_runner.aggregate_shards(plan_path=pdir / "gvpt2_plan.json", shards_dir=sdir, output_dir=odir)
    assert manifest["status"] == "COMPLETE"
    assert len(manifest["lam_modes_below_120cm1"]) == 1
    assert manifest["B_0_excluding_lam_mhz"] is not None
    assert b"\r\n" not in (odir / "gvpt2_shard_manifest.json").read_bytes()


# ---------------------------------------------------------------------------
# 7. spcat_runner.py (UX-69, UX-70, UX-71, UX-72)
# ---------------------------------------------------------------------------


def test_spcat_runner_v13_reductions_json_autoimport_ethanol_guard_and_provenance(tmp_path: Path) -> None:
    """Verify Watson A/S decks, GVPT2/PySCF JSON auto-import, ethanol guard, headers, and provenance."""
    gv_json = tmp_path / "gvpt2_shard_manifest.json"
    gv_json.write_text(
        json.dumps(
            {
                "status": "COMPLETE",
                "gvpt2_results": {
                    "rotational_spectroscopy": {
                        "B_0_mhz": {"A": 4120.5, "B": 2840.2, "C": 1950.8},
                        "delta_B_vib_mhz": {"Delta_A_vib": -15.0, "Delta_B_vib": -12.0, "Delta_C_vib": -9.0},
                        "quartic_distortion_A_reduction_khz": {
                            "Delta_J": 0.42,
                            "Delta_JK": 1.15,
                            "Delta_K": 2.30,
                            "delta_J": 0.08,
                            "delta_K": 0.55,
                        },
                        "quartic_distortion_S_reduction_khz": {
                            "D_J": 0.40,
                            "D_JK": 1.25,
                            "D_K": 2.20,
                            "d_1": -0.08,
                            "d_2": -0.01,
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
        newline="\n",
    )
    pyscf_json = tmp_path / "ranking.json"
    pyscf_json.write_text(
        json.dumps(
            {
                "winner_conformer_index": 1,
                "conformers": [
                    {"conformer_index": 1, "dipole_principal_axes_debye": [1.85, 0.92, 0.15]}
                ],
            }
        ),
        encoding="utf-8",
        newline="\n",
    )
    opt_xyz = tmp_path / "opt_ec.xyz"
    opt_xyz.write_text(
        "3\n-76.431200 PySCF r2SCAN-D4/def2-TZVP optimized\nO 0 0 0\nH 0 0.75 0.58\nH 0 -0.75 0.58\n",
        encoding="utf-8",
        newline="\n",
    )
    bare_xyz = tmp_path / "bare_h2o.xyz"
    bare_xyz.write_text(
        "3\nwater\nO 0 0 0\nH 0 0.75 0.58\nH 0 -0.75 0.58\n",
        encoding="utf-8",
        newline="\n",
    )

    assert spcat_runner.verify_geom_opt_provenance(opt_xyz)["geom_opt_provenance"] is True
    assert spcat_runner.verify_geom_opt_provenance(bare_xyz)["geom_opt_provenance"] is False

    # Ethanol-default guard MUST reject non-ethanol XYZ with A=34891.800
    with pytest.raises(spcat_runner.MethodologyViolationError, match="ETHANOL_DEFAULT_MISMATCH"):
        spcat_runner.check_ethanol_default_mismatch(opt_xyz, 34891.800, 9350.700, 8135.200)
    # Ethanol XYZ passes cleanly
    spcat_runner.check_ethanol_default_mismatch(
        REPO_ROOT / "examples" / "student_inputs" / "ethanol.xyz", 34891.800, 9350.700, 8135.200
    )

    # CLI auto-import mode (zero --a-mhz/--b-mhz/--c-mhz typed!)
    out_json = tmp_path / "spcat_out.json"
    scr_a = tmp_path / "scr_a"
    p_a = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "spcat_runner.py"),
            "--gvpt2-json",
            str(gv_json),
            "--pyscf-json",
            str(pyscf_json),
            "--xyz",
            str(opt_xyz),
            "--reduction",
            "A",
            "--scratch-dir",
            str(scr_a),
            "--output-json",
            str(out_json),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_a.returncode == 0, p_a.stderr
    res_a = json.loads(out_json.read_text(encoding="utf-8"))
    assert res_a["institution_header"] == "Cumberland University (TTU CP-FTMW Collaborator)"
    assert res_a["geom_opt_provenance"] is True
    assert res_a["rotational_constants_mhz"]["A"] == pytest.approx(4120.5)
    assert res_a["dipole_debye"]["mu_a"] == pytest.approx(1.85)
    var_a = (scr_a / "mol.var").read_text(encoding="utf-8")
    assert "Cumberland University (TTU CP-FTMW Collaborator)" in var_a
    assert "a    1  1   0   30" in var_a
    assert "-0.000080000" in var_a  # -delta_J = -0.08 kHz in MHz
    assert b"\r\n" not in out_json.read_bytes()
    assert b"\r\n" not in (scr_a / "mol.var").read_bytes()

    # S-reduction writes 's' card, +d1 (40100), and +d2 (50000)
    scr_s = tmp_path / "scr_s"
    cfg_s = spcat_runner.SPCATDeckConfig(
        a_mhz=4120.5, b_mhz=2840.2, c_mhz=1950.8, reduction="S", dj_khz=0.40, d1_khz=-0.08, d2_khz=-0.01
    )
    var_s_p, _ = spcat_runner.write_pickett_decks(cfg_s, scr_s)
    var_s = var_s_p.read_text(encoding="utf-8")
    assert "s    1  1   0   30" in var_s
    assert "40100      -0.000080000" in var_s  # +d1 = -0.08 kHz in MHz
    assert "50000      -0.000010000" in var_s  # +d2 = -0.01 kHz in MHz


# ---------------------------------------------------------------------------
# 8. Remaining CLIs & Repo Hygiene
# ---------------------------------------------------------------------------


def test_vdw_fact_ledger_stage_si_kraitchman_and_repo_hygiene(tmp_path: Path) -> None:
    """Verify UX-39/40/42/68/78/79/80/07/44/45/47/48 across CLIs, targets, gitignore, devcontainer, and UI."""
    # 1. vdw_titration_diff: hashes monomer_json even alone + graceful frequency-window fallback
    mon_j = tmp_path / "mon.json"
    dim_j = tmp_path / "dim.json"
    mon_j.write_text(json.dumps({"frequencies_cm1": [1200.0, 1790.0]}), encoding="utf-8", newline="\n")
    dim_j.write_text(json.dumps({"frequencies_cm1": [1205.0, 1772.0]}), encoding="utf-8", newline="\n")
    rep_alone = vdw_titration_diff.analyze_vdw_complexation(monomer_json_path=mon_j)
    assert "monomer_json" in rep_alone["inputs_sha256"]
    assert rep_alone["inputs_sha256"]["monomer_json"]["sha256"] == vdw_titration_diff.sha256_file(mon_j)

    rep_fb = vdw_titration_diff.analyze_vdw_complexation(
        monomer_json_path=mon_j, dimer_json_path=dim_j, allow_frequency_fallback=True
    )
    assert rep_fb["computed_ir_shift"]["status"] == "COMPUTED_FREQUENCY_WINDOW_FALLBACK"
    assert rep_fb["computed_ir_shift"]["delta_nu_co_cm1"] == pytest.approx(-18.0)
    assert rep_fb["computed_ir_shift"]["intensity_monomer"] is None

    # 2. fact_ledger: defaults --base-dir to common parent (relative POSIX paths!) + classifies by JSON schema
    res_dir = tmp_path / "team_results"
    (res_dir / "sub").mkdir(parents=True)
    opaque_spcat = res_dir / "sub" / "opaque_output_1.json"
    opaque_spcat.write_text(json.dumps({"schema": "cochem.spcat-catalog/1", "status": "COMPLETE"}), encoding="utf-8", newline="\n")
    opaque_fermi = res_dir / "opaque_output_2.json"
    opaque_fermi.write_text(json.dumps({"schema": "cochem.fermi-deperturbation/1"}), encoding="utf-8", newline="\n")

    fl_json = res_dir / "FactLedger.json"
    ledger = fact_ledger.build_fact_ledger(artifact_paths=[opaque_spcat, opaque_fermi])
    fl_json.write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8", newline="\n")
    all_entries = ledger["levels"]["L1_primary_artifacts"] + ledger["levels"]["L2_derived_artifacts"]
    paths = {e["path"]: e["milestone"] for e in all_entries}
    assert paths == {
        "sub/opaque_output_1.json": "M4_spcat_8_18ghz",
        "opaque_output_2.json": "M3_nci_gvpt2_fermi",
    }
    for p_str in paths:
        assert not Path(p_str).is_absolute() and "\\" not in p_str

    # 3. stage_si_archive_candidate: dual canonical + file SHA-256 matching SHA256SUMS.txt + dynamic matrix version
    si_out = res_dir / "si_release_candidate_v1"
    dc = stage_si_archive_candidate.stage_release_candidate("TEAM_01", res_dir, fl_json, si_out)
    file_sha = hashlib.sha256(fl_json.read_bytes()).hexdigest()
    assert dc["fact_ledger_canonical_content_sha256"] == ledger["ledger_content_sha256"]
    assert dc["fact_ledger_file_sha256"] == file_sha
    assert dc["fact_ledger_canonical_content_sha256"] != dc["fact_ledger_file_sha256"]
    sums_text = (si_out / "SHA256SUMS.txt").read_text(encoding="utf-8")
    assert f"{file_sha}  FactLedger.json" in sums_text
    assert dc["matrix_version"].startswith("cochem-cure-research-matrix/")
    for f_out in (si_out / "SHA256SUMS.txt", si_out / "README_DATA_DICTIONARY.md", si_out / "datacite_candidate.json"):
        assert b"\r\n" not in f_out.read_bytes()

    # 4. kraitchman_rs docstring alignment (UX-39)
    kr_src = (REPO_ROOT / "scripts" / "kraitchman_rs.py").read_text(encoding="utf-8")
    assert "505379.009141" in kr_src
    assert f"{kraitchman_rs.ROT_CONST_CONVERSION_MHZ_AMU_A2:.6f}" == "505379.009141"

    # 5. .gitignore negation rules (UX-79) + pure LF
    gi_raw = (REPO_ROOT / ".gitignore").read_bytes()
    assert b"\r\n" not in gi_raw
    gi_lines = gi_raw.decode("utf-8").splitlines()
    for rule in ("!results/**/*.xyz", "!**/si_release_candidate*/**", "!**/m4_si_results/*.xyz"):
        assert rule in gi_lines

    # 6. targets/TEAM_01..06 compute_trigger_weeks alignment (UX-07 + v1.3.2 W09 pre-launch)
    expected_weeks = ["W03", "W07", "W09", "W10", "W11", "W13", "W14"]
    for idx in range(1, 7):
        tp = REPO_ROOT / "targets" / f"TEAM_0{idx}_TargetCard.json"
        assert b"\r\n" not in tp.read_bytes()
        tc = json.loads(tp.read_text(encoding="utf-8"))
        assert list(tc["weekly_checkpoint_schedule"]["compute_trigger_weeks"].keys()) == expected_weeks

    # 7. .devcontainer/devcontainer.json deduplicated Port 8866 auto-open (UX-44)
    dev_p = REPO_ROOT / ".devcontainer" / "devcontainer.json"
    assert b"\r\n" not in dev_p.read_bytes()
    dev = json.loads(dev_p.read_text(encoding="utf-8"))
    assert dev["portsAttributes"]["8866"]["onAutoForward"] == "openBrowserOnce"

    # 8. ui/voila_layout/cochem_gui.py (UX-45/47/48)
    gui_src = (REPO_ROOT / "ui" / "voila_layout" / "cochem_gui.py").read_text(encoding="utf-8")
    assert "-- Select Course --" in gui_src
    assert "DFT r2SCAN-D4, B3LYP-D3BJ, wB97M-V" in gui_src
    assert "Course catalog fetched" in gui_src

    # 9. Pure LF check across all v1.3 modified/new scripts
    for rel in (
        "scripts/conformer_dedup_ops.py",
        "scripts/run_conformers_v13.py",
        "scripts/nci_bsse_ops.py",
        "scripts/build_student_xyz.py",
        "scripts/lead_preflight_signoff.py",
        "scripts/purity_efactor_card.py",
        "scripts/gvpt2_shard_runner.py",
        "scripts/spcat_runner.py",
        "scripts/vdw_titration_diff.py",
        "scripts/fact_ledger.py",
        "scripts/stage_si_archive_candidate.py",
        "scripts/kraitchman_rs.py",
        "scripts/kk_atr_correct.py",
        "scripts/fermi_deperturb.py",
    ):
        assert b"\r\n" not in (REPO_ROOT / rel).read_bytes(), f"CRLF detected in {rel}"
