#!/usr/bin/env python3
"""CHEM 312 / Pipeline 6.0.0 v1.3 Multi-Seed Conformer & Harmonic IR Runner (`UX-51`, `UX-68`, `UX-83`).

Wraps `student/conformers.py` + `scripts/conformer_dedup_ops.py` cleanly inside `scripts/`
so `.github/workflows/student_conformers.yml` delivers:
  - Fast preflight filename check with fuzzy suggestions from `examples/student_inputs/`
    BEFORE engine install (`--preflight-only`).
  - Multi-seed CREST 3.0.2 + relaxed Stage-B Hungarian/reflection heavy-atom deduplication
    (`rot_const_rel_tol=0.01`, `UX-51`) + honest Chao-Jost coverage heuristic.
  - PySCF DFT refinement with dipole-derivative IR intensities (`ir_intensities_km_mol`,
    `harmonic_ir.json`, `UX-68`) when `--frequencies` is enabled.
  - Post-DFT deduplication preserving chiral enantiomer degeneracy `g=2` for `C_1`
    conformers while eliminating duplicate symmetry copies.
  - Dynamic `wave2_gpu_mlff_note` interpolating the actual DFT `method` (`UX-83`).
  - Sealed & verified `cochem.student-handoff/2` archive (pure LF outputs).
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sys
import time
from typing import Any, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = Path(__file__).resolve().parent
if str(REPO_ROOT / "student") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "student"))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import conformer_dedup_ops  # noqa: E402
import conformers  # noqa: E402
import handoff  # noqa: E402

DEUTERIUM_MASS_AMU = 2.01410177811


def _compute_masses_sha256(masses_amu: Sequence[float]) -> str:
    canonical = json.dumps([round(float(m), 9) for m in masses_amu], separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _element_atomic_number(symbol: str) -> int | None:
    sym = str(symbol).strip().capitalize()
    if sym == "D":
        return 1
    z_val = getattr(handoff, "V2_ALLOWED_ELEMENTS", {}).get(sym)
    if z_val is not None:
        return int(z_val)
    try:
        from rdkit import Chem  # type: ignore[import-not-found]

        z_rd = int(Chem.GetPeriodicTable().GetAtomicNumber(sym))
        return z_rd if z_rd > 0 else None
    except Exception:
        return None


def _valid_mass_bounds_for_element(raw_symbol: str) -> tuple[float, float]:
    """Return physical nuclear mass bounds (amu) for an atomic symbol using atomic number Z (pure stdlib)."""
    sym = str(raw_symbol).strip().capitalize()
    if sym == "D":
        return (1.9, 2.1)
    z_num = _element_atomic_number(sym)
    if z_num is None:
        raise ValueError(f"UNSUPPORTED_ELEMENT_SYMBOL: Cannot validate isotope mass bounds for symbol {raw_symbol!r}.")
    if z_num == 1:
        return (0.9, 3.2)
    if z_num == 2:
        return (2.8, 4.5)
    if z_num == 3:
        return (5.5, 8.5)
    if z_num == 4:
        return (8.5, 10.5)
    if z_num == 5:
        return (9.5, 12.0)
    if z_num == 6:
        return (11.5, 14.5)
    if z_num == 7:
        return (13.5, 15.5)
    if z_num == 8:
        return (15.5, 18.5)
    if z_num == 9:
        return (18.5, 19.5)
    if z_num == 10:
        return (19.5, 23.0)
    if z_num == 11:
        return (22.0, 24.0)
    if z_num == 12:
        return (23.5, 27.0)
    if z_num == 13:
        return (26.0, 28.0)
    if z_num == 14:
        return (27.5, 31.0)
    if z_num == 15:
        return (30.0, 32.5)
    if z_num == 16:
        return (31.5, 37.0)
    if z_num == 17:
        return (34.0, 38.0)
    if z_num == 18:
        return (35.5, 41.0)
    if z_num == 19:
        return (38.0, 42.0)
    if z_num == 20:
        return (39.5, 49.0)
    return (1.8 * float(z_num), 2.75 * float(z_num) + 5.0)


def validate_masses_against_xyz_elements(
    raw_symbols: Sequence[str],
    masses_amu: Sequence[float],
    *,
    source_label: str = "masses_json",
    json_symbols: Sequence[str] | None = None,
) -> list[float]:
    """Fail-closed validation that per-atom `masses_amu` aligns with XYZ element order and literal `'D'` positions."""
    n_atoms = len(raw_symbols)
    masses_list = [float(m) for m in masses_amu]
    if len(masses_list) != n_atoms:
        raise ValueError(f"masses_amu length ({len(masses_list)}) != atom count ({n_atoms}) in {source_label}.")
    if not all(math.isfinite(m) and m > 0.0 for m in masses_list):
        raise ValueError(f"All masses_amu values in {source_label} must be finite and strictly positive.")

    if json_symbols is not None:
        if len(json_symbols) != n_atoms:
            raise ValueError(
                f"ELEMENT_ORDER_MISMATCH: symbols length ({len(json_symbols)}) != XYZ atom count ({n_atoms}) in {source_label}."
            )
        for idx, (xyz_s, js_s) in enumerate(zip(raw_symbols, json_symbols)):
            norm_xyz = "H" if str(xyz_s).strip().capitalize() == "D" else str(xyz_s).strip().capitalize()
            norm_js = "H" if str(js_s).strip().capitalize() == "D" else str(js_s).strip().capitalize()
            if norm_xyz != norm_js:
                raise ValueError(
                    f"ELEMENT_ORDER_MISMATCH: Atom index {idx} is {xyz_s!r} in XYZ but {js_s!r} in {source_label}."
                )

    for idx, (raw_sym, m_val) in enumerate(zip(raw_symbols, masses_list)):
        lo, hi = _valid_mass_bounds_for_element(raw_sym)
        if not (lo <= m_val <= hi):
            if str(raw_sym).strip().capitalize() == "D":
                raise ValueError(
                    f"DEUTERIUM_MASS_MISMATCH: Atom index {idx} has literal symbol 'D' in XYZ, "
                    f"requiring deuterium mass in [{lo:.2f}, {hi:.2f}] u, got {m_val:.6f} u in {source_label}."
                )
            raise ValueError(
                f"ELEMENT_MASS_MISMATCH: Atom index {idx} ({raw_sym}) has mass {m_val:.6f} u outside "
                f"valid element bounds [{lo:.2f}, {hi:.2f}] u in {source_label} "
                "(possible misordered or wrong-molecule isotope JSON)."
            )
    return masses_list


def load_and_normalize_deuterium_xyz(
    src_xyz: Path,
    *,
    charge: int,
    multiplicity: int,
    masses_json: Path | str | None = None,
) -> tuple[dict[str, Any], str, list[float] | None, str | None, list[int]]:
    """Read XYZ, map literal `'D'` -> `'H'` for RDKit/xTB/PySCF geometry, and preserve AME2020 masses.

    Returns `(frame, normalized_xyz_text, masses_amu, masses_amu_sha256, deuterium_indices_0based)`.
    If `masses_json` is omitted, auto-discovers a sibling `<stem>_isotopes.json` or derives exact
    AME2020 masses whenever literal `'D'` symbols are present in `src_xyz`.
    """
    raw_lines = src_xyz.read_text(encoding="utf-8").splitlines()
    if len(raw_lines) < 3:
        raise ValueError(f"XYZ file {src_xyz.name} is too short.")
    n_atoms = int(raw_lines[0].strip())
    comment = raw_lines[1]
    atom_lines = raw_lines[2 : 2 + n_atoms]
    if len(atom_lines) != n_atoms:
        raise ValueError(f"XYZ file {src_xyz.name} declared {n_atoms} atoms but has {len(atom_lines)} coordinate lines.")

    raw_symbols: list[str] = []
    norm_lines: list[str] = [str(n_atoms), comment]
    deut_indices: list[int] = []
    for idx, line in enumerate(atom_lines):
        parts = line.split()
        if len(parts) < 4:
            raise ValueError(f"Malformed XYZ atom line {idx + 3} in {src_xyz.name}: {line!r}")
        sym = parts[0].strip().capitalize()
        raw_symbols.append(sym)
        if sym == "D":
            deut_indices.append(idx)
            norm_sym = "H"
        else:
            norm_sym = sym
        norm_lines.append(f"{norm_sym:<2s}  {parts[1]}  {parts[2]}  {parts[3]}")
    normalized_xyz_text = "\n".join(norm_lines) + "\n"

    frames = handoff.frames(normalized_xyz_text, charge=charge, multiplicity=multiplicity)
    if not frames:
        raise ValueError(f"Failed to parse normalized XYZ frame from {src_xyz.name}.")
    frame = frames[0]

    masses_path: Path | None = None
    if masses_json is not None and str(masses_json).strip():
        cand = Path(str(masses_json).strip())
        if not cand.is_file():
            cand_alt = REPO_ROOT / str(masses_json).strip()
            cand = cand_alt if cand_alt.is_file() else cand
        if not cand.is_file():
            raise FileNotFoundError(f"Masses JSON file not found: {masses_json}")
        masses_path = cand.resolve()
    else:
        sibling = src_xyz.resolve().with_name(f"{src_xyz.stem}_isotopes.json")
        if sibling.is_file():
            masses_path = sibling

    masses_amu: list[float] | None = None
    if masses_path is not None:
        raw_m = json.loads(masses_path.read_text(encoding="utf-8"))
        json_syms: list[str] | None = None
        if isinstance(raw_m, list):
            masses_raw = [float(x) for x in raw_m]
        elif isinstance(raw_m, dict) and isinstance(raw_m.get("masses_amu"), list):
            masses_raw = [float(x) for x in raw_m["masses_amu"]]
            if isinstance(raw_m.get("symbols"), list):
                json_syms = [str(s) for s in raw_m["symbols"]]
        else:
            raise ValueError(f"Masses JSON {masses_path.name} must be a list or contain 'masses_amu'.")
        masses_amu = validate_masses_against_xyz_elements(
            raw_symbols,
            masses_raw,
            source_label=masses_path.name,
            json_symbols=json_syms,
        )
        deut_indices = sorted(
            set(deut_indices) | {i for i, m in enumerate(masses_amu) if abs(m - DEUTERIUM_MASS_AMU) < 0.01}
        )
    elif deut_indices:
        import build_student_xyz  # noqa: E402

        masses_amu = validate_masses_against_xyz_elements(
            raw_symbols,
            [
                float(
                    build_student_xyz._resolve_monoisotopic_mass(
                        "H" if sym == "D" else sym,
                        2 if sym == "D" else 0,
                    )
                )
                for sym in raw_symbols
            ],
            source_label=src_xyz.name,
        )

    masses_sha256 = _compute_masses_sha256(masses_amu) if masses_amu is not None else None
    return frame, normalized_xyz_text, masses_amu, masses_sha256, deut_indices


def _write_json_lf(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8", newline="\n")


def resolve_input_with_fuzzy_suggestions(xyz_arg: str) -> Path:
    """Resolve `xyz_arg` under `examples/student_inputs/` or direct path; fail with fuzzy suggestions."""
    examples_dir = REPO_ROOT / "examples" / "student_inputs"
    raw_p = Path(xyz_arg)
    if raw_p.is_file():
        return raw_p.resolve()
    cand_in_examples = examples_dir / xyz_arg
    if cand_in_examples.is_file():
        return cand_in_examples.resolve()
    try:
        return conformers.input_file(xyz_arg)
    except (FileNotFoundError, OSError, ValueError):
        resolved_fallback = None
    _ = resolved_fallback

    available = sorted(
        p.relative_to(examples_dir).as_posix()
        for p in examples_dir.rglob("*.xyz")
        if p.is_file()
    ) if examples_dir.is_dir() else []
    basenames = [Path(item).name for item in available]
    suggestions = difflib.get_close_matches(Path(xyz_arg).name, basenames, n=5, cutoff=0.4)
    if not suggestions:
        suggestions = difflib.get_close_matches(xyz_arg, available, n=5, cutoff=0.3)
    hint = (
        f" Did you mean one of: {', '.join(suggestions)}?"
        if suggestions
        else (f" Available starter inputs: {', '.join(basenames[:10])}" if basenames else "")
    )
    raise FileNotFoundError(f"Input XYZ file not found: {xyz_arg!r}.{hint}")


def preflight_validate(args: argparse.Namespace) -> dict[str, Any]:
    """Fast preflight check BEFORE installing CREST/xTB/PySCF."""
    src = resolve_input_with_fuzzy_suggestions(args.xyz)
    k_seeds = conformers.validate_crest_seeds(int(args.crest_seeds))
    conformers.validate_refinement_bounds(float(args.energy_window), int(args.max_refine))
    frame, _, masses_amu, masses_sha256, deut_indices = load_and_normalize_deuterium_xyz(
        src,
        charge=int(args.charge),
        multiplicity=int(args.multiplicity),
        masses_json=getattr(args, "masses_json", None),
    )
    method_spec, basis_label = conformers.normalize_method_and_basis(args.method, args.basis)
    pcm_v = conformers.normalize_pcm_variant(args.pcm_variant)
    return {
        "status": "PREFLIGHT_OK",
        "source_xyz": str(src),
        "filename": src.name,
        "formula": frame["formula"],
        "n_atoms": int(frame["n_atoms"]),
        "charge": int(args.charge),
        "multiplicity": int(args.multiplicity),
        "deuterium_count": len(deut_indices),
        "deuterium_atom_indices_0based": deut_indices,
        "masses_amu": masses_amu,
        "masses_amu_sha256": masses_sha256,
        "crest_seeds": k_seeds,
        "method": method_spec["label"],
        "basis": basis_label,
        "solvation": args.solvation,
        "solvent_name": args.solvent_name if args.solvation != "gas" else None,
        "pcm_variant": pcm_v,
        "frequencies": bool(args.frequencies),
        "rot_const_rel_tol": float(args.rot_const_rel_tol),
        "wave2_gpu_mlff_note": conformer_dedup_ops.wave2_gpu_mlff_note(method_spec["label"]),
    }


def run_conformers_v13(args: argparse.Namespace) -> tuple[Path, Path, str, dict[str, Any]]:
    """Execute full v1.3 multi-seed CREST -> Hungarian+reflection dedup -> PySCF + IR -> post-DFT dedup -> seal."""
    t0 = time.monotonic()
    preflight = preflight_validate(args)
    src = Path(preflight["source_xyz"])
    work = Path(args.work).resolve()
    out = Path(args.out).resolve()
    native = work / "native"
    bundle = work / "bundle"
    native.mkdir(parents=True, exist_ok=True)
    bundle.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)

    charge = int(args.charge)
    mult = int(args.multiplicity)
    cores = max(1, int(args.cores))
    k_seeds = int(preflight["crest_seeds"])
    method_label = str(preflight["method"])
    basis_label = str(preflight["basis"])
    pcm_v = str(preflight["pcm_variant"])
    solv = str(args.solvation)
    solv_name = args.solvent_name if solv != "gas" else None
    energy_window = float(args.energy_window)
    max_refine = int(args.max_refine)
    rot_rel_tol = float(args.rot_const_rel_tol)
    run_freqs = bool(args.frequencies)

    original, norm_xyz_text, masses_amu, masses_sha256, deut_indices = load_and_normalize_deuterium_xyz(
        src,
        charge=charge,
        multiplicity=mult,
        masses_json=getattr(args, "masses_json", None),
    )
    (bundle / "input.xyz").write_text(norm_xyz_text, encoding="utf-8", newline="\n")

    print(
        f"[v13-conformers] Preflight OK: {src.name} ({original['formula']}, Q={charge}, M={mult}) "
        f"-> K={k_seeds} CREST seeds, {method_label}/{basis_label} (freq={run_freqs})",
        flush=True,
    )

    xtb_exe, crest_exe, engine_env = conformers._resolve_free_engines(bundle)
    crest_res = conformers.run_multiseed_crest(
        crest_exe,
        xtb_exe,
        original,
        native,
        engine_env,
        charge=charge,
        multiplicity=mult,
        cores=cores,
        n_seeds=k_seeds,
        nci=False,
        quick=bool(args.quick),
    )

    raw_candidates = list(crest_res.get("all_candidates") or crest_res.get("candidates") or [])
    if not raw_candidates:
        ens_path = native / "crest_conformers.xyz"
        if ens_path.is_file():
            raw_candidates = handoff.frames(
                ens_path.read_text(encoding="utf-8"),
                energy=True,
                charge=charge,
                multiplicity=mult,
            )
    if not raw_candidates:
        raw_candidates = [dict(original, energy_hartree=0.0, seed_id=0)]

    # Stage-B relaxed Hungarian + reflection heavy-atom deduplication (UX-51)
    dedup_xtb = conformer_dedup_ops.deduplicate_conformers_xtb_v13(
        raw_candidates,
        rot_const_rel_tol=rot_rel_tol,
        check_enantiomer_reflection=True,
        masses_amu=masses_amu,
    )
    chao_jost = conformers.compute_chao_jost_coverage(
        dedup_xtb["seed_incidence_counts"],
        n_seeds=k_seeds,
    )
    unique_xtb = dedup_xtb["unique_conformers"]
    e_min_xtb = min(float(c["energy_hartree"]) for c in unique_xtb)
    within_window = [
        c for c in unique_xtb
        if (float(c["energy_hartree"]) - e_min_xtb) * conformer_dedup_ops.HARTREE_TO_KCAL_MOL <= energy_window
    ]
    to_refine = within_window[:max_refine] if within_window else unique_xtb[:max_refine]

    # Write ensemble XYZ
    ens_lines: list[str] = []
    for idx, c in enumerate(unique_xtb, start=1):
        ens_lines.append(
            conformers._format_xyz_text(
                c["symbols"],
                c["coords"],
                f"{c['energy_hartree']:.10f} Stage-B unique conformer {idx} (g={c.get('degeneracy_g', 1)})",
            ).rstrip("\n")
        )
    (bundle / "crest_conformers.xyz").write_text("\n".join(ens_lines) + "\n", encoding="utf-8", newline="\n")

    print(
        f"[v13-conformers] Stage-B dedup (rot_tol={rot_rel_tol}): {dedup_xtb['input_count']} -> "
        f"{dedup_xtb['unique_count']} unique ({dedup_xtb['enantiomer_copies_collapsed']} enantiomer copies collapsed); "
        f"refining {len(to_refine)} conformer(s) with {method_label}/{basis_label}",
        flush=True,
    )

    from pyscf import gto, lib  # noqa: E402

    lib.num_threads(cores)
    method_spec, _ = conformers.normalize_method_and_basis(method_label, basis_label)

    per_conf_records: list[dict[str, Any]] = []
    per_conf_tuples: list[tuple[int, Path, dict[str, Any]]] = []
    isomers_dir = bundle / "isomers"
    isomers_dir.mkdir(parents=True, exist_ok=True)

    for idx, cand in enumerate(to_refine, start=1):
        cdir = work / f"dft_conf_{idx:03d}"
        cdir.mkdir(parents=True, exist_ok=True)
        print(
            f"[v13-conformers] Refining conformer {idx}/{len(to_refine)} ({method_label}/{basis_label})...",
            flush=True,
        )
        summary = conformers.refine_with_pyscf(
            dict(cand),
            cdir,
            charge=charge,
            multiplicity=mult,
            method=method_label,
            basis=basis_label,
            solvation=solv,
            solvent_name=solv_name,
            pcm_variant=pcm_v,
            grid_level=4,
            nlcgrid_level=2,
            run_frequencies=run_freqs,
            cores=cores,
        )
        ref_frame = handoff.read_input(cdir / "refined.xyz", charge=charge, multiplicity=mult)
        shutil.copyfile(cdir / "refined.xyz", isomers_dir / f"crest-{idx:03d}.xyz")

        # Always propagate explicit isotope masses into rotational constants (even when run_freqs=False)
        if masses_amu is not None:
            summary["rotational_constants_mhz"] = conformer_dedup_ops.compute_rotational_constants_mhz_from_masses(
                ref_frame["symbols"],
                ref_frame["coords"],
                masses_amu,
            )
            summary["atomic_masses_amu"] = [float(m) for m in masses_amu]
            summary["mass_convention"] = "explicit_isotope_masses_amu"
            summary["isotope_masses_applied_to_physics"] = True
        else:
            summary["isotope_masses_applied_to_physics"] = False

        # Compute real dipole-derivative IR intensities & isotope-mass-weighted harmonic/RRHO physics (UX-68)
        ir_intensities: list[float] | None = None
        ir_method: str | None = None
        freqs_list = summary.get("frequencies_cm1")
        if run_freqs and isinstance(freqs_list, list) and freqs_list:
            mol_ir = gto.M(
                atom=[(s, c) for s, c in zip(ref_frame["symbols"], ref_frame["coords"])],
                unit="Angstrom",
                basis=basis_label,
                charge=charge,
                spin=mult - 1,
                verbose=0,
            )
            mf_ir = conformers._build_pyscf_mf(
                mol_ir,
                method_spec,
                solvation=solv,
                solvent_name=solv_name,
                grid_level=5,
                nlcgrid_level=2,
                pcm_variant=pcm_v,
            )
            mf_ir.kernel()
            if not mf_ir.converged:
                if masses_amu is not None:
                    raise RuntimeError(
                        f"ISOTOPE_PHYSICS_SCF_UNCONVERGED: PySCF SCF did not converge on conformer {idx}; "
                        "refusing to emit 1H harmonic/thermo/IR physics paired with explicit isotope masses_amu."
                    )
            else:
                ir_out = conformer_dedup_ops.compute_ir_intensities_km_mol(
                    mol_ir,
                    mf_ir,
                    masses_amu=masses_amu,
                )
                ir_intensities = ir_out["ir_intensities_km_mol"]
                ir_method = ir_out["ir_intensity_method"]
                summary["ir_intensities_km_mol"] = ir_intensities
                summary["ir_intensity_method"] = ir_method
                summary["ir_modes"] = ir_out["ir_modes"]
                if masses_amu is not None:
                    summary["frequencies_cm1"] = ir_out["frequencies_cm1"]
                    summary["n_imaginary_modes"] = int(ir_out["n_imaginary_modes"])
                    summary["n_imaginary"] = int(ir_out["n_imaginary"])
                    summary["zpe_hartree"] = float(ir_out["zpe_hartree"])
                    summary["e0_hartree"] = float(ir_out["e0_hartree"])
                    summary["enthalpy_298_hartree"] = float(ir_out["enthalpy_298_hartree"])
                    summary["entropy_298_hartree_per_k"] = float(ir_out["entropy_298_hartree_per_k"])
                    summary["gibbs_298_hartree"] = float(ir_out["gibbs_298_hartree"])
                    summary["g_298_hartree"] = float(ir_out["gibbs_298_hartree"])
                    summary["delta_g_298_hartree"] = float(ir_out["gibbs_298_hartree"])
                    summary["rotational_constants_mhz"] = ir_out["rotational_constants_mhz"]
                    if ir_out.get("dipole_principal_axes_debye") is not None:
                        summary["dipole_principal_axes_debye"] = ir_out["dipole_principal_axes_debye"]
                    summary["atomic_masses_amu"] = list(ir_out["masses_amu"])
                    summary["mass_convention"] = "explicit_isotope_masses_amu"
                    summary["isotope_masses_applied_to_physics"] = True
                else:
                    summary.setdefault("enthalpy_298_hartree", float(ir_out["enthalpy_298_hartree"]))
                    summary.setdefault("gibbs_298_hartree", float(ir_out["gibbs_298_hartree"]))

        rec: dict[str, Any] = {
            **summary,
            "conformer_index": idx,
            "selected_relpath": f"isomers/crest-{idx:03d}.xyz",
            "dft_energy_hartree": float(summary["energy_hartree"]),
            "symbols": ref_frame["symbols"],
            "coords": ref_frame["coords"],
            "work_dir": str(cdir),
        }
        per_conf_records.append(rec)
        per_conf_tuples.append((idx - 1, cdir, rec))

    # Post-DFT deduplication preserving chiral enantiomer degeneracy g=2 for C_1 conformers (UX-51)
    post_dft = conformer_dedup_ops.deduplicate_conformers_post_dft(
        per_conf_records,
        masses_amu=masses_amu,
    )
    unique_dft_records = post_dft["unique_records"]
    boltzmann = conformer_dedup_ops.compute_boltzmann_ensemble_with_degeneracy(
        unique_dft_records,
        temperatures_k=(298.15, 2.0),
    )

    kept_tuples = [
        (int(r["conformer_index"]) - 1, Path(r["work_dir"]), r)
        for r in boltzmann["conformers"]
    ]
    _, best_dir, best_rec = conformers.select_winner_conformer(
        kept_tuples,
        require_verified_minimum=False,
    )

    shutil.copyfile(best_dir / "refined.xyz", bundle / "refined.xyz")
    if (best_dir / "pyscf.log").is_file():
        shutil.copyfile(best_dir / "pyscf.log", bundle / "pyscf.log")

    w2_note = conformer_dedup_ops.wave2_gpu_mlff_note(method_label)
    multiseed_doc = {
        "schema": "cochem.crest-multiseed-summary/2",
        "crest_seeds": k_seeds,
        "stage_b_dedup": {k: v for k, v in dedup_xtb.items() if k != "unique_conformers"},
        "chao_jost_coverage": chao_jost,
        "post_dft_dedup": {k: v for k, v in post_dft.items() if k != "unique_records"},
        "isotope_masses_applied_to_physics": bool(masses_amu is not None),
        "masses_amu_sha256": masses_sha256,
        "wave2_gpu_mlff_note": w2_note,
    }
    _write_json_lf(bundle / "crest_multiseed_summary.json", multiseed_doc)

    # Strip large raw coords arrays from JSON ranking summary while keeping full spectroscopic data
    ranking_conformers = [
        {k: v for k, v in r.items() if k not in ("coords", "work_dir")}
        for r in boltzmann["conformers"]
    ]
    ranking_doc = {
        "schema": "cochem.conformer-ranking/2",
        "method": method_label,
        "basis": basis_label,
        "solvation": solv,
        "solvent_name": solv_name,
        "pcm_variant": pcm_v if solv == "pcm" else None,
        "wave2_gpu_mlff_note": w2_note,
        "winner_conformer_index": int(best_rec["conformer_index"]),
        "winner_selected": str(best_rec["selected_relpath"]),
        "boltzmann_energy_basis": boltzmann["boltzmann_energy_basis"],
        "degeneracy_weighted": True,
        "deuterium_count": len(deut_indices),
        "masses_amu": masses_amu,
        "masses_amu_sha256": masses_sha256,
        "isotope_masses_applied_to_physics": bool(masses_amu is not None),
        "post_dft_dedup_summary": {
            "input_count": post_dft["input_count"],
            "unique_count": post_dft["unique_count"],
            "duplicates_removed": post_dft["duplicates_removed"],
            "enantiomer_pairs_merged": post_dft["enantiomer_pairs_merged"],
            "symmetry_copies_removed": post_dft["symmetry_copies_removed"],
        },
        "conformers": ranking_conformers,
    }
    _write_json_lf(bundle / "ranking.json", ranking_doc)
    _write_json_lf(bundle / "boltzmann_ensemble.json", {**boltzmann, "conformers": ranking_conformers})

    if run_freqs and best_rec.get("frequencies_cm1") is not None:
        harmonic_ir_doc = {
            "schema": "cochem.harmonic-ir/1",
            "method": method_label,
            "basis": basis_label,
            "winner_conformer_index": int(best_rec["conformer_index"]),
            "frequencies_cm1": best_rec.get("frequencies_cm1"),
            "ir_intensities_km_mol": best_rec.get("ir_intensities_km_mol"),
            "ir_intensity_method": best_rec.get("ir_intensity_method"),
            "ir_modes": best_rec.get("ir_modes"),
            "n_imaginary_modes": best_rec.get("n_imaginary_modes"),
            "zpe_hartree": best_rec.get("zpe_hartree"),
            "enthalpy_298_hartree": best_rec.get("enthalpy_298_hartree"),
            "gibbs_298_hartree": best_rec.get("gibbs_298_hartree", best_rec.get("g_298_hartree")),
            "rotational_constants_mhz": best_rec.get("rotational_constants_mhz"),
            "dipole_principal_axes_debye": best_rec.get("dipole_principal_axes_debye"),
            "deuterium_count": len(deut_indices),
            "masses_amu": masses_amu,
            "masses_amu_sha256": masses_sha256,
            "isotope_masses_applied_to_physics": bool(best_rec.get("isotope_masses_applied_to_physics", False)),
        }
        _write_json_lf(bundle / "harmonic_ir.json", harmonic_ir_doc)

    manifest = {
        "workflow_type": "conformer",
        "input_name": src.name,
        "charge": charge,
        "multiplicity": mult,
        "length_unit": "angstrom",
        "method": f"CREST-3.0.2 + {method_label}",
        "basis": basis_label,
        "solvation": solv,
        "solvent_name": solv_name,
        "hessian_calculated": bool(run_freqs),
        "n_imaginary_modes": best_rec.get("n_imaginary_modes") if run_freqs else None,
        "course_id": args.course_id,
        "collaborator_institution": "Tennessee Tech University",
        "target_continuation": args.target_continuation,
        "starting_xyz": "input.xyz",
        "primary_xyz": "refined.xyz",
        "ensemble_xyz": "crest_conformers.xyz",
        "candidate_count": len(unique_xtb),
        "selected": str(best_rec["selected_relpath"]),
        "student_id": f"{args.course_id.lower()}_student",
        "repository": os.environ.get("GITHUB_REPOSITORY", "ProfJJK-CoChem/CoChem-BASE"),
        "commit": os.environ.get("GITHUB_SHA", "0" * 40),
        "run_id": os.environ.get("GITHUB_RUN_ID", "0"),
        "attempt": os.environ.get("GITHUB_RUN_ATTEMPT", "1"),
        "metadata": {
            "energy_hartree": float(best_rec["dft_energy_hartree"]),
            "winner_degeneracy_g": int(best_rec.get("degeneracy_g", 1)),
            "winner_is_chiral_c1": bool(best_rec.get("is_chiral_c1", False)),
            "boltzmann_energy_basis": boltzmann["boltzmann_energy_basis"],
            "chao_jost_status": chao_jost["status"],
            "rot_const_rel_tol": rot_rel_tol,
            "ir_intensities_computed": bool(best_rec.get("ir_intensities_km_mol")),
            "deuterium_count": len(deut_indices),
            "masses_amu": masses_amu,
            "masses_amu_sha256": masses_sha256,
            "isotope_masses_applied_to_physics": bool(masses_amu is not None),
            "wave2_gpu_mlff_note": w2_note,
            "wall_seconds": round(time.monotonic() - t0, 2),
        },
    }
    zip_path, sha_path, sha_full, verified = handoff.seal(bundle, out, manifest)
    handoff.verify(zip_path, sidecar_path=sha_path)
    print(
        f"[v13-conformers] Sealed {zip_path.name} (sha256={sha_full[:12]}...) in {time.monotonic() - t0:.1f}s",
        flush=True,
    )
    return zip_path, sha_path, sha_full, verified


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Pipeline 6.0.0 v1.3 Multi-Seed CREST + Hungarian/Reflection Dedup + PySCF + IR Runner."
    )
    p.add_argument("xyz", help="Starting XYZ filename from examples/student_inputs/ or file path.")
    p.add_argument("work", nargs="?", default=None, help="Working directory (required unless --preflight-only).")
    p.add_argument("out", nargs="?", default=None, help="Output handoff directory (required unless --preflight-only).")
    p.add_argument("--charge", type=int, default=0)
    p.add_argument("--multiplicity", type=int, default=1)
    p.add_argument("--mlff", choices=("none", "auto", "mace", "aimnet2"), default="none")
    p.add_argument("--crest-seeds", type=int, default=4)
    p.add_argument("--method", default="r2SCAN-D4")
    p.add_argument("--basis", default="def2-SVP")
    p.add_argument("--solvation", choices=("gas", "pcm", "ddcosmo"), default="gas")
    p.add_argument("--solvent-name", default=None)
    p.add_argument("--pcm-variant", choices=("C-PCM", "IEF-PCM"), default="C-PCM")
    p.add_argument("--frequencies", action="store_true")
    p.add_argument("--energy-window", type=float, default=4.0)
    p.add_argument("--max-refine", type=int, default=5)
    p.add_argument("--rot-const-rel-tol", type=float, default=conformer_dedup_ops.DEFAULT_XTB_ROT_CONST_REL_TOL)
    p.add_argument("--masses-json", type=Path, default=None, help="Optional per-atom AME2020 masses JSON (e.g. for d4-EC / DCOOR).")
    p.add_argument("--course-id", default="CHEM312")
    p.add_argument("--target-continuation", choices=("workstation", "colab_gpu"), default="workstation")
    p.add_argument("--cores", type=int, default=4)
    p.add_argument("--quick", action="store_true")
    p.add_argument("--preflight-only", action="store_true", help="Validate inputs + fuzzy filename suggestions without running engines.")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.preflight_only:
        try:
            receipt = preflight_validate(args)
        except FileNotFoundError as exc:
            print(f"PREFLIGHT_ERROR: {exc}", file=sys.stderr, flush=True)
            return 2
        print(json.dumps(receipt, indent=2), flush=True)
        return 0

    if not args.work or not args.out:
        print("ERROR: positional arguments `work` and `out` are required unless --preflight-only is set.", file=sys.stderr)
        return 2

    zip_path, sha_path, sha_full, _ = run_conformers_v13(args)
    print(json.dumps({"zip": str(zip_path), "sidecar": str(sha_path), "sha256": sha_full}, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
