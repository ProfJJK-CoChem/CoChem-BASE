"""Real zero-mock verification tests for Wave 1 scientific methodology remediations (DEC-01..DEC-04).

Covers C06, C07/C08, C09, C12, and C13 without ANY mocks (no unittest.mock, MagicMock, or monkeypatch):
  - C09: r2SCAN-D4 default, grids.level=4/5, nlcgrids.level=2, C-PCM default, monoisotopic masses
         (isotope_avg=False / COMMON_ISOTOPE_MASSES: Cl=34.968853 vs 35.45), harmonic ZPE & qRRHO
         G(298.15 K) + E_0(2.0 K) Boltzmann ensemble weighting.
  - C07/C08: Multi-seed CREST geometry generator, Stage-B strict ANDed deduplication
             (|dE| <= 0.05 kcal/mol, |dB|/B <= 0.1%, RMSD <= 0.125 A), honest Chao-Jost / Good-Turing
             sampling heuristic (CONVERGED_95 vs BUDGET_CAPPED, is_completeness_proof=False), and
             lightweight CPU Actions workflow without CPU PyTorch/MACE/AIMNet2.
  - C12: Pure-NumPy variational Fermi Type-I & Type-II polyad Hamiltonian diagonalization (np.linalg.eigh)
         verified against exact full Fock-space diagonalization, DVPT2 vs GVPT2 polyad emission,
         anharmonic_scope, monoisotopic _resolve_atomic_masses_amu, and 05_gvpt2 workflow remediation.
  - C13: Explicit fragment spin propagation (open-shell mult=2 radical monomer, zero hardcoded spin=0),
         fail-closed electron-parity check, continuum-solvation CP BSSE refusal, def2-TZVPD / ma-def2-TZVP
         support, grids.level=4, nlcgrids.level=2, monomer deformation energies, and delta_e_bind_cp.
  - C06: PySCF T2 RHF/STO-3G <2 s software smoke-check labeling and strict closed-shell singlet gating.
  - Real PySCF analytic Hessian vs central FD of complete gradients on r2SCAN-D4/def2-SVP H2O.
"""
from __future__ import annotations

import importlib.util
import json
import math
import os
from pathlib import Path
import sys
import tempfile
from typing import Any

import numpy as np
import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))
if str(REPO_ROOT / "student") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "student"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import conformers  # noqa: E402
import gvpt2_shard_runner  # noqa: E402
import vdw_titration_diff  # noqa: E402

HAS_PYSCF = importlib.util.find_spec("pyscf") is not None
HAS_IPYWIDGETS = importlib.util.find_spec("ipywidgets") is not None
requires_pyscf = pytest.mark.skipif(not HAS_PYSCF, reason="PySCF runtime required (run in WSL ui-env)")
requires_ipywidgets = pytest.mark.skipif(not HAS_IPYWIDGETS, reason="ipywidgets required for Voila GUI test")


# ---------------------------------------------------------------------------
# 1. C09 + C07/C08: Workflow YAML contracts, Boltzmann G_298/E_0, Stage-B dedup & Chao-Jost
# ---------------------------------------------------------------------------


def test_wave1_workflow_yaml_remediations_c07_c08_c09_c12_c13() -> None:
    wf_dir = REPO_ROOT / ".github" / "workflows"

    # student_conformers.yml (C09 + C07/C08)
    conf_raw = (wf_dir / "student_conformers.yml").read_text(encoding="utf-8")
    conf = yaml.safe_load(conf_raw)
    conf_in = (conf.get("on") or conf[True])["workflow_dispatch"]["inputs"]
    assert conf_in["method"]["default"] == "r2SCAN-D4"
    for m in ("r2SCAN-D4", "B3LYP-D3BJ", "wB97M-V", "wB97X-V", "RHF", "UHF"):
        assert m in conf_in["method"]["options"]
    assert conf_in["crest_seeds"]["default"] == "4"
    assert conf_in["crest_seeds"]["options"] == ["1", "2", "3", "4", "5", "6"]
    assert conf_in["pcm_variant"]["default"] == "C-PCM"
    assert "torch==2.8.0+cpu" not in conf_raw
    assert "mace-torch" not in conf_raw
    assert "aimnet>=" not in conf_raw
    assert "Colab GPU in Wave 2" in conf_raw

    # 05_gvpt2_6shard_anharmonic.yml (C12 + v13 12-shard def2-TZVP default)
    gv_raw = (wf_dir / "05_gvpt2_6shard_anharmonic.yml").read_text(encoding="utf-8")
    gv = yaml.safe_load(gv_raw)
    gv_in = (gv.get("on") or gv[True])["workflow_dispatch"]["inputs"]
    assert gv_in["method"]["default"] == "r2SCAN-D4"
    assert gv_in["basis"]["default"] == "def2-TZVP"
    assert "def2-SVP" in gv_in["basis"]["options"] and "def2-TZVP" in gv_in["basis"]["options"]
    assert "STO-3G" not in gv_in["basis"]["options"]
    assert gv_in["step_size"]["default"] == "0.04"
    assert gv_in["step_size"]["options"] == ["0.04", "0.03", "0.025", "0.05"]
    assert gv["jobs"]["gvpt2_shard"]["strategy"]["matrix"]["shard_id"] == list(range(12))
    assert "isotope_avg=False" in gv_raw
    assert "thermo.harmonic_analysis(mol_eq, h_raw, mass=masses_mono)" in gv_raw
    assert '"convergence_energy": 1e-8' in gv_raw
    assert '"convergence_grms": 1e-5' in gv_raw
    assert '"convergence_gmax": 3e-5' in gv_raw
    assert "grid_level=5" in gv_raw

    # 04_crest_nci_dimer_bsse.yml (C13 + v13 3-job parallel decoupled opt_basis/bsse_basis)
    nci_raw = (wf_dir / "04_crest_nci_dimer_bsse.yml").read_text(encoding="utf-8")
    nci = yaml.safe_load(nci_raw)
    nci_in = (nci.get("on") or nci[True])["workflow_dispatch"]["inputs"]
    assert set(nci["jobs"].keys()) == {"plan_crest_nci", "refine_and_bsse", "aggregate_and_seal"}
    assert nci_in["opt_basis"]["default"] == "def2-TZVP"
    assert nci_in["bsse_basis"]["default"] == "def2-TZVPD"
    assert "ma-def2-TZVP" in nci_in["bsse_basis"]["options"]
    assert nci_in["monomer_a_multiplicity"]["default"] == "1"
    assert nci_in["monomer_b_multiplicity"]["default"] == "1"
    assert nci_in["max_refine_conformers"]["default"] == "3"
    assert "solvation" not in nci_in  # redundant 1-option gas dropdown removed (gas enforced in nci_bsse_ops.py)
    assert "spin=0" not in nci_raw
    assert "scripts/nci_bsse_ops.py" in nci_raw


def test_boltzmann_ensemble_uses_gibbs_298k_and_e0_2k_when_thermo_present() -> None:
    """Verify C09: 298.15 K weights use G_298, 2.0 K jet weights use E_0, and electronic fallback tags honestly."""
    # Construct two verified minima where electronic energy favors conf 1,
    # E_0 = E_elec + ZPE favors conf 2 (ZPE crossover!), and G_298 strongly favors conf 1 (entropy).
    records_thermo = [
        {
            "conformer_index": 1,
            "dft_energy_hartree": -154.931000,
            "zpe_hartree": 0.081500,
            "e0_hartree": -154.849500,          # HIGHER E_0 than conf 2 (+0.0005 Eh = +0.314 kcal/mol)
            "delta_g_298_hartree": -154.875000, # LOWER G_298 than conf 2 (-0.0020 Eh = -1.255 kcal/mol)
            "n_imaginary_modes": 0,
        },
        {
            "conformer_index": 2,
            "dft_energy_hartree": -154.930800,
            "zpe_hartree": 0.080800,
            "e0_hartree": -154.850000,          # LOWER E_0 -> MUST dominate at 2.0 K!
            "delta_g_298_hartree": -154.873000, # HIGHER G_298 -> minor at 298.15 K!
            "n_imaginary_modes": 0,
        },
        {
            "conformer_index": 3,
            "dft_energy_hartree": -154.935000,
            "zpe_hartree": 0.080000,
            "e0_hartree": -154.855000,
            "delta_g_298_hartree": -154.880000,
            "n_imaginary_modes": 1,             # Saddle point -> MUST be excluded (weight 0.0)
        },
    ]
    out = conformers.compute_boltzmann_ensemble(records_thermo, temperatures_k=(298.15, 2.0))
    assert out["boltzmann_energy_basis"] == "gibbs_298K_and_E0_2K"
    by_idx = {r["conformer_index"]: r for r in out["conformers"]}
    assert by_idx[3]["boltzmann_weight_298K"] == 0.0 and by_idx[3]["boltzmann_weight_2K"] == 0.0
    # At 298.15 K, G_298 favors conf 1 (~89.3% vs ~10.7%)
    expected_ratio_298 = math.exp(-(((-154.873000) - (-154.875000)) * conformers.HARTREE_TO_KCAL_MOL) / (0.00198720425864083 * 298.15))
    expected_w1_298 = 1.0 / (1.0 + expected_ratio_298)
    assert by_idx[1]["boltzmann_weight_298K"] == pytest.approx(expected_w1_298, abs=1e-10)
    assert by_idx[1]["boltzmann_weight_298K"] > 0.85
    # At 2.0 K supersonic jet, E_0 favors conf 2 (~100% vs ~0%)!
    assert by_idx[2]["boltzmann_weight_2K"] == pytest.approx(1.0, abs=1e-9)
    assert by_idx[1]["boltzmann_weight_2K"] < 1e-9

    # Electronic-only fallback when frequencies/thermo absent
    out_elec = conformers.compute_boltzmann_ensemble(
        [
            {"conformer_index": 1, "dft_energy_hartree": -154.9310, "n_imaginary_modes": None},
            {"conformer_index": 2, "dft_energy_hartree": -154.9300, "n_imaginary_modes": None},
        ]
    )
    assert out_elec["boltzmann_energy_basis"] == "electronic_only_no_zpe"


def test_stage_b_anded_deduplication_and_chao_jost_coverage_heuristic() -> None:
    """Verify C07/C08: strict ANDed Stage-B dedup (|dE|<=0.05, |dB|/B<=0.1%, RMSD<=0.125) and Chao-Jost heuristic."""
    syms = ["O", "H", "H"]
    base = np.array([[0.0, 0.0, 0.0], [0.0, 0.757, 0.587], [0.0, -0.757, 0.587]], dtype=np.float64)
    # Exact rigid rotation + translation of base -> identical geometry (RMSD ~ 0, dB ~ 0)
    theta = 0.73
    rot = np.array(
        [
            [math.cos(theta), -math.sin(theta), 0.0],
            [math.sin(theta), math.cos(theta), 0.0],
            [0.0, 0.0, 1.0],
        ]
    )
    rotated = base @ rot.T + np.array([1.2, -0.5, 2.3])
    # Slightly bent conformer (large RMSD > 0.125 A and distinct rotational constants)
    bent = np.array([[0.0, 0.0, 0.0], [0.0, 0.92, 0.35], [0.0, -0.92, 0.35]], dtype=np.float64)

    e0 = -76.317000
    # 1. Exact duplicate across 4 seeds (dE = 0.01 kcal/mol <= 0.05, dB = 0, RMSD = 0) -> MUST merge to 1 cluster
    candidates = [
        {"symbols": syms, "coords": base.tolist(), "energy_hartree": e0, "seed_id": 0},
        {"symbols": syms, "coords": rotated.tolist(), "energy_hartree": e0 + 0.01 / conformers.HARTREE_TO_KCAL_MOL, "seed_id": 1},
        {"symbols": syms, "coords": base.tolist(), "energy_hartree": e0 + 0.02 / conformers.HARTREE_TO_KCAL_MOL, "seed_id": 2},
        {"symbols": syms, "coords": rotated.tolist(), "energy_hartree": e0 + 0.01 / conformers.HARTREE_TO_KCAL_MOL, "seed_id": 3},
        # 2. Fails ONLY |dE| gate (dE = 0.20 kcal/mol > 0.05, even though geometry is identical) -> MUST stay distinct!
        {"symbols": syms, "coords": base.tolist(), "energy_hartree": e0 + 0.20 / conformers.HARTREE_TO_KCAL_MOL, "seed_id": 0},
        {"symbols": syms, "coords": rotated.tolist(), "energy_hartree": e0 + 0.21 / conformers.HARTREE_TO_KCAL_MOL, "seed_id": 1},
        # 3. Fails geometry/rot-const gates (same energy as e0, but bent RMSD > 0.125 A) -> MUST stay distinct!
        {"symbols": syms, "coords": bent.tolist(), "energy_hartree": e0, "seed_id": 0},
        {"symbols": syms, "coords": bent.tolist(), "energy_hartree": e0 + 0.01 / conformers.HARTREE_TO_KCAL_MOL, "seed_id": 2},
    ]
    dedup = conformers.deduplicate_conformers_stage_b(candidates)
    assert dedup["input_count"] == 8
    assert dedup["unique_count"] == 3
    assert dedup["duplicates_removed"] == 5
    assert dedup["thresholds"]["logic"] == "AND"
    assert sorted(dedup["seed_incidence_counts"]) == [2, 2, 4]

    # All 3 clusters seen in >= 2 seeds (Q1 = 0) -> Chao-Jost coverage = 1.0 -> CONVERGED_95
    cov_conv = conformers.compute_chao_jost_coverage(dedup["seed_incidence_counts"], n_seeds=4)
    assert cov_conv["is_completeness_proof"] is False
    assert "heuristic" in cov_conv["scientific_disclaimer"].lower()
    assert cov_conv["coverage_estimate"] == pytest.approx(1.0, abs=1e-12)
    assert cov_conv["status"] == "CONVERGED_95"

    # Many singletons -> Chao-Jost < 0.95 -> BUDGET_CAPPED
    cov_cap = conformers.compute_chao_jost_coverage([2, 2, 1, 1, 1, 1, 1, 1], n_seeds=4)
    assert cov_cap["is_completeness_proof"] is False
    assert cov_cap["singletons_q1"] == 6
    assert cov_cap["doubletons_q2"] == 2
    assert 0.45 < cov_cap["coverage_estimate"] < 0.60
    assert cov_cap["status"] == "BUDGET_CAPPED"

    # Single seed K=1 -> cannot assess cross-seed rediscovery -> BUDGET_CAPPED
    cov_k1 = conformers.compute_chao_jost_coverage([1, 1, 1], n_seeds=1)
    assert cov_k1["coverage_estimate"] == 0.0
    assert cov_k1["status"] == "BUDGET_CAPPED"

    # Multi-seed start generator produces K=4 distinct geometries preserving atom order
    starts = conformers.generate_seeded_start_geometries(syms, base, n_seeds=4)
    assert len(starts) == 4
    assert starts[0]["seed_method"] == "canonical_input"
    assert np.allclose(starts[0]["coords"], base)
    for k in range(1, 4):
        assert np.asarray(starts[k]["coords"]).shape == (3, 3)
        assert not np.allclose(starts[k]["coords"], base)


# ---------------------------------------------------------------------------
# 2. C12: Variational Fermi Type-I & Type-II Polyad Diagonalization vs Exact Fock Space
# ---------------------------------------------------------------------------


def _exact_fock_q_op(n_basis: int) -> np.ndarray:
    a = np.diag(np.sqrt(np.arange(1, n_basis, dtype=np.float64)), 1)
    return (a + a.T) / math.sqrt(2.0)


def test_gvpt2_variational_fermi_type_i_and_ii_polyads_match_exact_fock_space() -> None:
    """Verify C12: pure-NumPy np.linalg.eigh Fermi Type-I & II polyads match exact Fock space < 0.05 cm^-1."""
    # Case A: Type-I Fermi resonance (CO2/EC-like: 2*w0 = 1400 cm^-1 ~ w1 = 1410 cm^-1, phi_001 = 50 cm^-1)
    w0, w1, phi001 = 700.0, 1410.0, 50.0
    dq = 0.04

    def h2(q0: float, q1: float) -> np.ndarray:
        return np.array(
            [
                [w0 + phi001 * q1, phi001 * q0],
                [phi001 * q0, w1],
            ],
            dtype=np.float64,
        )

    disp_1 = {
        (0, +1): h2(+dq, 0.0),
        (0, -1): h2(-dq, 0.0),
        (1, +1): h2(0.0, +dq),
        (1, -1): h2(0.0, -dq),
    }
    res_f1 = gvpt2_shard_runner.compute_gvpt2_from_reduced_hessians([w0, w1], h2(0.0, 0.0), disp_1, step_q=dq)
    assert res_f1["anharmonic_scope"] == "fermi_type_I_II_polyad_GVPT2_frequencies_harmonic_IR_intensities_no_darling_dennison"
    assert len(res_f1["fermi_resonances"]) == 1
    assert res_f1["fermi_resonances"][0]["type"] == "Fermi_I"
    assert len(res_f1["gvpt2_fermi_polyad_bands"]) == 1

    poly1 = res_f1["gvpt2_fermi_polyad_bands"][0]
    assert poly1["dimension"] == 2
    assert poly1["trace_invariance_residual_cm1"] < 1e-11
    labels1 = [s["state_label"] for s in poly1["basis_states"]]
    assert labels1 == ["1*nu_1", "2*nu_0"]
    for band in poly1["bands"]:
        assert sum(band["mixing_percentages"].values()) == pytest.approx(100.0, abs=1e-9)

    # Compare against exact Fock-space full Hamiltonian diagonalization
    n_f = 10
    q_op = _exact_fock_q_op(n_f)
    eye = np.eye(n_f)
    h0_f = np.kron(np.diag(w0 * (np.arange(n_f) + 0.5)), eye) + np.kron(eye, np.diag(w1 * (np.arange(n_f) + 0.5)))
    v3_f = 0.5 * phi001 * (np.kron(q_op, eye) @ np.kron(q_op, eye) @ np.kron(eye, q_op))
    evals_f = np.linalg.eigvalsh(h0_f + v3_f)
    trans_f = evals_f - evals_f[0]
    exact_doublet_1 = sorted(float(t) for t in trans_f if 1300.0 < t < 1500.0)
    assert len(exact_doublet_1) == 2
    assert np.max(np.abs(np.asarray(poly1["eigenvalues_cm1"]) - np.asarray(exact_doublet_1))) < 0.05
    # DVPT2 unperturbed fundamental differs significantly from the variationally shifted doublet
    assert abs(res_f1["dvpt2_fundamentals_cm1"][1] - poly1["eigenvalues_cm1"][1]) > 5.0

    # Case B: Type-II Fermi resonance (w0=600, w1=900, w2=1510, phi_012=50 cm^-1)
    wa, wb, wc, p012 = 600.0, 900.0, 1510.0, 50.0

    def h3(qa: float, qb: float, qc: float) -> np.ndarray:
        return np.array(
            [
                [wa, p012 * qc, p012 * qb],
                [p012 * qc, wb, p012 * qa],
                [p012 * qb, p012 * qa, wc],
            ],
            dtype=np.float64,
        )

    disp_2 = {
        (0, +1): h3(+dq, 0.0, 0.0),
        (0, -1): h3(-dq, 0.0, 0.0),
        (1, +1): h3(0.0, +dq, 0.0),
        (1, -1): h3(0.0, -dq, 0.0),
        (2, +1): h3(0.0, 0.0, +dq),
        (2, -1): h3(0.0, 0.0, -dq),
    }
    res_f2 = gvpt2_shard_runner.compute_gvpt2_from_reduced_hessians([wa, wb, wc], h3(0.0, 0.0, 0.0), disp_2, step_q=dq)
    assert len(res_f2["fermi_resonances"]) == 1
    assert res_f2["fermi_resonances"][0]["type"] == "Fermi_II"
    poly2 = res_f2["gvpt2_fermi_polyad_bands"][0]
    assert poly2["dimension"] == 2
    assert [s["state_label"] for s in poly2["basis_states"]] == ["1*nu_2", "nu_0+nu_1"]

    n3 = 6
    q3 = _exact_fock_q_op(n3)
    i3 = np.eye(n3)
    h0_3 = np.diag(
        np.kron(np.kron(wa * (np.arange(n3) + 0.5), np.ones(n3)), np.ones(n3))
        + np.kron(np.kron(np.ones(n3), wb * (np.arange(n3) + 0.5)), np.ones(n3))
        + np.kron(np.kron(np.ones(n3), np.ones(n3)), wc * (np.arange(n3) + 0.5))
    )
    v3_3 = p012 * (np.kron(np.kron(q3, i3), i3) @ np.kron(np.kron(i3, q3), i3) @ np.kron(np.kron(i3, i3), q3))
    ev3 = np.linalg.eigvalsh(h0_3 + v3_3)
    exact_doublet_2 = sorted(float(t) for t in (ev3 - ev3[0]) if 1400.0 < t < 1600.0)
    assert len(exact_doublet_2) == 2
    assert np.max(np.abs(np.asarray(poly2["eigenvalues_cm1"]) - np.asarray(exact_doublet_2))) < 0.05


def test_gvpt2_monoisotopic_mass_resolver_and_step_q_validation() -> None:
    """Verify C12: _resolve_atomic_masses_amu returns exact monoisotopic Cl=34.9689 (NOT 35.45) and validates dq."""
    masses = gvpt2_shard_runner._resolve_atomic_masses_amu(["H", "Cl", "C", "O"])
    assert masses[0] == pytest.approx(1.007825, abs=1e-4)
    assert masses[1] == pytest.approx(34.968853, abs=1e-4)
    assert abs(masses[1] - 35.45) > 0.45  # Strictly NOT isotope-averaged!
    assert masses[2] == pytest.approx(12.0, abs=1e-5)
    assert masses[3] == pytest.approx(15.994915, abs=1e-4)

    assert gvpt2_shard_runner.DEFAULT_GVPT2_STEP_Q == pytest.approx(0.04)
    assert gvpt2_shard_runner.validate_gvpt2_step_q(0.04) == pytest.approx(0.04)
    with pytest.raises(ValueError, match="0.025"):
        gvpt2_shard_runner.validate_gvpt2_step_q(0.01)
    with pytest.raises(ValueError, match="0.05"):
        gvpt2_shard_runner.validate_gvpt2_step_q(0.08)


# ---------------------------------------------------------------------------
# 3. C13: Gas-Phase BSSE Gate, Fragment Spin Parity & Deformation Energy Math
# ---------------------------------------------------------------------------


def test_bsse_continuum_solvation_refusal_fragment_spin_parity_and_deformation() -> None:
    """Verify C13: continuum solvation refused, open-shell spin validated, deformation energies computed."""
    # Continuum solvation MUST raise ValueError in both gate and compute_counterpoise_bsse
    for bad_solv in ("pcm", "ddcosmo", "PCM", "DDCOSMO"):
        with pytest.raises(ValueError, match="Continuum solvation"):
            vdw_titration_diff.validate_bsse_solvation_gate(bad_solv)
        with pytest.raises(ValueError, match="Continuum solvation"):
            vdw_titration_diff.compute_counterpoise_bsse(
                {
                    "solvation": bad_solv,
                    "e_dimer_hartree": -152.0,
                    "e_monomer_a_hartree": -76.0,
                    "e_monomer_b_hartree": -76.0,
                    "e_monomer_a_dcbs_hartree": -76.001,
                    "e_monomer_b_dcbs_hartree": -76.001,
                }
            )

    # Fragment spin parity: H2O (10e) + OH radical (9e, mult=2) -> dimer mult=2 (spin_ab=1, spin_a=0, spin_b=1)
    spin_ab, spin_a, spin_b = vdw_titration_diff.validate_dimer_fragment_states(
        ["O", "H", "H"], 0, 1,
        ["O", "H"], 0, 2,
        0, 2,
    )
    assert (spin_ab, spin_a, spin_b) == (1, 0, 1)

    # Fail-closed if OH radical (9e odd) is given singlet mult=1 (spin=0)
    with pytest.raises(ValueError, match="Electron parity mismatch"):
        vdw_titration_diff.validate_dimer_fragment_states(
            ["O", "H", "H"], 0, 1,
            ["O", "H"], 0, 1,
            0, 2,
        )

    # Deformation energy & total binding energy arithmetic
    res = vdw_titration_diff.compute_counterpoise_bsse(
        {
            "method": "wB97M-V",
            "basis": "def2-TZVPD",
            "solvation": "gas",
            "e_dimer_hartree": -152.870000,
            "e_monomer_a_hartree": -76.430000,
            "e_monomer_b_hartree": -76.430000,
            "e_monomer_a_dcbs_hartree": -76.430500,
            "e_monomer_b_dcbs_hartree": -76.430400,
            "e_monomer_a_relaxed_hartree": -76.430200,
            "e_monomer_b_relaxed_hartree": -76.430150,
        }
    )
    assert res["delta_e_def_a_hartree"] == pytest.approx(0.000200, abs=1e-12)
    assert res["delta_e_def_b_hartree"] == pytest.approx(0.000150, abs=1e-12)
    assert res["delta_e_def_total_hartree"] == pytest.approx(0.000350, abs=1e-12)
    assert res["delta_e_bind_cp_hartree"] == pytest.approx(
        res["delta_e_int_cp_hartree"] + res["delta_e_def_total_hartree"],
        abs=1e-12,
    )
    assert res["delta_e_bind_cp_kcal_mol"] == pytest.approx(
        res["delta_e_int_cp_kcal_mol"] + res["delta_e_def_total_kcal_mol"],
        abs=1e-9,
    )


# ---------------------------------------------------------------------------
# 4. C06: Voila GUI PySCF T2 RHF/STO-3G Smoke-Check Copy & Singlet Gating
# ---------------------------------------------------------------------------


@requires_ipywidgets
def test_c06_gui_pyscf_rhf_sto3g_smoke_check_label_and_singlet_gating(tmp_path: Path) -> None:
    """Verify C06: <2 s software smoke check labeling and strict closed-shell singlet gating."""
    from cochem_base.exceptions import MethodologyViolationError
    from ui.voila_layout.cochem_gui import CoChemGUI

    old_env = {k: os.environ.get(k) for k in ("COCHEM_ARTIFACT_DIR", "COCHEM_CONFIG", "COCHEM_STUDENT_AUTO_REMOTE_CHECK")}
    try:
        os.environ["COCHEM_ARTIFACT_DIR"] = str(tmp_path / "art")
        os.environ["COCHEM_CONFIG"] = str(tmp_path / "absent.json")
        os.environ["COCHEM_STUDENT_AUTO_REMOTE_CHECK"] = "0"
        gui = CoChemGUI()
        pyscf_labels = [lbl for lbl, val in gui.matrix_engine.options if val == "PYSCF"]
        assert len(pyscf_labels) == 1
        assert "<2 s" in pyscf_labels[0]
        assert "smoke check" in pyscf_labels[0].lower()
        assert "not for quantitative rankings" in pyscf_labels[0].lower()

        gui.matrix_geometry.value = "3\nwater\nO 0 0 0\nH 0 0.757 0.587\nH 0 -0.757 0.587\n"
        gui.matrix_engine.value = "PYSCF"
        gui.charge_input.value = 0
        gui.multiplicity_input.value = 1
        cfg = gui._pyscf_run_config()
        assert cfg["engine"] == "pyscf" and cfg["multiplicity"] == 1

        # Open-shell doublet MUST fail closed
        gui.multiplicity_input.value = 2
        with pytest.raises(MethodologyViolationError, match="closed-shell singlet"):
            gui._pyscf_run_config()

        # Odd-electron charged water (H2O+, 9e) with mult=1 MUST fail closed
        gui.multiplicity_input.value = 1
        gui.charge_input.value = 1
        with pytest.raises(MethodologyViolationError, match="even electron count"):
            gui._pyscf_run_config()
    finally:
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


# ---------------------------------------------------------------------------
# 5. Real Zero-Mock PySCF Quantum Chemistry Verification (Runs in WSL PySCF)
# ---------------------------------------------------------------------------


@requires_pyscf
def test_real_pyscf_monoisotopic_rotational_constants_h2o_and_hcl() -> None:
    """Verify C09 with real PySCF: H2O and HCl use exact monoisotopic masses (Cl=34.968853, NOT 35.45)."""
    from pyscf import gto, lib

    lib.num_threads(2)

    # 1. HCl: stark distinction between ^35Cl (34.968853) and natural Cl (35.45)
    r_hcl = 1.27455  # Angstrom
    mol_hcl = gto.M(atom=f"H 0 0 0; Cl 0 0 {r_hcl}", unit="Angstrom", basis="def2-SVP", verbose=0)
    spec_r2, _ = conformers.normalize_method_and_basis("r2SCAN-D4", "def2-SVP")
    mf_hcl = conformers._build_pyscf_mf(mol_hcl, spec_r2, solvation="gas", solvent_name=None, grid_level=4)
    assert mf_hcl.grids.level == 4
    mf_hcl.kernel()
    assert mf_hcl.converged
    props_hcl = conformers.compute_rotational_and_dipole_properties(mol_hcl, mf_hcl)
    assert props_hcl["mass_convention"] == "monoisotopic_principal_isotope"
    m_h, m_cl = props_hcl["atomic_masses_amu"]
    assert m_h == pytest.approx(1.007825, abs=1e-4)
    assert m_cl == pytest.approx(34.968853, abs=1e-4)
    assert abs(m_cl - 35.45) > 0.45
    # Exact analytical B_e for diatomic H-35Cl: mu = m_H*m_Cl/(m_H+m_Cl), I = mu * r^2
    mu_mono = (m_h * m_cl) / (m_h + m_cl)
    b_expected_mono = conformers.CONV_AMU_A2_TO_MHZ / (mu_mono * r_hcl * r_hcl)
    mu_avg = (1.008 * 35.45) / (1.008 + 35.45)
    b_wrong_avg = conformers.CONV_AMU_A2_TO_MHZ / (mu_avg * r_hcl * r_hcl)
    assert props_hcl["rotational_constants_mhz"]["A_e"] is None
    assert props_hcl["rotational_constants_mhz"]["B_e"] == pytest.approx(b_expected_mono, rel=1e-9)
    assert abs(props_hcl["rotational_constants_mhz"]["B_e"] - b_wrong_avg) > 100.0  # >100 MHz shift!

    # 2. H2O with wB97M-V (verify nlcgrids.level=2) and C-PCM solvation variant
    mol_h2o = gto.M(atom="O 0 0 0; H 0 0.757 0.587; H 0 -0.757 0.587", unit="Angstrom", basis="def2-SVP", verbose=0)
    spec_wb, _ = conformers.normalize_method_and_basis("wB97M-V", "def2-SVP")
    mf_wb = conformers._build_pyscf_mf(mol_h2o, spec_wb, solvation="pcm", solvent_name="water", grid_level=4, nlcgrid_level=2)
    assert mf_wb.grids.level == 4
    assert mf_wb.nlc == "vv10"
    assert mf_wb.nlcgrids.level == 2
    assert mf_wb.with_solvent.method == "C-PCM"

    # 3. Real refine_with_pyscf(run_frequencies=True) on H2O at r2SCAN-D4/def2-SVP
    with tempfile.TemporaryDirectory() as td:
        h2o_frame = {"symbols": ["O", "H", "H"], "coords": [[0.0, 0.0, 0.0], [0.0, 0.757, 0.587], [0.0, -0.757, 0.587]]}
        summary = conformers.refine_with_pyscf(
            h2o_frame,
            Path(td),
            method="r2SCAN-D4",
            basis="def2-SVP",
            solvation="gas",
            run_frequencies=True,
            cores=2,
        )
        assert summary["method"] == "r2SCAN-D4"
        assert summary["grid_level"] == 5
        assert summary["mass_convention"] == "monoisotopic_principal_isotope"
        assert summary["n_imaginary_modes"] == 0
        assert len(summary["frequencies_cm1"]) == 3
        assert summary["zpe_hartree"] > 0.015
        assert summary["e0_hartree"] == pytest.approx(summary["energy_hartree"] + summary["zpe_hartree"], abs=1e-12)
        assert summary["g_298_hartree"] == pytest.approx(summary["delta_g_298_hartree"], abs=1e-12)
        assert summary["g_298_hartree"] < summary["e0_hartree"]  # -TS < 0 lowers G(298) below E_0


@requires_pyscf
def test_real_pyscf_analytic_vs_fd_hessian_r2scan_d4_h2o() -> dict[str, float]:
    """Verify 6(b): real PySCF r2SCAN-D4/def2-SVP analytic vs central-FD Hessian on H2O (raw + ASR fix)."""
    from pyscf import gto, lib

    lib.num_threads(2)
    mol = gto.M(
        atom="O 0.0 0.0 0.0; H 0.0 0.757 0.587; H 0.0 -0.757 0.587",
        unit="Angstrom",
        basis="def2-SVP",
        verbose=0,
    )
    spec, _ = conformers.normalize_method_and_basis("r2SCAN-D4", "def2-SVP")
    mf = conformers._build_pyscf_mf(mol, spec, solvation="gas", solvent_name=None, grid_level=5)
    mf.conv_tol = 1e-11
    mf.kernel()
    assert mf.converged

    h_raw = mf.Hessian().kernel()
    h_asr, h_diag = conformers.compute_validated_pyscf_hessian(mf, enforce_asr=True)
    n = mol.natm
    h_raw_2d = h_raw.transpose(0, 2, 1, 3).reshape(3 * n, 3 * n)
    h_asr_2d = h_asr.transpose(0, 2, 1, 3).reshape(3 * n, 3 * n)

    # Central finite difference of complete nuclear gradients (including D4 dispersion gradient)
    step = 1e-3  # Bohr
    coords0 = mol.atom_coords(unit="Bohr")
    h_fd = np.zeros((3 * n, 3 * n), dtype=np.float64)
    for i in range(n):
        for x in range(3):
            idx = 3 * i + x

            def _grad_at(delta: float) -> np.ndarray:
                c = coords0.copy()
                c[i, x] += delta
                m2 = gto.M(atom=[(mol.atom_symbol(k), c[k]) for k in range(n)], unit="Bohr", basis="def2-SVP", verbose=0)
                mf2 = conformers._build_pyscf_mf(m2, spec, solvation="gas", solvent_name=None, grid_level=5)
                mf2.conv_tol = 1e-11
                mf2.kernel()
                return mf2.nuc_grad_method().kernel().reshape(3 * n)

            h_fd[:, idx] = (_grad_at(+step) - _grad_at(-step)) / (2.0 * step)
    h_fd = 0.5 * (h_fd + h_fd.T)

    raw_max_diff = float(np.max(np.abs(h_raw_2d - h_fd)))
    asr_max_diff = float(np.max(np.abs(h_asr_2d - h_fd)))
    assert h_diag["asr_applied"] is True
    assert h_diag["post_max_asymmetry_eh_bohr2"] < 1.0e-13
    assert h_diag["post_translational_residual_eh_bohr2"] <= 1.0e-3
    # Confirm ASR collapses PySCF r2SCAN self-block quadrature error by >100x (< 5e-4 Eh/bohr^2)
    assert asr_max_diff < 5.0e-4, f"ASR analytic-vs-FD Hessian diff too large: {asr_max_diff:.6e}"
    assert asr_max_diff < raw_max_diff * 0.05
    # Fail-closed check: raw un-ASR'd r2SCAN-D4 Hessian violates default 1e-3 translational residual gate
    with pytest.raises(RuntimeError, match="post-ASR translational/symmetry validation"):
        conformers.apply_hessian_asr_and_validate(h_raw, enforce_asr=False, max_post_tr_residual=1e-3)
    return {
        "raw_max_abs_diff_eh_bohr2": raw_max_diff,
        "asr_max_abs_diff_eh_bohr2": asr_max_diff,
        "raw_tr_residual": h_diag["raw_translational_residual_eh_bohr2"],
        "post_tr_residual": h_diag["post_translational_residual_eh_bohr2"],
        "post_asymmetry": h_diag["post_max_asymmetry_eh_bohr2"],
    }


def test_hessian_asr_symmetrizes_first_and_fails_closed_on_residual() -> None:
    """Verify V-A6 fix #1: off-diagonal symmetrization runs before ASR and residual gate fails closed."""
    # Construct a valid symmetric 3-atom spring-network Cartesian Hessian satisfying exact ASR.
    k01 = np.array([[0.40, 0.05, 0.00], [0.05, 0.25, -0.02], [0.00, -0.02, 0.15]], dtype=np.float64)
    k02 = np.array([[0.35, -0.04, 0.01], [-0.04, 0.20, 0.03], [0.01, 0.03, 0.12]], dtype=np.float64)
    k12 = np.array([[0.08, 0.01, 0.00], [0.01, 0.06, -0.01], [0.00, -0.01, 0.04]], dtype=np.float64)
    h_exact = np.zeros((3, 3, 3, 3), dtype=np.float64)
    h_exact[0, 1] = -k01
    h_exact[1, 0] = -k01.T
    h_exact[0, 2] = -k02
    h_exact[2, 0] = -k02.T
    h_exact[1, 2] = -k12
    h_exact[2, 1] = -k12.T
    for a in range(3):
        h_exact[a, a] = -sum(h_exact[a, b] for b in range(3) if b != a)

    # Inject r2SCAN-like self-block error (+0.025 on atom 0) plus small off-diagonal asymmetry.
    h_noisy = h_exact.copy()
    h_noisy[0, 0] += 0.025 * np.eye(3)
    h_noisy[0, 1, 0, 1] += 2.0e-5
    h_noisy[1, 0, 1, 0] -= 2.0e-5  # antisymmetric mismatch cancels exactly when symmetrizing FIRST!

    h_fixed, diag = conformers.apply_hessian_asr_and_validate(h_noisy, enforce_asr=True, max_post_tr_residual=1e-3)
    assert diag["asr_applied"] is True
    assert diag["raw_translational_residual_eh_bohr2"] > 0.02
    assert diag["post_max_asymmetry_eh_bohr2"] < 1e-14
    assert diag["post_translational_residual_eh_bohr2"] < 1e-14
    # Because symmetrization runs FIRST, the +/-2e-5 antisymmetric off-diagonal noise cancels completely
    # before forming H[0, 0] = -(H[0, 1] + H[0, 2]), recovering h_exact to machine precision!
    assert float(np.max(np.abs(h_fixed - h_exact))) < 1e-14

    # Corrupt off-diagonal block with a large non-symmetric off-diagonal matrix whose sum is strongly
    # antisymmetric -> re-symmetrizing H[a,a] leaves post_tr_res > 1e-3 -> must FAIL CLOSED!
    h_corrupt = h_exact.copy()
    antisym = np.array([[0.0, 0.05, 0.0], [-0.05, 0.0, 0.0], [0.0, 0.0, 0.0]], dtype=np.float64)
    h_corrupt[0, 1] += antisym
    h_corrupt[1, 0] += antisym.T
    with pytest.raises(RuntimeError, match="post-ASR translational/symmetry validation"):
        conformers.apply_hessian_asr_and_validate(h_corrupt, enforce_asr=True, max_post_tr_residual=1e-3)

    # Disabling ASR on the broken self-block must also fail closed under default tolerance
    with pytest.raises(RuntimeError, match="post-ASR translational/symmetry validation"):
        conformers.apply_hessian_asr_and_validate(h_noisy, enforce_asr=False, max_post_tr_residual=1e-3)


def test_gvpt2_aggregate_shards_gates_xyz_sha256_and_asr_residual(tmp_path: Path) -> None:
    """Verify V-A6 fix #2: aggregate_shards rejects xyz_sha256 mismatch and ASR residual > 1e-3."""
    eq_xyz = tmp_path / "h2o_eq.xyz"
    eq_xyz.write_text(
        "3\nH2O eq\n"
        "O  0.000000  0.000000  0.000000\n"
        "H  0.000000  0.757000  0.587000\n"
        "H  0.000000 -0.757000  0.587000\n",
        encoding="utf-8",
    )
    nm_json = tmp_path / "normal_modes.json"
    harmonic_cm1 = [1600.0, 3700.0, 3800.0]
    disp_vecs = np.zeros((3, 3, 3), dtype=np.float64)
    disp_vecs[0, 1, 1] = 0.05
    disp_vecs[1, 2, 1] = 0.05
    disp_vecs[2, 0, 2] = 0.05
    eq_h = np.diag(harmonic_cm1)
    nm_json.write_text(
        json.dumps(
            {
                "harmonic_cm1": harmonic_cm1,
                "displacement_vectors": disp_vecs.tolist(),
                "eq_hessian_q": eq_h.tolist(),
            }
        ),
        encoding="utf-8",
    )

    plan_dir = tmp_path / "plan"
    plan = gvpt2_shard_runner.build_gvpt2_plan(
        xyz_path=eq_xyz,
        output_dir=plan_dir,
        n_shards=2,
        step_size=0.04,
        normal_modes_json=nm_json,
    )
    plan_path = plan_dir / "gvpt2_plan.json"
    shards_dir = tmp_path / "shards"
    shards_dir.mkdir(parents=True, exist_ok=True)

    def _write_shards(tamper_sha_did: str | None = None, bad_asr_did: str | None = None) -> None:
        for sid_str, entries in plan["shards"].items():
            disps = {}
            for entry in entries:
                did = entry["displacement_id"]
                sha = "0" * 64 if did == tamper_sha_did else entry["xyz_sha256"]
                post_tr = 2.5e-3 if did == bad_asr_did else 1.4e-5
                disps[did] = {
                    "mode_index": entry["mode_index"],
                    "sign": entry["sign"],
                    "xyz_sha256": sha,
                    "hessian_asr_diagnostics": {
                        "asr_applied": True,
                        "raw_translational_residual_eh_bohr2": 0.024,
                        "post_translational_residual_eh_bohr2": post_tr,
                        "post_max_asymmetry_eh_bohr2": 0.0,
                    },
                    "hessian": eq_h.tolist(),
                }
            (shards_dir / f"shard_{sid_str}.json").write_text(
                json.dumps({"shard_id": int(sid_str), "displacements": disps}, indent=2),
                encoding="utf-8",
            )

    # 1. Clean shards -> COMPLETE
    _write_shards()
    m_ok = gvpt2_shard_runner.aggregate_shards(
        plan_path=plan_path,
        shards_dir=shards_dir,
        output_dir=tmp_path / "agg_ok",
    )
    assert m_ok["status"] == "COMPLETE"
    assert m_ok["complete"] is True
    assert m_ok["invalid_displacements"] == []

    # 2. Tampered xyz_sha256 -> PENDING with explicit xyz_sha256_mismatch reason
    target_did = plan["shards"]["0"][0]["displacement_id"]
    _write_shards(tamper_sha_did=target_did)
    m_sha = gvpt2_shard_runner.aggregate_shards(
        plan_path=plan_path,
        shards_dir=shards_dir,
        output_dir=tmp_path / "agg_sha",
    )
    assert m_sha["status"] == "PENDING"
    assert m_sha["complete"] is False
    assert target_did in m_sha["missing_displacements"]
    assert any(
        item["displacement_id"] == target_did and item["reason"] == "xyz_sha256_mismatch"
        for item in m_sha["invalid_displacements"]
    )

    # 3. Excessive post-ASR translational residual (> 1e-3) -> PENDING with explicit reason
    _write_shards(bad_asr_did=target_did)
    m_asr = gvpt2_shard_runner.aggregate_shards(
        plan_path=plan_path,
        shards_dir=shards_dir,
        output_dir=tmp_path / "agg_asr",
    )
    assert m_asr["status"] == "PENDING"
    assert m_asr["complete"] is False
    assert target_did in m_asr["missing_displacements"]
    assert any(
        item["displacement_id"] == target_did and item["reason"] == "hessian_asr_residual_exceeded"
        for item in m_asr["invalid_displacements"]
    )


def test_vdw_titration_refuses_fabricated_intensity_one_in_co_window(tmp_path: Path) -> None:
    """Verify V-A6 fix #3: never fabricate intensity=1.0 when IR intensities are missing/None."""
    # All three payload formats must preserve intensity=None (never fabricate 1.0)
    m1 = vdw_titration_diff._extract_ir_modes({"ir_modes": [{"wavenumber_cm1": 1720.0}, {"wavenumber_cm1": 1785.0}]})
    m2 = vdw_titration_diff._extract_ir_modes({"modes": [{"freq_cm1": 1720.0, "intensity": None}]})
    m3 = vdw_titration_diff._extract_ir_modes({"frequencies_cm1": [1720.0, 1785.0]})
    assert all(item["intensity"] is None for item in m1 + m2 + m3)

    # Direct select_co_band must fail closed (ValueError / MissingIRIntensityError)
    with pytest.raises(ValueError, match="Missing real IR intensity"):
        vdw_titration_diff.select_co_band(m1, window=(1650.0, 1850.0))
    with pytest.raises(ValueError, match="Missing real IR intensity"):
        vdw_titration_diff.select_co_band(m2, window=(1650.0, 1850.0))
    with pytest.raises(ValueError, match="Missing real IR intensity"):
        vdw_titration_diff.select_co_band(m3, window=(1650.0, 1850.0))

    # Real intensities must still rank properly
    ranked = vdw_titration_diff.select_co_band(
        [{"wavenumber_cm1": 1720.0, "intensity": 45.0}, {"wavenumber_cm1": 1785.4, "intensity": 320.5}],
        window=(1650.0, 1850.0),
    )
    assert ranked is not None and ranked["wavenumber_cm1"] == pytest.approx(1785.4) and ranked["intensity"] == pytest.approx(320.5)

    # analyze_vdw_complexation must report explicit PENDING_MISSING_INTENSITIES (not pick arbitrary first mode)
    mon_json = tmp_path / "mon_noint.json"
    dim_json = tmp_path / "dim_noint.json"
    mon_json.write_text(json.dumps({"frequencies_cm1": [1710.0, 1785.0]}), encoding="utf-8")
    dim_json.write_text(json.dumps({"frequencies_cm1": [1705.0, 1768.0]}), encoding="utf-8")
    rep = vdw_titration_diff.analyze_vdw_complexation(
        complex_label="ester...H2O",
        monomer_json_path=mon_json,
        dimer_json_path=dim_json,
    )
    assert rep["computed_ir_shift"]["status"] == "PENDING_MISSING_INTENSITIES"
    assert rep["computed_ir_shift"]["delta_nu_co_cm1"] is None


@requires_pyscf
def test_real_pyscf_gvpt2_shard_records_hessian_asr_diagnostics() -> dict[str, Any]:
    """Verify real PySCF run_pyscf_shard writes hessian_asr_diagnostics and passes aggregate_shards gate."""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        eq_xyz = tmp / "h2o.xyz"
        eq_xyz.write_text(
            "3\nH2O eq\n"
            "O  0.000000  0.000000  0.000000\n"
            "H  0.000000  0.757000  0.587000\n"
            "H  0.000000 -0.757000  0.587000\n",
            encoding="utf-8",
        )
        nm_json = tmp / "normal_modes.json"
        disp_vecs = np.zeros((1, 3, 3), dtype=np.float64)
        disp_vecs[0, 1, 1] = 0.02
        disp_vecs[0, 2, 1] = -0.02
        nm_json.write_text(
            json.dumps(
                {
                    "harmonic_cm1": [1600.0],
                    "displacement_vectors": disp_vecs.tolist(),
                }
            ),
            encoding="utf-8",
        )
        plan_dir = tmp / "plan"
        gvpt2_shard_runner.build_gvpt2_plan(
            xyz_path=eq_xyz,
            output_dir=plan_dir,
            n_shards=1,
            step_size=0.04,
            normal_modes_json=nm_json,
        )
        plan_path = plan_dir / "gvpt2_plan.json"
        shards_dir = tmp / "shards"
        shard_file = gvpt2_shard_runner.run_pyscf_shard(
            plan_path=plan_path,
            shard_id=0,
            output_dir=shards_dir,
            method="r2SCAN-D4",
            basis="def2-SVP",
            grid_level=5,
            threads=2,
        )
        shard_doc = json.loads(shard_file.read_text(encoding="utf-8"))
        assert shard_doc["max_observed_post_tr_residual_eh_bohr2"] <= 1e-3
        for did, rec in shard_doc["displacements"].items():
            assert "hessian_asr_diagnostics" in rec
            assert rec["hessian_asr_diagnostics"]["asr_applied"] is True
            assert rec["hessian_asr_diagnostics"]["post_translational_residual_eh_bohr2"] <= 1e-3
            assert rec["hessian_asr_diagnostics"]["post_max_asymmetry_eh_bohr2"] < 1e-13
        manifest = gvpt2_shard_runner.aggregate_shards(
            plan_path=plan_path,
            shards_dir=shards_dir,
            output_dir=tmp / "agg",
        )
        assert manifest["complete"] is True
        assert manifest["invalid_displacements"] == []
        return {
            "max_observed_post_tr_residual_eh_bohr2": shard_doc["max_observed_post_tr_residual_eh_bohr2"],
            "n_displacements": len(shard_doc["displacements"]),
        }


@requires_pyscf
def test_real_pyscf_bsse_open_shell_radical_monomer_and_deformation() -> dict[str, float]:
    """Verify 6(d): real PySCF open-shell H2O...OH radical CP BSSE (mult_a=1, mult_b=2, spin_b=1) + deformation."""
    # H2O (Q=0, M=1, 10e) ... H-O radical (Q=0, M=2, 9e) -> Dimer (Q=0, M=2, 19e)
    # H2O hydrogens point toward -z so O_a lone pairs face +z toward the H-O donor.
    atoms_a = [
        ("O", [0.0000, 0.0000, 0.0000]),
        ("H", [0.0000, 0.7570, -0.5870]),
        ("H", [0.0000, -0.7570, -0.5870]),
    ]
    atoms_b = [
        ("O", [0.0000, 0.0000, 2.9300]),
        ("H", [0.0000, 0.0000, 1.9500]),
    ]
    # Also confirm def2-TZVPD & ma-def2-TZVP are real supported PySCF basis sets
    from pyscf import gto

    for bname in ("def2-TZVPD", "ma-def2-TZVP"):
        m_chk = gto.M(atom="O 0 0 0; H 0 0 0.97", unit="Angstrom", basis=bname, spin=1, verbose=0)
        assert m_chk.nao > 20

    res = vdw_titration_diff.run_pyscf_counterpoise_bsse(
        atoms_a,
        atoms_b,
        charge_a=0,
        mult_a=1,
        charge_b=0,
        mult_b=2,
        total_charge=0,
        total_mult=2,
        method="r2SCAN-D4",
        basis="def2-SVP",
        opt_method="r2SCAN-D4",
        solvation="gas",
        grid_level=4,
        nlcgrid_level=2,
        optimize_monomers=True,
        cores=2,
    )
    assert res["status"] == "COMPUTED"
    assert res["spin_a"] == 0 and res["spin_b"] == 1
    assert res["multiplicity_a"] == 1 and res["multiplicity_b"] == 2
    assert res["delta_e_int_cp_kcal_mol"] < 0.0  # Attractive H-bond interaction!
    assert res["bsse_kcal_mol"] > 0.0            # Variational BSSE must be positive!
    assert res["delta_e_def_a_kcal_mol"] >= -1e-6
    assert res["delta_e_def_b_kcal_mol"] >= -1e-6
    assert res["delta_e_bind_cp_kcal_mol"] == pytest.approx(
        res["delta_e_int_cp_kcal_mol"] + res["delta_e_def_total_kcal_mol"],
        abs=1e-9,
    )
    return {
        "delta_e_raw_kcal_mol": res["delta_e_raw_kcal_mol"],
        "delta_e_int_cp_kcal_mol": res["delta_e_int_cp_kcal_mol"],
        "bsse_kcal_mol": res["bsse_kcal_mol"],
        "delta_e_def_a_kcal_mol": res["delta_e_def_a_kcal_mol"],
        "delta_e_def_b_kcal_mol": res["delta_e_def_b_kcal_mol"],
        "delta_e_bind_cp_kcal_mol": res["delta_e_bind_cp_kcal_mol"],
    }
