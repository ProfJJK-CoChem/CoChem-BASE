#!/usr/bin/env python3
"""Conformer Deduplication (Hungarian + Reflection Heavy-Atom Kabsch), IR Intensities & Boltzmann Ops.

CHEM 312 / Pipeline 6.0.0 v1.3 remediations (`UX-51`, `UX-68`, `UX-83`):
  - Pure NumPy + SciPy `linear_sum_assignment` heavy-atom Kabsch RMSD with
    enantiomer-reflection symmetry checking (`check_enantiomer_reflection=True`).
  - Relaxed xTB Stage-B deduplication (`rot_const_rel_tol=0.01`, `energy_tol_kcal=0.05`,
    `rmsd_tol_ang=0.125`) eliminating atom-permuted & mirror-image duplicates.
  - Post-DFT deduplication preserving true chiral enantiomer degeneracy `g=2`
    for `C_1` conformers while eliminating duplicate symmetry copies.
  - Dipole-derivative IR intensity computation (`ir_intensities_km_mol`) via PySCF
    `hessian` + `dipder` or central finite-difference dipole gradient fallback.
  - Dynamic `wave2_gpu_mlff_note(method)` interpolating the actual DFT method.
"""
from __future__ import annotations

import math
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence

try:
    import numpy as np
except ImportError:  # pragma: no cover - stdlib-only preflight environments
    np = None  # type: ignore[assignment]

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "student") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "student"))

HARTREE_TO_KCAL_MOL = 627.5094740631
R_KCAL_MOL_K = 0.00198720425864083
BOHR_TO_ANGSTROM = 0.529177210903
DEBYE_PER_AU_DIPOLE = 2.541746473
# Exact SI/CODATA conversion factor:
# I_k (km/mol) = (N_A * pi / (3 * c^2 * 4*pi*eps_0)) * |d mu / d Q_k|^2
# When d mu / d Q_k is in Debye / (Angstrom * sqrt(amu)): factor = 42.256133...
DIPOLE_DERIV_DEBYE_ANG_SQRT_AMU_TO_KM_MOL = 42.256133

# Exact CODATA 2018 fundamental physical constants for RRHO thermochemistry & spectroscopy
HARTREE_TO_JOULE = 4.3597447222071e-18
BOHR_TO_METER = BOHR_TO_ANGSTROM * 1e-10
AMU_TO_KG = 1.66053906660e-27
PLANCK_H_JS = 6.62607015e-34
SPEED_OF_LIGHT_M_S = 299792458.0
BOLTZMANN_KB_J_K = 1.380649e-23
HARTREE_TO_CM1 = HARTREE_TO_JOULE / (PLANCK_H_JS * SPEED_OF_LIGHT_M_S * 100.0)
CONV_AMU_A2_TO_MHZ = PLANCK_H_JS / (8.0 * math.pi * math.pi * AMU_TO_KG * 1e-20 * 1e6)
HESS_EIG_TO_CM1 = (
    1.0 / (2.0 * math.pi * SPEED_OF_LIGHT_M_S * 100.0)
) * math.sqrt(HARTREE_TO_JOULE / (BOHR_TO_METER * BOHR_TO_METER * AMU_TO_KG))


def _require_numpy() -> Any:
    if np is None:
        raise ImportError("numpy is required for numerical conformer/spectroscopy operations.")
    return np

DEFAULT_XTB_ENERGY_TOL_KCAL = 0.05
DEFAULT_XTB_ROT_CONST_REL_TOL = 0.01
DEFAULT_XTB_RMSD_TOL_ANG = 0.125

DEFAULT_DFT_ENERGY_TOL_KCAL = 0.05
DEFAULT_DFT_ROT_CONST_REL_TOL = 0.005
DEFAULT_DFT_RMSD_TOL_ANG = 0.125


def wave2_gpu_mlff_note(method: str) -> str:
    """Return an honest, dynamically interpolated Wave-2 Colab GPU MLFF note (`UX-83`)."""
    clean_method = str(method or "r2SCAN-D4").strip() or "r2SCAN-D4"
    return (
        f"CPU GitHub Actions runs multi-seed CREST 3.0.2 with direct {clean_method} PySCF refinement "
        "(no CPU PyTorch/MACE/AIMNet2); adaptive 5-MLFF GPU Sobol jiggle-quench runs on professor "
        "Colab GPU in Wave 2."
    )


def _kabsch_proper_rotation(p_centered: np.ndarray, q_centered: np.ndarray) -> tuple[np.ndarray, float]:
    """Compute optimal proper rotation R (det(R) = +1) minimizing ||P @ R - Q||_F and return (R, rmsd)."""
    h_mat = p_centered.T @ q_centered
    u_mat, _, vt_mat = np.linalg.svd(h_mat)
    sign = 1.0 if np.linalg.det(u_mat @ vt_mat) >= 0.0 else -1.0
    corr = np.diag([1.0, 1.0, sign])
    rot = u_mat @ corr @ vt_mat
    diff = (p_centered @ rot) - q_centered
    rmsd = float(math.sqrt(max(0.0, float(np.mean(np.sum(diff * diff, axis=1))))))
    return rot, rmsd


def _principal_frame_basis(coords_centered: np.ndarray) -> np.ndarray:
    """Return right-handed 3x3 gyration-tensor eigenvector frame for coordinate pre-alignment."""
    cov = coords_centered.T @ coords_centered
    eigvals, eigvecs = np.linalg.eigh(cov)
    order = np.argsort(eigvals)[::-1]
    basis = eigvecs[:, order]
    if np.linalg.det(basis) < 0.0:
        basis[:, 2] *= -1.0
    return basis


def _hungarian_element_permutation(
    symbols: Sequence[str],
    p_rot: np.ndarray,
    q_target: np.ndarray,
) -> np.ndarray:
    """Find minimum-distance same-element atom assignment via SciPy `linear_sum_assignment`."""
    from scipy.optimize import linear_sum_assignment  # noqa: E402

    _require_numpy()
    n_atoms = len(symbols)
    perm = np.arange(n_atoms, dtype=int)
    by_el: dict[str, list[int]] = {}
    for idx, sym in enumerate(symbols):
        by_el.setdefault(str(sym).strip().capitalize(), []).append(idx)

    for indices in by_el.values():
        if len(indices) <= 1:
            continue
        idx_arr = np.asarray(indices, dtype=int)
        pa = p_rot[idx_arr]
        qb = q_target[idx_arr]
        diff = pa[:, None, :] - qb[None, :, :]
        cost = np.sum(diff * diff, axis=2)
        row_ind, col_ind = linear_sum_assignment(cost)
        for r_i, c_i in zip(row_ind, col_ind):
            perm[idx_arr[r_i]] = idx_arr[c_i]
    return perm


def _align_proper_with_hungarian(
    symbols: Sequence[str],
    p_centered: np.ndarray,
    q_centered: np.ndarray,
) -> tuple[float, list[int]]:
    """Minimize proper-rotation Kabsch RMSD over same-element atom permutations using Hungarian matching."""
    n_atoms = len(symbols)
    if n_atoms == 0:
        return 0.0, []
    if n_atoms == 1:
        return 0.0, [0]

    # Candidate initial proper rotations: identity + 4 proper principal-axis sign flips
    # + 24 octahedral rotations for symmetric/near-spherical molecules.
    pa_p = _principal_frame_basis(p_centered)
    pa_q = _principal_frame_basis(q_centered)
    sign_flips = (
        np.diag([1.0, 1.0, 1.0]),
        np.diag([1.0, -1.0, -1.0]),
        np.diag([-1.0, 1.0, -1.0]),
        np.diag([-1.0, -1.0, 1.0]),
    )
    init_rotations: list[np.ndarray] = [np.eye(3, dtype=np.float64)]
    for s_mat in sign_flips:
        init_rotations.append(pa_p @ s_mat @ pa_q.T)
    # Also try cyclic permutations of principal axes (critical when two gyration eigenvalues are degenerate)
    axis_perms = (
        ((0, 1, 2), 1.0),
        ((1, 2, 0), 1.0),
        ((2, 0, 1), 1.0),
        ((0, 2, 1), -1.0),
        ((2, 1, 0), -1.0),
        ((1, 0, 2), -1.0),
    )
    for perm_ax, parity in axis_perms:
        p_mat = np.zeros((3, 3), dtype=np.float64)
        for row_i, col_i in enumerate(perm_ax):
            p_mat[row_i, col_i] = 1.0
        for s_mat in sign_flips:
            cand_s = s_mat.copy()
            if parity < 0.0:
                cand_s[2, 2] *= -1.0
            rot0 = pa_p @ p_mat @ cand_s @ pa_q.T
            if np.linalg.det(rot0) > 0.0:
                init_rotations.append(rot0)

    # Start with direct identity-order Kabsch RMSD
    _, best_rmsd = _kabsch_proper_rotation(p_centered, q_centered)
    best_perm = list(range(n_atoms))

    for rot0 in init_rotations:
        rot = rot0
        prev_perm: np.ndarray | None = None
        for _ in range(4):
            p_rot = p_centered @ rot
            perm = _hungarian_element_permutation(symbols, p_rot, q_centered)
            rot, rmsd = _kabsch_proper_rotation(p_centered, q_centered[perm])
            if rmsd < best_rmsd:
                best_rmsd = rmsd
                best_perm = [int(i) for i in perm]
            if prev_perm is not None and np.array_equal(perm, prev_perm):
                break
            prev_perm = perm

    return float(best_rmsd), best_perm


def kabsch_hungarian_rmsd_detail(
    symbols: Sequence[str],
    coords_a: Any,
    coords_b: Any,
    *,
    check_enantiomer_reflection: bool = True,
    heavy_only: bool = True,
) -> dict[str, Any]:
    """Compute detailed Hungarian + Kabsch heavy-atom RMSD (proper & optional reflected)."""
    a_full = np.asarray(coords_a, dtype=np.float64)
    b_full = np.asarray(coords_b, dtype=np.float64)
    syms_full = [str(s).strip().capitalize() for s in symbols]
    if a_full.shape != b_full.shape or a_full.ndim != 2 or a_full.shape[1] != 3:
        raise ValueError(f"Coordinate arrays must share shape (N, 3); got {a_full.shape} vs {b_full.shape}.")
    if len(syms_full) != a_full.shape[0]:
        raise ValueError(f"symbols length ({len(syms_full)}) != coordinate rows ({a_full.shape[0]}).")

    if heavy_only:
        heavy_idx = [i for i, s in enumerate(syms_full) if s not in ("H", "D")]
        use_idx = heavy_idx if len(heavy_idx) >= 2 else list(range(len(syms_full)))
    else:
        use_idx = list(range(len(syms_full)))

    sub_syms = [syms_full[i] for i in use_idx]
    p_sub = a_full[use_idx]
    q_sub = b_full[use_idx]
    p_centered = p_sub - np.mean(p_sub, axis=0, keepdims=True)
    q_centered = q_sub - np.mean(q_sub, axis=0, keepdims=True)

    rmsd_proper, perm_proper = _align_proper_with_hungarian(sub_syms, p_centered, q_centered)

    rmsd_reflected: float | None = None
    perm_reflected: list[int] | None = None
    matched_by_reflection = False
    best_rmsd = rmsd_proper
    best_perm = perm_proper

    if check_enantiomer_reflection:
        # Any improper orthogonal transformation is (-I) @ R with R in SO(3).
        rmsd_reflected, perm_reflected = _align_proper_with_hungarian(sub_syms, p_centered, -q_centered)
        if rmsd_reflected < rmsd_proper:
            best_rmsd = rmsd_reflected
            best_perm = perm_reflected
            matched_by_reflection = True

    return {
        "rmsd_angstrom": float(best_rmsd),
        "rmsd_proper_angstrom": float(rmsd_proper),
        "rmsd_reflected_angstrom": float(rmsd_reflected) if rmsd_reflected is not None else None,
        "matched_by_reflection": bool(matched_by_reflection),
        "atom_indices_used": use_idx,
        "heavy_only_applied": bool(heavy_only and len(use_idx) < len(syms_full)),
        "permutation": best_perm,
    }


def kabsch_hungarian_heavy_atom_rmsd(
    symbols: Sequence[str],
    coords_a: Any,
    coords_b: Any,
    *,
    check_enantiomer_reflection: bool = True,
    heavy_only: bool = True,
) -> float:
    """Compute reflection-safe Hungarian heavy-atom Kabsch RMSD in Angstrom."""
    detail = kabsch_hungarian_rmsd_detail(
        symbols,
        coords_a,
        coords_b,
        check_enantiomer_reflection=check_enantiomer_reflection,
        heavy_only=heavy_only,
    )
    return float(detail["rmsd_angstrom"])


def is_conformer_chiral(
    symbols: Sequence[str],
    coords: Any,
    *,
    achiral_rmsd_tol: float = 0.125,
    heavy_only: bool = False,
) -> tuple[bool, float]:
    """Determine if a conformer is non-superimposable on its mirror image (chiral `C_1`, g=2).

    Tests whether `coords` and its inverted mirror `-coords` can be aligned by a
    proper rotation + same-element Hungarian permutation within `achiral_rmsd_tol`.
    Uses all atoms by default so stereocenters defined by H substituents (e.g. gauche
    OH or chiral CHD) are accurately classified as chiral (`g=2`).
    """
    arr = np.asarray(coords, dtype=np.float64)
    detail = kabsch_hungarian_rmsd_detail(
        symbols,
        arr,
        -arr,
        check_enantiomer_reflection=False,
        heavy_only=heavy_only,
    )
    mirror_proper_rmsd = float(detail["rmsd_proper_angstrom"])
    return bool(mirror_proper_rmsd > float(achiral_rmsd_tol)), mirror_proper_rmsd


def _compute_rot_const_mhz(
    symbols: Sequence[str],
    coords: Any,
    *,
    masses_amu: Sequence[float] | None = None,
) -> tuple[float | None, float | None, float | None]:
    import conformers  # noqa: E402

    return conformers.compute_monoisotopic_rotational_constants_mhz(
        symbols, coords, masses_amu=masses_amu
    )


def _max_rel_rot_diff(
    abc_a: Sequence[float | None],
    abc_b: Sequence[float | None],
) -> float:
    diffs: list[float] = []
    for va, vb in zip(abc_a, abc_b):
        if va is None or vb is None:
            continue
        denom = max(abs(float(va)), abs(float(vb)), 1e-9)
        diffs.append(abs(float(va) - float(vb)) / denom)
    return max(diffs) if diffs else 0.0


def deduplicate_conformers_xtb_v13(
    candidates: Sequence[Mapping[str, Any]],
    *,
    energy_tol_kcal: float = DEFAULT_XTB_ENERGY_TOL_KCAL,
    rot_const_rel_tol: float = DEFAULT_XTB_ROT_CONST_REL_TOL,
    rmsd_tol_ang: float = DEFAULT_XTB_RMSD_TOL_ANG,
    check_enantiomer_reflection: bool = True,
    masses_amu: Sequence[float] | None = None,
) -> dict[str, Any]:
    """Relaxed Stage-B xTB conformer deduplication (`UX-51`).

    Uses reflection-safe Hungarian heavy-atom Kabsch RMSD AND relaxed rotational
    constant tolerance (`rot_const_rel_tol=0.01`, 1%) to eliminate atom-permuted
    and mirror-image duplicate conformers before DFT refinement.
    """
    if not candidates:
        return {
            "input_count": 0,
            "unique_count": 0,
            "duplicates_removed": 0,
            "enantiomer_copies_collapsed": 0,
            "unique_conformers": [],
            "seed_incidence_counts": [],
            "thresholds": {
                "energy_tol_kcal": float(energy_tol_kcal),
                "rot_const_rel_tol": float(rot_const_rel_tol),
                "rmsd_tol_ang": float(rmsd_tol_ang),
                "check_enantiomer_reflection": bool(check_enantiomer_reflection),
                "logic": "AND",
            },
        }

    ordered = sorted(
        (dict(c) for c in candidates),
        key=lambda item: float(item.get("energy_hartree", item.get("energy", 0.0))),
    )
    clusters: list[dict[str, Any]] = []
    enantiomer_collapsed = 0

    for item in ordered:
        syms = [str(s) for s in item["symbols"]]
        coords = np.asarray(item["coords"], dtype=np.float64)
        e_ha = float(item.get("energy_hartree", item.get("energy", 0.0)))
        abc = _compute_rot_const_mhz(syms, coords, masses_amu=masses_amu)
        seed_id = item.get("seed_id")

        matched_cluster: dict[str, Any] | None = None
        for cl in clusters:
            de_kcal = abs(e_ha - cl["energy_hartree"]) * HARTREE_TO_KCAL_MOL
            if de_kcal > float(energy_tol_kcal):
                continue
            d_rot = _max_rel_rot_diff(abc, cl["rot_const_mhz"])
            if d_rot > float(rot_const_rel_tol):
                continue
            rmsd_info = kabsch_hungarian_rmsd_detail(
                syms,
                coords,
                cl["coords_arr"],
                check_enantiomer_reflection=check_enantiomer_reflection,
                heavy_only=True,
            )
            if rmsd_info["rmsd_angstrom"] <= float(rmsd_tol_ang):
                matched_cluster = cl
                if rmsd_info["matched_by_reflection"] and rmsd_info["rmsd_proper_angstrom"] > float(rmsd_tol_ang):
                    cl["enantiomer_pair_observed"] = True
                    enantiomer_collapsed += 1
                break

        if matched_cluster is not None:
            matched_cluster["member_count"] += 1
            if seed_id is not None:
                matched_cluster["seeds_seen"].add(seed_id)
        else:
            chiral_flag, mirror_rmsd = is_conformer_chiral(syms, coords, achiral_rmsd_tol=rmsd_tol_ang)
            seeds = {seed_id} if seed_id is not None else set()
            rep = dict(item)
            rep["energy_hartree"] = e_ha
            rep["rot_const_mhz"] = list(abc)
            rep["is_chiral_c1"] = chiral_flag
            rep["degeneracy_g"] = 2 if chiral_flag else 1
            rep["mirror_proper_rmsd_ang"] = round(mirror_rmsd, 6)
            clusters.append(
                {
                    "rep": rep,
                    "coords_arr": coords,
                    "energy_hartree": e_ha,
                    "rot_const_mhz": abc,
                    "member_count": 1,
                    "seeds_seen": seeds,
                    "enantiomer_pair_observed": False,
                }
            )

    unique_out: list[dict[str, Any]] = []
    incidences: list[int] = []
    for cl in clusters:
        rep = cl["rep"]
        inc = len(cl["seeds_seen"]) if cl["seeds_seen"] else cl["member_count"]
        rep["seed_incidence_count"] = int(inc)
        rep["cluster_member_count"] = int(cl["member_count"])
        rep["enantiomer_pair_observed"] = bool(cl["enantiomer_pair_observed"])
        unique_out.append(rep)
        incidences.append(int(inc))

    return {
        "input_count": len(ordered),
        "unique_count": len(unique_out),
        "duplicates_removed": len(ordered) - len(unique_out),
        "enantiomer_copies_collapsed": int(enantiomer_collapsed),
        "unique_conformers": unique_out,
        "seed_incidence_counts": incidences,
        "thresholds": {
            "energy_tol_kcal": float(energy_tol_kcal),
            "rot_const_rel_tol": float(rot_const_rel_tol),
            "rmsd_tol_ang": float(rmsd_tol_ang),
            "check_enantiomer_reflection": bool(check_enantiomer_reflection),
            "logic": "AND",
        },
    }


def deduplicate_conformers_post_dft(
    refined_records: Sequence[Mapping[str, Any]],
    *,
    energy_tol_kcal: float = DEFAULT_DFT_ENERGY_TOL_KCAL,
    rot_const_rel_tol: float = DEFAULT_DFT_ROT_CONST_REL_TOL,
    rmsd_tol_ang: float = DEFAULT_DFT_RMSD_TOL_ANG,
    achiral_rmsd_tol: float = 0.125,
    masses_amu: Sequence[float] | None = None,
) -> dict[str, Any]:
    """Post-DFT deduplication preserving chiral enantiomer degeneracy `g=2` for `C_1` conformers.

    Eliminates redundant DFT-converged duplicates (both proper-rotation symmetry copies and
    mirror-image enantiomer copies that share identical energies and rotational spectra),
    assigning `degeneracy_g = 2` for chiral `C_1` conformers and `degeneracy_g = 1` for
    achiral conformers so Boltzmann populations remain thermodynamically exact.
    """
    if not refined_records:
        return {
            "input_count": 0,
            "unique_count": 0,
            "duplicates_removed": 0,
            "enantiomer_pairs_merged": 0,
            "symmetry_copies_removed": 0,
            "unique_records": [],
            "merged_mapping": [],
        }

    def _sort_key(rec: Mapping[str, Any]) -> tuple[int, float]:
        n_imag = rec.get("n_imaginary_modes")
        is_min = 0 if (n_imag is None or int(n_imag) == 0) else 1
        e_val = float(rec.get("dft_energy_hartree", rec.get("energy_hartree", 0.0)))
        return (is_min, e_val)

    ordered = sorted((dict(r) for r in refined_records), key=_sort_key)
    kept: list[dict[str, Any]] = []
    merged_mapping: list[dict[str, Any]] = []
    enantiomer_pairs_merged = 0
    symmetry_copies_removed = 0

    for rec in ordered:
        syms = [str(s) for s in rec["symbols"]]
        coords = np.asarray(rec["coords"], dtype=np.float64)
        e_ha = float(rec.get("dft_energy_hartree", rec.get("energy_hartree", 0.0)))
        abc = _compute_rot_const_mhz(syms, coords, masses_amu=masses_amu)

        dup_target: dict[str, Any] | None = None
        dup_kind: str | None = None
        dup_rmsd: float | None = None

        for cl in kept:
            de_kcal = abs(e_ha - cl["e_ha"]) * HARTREE_TO_KCAL_MOL
            if de_kcal > float(energy_tol_kcal):
                continue
            d_rot = _max_rel_rot_diff(abc, cl["abc"])
            if d_rot > float(rot_const_rel_tol):
                continue
            detail = kabsch_hungarian_rmsd_detail(
                syms,
                coords,
                cl["coords"],
                check_enantiomer_reflection=True,
                heavy_only=True,
            )
            if detail["rmsd_angstrom"] <= float(rmsd_tol_ang):
                dup_target = cl
                dup_rmsd = detail["rmsd_angstrom"]
                if detail["matched_by_reflection"] and detail["rmsd_proper_angstrom"] > float(rmsd_tol_ang):
                    dup_kind = "enantiomer_mirror_copy"
                else:
                    dup_kind = "identical_symmetry_copy"
                break

        if dup_target is not None:
            if dup_kind == "enantiomer_mirror_copy":
                enantiomer_pairs_merged += 1
                dup_target["rec"]["degeneracy_g"] = 2
                dup_target["rec"]["is_chiral_c1"] = True
                dup_target["rec"]["enantiomer_pair_merged"] = True
            else:
                symmetry_copies_removed += 1
            dup_target["rec"]["merged_source_indices"].append(rec.get("conformer_index"))
            merged_mapping.append(
                {
                    "dropped_conformer_index": rec.get("conformer_index"),
                    "kept_conformer_index": dup_target["rec"].get("conformer_index"),
                    "reason": dup_kind,
                    "rmsd_angstrom": round(float(dup_rmsd or 0.0), 6),
                }
            )
        else:
            chiral_flag, mirror_rmsd = is_conformer_chiral(syms, coords, achiral_rmsd_tol=achiral_rmsd_tol)
            out_rec = dict(rec)
            out_rec["is_chiral_c1"] = bool(chiral_flag)
            out_rec["degeneracy_g"] = 2 if chiral_flag else 1
            out_rec["mirror_proper_rmsd_ang"] = round(mirror_rmsd, 6)
            out_rec["enantiomer_pair_merged"] = False
            out_rec["merged_source_indices"] = [rec.get("conformer_index")]
            kept.append({"rec": out_rec, "coords": coords, "e_ha": e_ha, "abc": abc})

    return {
        "input_count": len(ordered),
        "unique_count": len(kept),
        "duplicates_removed": len(ordered) - len(kept),
        "enantiomer_pairs_merged": int(enantiomer_pairs_merged),
        "symmetry_copies_removed": int(symmetry_copies_removed),
        "unique_records": [cl["rec"] for cl in kept],
        "merged_mapping": merged_mapping,
    }


def compute_boltzmann_ensemble_with_degeneracy(
    refined_records: Sequence[Mapping[str, Any]],
    *,
    temperatures_k: Sequence[float] = (298.15, 2.0),
) -> dict[str, Any]:
    """Compute degeneracy-weighted Boltzmann populations using G_298 (298 K) and E_0 (2 K)."""
    import conformers  # noqa: E402

    if not refined_records:
        return {
            "boltzmann_energy_basis": "empty",
            "temperatures_k": [float(t) for t in temperatures_k],
            "n_verified_minima": 0,
            "conformers": [],
        }

    records = [dict(r) for r in refined_records]
    valid_minima = [
        r for r in records if r.get("n_imaginary_modes") is None or int(r["n_imaginary_modes"]) == 0
    ]
    has_g298 = bool(valid_minima) and all(conformers._resolve_conformer_gibbs_298(r) is not None for r in valid_minima)
    has_e0 = bool(valid_minima) and all(conformers._resolve_conformer_e0(r) is not None for r in valid_minima)
    basis_tag = "gibbs_298K_and_E0_2K" if (has_g298 and has_e0) else "electronic_only_no_zpe"

    for temp_k in temperatures_k:
        t_val = float(temp_k)
        key_tag = f"boltzmann_weight_{int(round(t_val))}K"
        e_vals: list[float] = []
        g_vals: list[int] = []
        for r in valid_minima:
            if t_val >= 100.0 and has_g298:
                e_use = float(conformers._resolve_conformer_gibbs_298(r))  # type: ignore[arg-type]
            elif t_val < 100.0 and has_e0:
                e_use = float(conformers._resolve_conformer_e0(r))  # type: ignore[arg-type]
            else:
                e_use = float(r.get("dft_energy_hartree", r.get("energy_hartree", 0.0)))
            e_vals.append(e_use)
            g_vals.append(max(1, int(r.get("degeneracy_g", 1))))

        if e_vals:
            e_min = min(e_vals)
            raw_w = [
                g_i * math.exp(-((e_i - e_min) * HARTREE_TO_KCAL_MOL) / (R_KCAL_MOL_K * t_val))
                for e_i, g_i in zip(e_vals, g_vals)
            ]
            z_part = sum(raw_w)
            norm_w = [w / z_part for w in raw_w]
        else:
            norm_w = []

        w_iter = iter(norm_w)
        for r in records:
            r.setdefault("degeneracy_g", 1)
            if r.get("n_imaginary_modes") is None or int(r["n_imaginary_modes"]) == 0:
                r[key_tag] = float(next(w_iter))
            else:
                r[key_tag] = 0.0

    return {
        "boltzmann_energy_basis": basis_tag,
        "degeneracy_weighted": True,
        "temperatures_k": [float(t) for t in temperatures_k],
        "n_verified_minima": len(valid_minima),
        "conformers": records,
    }


def ir_intensities_from_dipole_derivatives(
    dipder_debye_per_ang: Any,
    normal_modes_cart: Any,
    masses_amu: Sequence[float],
) -> list[float]:
    """Compute harmonic IR intensities in km/mol from Cartesian dipole derivatives and normal modes.

    Args:
        dipder_debye_per_ang: shape (3, N_atoms, 3) or (N_atoms, 3, 3) where index 0 is dipole
            component (x, y, z) when shape is (3, N_atoms, 3), or flattened (3, 3*N_atoms) in Debye/Angstrom.
        normal_modes_cart: shape (N_modes, N_atoms, 3) or (N_modes, 3*N_atoms) Cartesian displacement
            eigenvectors (unnormalized or mass-weighted; normalized here to unit mass-weighted norm
            `sum_i m_i |d r_i|^2 = 1 amu`).
        masses_amu: length N_atoms monoisotopic nuclear masses in amu.

    Returns:
        List of non-negative IR intensities in km/mol, one per mode.
    """
    masses = np.asarray(masses_amu, dtype=np.float64)
    n_atoms = int(masses.size)
    if n_atoms < 1 or np.any(masses <= 0.0):
        raise ValueError("masses_amu must contain positive finite atomic masses.")

    dip = np.asarray(dipder_debye_per_ang, dtype=np.float64)
    if dip.shape == (3, 3 * n_atoms):
        dip_mat = dip
    elif dip.shape == (3, n_atoms, 3):
        dip_mat = dip.reshape(3, 3 * n_atoms)
    elif dip.shape == (3 * n_atoms, 3):
        dip_mat = dip.T
    else:
        raise ValueError(
            f"dipder_debye_per_ang must have shape (3, {3 * n_atoms}), (3, {n_atoms}, 3), or ({3 * n_atoms}, 3); got {dip.shape}."
        )

    modes = np.asarray(normal_modes_cart, dtype=np.float64)
    if modes.ndim == 3 and modes.shape[1:] == (n_atoms, 3):
        modes_2d = modes.reshape(modes.shape[0], 3 * n_atoms)
    elif modes.ndim == 2 and modes.shape[1] == 3 * n_atoms:
        modes_2d = modes
    else:
        raise ValueError(f"Unexpected normal_modes_cart shape {modes.shape} for {n_atoms} atoms.")

    m_rep = np.repeat(masses, 3)
    intensities: list[float] = []
    for k in range(modes_2d.shape[0]):
        vec = modes_2d[k]
        # Mass-weighted norm squared: sum_i m_i * |dr_i|^2 (units: amu * length^2)
        mw_norm = math.sqrt(float(np.sum(m_rep * vec * vec)))
        if mw_norm <= 1e-15:
            intensities.append(0.0)
            continue
        # Unit mass-weighted Cartesian displacement vector (units: amu^(-1/2))
        q_cart = vec / mw_norm
        dmu_dq = dip_mat @ q_cart  # (3,) in Debye / (Angstrom * sqrt(amu))
        intensity_km_mol = DIPOLE_DERIV_DEBYE_ANG_SQRT_AMU_TO_KM_MOL * float(np.dot(dmu_dq, dmu_dq))
        intensities.append(float(max(0.0, intensity_km_mol)))
    return intensities


def compute_rotational_constants_and_axes_from_masses(
    coords_ang: Any,
    masses_amu: Sequence[float],
) -> dict[str, Any]:
    """Compute exact principal moments of inertia, principal axes, and rotational constants (MHz) for explicit masses."""
    _require_numpy()
    coords = np.asarray(coords_ang, dtype=np.float64)
    masses = np.asarray(masses_amu, dtype=np.float64)
    if coords.ndim != 2 or coords.shape[1] != 3:
        raise ValueError(f"coords_ang must have shape (N, 3); got {coords.shape}.")
    n_atoms = int(coords.shape[0])
    if masses.ndim != 1 or masses.size != n_atoms:
        raise ValueError(f"masses_amu length ({masses.size}) != atom count ({n_atoms}).")
    if n_atoms < 1 or not np.all(np.isfinite(masses)) or np.any(masses <= 0.0):
        raise ValueError("masses_amu must contain strictly positive finite atomic masses.")
    if not np.all(np.isfinite(coords)):
        raise ValueError("coords_ang must contain only finite coordinates.")

    total_mass = float(np.sum(masses))
    com = np.sum(masses[:, None] * coords, axis=0) / total_mass
    rel = coords - com[None, :]

    inertia = np.zeros((3, 3), dtype=np.float64)
    for m_i, r_i in zip(masses, rel):
        r2 = float(np.dot(r_i, r_i))
        inertia += float(m_i) * (r2 * np.eye(3, dtype=np.float64) - np.outer(r_i, r_i))
    inertia = 0.5 * (inertia + inertia.T)

    eigvals, eigvecs = np.linalg.eigh(inertia)
    order = np.argsort(eigvals)
    moments = np.maximum(eigvals[order], 0.0)
    axes = eigvecs[:, order].copy()
    if np.linalg.det(axes) < 0.0:
        axes[:, 2] *= -1.0

    i_a, i_b, i_c = float(moments[0]), float(moments[1]), float(moments[2])
    is_atom = n_atoms == 1
    is_linear = (n_atoms >= 2) and (i_a <= 1e-6 * max(i_c, 1.0))

    if is_atom:
        a_mhz, b_mhz, c_mhz = None, None, None
    elif is_linear:
        a_mhz = None
        b_mhz = float(CONV_AMU_A2_TO_MHZ / i_b) if i_b > 1e-12 else None
        c_mhz = float(CONV_AMU_A2_TO_MHZ / i_c) if i_c > 1e-12 else None
    else:
        a_mhz = float(CONV_AMU_A2_TO_MHZ / i_a)
        b_mhz = float(CONV_AMU_A2_TO_MHZ / i_b)
        c_mhz = float(CONV_AMU_A2_TO_MHZ / i_c)

    return {
        "rotational_constants_mhz": {
            "A": a_mhz,
            "B": b_mhz,
            "C": c_mhz,
            "A_e": a_mhz,
            "B_e": b_mhz,
            "C_e": c_mhz,
        },
        "rotational_constants_tuple_mhz": (a_mhz, b_mhz, c_mhz),
        "moments_of_inertia_amu_a2": [i_a, i_b, i_c],
        "principal_axes": axes,
        "com_ang": com,
        "total_mass_amu": total_mass,
        "is_linear": bool(is_linear),
        "is_atom": bool(is_atom),
    }


def compute_rotational_constants_mhz_from_masses(
    symbols: Sequence[str],
    coords_ang: Any,
    masses_amu: Sequence[float],
) -> dict[str, float | None]:
    """Return exact equilibrium rotational constants (MHz) dict for explicit per-atom isotope masses."""
    if len(symbols) != len(masses_amu):
        raise ValueError(f"symbols length ({len(symbols)}) != masses_amu length ({len(masses_amu)}).")
    info = compute_rotational_constants_and_axes_from_masses(coords_ang, masses_amu)
    return dict(info["rotational_constants_mhz"])


def recompute_isotope_harmonic_and_thermo(
    symbols: Sequence[str],
    coords_ang: Any,
    hessian_hartree_bohr2: Any,
    electronic_energy_hartree: float,
    masses_amu: Sequence[float],
    *,
    dipole_deriv_au_bohr: Any | None = None,
    temperature_k: float = 298.15,
    pressure_pa: float = 101325.0,
    symmetry_number: int = 1,
    spin_multiplicity: int = 1,
) -> dict[str, Any]:
    """Exact isotope-mass-aware Eckart harmonic analysis, RRHO thermochemistry, rotational constants, and IR intensities.

    Takes a mass-independent Cartesian Hessian (Hartree / Bohr^2) in either `(3N, 3N)` or PySCF
    `(N, N, 3, 3)` layout, projects out the exact translational and rotational subspace in
    mass-weighted Eckart coordinates for the supplied `masses_amu`, diagonalizes the internal
    vibrational block, and evaluates exact CODATA 2018 RRHO ZPE, H(T), S(T), G(T), rotational
    constants (A, B, C in MHz), and optional dipole-derivative IR intensities (km/mol).
    """
    _require_numpy()
    n_atoms = len(symbols)
    if n_atoms < 1:
        raise ValueError("symbols must contain at least one atom.")
    coords = np.asarray(coords_ang, dtype=np.float64)
    if coords.shape != (n_atoms, 3):
        raise ValueError(f"coords_ang must have shape ({n_atoms}, 3); got {coords.shape}.")
    masses = np.asarray(masses_amu, dtype=np.float64)
    if masses.shape != (n_atoms,) or not np.all(np.isfinite(masses)) or np.any(masses <= 0.0):
        raise ValueError(f"masses_amu must be {n_atoms} strictly positive finite floats.")

    hess_arr = np.asarray(hessian_hartree_bohr2, dtype=np.float64)
    if hess_arr.shape == (n_atoms, n_atoms, 3, 3):
        hess_2d = hess_arr.transpose(0, 2, 1, 3).reshape(3 * n_atoms, 3 * n_atoms)
    elif hess_arr.shape == (3 * n_atoms, 3 * n_atoms):
        hess_2d = hess_arr.copy()
    else:
        raise ValueError(
            f"hessian_hartree_bohr2 must have shape ({3 * n_atoms}, {3 * n_atoms}) or "
            f"({n_atoms}, {n_atoms}, 3, 3); got {hess_arr.shape}."
        )
    if not np.all(np.isfinite(hess_2d)):
        raise ValueError("hessian_hartree_bohr2 must contain only finite entries.")
    hess_2d = 0.5 * (hess_2d + hess_2d.T)

    temp_k = float(temperature_k)
    press_pa = float(pressure_pa)
    sigma = int(symmetry_number)
    spin_mult = int(spin_multiplicity)
    if not math.isfinite(temp_k) or temp_k <= 0.0:
        raise ValueError(f"temperature_k must be positive finite; got {temperature_k!r}.")
    if not math.isfinite(press_pa) or press_pa <= 0.0:
        raise ValueError(f"pressure_pa must be positive finite; got {pressure_pa!r}.")
    if sigma < 1:
        raise ValueError(f"symmetry_number must be >= 1; got {symmetry_number!r}.")
    if spin_mult < 1:
        raise ValueError(f"spin_multiplicity must be >= 1; got {spin_multiplicity!r}.")

    rot_info = compute_rotational_constants_and_axes_from_masses(coords, masses)
    axes = rot_info["principal_axes"]
    com = rot_info["com_ang"]
    rel = coords - com[None, :]
    total_mass_amu = float(rot_info["total_mass_amu"])
    is_atom = bool(rot_info["is_atom"])
    is_linear = bool(rot_info["is_linear"])

    # Exact mass-weighted Hessian and Eckart translational + rotational projector
    sqrt_m = np.sqrt(masses)
    inv_sqrt_m = np.repeat(1.0 / sqrt_m, 3)
    h_mw = hess_2d * inv_sqrt_m[:, None] * inv_sqrt_m[None, :]
    h_mw = 0.5 * (h_mw + h_mw.T)

    tr_cols: list[np.ndarray] = []
    for axis_idx in range(3):
        vec = np.zeros((n_atoms, 3), dtype=np.float64)
        vec[:, axis_idx] = sqrt_m
        tr_cols.append(vec.reshape(3 * n_atoms))
    for r_idx in range(3):
        axis_vec = axes[:, r_idx]
        cross = np.cross(axis_vec[None, :], rel) * sqrt_m[:, None]
        col = cross.reshape(3 * n_atoms)
        if float(np.linalg.norm(col)) > 1e-8:
            tr_cols.append(col)

    tr_mat = np.column_stack(tr_cols)
    u_full, s_vals, _ = np.linalg.svd(tr_mat, full_matrices=True)
    n_tr = int(np.sum(s_vals > 1e-8))
    q_vib = u_full[:, n_tr:]
    n_vib = int(q_vib.shape[1])

    if n_vib > 0:
        h_vib = q_vib.T @ h_mw @ q_vib
        h_vib = 0.5 * (h_vib + h_vib.T)
        eigvals, eigvecs_vib = np.linalg.eigh(h_vib)
        l_mw = q_vib @ eigvecs_vib  # (3N, n_vib), orthonormal columns
        l_cart = (inv_sqrt_m[:, None] * l_mw).T.reshape(n_vib, n_atoms, 3)
        freqs_cm1 = [
            float(HESS_EIG_TO_CM1 * math.sqrt(ev)) if ev >= 0.0 else float(-HESS_EIG_TO_CM1 * math.sqrt(-ev))
            for ev in eigvals
        ]
        n_imag = sum(1 for f in freqs_cm1 if f < -1e-3)
    else:
        l_cart = np.zeros((0, n_atoms, 3), dtype=np.float64)
        freqs_cm1 = []
        n_imag = 0

    # Exact CODATA 2018 RRHO thermochemistry
    kbt_j = BOLTZMANN_KB_J_K * temp_k
    m_kg = total_mass_amu * AMU_TO_KG
    q_trans = ((2.0 * math.pi * m_kg * kbt_j) / (PLANCK_H_JS * PLANCK_H_JS)) ** 1.5 * (kbt_j / press_pa)
    e_trans_j = 1.5 * kbt_j
    h_trans_j = 2.5 * kbt_j
    s_trans_jk = BOLTZMANN_KB_J_K * (math.log(q_trans) + 2.5)

    a_mhz, b_mhz, c_mhz = rot_info["rotational_constants_tuple_mhz"]
    if is_atom:
        e_rot_j = 0.0
        s_rot_jk = 0.0
    elif is_linear:
        if b_mhz is None or b_mhz <= 0.0:
            raise ValueError("Linear molecule has zero rotational constant B.")
        theta_r = (PLANCK_H_JS * (b_mhz * 1e6)) / BOLTZMANN_KB_J_K
        q_rot = temp_k / (float(sigma) * theta_r)
        e_rot_j = kbt_j
        s_rot_jk = BOLTZMANN_KB_J_K * (math.log(q_rot) + 1.0)
    else:
        assert a_mhz is not None and b_mhz is not None and c_mhz is not None
        theta_a = (PLANCK_H_JS * (a_mhz * 1e6)) / BOLTZMANN_KB_J_K
        theta_b = (PLANCK_H_JS * (b_mhz * 1e6)) / BOLTZMANN_KB_J_K
        theta_c = (PLANCK_H_JS * (c_mhz * 1e6)) / BOLTZMANN_KB_J_K
        q_rot = (math.sqrt(math.pi) / float(sigma)) * math.sqrt(
            (temp_k ** 3) / (theta_a * theta_b * theta_c)
        )
        e_rot_j = 1.5 * kbt_j
        s_rot_jk = BOLTZMANN_KB_J_K * (math.log(q_rot) + 1.5)

    s_elec_jk = BOLTZMANN_KB_J_K * math.log(float(spin_mult))

    zpe_j = 0.0
    e_vib_therm_j = 0.0
    s_vib_jk = 0.0
    for nu in freqs_cm1:
        if nu <= 1e-3:
            continue
        h_nu_j = PLANCK_H_JS * SPEED_OF_LIGHT_M_S * 100.0 * nu
        zpe_j += 0.5 * h_nu_j
        x_val = h_nu_j / kbt_j
        if x_val < 700.0:
            ex = math.exp(x_val)
            e_vib_therm_j += h_nu_j / (ex - 1.0)
            s_vib_jk += BOLTZMANN_KB_J_K * (x_val / (ex - 1.0) - math.log1p(-math.exp(-x_val)))

    e_elec = float(electronic_energy_hartree)
    zpe_eh = zpe_j / HARTREE_TO_JOULE
    e0_eh = e_elec + zpe_eh
    e_therm_corr_eh = (e_trans_j + e_rot_j + zpe_j + e_vib_therm_j) / HARTREE_TO_JOULE
    h_corr_eh = (h_trans_j + e_rot_j + zpe_j + e_vib_therm_j) / HARTREE_TO_JOULE
    s_tot_eh_k = (s_elec_jk + s_trans_jk + s_rot_jk + s_vib_jk) / HARTREE_TO_JOULE
    enthalpy_eh = e_elec + h_corr_eh
    gibbs_eh = enthalpy_eh - temp_k * s_tot_eh_k

    ir_intensities: list[float] | None = None
    ir_modes: list[dict[str, float]] | None = None
    if dipole_deriv_au_bohr is not None:
        dip_au = np.asarray(dipole_deriv_au_bohr, dtype=np.float64)
        scale_au_to_deb_ang = DEBYE_PER_AU_DIPOLE / BOHR_TO_ANGSTROM
        if dip_au.shape == (3, 3 * n_atoms):
            dip_deb_ang = dip_au * scale_au_to_deb_ang
        elif dip_au.shape == (n_atoms, 3, 3):
            dip_deb_ang = np.transpose(dip_au, (2, 0, 1)) * scale_au_to_deb_ang
        elif dip_au.shape == (3, n_atoms, 3):
            dip_deb_ang = dip_au * scale_au_to_deb_ang
        elif dip_au.shape == (3 * n_atoms, 3):
            dip_deb_ang = dip_au.T * scale_au_to_deb_ang
        else:
            raise ValueError(
                f"dipole_deriv_au_bohr must have shape (3, {3 * n_atoms}), ({n_atoms}, 3, 3), "
                f"(3, {n_atoms}, 3), or ({3 * n_atoms}, 3); got {dip_au.shape}."
            )
        ir_intensities = ir_intensities_from_dipole_derivatives(dip_deb_ang, l_cart, masses)
        ir_modes = [
            {"wavenumber_cm1": float(w), "intensity_km_mol": float(inten)}
            for w, inten in zip(freqs_cm1, ir_intensities)
        ]

    return {
        "frequencies_cm1": freqs_cm1,
        "n_imaginary": int(n_imag),
        "n_imaginary_modes": int(n_imag),
        "zpe_hartree": float(zpe_eh),
        "e0_hartree": float(e0_eh),
        "thermal_energy_corr_hartree": float(e_therm_corr_eh),
        "enthalpy_corr_hartree": float(h_corr_eh),
        "enthalpy_298_hartree": float(enthalpy_eh),
        "entropy_298_hartree_per_k": float(s_tot_eh_k),
        "gibbs_298_hartree": float(gibbs_eh),
        "g_298_hartree": float(gibbs_eh),
        "delta_g_298_hartree": float(gibbs_eh),
        "temperature_k": float(temp_k),
        "pressure_pa": float(press_pa),
        "symmetry_number": int(sigma),
        "spin_multiplicity": int(spin_mult),
        "rotational_constants_mhz": dict(rot_info["rotational_constants_mhz"]),
        "moments_of_inertia_amu_a2": list(rot_info["moments_of_inertia_amu_a2"]),
        "total_mass_amu": float(total_mass_amu),
        "is_linear": bool(is_linear),
        "normal_modes_cart": l_cart,
        "ir_intensities_km_mol": ir_intensities,
        "ir_modes": ir_modes,
        "masses_amu": [float(m) for m in masses],
        "isotope_masses_applied_to_physics": True,
    }


def compute_ir_intensities_km_mol(
    mol: Any,
    mf: Any,
    *,
    hess_raw: Any | None = None,
    normal_modes_cart: Any | None = None,
    masses_amu: Sequence[float] | None = None,
    fd_step_ang: float = 0.005,
    temperature_k: float = 298.15,
    pressure_pa: float = 101325.0,
    symmetry_number: int = 1,
) -> dict[str, Any]:
    """Compute isotope-mass-aware harmonic frequencies, RRHO thermochemistry, rotational constants, and IR intensities (km/mol).

    Never fabricates intensity=1.0: performs genuine PySCF Hessian + dipole-derivative evaluation
    via analytic `dipder` or central finite-difference displacements along each isotope-mass-weighted
    normal mode, returning full isotope-consistent harmonic, thermochemical, rotational, and IR outputs.
    """
    _require_numpy()
    import conformers  # noqa: E402

    masses = (
        np.asarray(masses_amu, dtype=np.float64)
        if masses_amu is not None
        else np.asarray(conformers.get_monoisotopic_masses_amu(mol), dtype=np.float64)
    )
    n_atoms = int(mol.natm)
    eq_coords_ang = np.asarray(mol.atom_coords(unit="Angstrom"), dtype=np.float64)
    symbols = [mol.atom_symbol(i) for i in range(n_atoms)]
    if hess_raw is None:
        hess_raw, _ = conformers.compute_validated_pyscf_hessian(mf, enforce_asr=True)

    thermo_out = recompute_isotope_harmonic_and_thermo(
        symbols,
        eq_coords_ang,
        hess_raw,
        float(mf.e_tot),
        masses,
        temperature_k=temperature_k,
        pressure_pa=pressure_pa,
        symmetry_number=symmetry_number,
        spin_multiplicity=int(getattr(mol, "spin", 0)) + 1,
    )
    freqs_cm1 = list(thermo_out["frequencies_cm1"])

    if normal_modes_cart is None:
        modes_3d = np.asarray(thermo_out["normal_modes_cart"], dtype=np.float64)
    else:
        nm_arr = np.asarray(normal_modes_cart, dtype=np.float64)
        modes_3d = nm_arr.reshape(-1, n_atoms, 3) if nm_arr.ndim == 2 else nm_arr

    # Project equilibrium dipole onto the exact isotope-mass principal-axis frame
    dm0 = mf.make_rdm1()
    dip_pa_list: list[float] | None = None
    try:
        dip_cart = np.asarray(
            mf.dip_moment(mol=mol, dm=dm0, unit="Debye", verbose=0),
            dtype=np.float64,
        )
        rot_axes = compute_rotational_constants_and_axes_from_masses(eq_coords_ang, masses)["principal_axes"]
        dip_pa = rot_axes.T @ dip_cart
        dip_pa_list = [float(x) for x in dip_pa]
    except (AttributeError, NotImplementedError, RuntimeError, TypeError, ValueError):
        dip_pa_list = None

    def _package_result(ints: list[float], method_tag: str) -> dict[str, Any]:
        ir_modes = [
            {"wavenumber_cm1": float(w), "intensity_km_mol": float(inten)}
            for w, inten in zip(freqs_cm1, ints)
        ]
        return {
            "ir_intensities_km_mol": ints,
            "ir_modes": ir_modes,
            "ir_intensity_method": method_tag,
            "frequencies_cm1": freqs_cm1,
            "n_imaginary": int(thermo_out["n_imaginary"]),
            "n_imaginary_modes": int(thermo_out["n_imaginary_modes"]),
            "zpe_hartree": float(thermo_out["zpe_hartree"]),
            "e0_hartree": float(thermo_out["e0_hartree"]),
            "enthalpy_298_hartree": float(thermo_out["enthalpy_298_hartree"]),
            "entropy_298_hartree_per_k": float(thermo_out["entropy_298_hartree_per_k"]),
            "gibbs_298_hartree": float(thermo_out["gibbs_298_hartree"]),
            "g_298_hartree": float(thermo_out["g_298_hartree"]),
            "delta_g_298_hartree": float(thermo_out["delta_g_298_hartree"]),
            "rotational_constants_mhz": dict(thermo_out["rotational_constants_mhz"]),
            "dipole_principal_axes_debye": dip_pa_list,
            "masses_amu": list(thermo_out["masses_amu"]),
            "isotope_masses_applied_to_physics": True,
        }

    # 1. Try analytic PySCF Hessian dipole derivative (`dipder` / `make_dipder`) if available
    try:
        hobj = mf.Hessian()
        dipder_fn = getattr(hobj, "dipder", None) or getattr(hobj, "make_dipder", None)
        if callable(dipder_fn):
            dip_au = np.asarray(dipder_fn(), dtype=np.float64)
            # PySCF dipder is typically (N_atoms, 3_cart, 3_dip) in a.u. (e * bohr / bohr = e)
            if dip_au.shape == (n_atoms, 3, 3):
                dip_deb_ang = np.transpose(dip_au, (2, 0, 1)) * (DEBYE_PER_AU_DIPOLE / BOHR_TO_ANGSTROM)
            elif dip_au.shape == (3, n_atoms, 3):
                dip_deb_ang = dip_au * (DEBYE_PER_AU_DIPOLE / BOHR_TO_ANGSTROM)
            elif dip_au.shape == (3, 3 * n_atoms):
                dip_deb_ang = dip_au * (DEBYE_PER_AU_DIPOLE / BOHR_TO_ANGSTROM)
            else:
                dip_deb_ang = None
            if dip_deb_ang is not None and np.all(np.isfinite(dip_deb_ang)):
                ints = ir_intensities_from_dipole_derivatives(dip_deb_ang, modes_3d, masses)
                return _package_result(ints, "pyscf_analytic_dipder")
    except (AttributeError, NotImplementedError, RuntimeError, TypeError, ValueError):
        dip_deb_ang = None

    # 2. Central finite-difference dipole derivative along mass-weighted normal modes (exact, universal)
    m_rep = np.repeat(masses, 3)
    h_step = float(fd_step_ang)
    intensities_fd: list[float] = []

    def _eval_dipole_debye(coords_ang: np.ndarray) -> np.ndarray:
        mol_d = mol.copy()
        mol_d.set_geom_([(s, c.tolist()) for s, c in zip(symbols, coords_ang)], unit="Angstrom")
        mf_d = mf.copy()
        mf_d.mol = mol_d
        mf_d.verbose = 0
        mf_d.kernel(dm0=dm0)
        if not mf_d.converged:
            mf_d.kernel()
        dip_vec = np.asarray(mf_d.dip_moment(mol=mol_d, dm=mf_d.make_rdm1(), unit="Debye", verbose=0), dtype=np.float64)
        return dip_vec

    for k in range(modes_3d.shape[0]):
        vec = modes_3d[k].reshape(3 * n_atoms)
        mw_norm = math.sqrt(float(np.sum(m_rep * vec * vec)))
        if mw_norm <= 1e-15:
            intensities_fd.append(0.0)
            continue
        q_cart_ang = (vec / mw_norm).reshape(n_atoms, 3)  # units: amu^(-1/2)
        max_disp = float(np.max(np.abs(q_cart_ang)))
        dq = h_step / max(max_disp, 1e-6)  # ensures max Cartesian displacement == fd_step_ang
        mu_plus = _eval_dipole_debye(eq_coords_ang + dq * q_cart_ang)
        mu_minus = _eval_dipole_debye(eq_coords_ang - dq * q_cart_ang)
        dmu_dq = (mu_plus - mu_minus) / (2.0 * dq)  # Debye / (Angstrom * sqrt(amu))
        intensities_fd.append(
            float(max(0.0, DIPOLE_DERIV_DEBYE_ANG_SQRT_AMU_TO_KM_MOL * float(np.dot(dmu_dq, dmu_dq))))
        )

    return _package_result(intensities_fd, "pyscf_normal_mode_fd_dipole")
