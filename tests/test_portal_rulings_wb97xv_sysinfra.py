"""Non-mock tests for signed CoChem-Portal Rulings wb97xv-1129-6a94 & sys-1129-6700."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import numpy as np
import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "student") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "student"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import conformers  # noqa: E402
import gvpt2_shard_runner  # noqa: E402
import spcat_runner  # noqa: E402


def test_method_matrix_v4_supported_methods_and_wb97x_d3_purged() -> None:
    for method in ("RHF", "UHF", "B3LYP-D3BJ", "r2SCAN-D4", "wB97X-V", "wB97M-V"):
        spec, basis = conformers.normalize_method_and_basis(method, "def2-TZVP")
        assert spec["label"] == method
        assert basis == "def2-TZVP"
        # Method Matrix v4 Guard G7: VV10 functionals must never carry Grimme dispersion
        if spec.get("nlc") == "vv10":
            assert spec.get("dispersion") is None

    for banned in ("wB97X-D3", "DF-wB97X-D3", "wb97x-d3", "wb97x"):
        with pytest.raises(ValueError, match="Unsupported PySCF method"):
            conformers.normalize_method_and_basis(banned, "def2-TZVP")


def test_exact_quantum_partition_function_replaces_hardcoded_100(tmp_path: Path) -> None:
    # Ethylene Carbonate rotational constants at T_rot = 2.0 K (Audit #4 verification target)
    q_ec = spcat_runner.compute_asymmetric_top_partition_function(7722.6, 3970.3, 2698.6, 2.0)
    assert 52.0 < q_ec < 55.0
    assert abs(q_ec - 100.0) > 40.0

    cfg = spcat_runner.SPCATDeckConfig(
        a_mhz=7722.6,
        b_mhz=3970.3,
        c_mhz=2698.6,
        mu_a=4.9,
        temperature_k=2.0,
        constant_type="B0",
    )
    _, int_path = spcat_runner.write_pickett_decks(cfg, tmp_path, stem="ec_test", freq_max_ghz=18.0)
    int_text = int_path.read_text(encoding="utf-8")
    assert "100.0000" not in int_text
    assert f"{q_ec:.4f}" in int_text


def test_gvpt2_rovibrational_watson_a_reduction_matches_su2_operator_algebra() -> None:
    # Build a physical triatomic water-like geometry + exact analytical normal modes
    symbols = ["O", "H", "H"]
    coords = np.array(
        [
            [0.0, 0.0, 0.0],
            [0.0, 0.757, 0.587],
            [0.0, -0.757, 0.587],
        ],
        dtype=np.float64,
    )
    masses = np.array([15.9994, 1.00794, 1.00794], dtype=np.float64)
    # Construct 3 orthogonal mass-weighted internal vectors (orthogonal to translations/rotations)
    com = np.sum(coords * masses[:, None], axis=0) / np.sum(masses)
    rel = coords - com[None, :]
    sqrt_m = np.sqrt(masses)
    basis_tr = []
    for axis in range(3):
        v = np.zeros((3, 3))
        v[:, axis] = sqrt_m
        basis_tr.append(v.ravel())
    for axis in range(3):
        e = np.zeros(3)
        e[axis] = 1.0
        v = np.cross(e[None, :], rel) * sqrt_m[:, None]
        basis_tr.append(v.ravel())
    q_tr, _ = np.linalg.qr(np.column_stack(basis_tr))
    # Null space gives 3 orthonormal vibrational eigenvectors
    proj = np.eye(9) - q_tr @ q_tr.T
    eigvals, eigvecs = np.linalg.eigh(proj)
    l_mw = eigvecs[:, eigvals > 0.5].T  # (3, 9)
    assert l_mw.shape == (3, 9)

    freqs = np.array([1600.0, 3750.0, 3850.0], dtype=np.float64)
    omega_au = freqs / gvpt2_shard_runner.HARTREE_TO_CM1
    sqrt_m_me = np.repeat(np.sqrt(masses * gvpt2_shard_runner.AMU_TO_ELECTRON_MASS), 3)
    dx_bohr = (l_mw / sqrt_m_me[None, :]) / np.sqrt(omega_au)[:, None]
    phi3 = np.zeros((3, 3, 3), dtype=np.float64)

    res = gvpt2_shard_runner.compute_rovibrational_constants(
        symbols=symbols,
        eq_coords_ang=coords,
        harmonic_cm1=freqs,
        dx_bohr=dx_bohr,
        phi3_cm1=phi3,
        masses_amu=masses,
    )
    assert res["status"] == "COMPLETE"
    assert res["B_e_mhz"]["A"] > res["B_e_mhz"]["B"] > res["B_e_mhz"]["C"] > 0.0
    a_red = res["quartic_distortion_A_reduction_khz"]
    s_red = res["quartic_distortion_S_reduction_khz"]
    # Exact Watson (1977) relation: Delta_J = D_J + 2*d_2, Delta_JK = D_JK - 12*d_2, Delta_K = D_K + 10*d_2
    assert np.isclose(a_red["Delta_J"], s_red["D_J"] + 2.0 * s_red["d_2"], rtol=1e-12)
    assert np.isclose(a_red["Delta_JK"], s_red["D_JK"] - 12.0 * s_red["d_2"], rtol=1e-12)
    assert np.isclose(a_red["Delta_K"], s_red["D_K"] + 10.0 * s_red["d_2"], rtol=1e-12)
    assert np.isclose(a_red["delta_J"], -s_red["d_1"], rtol=1e-12)


def test_workflows_align_with_method_matrix_v4_and_4thread_timeouts() -> None:
    wf_dir = REPO_ROOT / ".github" / "workflows"
    conf_wf = yaml.safe_load((wf_dir / "student_conformers.yml").read_text(encoding="utf-8"))
    conf_on = conf_wf.get("on") or conf_wf[True]
    assert "wB97X-D3" not in conf_on["workflow_dispatch"]["inputs"]["method"]["options"]
    assert "wB97M-V" in conf_on["workflow_dispatch"]["inputs"]["method"]["options"]
    assert conf_wf["jobs"]["calculate"]["timeout-minutes"] == 180
    assert conf_wf["jobs"]["calculate"]["env"]["OMP_NUM_THREADS"] == "4"

    nci_wf = yaml.safe_load((wf_dir / "04_crest_nci_dimer_bsse.yml").read_text(encoding="utf-8"))
    nci_on = nci_wf.get("on") or nci_wf[True]
    assert nci_on["workflow_dispatch"]["inputs"]["method"]["default"] == "wB97M-V"
    assert nci_on["workflow_dispatch"]["inputs"]["opt_method"]["default"] == "r2SCAN-D4"
    assert nci_on["workflow_dispatch"]["inputs"]["opt_basis"]["default"] == "def2-TZVP"
    assert nci_on["workflow_dispatch"]["inputs"]["bsse_basis"]["default"] == "def2-TZVPD"
    assert "wB97X-D3" not in nci_on["workflow_dispatch"]["inputs"]["method"]["options"]
    assert set(nci_wf["jobs"].keys()) == {"plan_crest_nci", "refine_and_bsse", "aggregate_and_seal"}
    assert nci_wf["jobs"]["refine_and_bsse"]["timeout-minutes"] == 180

    gvpt2_wf = yaml.safe_load((wf_dir / "05_gvpt2_6shard_anharmonic.yml").read_text(encoding="utf-8"))
    gvpt2_on = gvpt2_wf.get("on") or gvpt2_wf[True]
    assert gvpt2_on["workflow_dispatch"]["inputs"]["method"]["default"] == "r2SCAN-D4"
    assert set(gvpt2_on["workflow_dispatch"]["inputs"]["method"]["options"]) == {"r2SCAN-D4", "B3LYP-D3BJ"}
    assert gvpt2_on["workflow_dispatch"]["inputs"]["basis"]["default"] == "def2-TZVP"
    assert "STO-3G" not in gvpt2_on["workflow_dispatch"]["inputs"]["basis"]["options"]
    assert gvpt2_on["workflow_dispatch"]["inputs"]["step_size"]["default"] == "0.04"
    assert gvpt2_wf["jobs"]["gvpt2_shard"]["strategy"]["matrix"]["shard_id"] == list(range(12))
    assert gvpt2_wf["jobs"]["gvpt2_shard"]["timeout-minutes"] == 300
    assert gvpt2_wf["jobs"]["gvpt2_shard"]["env"]["OMP_NUM_THREADS"] == "4"

    rxn_wf = yaml.safe_load((wf_dir / "06_aimnet2_neb_pyscf_rxn_profile.yml").read_text(encoding="utf-8"))
    rxn_on = rxn_wf.get("on") or rxn_wf[True]
    assert rxn_on["workflow_dispatch"]["inputs"]["stage"]["default"] == "mlff"
    assert set(rxn_wf["jobs"].keys()) == {"mlff_saddle_gate", "dft_sp_matrix", "aggregate_and_seal"}
    assert rxn_wf["jobs"]["mlff_saddle_gate"]["env"]["OMP_NUM_THREADS"] == "4"
    assert rxn_wf["jobs"]["dft_sp_matrix"]["timeout-minutes"] == 240
    assert rxn_wf["jobs"]["dft_sp_matrix"]["env"]["OMP_NUM_THREADS"] == "4"
    rxn_text = (wf_dir / "06_aimnet2_neb_pyscf_rxn_profile.yml").read_text(encoding="utf-8")
    assert "DF-wB97X-D3" not in rxn_text
    assert "--xc wb97m_v" in rxn_text

    spcat_wf = yaml.safe_load((wf_dir / "07_spcat_8_18ghz_prediction.yml").read_text(encoding="utf-8"))
    spcat_in = (spcat_wf.get("on") or spcat_wf[True])["workflow_dispatch"]["inputs"]
    assert "delta_j_khz" in spcat_in and "delta_k_khz" in spcat_in
    assert "gvpt2_json" in spcat_in and "pyscf_json" in spcat_in
    spcat_text = (wf_dir / "07_spcat_8_18ghz_prediction.yml").read_text(encoding="utf-8")
    assert "100.0000" not in spcat_text
    assert "compute_asymmetric_top_partition_function" in spcat_text


def test_sysinfra_devcontainer_sentinel_wrappers_and_guide_sync() -> None:
    setup_sh = (REPO_ROOT / "scripts" / "setup_devcontainer.sh").read_text(encoding="utf-8")
    assert "PIP_NO_CACHE_DIR=1" in setup_sh
    assert "devcontainer-setup-sentinel.json" in setup_sh
    assert "cochem-spycfit" in setup_sh
    assert 'ln -sf "$torq_cli"' not in setup_sh
    assert "rm -rf /var/lib/apt/lists/*" in setup_sh

    dev_cfg = json.loads((REPO_ROOT / ".devcontainer" / "devcontainer.json").read_text(encoding="utf-8"))
    assert dev_cfg["containerEnv"]["OMP_NUM_THREADS"] == "4"
    assert dev_cfg["containerEnv"]["PIP_NO_CACHE_DIR"] == "1"
    assert "updateContentCommand" in dev_cfg

    guide = (REPO_ROOT / "student" / "CHEM312L_STEP_BY_STEP_GUIDE.md").read_text(encoding="utf-8")
    assert "GitHub Actions compute workflows are **deprecated**" not in guide
    assert "GitHub Codespaces, and `classroom50` are **deprecated**" not in guide
    assert "activate_cochem_wsl.sh" not in guide
    assert "CoChem_Workstation_Direct" not in guide
    assert "wB97M-V" in guide
    assert "timeout: 300 min/shard" in guide

    team_card = (REPO_ROOT / "targets" / "team_card.yaml").read_text(encoding="utf-8")
    assert "wB97X-D3" not in team_card
    assert 'method: "wB97M-V"' in team_card
    assert 'opt_method: "r2SCAN-D4"' in team_card

    student_readme = (REPO_ROOT / "student" / "README.md").read_text(encoding="utf-8")
    assert "wB97X-D3" not in student_readme
    assert "activate_cochem_wsl.sh" not in student_readme
    assert "CoChem_Workstation_Direct" not in student_readme
    assert "GitHub Actions compute workflows are **deprecated**" not in student_readme
    assert "wB97M-V" in student_readme

    chem490_guide = (REPO_ROOT / "student" / "CHEM490_STEP_BY_STEP_GUIDE.md").read_text(encoding="utf-8")
    assert "GitHub Codespaces, and GitHub Actions compute are **deprecated**" not in chem490_guide
    assert "activate_cochem_wsl.sh" not in chem490_guide
    assert "CoChem_Workstation_Direct" not in chem490_guide
    assert "<request.json>" not in chem490_guide
    assert "--request request.json" in chem490_guide
    assert "devcontainer-setup-sentinel.json" in chem490_guide

    root_readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "GitHub Codespaces**, and **GitHub Actions compute** are **deprecated / retired**" not in root_readme
    assert "activate_cochem_wsl.sh" not in root_readme
    assert "wB97M-V" in root_readme

    hosted_py = (REPO_ROOT / "scripts" / "hosted_dashboard.py").read_text(encoding="utf-8")
    assert "def _dashboard_already_ready(" in hosted_py
    assert "if _dashboard_already_ready(python, artifacts, args.port):" in hosted_py
    assert "hosted_dashboard.py start --ensure-setup </dev/null" in setup_sh

    rxn_wf_text = (REPO_ROOT / ".github" / "workflows" / "06_aimnet2_neb_pyscf_rxn_profile.yml").read_text(encoding="utf-8")
    assert 'st["dft"].get("method_label")' in rxn_wf_text

    dist = json.loads((REPO_ROOT / "scripts" / "module-distribution.json").read_text(encoding="utf-8"))
    kinetic_rev = dist["modules"]["kinetic"]["revision"]
    assert len(kinetic_rev) == 40 and all(ch in "0123456789abcdef" for ch in kinetic_rev)
    assert f"CoChem-KINETIC.git@{kinetic_rev}" in rxn_wf_text
    assert dist["modules"]["scribe"]["revision"] == "31c107196220f58cb016b8d0bf534bf1514e972d"
    assert dist["modules"]["oracle"]["revision"] == "efa0adda6657d6a5efccb59164c0f04ac53e38a5"
    assert dist["modules"]["oracle"]["distribution"] == "cochem-oracle"
    assert dist["modules"]["topos"]["revision"] == "eb025ef79354201a6129d4fda2e7d6e44e28451d"
    assert dist["modules"]["torq"]["revision"] == "7fea05b396a5e6fabdbde0bdec967c26c5f30f01"
    assert dist["modules"]["scan"]["revision"] == "5e76c08fbe974d3f8fabe002a70b5cbc810a53df"
    assert dist["modules"]["spyfy"]["revision"] == "e6848005205489d9fd7e74fbc53dc1e6a0738abe"
    assert dist["modules"]["cure"]["revision"] == "6ca7e45d6e669222f3048502b8ac995e2cbe5c7e"
    assert "CoChem-SCRIBE.git@31c107196220f58cb016b8d0bf534bf1514e972d" in setup_sh
    assert "CoChem-ORACLE.git@efa0adda6657d6a5efccb59164c0f04ac53e38a5" in setup_sh


def test_boltzmann_ensemble_excludes_verified_saddle_points() -> None:
    # Live Run 46220256386 ethanol B3LYP-D3BJ/def2-SVP conformers (2 true minima + 2 1-imag saddles)
    records = [
        {"conformer_index": 1, "dft_energy_hartree": -154.930916072311, "n_imaginary_modes": 0},
        {"conformer_index": 3, "dft_energy_hartree": -154.9304963283599, "n_imaginary_modes": 0},
        {"conformer_index": 2, "dft_energy_hartree": -154.928400000000, "n_imaginary_modes": 1},
        {"conformer_index": 4, "dft_energy_hartree": -154.92468349608208, "n_imaginary_modes": 1},
    ]
    out = conformers.compute_boltzmann_ensemble(records)
    assert out["minima_only_filtered"] is True
    assert out["eligible_count"] == 2
    assert out["verified_minima_count"] == 2
    assert out["unverified_count"] == 0
    assert out["excluded_saddle_count"] == 2
    by_idx = {r["conformer_index"]: r for r in out["conformers"]}
    assert by_idx[2]["excluded_from_boltzmann"] is True and by_idx[2]["boltzmann_weight_298K"] == 0.0 and by_idx[2]["boltzmann_weight_2K"] == 0.0
    assert by_idx[4]["excluded_from_boltzmann"] is True and by_idx[4]["boltzmann_weight_298K"] == 0.0 and by_idx[4]["boltzmann_weight_2K"] == 0.0
    assert np.isclose(by_idx[1]["boltzmann_weight_298K"] + by_idx[3]["boltzmann_weight_298K"], 1.0, atol=1e-12)
    assert np.isclose(by_idx[1]["boltzmann_weight_2K"], 1.0, atol=1e-12)
    assert by_idx[1]["boltzmann_weight_298K"] > 0.60 and by_idx[3]["boltzmann_weight_298K"] > 0.35

    # When frequencies=False (all n_imaginary_modes=None), minima_only_filtered must be False honestly
    unverified_records = [
        {"conformer_index": 1, "dft_energy_hartree": -154.9309, "n_imaginary_modes": None},
        {"conformer_index": 2, "dft_energy_hartree": -154.9305, "n_imaginary_modes": None},
    ]
    out_unv = conformers.compute_boltzmann_ensemble(unverified_records)
    assert out_unv["minima_only_filtered"] is False
    assert out_unv["unverified_count"] == 2
    assert out_unv["eligible_count"] == 2

    # 3-tier winner selection: verified minimum (0) strictly outranks lower-energy unverified (None) and saddle (>0)
    mixed = [
        (0, Path("c1"), {"energy_hartree": -154.9350, "n_imaginary_modes": None}),
        (1, Path("c2"), {"energy_hartree": -154.9360, "n_imaginary_modes": 1}),
        (2, Path("c3"), {"energy_hartree": -154.9309, "n_imaginary_modes": 0}),
    ]
    best_idx, _, best_s = conformers.select_winner_conformer(mixed, require_verified_minimum=True)
    assert best_idx == 2 and best_s["n_imaginary_modes"] == 0

    # Fail closed when frequencies=True (require_verified_minimum=True) and zero verified minima exist
    only_saddles_and_none = [
        (0, Path("c1"), {"energy_hartree": -154.9350, "n_imaginary_modes": None}),
        (1, Path("c2"), {"energy_hartree": -154.9360, "n_imaginary_modes": 1}),
    ]
    with pytest.raises(RuntimeError, match="Zero verified true minima"):
        conformers.select_winner_conformer(only_saddles_and_none, require_verified_minimum=True)
    # Without require_verified_minimum, Tier 2 (None) beats Tier 3 (saddle)
    t2_idx, _, _ = conformers.select_winner_conformer(only_saddles_and_none, require_verified_minimum=False)
    assert t2_idx == 0


def test_displace_along_mode_and_devcontainer_isolated_module_wrappers() -> None:
    """Verify saddle-escape normal-mode displacement scaling and -I isolated TORQ/TOPOS wrappers."""
    coords = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]])
    mode = np.array([[0.0, 0.0, 0.0], [0.0, 0.0, 0.2], [0.0, 0.0, -0.4]])
    plus = conformers.displace_along_mode(coords, mode, max_step_ang=0.10, sign=1.0)
    minus = conformers.displace_along_mode(coords, mode, max_step_ang=0.10, sign=-1.0)
    assert np.isclose(np.max(np.linalg.norm(plus - coords, axis=1)), 0.10, atol=1e-12)
    assert np.isclose(np.max(np.linalg.norm(minus - coords, axis=1)), 0.10, atol=1e-12)
    assert np.allclose(plus - coords, -(minus - coords), atol=1e-12)
    with pytest.raises(ValueError, match="zero or non-finite"):
        conformers.displace_along_mode(coords, np.zeros_like(coords), max_step_ang=0.10)

    setup_sh = (REPO_ROOT / "scripts" / "setup_devcontainer.sh").read_text(encoding="utf-8")
    assert 'exec "$topos_py" -I -B -c ' in setup_sh
    assert 'exec "$torq_py" -I -B -c ' in setup_sh

