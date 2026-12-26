"""Zero-mock end-to-end verification suite for CoChem-BASE v1.3.1 audit fixes.

Covers:
  - P0-2: TEAM_04 / TEAM_06 CO2 + EMC TargetCard guardrails, partner_aliases, and EMC secondary monomer
  - P0-3: Workflow 05 deuterated masses_json input + real analytic Cartesian Hessian mass-shift physics
  - P0-1 / P0-2: --missing-seat Ruling 3b delinquency manifests, native YAML parity logs,
    W01_Onboarding / W15_Closure week tokens, ampoule_manifest.py chain-of-custody gate,
    and Ruling 3b schedule timeline text
  - P1-3: student_conformers.yml default basis def2-TZVP (def2-SVP retained)
"""
from __future__ import annotations

import hashlib
import json
import math
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
STUDENT_DIR = REPO_ROOT / "student"
for _path in (SCRIPTS_DIR, STUDENT_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import ampoule_manifest  # noqa: E402
import gvpt2_shard_runner  # noqa: E402
import handoff  # noqa: E402
import lead_preflight_signoff  # noqa: E402

PROTON_H_AMU = 1.00782503223
CARBON_12_AMU = 12.0
OXYGEN_16_AMU = 15.99491461957
DEUTERIUM_AMU = gvpt2_shard_runner.DEUTERIUM_MASS_AMU

FILLED_AI_LOG = (
    "# AI Usage Log\n"
    "TEAM_04: Zero unauthorized generative AI used for raw data.\n"
    "Contact: 12345+seatl@users.noreply.github.com\n"
)

FOUR_FORKS: dict[str, str] = {
    "L": "seatl-org/CoChem-BASE",
    "A": "seata-org/CoChem-BASE",
    "B": "seatb-org/CoChem-BASE",
    "C": "seatc-org/CoChem-BASE",
}

FORK_COMMITS_ALL4: dict[str, str] = {
    "PILLAR-5-COMPUTATIONAL": f"{FOUR_FORKS['L']}@{'1' * 40}",
    "PILLAR-4-LITERATURE": f"{FOUR_FORKS['A']}@{'2' * 40}",
    "PILLAR-6-WRITING": f"{FOUR_FORKS['B']}@{'3' * 40}",
    "PILLAR-8-PROVENANCE-ARCHIVAL": f"{FOUR_FORKS['C']}@{'4' * 40}",
}

FORK_COMMITS_MISSING_C: dict[str, str] = {
    "PILLAR-5-COMPUTATIONAL": f"{FOUR_FORKS['L']}@{'1' * 40}",
    "PILLAR-4-LITERATURE": f"{FOUR_FORKS['A']}@{'2' * 40}",
    "PILLAR-6-WRITING": f"{FOUR_FORKS['B']}@{'3' * 40}",
}


def _build_xyz(symbols: list[str], coords: np.ndarray, comment: str) -> str:
    lines = [str(len(symbols)), comment]
    for sym, (x, y, z) in zip(symbols, coords):
        lines.append(f"{sym:<2s} {x:14.8f} {y:14.8f} {z:14.8f}")
    return "\n".join(lines) + "\n"


def _make_nonoverlapping_xyz(element_counts: dict[str, int], comment: str) -> str:
    symbols: list[str] = []
    for elem in sorted(element_counts):
        symbols.extend([elem] * int(element_counts[elem]))
    rows: list[list[float]] = []
    for idx in range(len(symbols)):
        rows.append([1.5 * idx, 0.35 * (idx % 3), 0.25 * ((idx // 3) % 2)])
    return _build_xyz(symbols, np.asarray(rows, dtype=np.float64), comment)


def _seal_test_bundle(
    tmp_path: Path,
    *,
    name: str,
    xyz_text: str,
    workflow_type: str = "conformer",
    charge: int = 0,
    multiplicity: int = 1,
    repository: str = "ansacs/CoChem-BASE",
    extra_files: dict[str, str | bytes] | None = None,
    metadata: dict[str, Any] | None = None,
) -> Path:
    src_dir = tmp_path / f"src_{name}"
    src_dir.mkdir(parents=True, exist_ok=True)
    (src_dir / "input.xyz").write_text(xyz_text, encoding="utf-8", newline="\n")
    (src_dir / "refined.xyz").write_text(xyz_text, encoding="utf-8", newline="\n")
    (src_dir / "handoff_manifest.json").write_text(
        json.dumps({"workflow_type": workflow_type, "metadata": dict(metadata or {})}) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (src_dir / "AI_Usage_Log.md").write_text(FILLED_AI_LOG, encoding="utf-8", newline="\n")
    for rel, content in (extra_files or {}).items():
        dest = src_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            dest.write_bytes(content)
        else:
            dest.write_text(content, encoding="utf-8", newline="\n")

    manifest = {
        "workflow_type": workflow_type,
        "input_name": f"{name}.xyz",
        "charge": charge,
        "multiplicity": multiplicity,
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
        "commit": "1" * 40,
        "run_id": "9310",
        "attempt": "1",
        "metadata": dict(metadata or {}),
    }
    zip_path, _, _, _ = handoff.seal(src_dir, tmp_path / f"sealed_{name}", manifest)
    return zip_path


def _write_isotope_masses_json(
    path: Path,
    *,
    symbols: list[str],
    masses_amu: list[float],
    deuterium_count: int,
    hill_formula: str,
    isotopic_hill_formula: str,
) -> Path:
    doc = {
        "schema": "cochem.isotope-masses/1",
        "xyz_file": "input.xyz",
        "smiles": "O=C1OCCO1",
        "hill_formula": hill_formula,
        "isotopic_hill_formula": isotopic_hill_formula,
        "deuterium_count": deuterium_count,
        "symbols": symbols,
        "isotope_numbers": [2 if abs(m - DEUTERIUM_AMU) < 0.01 else 0 for m in masses_amu],
        "masses_amu": masses_amu,
        "masses_amu_sha256": gvpt2_shard_runner.compute_masses_sha256(masses_amu),
    }
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8", newline="\n")
    return path


def _build_spring_network_hessian(coords: np.ndarray, bonds: list[tuple[int, int, float]]) -> np.ndarray:
    """Build exact analytic Cartesian Hessian K = sum k_ij * (u u^T) x [[1,-1],[-1,1]] (eV/A^2-like)."""
    n_at = coords.shape[0]
    hess = np.zeros((3 * n_at, 3 * n_at), dtype=np.float64)
    for i, j, k_ij in bonds:
        vec = coords[j] - coords[i]
        norm = float(np.linalg.norm(vec))
        assert norm > 1e-9
        u = vec / norm
        block = k_ij * np.outer(u, u)
        si = slice(3 * i, 3 * i + 3)
        sj = slice(3 * j, 3 * j + 3)
        hess[si, si] += block
        hess[sj, sj] += block
        hess[si, sj] -= block
        hess[sj, si] -= block
    return hess


def _mass_weighted_frequencies_cm1(hess_cart: np.ndarray, masses_amu: list[float]) -> tuple[np.ndarray, np.ndarray]:
    """Diagonalize M^{-1/2} K M^{-1/2}; return sorted positive eigenvalues' sqrt frequencies and L_mw."""
    # Scale factor converting k [mdyn/A] / m [amu] -> (cm^-1)^2
    scale_mdyn_a_amu_to_cm1_sq = (1302.7905) ** 2
    inv_sqrt_m = np.repeat(1.0 / np.sqrt(np.asarray(masses_amu, dtype=np.float64)), 3)
    h_mw = hess_cart * inv_sqrt_m[:, None] * inv_sqrt_m[None, :]
    evals, evecs = np.linalg.eigh(h_mw)
    pos_mask = evals > 1e-7
    freqs = np.sqrt(evals[pos_mask] * scale_mdyn_a_amu_to_cm1_sq)
    return freqs, evecs[:, pos_mask].T


def _sign_and_read_handoff_meta(zip_path: Path) -> tuple[dict[str, Any], set[str]]:
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
        hj = json.loads(zf.read("handoff.json").decode("utf-8"))
    return hj["metadata"], names


# ---------------------------------------------------------------------------
# P0-2: TEAM_04 / TEAM_06 CO2 + EMC TargetCards & lead_preflight_signoff
# ---------------------------------------------------------------------------


def test_p0_2_target_cards_co2_emc_and_signoff_end_to_end(tmp_path: Path) -> None:
    t4_path = REPO_ROOT / "targets" / "TEAM_04_TargetCard.json"
    t6_path = REPO_ROOT / "targets" / "TEAM_06_TargetCard.json"
    t4 = json.loads(t4_path.read_text(encoding="utf-8"))
    t6 = json.loads(t6_path.read_text(encoding="utf-8"))

    t4_by_id = {g["partner_id"]: g for g in t4["vdw_1to1_complex_guardrails"]}
    assert "CO2" in t4_by_id
    assert t4_by_id["CO2"]["complex_label"] == "EC...CO2"
    assert t4_by_id["CO2"]["complex_hill_formula"] == "C4H4O5"
    assert t4_by_id["CO2"]["complex_n_atoms_total"] == 13
    assert t4_by_id["CO2"]["complex_element_counts"] == {"C": 4, "H": 4, "O": 5}
    assert t4_by_id["CO2"]["monomer_a_atoms"] == 10

    t6_by_id = {g["partner_id"]: g for g in t6["vdw_1to1_complex_guardrails"]}
    assert "EMC_monomer" not in t6_by_id
    assert t6_by_id["CO2"]["complex_label"] == "d4-EC...CO2"
    assert t6_by_id["CO2"]["complex_hill_formula"] == "C4H4O5"
    assert t6_by_id["CO2"]["isotopic_hill_formula"] == "C4D4O5"
    assert t6_by_id["CO2"]["complex_n_atoms_total"] == 13
    assert t6_by_id["CO2"]["deuterium_count"] == 4
    assert t6_by_id["CO2"]["monomer_a_atoms"] == 10

    assert t6_by_id["EMC_H2O"]["complex_hill_formula"] == "C4H10O4"
    assert t6_by_id["EMC_H2O"]["complex_n_atoms_total"] == 18
    assert t6_by_id["EMC_H2O"]["monomer_a_atoms"] == 15
    assert t6_by_id["EMC_H2O"]["partner_aliases"] == ["H2O", "EMC...H2O"]

    assert t6_by_id["EMC_CO2"]["complex_hill_formula"] == "C5H8O5"
    assert t6_by_id["EMC_CO2"]["complex_n_atoms_total"] == 18
    assert t6_by_id["EMC_CO2"]["monomer_a_atoms"] == 15
    assert t6_by_id["EMC_CO2"]["partner_aliases"] == ["CO2", "EMC...CO2"]

    assert t6_by_id["EC_EMC_heterodimer"]["complex_n_atoms_total"] == 25
    assert t6_by_id["EC_EMC_heterodimer"]["complex_hill_formula"] == "C7H12O6"
    assert t6_by_id["EC_EMC_heterodimer"]["isotopic_hill_formula"] == "C7H8D4O6"
    assert t6_by_id["EC_EMC_heterodimer"]["deuterium_count"] == 4

    commits_two = {
        "PILLAR-5-COMPUTATIONAL": "a" * 40,
        "PILLAR-8-PROVENANCE-ARCHIVAL": "b" * 40,
    }

    # 1. TEAM_04 EC...CO2
    z_t4_co2 = _seal_test_bundle(
        tmp_path,
        name="t4_co2",
        xyz_text=_make_nonoverlapping_xyz({"C": 4, "H": 4, "O": 5}, "EC...CO2"),
        workflow_type="nci_dimer",
    )
    signed_t4, _, _ = lead_preflight_signoff.signoff_weekly_bundle(
        team_id="TEAM_04",
        week_id="W11",
        target_card_path=t4_path,
        bundle_zip_path=z_t4_co2,
        pillar_commits=commits_two,
        partner_id="CO2",
        out_dir=tmp_path / "out_t4_co2",
    )
    meta, _ = _sign_and_read_handoff_meta(signed_t4)
    assert meta["partner_id"] == "CO2"
    assert meta["seat_l_signoff"] is True

    # 2. TEAM_06 d4-EC...CO2
    z_t6_co2 = _seal_test_bundle(
        tmp_path,
        name="t6_d4ec_co2",
        xyz_text=_make_nonoverlapping_xyz({"C": 4, "H": 4, "O": 5}, "d4-EC...CO2"),
        workflow_type="nci_dimer",
    )
    signed_t6_co2, _, _ = lead_preflight_signoff.signoff_weekly_bundle(
        team_id="TEAM_06",
        week_id="W11",
        target_card_path=t6_path,
        bundle_zip_path=z_t6_co2,
        pillar_commits=commits_two,
        partner_id="CO2",
        out_dir=tmp_path / "out_t6_co2",
    )
    meta, _ = _sign_and_read_handoff_meta(signed_t6_co2)
    assert meta["partner_id"] == "CO2"

    # 3. TEAM_06 EMC...H2O with explicit partner_id="EMC_H2O" AND alias partner_id="H2O"
    z_t6_emc_h2o = _seal_test_bundle(
        tmp_path,
        name="t6_emc_h2o",
        xyz_text=_make_nonoverlapping_xyz({"C": 4, "H": 10, "O": 4}, "EMC...H2O"),
        workflow_type="nci_dimer",
    )
    for req_pid, tag in (("EMC_H2O", "exact"), ("H2O", "alias")):
        signed_h2o, _, _ = lead_preflight_signoff.signoff_weekly_bundle(
            team_id="TEAM_06",
            week_id="W11",
            target_card_path=t6_path,
            bundle_zip_path=z_t6_emc_h2o,
            pillar_commits=commits_two,
            partner_id=req_pid,
            out_dir=tmp_path / f"out_t6_emc_h2o_{tag}",
        )
        meta, _ = _sign_and_read_handoff_meta(signed_h2o)
        assert meta["partner_id"] == "EMC_H2O"

    # 4. TEAM_06 EMC...CO2 with alias partner_id="CO2"
    z_t6_emc_co2 = _seal_test_bundle(
        tmp_path,
        name="t6_emc_co2",
        xyz_text=_make_nonoverlapping_xyz({"C": 5, "H": 8, "O": 5}, "EMC...CO2"),
        workflow_type="nci_dimer",
    )
    signed_emc_co2, _, _ = lead_preflight_signoff.signoff_weekly_bundle(
        team_id="TEAM_06",
        week_id="W11",
        target_card_path=t6_path,
        bundle_zip_path=z_t6_emc_co2,
        pillar_commits=commits_two,
        partner_id="CO2",
        out_dir=tmp_path / "out_t6_emc_co2",
    )
    meta, _ = _sign_and_read_handoff_meta(signed_emc_co2)
    assert meta["partner_id"] == "EMC_CO2"

    # 5. TEAM_06 EMC secondary monomer (real 15-atom starter XYZ: C4H8O3)
    emc_xyz = (REPO_ROOT / "examples" / "student_inputs" / "chem312_team6_ethyl_methyl_carbonate.xyz").read_text(
        encoding="utf-8"
    )
    z_t6_emc_mono = _seal_test_bundle(
        tmp_path,
        name="t6_emc_mono",
        xyz_text=emc_xyz,
        workflow_type="conformer",
    )
    signed_emc_mono, _, _ = lead_preflight_signoff.signoff_weekly_bundle(
        team_id="TEAM_06",
        week_id="W03",
        target_card_path=t6_path,
        bundle_zip_path=z_t6_emc_mono,
        pillar_commits=commits_two,
        out_dir=tmp_path / "out_t6_emc_mono",
    )
    meta, _ = _sign_and_read_handoff_meta(signed_emc_mono)
    assert meta["seat_l_signoff"] is True

    # Negative: wrong stoichiometry raises TARGET_CARD_MISMATCH
    z_bad_stoich = _seal_test_bundle(
        tmp_path,
        name="t4_bad_stoich",
        xyz_text=_make_nonoverlapping_xyz({"C": 4, "H": 6, "O": 5}, "wrong_stoich"),
        workflow_type="nci_dimer",
    )
    with pytest.raises(ValueError, match="TARGET_CARD_MISMATCH"):
        lead_preflight_signoff.signoff_weekly_bundle(
            team_id="TEAM_04",
            week_id="W11",
            target_card_path=t4_path,
            bundle_zip_path=z_bad_stoich,
            pillar_commits=commits_two,
            partner_id="CO2",
            out_dir=tmp_path / "out_bad_stoich",
        )

    # Negative: bogus partner raises UNKNOWN_VDW_PARTNER_ID
    with pytest.raises(ValueError, match="UNKNOWN_VDW_PARTNER_ID"):
        lead_preflight_signoff.signoff_weekly_bundle(
            team_id="TEAM_06",
            week_id="W11",
            target_card_path=t6_path,
            bundle_zip_path=z_t6_emc_co2,
            pillar_commits=commits_two,
            partner_id="N2O_BOGUS",
            out_dir=tmp_path / "out_bad_partner",
        )


# ---------------------------------------------------------------------------
# P0-3: Workflow 05 deuterated masses_json + real physics mass-shift test
# ---------------------------------------------------------------------------


def test_p0_3_workflow_05_masses_json_wiring() -> None:
    wf_path = REPO_ROOT / ".github" / "workflows" / "05_gvpt2_6shard_anharmonic.yml"
    raw = wf_path.read_text(encoding="utf-8")
    wf = yaml.safe_load(raw)
    on_block = wf.get("on") if "on" in wf else wf.get(True)
    masses_input = on_block["workflow_dispatch"]["inputs"]["masses_json"]
    assert masses_input["required"] is False
    assert masses_input["default"] == ""
    assert masses_input["type"] == "string"

    jobs = wf["jobs"]
    assert jobs["plan_eq_hessian"]["env"]["MASSES_JSON"] == "${{ inputs.masses_json }}"
    assert jobs["aggregate_and_seal"]["env"]["MASSES_JSON"] == "${{ inputs.masses_json }}"
    assert "isotope_avg=False" in raw
    assert "thermo.harmonic_analysis(mol_eq, h_raw, mass=masses_mono)" in raw


def test_p0_3_real_physics_isotope_frequency_and_rotational_shifts(tmp_path: Path) -> None:
    # 1. Exact analytic 2-atom O-H vs O-D harmonic oscillator reduced-mass ratio
    oh_symbols = ["O", "H"]
    oh_coords = np.array([[0.0, 0.0, 0.0], [0.96, 0.0, 0.0]], dtype=np.float64)
    k_oh_mdyn_a = 7.80
    hess_oh = _build_spring_network_hessian(oh_coords, [(0, 1, k_oh_mdyn_a)])

    oh_protio_json = _write_isotope_masses_json(
        tmp_path / "oh_protio_isotopes.json",
        symbols=oh_symbols,
        masses_amu=[OXYGEN_16_AMU, PROTON_H_AMU],
        deuterium_count=0,
        hill_formula="HO",
        isotopic_hill_formula="HO",
    )
    oh_deut_json = _write_isotope_masses_json(
        tmp_path / "oh_deut_isotopes.json",
        symbols=oh_symbols,
        masses_amu=[OXYGEN_16_AMU, DEUTERIUM_AMU],
        deuterium_count=1,
        hill_formula="HO",
        isotopic_hill_formula="DO",
    )
    m_oh = gvpt2_shard_runner.load_masses_amu_from_json(oh_protio_json)
    m_od = gvpt2_shard_runner.load_masses_amu_from_json(oh_deut_json)
    f_oh, _ = _mass_weighted_frequencies_cm1(hess_oh, m_oh)
    f_od, _ = _mass_weighted_frequencies_cm1(hess_oh, m_od)
    assert f_oh.size == 1 and f_od.size == 1

    mu_oh = (OXYGEN_16_AMU * PROTON_H_AMU) / (OXYGEN_16_AMU + PROTON_H_AMU)
    mu_od = (OXYGEN_16_AMU * DEUTERIUM_AMU) / (OXYGEN_16_AMU + DEUTERIUM_AMU)
    expected_ratio = math.sqrt(mu_od / mu_oh)
    actual_ratio = float(f_oh[0] / f_od[0])
    assert math.isclose(actual_ratio, expected_ratio, rel_tol=1e-9, abs_tol=1e-12)
    assert f_od[0] < f_oh[0]

    # 2. Real 10-atom nonlinear EC vs d4-EC mass-weighted frequencies + rovibrational shift + plan stamping
    ec_xyz_path = REPO_ROOT / "examples" / "student_inputs" / "chem312_team4_ethylene_carbonate.xyz"
    ec_symbols, ec_coords, _ = gvpt2_shard_runner.parse_xyz_single(ec_xyz_path)
    assert len(ec_symbols) == 10
    h_indices = [idx for idx, sym in enumerate(ec_symbols) if sym == "H"]
    assert len(h_indices) == 4

    element_mass = {"C": CARBON_12_AMU, "H": PROTON_H_AMU, "O": OXYGEN_16_AMU}
    ec_protio_masses = [element_mass[s] for s in ec_symbols]
    ec_d4_masses = [DEUTERIUM_AMU if s == "H" else element_mass[s] for s in ec_symbols]

    ec_protio_json = _write_isotope_masses_json(
        tmp_path / "ec_protio_isotopes.json",
        symbols=ec_symbols,
        masses_amu=ec_protio_masses,
        deuterium_count=0,
        hill_formula="C3H4O3",
        isotopic_hill_formula="C3H4O3",
    )
    ec_d4_json = _write_isotope_masses_json(
        tmp_path / "ec_d4_isotopes.json",
        symbols=ec_symbols,
        masses_amu=ec_d4_masses,
        deuterium_count=4,
        hill_formula="C3H4O3",
        isotopic_hill_formula="C3D4O3",
    )

    # Ring + C-H + C=O stretching bond network from real EC coordinates
    ec_bonds: list[tuple[int, int, float]] = [
        (0, 1, 12.0),  # C=O
        (1, 2, 5.5),
        (2, 3, 4.5),
        (3, 4, 4.2),
        (4, 5, 4.5),
        (5, 1, 5.5),
        (3, 6, 4.9),  # C-H
        (3, 7, 4.9),
        (4, 8, 4.9),
        (4, 9, 4.9),
    ]
    hess_ec = _build_spring_network_hessian(ec_coords, ec_bonds)
    freqs_ec, evecs_ec = _mass_weighted_frequencies_cm1(hess_ec, ec_protio_masses)
    freqs_d4, evecs_d4 = _mass_weighted_frequencies_cm1(hess_ec, ec_d4_masses)
    assert freqs_ec.size == len(ec_bonds) and freqs_d4.size == len(ec_bonds)
    # C-H stretches (top 4 modes) shift down strongly upon H -> D substitution
    assert float(np.max(freqs_d4)) < float(np.max(freqs_ec)) * 0.80

    def _to_dx_bohr(freqs_cm1: np.ndarray, l_mw: np.ndarray, masses_amu: list[float]) -> np.ndarray:
        sqrt_m_me = np.repeat(np.sqrt(np.asarray(masses_amu) * gvpt2_shard_runner.AMU_TO_ELECTRON_MASS), 3)
        omega_au = freqs_cm1 / gvpt2_shard_runner.HARTREE_TO_CM1
        return (l_mw / sqrt_m_me[None, :]) / np.sqrt(omega_au)[:, None]

    n_modes = int(freqs_ec.size)
    zero_phi3 = np.zeros((n_modes, n_modes, n_modes), dtype=np.float64)
    rovib_ec = gvpt2_shard_runner.compute_rovibrational_constants(
        ec_symbols,
        ec_coords,
        freqs_ec.tolist(),
        _to_dx_bohr(freqs_ec, evecs_ec, ec_protio_masses),
        zero_phi3,
        masses_amu=ec_protio_masses,
    )
    rovib_d4 = gvpt2_shard_runner.compute_rovibrational_constants(
        ec_symbols,
        ec_coords,
        freqs_d4.tolist(),
        _to_dx_bohr(freqs_d4, evecs_d4, ec_d4_masses),
        zero_phi3,
        masses_amu=ec_d4_masses,
    )
    for axis in ("A", "B", "C"):
        assert rovib_d4["B_e_mhz"][axis] < rovib_ec["B_e_mhz"][axis]
        assert rovib_d4["B_0_mhz"][axis] < rovib_ec["B_0_mhz"][axis]

    # Build GVPT2 plan with real d4-EC masses_json and verify provenance stamping
    plan = gvpt2_shard_runner.build_gvpt2_plan(
        xyz_path=ec_xyz_path,
        output_dir=tmp_path / "gvpt2_d4_plan",
        n_shards=12,
        step_size=0.04,
        masses_json=ec_d4_json,
        deuterium_count=4,
        isotopologue_mode=True,
        write_xyz_files=False,
    )
    assert plan["deuterium_count"] == 4
    assert plan["isotopologue_mode"] is True
    assert plan["masses_amu_sha256"] == gvpt2_shard_runner.compute_masses_sha256(ec_d4_masses)
    assert plan["masses_amu"] == pytest.approx(ec_d4_masses, rel=0.0, abs=1e-9)

    # Negative: protio masses fail closed with DEUTERIUM_MASS_MISMATCH
    with pytest.raises(ValueError, match="DEUTERIUM_MASS_MISMATCH"):
        gvpt2_shard_runner.build_gvpt2_plan(
            xyz_path=ec_xyz_path,
            output_dir=tmp_path / "gvpt2_bad_protio",
            n_shards=12,
            step_size=0.04,
            masses_json=ec_protio_json,
            deuterium_count=4,
            isotopologue_mode=True,
            write_xyz_files=False,
        )

    # Negative: missing masses fail closed with EXPLICIT_ISOTOPE_MASSES_REQUIRED
    with pytest.raises(ValueError, match="EXPLICIT_ISOTOPE_MASSES_REQUIRED"):
        gvpt2_shard_runner.build_gvpt2_plan(
            xyz_path=ec_xyz_path,
            output_dir=tmp_path / "gvpt2_missing_masses",
            n_shards=12,
            step_size=0.04,
            deuterium_count=4,
            isotopologue_mode=True,
            write_xyz_files=False,
        )

    d_xyz_path = tmp_path / "ec_with_D_symbols.xyz"
    d_symbols = ["D" if s == "H" else s for s in ec_symbols]
    d_xyz_path.write_text(_build_xyz(d_symbols, ec_coords, "d4-EC explicit D"), encoding="utf-8", newline="\n")
    with pytest.raises(ValueError, match="EXPLICIT_ISOTOPE_MASSES_REQUIRED"):
        gvpt2_shard_runner.build_gvpt2_plan(
            xyz_path=d_xyz_path,
            output_dir=tmp_path / "gvpt2_d_symbol_missing",
            n_shards=12,
            step_size=0.04,
            write_xyz_files=False,
        )


# ---------------------------------------------------------------------------
# P0-1 / P0-2: --missing-seat, parity YAML, week tokens, ampoule_manifest, 3b
# ---------------------------------------------------------------------------


def test_p0_1_missing_seat_ruling_3b_cli_and_anti_spoof_negatives(tmp_path: Path) -> None:
    t4_path = REPO_ROOT / "targets" / "TEAM_04_TargetCard.json"
    ec_xyz = (REPO_ROOT / "examples" / "student_inputs" / "chem312_team4_ethylene_carbonate.xyz").read_text(
        encoding="utf-8"
    )
    z_in = _seal_test_bundle(
        tmp_path,
        name="t4_missing_seat",
        xyz_text=ec_xyz,
        repository=FOUR_FORKS["L"],
    )
    out_dir = tmp_path / "out_missing_c"
    forks_csv = ",".join(f"{k}={v}" for k, v in FOUR_FORKS.items())

    cmd = [
        sys.executable,
        str(SCRIPTS_DIR / "lead_preflight_signoff.py"),
        "--team-id",
        "TEAM_04",
        "--week-id",
        "W07",
        "--target-card",
        str(t4_path),
        "--bundle-zip",
        str(z_in),
        "--team-forks",
        forks_csv,
        "--missing-seat",
        "SEAT_C",
        "--output-dir",
        str(out_dir),
    ]
    for p_name, p_val in FORK_COMMITS_MISSING_C.items():
        cmd.extend(["--pillar-commit", f"{p_name}={p_val}"])

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"CLI failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    cli_json = json.loads(proc.stdout)

    signed_zip = Path(cli_json["signed_zip"])
    delinq_file = out_dir / "TEAM_04_W07_delinquency_manifest.json"
    assert delinq_file.is_file()
    assert Path(cli_json["delinquency_manifest"]) == delinq_file

    meta, names = _sign_and_read_handoff_meta(signed_zip)
    assert "SEAT_DELINQUENCY_MANIFEST.json" in names
    assert "seat_l_exemption" not in meta
    assert meta["missing_seats"] == ["SEAT_C"]

    with zipfile.ZipFile(signed_zip, "r") as zf:
        inner_delinq = json.loads(zf.read("SEAT_DELINQUENCY_MANIFEST.json").decode("utf-8"))
    outer_delinq = json.loads(delinq_file.read_text(encoding="utf-8"))
    assert inner_delinq == outer_delinq
    assert outer_delinq["schema"] == "cochem.seat-delinquency-manifest/1"
    assert outer_delinq["policy_ruling"] == "3b_non_punitive_compliant_team_protection"
    assert outer_delinq["staging_deadline_ct"] == "Friday 17:00 CT"
    assert outer_delinq["reminder_checkpoint_ct"] == "Friday 20:00 CT"
    assert outer_delinq["checked_promotion_deadline_ct"] == "Saturday 23:59 CT"
    assert outer_delinq["compliant_team_penalty_waived"] is True
    assert outer_delinq["missing_seats"] == ["SEAT_C"]
    assert outer_delinq["compliant_active_seats"] == ["SEAT_A", "SEAT_B", "SEAT_L"]
    assert outer_delinq["signed_off_by_seat"] == "SEAT_L"

    # Negative: self-marking SEAT_L rejected
    with pytest.raises(ValueError, match="INVALID_MISSING_SEAT_SELF_L"):
        lead_preflight_signoff.signoff_weekly_bundle(
            team_id="TEAM_04",
            week_id="W07",
            target_card_path=t4_path,
            bundle_zip_path=z_in,
            pillar_commits=FORK_COMMITS_MISSING_C,
            team_forks=FOUR_FORKS,
            missing_seats=["SEAT_L"],
            out_dir=tmp_path / "out_self_l",
        )

    # Negative: too few active seats (< 2) rejected
    with pytest.raises(ValueError, match="TOO_FEW_ACTIVE_SEATS"):
        lead_preflight_signoff.signoff_weekly_bundle(
            team_id="TEAM_04",
            week_id="W07",
            target_card_path=t4_path,
            bundle_zip_path=z_in,
            pillar_commits={"PILLAR-5-COMPUTATIONAL": FORK_COMMITS_ALL4["PILLAR-5-COMPUTATIONAL"]},
            team_forks=FOUR_FORKS,
            missing_seats=["SEAT_A", "SEAT_B", "SEAT_C"],
            out_dir=tmp_path / "out_too_few",
        )

    # Negative: commit from declared missing seat's fork rejected
    with pytest.raises(ValueError, match="CONFLICTING_MISSING_SEAT_HAS_COMMIT"):
        lead_preflight_signoff.signoff_weekly_bundle(
            team_id="TEAM_04",
            week_id="W07",
            target_card_path=t4_path,
            bundle_zip_path=z_in,
            pillar_commits=FORK_COMMITS_ALL4,
            team_forks=FOUR_FORKS,
            missing_seats=["SEAT_C"],
            out_dir=tmp_path / "out_conflict_c",
        )

    # Negative: MISSING_SEAT_L_FORK_COMMIT remains enforced even with --missing-seat SEAT_C
    with pytest.raises(ValueError, match="MISSING_SEAT_L_FORK_COMMIT"):
        lead_preflight_signoff.signoff_weekly_bundle(
            team_id="TEAM_04",
            week_id="W07",
            target_card_path=t4_path,
            bundle_zip_path=z_in,
            pillar_commits={
                "PILLAR-4-LITERATURE": FORK_COMMITS_ALL4["PILLAR-4-LITERATURE"],
                "PILLAR-6-WRITING": FORK_COMMITS_ALL4["PILLAR-6-WRITING"],
            },
            team_forks=FOUR_FORKS,
            missing_seats=["SEAT_C"],
            out_dir=tmp_path / "out_missing_l_commit",
        )


def test_p0_1_parity_log_yaml_frontmatter_and_legacy_fallback(tmp_path: Path) -> None:
    # 1. Native YAML front-matter with inline list (NO parity_case.json)
    p_inline = tmp_path / "parity_inline"
    p_inline.mkdir()
    (p_inline / "W07_Seat_Redistribution_Parity_Log.md").write_text(
        "---\n"
        "team_id: TEAM_04\n"
        "block_id: B3_W06_W07\n"
        "week_id: W07\n"
        "excused_absent_seat: SEAT_A\n"
        "instructor_and_lead_notified_in_advance: true\n"
        "redistribution_case_applied: Case_1A\n"
        "parity_commit_path: results/seat_A/parity/W07_for_seat_C/\n"
        "confirming_seats: [SEAT_L, SEAT_A, SEAT_B, SEAT_C]\n"
        "---\n"
        "Approved Tuesday bench absence parity record.\n",
        encoding="utf-8",
        newline="\n",
    )
    res_inline = lead_preflight_signoff.validate_absent_seat_parity_paths(p_inline)
    assert res_inline["parity_log_present"] is True
    assert len(res_inline["parity_cases"]) == 1
    assert res_inline["parity_cases"][0]["source_type"] == "yaml_frontmatter"
    assert res_inline["parity_cases"][0]["confirming_seats"] == ["SEAT_L", "SEAT_A", "SEAT_B", "SEAT_C"]

    # 2. Native YAML front-matter with block list (NO parity_case.json)
    p_block = tmp_path / "parity_block"
    p_block.mkdir()
    (p_block / "W07_Seat_Redistribution_Parity_Log.md").write_text(
        "---\n"
        "team_id: TEAM_04\n"
        "block_id: B3_W06_W07\n"
        "week_id: W07\n"
        "excused_absent_seat: SEAT_B\n"
        "instructor_and_lead_notified_in_advance: true\n"
        "redistribution_case_applied: Case_1B\n"
        "parity_commit_path: results/seat_B/parity/W07_for_seat_A/\n"
        "confirming_seats:\n"
        "  - SEAT_L\n"
        "  - SEAT_B\n"
        "---\n"
        "Block list YAML test.\n",
        encoding="utf-8",
        newline="\n",
    )
    res_block = lead_preflight_signoff.validate_absent_seat_parity_paths(p_block)
    assert res_block["parity_log_present"] is True
    assert res_block["parity_cases"][0]["confirming_seats"] == ["SEAT_L", "SEAT_B"]

    # 3. Malformed YAML front-matter fails closed
    p_bad = tmp_path / "parity_bad"
    p_bad.mkdir()
    (p_bad / "W07_Seat_Redistribution_Parity_Log.md").write_text(
        "---\n"
        "team_id: TEAM_04\n"
        "week_id: W07\n"
        "unclosed front matter\n",
        encoding="utf-8",
        newline="\n",
    )
    with pytest.raises(ValueError, match="INVALID_PARITY_LOG_FRONTMATTER"):
        lead_preflight_signoff.validate_absent_seat_parity_paths(p_bad)

    # 4. Legacy Seat_Redistribution_Parity_Log.md + parity_case.json fallback still passes
    p_legacy = tmp_path / "parity_legacy"
    case_dir = p_legacy / "results" / "seat_A" / "parity" / "W05_for_seat_C"
    case_dir.mkdir(parents=True)
    (p_legacy / "Seat_Redistribution_Parity_Log.md").write_text(
        "# Legacy Parity Log\nSee parity_case.json.\n",
        encoding="utf-8",
        newline="\n",
    )
    (case_dir / "parity_case.json").write_text(
        json.dumps({"absent_seat": "SEAT_A", "covering_seat": "SEAT_C", "week_id": "W05"}) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    res_legacy = lead_preflight_signoff.validate_absent_seat_parity_paths(p_legacy)
    assert res_legacy["parity_log_present"] is True
    assert res_legacy["parity_cases"][0]["path"] == "results/seat_A/parity/W05_for_seat_C/parity_case.json"


def test_p0_1_week_tokens_ampoule_manifest_and_ruling_3b_help(tmp_path: Path) -> None:
    t4_path = REPO_ROOT / "targets" / "TEAM_04_TargetCard.json"
    ec_xyz = (REPO_ROOT / "examples" / "student_inputs" / "chem312_team4_ethylene_carbonate.xyz").read_text(
        encoding="utf-8"
    )
    z_ec = _seal_test_bundle(tmp_path, name="ec_weeks", xyz_text=ec_xyz)
    commits_two = {
        "PILLAR-5-COMPUTATIONAL": "a" * 40,
        "PILLAR-8-PROVENANCE-ARCHIVAL": "b" * 40,
    }

    # W01_Onboarding & W15_Closure accepted (including lowercase normalization)
    for raw_week, expected_week in (
        ("W01_Onboarding", "W01_Onboarding"),
        ("w01_onboarding", "W01_Onboarding"),
        ("W15_Closure", "W15_Closure"),
        ("w15_closure", "W15_Closure"),
    ):
        signed_w, _, _ = lead_preflight_signoff.signoff_weekly_bundle(
            team_id="TEAM_04",
            week_id=raw_week,
            target_card_path=t4_path,
            bundle_zip_path=z_ec,
            pillar_commits=commits_two,
            out_dir=tmp_path / f"out_{raw_week}",
        )
        meta, _ = _sign_and_read_handoff_meta(signed_w)
        assert meta["week_id"] == expected_week

    # Invalid week tokens rejected
    for bad_week in ("W03_Onboarding", "W16"):
        with pytest.raises(ValueError, match="Invalid week_id"):
            lead_preflight_signoff.signoff_weekly_bundle(
                team_id="TEAM_04",
                week_id=bad_week,
                target_card_path=t4_path,
                bundle_zip_path=z_ec,
                pillar_commits=commits_two,
                out_dir=tmp_path / f"out_{bad_week}",
            )

    # ampoule_manifest.py template + validate for TEAM_01..TEAM_06 & W15_Closure
    for i in range(1, 7):
        tid = f"TEAM_0{i}"
        tpl = ampoule_manifest.build_ampoule_manifest_template(tid, week_id="W15_Closure")
        ver = ampoule_manifest.validate_ampoule_manifest(tpl, team_id=tid)
        assert ver["valid"] is True, f"{tid} template invalid: {ver['errors']}"
        assert tpl["destination_institution"] == "Tennessee Tech University"

    # CLI hook: --ampoule-manifest embedded and hashed into signed bundle
    t4_manifest = ampoule_manifest.build_ampoule_manifest_template("TEAM_04", week_id="W15_Closure")
    t4_manifest_path = tmp_path / "team04_ampoule_manifest.json"
    t4_manifest_bytes = (json.dumps(t4_manifest, indent=2) + "\n").encode("utf-8")
    t4_manifest_path.write_bytes(t4_manifest_bytes)
    expected_sha = hashlib.sha256(t4_manifest_bytes).hexdigest()

    val_proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "ampoule_manifest.py"),
            "validate",
            "--manifest",
            str(t4_manifest_path),
            "--team-id",
            "TEAM_04",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert val_proc.returncode == 0, val_proc.stdout + val_proc.stderr

    signed_amp, _, _ = lead_preflight_signoff.signoff_weekly_bundle(
        team_id="TEAM_04",
        week_id="W15_Closure",
        target_card_path=t4_path,
        bundle_zip_path=z_ec,
        pillar_commits=commits_two,
        ampoule_manifest_path=t4_manifest_path,
        out_dir=tmp_path / "out_amp",
    )
    meta_amp, amp_names = _sign_and_read_handoff_meta(signed_amp)
    assert "ampoule_manifest.json" in amp_names
    assert meta_amp["ampoule_manifest_validated"] is True
    assert meta_amp["ampoule_manifest_sha256"] == expected_sha

    # Negative ampoule_manifest checks
    bad_water = ampoule_manifest.build_ampoule_manifest_template("TEAM_04", week_id="W13")
    bad_water["ampoules"][0]["water_ppm"] = 75.0
    assert any(
        e["code"] == "AMPOULE_WATER_PPM_EXCEEDS_50"
        for e in ampoule_manifest.validate_ampoule_manifest(bad_water, team_id="TEAM_04")["errors"]
    )

    bad_silica = ampoule_manifest.build_ampoule_manifest_template("TEAM_04", week_id="W13")
    bad_silica["silica_plug_k2co3_removed"] = False
    bad_silica["ampoules"][0]["silica_plug_k2co3_removed"] = False
    assert any(
        e["code"] == "SILICA_PLUG_K2CO3_REQUIRED"
        for e in ampoule_manifest.validate_ampoule_manifest(bad_silica, team_id="TEAM_04")["errors"]
    )

    bad_split = ampoule_manifest.build_ampoule_manifest_template("TEAM_06", week_id="W13")
    bad_split["split_nozzle_separate_vials"] = False
    assert any(
        e["code"] == "SPLIT_NOZZLE_SEPARATE_VIALS_REQUIRED"
        for e in ampoule_manifest.validate_ampoule_manifest(bad_split, team_id="TEAM_06")["errors"]
    )

    bad_courier = ampoule_manifest.build_ampoule_manifest_template("TEAM_04", week_id="W13")
    bad_courier["custody_handoff"]["student_courier_shipping_allowed"] = True
    assert any(
        e["code"] == "STUDENT_COURIER_FORBIDDEN"
        for e in ampoule_manifest.validate_ampoule_manifest(bad_courier, team_id="TEAM_04")["errors"]
    )

    bad_dest = ampoule_manifest.build_ampoule_manifest_template("TEAM_04", week_id="W13")
    bad_dest["destination_institution"] = "Texas Tech University"
    assert any(
        e["code"] == "INVALID_DESTINATION_INSTITUTION"
        for e in ampoule_manifest.validate_ampoule_manifest(bad_dest, team_id="TEAM_04")["errors"]
    )

    # Ruling 3b timeline text in docstring + --help (retaining legacy pinned substrings)
    doc = lead_preflight_signoff.__doc__ or ""
    assert "Biweekly Saturday 23:59 CT staging->checked promotion" in doc
    assert "Fri 23:59 CT -> Sun 06:00 CT sweep" in doc
    assert "Fri 5:00 PM CT" in doc
    assert "Fri 8:00 PM CT" in doc
    assert "Sat 11:59 PM CT" in doc

    help_proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "lead_preflight_signoff.py"), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert help_proc.returncode == 0
    assert "Friday 5:00 PM CT" in help_proc.stdout
    assert "Friday 8:00 PM CT" in help_proc.stdout
    assert "Saturday 11:59 PM CT" in help_proc.stdout


# ---------------------------------------------------------------------------
# P1-3: student_conformers.yml default basis
# ---------------------------------------------------------------------------


def test_p1_3_student_conformers_default_basis_tzvp() -> None:
    wf_path = REPO_ROOT / ".github" / "workflows" / "student_conformers.yml"
    wf = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
    on_block = wf.get("on") if "on" in wf else wf.get(True)
    basis = on_block["workflow_dispatch"]["inputs"]["basis"]
    assert basis["default"] == "def2-TZVP"
    assert "def2-SVP" in basis["options"]
