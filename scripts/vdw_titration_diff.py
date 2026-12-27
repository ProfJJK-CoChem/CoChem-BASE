#!/usr/bin/env python3
"""Week 10/11 1:1 Non-Covalent Complexation & Counterpoise BSSE Difference Analyzer.

CHEM 312 Module 3 (Tennessee Tech University) — Analyzes 1:1 van der Waals /
hydrogen-bonded complexes (e.g., monomer...H2O, monomer...CO2) by combining:
  1. Computed monomer and 1:1 dimer harmonic/IR JSON artifacts (extracting the
     diagnostic carbonyl C=O stretch shift Delta_nu(C=O) = nu_dimer - nu_monomer).
  2. Boys-Bernardi counterpoise BSSE JSON (compatible with
     `.github/workflows/04_crest_nci_dimer_bsse.yml` `bsse_counterpoise.json`),
     computing exact raw binding energy Delta E_raw, counterpoise-corrected
     binding energy Delta E_CP = E_AB(AB) - E_A(AB) - E_B(AB), and BSSE magnitude.
  3. Optional experimental ATR-FTIR titration CSV spectra (optionally KK-corrected).
     Whenever experimental spectra are not supplied, experimental slots are
     explicitly marked "PENDING" — never fabricated or interpolated.

Exports CSV summary, Markdown report, and SHA-256 provenance JSON.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

try:
    import numpy as np
except ImportError:  # pragma: no cover - stdlib-only preflight environments
    np = None  # type: ignore[assignment]

HARTREE_TO_KCAL_MOL = 627.5094740631
HARTREE_TO_KJ_MOL = 2625.4996394799
DEFAULT_BSSE_BASIS = "def2-TZVPD"
DEFAULT_MAX_REFINE_CONFORMERS = 3


def validate_bsse_solvation_gate(solvation: str | None) -> str:
    """Block continuum solvation (`pcm`/`ddcosmo`) during ghost-atom Boys-Bernardi counterpoise BSSE.

    Ghost atoms deform the implicit solvent cavity surface between dimer and monomer DCBS legs,
    making continuum-solvated ghost-atom counterpoise BSSE physically ill-defined.
    """
    solv = (solvation or "gas").strip().lower()
    if solv != "gas":
        raise ValueError(
            f"Continuum solvation ({solvation!r}) is forbidden during ghost-atom Boys-Bernardi "
            "counterpoise BSSE (ghost basis functions distort the solvent cavity); require solvation='gas'."
        )
    return solv


def _atomic_number(symbol: str) -> int:
    try:
        from pyscf.data import elements as pyscf_elements  # type: ignore[import-not-found]

        z = int(pyscf_elements.charge(symbol))
        if z > 0:
            return z
    except Exception:
        pass
    try:
        from handoff import V2_ALLOWED_ELEMENTS  # type: ignore[import-not-found]

        if symbol in V2_ALLOWED_ELEMENTS:
            return int(V2_ALLOWED_ELEMENTS[symbol])
    except Exception:
        pass
    try:
        from student.handoff import V2_ALLOWED_ELEMENTS  # type: ignore[import-not-found]

        if symbol in V2_ALLOWED_ELEMENTS:
            return int(V2_ALLOWED_ELEMENTS[symbol])
    except Exception:
        pass
    try:
        from mendeleev import element as mendeleev_element  # type: ignore[import-not-found]

        return int(mendeleev_element(symbol).atomic_number)
    except Exception as exc:
        raise ValueError(f"Unable to resolve atomic number for element {symbol!r}") from exc


def validate_fragment_spin_parity(
    symbols: Sequence[str],
    charge: int,
    multiplicity: int,
    *,
    label: str = "fragment",
) -> int:
    """Validate fragment electron count and spin parity fail-closed, returning PySCF spin = mult - 1."""
    if not symbols:
        raise ValueError(f"{label} must contain at least one atom.")
    if isinstance(charge, bool) or not isinstance(charge, int):
        raise ValueError(f"{label} charge must be an integer, got {charge!r}")
    if isinstance(multiplicity, bool) or not isinstance(multiplicity, int) or multiplicity < 1:
        raise ValueError(f"{label} multiplicity must be an integer >= 1, got {multiplicity!r}")
    spin = int(multiplicity) - 1
    n_electrons = sum(_atomic_number(sym) for sym in symbols) - int(charge)
    if n_electrons < 1 or n_electrons < spin:
        raise ValueError(
            f"Unphysical electron count for {label}: n_electrons={n_electrons}, "
            f"charge={charge}, multiplicity={multiplicity} (spin={spin})."
        )
    if (n_electrons % 2) != (spin % 2):
        raise ValueError(
            f"Electron parity mismatch for {label}: n_electrons={n_electrons} is incompatible "
            f"with charge={charge}, multiplicity={multiplicity} (spin={spin})."
        )
    return spin


def validate_dimer_fragment_states(
    symbols_a: Sequence[str],
    charge_a: int,
    mult_a: int,
    symbols_b: Sequence[str],
    charge_b: int,
    mult_b: int,
    total_charge: int,
    total_mult: int,
) -> tuple[int, int, int]:
    """Validate dimer and monomer charge/spin conservation and electron parity; return (spin_ab, spin_a, spin_b)."""
    if int(charge_a) + int(charge_b) != int(total_charge):
        raise ValueError(
            f"monomer_a_charge ({charge_a}) + monomer_b_charge ({charge_b}) "
            f"must equal total dimer charge ({total_charge})."
        )
    spin_a = validate_fragment_spin_parity(symbols_a, charge_a, mult_a, label="monomer_a")
    spin_b = validate_fragment_spin_parity(symbols_b, charge_b, mult_b, label="monomer_b")
    spin_ab = validate_fragment_spin_parity(
        list(symbols_a) + list(symbols_b),
        total_charge,
        total_mult,
        label="dimer",
    )
    if not (abs(spin_a - spin_b) <= spin_ab <= spin_a + spin_b) or ((spin_a + spin_b - spin_ab) % 2 != 0):
        raise ValueError(
            f"Incompatible spin coupling: monomer_a mult={mult_a} (2S={spin_a}) + "
            f"monomer_b mult={mult_b} (2S={spin_b}) cannot couple to dimer mult={total_mult} (2S={spin_ab})."
        )
    return spin_ab, spin_a, spin_b


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def compute_counterpoise_bsse(bsse_data: Mapping[str, Any]) -> dict[str, Any]:
    """Compute exact Boys-Bernardi counterpoise BSSE vertical interaction & deformation-corrected binding energetics.

    Enforces gas-phase-only solvation gate (`validate_bsse_solvation_gate`).
    Accepts field names produced by `.github/workflows/04_crest_nci_dimer_bsse.yml`:
      e_dimer_hartree, e_monomer_a_hartree, e_monomer_b_hartree,
      e_monomer_a_dcbs_hartree, e_monomer_b_dcbs_hartree
    plus optional relaxed isolated monomer energies (`e_monomer_a_relaxed_hartree`,
    `e_monomer_b_relaxed_hartree`) or explicit deformation energies (`delta_e_def_a_hartree`,
    `delta_e_def_b_hartree`) to compute `delta_e_bind_cp = delta_e_int_cp + delta_e_def_total`.
    """
    solv = validate_bsse_solvation_gate(bsse_data.get("solvation", "gas"))

    def _pick(keys: Sequence[str], label: str) -> float:
        for key in keys:
            if key in bsse_data and bsse_data[key] is not None:
                val = float(bsse_data[key])
                if not math.isfinite(val):
                    raise ValueError(f"Non-finite energy for {label} ({key})")
                return val
        raise KeyError(f"Missing required energy key for {label}: expected one of {keys}")

    def _pick_opt(keys: Sequence[str], label: str) -> float | None:
        for key in keys:
            if key in bsse_data and bsse_data[key] is not None:
                val = float(bsse_data[key])
                if not math.isfinite(val):
                    raise ValueError(f"Non-finite energy for {label} ({key})")
                return val
        return None

    e_ab = _pick(("e_dimer_hartree", "E_AB", "e_ab_hartree"), "E_AB(AB)")
    e_a_mon = _pick(("e_monomer_a_hartree", "E_A", "e_a_hartree"), "E_A*(A)")
    e_b_mon = _pick(("e_monomer_b_hartree", "E_B", "e_b_hartree"), "E_B*(B)")
    e_a_dcbs = _pick(("e_monomer_a_dcbs_hartree", "E_A_AB", "e_a_ab_hartree"), "E_A*(AB)")
    e_b_dcbs = _pick(("e_monomer_b_dcbs_hartree", "E_B_AB", "e_b_ab_hartree"), "E_B*(AB)")

    delta_e_raw_eh = e_ab - (e_a_mon + e_b_mon)
    delta_e_int_cp_eh = e_ab - (e_a_dcbs + e_b_dcbs)
    bsse_eh = delta_e_int_cp_eh - delta_e_raw_eh

    e_a_rel = _pick_opt(("e_monomer_a_relaxed_hartree", "E_A_rel", "e_a_relaxed_hartree"), "E_A^0(A)")
    e_b_rel = _pick_opt(("e_monomer_b_relaxed_hartree", "E_B_rel", "e_b_relaxed_hartree"), "E_B^0(B)")
    def_a_eh = (
        e_a_mon - e_a_rel
        if e_a_rel is not None
        else _pick_opt(("delta_e_def_a_hartree", "delta_e_def_a"), "Delta_E_def_A")
    )
    def_b_eh = (
        e_b_mon - e_b_rel
        if e_b_rel is not None
        else _pick_opt(("delta_e_def_b_hartree", "delta_e_def_b"), "Delta_E_def_B")
    )

    if def_a_eh is not None and def_b_eh is not None:
        def_tot_eh: float | None = def_a_eh + def_b_eh
        bind_cp_eh: float | None = delta_e_int_cp_eh + def_tot_eh
    else:
        def_tot_eh = None
        bind_cp_eh = None

    return {
        "status": "COMPUTED",
        "method": bsse_data.get("method"),
        "basis": bsse_data.get("basis"),
        "solvation": solv,
        "solvent_name": None,
        "e_dimer_hartree": e_ab,
        "e_monomer_a_hartree": e_a_mon,
        "e_monomer_b_hartree": e_b_mon,
        "e_monomer_a_dcbs_hartree": e_a_dcbs,
        "e_monomer_b_dcbs_hartree": e_b_dcbs,
        "e_monomer_a_relaxed_hartree": e_a_rel,
        "e_monomer_b_relaxed_hartree": e_b_rel,
        "delta_e_raw_hartree": delta_e_raw_eh,
        "delta_e_cp_hartree": delta_e_int_cp_eh,
        "delta_e_int_cp_hartree": delta_e_int_cp_eh,
        "bsse_hartree": bsse_eh,
        "delta_e_def_a_hartree": def_a_eh,
        "delta_e_def_b_hartree": def_b_eh,
        "delta_e_def_total_hartree": def_tot_eh,
        "delta_e_bind_cp_hartree": bind_cp_eh,
        "delta_e_raw_kcal_mol": delta_e_raw_eh * HARTREE_TO_KCAL_MOL,
        "delta_e_cp_kcal_mol": delta_e_int_cp_eh * HARTREE_TO_KCAL_MOL,
        "delta_e_int_cp_kcal_mol": delta_e_int_cp_eh * HARTREE_TO_KCAL_MOL,
        "bsse_kcal_mol": bsse_eh * HARTREE_TO_KCAL_MOL,
        "delta_e_def_a_kcal_mol": def_a_eh * HARTREE_TO_KCAL_MOL if def_a_eh is not None else None,
        "delta_e_def_b_kcal_mol": def_b_eh * HARTREE_TO_KCAL_MOL if def_b_eh is not None else None,
        "delta_e_def_total_kcal_mol": def_tot_eh * HARTREE_TO_KCAL_MOL if def_tot_eh is not None else None,
        "delta_e_bind_cp_kcal_mol": bind_cp_eh * HARTREE_TO_KCAL_MOL if bind_cp_eh is not None else None,
        "delta_e_raw_kj_mol": delta_e_raw_eh * HARTREE_TO_KJ_MOL,
        "delta_e_cp_kj_mol": delta_e_int_cp_eh * HARTREE_TO_KJ_MOL,
        "delta_e_int_cp_kj_mol": delta_e_int_cp_eh * HARTREE_TO_KJ_MOL,
        "bsse_kj_mol": bsse_eh * HARTREE_TO_KJ_MOL,
        "delta_e_bind_cp_kj_mol": bind_cp_eh * HARTREE_TO_KJ_MOL if bind_cp_eh is not None else None,
    }


def run_pyscf_counterpoise_bsse(
    atoms_a: Sequence[tuple[str, Sequence[float]]],
    atoms_b: Sequence[tuple[str, Sequence[float]]],
    *,
    charge_a: int = 0,
    mult_a: int = 1,
    charge_b: int = 0,
    mult_b: int = 1,
    total_charge: int | None = None,
    total_mult: int | None = None,
    method: str = "wB97M-V",
    basis: str = DEFAULT_BSSE_BASIS,
    opt_method: str | None = "r2SCAN-D4",
    opt_basis: str | None = None,
    solvation: str = "gas",
    grid_level: int = 4,
    nlcgrid_level: int = 2,
    optimize_monomers: bool = True,
    cores: int = 4,
    work_dir: Path | None = None,
    pyscf_log_path: Path | None = None,
) -> dict[str, Any]:
    """Execute gas-phase Boys-Bernardi CP BSSE with explicit fragment spins and monomer deformation energies.

    Enforces:
      - Strict gas-phase solvation gate (raises `ValueError` for `pcm`/`ddcosmo`).
      - Real fragment spins `spin = mult - 1` on every monomer and ghost-DCBS leg (never hardcoded `spin=0`).
      - Fail-closed electron parity and spin-coupling validation on dimer and monomers.
      - Explicit `grids.level = 4`, `nlcgrids.level = 2`.
      - Monomer deformation energies (`delta_e_def_a`, `delta_e_def_b`, `delta_e_def_total`)
        and total CP binding energy `delta_e_bind_cp = delta_e_int_cp + delta_e_def_total`.
    """
    import sys
    import tempfile

    solv = validate_bsse_solvation_gate(solvation)
    eff_total_q = int(charge_a) + int(charge_b) if total_charge is None else int(total_charge)
    eff_total_m = (int(mult_a) + int(mult_b) - 1) if total_mult is None else int(total_mult)

    syms_a = [str(s) for s, _ in atoms_a]
    syms_b = [str(s) for s, _ in atoms_b]
    spin_ab, spin_a, spin_b = validate_dimer_fragment_states(
        syms_a,
        int(charge_a),
        int(mult_a),
        syms_b,
        int(charge_b),
        int(mult_b),
        eff_total_q,
        eff_total_m,
    )

    repo_root = Path(__file__).resolve().parents[1]
    if str(repo_root / "student") not in sys.path:
        sys.path.insert(0, str(repo_root / "student"))
    import conformers  # noqa: E402
    from pyscf import gto, lib  # noqa: E402

    method_spec, basis_label = conformers.normalize_method_and_basis(method, basis)
    lib.num_threads(max(1, int(cores)))

    atoms_a_norm = [(str(s), [float(x) for x in c]) for s, c in atoms_a]
    atoms_b_norm = [(str(s), [float(x) for x in c]) for s, c in atoms_b]
    atoms_all = atoms_a_norm + atoms_b_norm
    ghost_b = [(f"X-{s}", c) for s, c in atoms_b_norm]
    ghost_a = [(f"X-{s}", c) for s, c in atoms_a_norm]

    tmp_ctx = tempfile.TemporaryDirectory() if work_dir is None else None
    run_work = Path(tmp_ctx.name) if tmp_ctx is not None else Path(work_dir)
    run_work.mkdir(parents=True, exist_ok=True)

    try:
        def _sp_leg(
            atom_list: Sequence[tuple[str, Sequence[float]]],
            q_leg: int,
            spin_leg: int,
            leg_name: str,
        ) -> tuple[float, dict[str, Any] | None]:
            leg_log = run_work / f"pyscf_{leg_name}.log"
            mol = gto.M(
                atom=list(atom_list),
                unit="Angstrom",
                basis=basis_label,
                charge=int(q_leg),
                spin=int(spin_leg),
                verbose=4,
                output=str(leg_log),
            )
            mf = conformers._build_pyscf_mf(
                mol,
                method_spec,
                solvation=solv,
                solvent_name=None,
                grid_level=int(grid_level),
                nlcgrid_level=int(nlcgrid_level),
            )
            e_val = float(mf.kernel())
            if not mf.converged or not math.isfinite(e_val):
                raise RuntimeError(f"PySCF SCF failed to converge during counterpoise BSSE leg {leg_name}")
            rot_dip = conformers.compute_rotational_and_dipole_properties(mol, mf) if leg_name == "dimer" else None
            if pyscf_log_path is not None and leg_log.is_file():
                with pyscf_log_path.open("a", encoding="utf-8") as out_fh:
                    out_fh.write(f"\n=== Counterpoise BSSE Leg: {leg_name} (Q={q_leg}, spin={spin_leg}) ===\n")
                    out_fh.write(leg_log.read_text(encoding="utf-8", errors="replace"))
            return e_val, rot_dip

        e_ab, dimer_props = _sp_leg(atoms_all, eff_total_q, spin_ab, "dimer")
        e_a_mon, _ = _sp_leg(atoms_a_norm, int(charge_a), spin_a, "monomer_a")
        e_b_mon, _ = _sp_leg(atoms_b_norm, int(charge_b), spin_b, "monomer_b")
        e_a_dcbs, _ = _sp_leg(atoms_a_norm + ghost_b, int(charge_a), spin_a, "monomer_a_dcbs")
        e_b_dcbs, _ = _sp_leg(ghost_a + atoms_b_norm, int(charge_b), spin_b, "monomer_b_dcbs")

        e_a_rel: float | None = None
        e_b_rel: float | None = None
        if optimize_monomers:
            opt_method_label = opt_method if (opt_method and opt_method.strip().lower() != "none") else method_spec["label"]
            mon_opt_basis_req = opt_basis if (opt_basis and opt_basis.strip()) else basis_label
            opt_spec, mon_opt_basis_label = conformers.normalize_method_and_basis(opt_method_label, mon_opt_basis_req)
            from pyscf.geomopt import geometric_solver  # noqa: E402

            def _relax_monomer(
                atom_list: list[tuple[str, list[float]]],
                q_m: int,
                spin_m: int,
                tag: str,
                e_vertical: float,
            ) -> float:
                if len(atom_list) <= 1:
                    return e_vertical
                opt_log = run_work / f"pyscf_{tag}_opt.log"
                mol_m = gto.M(
                    atom=atom_list,
                    unit="Angstrom",
                    basis=mon_opt_basis_label,
                    charge=int(q_m),
                    spin=int(spin_m),
                    verbose=4,
                    output=str(opt_log),
                )
                mf_m = conformers._build_pyscf_mf(
                    mol_m,
                    opt_spec,
                    solvation=solv,
                    solvent_name=None,
                    grid_level=int(grid_level),
                    nlcgrid_level=int(nlcgrid_level),
                )
                conv, opt_mol = geometric_solver.kernel(mf_m, maxsteps=80, assert_convergence=True)
                if not conv:
                    raise RuntimeError(f"Isolated monomer optimization failed to converge for {tag}")
                rel_coords = opt_mol.atom_coords(unit="Angstrom").tolist()
                rel_atoms = [(s, c) for (s, _), c in zip(atom_list, rel_coords)]
                e_rel, _ = _sp_leg(rel_atoms, q_m, spin_m, f"{tag}_relaxed")
                return e_rel

            e_a_rel = _relax_monomer(atoms_a_norm, int(charge_a), spin_a, "monomer_a", e_a_mon)
            e_b_rel = _relax_monomer(atoms_b_norm, int(charge_b), spin_b, "monomer_b", e_b_mon)

        raw_totals: dict[str, Any] = {
            "method": method_spec["label"],
            "basis": basis_label,
            "solvation": solv,
            "solvent_name": None,
            "grid_level": int(grid_level),
            "nlcgrid_level": int(nlcgrid_level) if method_spec.get("nlc") else None,
            "charge_dimer": eff_total_q,
            "multiplicity_dimer": eff_total_m,
            "charge_a": int(charge_a),
            "multiplicity_a": int(mult_a),
            "spin_a": spin_a,
            "charge_b": int(charge_b),
            "multiplicity_b": int(mult_b),
            "spin_b": spin_b,
            "e_dimer_hartree": e_ab,
            "e_monomer_a_hartree": e_a_mon,
            "e_monomer_b_hartree": e_b_mon,
            "e_monomer_a_dcbs_hartree": e_a_dcbs,
            "e_monomer_b_dcbs_hartree": e_b_dcbs,
            "e_monomer_a_relaxed_hartree": e_a_rel,
            "e_monomer_b_relaxed_hartree": e_b_rel,
        }
        computed = compute_counterpoise_bsse(raw_totals)
        return {
            **raw_totals,
            **computed,
            "e_int_raw_kcal_mol": computed["delta_e_raw_kcal_mol"],
            "e_int_counterpoise_kcal_mol": computed["delta_e_int_cp_kcal_mol"],
            "bsse_correction_kcal_mol": computed["bsse_kcal_mol"],
            "delta_e_def_a": computed["delta_e_def_a_kcal_mol"],
            "delta_e_def_b": computed["delta_e_def_b_kcal_mol"],
            "delta_e_def_total": computed["delta_e_def_total_kcal_mol"],
            "delta_e_int_cp": computed["delta_e_int_cp_kcal_mol"],
            "delta_e_bind_cp": computed["delta_e_bind_cp_kcal_mol"],
            **(dimer_props or {}),
        }
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def refine_and_select_dimer_conformer(
    ensemble_frames: Sequence[Mapping[str, Any]],
    *,
    charge: int,
    multiplicity: int,
    opt_method: str,
    basis: str,
    max_refine: int = DEFAULT_MAX_REFINE_CONFORMERS,
    grid_level: int = 4,
    nlcgrid_level: int = 2,
    cores: int = 4,
    work_dir: Path,
    require_true_minimum: bool = True,
) -> dict[str, Any]:
    """Refine top-K CREST dimer conformers with PySCF and verify N_imag == 0 harmonic minima."""
    import sys

    if not ensemble_frames:
        raise ValueError("Cannot refine empty CREST dimer ensemble.")
    k_cap = max(1, int(max_refine))

    repo_root = Path(__file__).resolve().parents[1]
    if str(repo_root / "student") not in sys.path:
        sys.path.insert(0, str(repo_root / "student"))
    import conformers  # noqa: E402

    selected = list(ensemble_frames)[:k_cap]
    per_conf: list[tuple[int, Path, dict[str, Any]]] = []
    candidates_summary: list[dict[str, Any]] = []
    for idx, frame in enumerate(selected):
        cdir = work_dir / f"dimer_conf_{idx + 1:02d}"
        cdir.mkdir(parents=True, exist_ok=True)
        summary = conformers.refine_with_pyscf(
            dict(frame),
            cdir,
            charge=int(charge),
            multiplicity=int(multiplicity),
            method=opt_method,
            basis=basis,
            solvation="gas",
            solvent_name=None,
            grid_level=int(grid_level),
            nlcgrid_level=int(nlcgrid_level),
            run_frequencies=True,
            cores=int(cores),
        )
        per_conf.append((idx, cdir, summary))
        candidates_summary.append(
            {
                "conformer_index": idx + 1,
                "energy_hartree": summary["energy_hartree"],
                "g_298_hartree": summary.get("g_298_hartree"),
                "n_imaginary_modes": summary["n_imaginary_modes"],
                "saddle_escape_attempted": summary.get("saddle_escape_attempted", False),
                "saddle_escape_succeeded": summary.get("saddle_escape_succeeded", False),
            }
        )

    best_idx, best_dir, best_summary = conformers.select_winner_conformer(
        per_conf,
        require_verified_minimum=require_true_minimum,
    )
    from student import handoff  # noqa: E402

    best_frame = handoff.read_input(best_dir / "refined.xyz", charge=int(charge), multiplicity=int(multiplicity))
    return {
        "winner_index": best_idx + 1,
        "winner_dir": str(best_dir),
        "winner_frame": best_frame,
        "winner_summary": best_summary,
        "refined_count": len(per_conf),
        "candidates": candidates_summary,
    }


class MissingIRIntensityError(ValueError):
    """Raised when IR intensities are absent/non-finite and peak ranking cannot proceed honestly."""


def _coerce_optional_finite_float(raw: Any) -> float | None:
    """Parse an optional finite float without fabricating fallback values."""
    if raw is None:
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def _extract_ir_modes(payload: Mapping[str, Any]) -> list[dict[str, float | None]]:
    """Extract (wavenumber_cm1, intensity_km_mol) pairs from harmonic/IR JSON without fabricating 1.0."""
    modes: list[dict[str, float | None]] = []
    if isinstance(payload.get("ir_modes"), list):
        for item in payload["ir_modes"]:
            if isinstance(item, Mapping) and "wavenumber_cm1" in item:
                raw_int = item.get("intensity_km_mol") if "intensity_km_mol" in item else item.get("intensity")
                modes.append(
                    {
                        "wavenumber_cm1": float(item["wavenumber_cm1"]),
                        "intensity": _coerce_optional_finite_float(raw_int),
                    }
                )
    elif isinstance(payload.get("modes"), list):
        for item in payload["modes"]:
            if isinstance(item, Mapping):
                nu = item.get("wavenumber_cm1", item.get("freq_cm1", item.get("frequency_cm1")))
                if nu is not None:
                    raw_int = item.get("intensity_km_mol") if "intensity_km_mol" in item else item.get("intensity")
                    modes.append(
                        {
                            "wavenumber_cm1": float(nu),
                            "intensity": _coerce_optional_finite_float(raw_int),
                        }
                    )
    else:
        freqs = payload.get("frequencies_cm1", payload.get("harmonic_cm1"))
        ints = payload.get("ir_intensities_km_mol", payload.get("intensities"))
        if isinstance(freqs, list):
            for idx, val in enumerate(freqs):
                nu = float(val)
                raw_int = ints[idx] if isinstance(ints, list) and idx < len(ints) else None
                modes.append({"wavenumber_cm1": nu, "intensity": _coerce_optional_finite_float(raw_int)})
    return modes


def select_co_band(
    modes: Sequence[Mapping[str, float | None]],
    *,
    window: tuple[float, float] = (1650.0, 1850.0),
    allow_frequency_window_fallback: bool = False,
) -> dict[str, Any] | None:
    """Identify the strongest IR-active mode inside the diagnostic C=O stretch window.

    Fails closed (`MissingIRIntensityError`, a `ValueError` subclass) by default whenever IR
    intensities are missing/None/non-finite for candidate mode(s) in the C=O window — never
    substitutes a fabricated intensity (`1.0` or `0.0`). When `allow_frequency_window_fallback=True`,
    gracefully selects the highest-wavenumber candidate inside the C=O window with `intensity=None`
    and explicit `selection_method="frequency_window_fallback"` (`UX-68`).
    """
    lo, hi = float(min(window)), float(max(window))
    candidates = [m for m in modes if m.get("wavenumber_cm1") is not None and lo <= float(m["wavenumber_cm1"]) <= hi]
    if not candidates:
        return None
    missing_int = [
        m for m in candidates if _coerce_optional_finite_float(m.get("intensity")) is None
    ]
    if missing_int:
        if allow_frequency_window_fallback:
            best_fb = max(candidates, key=lambda item: float(item["wavenumber_cm1"]))  # type: ignore[arg-type]
            return {
                "wavenumber_cm1": float(best_fb["wavenumber_cm1"]),  # type: ignore[arg-type]
                "intensity": None,
                "selection_method": "frequency_window_fallback",
                "n_candidates_in_window": len(candidates),
            }
        raise MissingIRIntensityError(
            f"Missing real IR intensity for {len(missing_int)}/{len(candidates)} harmonic mode(s) "
            f"in C=O window [{lo:.1f}, {hi:.1f}] cm^-1; refusing fabricated intensity=1.0 peak ranking."
        )
    best = max(candidates, key=lambda item: float(item["intensity"]))  # type: ignore[arg-type]
    return {
        "wavenumber_cm1": float(best["wavenumber_cm1"]),  # type: ignore[arg-type]
        "intensity": float(best["intensity"]),  # type: ignore[arg-type]
        "selection_method": "max_ir_intensity",
        "n_candidates_in_window": len(candidates),
    }


def _extract_exp_peak_in_window(
    csv_path: Path,
    *,
    window: tuple[float, float],
    apply_kk: bool = False,
    n_crystal: float = 2.417,
    angle_deg: float = 45.0,
    n_inf: float = 1.40,
) -> dict[str, Any]:
    """Load an experimental ATR CSV and find its peak wavenumber inside the C=O window."""
    from scripts.kk_atr_correct import kk_atr_correct, load_spectrum_file

    nu, sig, hint = load_spectrum_file(csv_path)
    lo, hi = float(min(window)), float(max(window))
    if apply_kk:
        res = kk_atr_correct(
            nu,
            sig,
            input_mode=hint,
            n_crystal=n_crystal,
            angle_deg=angle_deg,
            n_inf=n_inf,
        )
        nu_axis = res["arrays"]["wavenumber_cm1"]
        y_axis = res["arrays"]["kappa"]
        quantity = "kk_kappa"
    else:
        order = np.argsort(nu)
        nu_axis = nu[order]
        y_axis = sig[order]
        quantity = "raw_atr_signal"

    mask = (nu_axis >= lo) & (nu_axis <= hi)
    if not np.any(mask):
        raise ValueError(f"Experimental file {csv_path} has no points inside C=O window [{lo}, {hi}] cm^-1.")
    sub_nu = nu_axis[mask]
    sub_y = y_axis[mask]
    idx = int(np.argmax(sub_y))
    return {
        "path": str(csv_path.resolve()),
        "sha256": sha256_file(csv_path),
        "quantity": quantity,
        "nu_co_cm1": float(sub_nu[idx]),
        "peak_value": float(sub_y[idx]),
    }


def analyze_vdw_complexation(
    *,
    complex_label: str = "monomer...H2O",
    monomer_json_path: Path | None = None,
    dimer_json_path: Path | None = None,
    bsse_json_path: Path | None = None,
    exp_monomer_csv: Path | None = None,
    exp_complex_csv: Path | None = None,
    co_window: tuple[float, float] = (1650.0, 1850.0),
    apply_kk: bool = False,
    allow_frequency_fallback: bool = False,
) -> dict[str, Any]:
    """Combine computed IR shifts, counterpoise BSSE energies, and optional experimental ATR data."""
    input_provenance: dict[str, dict[str, str]] = {}

    def _register_input(role: str, path: Path) -> dict[str, Any]:
        resolved = path.resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"Input file for {role} not found: {resolved}")
        input_provenance[role] = {
            "path": str(resolved),
            "sha256": sha256_file(resolved),
        }
        return json.loads(resolved.read_text(encoding="utf-8"))

    # 1. Counterpoise BSSE
    bsse_summary: dict[str, Any]
    if bsse_json_path is not None:
        bsse_raw = _register_input("bsse_json", bsse_json_path)
        bsse_summary = compute_counterpoise_bsse(bsse_raw)
    else:
        bsse_summary = {
            "status": "PENDING",
            "delta_e_raw_kcal_mol": None,
            "delta_e_cp_kcal_mol": None,
            "bsse_kcal_mol": None,
            "delta_e_raw_kj_mol": None,
            "delta_e_cp_kj_mol": None,
            "bsse_kj_mol": None,
        }

    # Always hash monomer_json and dimer_json into inputs_sha256 whenever supplied (UX-68)
    mon_data: dict[str, Any] | None = (
        _register_input("monomer_json", monomer_json_path) if monomer_json_path is not None else None
    )
    dim_data: dict[str, Any] | None = (
        _register_input("dimer_json", dimer_json_path) if dimer_json_path is not None else None
    )

    # 2. Computed monomer vs 1:1 dimer C=O shift
    computed_shift: dict[str, Any]
    if mon_data is not None and dim_data is not None:
        mon_modes = _extract_ir_modes(mon_data)
        dim_modes = _extract_ir_modes(dim_data)
        try:
            mon_co = select_co_band(
                mon_modes, window=co_window, allow_frequency_window_fallback=allow_frequency_fallback
            )
            dim_co = select_co_band(
                dim_modes, window=co_window, allow_frequency_window_fallback=allow_frequency_fallback
            )
        except MissingIRIntensityError as exc:
            lo_w, hi_w = float(min(co_window)), float(max(co_window))
            mon_win = [
                float(m["wavenumber_cm1"])
                for m in mon_modes
                if m.get("wavenumber_cm1") is not None and lo_w <= float(m["wavenumber_cm1"]) <= hi_w
            ]
            dim_win = [
                float(m["wavenumber_cm1"])
                for m in dim_modes
                if m.get("wavenumber_cm1") is not None and lo_w <= float(m["wavenumber_cm1"]) <= hi_w
            ]
            computed_shift = {
                "status": "PENDING_MISSING_INTENSITIES",
                "reason": str(exc),
                "co_window_cm1": [float(co_window[0]), float(co_window[1])],
                "nu_co_monomer_cm1": None,
                "nu_co_dimer_cm1": None,
                "delta_nu_co_cm1": None,
                "candidate_modes_in_window_monomer_cm1": mon_win,
                "candidate_modes_in_window_dimer_cm1": dim_win,
            }
        else:
            if mon_co is None or dim_co is None:
                computed_shift = {
                    "status": "PENDING",
                    "reason": f"No harmonic mode found in C=O window {list(co_window)} cm^-1",
                    "nu_co_monomer_cm1": mon_co["wavenumber_cm1"] if mon_co else None,
                    "nu_co_dimer_cm1": dim_co["wavenumber_cm1"] if dim_co else None,
                    "delta_nu_co_cm1": None,
                }
            else:
                delta_nu = dim_co["wavenumber_cm1"] - mon_co["wavenumber_cm1"]
                used_fallback = (
                    mon_co.get("selection_method") == "frequency_window_fallback"
                    or dim_co.get("selection_method") == "frequency_window_fallback"
                )
                computed_shift = {
                    "status": "COMPUTED_FREQUENCY_WINDOW_FALLBACK" if used_fallback else "COMPUTED",
                    "selection_method": "frequency_window_fallback" if used_fallback else "max_ir_intensity",
                    "co_window_cm1": [float(co_window[0]), float(co_window[1])],
                    "nu_co_monomer_cm1": mon_co["wavenumber_cm1"],
                    "intensity_monomer": mon_co["intensity"],
                    "nu_co_dimer_cm1": dim_co["wavenumber_cm1"],
                    "intensity_dimer": dim_co["intensity"],
                    "delta_nu_co_cm1": delta_nu,
                    "shift_direction": "red_shift" if delta_nu < 0.0 else ("blue_shift" if delta_nu > 0.0 else "unshifted"),
                }
    else:
        computed_shift = {
            "status": "PENDING",
            "co_window_cm1": [float(co_window[0]), float(co_window[1])],
            "nu_co_monomer_cm1": None,
            "nu_co_dimer_cm1": None,
            "delta_nu_co_cm1": None,
        }

    # 3. Experimental ATR titration comparison (strictly PENDING when unmeasured)
    experimental_shift: dict[str, Any]
    if exp_monomer_csv is not None and exp_complex_csv is not None:
        mon_exp = _extract_exp_peak_in_window(exp_monomer_csv, window=co_window, apply_kk=apply_kk)
        cmp_exp = _extract_exp_peak_in_window(exp_complex_csv, window=co_window, apply_kk=apply_kk)
        input_provenance["exp_monomer_csv"] = {"path": mon_exp["path"], "sha256": mon_exp["sha256"]}
        input_provenance["exp_complex_csv"] = {"path": cmp_exp["path"], "sha256": cmp_exp["sha256"]}
        exp_delta = cmp_exp["nu_co_cm1"] - mon_exp["nu_co_cm1"]
        exp_vs_calc_err = (
            exp_delta - computed_shift["delta_nu_co_cm1"]
            if computed_shift.get("delta_nu_co_cm1") is not None
            else None
        )
        experimental_shift = {
            "status": "MEASURED",
            "kk_corrected": bool(apply_kk),
            "nu_co_monomer_cm1": mon_exp["nu_co_cm1"],
            "nu_co_complex_cm1": cmp_exp["nu_co_cm1"],
            "delta_nu_co_cm1": exp_delta,
            "exp_minus_calc_delta_nu_cm1": exp_vs_calc_err,
        }
    else:
        experimental_shift = {
            "status": "PENDING",
            "kk_corrected": bool(apply_kk),
            "nu_co_monomer_cm1": "PENDING",
            "nu_co_complex_cm1": "PENDING",
            "delta_nu_co_cm1": "PENDING",
            "exp_minus_calc_delta_nu_cm1": "PENDING",
        }

    return {
        "schema": "cochem.vdw-titration-diff/1",
        "collaborator_institution": "Tennessee Tech University",
        "course_id": "CHEM312",
        "created_at_utc": _utc_now(),
        "complex_label": complex_label,
        "counterpoise_bsse": bsse_summary,
        "computed_ir_shift": computed_shift,
        "experimental_atr_shift": experimental_shift,
        "inputs_sha256": input_provenance,
    }


def write_summary_csv(path: Path, report: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    bsse = report["counterpoise_bsse"]
    comp = report["computed_ir_shift"]
    exp = report["experimental_atr_shift"]

    def_status = bsse["status"] if bsse.get("delta_e_bind_cp_kcal_mol") is not None else "PENDING"
    rows = [
        ("complex_label", report["complex_label"], "", "METADATA"),
        ("delta_e_raw_kcal_mol", bsse.get("delta_e_raw_kcal_mol", "PENDING"), "kcal/mol", bsse["status"]),
        ("delta_e_cp_kcal_mol", bsse.get("delta_e_cp_kcal_mol", "PENDING"), "kcal/mol", bsse["status"]),
        ("delta_e_int_cp_kcal_mol", bsse.get("delta_e_int_cp_kcal_mol", "PENDING"), "kcal/mol", bsse["status"]),
        ("bsse_kcal_mol", bsse.get("bsse_kcal_mol", "PENDING"), "kcal/mol", bsse["status"]),
        ("delta_e_def_a_kcal_mol", bsse.get("delta_e_def_a_kcal_mol", "PENDING"), "kcal/mol", def_status),
        ("delta_e_def_b_kcal_mol", bsse.get("delta_e_def_b_kcal_mol", "PENDING"), "kcal/mol", def_status),
        ("delta_e_def_total_kcal_mol", bsse.get("delta_e_def_total_kcal_mol", "PENDING"), "kcal/mol", def_status),
        ("delta_e_bind_cp_kcal_mol", bsse.get("delta_e_bind_cp_kcal_mol", "PENDING"), "kcal/mol", def_status),
        ("computed_nu_co_monomer_cm1", comp.get("nu_co_monomer_cm1", "PENDING"), "cm^-1", comp["status"]),
        ("computed_nu_co_dimer_cm1", comp.get("nu_co_dimer_cm1", "PENDING"), "cm^-1", comp["status"]),
        ("computed_delta_nu_co_cm1", comp.get("delta_nu_co_cm1", "PENDING"), "cm^-1", comp["status"]),
        ("experimental_nu_co_monomer_cm1", exp.get("nu_co_monomer_cm1", "PENDING"), "cm^-1", exp["status"]),
        ("experimental_nu_co_complex_cm1", exp.get("nu_co_complex_cm1", "PENDING"), "cm^-1", exp["status"]),
        ("experimental_delta_nu_co_cm1", exp.get("delta_nu_co_cm1", "PENDING"), "cm^-1", exp["status"]),
    ]
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        writer = csv.writer(fh)
        writer.writerow(["metric", "value", "unit", "status"])
        for metric, val, unit, status in rows:
            val_str = "PENDING" if val is None else (f"{val:.6f}" if isinstance(val, float) else str(val))
            writer.writerow([metric, val_str, unit, status])


def render_markdown(report: Mapping[str, Any]) -> str:
    bsse = report["counterpoise_bsse"]
    comp = report["computed_ir_shift"]
    exp = report["experimental_atr_shift"]
    def_status = bsse["status"] if bsse.get("delta_e_bind_cp_kcal_mol") is not None else "PENDING"

    def _fmt(val: Any, decimals: int = 3) -> str:
        if val is None or val == "PENDING":
            return "PENDING"
        if isinstance(val, (int, float)):
            return f"{val:.{decimals}f}"
        return str(val)

    lines = [
        f"# CHEM 312 M3 Non-Covalent Complexation & BSSE Report — `{report['complex_label']}`",
        "",
        f"- **Institution:** {report['collaborator_institution']}",
        f"- **Timestamp (UTC):** {report['created_at_utc']}",
        "",
        "## Counterpoise BSSE Binding Energy (Gas-Phase Boys-Bernardi)",
        "",
        "| Quantity | Value | Unit | Status |",
        "| --- | ---: | --- | --- |",
        f"| Raw Vertical Interaction ($\\Delta E_{{\\text{{raw}}}}$) | {_fmt(bsse.get('delta_e_raw_kcal_mol'))} | kcal/mol | {bsse['status']} |",
        f"| Counterpoise Vertical Interaction ($\\Delta E_{{\\text{{int,CP}}}}$) | {_fmt(bsse.get('delta_e_int_cp_kcal_mol', bsse.get('delta_e_cp_kcal_mol')))} | kcal/mol | {bsse['status']} |",
        f"| BSSE Magnitude ($\\Delta E_{{\\text{{int,CP}}}} - \\Delta E_{{\\text{{raw}}}}$) | {_fmt(bsse.get('bsse_kcal_mol'))} | kcal/mol | {bsse['status']} |",
        f"| Monomer A Deformation ($\\Delta E_{{\\text{{def,A}}}}$) | {_fmt(bsse.get('delta_e_def_a_kcal_mol'))} | kcal/mol | {def_status} |",
        f"| Monomer B Deformation ($\\Delta E_{{\\text{{def,B}}}}$) | {_fmt(bsse.get('delta_e_def_b_kcal_mol'))} | kcal/mol | {def_status} |",
        f"| Total Deformation ($\\Delta E_{{\\text{{def,tot}}}}$) | {_fmt(bsse.get('delta_e_def_total_kcal_mol'))} | kcal/mol | {def_status} |",
        f"| Total Counterpoise Binding Energy ($\\Delta E_{{\\text{{bind,CP}}}} = \\Delta E_{{\\text{{int,CP}}}} + \\Delta E_{{\\text{{def,tot}}}}$) | {_fmt(bsse.get('delta_e_bind_cp_kcal_mol'))} | kcal/mol | {def_status} |",
        "",
        "## Diagnostic Carbonyl Stretch Shift ($\\Delta\\tilde{\\nu}(\\text{C=O})$)",
        "",
        "| Channel | Monomer ($\\text{cm}^{-1}$) | 1:1 Complex ($\\text{cm}^{-1}$) | $\\Delta\\tilde{\\nu}$ ($\\text{cm}^{-1}$) | Status |",
        "| --- | ---: | ---: | ---: | --- |",
        f"| Computed Harmonic/IR | {_fmt(comp.get('nu_co_monomer_cm1'), 2)} | {_fmt(comp.get('nu_co_dimer_cm1'), 2)} | {_fmt(comp.get('delta_nu_co_cm1'), 2)} | {comp['status']} |",
        f"| Experimental ATR-FTIR | {_fmt(exp.get('nu_co_monomer_cm1'), 2)} | {_fmt(exp.get('nu_co_complex_cm1'), 2)} | {_fmt(exp.get('delta_nu_co_cm1'), 2)} | {exp['status']} |",
        "",
        "## Input SHA-256 Provenance",
        "",
        "| Role | SHA-256 |",
        "| --- | --- |",
    ]
    for role, meta in sorted(report["inputs_sha256"].items()):
        lines.append(f"| `{role}` | `{meta['sha256']}` |")
    if not report["inputs_sha256"]:
        lines.append("| *(none supplied)* | `PENDING` |")
    lines.append("")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Analyze 1:1 monomer...H2O/CO2 vibrational shifts and counterpoise BSSE (CHEM 312 M3)."
    )
    p.add_argument("--complex-label", default="monomer...H2O", help="Descriptive complex name.")
    p.add_argument("--monomer-json", type=Path, default=None, help="Computed monomer harmonic/IR JSON.")
    p.add_argument("--dimer-json", type=Path, default=None, help="Computed 1:1 dimer harmonic/IR JSON.")
    p.add_argument("--bsse-json", type=Path, default=None, help="Counterpoise BSSE JSON from 04_crest_nci_dimer_bsse.yml.")
    p.add_argument("--exp-monomer-csv", type=Path, default=None, help="Optional experimental monomer ATR CSV.")
    p.add_argument("--exp-complex-csv", type=Path, default=None, help="Optional experimental 1:1 complex ATR CSV.")
    p.add_argument("--co-window", default="1650,1850", help="Carbonyl wavenumber window min,max in cm^-1 (default: 1650,1850).")
    p.add_argument("--kk-correct", action="store_true", help="Apply Kramers-Kronig correction to experimental ATR CSVs.")
    p.add_argument(
        "--allow-frequency-fallback",
        action="store_true",
        help="Gracefully use frequency-window fallback (intensity=null, never fabricated 1.0) when ir_intensities_km_mol is absent.",
    )
    p.add_argument("--output-csv", type=Path, default=None, help="Output summary CSV path.")
    p.add_argument("--output-md", type=Path, default=None, help="Output Markdown report path.")
    p.add_argument("--output-json", type=Path, default=None, help="Output SHA-256 provenance JSON path.")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    lo_s, hi_s = [part.strip() for part in args.co_window.split(",")]
    window = (float(lo_s), float(hi_s))

    report = analyze_vdw_complexation(
        complex_label=args.complex_label,
        monomer_json_path=args.monomer_json,
        dimer_json_path=args.dimer_json,
        bsse_json_path=args.bsse_json,
        exp_monomer_csv=args.exp_monomer_csv,
        exp_complex_csv=args.exp_complex_csv,
        co_window=window,
        apply_kk=args.kk_correct,
        allow_frequency_fallback=bool(args.allow_frequency_fallback),
    )

    outputs_sha256: dict[str, str] = {}
    if args.output_csv is not None:
        write_summary_csv(args.output_csv, report)
        outputs_sha256["output_csv"] = sha256_file(args.output_csv)

    if args.output_md is not None:
        args.output_md.parent.mkdir(parents=True, exist_ok=True)
        args.output_md.write_text(render_markdown(report), encoding="utf-8", newline="\n")
        outputs_sha256["output_md"] = sha256_file(args.output_md)

    report["outputs_sha256"] = outputs_sha256
    if args.output_json is not None:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")

    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
