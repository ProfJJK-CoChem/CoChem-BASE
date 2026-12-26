#!/usr/bin/env python3
"""Zero-Install Student 3D Molecular Builder & NAS Atom-Ordering Validator (`UX-14`).

Clean CLI usable directly inside GitHub Codespaces without external desktop GUI software:
  - `--mode monomer --smiles <SMI> --out <xyz>`:
      RDKit ETKDGv3 3D embedding + MMFF94s force-field optimization (UFF fallback),
      atomic clash check, pure LF `.xyz` output.
  - `--mode dimer --monomer-a <xyz> [--partner <H2O|CO2|D2O|EC_EMC_heterodimer|EC_homodimer|auto>] [--monomer-b <xyz>] --out <xyz>`:
      Clash-free 1:1 non-covalent dimer placement keeping ALL `monomer_a_atoms` FIRST,
      writing `partner_id=<partner> monomer_a_atoms=<N_A>` in the comment line, propagating
      deuterium isotope metadata (`*_isotopes.json`), and printing the exact
      `monomer_a_atoms` count for `04_crest_nci_dimer_bsse.yml`!
  - `--mode check-nas --input-dir <dir> [--target-card <json>]`:
      Validates `R.xyz`, `Int_tet.xyz`, `P.xyz` (plus optional `TS1.xyz`/`TS2.xyz`) for
      identical atom count, identical element ordering, zero atomic clashes (`>= 0.70 A`),
      and optional TargetCard `wk10_track_b_nas_guardrails` stoichiometry & InChIKey-14 parity.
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
    iso = int(isotope_num)
    if sym == "D":
        sym = "H"
        if iso <= 0:
            iso = 2
    pt = periodic_table
    if pt is None:
        try:
            from rdkit import Chem
            pt = Chem.GetPeriodicTable()
        except Exception:
            pt = None
    if pt is not None:
        z = pt.GetAtomicNumber(sym)
        if iso > 0:
            mass_val = float(pt.GetMassForIsotope(z, iso))
            if mass_val > 0.0:
                return mass_val
        return float(pt.GetMostCommonIsotopeMass(z))
    try:
        import mendeleev
        el = mendeleev.element(sym)
        if iso > 0:
            for item in el.isotopes:
                if int(item.mass_number) == iso and item.mass is not None:
                    return float(item.mass)
        for item in sorted(el.isotopes, key=lambda x: float(x.abundance or 0.0), reverse=True):
            if item.mass is not None:
                return float(item.mass)
    except Exception:
        pass
    raise ValueError(f"Unsupported element/isotope ({sym}, {iso}) without dynamic mass provider.")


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


_CANONICAL_PARTNER_TAGS: dict[str, str] = {
    "h2o": "H2O",
    "co2": "CO2",
    "d2o": "D2O",
    "ec_emc_heterodimer": "EC_EMC_heterodimer",
    "ec_homodimer": "EC_homodimer",
    "emc_h2o": "EMC_H2O",
    "emc_co2": "EMC_CO2",
}


def _element_counts_normalized(symbols: Sequence[str]) -> dict[str, int]:
    norm = ["H" if str(s).strip().capitalize() == "D" else str(s).strip().capitalize() for s in symbols]
    return dict(sorted(Counter(norm).items()))


def _detect_dimer_partner_tag(
    syms_a: Sequence[str],
    syms_b: Sequence[str],
    *,
    explicit_partner: str | None = None,
    b_has_deuterium: bool = False,
) -> str:
    raw = (explicit_partner or "").strip()
    if raw and raw.lower() != "auto":
        return _CANONICAL_PARTNER_TAGS.get(raw.lower(), raw)
    counts_a = _element_counts_normalized(syms_a)
    counts_b = _element_counts_normalized(syms_b)
    if counts_b == {"H": 2, "O": 1}:
        return "D2O" if b_has_deuterium else "H2O"
    if counts_b == {"C": 1, "O": 2}:
        return "CO2"
    ec_counts = {"C": 3, "H": 4, "O": 3}
    emc_counts = {"C": 4, "H": 8, "O": 3}
    if counts_a == ec_counts and counts_b == emc_counts:
        return "EC_EMC_heterodimer"
    if counts_a == ec_counts and counts_b == ec_counts:
        return "EC_homodimer"
    if counts_a == counts_b:
        norm_b = ["H" if str(s).strip().capitalize() == "D" else str(s).strip().capitalize() for s in syms_b]
        return f"{compute_hill_formula(norm_b)}_homodimer"
    norm_b = ["H" if str(s).strip().capitalize() == "D" else str(s).strip().capitalize() for s in syms_b]
    return compute_hill_formula(norm_b)


def _load_monomer_isotopes(
    monomer_path: Path,
    raw_symbols: Sequence[str],
) -> tuple[list[str], list[float], list[int]]:
    """Return (xyz_symbols_H_normalized, masses_amu, isotope_numbers) for a monomer XYZ."""
    norm_syms = ["H" if str(s).strip().capitalize() == "D" else str(s).strip().capitalize() for s in raw_symbols]
    mon_iso_path = monomer_path.resolve().with_name(f"{monomer_path.stem}_isotopes.json")
    if mon_iso_path.is_file():
        mon_iso_doc = json.loads(mon_iso_path.read_text(encoding="utf-8"))
        masses = [float(x) for x in mon_iso_doc["masses_amu"]]
        isos = [int(x) for x in mon_iso_doc.get("isotope_numbers", [0] * len(norm_syms))]
        if len(masses) != len(norm_syms) or len(isos) != len(norm_syms):
            raise ValueError(
                f"Companion isotope JSON {mon_iso_path.name} length ({len(masses)}) != "
                f"monomer atom count ({len(norm_syms)})."
            )
        return norm_syms, masses, isos
    isos = [2 if str(s).strip().capitalize() == "D" else 0 for s in raw_symbols]
    masses = [_resolve_monoisotopic_mass(s, iso) for s, iso in zip(norm_syms, isos)]
    return norm_syms, masses, isos


def build_dimer_with_partner(
    *,
    monomer_a_path: Path,
    partner: str | None = None,
    out_path: Path,
    monomer_b_path: Path | None = None,
    target_separation_ang: float = 2.90,
    masses_out_path: Path | None = None,
) -> dict[str, Any]:
    """Place partner (`H2O`, `CO2`, `D2O`) or general `--monomer-b` XYZ clash-free next to `monomer_a` keeping monomer A atoms FIRST."""
    syms_a_raw, coords_a, _ = read_xyz(monomer_a_path.resolve())
    syms_a, masses_a, iso_a = _load_monomer_isotopes(monomer_a_path, syms_a_raw)

    if monomer_b_path is not None:
        syms_b_raw, coords_b_raw, _ = read_xyz(monomer_b_path.resolve())
        syms_b, masses_b, iso_b = _load_monomer_isotopes(monomer_b_path, syms_b_raw)
        coords_b_base = coords_b_raw - np.mean(coords_b_raw, axis=0, keepdims=True)
        b_has_deut = any(s == "H" and iso == 2 for s, iso in zip(syms_b, iso_b))
        partner_key = _detect_dimer_partner_tag(
            syms_a,
            syms_b,
            explicit_partner=partner,
            b_has_deuterium=b_has_deut,
        )
    else:
        if not partner:
            raise ValueError("Either --partner (H2O|CO2|D2O) or --monomer-b <xyz> must be provided.")
        partner_key = partner.strip().upper()
        if partner_key not in PARTNER_TEMPLATES:
            raise ValueError(
                f"Unsupported built-in partner {partner!r}; choose from {sorted(PARTNER_TEMPLATES)} "
                "or pass --monomer-b <xyz> for general monomer-B dimers (e.g. EC_EMC_heterodimer, EC_homodimer)."
            )
        syms_b, coords_b_base = PARTNER_TEMPLATES[partner_key]
        if partner_key == "D2O":
            iso_b = [16 if s == "O" else 2 for s in syms_b]
        else:
            iso_b = [0] * len(syms_b)
        masses_b = [_resolve_monoisotopic_mass(s, iso) for s, iso in zip(syms_b, iso_b)]

    centroid_a = np.mean(coords_a, axis=0)
    max_r_b = float(np.max(np.linalg.norm(coords_b_base, axis=1))) if len(coords_b_base) > 0 else 0.0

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

    best_coords_b: np.ndarray | None = None
    best_cross_dist = -1.0
    sep_start = max(2.2, float(target_separation_ang))
    dist_steps = [
        sep_start,
        sep_start + 0.4,
        sep_start + 0.9,
        sep_start + 1.5,
        sep_start + 2.5,
    ]
    if max_r_b > 1.5:
        for extra in (0.6, 1.2, 2.0, 3.0):
            dist_steps.append(sep_start + max_r_b + extra)

    for dist_step in dist_steps:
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
        # Guaranteed clash-free placement outside monomer A + monomer B bounding radii
        max_r_a = float(np.max(np.linalg.norm(coords_a - centroid_a, axis=1)))
        best_coords_b = coords_b_base + centroid_a + np.array([max_r_a + max_r_b + 3.2, 0.0, 0.0])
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


def _compute_xyz_inchikey_14(path: Path, *, charge: int) -> str:
    """Compute 14-character connectivity block of InChIKey from a 3D XYZ file via RDKit DetermineBonds."""
    from rdkit import Chem  # type: ignore[import-not-found]
    from rdkit.Chem import rdDetermineBonds  # type: ignore[import-not-found]

    mol = Chem.MolFromXYZFile(str(path))
    if mol is None:
        raise ValueError(f"RDKit failed to parse XYZ file: {path.name}")
    rdDetermineBonds.DetermineBonds(mol, charge=int(charge))
    return str(Chem.MolToInchiKey(mol))[:14]


def check_nas_directory(
    *,
    input_dir: Path,
    required_files: Sequence[str] = ("R.xyz", "Int_tet.xyz", "P.xyz"),
    optional_files: Sequence[str] = ("TS1.xyz", "TS2.xyz"),
    min_dist_ang: float = 0.70,
    target_card_path: Path | None = None,
) -> dict[str, Any]:
    """Validate NAS reaction stationary-point XYZs for identical atom count, element order, no clashes, and optional TargetCard parity."""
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

    target_card_summary: dict[str, Any] | None = None
    if target_card_path is not None:
        tc_res = target_card_path.resolve()
        if not tc_res.is_file():
            raise FileNotFoundError(f"TargetCard JSON does not exist: {tc_res}")
        card = json.loads(tc_res.read_text(encoding="utf-8"))
        guard = card.get("wk10_track_b_nas_guardrails")
        if not isinstance(guard, dict):
            errors.append(f"TARGET_CARD_MISSING_NAS_GUARDRAILS: {tc_res.name} lacks wk10_track_b_nas_guardrails.")
        else:
            exp_n = int(guard["conserved_n_atoms_total"])
            exp_counts = {str(k): int(v) for k, v in guard["conserved_element_counts"].items()}
            guard_charge = int(guard.get("charge", 0))
            if ref_symbols is not None:
                actual_counts = dict(sorted(Counter(ref_symbols).items()))
                if len(ref_symbols) != exp_n:
                    errors.append(
                        f"TARGET_CARD_ATOM_COUNT_MISMATCH: directory has {len(ref_symbols)} atoms, "
                        f"{card.get('team_id')} TargetCard expects {exp_n}."
                    )
                if actual_counts != dict(sorted(exp_counts.items())):
                    errors.append(
                        f"TARGET_CARD_ELEMENT_COUNTS_MISMATCH: directory has {actual_counts}, "
                        f"{card.get('team_id')} TargetCard expects {dict(sorted(exp_counts.items()))}."
                    )
            expected_ik_map = {
                "R.xyz": str(guard.get("reactant_inchikey_connectivity_14") or "").strip(),
                "Int_tet.xyz": str(guard.get("int_tet_inchikey_connectivity_14") or "").strip(),
                "P.xyz": str(guard.get("product_inchikey_connectivity_14") or "").strip(),
            }
            observed_ik_map: dict[str, str | None] = {}
            for fname, exp_ik in expected_ik_map.items():
                fp = root / fname
                if not fp.is_file() or not exp_ik:
                    continue
                try:
                    obs_ik = _compute_xyz_inchikey_14(fp, charge=guard_charge)
                except Exception as exc:
                    obs_ik = None
                    errors.append(f"INCHIKEY_COMPUTE_ERROR ({fname}): {exc}")
                observed_ik_map[fname] = obs_ik
                if obs_ik is not None and obs_ik != exp_ik:
                    errors.append(
                        f"TARGET_CARD_INCHIKEY_MISMATCH ({fname}): got {obs_ik}, "
                        f"expected {exp_ik} ({card.get('team_id')})."
                    )
            target_card_summary = {
                "team_id": card.get("team_id"),
                "charge": guard_charge,
                "expected_n_atoms": exp_n,
                "expected_element_counts": dict(sorted(exp_counts.items())),
                "observed_inchikey_connectivity_14": observed_ik_map,
            }

    out_doc: dict[str, Any] = {
        "mode": "check-nas",
        "input_dir": str(root),
        "valid": len(errors) == 0,
        "n_atoms": len(ref_symbols) if ref_symbols is not None else 0,
        "formula": compute_hill_formula(ref_symbols) if ref_symbols is not None else None,
        "optional_ts_checked": [p.name for p in present_paths if p.name in optional_files],
        "files_checked": files_checked,
        "errors": errors,
    }
    if target_card_summary is not None:
        out_doc["target_card_validation"] = target_card_summary
    return out_doc


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Zero-Install Student 3D Monomer/Dimer XYZ Builder & NAS Ordering Checker (UX-14)."
    )
    p.add_argument("--mode", required=True, choices=("monomer", "dimer", "check-nas"))
    p.add_argument("--smiles", default=None, help="SMILES string (--mode monomer).")
    p.add_argument("--monomer-a", type=Path, default=None, help="Monomer A XYZ path (--mode dimer).")
    p.add_argument("--monomer-b", type=Path, default=None, help="Optional general Monomer B XYZ path (--mode dimer, e.g. EMC or EC).")
    p.add_argument(
        "--partner",
        default=None,
        choices=(
            "H2O",
            "CO2",
            "D2O",
            "h2o",
            "co2",
            "d2o",
            "EC_EMC_heterodimer",
            "ec_emc_heterodimer",
            "EC_homodimer",
            "ec_homodimer",
            "auto",
            "AUTO",
        ),
        help="Partner molecule or explicit dimer tag (--mode dimer; optional when --monomer-b is provided).",
    )
    p.add_argument("--input-dir", type=Path, default=None, help="Directory with R.xyz, Int_tet.xyz, P.xyz (--mode check-nas).")
    p.add_argument("--target-card", type=Path, default=None, help="Optional TEAM_0X_TargetCard.json for stoichiometry & InChIKey-14 validation (--mode check-nas).")
    p.add_argument("--out", type=Path, default=None, help="Output XYZ file path (--mode monomer or dimer).")
    p.add_argument("--masses-out", type=Path, default=None, help="Optional output path for per-atom isotope masses JSON (auto-written for [2H] SMILES, deuterated monomers, and D2O dimers).")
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
        if args.monomer_a is None or args.out is None or (not args.partner and args.monomer_b is None):
            print("ERROR: --mode dimer requires --monomer-a, --out, and either --partner or --monomer-b.", file=sys.stderr)
            return 2
        res = build_dimer_with_partner(
            monomer_a_path=args.monomer_a,
            partner=args.partner,
            monomer_b_path=args.monomer_b,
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
        res = check_nas_directory(
            input_dir=args.input_dir,
            min_dist_ang=args.min_dist_ang,
            target_card_path=args.target_card,
        )
        print(json.dumps(res, indent=2))
        return 0 if res["valid"] else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
