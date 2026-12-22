#!/usr/bin/env python3
"""Zero-Install Student 3D Molecular Builder & NAS Atom-Ordering Validator (`UX-14`).

Clean CLI usable directly inside GitHub Codespaces without external desktop GUI software:
  - `--mode monomer --smiles <SMI> --out <xyz>`:
      RDKit ETKDGv3 3D embedding + MMFF94s force-field optimization (UFF fallback),
      atomic clash check, pure LF `.xyz` output.
  - `--mode dimer --monomer-a <xyz> --partner <H2O|CO2|D2O> --out <xyz>`:
      Clash-free 1:1 non-covalent dimer placement keeping ALL `monomer_a_atoms` FIRST,
      writing `partner_id=<partner>` in the comment line, and printing the exact
      `monomer_a_atoms` count for `04_crest_nci_dimer_bsse.yml`!
  - `--mode check-nas --input-dir <dir>`:
      Validates `R.xyz`, `Int_tet.xyz`, `P.xyz` (plus optional `TS1.xyz`/`TS2.xyz`) for
      identical atom count, identical element ordering, and zero atomic clashes (`>= 0.70 A`).
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import sys
from typing import Any, Sequence

import numpy as np

# AME2020 monoisotopic nuclear masses (amu) for common CHEM 312 / organic isotopes (POD4-05)
AME2020_ISOTOPE_MASSES_AMU: dict[tuple[str, int], float] = {
    ("H", 1): 1.00782503223,
    ("H", 2): 2.01410177812,
    ("D", 2): 2.01410177812,
    ("C", 12): 12.0000000,
    ("C", 13): 13.00335483507,
    ("N", 14): 14.00307400443,
    ("N", 15): 15.00010889888,
    ("O", 16): 15.99491461957,
    ("O", 18): 17.99915961286,
    ("F", 19): 18.99840316273,
    ("S", 32): 31.9720711744,
    ("S", 34): 33.96786701,
    ("Cl", 35): 34.968852682,
    ("Cl", 37): 36.965902602,
    ("Br", 79): 78.9183376,
    ("Br", 81): 80.9162897,
}
AME2020_PRINCIPAL_MASS_NUM: dict[str, int] = {
    "H": 1, "C": 12, "N": 14, "O": 16, "F": 19, "S": 32, "Cl": 35, "Br": 79,
}

PARTNER_TEMPLATES: dict[str, tuple[list[str], np.ndarray]] = {
    # Canonical equilibrium geometries (Angstrom) centered near origin;
    # D2O uses "H" symbol in XYZ to match V2_ALLOWED_ELEMENTS while tagging partner_id=D2O in comment.
    "H2O": (
        ["O", "H", "H"],
        np.array(
            [
                [0.000000, 0.000000, 0.000000],
                [0.757000, 0.586000, 0.000000],
                [-0.757000, 0.586000, 0.000000],
            ],
            dtype=np.float64,
        ),
    ),
    "D2O": (
        ["O", "H", "H"],
        np.array(
            [
                [0.000000, 0.000000, 0.000000],
                [0.757000, 0.586000, 0.000000],
                [-0.757000, 0.586000, 0.000000],
            ],
            dtype=np.float64,
        ),
    ),
    "CO2": (
        ["C", "O", "O"],
        np.array(
            [
                [0.000000, 0.000000, 0.000000],
                [1.162000, 0.000000, 0.000000],
                [-1.162000, 0.000000, 0.000000],
            ],
            dtype=np.float64,
        ),
    ),
}


def compute_hill_formula(symbols: Sequence[str]) -> str:
    counts = Counter(str(s).strip().capitalize() for s in symbols)
    parts: list[str] = []
    if "C" in counts:
        n_c = counts.pop("C")
        parts.append("C" if n_c == 1 else f"C{n_c}")
        if "H" in counts:
            n_h = counts.pop("H")
            parts.append("H" if n_h == 1 else f"H{n_h}")
    for el in sorted(counts):
        n_el = counts[el]
        parts.append(el if n_el == 1 else f"{el}{n_el}")
    return "".join(parts)


def compute_isotopic_hill_formula(symbols: Sequence[str], isotope_numbers: Sequence[int]) -> str:
    """Compute isotopic Hill formula preserving explicit D (2H) counts (e.g. C3D4O3, C4H3DO2, C3H4D2O4)."""
    iso_syms: list[str] = []
    for sym, iso in zip(symbols, isotope_numbers):
        s_clean = str(sym).strip().capitalize()
        if s_clean == "H" and int(iso) == 2:
            iso_syms.append("D")
        else:
            iso_syms.append(s_clean)
    return compute_hill_formula(iso_syms)


def _compute_masses_sha256(masses_amu: Sequence[float]) -> str:
    canonical = json.dumps([round(float(m), 9) for m in masses_amu], separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _resolve_monoisotopic_mass(symbol: str, isotope_num: int, periodic_table: Any | None = None) -> float:
    sym = str(symbol).strip().capitalize()
    iso = int(isotope_num) if int(isotope_num) > 0 else AME2020_PRINCIPAL_MASS_NUM.get(sym, 0)
    if (sym, iso) in AME2020_ISOTOPE_MASSES_AMU:
        return AME2020_ISOTOPE_MASSES_AMU[(sym, iso)]
    if periodic_table is not None:
        z = periodic_table.GetAtomicNumber(sym)
        if iso > 0:
            mass_val = float(periodic_table.GetMassForIsotope(z, iso))
            if mass_val > 0.0:
                return mass_val
        return float(periodic_table.GetMostCommonIsotopeMass(z))
    raise ValueError(f"Unsupported element/isotope ({sym}, {iso}) without RDKit PeriodicTable.")


def read_xyz(path: Path) -> tuple[list[str], np.ndarray, str]:
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    if len(lines) < 3:
        raise ValueError(f"Invalid XYZ file (too few lines): {path}")
    n_atoms = int(lines[0].strip())
    comment = lines[1].strip()
    if len(lines) < n_atoms + 2:
        raise ValueError(f"Truncated XYZ file {path}: expected {n_atoms} atoms.")
    symbols: list[str] = []
    coords: list[list[float]] = []
    for row in lines[2 : 2 + n_atoms]:
        parts = row.split()
        if len(parts) < 4:
            raise ValueError(f"Malformed XYZ row in {path}: {row!r}")
        symbols.append(parts[0].strip().capitalize())
        coords.append([float(parts[1]), float(parts[2]), float(parts[3])])
    return symbols, np.asarray(coords, dtype=np.float64), comment


def write_xyz(path: Path, symbols: Sequence[str], coords: np.ndarray, comment: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [str(len(symbols)), comment]
    for sym, xyz in zip(symbols, coords):
        rows.append(f"{sym:<2s} {float(xyz[0]):14.8f} {float(xyz[1]):14.8f} {float(xyz[2]):14.8f}")
    path.write_text("\n".join(rows) + "\n", encoding="utf-8", newline="\n")


def min_interatomic_distance(coords: np.ndarray) -> tuple[float, tuple[int, int] | None]:
    n = coords.shape[0]
    if n < 2:
        return float("inf"), None
    diff = coords[:, None, :] - coords[None, :, :]
    dist = np.linalg.norm(diff, axis=2)
    np.fill_diagonal(dist, np.inf)
    flat_idx = int(np.argmin(dist))
    i, j = divmod(flat_idx, n)
    return float(dist[i, j]), (int(i), int(j))


def min_cross_distance(coords_a: np.ndarray, coords_b: np.ndarray) -> float:
    diff = coords_a[:, None, :] - coords_b[None, :, :]
    dist = np.linalg.norm(diff, axis=2)
    return float(np.min(dist))


def build_monomer_from_smiles(
    *,
    smiles: str,
    out_path: Path,
    seed: int = 20261222,
    title: str | None = None,
    masses_out_path: Path | None = None,
) -> dict[str, Any]:
    """Generate a 3D monomer XYZ from SMILES using RDKit ETKDGv3 + MMFF94s, emitting isotope metadata for [2H] SMILES (POD4-05)."""
    from rdkit import Chem  # type: ignore[import-not-found]
    from rdkit.Chem import AllChem  # type: ignore[import-not-found]

    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        raise ValueError(f"Invalid SMILES string: {smiles!r}")
    mol_h = Chem.AddHs(mol)
    params = AllChem.ETKDGv3()
    params.randomSeed = int(seed)
    status = AllChem.EmbedMolecule(mol_h, params)
    if status != 0:
        params.useRandomCoords = True
        status = AllChem.EmbedMolecule(mol_h, params)
    if status != 0:
        raise RuntimeError(f"RDKit ETKDGv3 failed to embed 3D coordinates for SMILES {smiles!r}")

    ff_used = "MMFF94s"
    if AllChem.MMFFHasAllMoleculeParams(mol_h):
        AllChem.MMFFOptimizeMolecule(mol_h, mmffVariant="MMFF94s", maxIters=500)
    else:
        ff_used = "UFF"
        AllChem.UFFOptimizeMolecule(mol_h, maxIters=500)

    pt = Chem.GetPeriodicTable()
    conf = mol_h.GetConformer()
    symbols = [atom.GetSymbol() for atom in mol_h.GetAtoms()]
    isotope_numbers = [int(atom.GetIsotope()) for atom in mol_h.GetAtoms()]
    masses_amu = [
        _resolve_monoisotopic_mass(sym, iso, pt)
        for sym, iso in zip(symbols, isotope_numbers)
    ]
    masses_sha = _compute_masses_sha256(masses_amu)
    deuterium_count = sum(1 for sym, iso in zip(symbols, isotope_numbers) if sym == "H" and iso == 2)
    isotopic_formula = compute_isotopic_hill_formula(symbols, isotope_numbers)
    coords = np.asarray(
        [[conf.GetAtomPosition(i).x, conf.GetAtomPosition(i).y, conf.GetAtomPosition(i).z] for i in range(mol_h.GetNumAtoms())],
        dtype=np.float64,
    )
    coords -= np.mean(coords, axis=0, keepdims=True)
    min_d, _ = min_interatomic_distance(coords)
    if min_d < 0.70:
        raise RuntimeError(f"Generated monomer has atomic clash (min distance = {min_d:.4f} A < 0.70 A).")

    formula = compute_hill_formula(symbols)
    iso_tag = f" isotopic_formula={isotopic_formula} deuterium_count={deuterium_count}" if deuterium_count > 0 else ""
    comment = title or f"{formula} SMILES={smiles} RDKit_ETKDGv3_{ff_used}{iso_tag}"
    write_xyz(out_path, symbols, coords, comment)

    written_masses_json: str | None = None
    target_masses_path = masses_out_path
    if target_masses_path is None and (deuterium_count > 0 or any(iso > 0 for iso in isotope_numbers)):
        target_masses_path = out_path.with_name(f"{out_path.stem}_isotopes.json")
    if target_masses_path is not None:
        target_masses_path.parent.mkdir(parents=True, exist_ok=True)
        iso_payload = {
            "schema": "cochem.isotope-masses/1",
            "xyz_file": out_path.name,
            "smiles": smiles,
            "hill_formula": formula,
            "isotopic_hill_formula": isotopic_formula,
            "deuterium_count": deuterium_count,
            "symbols": symbols,
            "isotope_numbers": isotope_numbers,
            "masses_amu": masses_amu,
            "masses_amu_sha256": masses_sha,
        }
        target_masses_path.write_text(json.dumps(iso_payload, indent=2) + "\n", encoding="utf-8", newline="\n")
        written_masses_json = str(target_masses_path.resolve())

    return {
        "mode": "monomer",
        "out": str(out_path.resolve()),
        "smiles": smiles,
        "formula": formula,
        "isotopic_hill_formula": isotopic_formula,
        "deuterium_count": deuterium_count,
        "n_atoms": len(symbols),
        "masses_amu": masses_amu,
        "masses_amu_sha256": masses_sha,
        "isotopes_json": written_masses_json,
        "force_field": ff_used,
        "min_interatomic_dist_ang": round(min_d, 4),
    }


def build_dimer_with_partner(
    *,
    monomer_a_path: Path,
    partner: str,
    out_path: Path,
    target_separation_ang: float = 2.90,
    masses_out_path: Path | None = None,
) -> dict[str, Any]:
    """Place partner (`H2O`, `CO2`, `D2O`) clash-free next to `monomer_a` keeping monomer A atoms FIRST."""
    partner_key = partner.strip().upper()
    if partner_key not in PARTNER_TEMPLATES:
        raise ValueError(f"Unsupported partner {partner!r}; choose from {sorted(PARTNER_TEMPLATES)}.")

    syms_a, coords_a, _ = read_xyz(monomer_a_path.resolve())
    syms_b, coords_b_base = PARTNER_TEMPLATES[partner_key]
    centroid_a = np.mean(coords_a, axis=0)

    # Prefer placing near a heteroatom acceptor (O/N/F) on monomer A facing outward from centroid
    anchor_indices = [i for i, s in enumerate(syms_a) if s in ("O", "N", "F")]
    if not anchor_indices:
        anchor_indices = [int(np.argmax(np.linalg.norm(coords_a - centroid_a, axis=1)))]

    candidate_dirs: list[tuple[np.ndarray, np.ndarray]] = []
    for idx in anchor_indices:
        anchor = coords_a[idx]
        outward = anchor - centroid_a
        norm = float(np.linalg.norm(outward))
        direction = outward / norm if norm > 1e-6 else np.array([1.0, 0.0, 0.0], dtype=np.float64)
        candidate_dirs.append((anchor, direction))
    # Fallback cardinal directions around bounding box
    for vec in (
        np.array([1.0, 0.0, 0.0]),
        np.array([-1.0, 0.0, 0.0]),
        np.array([0.0, 1.0, 0.0]),
        np.array([0.0, -1.0, 0.0]),
        np.array([0.0, 0.0, 1.0]),
        np.array([0.0, 0.0, -1.0]),
    ):
        candidate_dirs.append((centroid_a, vec))

    # Align H2O/D2O so one H points roughly toward the acceptor, or CO2 perpendicular/T-shaped
    best_coords_b: np.ndarray | None = None
    best_cross_dist = -1.0
    sep_start = max(2.2, float(target_separation_ang))

    for dist_step in (sep_start, sep_start + 0.4, sep_start + 0.9, sep_start + 1.5, sep_start + 2.5):
        for anchor, direction in candidate_dirs:
            # Build simple orthonormal frame with +x along direction
            d_unit = direction / max(float(np.linalg.norm(direction)), 1e-9)
            ref = np.array([0.0, 0.0, 1.0]) if abs(d_unit[2]) < 0.9 else np.array([0.0, 1.0, 0.0])
            u_vec = np.cross(d_unit, ref)
            u_vec /= float(np.linalg.norm(u_vec))
            v_vec = np.cross(d_unit, u_vec)
            rot = np.column_stack([d_unit, u_vec, v_vec])
            # Place partner center at anchor + dist_step * d_unit
            b_placed = (coords_b_base @ rot.T) + (anchor + dist_step * d_unit)
            cross_d = min_cross_distance(coords_a, b_placed)
            if cross_d >= 1.95:
                if best_coords_b is None or abs(cross_d - 2.35) < abs(best_cross_dist - 2.35):
                    best_coords_b = b_placed
                    best_cross_dist = cross_d
        if best_coords_b is not None:
            break

    if best_coords_b is None:
        # Guaranteed clash-free placement outside monomer A bounding radius
        max_r_a = float(np.max(np.linalg.norm(coords_a - centroid_a, axis=1)))
        best_coords_b = coords_b_base + centroid_a + np.array([max_r_a + 3.2, 0.0, 0.0])
        best_cross_dist = min_cross_distance(coords_a, best_coords_b)

    all_syms = list(syms_a) + list(syms_b)
    all_coords = np.vstack([coords_a, best_coords_b])
    min_all, _ = min_interatomic_distance(all_coords)
    if min_all < 0.70 or best_cross_dist < 1.70:
        raise RuntimeError(
            f"Unable to place {partner_key} clash-free (min_all={min_all:.3f} A, min_cross={best_cross_dist:.3f} A)."
        )

    formula = compute_hill_formula(all_syms)
    comment = (
        f"{formula} 1:1 NCI dimer partner_id={partner_key} monomer_a_atoms={len(syms_a)} "
        f"min_cross_dist_A={best_cross_dist:.3f}"
    )
    write_xyz(out_path, all_syms, all_coords, comment)

    # Propagate/emit per-atom isotope masses when monomer A has companion *_isotopes.json or partner == D2O (POD4-05/POD5-14)
    mon_iso_path = monomer_a_path.resolve().with_name(f"{monomer_a_path.stem}_isotopes.json")
    masses_a: list[float]
    iso_a: list[int]
    if mon_iso_path.is_file():
        mon_iso_doc = json.loads(mon_iso_path.read_text(encoding="utf-8"))
        masses_a = [float(x) for x in mon_iso_doc["masses_amu"]]
        iso_a = [int(x) for x in mon_iso_doc.get("isotope_numbers", [0] * len(syms_a))]
    else:
        masses_a = [_resolve_monoisotopic_mass(s, 0) for s in syms_a]
        iso_a = [0] * len(syms_a)

    if partner_key == "D2O":
        iso_b = [16 if s == "O" else 2 for s in syms_b]
    else:
        iso_b = [0] * len(syms_b)
    masses_b = [_resolve_monoisotopic_mass(s, iso) for s, iso in zip(syms_b, iso_b)]
    all_masses = masses_a + masses_b
    all_isos = iso_a + iso_b
    all_masses_sha = _compute_masses_sha256(all_masses)
    deut_total = sum(1 for s, iso in zip(all_syms, all_isos) if s == "H" and iso == 2)
    iso_formula = compute_isotopic_hill_formula(all_syms, all_isos)

    written_masses_json: str | None = None
    target_masses_path = masses_out_path
    if target_masses_path is None and deut_total > 0:
        target_masses_path = out_path.with_name(f"{out_path.stem}_isotopes.json")
    if target_masses_path is not None:
        target_masses_path.parent.mkdir(parents=True, exist_ok=True)
        iso_doc = {
            "schema": "cochem.isotope-masses/1",
            "xyz_file": out_path.name,
            "partner_id": partner_key,
            "monomer_a_atoms": len(syms_a),
            "hill_formula": formula,
            "isotopic_hill_formula": iso_formula,
            "deuterium_count": deut_total,
            "symbols": all_syms,
            "isotope_numbers": all_isos,
            "masses_amu": all_masses,
            "masses_amu_sha256": all_masses_sha,
        }
        target_masses_path.write_text(json.dumps(iso_doc, indent=2) + "\n", encoding="utf-8", newline="\n")
        written_masses_json = str(target_masses_path.resolve())

    return {
        "mode": "dimer",
        "out": str(out_path.resolve()),
        "partner_id": partner_key,
        "monomer_a_atoms": len(syms_a),
        "monomer_b_atoms": len(syms_b),
        "total_atoms": len(all_syms),
        "formula": formula,
        "isotopic_hill_formula": iso_formula,
        "deuterium_count": deut_total,
        "masses_amu": all_masses,
        "masses_amu_sha256": all_masses_sha,
        "isotopes_json": written_masses_json,
        "min_inter_monomer_dist_ang": round(best_cross_dist, 4),
        "min_interatomic_dist_ang": round(min_all, 4),
    }


def check_nas_directory(
    *,
    input_dir: Path,
    required_files: Sequence[str] = ("R.xyz", "Int_tet.xyz", "P.xyz"),
    optional_files: Sequence[str] = ("TS1.xyz", "TS2.xyz"),
    min_dist_ang: float = 0.70,
) -> dict[str, Any]:
    """Validate NAS reaction stationary-point XYZs for identical atom count, element order, and no clashes."""
    root = input_dir.resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"NAS input directory does not exist: {root}")

    errors: list[str] = []
    files_checked: list[dict[str, Any]] = []
    present_paths: list[Path] = []

    for req in required_files:
        p = root / req
        if not p.is_file():
            errors.append(f"MISSING_REQUIRED_FILE: {req} not found in {root}")
        else:
            present_paths.append(p)
    for opt in optional_files:
        p = root / opt
        if p.is_file():
            present_paths.append(p)

    ref_symbols: list[str] | None = None
    ref_name: str | None = None

    for p in present_paths:
        try:
            syms, coords, _ = read_xyz(p)
        except Exception as exc:
            errors.append(f"PARSE_ERROR ({p.name}): {exc}")
            continue
        min_d, pair = min_interatomic_distance(coords)
        clash = min_d < float(min_dist_ang)
        if clash:
            errors.append(
                f"ATOMIC_CLASH ({p.name}): atoms {pair} separated by {min_d:.4f} A (< {min_dist_ang:.2f} A)."
            )
        if ref_symbols is None:
            ref_symbols = syms
            ref_name = p.name
        else:
            if len(syms) != len(ref_symbols):
                errors.append(
                    f"ATOM_COUNT_MISMATCH ({p.name} vs {ref_name}): {len(syms)} != {len(ref_symbols)} atoms."
                )
            elif syms != ref_symbols:
                first_diff = next(i for i, (a, b) in enumerate(zip(syms, ref_symbols)) if a != b)
                errors.append(
                    f"ELEMENT_ORDER_MISMATCH ({p.name} vs {ref_name}): atom index {first_diff} is "
                    f"{syms[first_diff]!r} vs {ref_symbols[first_diff]!r}."
                )
        files_checked.append(
            {
                "file": p.name,
                "n_atoms": len(syms),
                "formula": compute_hill_formula(syms),
                "min_interatomic_dist_ang": round(min_d, 4) if math.isfinite(min_d) else None,
                "clash_free": not clash,
            }
        )

    return {
        "mode": "check-nas",
        "input_dir": str(root),
        "valid": len(errors) == 0,
        "n_atoms": len(ref_symbols) if ref_symbols is not None else 0,
        "formula": compute_hill_formula(ref_symbols) if ref_symbols is not None else None,
        "optional_ts_checked": [p.name for p in present_paths if p.name in optional_files],
        "files_checked": files_checked,
        "errors": errors,
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Zero-Install Student 3D Monomer/Dimer XYZ Builder & NAS Ordering Checker (UX-14)."
    )
    p.add_argument("--mode", required=True, choices=("monomer", "dimer", "check-nas"))
    p.add_argument("--smiles", default=None, help="SMILES string (--mode monomer).")
    p.add_argument("--monomer-a", type=Path, default=None, help="Monomer A XYZ path (--mode dimer).")
    p.add_argument("--partner", default=None, choices=("H2O", "CO2", "D2O", "h2o", "co2", "d2o"), help="Partner molecule (--mode dimer).")
    p.add_argument("--input-dir", type=Path, default=None, help="Directory with R.xyz, Int_tet.xyz, P.xyz (--mode check-nas).")
    p.add_argument("--out", type=Path, default=None, help="Output XYZ file path (--mode monomer or dimer).")
    p.add_argument("--masses-out", type=Path, default=None, help="Optional output path for per-atom isotope masses JSON (auto-written for [2H] SMILES and D2O dimers).")
    p.add_argument("--seed", type=int, default=20261222, help="RDKit ETKDGv3 RNG seed.")
    p.add_argument("--title", default=None, help="Optional XYZ comment line (--mode monomer).")
    p.add_argument("--separation-ang", type=float, default=2.90, help="Target intermolecular separation in Angstrom (--mode dimer).")
    p.add_argument("--min-dist-ang", type=float, default=0.70, help="Minimum clash threshold in Angstrom (--mode check-nas).")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.mode == "monomer":
        if not args.smiles or args.out is None:
            print("ERROR: --mode monomer requires --smiles and --out.", file=sys.stderr)
            return 2
        res = build_monomer_from_smiles(
            smiles=args.smiles,
            out_path=args.out,
            seed=args.seed,
            title=args.title,
            masses_out_path=args.masses_out,
        )
        print(json.dumps(res, indent=2))
        return 0

    if args.mode == "dimer":
        if args.monomer_a is None or not args.partner or args.out is None:
            print("ERROR: --mode dimer requires --monomer-a, --partner, and --out.", file=sys.stderr)
            return 2
        res = build_dimer_with_partner(
            monomer_a_path=args.monomer_a,
            partner=args.partner,
            out_path=args.out,
            target_separation_ang=args.separation_ang,
            masses_out_path=args.masses_out,
        )
        print(json.dumps(res, indent=2))
        print(f"monomer_a_atoms={res['monomer_a_atoms']} (use this exact value in 04_crest_nci_dimer_bsse.yml)")
        return 0

    if args.mode == "check-nas":
        if args.input_dir is None:
            print("ERROR: --mode check-nas requires --input-dir.", file=sys.stderr)
            return 2
        res = check_nas_directory(input_dir=args.input_dir, min_dist_ang=args.min_dist_ang)
        print(json.dumps(res, indent=2))
        return 0 if res["valid"] else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
