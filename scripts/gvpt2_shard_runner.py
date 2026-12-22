#!/usr/bin/env python3
"""Deterministic Dynamic N-Shard (Default K=12) Barone GVPT2 Displaced-Geometry Hessian Runner & Aggregator.

CHEM 312 Module 3 (Cumberland University / Tennessee Tech University) — Implements dynamic
N-shard parallel partitioning (`DEFAULT_N_SHARDS = 12`, shard IDs `0..n_shards-1`) of
displaced-geometry Cartesian/normal-mode Hessians and exact central-difference cubic (phi_ijk)
& semi-diagonal quartic (phi_iikk) aggregation for Barone GVPT2 anharmonic vibrational
frequencies with Martin Fermi-resonance screening and rovibrational VPT2 constants.

Key invariants:
  - Deterministic N-shard partitioning (`shard_id in 0..n_shards-1`, default `DEFAULT_N_SHARDS = 12`):
    100% displacement coverage, 0 overlap across shards.
  - Fail-closed incomplete-shard guard: derives expected shard IDs dynamically from `plan["n_shards"]`;
    if ANY shard `0..n_shards-1` (e.g., shard 11 in a 12-shard plan) or expected displacement is
    absent, downstream anharmonic results are explicitly marked "PENDING" (never fabricated or
    substituted with harmonic values).
  - Explicit per-atom `masses_amu` enforcement (POD5-14): whenever deuterium / isotopologue mode
    is requested, requires explicit per-atom masses with deuterium mass `2.01410177812` u and
    hashes `masses_amu` into the SHA-256 manifest.
  - Pure dimensionless reduced normal-coordinate VPT2 formulas (Barone 2005)
    with Martin Fermi Type-I/Type-II resonance screening.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

DEFAULT_N_SHARDS = 12
DEFAULT_GVPT2_STEP_Q = 0.04
MIN_GVPT2_STEP_Q = 0.025
MAX_GVPT2_STEP_Q = 0.05
LAM_CUTOFF_CM1 = 120.0
DEFAULT_GVPT2_METHOD = "r2SCAN-D4"
ANHARMONIC_SCOPE = (
    "fermi_type_I_II_polyad_GVPT2_frequencies_harmonic_IR_intensities_no_darling_dennison"
)
HARTREE_TO_CM1 = 219474.63136320
# Exact CODATA constants for rotational-vibrational spectroscopy:
# B_unit = h / (8 * pi^2 * c) in cm^-1 * amu * Angstrom^2
B_UNIT_CM1_AMU_A2 = 16.857629206
CM1_TO_MHZ = 29979.2458
CM1_TO_KHZ = 29979245.8
BOHR_TO_ANGSTROM = 0.529177210903
AMU_TO_ELECTRON_MASS = 1822.888486209
DEUTERIUM_MASS_AMU = 2.01410177812


def compute_masses_sha256(masses_amu: Sequence[float]) -> str:
    """Compute canonical SHA-256 hex digest of explicit per-atom masses_amu vector (POD5-14)."""
    canonical = json.dumps([round(float(m), 9) for m in masses_amu], separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def load_masses_amu_from_json(path: Path) -> list[float]:
    resolved = Path(path).resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"Masses JSON not found: {resolved}")
    raw = json.loads(resolved.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        return [float(x) for x in raw]
    if isinstance(raw, Mapping) and isinstance(raw.get("masses_amu"), list):
        return [float(x) for x in raw["masses_amu"]]
    raise ValueError(f"Masses JSON {resolved.name} must be a list of floats or contain 'masses_amu'.")


def validate_isotope_masses_amu(
    symbols: Sequence[str],
    masses_amu: Sequence[float] | None,
    *,
    deuterium_count: int = 0,
    isotopologue_mode: bool = False,
) -> tuple[list[float] | None, str | None]:
    """Enforce explicit per-atom masses_amu (with D=2.01410177812 u) for deuterium/isotopologue runs (POD5-14)."""
    n_at = len(symbols)
    d_sym_count = sum(1 for s in symbols if str(s).strip().upper() == "D")
    requires_explicit = bool(isotopologue_mode) or int(deuterium_count) > 0 or d_sym_count > 0

    if masses_amu is None:
        if requires_explicit:
            raise ValueError(
                f"EXPLICIT_ISOTOPE_MASSES_REQUIRED: Deuterium/isotopologue mode "
                f"(isotopologue_mode={isotopologue_mode}, deuterium_count={deuterium_count}, D_symbols={d_sym_count}) "
                f"requires an explicit per-atom masses_amu vector (length {n_at} with D={DEUTERIUM_MASS_AMU} u); "
                "refusing silent 1H principal-isotope fallback."
            )
        return None, None

    masses_list = [float(m) for m in masses_amu]
    if len(masses_list) != n_at:
        raise ValueError(f"Expected masses_amu length {n_at}, got {len(masses_list)}.")
    if not all(math.isfinite(m) and m > 0.0 for m in masses_list):
        raise ValueError("All entries in masses_amu must be finite and strictly positive.")

    if requires_explicit:
        d_needed = max(int(deuterium_count), d_sym_count)
        if d_needed > 0:
            d_found = sum(1 for m in masses_list if abs(m - DEUTERIUM_MASS_AMU) < 0.01)
            if d_found < d_needed:
                raise ValueError(
                    f"DEUTERIUM_MASS_MISMATCH: Expected at least {d_needed} deuterium atom(s) "
                    f"(~{DEUTERIUM_MASS_AMU} u) in masses_amu, found {d_found}."
                )
    return masses_list, compute_masses_sha256(masses_list)


def _resolve_atomic_masses_amu(symbols: Sequence[str]) -> np.ndarray:
    """Resolve exact principal monoisotopic nuclear masses (amu) dynamically.

    Never falls back to terrestrial isotope-averaged atomic weights (`MASSES` / `atomic_weight`).
    Fails closed if symbol 'D' is present without explicit per-atom `masses_amu`.
    """
    if any(str(s).strip().upper() == "D" for s in symbols):
        raise ValueError(
            "EXPLICIT_ISOTOPE_MASSES_REQUIRED: Symbol 'D' requires explicit per-atom masses_amu "
            f"(with D={DEUTERIUM_MASS_AMU} u); refusing principal-isotope lookup that could map D to 1H."
        )
    try:
        from cochem_base.core_engine.cochem_mass_resolver import get_dynamic_atomic_mass  # type: ignore[import-not-found]

        return np.asarray([float(get_dynamic_atomic_mass(s)) for s in symbols], dtype=np.float64)
    except (ImportError, ModuleNotFoundError, AttributeError, RuntimeError, ValueError):
        mass_resolver_missing = True
        _ = mass_resolver_missing
    try:
        from pyscf import gto  # type: ignore[import-not-found]
        from pyscf.data import elements as pyscf_elements  # type: ignore[import-not-found]

        table = getattr(pyscf_elements, "COMMON_ISOTOPE_MASSES", None)
        if table is not None:
            return np.asarray(
                [float(table[pyscf_elements.charge(s)]) for s in symbols],
                dtype=np.float64,
            )
        mol_tmp = gto.Mole()
        mol_tmp.atom = [(s, (0.0, 0.0, float(idx))) for idx, s in enumerate(symbols)]
        mol_tmp.basis = "sto-3g"
        mol_tmp.verbose = 0
        mol_tmp.build(dump_input=False)
        return np.asarray(mol_tmp.atom_mass_list(isotope_avg=False), dtype=np.float64)
    except (ImportError, ModuleNotFoundError, AttributeError, RuntimeError, ValueError):
        pyscf_missing = True
        _ = pyscf_missing
    try:
        from mendeleev import element as mendeleev_element  # type: ignore[import-not-found]

        masses_out: list[float] = []
        for sym in symbols:
            el = mendeleev_element(sym)
            natural = [
                iso
                for iso in el.isotopes
                if iso.mass is not None and iso.abundance is not None and float(iso.abundance) > 0.0
            ]
            if not natural:
                raise RuntimeError(f"No natural principal isotope with abundance found for {sym!r}")
            principal = max(natural, key=lambda iso: (float(iso.abundance), -int(iso.mass_number)))
            masses_out.append(float(principal.mass))
        return np.asarray(masses_out, dtype=np.float64)
    except Exception as exc:
        raise RuntimeError(
            "Unable to resolve exact monoisotopic nuclear masses dynamically: pass explicit masses_amu "
            "in gvpt2_plan.json or install cochem_base / pyscf / mendeleev."
        ) from exc


def parse_harmonic_frequencies_cm1(raw_freqs: Sequence[Any]) -> list[float]:
    """Convert PySCF thermo.harmonic_analysis frequencies (complex for imaginary modes) to signed cm^-1.

    PySCF represents imaginary modes as purely imaginary complex numbers ``1j * w``;
    taking ``np.real()`` silently zeroes them out. Any entry with ``|imag| > 1e-6``
    is returned as ``-abs(imag)`` so imaginary-mode guards fail fast.
    """
    parsed: list[float] = []
    for item in raw_freqs:
        val = complex(item)
        if abs(val.imag) > 1e-6:
            parsed.append(-abs(float(val.imag)))
        else:
            parsed.append(float(val.real))
    return parsed


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_xyz_single(path: Path) -> tuple[list[str], np.ndarray, str]:
    """Read a single-frame XYZ file and return (symbols, coords_angstrom, comment)."""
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
        if len(parts) != 4:
            raise ValueError(f"Invalid XYZ atom row in {path}: {row!r}")
        symbols.append(parts[0])
        coords.append([float(parts[1]), float(parts[2]), float(parts[3])])
    return symbols, np.asarray(coords, dtype=np.float64), comment


def format_xyz(symbols: Sequence[str], coords: np.ndarray, comment: str) -> str:
    rows = [str(len(symbols)), comment]
    for sym, xyz in zip(symbols, coords):
        rows.append(f"{sym:<2s} {xyz[0]:16.10f} {xyz[1]:16.10f} {xyz[2]:16.10f}")
    return "\n".join(rows) + "\n"


def partition_displacements_deterministic(
    n_modes: int,
    *,
    n_shards: int = DEFAULT_N_SHARDS,
) -> dict[int, list[dict[str, Any]]]:
    """Deterministically partition 2 * n_modes (+/-) displacements across K shards.

    Guarantees 100% coverage, 0 overlap, and balanced shard counts.
    """
    if n_modes < 1:
        raise ValueError(f"n_modes must be >= 1, got {n_modes}.")
    if n_shards < 1:
        raise ValueError(f"n_shards must be >= 1, got {n_shards}.")

    shards: dict[int, list[dict[str, Any]]] = {sid: [] for sid in range(n_shards)}
    seq_id = 0
    for mode_idx in range(n_modes):
        for sign in (+1, -1):
            sid = seq_id % n_shards
            sign_tag = "plus" if sign > 0 else "minus"
            shards[sid].append(
                {
                    "displacement_id": f"m{mode_idx:03d}_{sign_tag}",
                    "seq_id": seq_id,
                    "mode_index": mode_idx,
                    "sign": sign,
                    "shard_id": sid,
                }
            )
            seq_id += 1
    return shards


def validate_gvpt2_step_q(step_size: float) -> float:
    """Validate dimensionless reduced normal-coordinate displacement dq in [0.025, 0.05]."""
    dq = float(step_size)
    if not math.isfinite(dq) or not (MIN_GVPT2_STEP_Q <= dq <= MAX_GVPT2_STEP_Q):
        raise ValueError(
            f"Normal-mode dimensionless step_size (dq) must be within [{MIN_GVPT2_STEP_Q}, {MAX_GVPT2_STEP_Q}], got {step_size!r}."
        )
    return dq


def build_gvpt2_plan(
    *,
    xyz_path: Path,
    output_dir: Path,
    n_shards: int = DEFAULT_N_SHARDS,
    step_size: float = DEFAULT_GVPT2_STEP_Q,
    normal_modes_json: Path | None = None,
    masses_amu: Sequence[float] | None = None,
    masses_json: Path | None = None,
    deuterium_count: int = 0,
    isotopologue_mode: bool = False,
    write_xyz_files: bool = True,
) -> dict[str, Any]:
    """Generate equilibrium displacement plan partitioned across K parallel shards (default 12)."""
    validate_gvpt2_step_q(step_size)
    resolved_xyz = xyz_path.resolve()
    symbols, coords, comment = parse_xyz_single(resolved_xyz)
    n_atoms = len(symbols)
    out_dir = output_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    coord_basis = "cartesian"
    harmonic_cm1: list[float] | None = None
    eq_hessian_q: list[list[float]] | None = None
    dx_bohr: list[list[float]] | None = None
    resolved_masses: list[float] | None = (
        [float(m) for m in masses_amu]
        if masses_amu is not None
        else (load_masses_amu_from_json(masses_json) if masses_json is not None else None)
    )
    disp_vectors: list[np.ndarray] = []

    if normal_modes_json is not None:
        nm_path = normal_modes_json.resolve()
        nm_data = json.loads(nm_path.read_text(encoding="utf-8"))
        harmonic_cm1 = [float(w) for w in nm_data["harmonic_cm1"]]
        raw_vecs = np.asarray(nm_data["displacement_vectors"], dtype=np.float64)
        if raw_vecs.shape != (len(harmonic_cm1), n_atoms, 3):
            raise ValueError(
                f"Expected displacement_vectors shape {(len(harmonic_cm1), n_atoms, 3)}, got {raw_vecs.shape}."
            )
        disp_vectors = [raw_vecs[i] for i in range(len(harmonic_cm1))]
        if "eq_hessian_q" in nm_data:
            eq_hessian_q = [[float(v) for v in row] for row in nm_data["eq_hessian_q"]]
        if "dx_bohr" in nm_data and nm_data["dx_bohr"] is not None:
            dx_arr = np.asarray(nm_data["dx_bohr"], dtype=np.float64)
            if dx_arr.shape != (len(harmonic_cm1), 3 * n_atoms):
                raise ValueError(
                    f"Expected dx_bohr shape {(len(harmonic_cm1), 3 * n_atoms)}, got {dx_arr.shape}."
                )
            dx_bohr = dx_arr.tolist()
        if resolved_masses is None and "masses_amu" in nm_data and nm_data["masses_amu"] is not None:
            resolved_masses = [float(m) for m in nm_data["masses_amu"]]
        coord_basis = "normal_mode"
    else:
        for atom_idx in range(n_atoms):
            for axis_idx in range(3):
                vec = np.zeros((n_atoms, 3), dtype=np.float64)
                vec[atom_idx, axis_idx] = 1.0
                disp_vectors.append(vec)

    validated_masses, masses_sha256 = validate_isotope_masses_amu(
        symbols,
        resolved_masses,
        deuterium_count=int(deuterium_count),
        isotopologue_mode=bool(isotopologue_mode),
    )

    n_modes = len(disp_vectors)
    shard_map = partition_displacements_deterministic(n_modes, n_shards=n_shards)

    displaced_dir = out_dir / "displaced_xyz"
    if write_xyz_files:
        displaced_dir.mkdir(parents=True, exist_ok=True)

    shards_payload: dict[str, list[dict[str, Any]]] = {}
    for sid in range(n_shards):
        enriched: list[dict[str, Any]] = []
        for entry in shard_map[sid]:
            m_idx = int(entry["mode_index"])
            sign = int(entry["sign"])
            disp_coords = coords + float(sign) * float(step_size) * disp_vectors[m_idx]
            item = dict(entry)
            item["step_size"] = float(step_size)
            if write_xyz_files:
                xyz_name = f"shard_{sid}_{entry['displacement_id']}.xyz"
                xyz_out = displaced_dir / xyz_name
                xyz_out.write_text(
                    format_xyz(
                        symbols,
                        disp_coords,
                        f"GVPT2 shard={sid} mode={m_idx} sign={sign:+d} step={step_size}",
                    ),
                    encoding="utf-8",
                    newline="\n",
                )
                item["xyz_relpath"] = f"displaced_xyz/{xyz_name}"
                item["xyz_sha256"] = sha256_file(xyz_out)
            enriched.append(item)
        shards_payload[str(sid)] = enriched

    plan = {
        "schema": "cochem.gvpt2-shard-plan/1",
        "collaborator_institution": "Tennessee Tech University",
        "course_id": "CHEM312",
        "created_at_utc": _utc_now(),
        "coord_basis": coord_basis,
        "mass_convention": "monoisotopic_principal_isotope",
        "equilibrium_xyz": str(resolved_xyz),
        "equilibrium_xyz_sha256": sha256_file(resolved_xyz),
        "equilibrium_comment": comment,
        "symbols": symbols,
        "eq_coords_ang": coords.tolist(),
        "masses_amu": validated_masses,
        "masses_amu_sha256": masses_sha256,
        "deuterium_count": int(deuterium_count),
        "isotopologue_mode": bool(isotopologue_mode or int(deuterium_count) > 0),
        "n_atoms": n_atoms,
        "n_modes": n_modes,
        "total_displacements": 2 * n_modes,
        "n_shards": int(n_shards),
        "step_size": float(step_size),
        "harmonic_cm1": harmonic_cm1,
        "eq_hessian_q": eq_hessian_q,
        "dx_bohr": dx_bohr,
        "shards": shards_payload,
    }
    plan_path = out_dir / "gvpt2_plan.json"
    plan_path.write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8", newline="\n")
    return plan


def _diagonalize_fermi_polyads(
    dvpt2_fundamentals: np.ndarray,
    x_mat: np.ndarray,
    phi3: np.ndarray,
    fermi_resonances: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], np.ndarray]:
    """Build connected Fermi Type-I & Type-II polyad Hamiltonians and diagonalize with `np.linalg.eigh`.

    Diagonal elements use exact DVPT2 transition energies relative to |0>:
      - Fundamental |1_k>:       E_0(1_k)       = nu_k^DVPT2
      - First overtone |2_i>:    E_0(2_i)       = 2 * nu_i^DVPT2 + 2 * x_ii
      - Combination |1_a + 1_b>: E_0(1_a + 1_b) = nu_a^DVPT2 + nu_b^DVPT2 + x_ab

    Off-diagonal cubic V^(3) = (1/6) sum phi_abc q_a q_b q_c matrix elements
    (verified directly against full harmonic-oscillator Fock-space diagonalization):
      - Type-I  <1_k | V^(3) | 2_i>       = phi_iik / 4
      - Type-II <1_k | V^(3) | 1_a + 1_b> = phi_abk / (2 * sqrt(2))
    """
    variational_fundamentals = dvpt2_fundamentals.copy()
    if not fermi_resonances:
        return [], variational_fundamentals

    # State nodes and undirected weighted edges
    # Key formats: ("F", k), ("O", i), ("C", a, b) with a < b
    adj: dict[tuple[Any, ...], dict[tuple[Any, ...], float]] = {}

    def _add_edge(u: tuple[Any, ...], v: tuple[Any, ...], coupling: float) -> None:
        adj.setdefault(u, {})[v] = coupling
        adj.setdefault(v, {})[u] = coupling

    for res in fermi_resonances:
        rtype = res["type"]
        k = int(res["fundamental_mode"])
        node_f = ("F", k)
        if rtype == "Fermi_I":
            i = int(res["overtone_mode"])
            node_o = ("O", i)
            w_signed = float(phi3[i, i, k]) / 4.0
            _add_edge(node_f, node_o, w_signed)
        elif rtype == "Fermi_II":
            a, b = sorted(int(m) for m in res["combination_modes"])
            node_c = ("C", a, b)
            w_signed = float(phi3[a, b, k]) / (2.0 * math.sqrt(2.0))
            _add_edge(node_f, node_c, w_signed)

    def _state_info(node: tuple[Any, ...]) -> dict[str, Any]:
        kind = node[0]
        if kind == "F":
            k = int(node[1])
            return {
                "state_key": f"F:{k}",
                "state_label": f"1*nu_{k}",
                "state_type": "fundamental",
                "modes": [k],
                "unperturbed_dvpt2_cm1": float(dvpt2_fundamentals[k]),
            }
        if kind == "O":
            i = int(node[1])
            e_over = 2.0 * float(dvpt2_fundamentals[i]) + 2.0 * float(x_mat[i, i])
            return {
                "state_key": f"O:{i}",
                "state_label": f"2*nu_{i}",
                "state_type": "overtone",
                "modes": [i, i],
                "unperturbed_dvpt2_cm1": float(e_over),
            }
        a, b = int(node[1]), int(node[2])
        e_comb = float(dvpt2_fundamentals[a]) + float(dvpt2_fundamentals[b]) + float(x_mat[a, b])
        return {
            "state_key": f"C:{a}+{b}",
            "state_label": f"nu_{a}+nu_{b}",
            "state_type": "combination",
            "modes": [a, b],
            "unperturbed_dvpt2_cm1": float(e_comb),
        }

    # Find connected components deterministically
    visited: set[tuple[Any, ...]] = set()
    polyads: list[dict[str, Any]] = []
    ordered_nodes = sorted(adj.keys(), key=lambda n: (0 if n[0] == "F" else (1 if n[0] == "O" else 2), n[1:]))

    for start in ordered_nodes:
        if start in visited:
            continue
        comp: list[tuple[Any, ...]] = []
        queue = [start]
        visited.add(start)
        while queue:
            cur = queue.pop(0)
            comp.append(cur)
            for nxt in sorted(adj[cur].keys(), key=lambda n: (0 if n[0] == "F" else (1 if n[0] == "O" else 2), n[1:])):
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append(nxt)
        comp.sort(key=lambda n: (0 if n[0] == "F" else (1 if n[0] == "O" else 2), n[1:]))

        m_dim = len(comp)
        basis_meta = [_state_info(node) for node in comp]
        node_to_idx = {node: idx for idx, node in enumerate(comp)}
        h_mat = np.zeros((m_dim, m_dim), dtype=np.float64)
        for idx, meta in enumerate(basis_meta):
            h_mat[idx, idx] = meta["unperturbed_dvpt2_cm1"]
        for u in comp:
            iu = node_to_idx[u]
            for v, w_val in adj[u].items():
                iv = node_to_idx[v]
                if iu != iv:
                    h_mat[iu, iv] = w_val
                    h_mat[iv, iu] = w_val

        eigvals, eigvecs = np.linalg.eigh(h_mat)
        # Canonicalize eigenvector sign so largest-magnitude component is positive
        for col in range(m_dim):
            max_r = int(np.argmax(np.abs(eigvecs[:, col])))
            if eigvecs[max_r, col] < 0.0:
                eigvecs[:, col] *= -1.0

        # Greedy max-overlap 1-to-1 assignment of basis states -> eigenstates
        weights_sq = eigvecs ** 2  # (basis_idx, band_idx)
        assigned_basis: set[int] = set()
        assigned_bands: set[int] = set()
        basis_to_band: dict[int, int] = {}
        pairs = sorted(
            ((float(weights_sq[bi, bj]), bi, bj) for bi in range(m_dim) for bj in range(m_dim)),
            reverse=True,
        )
        for _, bi, bj in pairs:
            if bi not in assigned_basis and bj not in assigned_bands:
                assigned_basis.add(bi)
                assigned_bands.add(bj)
                basis_to_band[bi] = bj

        for bi, node in enumerate(comp):
            if node[0] == "F" and bi in basis_to_band:
                k_mode = int(node[1])
                variational_fundamentals[k_mode] = float(eigvals[basis_to_band[bi]])

        bands: list[dict[str, Any]] = []
        for bj in range(m_dim):
            vec = eigvecs[:, bj]
            pcts = {
                basis_meta[bi]["state_label"]: float(100.0 * (vec[bi] ** 2))
                for bi in range(m_dim)
            }
            dom_idx = int(np.argmax(vec ** 2))
            fund_pct = float(
                sum(100.0 * (vec[bi] ** 2) for bi in range(m_dim) if comp[bi][0] == "F")
            )
            bands.append(
                {
                    "band_index": bj,
                    "eigenvalue_cm1": float(eigvals[bj]),
                    "dominant_state_label": basis_meta[dom_idx]["state_label"],
                    "dominant_weight_pct": float(100.0 * (vec[dom_idx] ** 2)),
                    "fundamental_character_pct": fund_pct,
                    "mixing_percentages": pcts,
                    "eigenvector": [float(v) for v in vec],
                }
            )

        polyads.append(
            {
                "polyad_id": f"polyad_{len(polyads) + 1}",
                "dimension": m_dim,
                "basis_states": basis_meta,
                "hamiltonian_cm1": [[float(v) for v in row] for row in h_mat],
                "eigenvalues_cm1": [float(v) for v in eigvals],
                "eigenvectors": [[float(v) for v in row] for row in eigvecs],
                "trace_invariance_residual_cm1": float(abs(np.sum(eigvals) - np.trace(h_mat))),
                "bands": bands,
            }
        )

    return polyads, variational_fundamentals


def compute_gvpt2_from_reduced_hessians(
    harmonic_cm1: Sequence[float],
    eq_hessian_q: np.ndarray,
    displaced_hessians_q: Mapping[tuple[int, int], np.ndarray],
    step_q: float,
    *,
    fermi_delta_cm1: float = 200.0,
    fermi_martin_cm1: float = 1.0,
) -> dict[str, Any]:
    """Compute cubic phi_ijk, semi-diagonal quartic phi_iikk, Barone x_ij, DVPT2, and variational GVPT2 polyads.

    Inputs are expressed in dimensionless normal coordinates q_k (so H^(0)_ii = omega_i in cm^-1,
    dH_ij/dq_k = phi_ijk in cm^-1, d^2H_ii/dq_k^2 = phi_iikk in cm^-1).
    """
    omega = np.asarray(harmonic_cm1, dtype=np.float64)
    n_modes = int(omega.size)
    if np.any(omega <= 0.0):
        raise ValueError("All harmonic vibrational frequencies must be strictly positive for GVPT2.")
    h0 = np.asarray(eq_hessian_q, dtype=np.float64)
    if h0.shape != (n_modes, n_modes):
        raise ValueError(f"Expected equilibrium Hessian shape {(n_modes, n_modes)}, got {h0.shape}.")
    dq = float(step_q)
    if dq <= 0.0:
        raise ValueError(f"step_q must be > 0, got {dq}.")

    phi3_raw = np.zeros((n_modes, n_modes, n_modes), dtype=np.float64)
    phi4_semi = np.zeros((n_modes, n_modes), dtype=np.float64)

    for k in range(n_modes):
        if (k, +1) not in displaced_hessians_q or (k, -1) not in displaced_hessians_q:
            raise KeyError(f"Missing +/- displaced Hessians for normal mode {k}.")
        hp = np.asarray(displaced_hessians_q[(k, +1)], dtype=np.float64)
        hm = np.asarray(displaced_hessians_q[(k, -1)], dtype=np.float64)
        if hp.shape != (n_modes, n_modes) or hm.shape != (n_modes, n_modes):
            raise ValueError(f"Displaced Hessian for mode {k} has mismatched shape.")
        phi3_raw[:, :, k] = (hp - hm) / (2.0 * dq)
        phi4_semi[:, k] = (np.diag(hp) - 2.0 * np.diag(h0) + np.diag(hm)) / (dq * dq)

    # Symmetrize phi_ijk over all 6 index permutations for numerical stability
    phi3 = (
        phi3_raw
        + np.transpose(phi3_raw, (0, 2, 1))
        + np.transpose(phi3_raw, (1, 0, 2))
        + np.transpose(phi3_raw, (1, 2, 0))
        + np.transpose(phi3_raw, (2, 0, 1))
        + np.transpose(phi3_raw, (2, 1, 0))
    ) / 6.0
    # Symmetrize semi-diagonal quartic phi_iikk
    phi4 = 0.5 * (phi4_semi + phi4_semi.T)

    # 1. Pre-screen all unique Fermi Type-I (k != i, 2*wi ~ wk) and Type-II (a < b, c not in {a,b}, wa+wb ~ wc)
    # resonances via Martin (1995) variational test K = |W|^4 / |Delta|^3 so x_ii, x_ij, and polyads stay 100% consistent.
    fermi_resonances: list[dict[str, Any]] = []
    fermi1_keys: set[tuple[int, int]] = set()  # (fundamental_k, overtone_i)
    fermi2_keys: set[tuple[int, int, int]] = set()  # (fundamental_c, a, b) with a < b

    for i in range(n_modes):
        wi = float(omega[i])
        for k in range(n_modes):
            if k == i:
                continue
            c_iik = float(phi3[i, i, k])
            if abs(c_iik) < 1e-12:
                continue
            wk = float(omega[k])
            delta_f1 = abs(2.0 * wi - wk)
            if delta_f1 < fermi_delta_cm1:
                # Exact matrix element W_I = <1_k | (1/2) phi_iik q_i^2 q_k | 2_i> = phi_iik / 4
                # Martin test: K_I = |W_I|^4 / |Delta|^3 = phi_iik^4 / (256 * |2*wi - wk|^3)
                martin_k1 = (c_iik ** 4) / (256.0 * max(delta_f1, 1e-9) ** 3)
                if martin_k1 > fermi_martin_cm1:
                    fermi1_keys.add((k, i))
                    fermi_resonances.append(
                        {
                            "type": "Fermi_I",
                            "fundamental_mode": k,
                            "overtone_mode": i,
                            "omega_fundamental_cm1": wk,
                            "two_omega_overtone_cm1": 2.0 * wi,
                            "detuning_cm1": wk - 2.0 * wi,
                            "phi_iik_cm1": c_iik,
                            "coupling_W_cm1": abs(c_iik) / 4.0,
                            "coupling_W_signed_cm1": c_iik / 4.0,
                            "martin_test_cm1": martin_k1,
                        }
                    )

    for a in range(n_modes):
        wa = float(omega[a])
        for b in range(a + 1, n_modes):
            wb = float(omega[b])
            for c in range(n_modes):
                if c == a or c == b:
                    continue
                c_abc = float(phi3[a, b, c])
                if abs(c_abc) < 1e-12:
                    continue
                wc = float(omega[c])
                delta_f2 = abs(wa + wb - wc)
                if delta_f2 < fermi_delta_cm1:
                    # Exact matrix element W_II = <1_c | phi_abc q_a q_b q_c | 1_a + 1_b> = phi_abc / (2*sqrt(2))
                    # Martin test: K_II = |W_II|^4 / |Delta|^3 = phi_abc^4 / (64 * |wa + wb - wc|^3)
                    martin_k2 = (c_abc ** 4) / (64.0 * max(delta_f2, 1e-9) ** 3)
                    if martin_k2 > fermi_martin_cm1:
                        fermi2_keys.add((c, a, b))
                        fermi_resonances.append(
                            {
                                "type": "Fermi_II",
                                "fundamental_mode": c,
                                "combination_modes": [a, b],
                                "omega_fundamental_cm1": wc,
                                "omega_combination_cm1": wa + wb,
                                "detuning_cm1": wc - (wa + wb),
                                "phi_ijk_cm1": c_abc,
                                "coupling_W_cm1": abs(c_abc) / (2.0 * math.sqrt(2.0)),
                                "coupling_W_signed_cm1": c_abc / (2.0 * math.sqrt(2.0)),
                                "martin_test_cm1": martin_k2,
                            }
                        )

    x_mat = np.zeros((n_modes, n_modes), dtype=np.float64)

    # 2. Diagonal anharmonicity x_ii (Barone 2005 Eq. 12, deperturbed for Fermi Type-I)
    for i in range(n_modes):
        wi = float(omega[i])
        term = phi4[i, i] / 16.0
        for k in range(n_modes):
            wk = float(omega[k])
            c_iik = float(phi3[i, i, k])
            if abs(c_iik) < 1e-12:
                continue
            if (k, i) in fermi1_keys:
                # Exact partial-fraction identity:
                # (8*wi^2 - 3*wk^2) / (wk*(4*wi^2 - wk^2)) = 2/wk + 1/(2*(2*wi + wk)) - 1/(2*(2*wi - wk))
                # Remove resonant -1/(2*(2*wi - wk)) pole:
                non_res = (2.0 / wk) + 0.5 / (2.0 * wi + wk)
                term -= (c_iik * c_iik / 16.0) * non_res
            else:
                denom = wk * (4.0 * wi * wi - wk * wk)
                term -= (c_iik * c_iik / 16.0) * (8.0 * wi * wi - 3.0 * wk * wk) / denom
        x_mat[i, i] = term

    # 3. Off-diagonal anharmonicity x_ij (i < j, Barone 2005 Eq. 13, deperturbed for Fermi Type-I & Type-II)
    def _is_resonant_triad(fund: int, m1: int, m2: int) -> bool:
        if m1 == m2:
            return (fund, m1) in fermi1_keys
        lo, hi = (m1, m2) if m1 < m2 else (m2, m1)
        return (fund, lo, hi) in fermi2_keys

    for i in range(n_modes):
        wi = float(omega[i])
        for j in range(i + 1, n_modes):
            wj = float(omega[j])
            val = 0.25 * float(phi4[i, j])
            for k in range(n_modes):
                wk = float(omega[k])
                val -= 0.25 * float(phi3[i, i, k]) * float(phi3[j, j, k]) / wk
                c_ijk = float(phi3[i, j, k])
                if abs(c_ijk) < 1e-12:
                    continue
                # Exact partial-fraction identity verified in Fock space (Barone 2005 Eq. 13):
                # x_ij^(3,cor) = -(phi_ijk^2 / 8) * [ 1/(wi+wj+wk) - 1/(wi+wj-wk) + 1/(wi-wj+wk) + 1/(-wi+wj+wk) ]
                poles = (
                    (wi + wj + wk, +1.0, None),
                    (wi + wj - wk, -1.0, (k, i, j)),
                    (wi - wj + wk, +1.0, (j, i, k)),
                    (-wi + wj + wk, +1.0, (i, j, k)),
                )
                for denom_p, coeff_p, triad in poles:
                    if triad is not None and _is_resonant_triad(triad[0], triad[1], triad[2]):
                        continue
                    if abs(denom_p) > 1e-12:
                        val -= (c_ijk * c_ijk / 8.0) * (coeff_p / denom_p)
            x_mat[i, j] = val
            x_mat[j, i] = val

    # 4. Deperturbed VPT2 (DVPT2) fundamental frequencies: nu_i = omega_i + 2*x_ii + 0.5*sum_{j!=i} x_ij
    dvpt2_fundamentals = np.empty(n_modes, dtype=np.float64)
    for i in range(n_modes):
        off_sum = float(np.sum(x_mat[i, :]) - x_mat[i, i])
        dvpt2_fundamentals[i] = float(omega[i]) + 2.0 * float(x_mat[i, i]) + 0.5 * off_sum

    # 5. Pure-NumPy variational Fermi Type-I & Type-II polyad Hamiltonian diagonalization (np.linalg.eigh)
    polyad_bands, gvpt2_fundamentals = _diagonalize_fermi_polyads(
        dvpt2_fundamentals,
        x_mat,
        phi3,
        fermi_resonances,
    )

    zpve_harm = 0.5 * float(np.sum(omega))
    zpve_anharm = zpve_harm + 0.25 * float(np.sum(x_mat))

    return {
        "anharmonic_scope": ANHARMONIC_SCOPE,
        "harmonic_cm1": [float(w) for w in omega],
        "dvpt2_fundamentals_cm1": [float(v) for v in dvpt2_fundamentals],
        "anharmonic_fundamentals_cm1": [float(v) for v in gvpt2_fundamentals],
        "anharmonic_shifts_cm1": [float(v - w) for v, w in zip(gvpt2_fundamentals, omega)],
        "x_matrix_cm1": [[float(v) for v in row] for row in x_mat],
        "phi3_max_abs_cm1": float(np.max(np.abs(phi3))),
        "phi4_semi_diagonal_cm1": [[float(v) for v in row] for row in phi4],
        "zpve_harmonic_cm1": zpve_harm,
        "zpve_anharmonic_cm1": zpve_anharm,
        "fermi_resonances": fermi_resonances,
        "gvpt2_fermi_polyad_bands": polyad_bands,
        "_phi3_tensor": phi3,
    }


def compute_rovibrational_constants(
    symbols: Sequence[str],
    eq_coords_ang: np.ndarray,
    harmonic_cm1: Sequence[float],
    dx_bohr: np.ndarray,
    phi3_cm1: np.ndarray,
    *,
    masses_amu: Sequence[float] | None = None,
) -> dict[str, Any]:
    """Compute equilibrium (A_e, B_e, C_e), VPT2 alpha_k, Delta B_vib, (A_0, B_0, C_0),
    and Watson A-/S-reduction quartic centrifugal distortion constants (I^r representation).

    Implements Mills (1972) / Barone (2005) vibration-rotation coupling with exact
    resonance-free Watson Coriolis summation for Delta B_vib, and Kivelson-Wilson /
    Watson (1977) quartic distortion from equilibrium inertia derivatives a_k^(ab).
    """
    coords = np.asarray(eq_coords_ang, dtype=np.float64)
    n_at = len(symbols)
    if coords.shape != (n_at, 3):
        raise ValueError(f"Expected eq_coords_ang shape {(n_at, 3)}, got {coords.shape}")
    if masses_amu is not None:
        if len(masses_amu) != n_at:
            raise ValueError(f"Expected masses_amu length {n_at}, got {len(masses_amu)}")
        masses = np.asarray(masses_amu, dtype=np.float64)
    else:
        masses = _resolve_atomic_masses_amu(symbols)
    if not np.all(np.isfinite(masses)) or np.any(masses <= 0.0):
        raise ValueError("All atomic masses must be finite and strictly positive.")

    omega = np.asarray(harmonic_cm1, dtype=np.float64)
    n_modes = int(omega.size)
    dx = np.asarray(dx_bohr, dtype=np.float64)
    if dx.shape != (n_modes, 3 * n_at):
        raise ValueError(f"Expected dx_bohr shape {(n_modes, 3 * n_at)}, got {dx.shape}")

    # Shift to center of mass and diagonalize equilibrium inertia tensor (I_a <= I_b <= I_c)
    com = np.sum(coords * masses[:, None], axis=0) / float(np.sum(masses))
    rel = coords - com[None, :]
    inertia = np.zeros((3, 3), dtype=np.float64)
    for m_i, r_i in zip(masses, rel):
        inertia += m_i * (float(np.dot(r_i, r_i)) * np.eye(3) - np.outer(r_i, r_i))
    eigvals, eigvecs = np.linalg.eigh(inertia)
    order = np.argsort(eigvals)
    I_pa = eigvals[order]  # [I_a, I_b, I_c] in amu * A^2
    axes = eigvecs[:, order]
    if np.linalg.det(axes) < 0.0:
        axes[:, 2] *= -1.0
    if float(I_pa[0]) < 1e-6:
        return {"status": "LINEAR_NOT_SUPPORTED"}

    r_pa = rel @ axes  # (n_at, 3) in principal axes [a, b, c] (Angstrom)
    B_e_cm1 = B_UNIT_CM1_AMU_A2 / I_pa  # [A_e, B_e, C_e] in cm^-1
    B_e_mhz = B_e_cm1 * CM1_TO_MHZ

    # Reconstruct dimensionless unit-norm mass-weighted eigenvectors L_mw in principal-axis frame
    omega_au = omega / HARTREE_TO_CM1
    sqrt_m_me = np.repeat(np.sqrt(masses * AMU_TO_ELECTRON_MASS), 3)
    l_mw_cart = dx * (np.sqrt(omega_au)[:, None] * sqrt_m_me[None, :])
    l_mw_cart /= np.linalg.norm(l_mw_cart, axis=1, keepdims=True)
    # Rotate each atom's 3-vector from lab Cartesian to principal-axis frame
    l_pa = np.einsum("kia,ab->kib", l_mw_cart.reshape(n_modes, n_at, 3), axes)  # (n_modes, n_at, 3)

    # Inertia derivatives a_k^(alpha, beta) in amu^(1/2) * Angstrom
    sqrt_m = np.sqrt(masses)
    a_ten = np.zeros((n_modes, 3, 3), dtype=np.float64)
    for k in range(n_modes):
        for alpha in range(3):
            for beta in range(3):
                if alpha == beta:
                    other = [g for g in range(3) if g != alpha]
                    a_ten[k, alpha, alpha] = 2.0 * float(
                        np.sum(sqrt_m * (r_pa[:, other[0]] * l_pa[k, :, other[0]] + r_pa[:, other[1]] * l_pa[k, :, other[1]]))
                    )
                else:
                    a_ten[k, alpha, beta] = -float(
                        np.sum(sqrt_m * (r_pa[:, alpha] * l_pa[k, :, beta] + r_pa[:, beta] * l_pa[k, :, alpha]))
                    )

    # Coriolis coupling constants zeta_{kl}^(alpha)
    zeta = np.zeros((3, n_modes, n_modes), dtype=np.float64)
    eps_pairs = ((0, 1, 2), (1, 2, 0), (2, 0, 1))
    for alpha, b1, b2 in eps_pairs:
        zeta[alpha] = np.einsum("ki,li->kl", l_pa[:, :, b1], l_pa[:, :, b2]) - np.einsum(
            "ki,li->kl", l_pa[:, :, b2], l_pa[:, :, b1]
        )

    # Vibration-rotation interaction constants alpha_k^(beta) (cm^-1 -> MHz)
    alpha_cm1 = np.zeros((n_modes, 3), dtype=np.float64)
    delta_b_vib_cm1 = np.zeros(3, dtype=np.float64)
    inv_sqrt_2b = 1.0 / math.sqrt(2.0 * B_UNIT_CM1_AMU_A2)

    for beta in range(3):
        b_sq = float(B_e_cm1[beta] ** 2)
        for k in range(n_modes):
            wk = float(omega[k])
            # 1. Inertial derivative term
            inert_term = sum(0.75 * (float(a_ten[k, beta, g]) ** 2) / float(I_pa[g]) for g in range(3))
            # 2. Coriolis term (deperturbed for near-degenerate |wk - wl| < 10 cm^-1)
            cor_term = 0.0
            for l_idx in range(n_modes):
                if l_idx == k:
                    continue
                wl = float(omega[l_idx])
                z_sq = float(zeta[beta, k, l_idx] ** 2)
                if z_sq < 1e-16:
                    continue
                if abs(wk - wl) < 10.0:
                    cor_term += z_sq * (-1.0 + 2.0 * wk / (wk + wl))
                else:
                    cor_term += z_sq * (3.0 * wk * wk + wl * wl) / (wk * wk - wl * wl)
            # 3. Cubic anharmonicity term (exact dimensionless phi_{kkl} in cm^-1)
            anh_term = -b_sq * inv_sqrt_2b * sum(
                float(a_ten[l_idx, beta, beta]) * float(phi3_cm1[k, k, l_idx]) / (float(omega[l_idx]) ** 1.5)
                for l_idx in range(n_modes)
            )
            alpha_cm1[k, beta] = (-2.0 * b_sq / wk) * (inert_term + cor_term) + anh_term

        # Exact resonance-free Delta B_vib^(beta) = -0.5 * sum_k alpha_k^(beta):
        # For every pair (k < l), (1/wk)*(3wk^2+wl^2)/(wk^2-wl^2) + (1/wl)*(3wl^2+wk^2)/(wl^2-wk^2)
        # simplifies identically to -(wk - wl)^2 / (wk * wl * (wk + wl)) (zero pole!).
        inert_sum = sum(
            (-2.0 * b_sq / float(omega[k])) * sum(0.75 * (float(a_ten[k, beta, g]) ** 2) / float(I_pa[g]) for g in range(3))
            for k in range(n_modes)
        )
        cor_pair_sum = 0.0
        for k in range(n_modes):
            wk = float(omega[k])
            for l_idx in range(k + 1, n_modes):
                wl = float(omega[l_idx])
                z_sq = float(zeta[beta, k, l_idx] ** 2)
                cor_pair_sum += (-2.0 * b_sq) * z_sq * (-((wk - wl) ** 2) / (wk * wl * (wk + wl)))
        anh_sum = sum(
            -b_sq * inv_sqrt_2b * float(a_ten[l_idx, beta, beta]) * float(phi3_cm1[k, k, l_idx]) / (float(omega[l_idx]) ** 1.5)
            for k in range(n_modes)
            for l_idx in range(n_modes)
        )
        delta_b_vib_cm1[beta] = -0.5 * (inert_sum + cor_pair_sum + anh_sum)

    alpha_mhz = alpha_cm1 * CM1_TO_MHZ
    delta_b_vib_mhz = delta_b_vib_cm1 * CM1_TO_MHZ
    B_0_mhz = B_e_mhz + delta_b_vib_mhz

    # REJ-PREEMPT-03 / UX-77: Large-Amplitude Motion (LAM, omega < 120 cm^-1) sensitivity check
    lam_indices = [k for k in range(n_modes) if float(omega[k]) < LAM_CUTOFF_CM1]
    keep_modes = [k for k in range(n_modes) if float(omega[k]) >= LAM_CUTOFF_CM1]
    lam_modes_below_120cm1 = [
        {
            "mode_index": int(k),
            "omega_cm1": float(omega[k]),
            "alpha_A_mhz": float(alpha_mhz[k, 0]),
            "alpha_B_mhz": float(alpha_mhz[k, 1]),
            "alpha_C_mhz": float(alpha_mhz[k, 2]),
        }
        for k in lam_indices
    ]
    delta_b_vib_excl_lam_cm1 = np.zeros(3, dtype=np.float64)
    if not lam_indices:
        delta_b_vib_excl_lam_cm1[:] = delta_b_vib_cm1
    else:
        for beta in range(3):
            b_sq = float(B_e_cm1[beta] ** 2)
            inert_excl = sum(
                (-2.0 * b_sq / float(omega[k])) * sum(0.75 * (float(a_ten[k, beta, g]) ** 2) / float(I_pa[g]) for g in range(3))
                for k in keep_modes
            )
            cor_excl = 0.0
            for idx_k, k in enumerate(keep_modes):
                wk = float(omega[k])
                for l_idx in keep_modes[idx_k + 1 :]:
                    wl = float(omega[l_idx])
                    z_sq = float(zeta[beta, k, l_idx] ** 2)
                    cor_excl += (-2.0 * b_sq) * z_sq * (-((wk - wl) ** 2) / (wk * wl * (wk + wl)))
            anh_excl = sum(
                -b_sq * inv_sqrt_2b * float(a_ten[l_idx, beta, beta]) * float(phi3_cm1[k, k, l_idx]) / (float(omega[l_idx]) ** 1.5)
                for k in keep_modes
                for l_idx in keep_modes
            )
            delta_b_vib_excl_lam_cm1[beta] = -0.5 * (inert_excl + cor_excl + anh_excl)
    B_0_excl_lam_mhz = B_e_mhz + (delta_b_vib_excl_lam_cm1 * CM1_TO_MHZ)
    B_0_excluding_lam_dict = {
        "A": float(B_0_excl_lam_mhz[0]),
        "B": float(B_0_excl_lam_mhz[1]),
        "C": float(B_0_excl_lam_mhz[2]),
    }
    lam_shift_dict = {
        "Delta_A_lam_mhz": float(B_0_mhz[0] - B_0_excl_lam_mhz[0]),
        "Delta_B_lam_mhz": float(B_0_mhz[1] - B_0_excl_lam_mhz[1]),
        "Delta_C_lam_mhz": float(B_0_mhz[2] - B_0_excl_lam_mhz[2]),
    }

    # Quartic centrifugal distortion tensor tau_{a,b,g,d} in cm^-1 -> kHz
    # tau_{abgd} = -4 * B_unit^3 / (I_a I_b I_g I_d) * sum_k a_k^(ab) a_k^(gd) / omega_k^2
    prefac = -4.0 * (B_UNIT_CM1_AMU_A2 ** 3)
    inv_w2 = 1.0 / (omega * omega)

    def _tau_khz(i1: int, i2: int, i3: int, i4: int) -> float:
        s = float(np.sum(a_ten[:, i1, i2] * a_ten[:, i3, i4] * inv_w2))
        return (prefac / float(I_pa[i1] * I_pa[i2] * I_pa[i3] * I_pa[i4])) * s * CM1_TO_KHZ

    # I^r representation mapping: z = a (0), x = b (1), y = c (2)
    ix, iy, iz = 1, 2, 0
    T_xx = 0.25 * _tau_khz(ix, ix, ix, ix)
    T_yy = 0.25 * _tau_khz(iy, iy, iy, iy)
    T_zz = 0.25 * _tau_khz(iz, iz, iz, iz)
    T_xy = 0.25 * (_tau_khz(ix, ix, iy, iy) + 2.0 * _tau_khz(ix, iy, ix, iy))
    T_xz = 0.25 * (_tau_khz(ix, ix, iz, iz) + 2.0 * _tau_khz(ix, iz, ix, iz))
    T_yz = 0.25 * (_tau_khz(iy, iy, iz, iz) + 2.0 * _tau_khz(iy, iz, iy, iz))

    # Watson S-reduction (kHz): D_J, D_JK, D_K, d_1, d_2
    D_J_s = -(3.0 * T_xx + 3.0 * T_yy + 2.0 * T_xy) / 8.0
    D_JK_s = -(T_xz + T_yz) - 2.0 * D_J_s
    D_K_s = -T_zz - D_J_s - D_JK_s
    R_6 = (T_xx + T_yy - 2.0 * T_xy) / 16.0
    d1_s = 0.25 * (T_xx - T_yy)
    d2_s = -R_6

    # Watson A-reduction (kHz): Delta_J, Delta_JK, Delta_K, delta_J, delta_K
    # Exact Watson (1977) relation: Delta_J = D_J - 2*R_6, Delta_JK = D_JK + 12*R_6, Delta_K = D_K - 10*R_6
    Delta_J_a = D_J_s - 2.0 * R_6
    Delta_JK_a = D_JK_s + 12.0 * R_6
    Delta_K_a = D_K_s - 10.0 * R_6
    delta_J_a = -0.25 * (T_xx - T_yy)
    bx, by, bz = float(B_e_cm1[ix]), float(B_e_cm1[iy]), float(B_e_cm1[iz])
    if abs(bx - by) > 1e-12:
        sigma_w = (2.0 * bz - bx - by) / (bx - by)
        delta_K_a: float | None = float(-0.5 * (T_xz - T_yz) - delta_J_a - 4.0 * sigma_w * R_6)
        rovib_status = "COMPLETE"
    else:
        delta_K_a = None
        rovib_status = "COMPLETE_SYMMETRIC_TOP_A_REDUCTION_SINGULAR"

    return {
        "status": rovib_status,
        "representation": "I^r",
        "B_e_mhz": {"A": float(B_e_mhz[0]), "B": float(B_e_mhz[1]), "C": float(B_e_mhz[2])},
        "delta_B_vib_mhz": {
            "Delta_A_vib": float(delta_b_vib_mhz[0]),
            "Delta_B_vib": float(delta_b_vib_mhz[1]),
            "Delta_C_vib": float(delta_b_vib_mhz[2]),
        },
        "B_0_mhz": {"A": float(B_0_mhz[0]), "B": float(B_0_mhz[1]), "C": float(B_0_mhz[2])},
        "lam_cutoff_cm1": float(LAM_CUTOFF_CM1),
        "lam_modes_below_120cm1": lam_modes_below_120cm1,
        "B_0_excluding_lam_mhz": B_0_excluding_lam_dict,
        "delta_B_0_lam_shift_mhz": lam_shift_dict,
        "alpha_mhz": [
            {"mode_index": k, "omega_cm1": float(omega[k]), "alpha_A": float(alpha_mhz[k, 0]), "alpha_B": float(alpha_mhz[k, 1]), "alpha_C": float(alpha_mhz[k, 2])}
            for k in range(n_modes)
        ],
        "quartic_distortion_A_reduction_khz": {
            "Delta_J": float(Delta_J_a),
            "Delta_JK": float(Delta_JK_a),
            "Delta_K": float(Delta_K_a),
            "delta_J": float(delta_J_a),
            "delta_K": delta_K_a,
        },
        "quartic_distortion_S_reduction_khz": {
            "D_J": float(D_J_s),
            "D_JK": float(D_JK_s),
            "D_K": float(D_K_s),
            "d_1": float(d1_s),
            "d_2": float(d2_s),
        },
    }


def aggregate_shards(
    *,
    plan_path: Path,
    shards_dir: Path,
    output_dir: Path,
    fermi_delta_cm1: float = 200.0,
    fermi_martin_cm1: float = 1.0,
    max_post_tr_residual: float = 1e-3,
) -> dict[str, Any]:
    """Aggregate dynamic N-shard (default 12; shard IDs 0..n_shards-1) outputs into gvpt2_shard_manifest.json with strict PENDING guard."""
    resolved_plan = plan_path.resolve()
    plan = json.loads(resolved_plan.read_text(encoding="utf-8"))
    n_shards = int(plan["n_shards"])
    n_modes = int(plan["n_modes"])
    step_size = float(plan["step_size"])
    asr_limit = float(max_post_tr_residual)
    if asr_limit <= 0.0 or not math.isfinite(asr_limit):
        raise ValueError(f"max_post_tr_residual must be a positive finite float; got {max_post_tr_residual!r}.")

    # POD5-14: Enforce explicit per-atom masses_amu for deuterated/isotopologue plans and hash into manifest
    validated_masses, masses_sha256 = validate_isotope_masses_amu(
        plan.get("symbols") or [],
        plan.get("masses_amu"),
        deuterium_count=int(plan.get("deuterium_count", 0)),
        isotopologue_mode=bool(plan.get("isotopologue_mode", False)),
    )

    out_dir = output_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    s_dir = shards_dir.resolve()

    completed_shards: list[int] = []
    missing_shards: list[int] = []
    shard_digests: dict[str, str] = {}
    displaced_hessians: dict[tuple[int, int], np.ndarray] = {}
    missing_displacements: list[str] = []
    invalid_displacements: list[dict[str, Any]] = []

    for sid in range(n_shards):
        expected_entries = plan["shards"].get(str(sid), [])
        shard_file = s_dir / f"shard_{sid}.json"
        if not shard_file.is_file():
            missing_shards.append(sid)
            missing_displacements.extend(entry["displacement_id"] for entry in expected_entries)
            continue

        shard_digests[f"shard_{sid}.json"] = sha256_file(shard_file)
        shard_payload = json.loads(shard_file.read_text(encoding="utf-8"))
        results_by_id = shard_payload.get("displacements", {})
        shard_ok = True
        for entry in expected_entries:
            did = entry["displacement_id"]
            rec = results_by_id.get(did)
            if not isinstance(rec, Mapping) or "hessian" not in rec or rec["hessian"] is None:
                missing_displacements.append(did)
                shard_ok = False
                continue
            h_mat = np.asarray(rec["hessian"], dtype=np.float64)
            if not np.all(np.isfinite(h_mat)):
                missing_displacements.append(did)
                invalid_displacements.append(
                    {
                        "displacement_id": did,
                        "shard_id": sid,
                        "reason": "non_finite_hessian",
                    }
                )
                shard_ok = False
                continue

            # Integrity gate (a): verify xyz_sha256 matches plan when present.
            expected_xyz_sha = entry.get("xyz_sha256")
            if expected_xyz_sha is not None and "xyz_sha256" in rec:
                actual_xyz_sha = rec.get("xyz_sha256")
                if (
                    not isinstance(actual_xyz_sha, str)
                    or actual_xyz_sha.strip().lower() != str(expected_xyz_sha).strip().lower()
                ):
                    missing_displacements.append(did)
                    invalid_displacements.append(
                        {
                            "displacement_id": did,
                            "shard_id": sid,
                            "reason": "xyz_sha256_mismatch",
                            "expected_xyz_sha256": str(expected_xyz_sha),
                            "actual_xyz_sha256": actual_xyz_sha,
                        }
                    )
                    shard_ok = False
                    continue

            # Integrity gate (b): verify post-ASR translational/symmetry residual <= max_post_tr_residual.
            asr_diag = (
                rec["hessian_asr_diagnostics"]
                if "hessian_asr_diagnostics" in rec
                else rec.get("hessian_diagnostics")
            )
            if asr_diag is not None:
                asr_bad = False
                post_tr_val: float | None = None
                post_asymm_val: float | None = None
                if not isinstance(asr_diag, Mapping):
                    asr_bad = True
                else:
                    raw_post_tr = asr_diag.get("post_translational_residual_eh_bohr2")
                    raw_post_asymm = asr_diag.get("post_max_asymmetry_eh_bohr2")
                    try:
                        if raw_post_tr is None:
                            asr_bad = True
                        else:
                            post_tr_val = float(raw_post_tr)
                            if not math.isfinite(post_tr_val) or post_tr_val > asr_limit:
                                asr_bad = True
                        if raw_post_asymm is not None:
                            post_asymm_val = float(raw_post_asymm)
                            if not math.isfinite(post_asymm_val) or post_asymm_val > asr_limit:
                                asr_bad = True
                    except (TypeError, ValueError):
                        asr_bad = True
                if asr_bad:
                    missing_displacements.append(did)
                    invalid_displacements.append(
                        {
                            "displacement_id": did,
                            "shard_id": sid,
                            "reason": "hessian_asr_residual_exceeded",
                            "post_translational_residual_eh_bohr2": post_tr_val,
                            "post_max_asymmetry_eh_bohr2": post_asymm_val,
                            "max_post_tr_residual_eh_bohr2": asr_limit,
                        }
                    )
                    shard_ok = False
                    continue

            displaced_hessians[(int(entry["mode_index"]), int(entry["sign"]))] = h_mat
        if shard_ok:
            completed_shards.append(sid)
        else:
            missing_shards.append(sid)

    is_complete = (len(missing_shards) == 0) and (len(missing_displacements) == 0)

    manifest: dict[str, Any] = {
        "schema": "cochem.gvpt2-shard-manifest/1",
        "collaborator_institution": "Tennessee Tech University",
        "course_id": "CHEM312",
        "created_at_utc": _utc_now(),
        "plan_path": str(resolved_plan),
        "plan_sha256": sha256_file(resolved_plan),
        "masses_amu": validated_masses,
        "masses_amu_sha256": masses_sha256,
        "deuterium_count": int(plan.get("deuterium_count", 0)),
        "isotopologue_mode": bool(plan.get("isotopologue_mode", False)),
        "n_shards": n_shards,
        "n_modes": n_modes,
        "total_displacements": int(plan["total_displacements"]),
        "completed_shards": completed_shards,
        "missing_shards": missing_shards,
        "missing_displacements": missing_displacements,
        "invalid_displacements": invalid_displacements,
        "max_post_tr_residual_eh_bohr2": asr_limit,
        "shards_sha256": shard_digests,
        "complete": is_complete,
    }

    if not is_complete:
        manifest["status"] = "PENDING"
        manifest["gvpt2_results"] = {
            "status": "PENDING",
            "anharmonic_scope": ANHARMONIC_SCOPE,
            "reason": f"Incomplete shards ({len(completed_shards)}/{n_shards} complete); refusing fabricated anharmonic values.",
            "dvpt2_fundamentals_cm1": "PENDING",
            "anharmonic_fundamentals_cm1": "PENDING",
            "gvpt2_fermi_polyad_bands": "PENDING",
            "x_matrix_cm1": "PENDING",
            "zpve_anharmonic_cm1": "PENDING",
            "fermi_resonances": "PENDING",
        }
    else:
        harmonic_cm1 = plan.get("harmonic_cm1")
        eq_hess = plan.get("eq_hessian_q")
        if harmonic_cm1 is not None and eq_hess is not None:
            gvpt2_res = compute_gvpt2_from_reduced_hessians(
                harmonic_cm1,
                np.asarray(eq_hess, dtype=np.float64),
                displaced_hessians,
                step_q=step_size,
                fermi_delta_cm1=fermi_delta_cm1,
                fermi_martin_cm1=fermi_martin_cm1,
            )
            phi3_tensor = gvpt2_res.pop("_phi3_tensor", None)
            if (
                phi3_tensor is not None
                and plan.get("dx_bohr") is not None
                and plan.get("symbols") is not None
            ):
                eq_coords = plan.get("eq_coords_ang")
                if eq_coords is None and plan.get("equilibrium_xyz"):
                    eq_p = Path(plan["equilibrium_xyz"])
                    if eq_p.is_file():
                        _, eq_coords, _ = parse_xyz_single(eq_p)
                if eq_coords is not None:
                    rovib_doc = compute_rovibrational_constants(
                        symbols=plan["symbols"],
                        eq_coords_ang=np.asarray(eq_coords, dtype=np.float64),
                        harmonic_cm1=harmonic_cm1,
                        dx_bohr=np.asarray(plan["dx_bohr"], dtype=np.float64),
                        phi3_cm1=phi3_tensor,
                        masses_amu=plan.get("masses_amu"),
                    )
                    gvpt2_res["rotational_spectroscopy"] = rovib_doc
                    gvpt2_res["lam_modes_below_120cm1"] = rovib_doc.get("lam_modes_below_120cm1", [])
                    gvpt2_res["B_0_excluding_lam_mhz"] = rovib_doc.get("B_0_excluding_lam_mhz")
            if "lam_modes_below_120cm1" not in gvpt2_res:
                gvpt2_res["lam_modes_below_120cm1"] = [
                    {"mode_index": int(k), "omega_cm1": float(w)}
                    for k, w in enumerate(harmonic_cm1)
                    if float(w) < LAM_CUTOFF_CM1
                ]
                gvpt2_res["B_0_excluding_lam_mhz"] = None
            manifest["lam_modes_below_120cm1"] = gvpt2_res["lam_modes_below_120cm1"]
            manifest["B_0_excluding_lam_mhz"] = gvpt2_res["B_0_excluding_lam_mhz"]
            gvpt2_res["status"] = "COMPLETE"
            manifest["status"] = "COMPLETE"
            manifest["gvpt2_results"] = gvpt2_res
        else:
            # Cartesian finite-difference cubic tensor norms when normal-mode basis wasn't pre-supplied
            cubic_max_norm = 0.0
            for k in range(n_modes):
                diff = (displaced_hessians[(k, +1)] - displaced_hessians[(k, -1)]) / (2.0 * step_size)
                cubic_max_norm = max(cubic_max_norm, float(np.max(np.abs(diff))))
            manifest["status"] = "COMPLETE_CARTESIAN_RAW"
            manifest["gvpt2_results"] = {
                "status": "PENDING_NORMAL_MODE_PROJECTION",
                "anharmonic_scope": ANHARMONIC_SCOPE,
                "cartesian_cubic_max_abs": cubic_max_norm,
                "dvpt2_fundamentals_cm1": "PENDING",
                "anharmonic_fundamentals_cm1": "PENDING",
                "gvpt2_fermi_polyad_bands": "PENDING",
                "x_matrix_cm1": "PENDING",
                "zpve_anharmonic_cm1": "PENDING",
            }

    manifest_canonical = json.dumps(manifest, sort_keys=True).encode("utf-8")
    manifest["manifest_sha256"] = hashlib.sha256(manifest_canonical).hexdigest()

    manifest_path = out_dir / "gvpt2_shard_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    return manifest


def run_pyscf_shard(
    *,
    plan_path: Path,
    shard_id: int,
    output_dir: Path,
    method: str = DEFAULT_GVPT2_METHOD,
    basis: str = "def2-SVP",
    charge: int = 0,
    multiplicity: int = 1,
    solvation: str = "gas",
    solvent_name: str | None = None,
    grid_level: int = 5,
    max_post_tr_residual: float = 1e-3,
    threads: int | None = None,
) -> Path:
    """Execute PySCF Cartesian Hessians (grids.level=5, ASR-validated) for every displacement in shard_id."""
    import sys

    repo_root = Path(__file__).resolve().parents[1]
    if str(repo_root / "student") not in sys.path:
        sys.path.insert(0, str(repo_root / "student"))
    import conformers  # noqa: E402
    from pyscf import gto, lib  # noqa: E402

    plan = json.loads(plan_path.resolve().read_text(encoding="utf-8"))
    key = str(int(shard_id))
    if key not in plan["shards"]:
        raise ValueError(f"Shard ID {shard_id} not in plan (valid: {sorted(plan['shards'])}).")

    method_spec, basis_label = conformers.normalize_method_and_basis(method, basis)
    n_threads = max(1, int(threads if threads is not None else os.environ.get("OMP_NUM_THREADS", "4")))
    lib.num_threads(n_threads)

    out_dir = output_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    plan_dir = plan_path.resolve().parent
    dx_bohr_raw = plan.get("dx_bohr")
    dx_bohr_mat = np.asarray(dx_bohr_raw, dtype=np.float64) if dx_bohr_raw is not None else None

    displacements_out: dict[str, Any] = {}
    shard_asr_residuals: list[float] = []
    for entry in plan["shards"][key]:
        did = entry["displacement_id"]
        xyz_file = plan_dir / entry["xyz_relpath"]
        xyz_digest = sha256_file(xyz_file)
        expected_xyz_sha = entry.get("xyz_sha256")
        if expected_xyz_sha is not None and xyz_digest.lower() != str(expected_xyz_sha).strip().lower():
            raise RuntimeError(
                f"Displaced XYZ SHA-256 mismatch for shard {shard_id} displacement {did}: "
                f"expected {expected_xyz_sha}, got {xyz_digest}."
            )
        symbols, coords, _ = parse_xyz_single(xyz_file)
        atoms = [(s, c.tolist()) for s, c in zip(symbols, coords)]
        mol = gto.M(atom=atoms, unit="Angstrom", basis=basis_label, charge=charge, spin=multiplicity - 1, verbose=2)
        mf = conformers._build_pyscf_mf(
            mol,
            method_spec,
            solvation=solvation,
            solvent_name=solvent_name if solvation != "gas" else None,
            grid_level=max(5, int(grid_level)),
        )
        e_tot = float(mf.kernel())
        if not mf.converged:
            raise RuntimeError(f"PySCF SCF failed to converge for shard {shard_id} displacement {did}.")
        hess_raw, hess_diag = conformers.compute_validated_pyscf_hessian(
            mf,
            enforce_asr=True,
            max_post_tr_residual=float(max_post_tr_residual),
        )
        shard_asr_residuals.append(float(hess_diag["post_translational_residual_eh_bohr2"]))
        n_at = len(symbols)
        hess_2d = np.asarray(hess_raw, dtype=np.float64).transpose(0, 2, 1, 3).reshape(3 * n_at, 3 * n_at)
        if dx_bohr_mat is not None:
            hess_out = (dx_bohr_mat @ hess_2d @ dx_bohr_mat.T) * HARTREE_TO_CM1
            hess_basis = "reduced_normal_mode_cm1"
        else:
            hess_out = hess_2d
            hess_basis = "cartesian_hartree_bohr2"
        displacements_out[did] = {
            "mode_index": int(entry["mode_index"]),
            "sign": int(entry["sign"]),
            "energy_hartree": e_tot,
            "grid_level": max(5, int(grid_level)),
            "hessian_asr_diagnostics": hess_diag,
            "hessian_basis": hess_basis,
            "hessian_shape": [int(hess_out.shape[0]), int(hess_out.shape[1])],
            "hessian": hess_out.tolist(),
            "xyz_sha256": xyz_digest,
        }

    shard_doc = {
        "schema": "cochem.gvpt2-shard-result/1",
        "collaborator_institution": "Tennessee Tech University",
        "shard_id": int(shard_id),
        "method": method_spec["label"],
        "basis": basis_label,
        "grid_level": max(5, int(grid_level)),
        "max_post_tr_residual_eh_bohr2": float(max_post_tr_residual),
        "max_observed_post_tr_residual_eh_bohr2": max(shard_asr_residuals) if shard_asr_residuals else 0.0,
        "solvation": solvation,
        "solvent_name": solvent_name if solvation != "gas" else None,
        "threads": n_threads,
        "completed_at_utc": _utc_now(),
        "displacements": displacements_out,
    }
    shard_out_path = out_dir / f"shard_{int(shard_id)}.json"
    shard_out_path.write_text(json.dumps(shard_doc, indent=2) + "\n", encoding="utf-8", newline="\n")
    return shard_out_path


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Deterministic N-shard (default 12) Barone GVPT2 Hessian planner, shard runner, and aggregator (CHEM 312 M3)."
    )
    sub = p.add_subparsers(dest="command", required=True)

    p_plan = sub.add_parser("plan", help="Generate deterministic N-shard displaced-geometry shard plan.")
    p_plan.add_argument("--xyz", required=True, type=Path, help="Optimized equilibrium XYZ file.")
    p_plan.add_argument("--output-dir", required=True, type=Path, help="Directory for gvpt2_plan.json and displaced XYZs.")
    p_plan.add_argument("--n-shards", type=int, default=DEFAULT_N_SHARDS, help=f"Number of parallel shards (default: {DEFAULT_N_SHARDS}).")
    p_plan.add_argument("--step-size", type=float, default=DEFAULT_GVPT2_STEP_Q, help="Displacement step size dq in [0.025, 0.05] (default: 0.04).")
    p_plan.add_argument("--normal-modes-json", type=Path, default=None, help="Optional harmonic normal-modes JSON.")
    p_plan.add_argument("--masses-json", type=Path, default=None, help="Explicit per-atom masses_amu JSON (required for deuterium/isotopologue mode).")
    p_plan.add_argument("--deuterium-count", type=int, default=0, help="Deuterium count (>0 enforces explicit D=2.01410177812 u masses_amu).")
    p_plan.add_argument("--isotopologue-mode", action="store_true", help="Require explicit per-atom masses_amu for isotopologue GVPT2 runs.")

    p_run = sub.add_parser("run-shard", help="Execute PySCF Hessians for one shard_id in 0..N-1.")
    p_run.add_argument("--plan", required=True, type=Path, help="Path to gvpt2_plan.json.")
    p_run.add_argument("--shard-id", required=True, type=int, help="Shard index (0..N-1).")
    p_run.add_argument("--output-dir", required=True, type=Path, help="Directory to write shard_<id>.json.")
    p_run.add_argument("--method", default=DEFAULT_GVPT2_METHOD)
    p_run.add_argument("--basis", default="def2-SVP")
    p_run.add_argument("--charge", type=int, default=0)
    p_run.add_argument("--multiplicity", type=int, default=1)
    p_run.add_argument("--solvation", default="gas")
    p_run.add_argument("--solvent-name", default=None)
    p_run.add_argument("--threads", type=int, default=None, help="PySCF/OpenMP threads (defaults to OMP_NUM_THREADS or 4).")

    p_agg = sub.add_parser("aggregate", help="Aggregate all shards into gvpt2_shard_manifest.json.")
    p_agg.add_argument("--plan", required=True, type=Path, help="Path to gvpt2_plan.json.")
    p_agg.add_argument("--shards-dir", required=True, type=Path, help="Directory containing shard_0.json..shard_<N-1>.json.")
    p_agg.add_argument("--output-dir", required=True, type=Path, help="Directory for gvpt2_shard_manifest.json.")
    p_agg.add_argument("--fermi-delta-cm1", type=float, default=200.0)
    p_agg.add_argument("--fermi-martin-cm1", type=float, default=1.0)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "plan":
        res = build_gvpt2_plan(
            xyz_path=args.xyz,
            output_dir=args.output_dir,
            n_shards=args.n_shards,
            step_size=args.step_size,
            normal_modes_json=args.normal_modes_json,
            masses_json=args.masses_json,
            deuterium_count=args.deuterium_count,
            isotopologue_mode=bool(args.isotopologue_mode),
        )
        print(json.dumps({k: v for k, v in res.items() if k != "shards"}, indent=2))
        return 0
    if args.command == "run-shard":
        out = run_pyscf_shard(
            plan_path=args.plan,
            shard_id=args.shard_id,
            output_dir=args.output_dir,
            method=args.method,
            basis=args.basis,
            charge=args.charge,
            multiplicity=args.multiplicity,
            solvation=args.solvation,
            solvent_name=args.solvent_name,
            threads=args.threads,
        )
        print(json.dumps({"shard_id": args.shard_id, "output": str(out), "sha256": sha256_file(out)}, indent=2))
        return 0
    if args.command == "aggregate":
        res = aggregate_shards(
            plan_path=args.plan,
            shards_dir=args.shards_dir,
            output_dir=args.output_dir,
            fermi_delta_cm1=args.fermi_delta_cm1,
            fermi_martin_cm1=args.fermi_martin_cm1,
        )
        print(json.dumps(res, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
