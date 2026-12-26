"""Interactive 2D SVG & 3D 1:1 Molecular Complex Builder/Editor for CoChem-BASE.

Provides:
- Zero-CDN, zero-script, zero-``<?`` 2D molecular structure SVG depiction using
  RDKit when available with a deterministic NumPy 3D-to-2D bond-graph SVG fallback.
- Built-in real 3D partner geometries (``H2O``, ``D2O`` with dynamically resolved
  AME2020 deuterium mass metadata, and ``CO2``) plus custom partner ``.xyz`` loading.
- Exact SO(3) Rodrigues / quaternion 6-DOF 1:1 complex assembly, chemical anchor
  presets (``carbonyl_O``, ``alkoxyl_O``, ``terminal_alkyne_pi``, ``custom``),
  and rigid acyclic dihedral torsion editing in Monomer A while strictly
  preserving Monomer A as leading atoms ``[0 .. monomer_a_atoms - 1]``.
- Hard ``< 1.2 Å`` inter-fragment steric clash guard blocking invalid exports.
- Pure-LF ``.xyz`` + optional AME2020 ``masses_json`` exporter compatible with
  Workflows ``04_crest_nci_dimer_bsse.yml`` and ``05_gvpt2_6shard_anharmonic.yml``.
- Interactive Voilà / ``ipywidgets`` panel (``MolecularComplexEditorWidget``)
  pairing live 2D SVG preview with pinned local SRI ``3Dmol-2.5.5-min.js``.
"""
from __future__ import annotations

from collections import Counter, deque
from collections.abc import Callable, Sequence
import hashlib
import html
import json
import math
import os
from pathlib import Path
import re
import stat
from typing import Any
import uuid

import numpy as np

from cochem_base.geometry.nuclide_geometry import parse_geometry_identity
from cochem_base.interfaces.molecule_viewer import molecule_viewer_html
from cochem_base.physics.isotopes import get_isotope_mass
from cochem_base.physics.nuclide_resolver import resolve_covalent_radius

HARD_MIN_CLASH_ANGSTROM: float = 1.2
DEFAULT_CLASH_THRESHOLD_ANGSTROM: float = HARD_MIN_CLASH_ANGSTROM

# Benign single-bond covalent radius fallback (Angstrom) when dynamic lookup lacks an entry.
COVALENT_RADII_ANGSTROM: dict[str, float] = {
    "H": 0.32,
    "B": 0.85,
    "C": 0.75,
    "N": 0.71,
    "O": 0.63,
    "F": 0.64,
    "Si": 1.16,
    "P": 1.11,
    "S": 1.03,
    "Cl": 0.99,
    "Br": 1.14,
    "I": 1.33,
}

CPK_COLORS: dict[str, str] = {
    "H": "#475569",
    "D": "#0f766e",
    "C": "#1e293b",
    "N": "#2563eb",
    "O": "#dc2626",
    "F": "#16a34a",
    "S": "#ca8a04",
    "P": "#ea580c",
    "Cl": "#15803d",
    "Br": "#991b1b",
    "I": "#6b21a8",
}

ANCHOR_PRESETS: tuple[tuple[str, str], ...] = (
    ("Carbonyl Oxygen (C=O)", "carbonyl_O"),
    ("Alkoxyl Oxygen (C-O-C)", "alkoxyl_O"),
    ("Terminal Alkyne \u03c0-Cloud (C\u2261C)", "terminal_alkyne_pi"),
    ("Custom Manual Placement", "custom"),
)

VALID_ANCHOR_PRESETS: frozenset[str] = frozenset(code for _, code in ANCHOR_PRESETS)

PARTNER_OPTIONS: tuple[tuple[str, str], ...] = (
    ("Monomer Only", "NONE"),
    ("+ H2O", "H2O"),
    ("+ D2O", "D2O"),
    ("+ CO2", "CO2"),
)

ISOTOPOLOGUE_OPTIONS: tuple[tuple[str, str], ...] = (
    ("Natural (d0)", "none"),
    ("Formyl-d1 (DCOOR)", "formyl_d1"),
)

_XML_DECL_RE = re.compile(r"<\?[\s\S]*?\?>")
_DOCTYPE_RE = re.compile(r"<!DOCTYPE[\s\S]*?>", re.IGNORECASE)
_XML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
_FORBIDDEN_SVG_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"<\?"),
    re.compile(r"<\s*script\b", re.IGNORECASE),
    re.compile(r"javascript\s*:", re.IGNORECASE),
    re.compile(r"\bon[a-z]+\s*=", re.IGNORECASE),
    re.compile(r"https?://(?!www\.w3\.org/)", re.IGNORECASE),
)


class ComplexEditorError(ValueError):
    """Base error raised on invalid geometry, anchor, dihedral, or partner inputs."""


class StericClashError(ComplexEditorError):
    """Raised when an inter-fragment steric clash blocks `.xyz` export."""


def _resolve_deuterium_mass_amu() -> float:
    """Resolve exact AME2020 deuterium nuclear mass dynamically via Mendeleev."""
    return float(get_isotope_mass("H", 2))


def _build_partner_geometries() -> dict[str, dict[str, Any]]:
    """Construct canonical equilibrium 3D geometries (Angstrom) for built-in partners."""
    h2o_coords = (
        (0.000000, 0.000000, 0.000000),
        (0.757000, 0.586000, 0.000000),
        (-0.757000, 0.586000, 0.000000),
    )
    oh_norm = math.hypot(0.757000, 0.586000)
    oh_unit = (0.757000 / oh_norm, 0.586000 / oh_norm, 0.0)
    co2_coords = (
        (0.000000, 0.000000, 0.000000),
        (1.162000, 0.000000, 0.000000),
        (-1.162000, 0.000000, 0.000000),
    )
    d_mass = _resolve_deuterium_mass_amu()
    return {
        "H2O": {
            "partner_id": "H2O",
            "label": "+ H2O",
            "elements": ("O", "H", "H"),
            "isotope_numbers": (0, 0, 0),
            "coordinates_angstrom": h2o_coords,
            "contact_atom_index": 1,
            "approach_axis_local": oh_unit,
            "default_distance_angstrom": 2.00,
            "deuterium_count": 0,
            "deuterium_mass_amu": None,
        },
        "D2O": {
            "partner_id": "D2O",
            "label": "+ D2O",
            "elements": ("O", "H", "H"),
            "isotope_numbers": (16, 2, 2),
            "coordinates_angstrom": h2o_coords,
            "contact_atom_index": 1,
            "approach_axis_local": oh_unit,
            "default_distance_angstrom": 2.00,
            "deuterium_count": 2,
            "deuterium_mass_amu": d_mass,
        },
        "CO2": {
            "partner_id": "CO2",
            "label": "+ CO2",
            "elements": ("C", "O", "O"),
            "isotope_numbers": (0, 0, 0),
            "coordinates_angstrom": co2_coords,
            "contact_atom_index": 0,
            "approach_axis_local": (0.0, 1.0, 0.0),
            "default_distance_angstrom": 2.90,
            "deuterium_count": 0,
            "deuterium_mass_amu": None,
        },
    }


PARTNER_GEOMETRIES: dict[str, dict[str, Any]] = _build_partner_geometries()


def _covalent_radius_angstrom(symbol: str) -> float:
    clean = str(symbol).strip().capitalize()
    try:
        resolved = resolve_covalent_radius(clean)
        if resolved is not None and math.isfinite(resolved) and resolved > 0.0:
            return float(resolved)
    except Exception:
        pass
    return float(COVALENT_RADII_ANGSTROM.get(clean, 0.77))


def compute_hill_formula(elements: Sequence[str]) -> str:
    """Compute canonical Hill formula from element symbols."""
    counts = Counter(str(sym).strip().capitalize() for sym in elements)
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


def compute_isotopic_hill_formula(
    elements: Sequence[str],
    isotope_numbers: Sequence[int],
) -> str:
    """Compute isotopic Hill formula preserving explicit ``D`` (2H) counts."""
    iso_symbols: list[str] = []
    for sym, iso in zip(elements, isotope_numbers, strict=True):
        clean = str(sym).strip().capitalize()
        if clean == "H" and int(iso) == 2:
            iso_symbols.append("D")
        else:
            iso_symbols.append(clean)
    return compute_hill_formula(iso_symbols)


def resolve_atom_masses_amu(
    elements: Sequence[str],
    isotope_numbers: Sequence[int] | None = None,
) -> list[float]:
    """Dynamically resolve per-atom AME2020 monoisotopic masses in amu via Mendeleev."""
    isos = [0] * len(elements) if isotope_numbers is None else [int(x) for x in isotope_numbers]
    if len(isos) != len(elements):
        raise ComplexEditorError(
            f"isotope_numbers length ({len(isos)}) must match elements length ({len(elements)})."
        )
    resolved: list[float] = []
    for sym, iso in zip(elements, isos, strict=True):
        clean = str(sym).strip().capitalize()
        mass_num = iso if iso > 0 else None
        resolved.append(float(get_isotope_mass(clean, mass_num)))
    return resolved


def compute_masses_sha256(masses_amu: Sequence[float]) -> str:
    """Compute canonical SHA-256 hex digest matching ``gvpt2_shard_runner`` and ``build_student_xyz``."""
    canonical = json.dumps(
        [round(float(m), 9) for m in masses_amu],
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def parse_xyz_text(xyz_text: str) -> tuple[list[str], np.ndarray, list[int], str]:
    """Parse an ``.xyz`` text block into ``(elements, coords_angstrom, isotope_numbers, comment)``."""
    if not isinstance(xyz_text, str) or not xyz_text.strip():
        raise ComplexEditorError("XYZ input cannot be empty.")
    cleaned = xyz_text.removeprefix("\ufeff")
    lines = cleaned.strip().splitlines()
    comment = ""
    if lines and lines[0].strip().isdigit() and len(lines) >= 2:
        comment = lines[1].strip()
    try:
        identity = parse_geometry_identity(cleaned)
    except ValueError as exc:
        raise ComplexEditorError(str(exc)) from exc
    elements = list(identity.elements)
    coords = np.asarray(identity.coordinates_angstrom, dtype=np.float64)
    isotope_numbers = [int(num) if num is not None else 0 for num in identity.mass_numbers]
    return elements, coords, isotope_numbers, comment


def format_xyz_text(
    elements: Sequence[str],
    coords: np.ndarray,
    comment: str = "",
) -> str:
    """Format atomic symbols and Angstrom coordinates into a pure-LF ``.xyz`` string."""
    coords_arr = np.asarray(coords, dtype=np.float64)
    if coords_arr.ndim != 2 or coords_arr.shape[1] != 3 or coords_arr.shape[0] != len(elements):
        raise ComplexEditorError("Coordinates shape must be (N, 3) matching elements length.")
    if not np.all(np.isfinite(coords_arr)):
        raise ComplexEditorError("Coordinates must be finite floating-point numbers.")
    safe_comment = re.sub(r"[\r\n]+", " ", str(comment)).strip()
    rows = [str(len(elements)), safe_comment]
    for sym, xyz in zip(elements, coords_arr, strict=True):
        rows.append(f"{sym:<2s} {float(xyz[0]):14.8f} {float(xyz[1]):14.8f} {float(xyz[2]):14.8f}")
    return "\n".join(rows) + "\n"


def load_custom_partner(xyz_text: str, *, partner_id: str = "CUSTOM") -> dict[str, Any]:
    """Parse a custom partner ``.xyz`` into a normalized partner geometry record."""
    elements, coords, isos, comment = parse_xyz_text(xyz_text)
    if len(elements) == 0:
        raise ComplexEditorError("Custom partner XYZ must contain at least one atom.")
    centroid = np.mean(coords, axis=0)
    centered = coords - centroid
    dists = np.linalg.norm(centered, axis=1)
    contact_idx = int(np.argmin(dists))
    clean_id = re.sub(r"[^A-Za-z0-9_-]", "_", str(partner_id).strip() or "CUSTOM")[:32]
    d_count = sum(1 for s, iso in zip(elements, isos, strict=True) if s == "H" and iso == 2)
    return {
        "partner_id": clean_id,
        "label": f"+ {clean_id}",
        "elements": tuple(elements),
        "isotope_numbers": tuple(isos),
        "coordinates_angstrom": tuple(tuple(float(v) for v in row) for row in centered),
        "contact_atom_index": contact_idx,
        "approach_axis_local": (0.0, 1.0, 0.0),
        "default_distance_angstrom": 3.00,
        "deuterium_count": d_count,
        "deuterium_mass_amu": _resolve_deuterium_mass_amu() if d_count > 0 else None,
        "comment": comment,
    }


# ---------------------------------------------------------------------------
# SO(3) Rodrigues & Quaternion Rigid-Body Math
# ---------------------------------------------------------------------------


def rodrigues_rotation_matrix(axis: Sequence[float] | np.ndarray, angle_deg: float) -> np.ndarray:
    """Return an exact 3x3 SO(3) rotation matrix via Rodrigues' rotation formula."""
    angle_val = float(angle_deg)
    if not math.isfinite(angle_val):
        raise ComplexEditorError(f"Rotation angle must be finite, got {angle_deg!r}.")
    axis_vec = np.asarray(axis, dtype=np.float64).reshape(3)
    if not np.all(np.isfinite(axis_vec)):
        raise ComplexEditorError("Rotation axis must contain finite coordinates.")
    theta = math.radians(angle_val)
    if abs(theta) < 1e-15:
        return np.eye(3, dtype=np.float64)
    norm = float(np.linalg.norm(axis_vec))
    if norm < 1e-12:
        raise ComplexEditorError("Rotation axis vector must be non-zero.")
    ux, uy, uz = axis_vec / norm
    skew = np.array(
        [
            [0.0, -uz, uy],
            [uz, 0.0, -ux],
            [-uy, ux, 0.0],
        ],
        dtype=np.float64,
    )
    eye = np.eye(3, dtype=np.float64)
    return eye + math.sin(theta) * skew + (1.0 - math.cos(theta)) * (skew @ skew)


def euler_xyz_to_quaternion(rx_deg: float, ry_deg: float, rz_deg: float) -> np.ndarray:
    """Convert XYZ extrinsic Euler angles (degrees) into a unit quaternion ``[w, x, y, z]``."""
    for angle in (rx_deg, ry_deg, rz_deg):
        if not math.isfinite(float(angle)):
            raise ComplexEditorError(f"Euler angle must be finite, got {angle!r}.")
    hx = math.radians(float(rx_deg)) * 0.5
    hy = math.radians(float(ry_deg)) * 0.5
    hz = math.radians(float(rz_deg)) * 0.5
    cx, sx = math.cos(hx), math.sin(hx)
    cy, sy = math.cos(hy), math.sin(hy)
    cz, sz = math.cos(hz), math.sin(hz)
    # q = qz * qy * qx (corresponding to R = Rz @ Ry @ Rx)
    w = cz * cy * cx + sz * sy * sx
    x = cz * cy * sx - sz * sy * cx
    y = cz * sy * cx + sz * cy * sx
    z = sz * cy * cx - cz * sy * sx
    quat = np.array([w, x, y, z], dtype=np.float64)
    norm = float(np.linalg.norm(quat))
    return quat / norm


def quaternion_to_rotation_matrix(quaternion: Sequence[float] | np.ndarray) -> np.ndarray:
    """Convert a quaternion ``[w, x, y, z]`` to its exact 3x3 SO(3) rotation matrix."""
    quat = np.asarray(quaternion, dtype=np.float64).reshape(4)
    if not np.all(np.isfinite(quat)):
        raise ComplexEditorError("Quaternion components must be finite.")
    norm = float(np.linalg.norm(quat))
    if norm < 1e-12:
        raise ComplexEditorError("Quaternion norm must be non-zero.")
    w, x, y, z = quat / norm
    return np.array(
        [
            [1.0 - 2.0 * (y * y + z * z), 2.0 * (x * y - w * z), 2.0 * (x * z + w * y)],
            [2.0 * (x * y + w * z), 1.0 - 2.0 * (x * x + z * z), 2.0 * (y * z - w * x)],
            [2.0 * (x * z - w * y), 2.0 * (y * z + w * x), 1.0 - 2.0 * (x * x + y * y)],
        ],
        dtype=np.float64,
    )


def euler_rotation_matrix(rx_deg: float, ry_deg: float, rz_deg: float) -> np.ndarray:
    """Return the exact SO(3) matrix ``Rz(rz_deg) @ Ry(ry_deg) @ Rx(rx_deg)`` via unit quaternions."""
    return quaternion_to_rotation_matrix(euler_xyz_to_quaternion(rx_deg, ry_deg, rz_deg))


def rotation_matrix_align_vectors(
    source_vec: Sequence[float] | np.ndarray,
    target_vec: Sequence[float] | np.ndarray,
) -> np.ndarray:
    """Compute an exact SO(3) rotation matrix mapping ``source_vec`` onto ``target_vec``."""
    src = np.asarray(source_vec, dtype=np.float64).reshape(3)
    dst = np.asarray(target_vec, dtype=np.float64).reshape(3)
    src_norm = float(np.linalg.norm(src))
    dst_norm = float(np.linalg.norm(dst))
    if src_norm < 1e-12 or dst_norm < 1e-12:
        return np.eye(3, dtype=np.float64)
    u = src / src_norm
    v = dst / dst_norm
    dot = float(np.clip(np.dot(u, v), -1.0, 1.0))
    if dot > 1.0 - 1e-12:
        return np.eye(3, dtype=np.float64)
    if dot < -1.0 + 1e-12:
        ref = np.array([1.0, 0.0, 0.0], dtype=np.float64) if abs(u[0]) < 0.9 else np.array([0.0, 1.0, 0.0], dtype=np.float64)
        ortho = np.cross(u, ref)
        return rodrigues_rotation_matrix(ortho, 180.0)
    axis = np.cross(u, v)
    angle_deg = math.degrees(math.acos(dot))
    return rodrigues_rotation_matrix(axis, angle_deg)


# ---------------------------------------------------------------------------
# Molecular Topology, Anchor Detection, Dihedrals & Steric Clash Guard
# ---------------------------------------------------------------------------


def detect_covalent_bonds(
    elements: Sequence[str],
    coords: np.ndarray,
    *,
    tolerance_scale: float = 1.25,
) -> list[tuple[int, int]]:
    """Detect covalent bonds ``(i, j)`` (``i < j``) using dynamic covalent radii."""
    coords_arr = np.asarray(coords, dtype=np.float64)
    n_atoms = len(elements)
    if n_atoms < 2:
        return []
    radii = [_covalent_radius_angstrom(sym) for sym in elements]
    bonds: list[tuple[int, int]] = []
    for i in range(n_atoms):
        for j in range(i + 1, n_atoms):
            dist = float(np.linalg.norm(coords_arr[i] - coords_arr[j]))
            cutoff = float(tolerance_scale) * (radii[i] + radii[j])
            if 0.40 <= dist <= cutoff:
                bonds.append((i, j))
    return bonds


def _build_adjacency(n_atoms: int, bonds: Sequence[tuple[int, int]]) -> list[list[int]]:
    adj: list[list[int]] = [[] for _ in range(n_atoms)]
    for i, j in bonds:
        adj[i].append(j)
        adj[j].append(i)
    return adj


def detect_chemical_anchors(
    elements: Sequence[str],
    coords: np.ndarray,
) -> dict[str, dict[str, Any]]:
    """Detect named CHEM 312 docking anchor sites and outward approach vectors."""
    coords_arr = np.asarray(coords, dtype=np.float64)
    n_atoms = len(elements)
    bonds = detect_covalent_bonds(elements, coords_arr)
    adj = _build_adjacency(n_atoms, bonds)
    centroid = np.mean(coords_arr, axis=0)

    def _unit_or_default(vec: np.ndarray, default: tuple[float, float, float] = (1.0, 0.0, 0.0)) -> np.ndarray:
        norm = float(np.linalg.norm(vec))
        if norm > 1e-8:
            return vec / norm
        return np.asarray(default, dtype=np.float64)

    # 1. Carbonyl oxygen (C=O): terminal O (deg 1) bonded to C at <= 1.32 A
    carbonyl_anchor: dict[str, Any] | None = None
    for idx, sym in enumerate(elements):
        if sym == "O" and len(adj[idx]) == 1:
            nbr = adj[idx][0]
            if elements[nbr] == "C":
                bond_len = float(np.linalg.norm(coords_arr[idx] - coords_arr[nbr]))
                if bond_len <= 1.32:
                    direction = _unit_or_default(coords_arr[idx] - coords_arr[nbr])
                    carbonyl_anchor = {
                        "preset": "carbonyl_O",
                        "point": coords_arr[idx].copy(),
                        "direction": direction,
                        "atom_indices": [idx],
                        "found": True,
                        "description": f"Carbonyl oxygen O{idx + 1} (C{nbr + 1}=O{idx + 1})",
                    }
                    break

    # 2. Alkoxyl / ring ester oxygen (C-O-C): O (deg 2) bonded to two C atoms
    alkoxyl_anchor: dict[str, Any] | None = None
    for idx, sym in enumerate(elements):
        if sym == "O" and len(adj[idx]) == 2:
            nbr1, nbr2 = adj[idx]
            if elements[nbr1] == "C" and elements[nbr2] == "C":
                u1 = _unit_or_default(coords_arr[nbr1] - coords_arr[idx])
                u2 = _unit_or_default(coords_arr[nbr2] - coords_arr[idx])
                bisector_out = -(u1 + u2)
                direction = _unit_or_default(bisector_out, tuple(_unit_or_default(coords_arr[idx] - centroid)))
                alkoxyl_anchor = {
                    "preset": "alkoxyl_O",
                    "point": coords_arr[idx].copy(),
                    "direction": direction,
                    "atom_indices": [idx],
                    "found": True,
                    "description": f"Alkoxyl oxygen O{idx + 1} (C{nbr1 + 1}-O{idx + 1}-C{nbr2 + 1})",
                }
                break

    # 3. Terminal alkyne pi-cloud (H-C#C-R): C-C triple bond <= 1.26 A
    alkyne_anchor: dict[str, Any] | None = None
    for i, j in bonds:
        if elements[i] == "C" and elements[j] == "C":
            dist = float(np.linalg.norm(coords_arr[i] - coords_arr[j]))
            if dist <= 1.26 and len(adj[i]) <= 2 and len(adj[j]) <= 2:
                mid = 0.5 * (coords_arr[i] + coords_arr[j])
                axis = _unit_or_default(coords_arr[j] - coords_arr[i])
                outward = mid - centroid
                perp = outward - float(np.dot(outward, axis)) * axis
                if float(np.linalg.norm(perp)) < 1e-6:
                    ref = np.array([0.0, 0.0, 1.0]) if abs(axis[2]) < 0.9 else np.array([0.0, 1.0, 0.0])
                    perp = np.cross(axis, ref)
                direction = _unit_or_default(perp)
                alkyne_anchor = {
                    "preset": "terminal_alkyne_pi",
                    "point": mid,
                    "direction": direction,
                    "atom_indices": [i, j],
                    "found": True,
                    "description": f"Terminal alkyne \u03c0-cloud (C{i + 1}\u2261C{j + 1})",
                }
                break

    # Fallback anchor outside molecular +x edge
    x_dir = np.array([1.0, 0.0, 0.0], dtype=np.float64)
    x_projections = (coords_arr - centroid) @ x_dir
    max_x_idx = int(np.argmax(x_projections))
    custom_anchor = {
        "preset": "custom",
        "point": coords_arr[max_x_idx].copy(),
        "direction": x_dir.copy(),
        "atom_indices": [max_x_idx],
        "found": True,
        "description": f"Custom anchor starting near {elements[max_x_idx]}{max_x_idx + 1}",
    }

    # Outward fallback for missing chemical motifs (never crashes)
    outer_idx = int(np.argmax(np.linalg.norm(coords_arr - centroid, axis=1)))
    outer_dir = _unit_or_default(coords_arr[outer_idx] - centroid)

    def _fallback(preset: str, label: str) -> dict[str, Any]:
        return {
            "preset": preset,
            "point": coords_arr[outer_idx].copy(),
            "direction": outer_dir.copy(),
            "atom_indices": [outer_idx],
            "found": False,
            "description": f"{label} not present; using outward fallback near {elements[outer_idx]}{outer_idx + 1}",
        }

    return {
        "carbonyl_O": carbonyl_anchor or _fallback("carbonyl_O", "Carbonyl O"),
        "alkoxyl_O": alkoxyl_anchor or _fallback("alkoxyl_O", "Alkoxyl O"),
        "terminal_alkyne_pi": alkyne_anchor or _fallback("terminal_alkyne_pi", "Terminal alkyne"),
        "custom": custom_anchor,
    }


def detect_formyl_hydrogen_index(
    elements: Sequence[str],
    coords: np.ndarray,
) -> int | None:
    """Locate the formyl H atom attached to a ``O=C(H)-O`` carbon, if present."""
    coords_arr = np.asarray(coords, dtype=np.float64)
    bonds = detect_covalent_bonds(elements, coords_arr)
    adj = _build_adjacency(len(elements), bonds)
    for idx, sym in enumerate(elements):
        if sym != "C":
            continue
        nbrs = adj[idx]
        h_nbrs = [n for n in nbrs if elements[n] == "H"]
        o_nbrs = [n for n in nbrs if elements[n] == "O"]
        has_carbonyl_o = any(
            len(adj[o_idx]) == 1 and float(np.linalg.norm(coords_arr[idx] - coords_arr[o_idx])) <= 1.32
            for o_idx in o_nbrs
        )
        if has_carbonyl_o and len(h_nbrs) == 1:
            return int(h_nbrs[0])
    return None


def find_rotatable_bonds(
    elements: Sequence[str],
    coords: np.ndarray,
) -> list[tuple[int, int, str]]:
    """Identify acyclic rotatable single bonds ``(i, j, label)`` in Monomer A."""
    coords_arr = np.asarray(coords, dtype=np.float64)
    n_atoms = len(elements)
    bonds = detect_covalent_bonds(elements, coords_arr)
    adj = _build_adjacency(n_atoms, bonds)
    rotatable: list[tuple[int, int, str]] = []
    for i, j in bonds:
        # Exclude terminal bonds (degree 1 on either side)
        if len(adj[i]) < 2 or len(adj[j]) < 2:
            continue
        # Exclude triple bonds (linear C#C)
        dist = float(np.linalg.norm(coords_arr[i] - coords_arr[j]))
        if elements[i] == "C" and elements[j] == "C" and dist <= 1.26:
            continue
        # Check whether removing (i, j) disconnects i and j (i.e., acyclic bridge bond)
        visited: set[int] = {j}
        queue: deque[int] = deque([j])
        while queue:
            cur = queue.popleft()
            for nbr in adj[cur]:
                if (cur == j and nbr == i) or (cur == i and nbr == j):
                    continue
                if nbr not in visited:
                    visited.add(nbr)
                    queue.append(nbr)
        if i not in visited:
            label = f"{elements[i]}{i + 1}-{elements[j]}{j + 1}"
            rotatable.append((i, j, label))
    return rotatable


def rotate_dihedral(
    elements: Sequence[str],
    coords: np.ndarray,
    atom_i: int,
    atom_j: int,
    delta_deg: float,
) -> np.ndarray:
    """Rigidly rotate the ``atom_j``-side fragment around acyclic bond ``(atom_i, atom_j)``."""
    coords_arr = np.asarray(coords, dtype=np.float64).copy()
    n_atoms = len(elements)
    if coords_arr.shape != (n_atoms, 3):
        raise ComplexEditorError("Coordinates shape must be (N, 3) matching elements length.")
    if not (0 <= atom_i < n_atoms and 0 <= atom_j < n_atoms and atom_i != atom_j):
        raise ComplexEditorError(
            f"Invalid dihedral bond indices ({atom_i}, {atom_j}) for {n_atoms} atoms."
        )
    bonds = detect_covalent_bonds(elements, coords_arr)
    adj = _build_adjacency(n_atoms, bonds)
    if atom_j not in adj[atom_i]:
        raise ComplexEditorError(f"Atoms ({atom_i}, {atom_j}) are not covalently bonded.")

    visited: set[int] = {atom_j}
    queue: deque[int] = deque([atom_j])
    while queue:
        cur = queue.popleft()
        for nbr in adj[cur]:
            if (cur == atom_j and nbr == atom_i) or (cur == atom_i and nbr == atom_j):
                continue
            if nbr not in visited:
                visited.add(nbr)
                queue.append(nbr)

    if atom_i in visited:
        raise ComplexEditorError(
            f"Bond ({atom_i}, {atom_j}) belongs to a ring and cannot undergo rigid acyclic torsion."
        )

    axis = coords_arr[atom_j] - coords_arr[atom_i]
    rot = rodrigues_rotation_matrix(axis, float(delta_deg))
    origin = coords_arr[atom_j].copy()
    moving_indices = sorted(idx for idx in visited if idx != atom_j)
    if moving_indices:
        shifted = coords_arr[moving_indices] - origin
        coords_arr[moving_indices] = (shifted @ rot.T) + origin
    return coords_arr


def compute_dihedral_deg(coords: np.ndarray, i: int, j: int, k: int, l_idx: int) -> float:
    """Compute the signed IUPAC dihedral angle ``(i-j-k-l)`` in degrees ``[-180, 180]``."""
    pts = np.asarray(coords, dtype=np.float64)
    b0 = pts[i] - pts[j]
    b1 = pts[k] - pts[j]
    b2 = pts[l_idx] - pts[k]
    b1_norm = float(np.linalg.norm(b1))
    if b1_norm < 1e-12:
        raise ComplexEditorError("Central bond vector for dihedral calculation has zero length.")
    b1_unit = b1 / b1_norm
    v = b0 - float(np.dot(b0, b1_unit)) * b1_unit
    w = b2 - float(np.dot(b2, b1_unit)) * b1_unit
    x = float(np.dot(v, w))
    y = float(np.dot(np.cross(b1_unit, v), w))
    return math.degrees(math.atan2(y, x))


def _validate_clash_threshold(min_dist_angstrom: float) -> float:
    """Enforce the inviolable >= 1.2 A steric clash threshold floor."""
    if isinstance(min_dist_angstrom, bool):
        raise ComplexEditorError("min_dist_angstrom must be a finite number >= 1.2 A, not bool.")
    try:
        threshold = float(min_dist_angstrom)
    except (TypeError, ValueError) as exc:
        raise ComplexEditorError(
            f"min_dist_angstrom must be a finite number >= {HARD_MIN_CLASH_ANGSTROM:.1f} A."
        ) from exc
    if not math.isfinite(threshold) or threshold < HARD_MIN_CLASH_ANGSTROM:
        raise ComplexEditorError(
            f"Steric clash guard threshold cannot be lowered below {HARD_MIN_CLASH_ANGSTROM:.1f} A "
            f"(received {min_dist_angstrom!r})."
        )
    return threshold


def check_interfragment_clash(
    coords_a: np.ndarray,
    coords_b: np.ndarray,
    min_dist_angstrom: float = HARD_MIN_CLASH_ANGSTROM,
) -> dict[str, Any]:
    """Check pairwise inter-fragment distances against the inviolable ``>= 1.2 Å`` steric clash guard."""
    threshold = _validate_clash_threshold(min_dist_angstrom)
    arr_a = np.asarray(coords_a, dtype=np.float64)
    arr_b = np.asarray(coords_b, dtype=np.float64)
    if arr_a.size == 0 or arr_b.size == 0:
        return {
            "has_clash": False,
            "min_distance_angstrom": math.inf,
            "threshold_angstrom": threshold,
            "offending_pair": None,
            "closest_pair": None,
            "offending_complex_pair": None,
        }
    arr_a = arr_a.reshape(-1, 3)
    arr_b = arr_b.reshape(-1, 3)
    diff = arr_a[:, None, :] - arr_b[None, :, :]
    dists = np.linalg.norm(diff, axis=2)
    flat_idx = int(np.argmin(dists))
    idx_a, idx_b = divmod(flat_idx, arr_b.shape[0])
    min_dist = float(dists[idx_a, idx_b])
    has_clash = bool(min_dist < threshold)
    pair = (int(idx_a), int(idx_b))
    return {
        "has_clash": has_clash,
        "min_distance_angstrom": min_dist,
        "threshold_angstrom": threshold,
        "offending_pair": pair if has_clash else None,
        "closest_pair": pair,
        "offending_complex_pair": (int(idx_a), int(arr_a.shape[0] + idx_b)) if has_clash else None,
    }


# ---------------------------------------------------------------------------
# Zero-CDN 2D Molecular Structure SVG Renderer (RDKit + Deterministic XYZ Fallback)
# ---------------------------------------------------------------------------


def _sanitize_and_verify_svg(raw_svg: str, *, title: str = "") -> str:
    """Strip XML declarations/doctypes and enforce zero-CDN, zero-script, zero-``<?`` SVG."""
    cleaned = _XML_DECL_RE.sub("", raw_svg)
    cleaned = _DOCTYPE_RE.sub("", cleaned)
    cleaned = _XML_COMMENT_RE.sub("", cleaned).strip()
    start = cleaned.find("<svg")
    end = cleaned.rfind("</svg>")
    if start == -1 or end == -1:
        raise ComplexEditorError("2D structure renderer did not produce a valid <svg> element.")
    svg = cleaned[start : end + len("</svg>")]
    if title:
        safe_title = html.escape(str(title), quote=True)
        if "<title>" not in svg:
            insert_at = svg.find(">") + 1
            svg = svg[:insert_at] + f"<title>{safe_title}</title>" + svg[insert_at:]
    for pattern in _FORBIDDEN_SVG_PATTERNS:
        if pattern.search(svg):
            raise ComplexEditorError("Rendered SVG failed zero-script / zero-CDN / zero-XML-PI sanitization.")
    return svg


def _project_3d_to_2d_deterministic(coords: np.ndarray) -> np.ndarray:
    """Deterministically project 3D coordinates onto their top 2 principal axes via SVD."""
    pts = np.asarray(coords, dtype=np.float64).reshape(-1, 3)
    n_pts = pts.shape[0]
    if n_pts == 0:
        return np.empty((0, 2), dtype=np.float64)
    if n_pts == 1:
        return np.array([[0.0, 0.0]], dtype=np.float64)
    centered = pts - np.mean(pts, axis=0, keepdims=True)
    _, _, vh = np.linalg.svd(centered, full_matrices=False)
    basis = vh[:2].copy()
    # Deterministic sign convention: largest-magnitude component of each axis is positive.
    for row_idx in range(2):
        max_col = int(np.argmax(np.abs(basis[row_idx])))
        if basis[row_idx, max_col] < 0.0:
            basis[row_idx] *= -1.0
    projected = centered @ basis.T
    if float(np.ptp(projected[:, 0])) < 1e-6 and float(np.ptp(projected[:, 1])) < 1e-6:
        projected = centered[:, :2]
    return projected


def render_xyz_bond_graph_svg_2d(
    xyz_text: str,
    *,
    title: str = "",
    fragment_split_index: int | None = None,
    hbond_pairs: Sequence[tuple[int, int]] | None = None,
    isotope_numbers: Sequence[int] | None = None,
    width: int = 420,
    height: int = 280,
) -> str:
    """Render a deterministic zero-CDN 2D bond-graph SVG directly from 3D ``.xyz`` coordinates."""
    elements, coords, parsed_isos, comment = parse_xyz_text(xyz_text)
    isos = parsed_isos if isotope_numbers is None else [int(x) for x in isotope_numbers]
    n_atoms = len(elements)
    w = max(160, int(width))
    h = max(120, int(height))

    proj = _project_3d_to_2d_deterministic(coords)
    min_xy = np.min(proj, axis=0)
    max_xy = np.max(proj, axis=0)
    span_x = max(float(max_xy[0] - min_xy[0]), 1.0)
    span_y = max(float(max_xy[1] - min_xy[1]), 1.0)
    pad_top = 34.0 if title else 22.0
    pad_side = 30.0
    pad_bottom = 24.0
    usable_w = max(w - 2.0 * pad_side, 40.0)
    usable_h = max(h - pad_top - pad_bottom, 40.0)
    scale = min(usable_w / span_x, usable_h / span_y)
    mid_xy = 0.5 * (min_xy + max_xy)
    cx = w * 0.5
    cy = pad_top + usable_h * 0.5

    screen = np.empty((n_atoms, 2), dtype=np.float64)
    screen[:, 0] = cx + (proj[:, 0] - mid_xy[0]) * scale
    screen[:, 1] = cy - (proj[:, 1] - mid_xy[1]) * scale

    # Detect intra-fragment covalent bonds cleanly (never draw covalent sticks across fragments)
    bonds: list[tuple[int, int]] = []
    if fragment_split_index is not None and 1 <= fragment_split_index < n_atoms:
        bonds_a = detect_covalent_bonds(elements[:fragment_split_index], coords[:fragment_split_index])
        bonds_b = detect_covalent_bonds(elements[fragment_split_index:], coords[fragment_split_index:])
        bonds.extend(bonds_a)
        bonds.extend((i + fragment_split_index, j + fragment_split_index) for i, j in bonds_b)
    else:
        bonds = detect_covalent_bonds(elements, coords)

    safe_title = html.escape(title or comment or f"2D Structure ({compute_hill_formula(elements)})", quote=True)
    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
        f'role="img" aria-label="{safe_title}">',
        f"<title>{safe_title}</title>",
        f'<rect x="0" y="0" width="{w}" height="{h}" rx="8" fill="#ffffff" stroke="#cbd5e1" stroke-width="1"/>',
    ]
    if title:
        parts.append(
            f'<text x="{w * 0.5:.1f}" y="20" text-anchor="middle" '
            'font-family="system-ui,-apple-system,Segoe UI,sans-serif" font-size="12" '
            f'font-weight="600" fill="#0f172a">{safe_title}</text>'
        )

    # Covalent bonds
    for i, j in bonds:
        x1, y1 = float(screen[i, 0]), float(screen[i, 1])
        x2, y2 = float(screen[j, 0]), float(screen[j, 1])
        is_partner = fragment_split_index is not None and i >= fragment_split_index and j >= fragment_split_index
        stroke = "#0284c7" if is_partner else "#334155"
        dist_3d = float(np.linalg.norm(coords[i] - coords[j]))
        pair_set = {elements[i], elements[j]}
        dx, dy = x2 - x1, y2 - y1
        seg_len = math.hypot(dx, dy)
        nx, ny = (-dy / seg_len, dx / seg_len) if seg_len > 1e-6 else (0.0, 1.0)
        if pair_set == {"C"} and dist_3d <= 1.26:
            # Triple bond C#C
            for off in (-3.2, 0.0, 3.2):
                parts.append(
                    f'<line x1="{x1 + nx * off:.2f}" y1="{y1 + ny * off:.2f}" '
                    f'x2="{x2 + nx * off:.2f}" y2="{y2 + ny * off:.2f}" '
                    f'stroke="{stroke}" stroke-width="1.8" stroke-linecap="round"/>'
                )
        elif pair_set == {"C", "O"} and dist_3d <= 1.28:
            # Double bond C=O
            for off in (-2.2, 2.2):
                parts.append(
                    f'<line x1="{x1 + nx * off:.2f}" y1="{y1 + ny * off:.2f}" '
                    f'x2="{x2 + nx * off:.2f}" y2="{y2 + ny * off:.2f}" '
                    f'stroke="{stroke}" stroke-width="2.0" stroke-linecap="round"/>'
                )
        else:
            parts.append(
                f'<line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" '
                f'stroke="{stroke}" stroke-width="2.2" stroke-linecap="round"/>'
            )

    # Dashed H-bond / non-covalent guide lines
    if hbond_pairs:
        for idx_a, idx_b in hbond_pairs:
            if 0 <= idx_a < n_atoms and 0 <= idx_b < n_atoms and idx_a != idx_b:
                x1, y1 = float(screen[idx_a, 0]), float(screen[idx_a, 1])
                x2, y2 = float(screen[idx_b, 0]), float(screen[idx_b, 1])
                dist_3d = float(np.linalg.norm(coords[idx_a] - coords[idx_b]))
                mx, my = 0.5 * (x1 + x2), 0.5 * (y1 + y2)
                parts.append(
                    f'<line class="cochem-hbond-guide" x1="{x1:.2f}" y1="{y1:.2f}" '
                    f'x2="{x2:.2f}" y2="{y2:.2f}" stroke="#0284c7" stroke-width="2.0" '
                    'stroke-dasharray="5,4" stroke-linecap="round"/>'
                )
                parts.append(
                    f'<text x="{mx:.1f}" y="{my - 5.0:.1f}" text-anchor="middle" '
                    'font-family="system-ui,-apple-system,Segoe UI,sans-serif" font-size="10" '
                    f'font-weight="600" fill="#0369a1">{dist_3d:.2f} \u00c5</text>'
                )

    # Atom circles and element labels
    for idx, sym in enumerate(elements):
        x, y = float(screen[idx, 0]), float(screen[idx, 1])
        disp_sym = "D" if (sym == "H" and idx < len(isos) and isos[idx] == 2) else sym
        color = CPK_COLORS.get(disp_sym, "#475569")
        is_partner = fragment_split_index is not None and idx >= fragment_split_index
        ring_color = "#0284c7" if is_partner else "#ffffff"
        radius = 8.5 if disp_sym in ("H", "D") else 10.5
        parts.append(
            f'<circle cx="{x:.2f}" cy="{y:.2f}" r="{radius:.1f}" fill="#ffffff" '
            f'stroke="{ring_color}" stroke-width="1.5"/>'
        )
        parts.append(
            f'<text x="{x:.2f}" y="{y + 4.0:.2f}" text-anchor="middle" '
            'font-family="system-ui,-apple-system,Segoe UI,sans-serif" font-size="11" '
            f'font-weight="700" fill="{color}">{html.escape(disp_sym)}</text>'
        )

    parts.append("</svg>")
    return _sanitize_and_verify_svg("\n".join(parts))


def render_structure_svg_2d(
    xyz_text: str,
    smiles: str | None = None,
    title: str = "",
    *,
    fragment_split_index: int | None = None,
    hbond_pairs: Sequence[tuple[int, int]] | None = None,
    isotope_numbers: Sequence[int] | None = None,
    width: int = 420,
    height: int = 280,
    use_rdkit: bool = True,
) -> str:
    """Render a clean zero-CDN, zero-script, zero-``<?`` 2D ``<svg>`` depiction.

    Uses RDKit ``MolDraw2DSVG`` for single-molecule SMILES depictions when
    installed and ``use_rdkit=True``; uses the deterministic NumPy 3D-to-2D
    bond-graph SVG renderer for 1:1 complexes (preserving H-bond dashed guides
    and live geometric poses) or whenever RDKit is unavailable or ``smiles``
    is omitted.
    """
    # Always validate xyz_text first so malformed geometry fails closed
    parse_xyz_text(xyz_text)

    if use_rdkit and smiles and fragment_split_index is None and not hbond_pairs:
        try:
            from rdkit import Chem  # type: ignore[import-not-found]
            from rdkit.Chem import rdDepictor  # type: ignore[import-not-found]
            from rdkit.Chem.Draw import rdMolDraw2D  # type: ignore[import-not-found]

            mol = Chem.MolFromSmiles(str(smiles).strip())
            if mol is not None:
                rdDepictor.Compute2DCoords(mol)
                drawer = rdMolDraw2D.MolDraw2DSVG(max(160, int(width)), max(120, int(height)))
                opts = drawer.drawOptions()
                opts.addStereoAnnotation = True
                drawer.DrawMolecule(mol)
                drawer.FinishDrawing()
                svg_text = drawer.GetDrawingText()
                return _sanitize_and_verify_svg(svg_text, title=title or str(smiles).strip())
        except Exception:
            pass

    return render_xyz_bond_graph_svg_2d(
        xyz_text,
        title=title,
        fragment_split_index=fragment_split_index,
        hbond_pairs=hbond_pairs,
        isotope_numbers=isotope_numbers,
        width=width,
        height=height,
    )


# ---------------------------------------------------------------------------
# Stateful 6-DOF 1:1 Complex Editor & Workflow 04-07 Exporter
# ---------------------------------------------------------------------------


class ComplexEditorState:
    """6-DOF 1:1 molecular complex editor preserving Monomer A as leading atoms."""

    def __init__(
        self,
        monomer_a_elements: Sequence[str],
        monomer_a_coords: np.ndarray,
        *,
        smiles: str | None = None,
        label: str = "Monomer A",
        isotope_numbers: Sequence[int] | None = None,
    ) -> None:
        self.monomer_a_elements: list[str] = []
        self.monomer_a_base_coords: np.ndarray = np.empty((0, 3), dtype=np.float64)
        self.monomer_a_coords: np.ndarray = np.empty((0, 3), dtype=np.float64)
        self.monomer_a_base_isotopes: list[int] = []
        self.monomer_a_smiles: str | None = None
        self.monomer_a_label: str = label

        self.partner_name: str = "NONE"
        self.custom_partner: dict[str, Any] | None = None
        self.anchor_preset: str = "carbonyl_O"
        self.r_angstrom: float = 2.00
        self.translation_angstrom: tuple[float, float, float] = (0.0, 0.0, 0.0)
        self.rotation_deg: tuple[float, float, float] = (0.0, 0.0, 0.0)
        self.dihedral_bond: tuple[int, int] | None = None
        self.dihedral_delta_deg: float = 0.0
        self.isotopologue_mode: str = "none"

        self._set_monomer_arrays(
            monomer_a_elements,
            monomer_a_coords,
            smiles=smiles,
            label=label,
            isotope_numbers=isotope_numbers,
        )

    def _set_monomer_arrays(
        self,
        elements: Sequence[str],
        coords: np.ndarray,
        *,
        smiles: str | None,
        label: str,
        isotope_numbers: Sequence[int] | None,
    ) -> None:
        elems = [str(s).strip().capitalize() for s in elements]
        arr = np.asarray(coords, dtype=np.float64).copy()
        if arr.ndim != 2 or arr.shape != (len(elems), 3) or len(elems) == 0:
            raise ComplexEditorError("Monomer A must have non-empty elements and matching (N, 3) coordinates.")
        if not np.all(np.isfinite(arr)):
            raise ComplexEditorError("Monomer A coordinates must be finite.")
        isos = [0] * len(elems) if isotope_numbers is None else [int(x) for x in isotope_numbers]
        if len(isos) != len(elems):
            raise ComplexEditorError("Monomer A isotope_numbers must match atom count.")
        self.monomer_a_elements = elems
        self.monomer_a_base_coords = arr
        self.monomer_a_coords = arr.copy()
        self.monomer_a_base_isotopes = isos
        self.monomer_a_smiles = smiles.strip() if isinstance(smiles, str) and smiles.strip() else None
        self.monomer_a_label = str(label or "Monomer A").strip() or "Monomer A"
        self.dihedral_bond = None
        self.dihedral_delta_deg = 0.0
        self.isotopologue_mode = "none"

    @classmethod
    def from_xyz(
        cls,
        xyz_text: str,
        *,
        smiles: str | None = None,
        label: str = "Monomer A",
        isotope_numbers: Sequence[int] | None = None,
    ) -> "ComplexEditorState":
        elements, coords, parsed_isos, comment = parse_xyz_text(xyz_text)
        chosen_isos = parsed_isos if isotope_numbers is None else list(isotope_numbers)
        return cls(
            elements,
            coords,
            smiles=smiles,
            label=label or comment or "Monomer A",
            isotope_numbers=chosen_isos,
        )

    @classmethod
    def from_smiles(
        cls,
        smiles: str,
        *,
        label: str | None = None,
        seed: int = 20261222,
    ) -> "ComplexEditorState":
        """Build a real 3D starting monomer from SMILES via RDKit ETKDGv3 + MMFF94s/UFF."""
        try:
            from rdkit import Chem  # type: ignore[import-not-found]
            from rdkit.Chem import AllChem  # type: ignore[import-not-found]
        except ImportError as exc:
            raise ComplexEditorError("RDKit is required to generate 3D coordinates directly from SMILES.") from exc

        mol = Chem.MolFromSmiles(str(smiles).strip())
        if mol is None:
            raise ComplexEditorError(f"Invalid SMILES string: {smiles!r}")
        mol_h = Chem.AddHs(mol)
        params = AllChem.ETKDGv3()
        params.randomSeed = int(seed)
        status = AllChem.EmbedMolecule(mol_h, params)
        if status != 0:
            params.useRandomCoords = True
            status = AllChem.EmbedMolecule(mol_h, params)
        if status != 0:
            raise ComplexEditorError(f"RDKit failed to embed 3D coordinates for SMILES {smiles!r}.")
        if AllChem.MMFFHasAllMoleculeParams(mol_h):
            AllChem.MMFFOptimizeMolecule(mol_h, mmffVariant="MMFF94s", maxIters=500)
        else:
            AllChem.UFFOptimizeMolecule(mol_h, maxIters=500)
        conf = mol_h.GetConformer()
        elements = [atom.GetSymbol() for atom in mol_h.GetAtoms()]
        isos = [int(atom.GetIsotope()) for atom in mol_h.GetAtoms()]
        coords = np.asarray(
            [
                [conf.GetAtomPosition(i).x, conf.GetAtomPosition(i).y, conf.GetAtomPosition(i).z]
                for i in range(mol_h.GetNumAtoms())
            ],
            dtype=np.float64,
        )
        coords -= np.mean(coords, axis=0, keepdims=True)
        return cls(
            elements,
            coords,
            smiles=smiles,
            label=label or str(smiles).strip(),
            isotope_numbers=isos,
        )

    @property
    def monomer_a_atoms(self) -> int:
        """Exact count of Monomer A leading atoms ``[0 .. monomer_a_atoms - 1]``."""
        return len(self.monomer_a_elements)

    def load_monomer_xyz(
        self,
        xyz_text: str,
        *,
        smiles: str | None = None,
        label: str = "Monomer A",
        isotope_numbers: Sequence[int] | None = None,
    ) -> None:
        """Replace Monomer A while resetting dihedral torsion cleanly."""
        elements, coords, parsed_isos, comment = parse_xyz_text(xyz_text)
        chosen_isos = parsed_isos if isotope_numbers is None else list(isotope_numbers)
        self._set_monomer_arrays(
            elements,
            coords,
            smiles=smiles,
            label=label or comment or "Monomer A",
            isotope_numbers=chosen_isos,
        )

    def set_partner(
        self,
        partner_name: str,
        *,
        custom_xyz: str | None = None,
        reset_distance: bool = True,
    ) -> None:
        """Select docking partner (``NONE``, ``H2O``, ``D2O``, ``CO2``, or ``CUSTOM``)."""
        cleaned = str(partner_name or "NONE").strip().upper()
        if cleaned in {"NONE", "MONOMER", "MONOMER ONLY", ""}:
            self.partner_name = "NONE"
            self.custom_partner = None
            return
        if cleaned == "CUSTOM":
            if custom_xyz is None:
                raise ComplexEditorError("custom_xyz is required when partner_name='CUSTOM'.")
            self.custom_partner = load_custom_partner(custom_xyz)
            self.partner_name = "CUSTOM"
            if reset_distance:
                self.r_angstrom = float(self.custom_partner["default_distance_angstrom"])
            return
        if cleaned not in PARTNER_GEOMETRIES:
            raise ComplexEditorError(
                f"Unsupported partner {partner_name!r}; expected NONE, H2O, D2O, CO2, or CUSTOM."
            )
        self.partner_name = cleaned
        self.custom_partner = None
        if reset_distance:
            self.r_angstrom = float(PARTNER_GEOMETRIES[cleaned]["default_distance_angstrom"])

    def set_anchor_preset(self, preset: str) -> None:
        """Select a named chemical anchor site preset."""
        cleaned = str(preset or "").strip()
        if cleaned not in VALID_ANCHOR_PRESETS:
            raise ComplexEditorError(
                f"Unknown anchor preset {preset!r}; expected one of {sorted(VALID_ANCHOR_PRESETS)}."
            )
        self.anchor_preset = cleaned

    def set_transform(
        self,
        *,
        r_angstrom: float | None = None,
        dx: float | None = None,
        dy: float | None = None,
        dz: float | None = None,
        rx_deg: float | None = None,
        ry_deg: float | None = None,
        rz_deg: float | None = None,
    ) -> None:
        """Update Partner B 6-DOF placement parameters (distance, translation, Euler orientation)."""
        if r_angstrom is not None:
            r_val = float(r_angstrom)
            if not math.isfinite(r_val) or r_val < 0.0:
                raise ComplexEditorError(f"r_angstrom must be finite and >= 0, got {r_angstrom!r}.")
            self.r_angstrom = r_val
        cur_dx, cur_dy, cur_dz = self.translation_angstrom
        new_t = (
            cur_dx if dx is None else float(dx),
            cur_dy if dy is None else float(dy),
            cur_dz if dz is None else float(dz),
        )
        if not all(math.isfinite(v) for v in new_t):
            raise ComplexEditorError("Translation components (dx, dy, dz) must be finite.")
        self.translation_angstrom = new_t

        cur_rx, cur_ry, cur_rz = self.rotation_deg
        new_r = (
            cur_rx if rx_deg is None else float(rx_deg),
            cur_ry if ry_deg is None else float(ry_deg),
            cur_rz if rz_deg is None else float(rz_deg),
        )
        if not all(math.isfinite(v) for v in new_r):
            raise ComplexEditorError("Rotation angles (rx_deg, ry_deg, rz_deg) must be finite.")
        self.rotation_deg = new_r

    def apply_dihedral(self, atom_i: int, atom_j: int, delta_deg: float) -> np.ndarray:
        """Apply an acyclic dihedral torsion around ``(atom_i, atom_j)`` to Monomer A."""
        rotated = rotate_dihedral(
            self.monomer_a_elements,
            self.monomer_a_base_coords,
            int(atom_i),
            int(atom_j),
            float(delta_deg),
        )
        self.monomer_a_coords = rotated
        self.dihedral_bond = (int(atom_i), int(atom_j))
        self.dihedral_delta_deg = float(delta_deg)
        return self.monomer_a_coords.copy()

    def reset_pose(self) -> None:
        """Reset 6-DOF partner transform and Monomer A dihedral to defaults."""
        self.monomer_a_coords = self.monomer_a_base_coords.copy()
        self.dihedral_delta_deg = 0.0
        self.translation_angstrom = (0.0, 0.0, 0.0)
        self.rotation_deg = (0.0, 0.0, 0.0)
        if self.partner_name in PARTNER_GEOMETRIES:
            self.r_angstrom = float(PARTNER_GEOMETRIES[self.partner_name]["default_distance_angstrom"])
        elif self.partner_name == "CUSTOM" and self.custom_partner is not None:
            self.r_angstrom = float(self.custom_partner["default_distance_angstrom"])
        else:
            self.r_angstrom = 2.00

    def _substitutable_formyl_h_index(self) -> int | None:
        """Return the formyl H atom index only if present and not already deuterated (2H/D)."""
        formyl_h = detect_formyl_hydrogen_index(self.monomer_a_elements, self.monomer_a_coords)
        if formyl_h is None:
            return None
        if int(self.monomer_a_base_isotopes[formyl_h]) == 2:
            return None
        return formyl_h

    def available_isotopologue_options(self) -> list[tuple[str, str]]:
        """Return only monomer isotopologue modes chemically applicable to Monomer A."""
        options: list[tuple[str, str]] = [("Natural (d0)", "none")]
        if self._substitutable_formyl_h_index() is not None:
            options.append(("Formyl-d1 (DCOOR)", "formyl_d1"))
        return options

    def set_isotopologue_mode(self, mode: str) -> None:
        """Toggle Monomer A isotopologue mode (``none``/``parent`` or ``formyl_d1``), failing closed if inapplicable."""
        cleaned = str(mode if mode is not None else "none").strip().lower()
        if cleaned in {"none", "parent", ""}:
            self.isotopologue_mode = "none"
            return
        if cleaned == "formyl_d1":
            formyl_h = detect_formyl_hydrogen_index(self.monomer_a_elements, self.monomer_a_coords)
            if formyl_h is None:
                raise ComplexEditorError(
                    "Isotopologue mode 'formyl_d1' is inapplicable to the loaded monomer: "
                    "no formyl hydrogen (O=C(H)-O) site was detected."
                )
            if int(self.monomer_a_base_isotopes[formyl_h]) == 2:
                raise ComplexEditorError(
                    "Isotopologue mode 'formyl_d1' is inapplicable: "
                    "the formyl hydrogen already carries mass number 2 (2H/D), so zero atoms would be substituted."
                )
            self.isotopologue_mode = "formyl_d1"
            return
        raise ComplexEditorError(
            f"Unsupported isotopologue mode {mode!r}; expected 'none' ('parent') or 'formyl_d1'."
        )

    def _effective_monomer_a_isotopes(self) -> tuple[list[int], str, tuple[int, ...]]:
        """Resolve Monomer A isotopes, canonical isotopologue mode, and matched site indices fail-closed."""
        raw_mode = str(self.isotopologue_mode if self.isotopologue_mode is not None else "none").strip().lower()
        if raw_mode in {"none", "parent", ""}:
            return list(self.monomer_a_base_isotopes), "none", ()
        if raw_mode == "formyl_d1":
            formyl_h = detect_formyl_hydrogen_index(self.monomer_a_elements, self.monomer_a_coords)
            if formyl_h is None:
                raise ComplexEditorError(
                    "Isotopologue mode 'formyl_d1' cannot be applied: "
                    "zero formyl hydrogen (O=C(H)-O) sites exist in Monomer A."
                )
            if int(self.monomer_a_base_isotopes[formyl_h]) == 2:
                raise ComplexEditorError(
                    "Isotopologue mode 'formyl_d1' cannot be applied: "
                    "the formyl hydrogen already carries mass number 2 (2H/D), so zero atoms changed."
                )
            isos = list(self.monomer_a_base_isotopes)
            if self.monomer_a_elements[formyl_h] != "H":
                raise ComplexEditorError(
                    "Isotopologue mode 'formyl_d1' failed: matched formyl site is not hydrogen."
                )
            isos[formyl_h] = 2
            return isos, "formyl_d1", (formyl_h,)
        raise ComplexEditorError(
            f"Unsupported isotopologue mode {self.isotopologue_mode!r}; expected 'none' ('parent') or 'formyl_d1'."
        )

    def _active_partner_spec(self) -> dict[str, Any] | None:
        cleaned = str(self.partner_name if self.partner_name is not None else "NONE").strip().upper()
        if cleaned in {"NONE", ""}:
            return None
        if cleaned == "CUSTOM":
            if self.custom_partner is None:
                raise ComplexEditorError(
                    "Partner 'CUSTOM' is selected but no custom partner geometry is loaded."
                )
            return self.custom_partner
        if cleaned not in PARTNER_GEOMETRIES:
            raise ComplexEditorError(
                f"Unsupported partner {self.partner_name!r}; expected NONE, H2O, D2O, CO2, or CUSTOM."
            )
        return PARTNER_GEOMETRIES[cleaned]

    def _place_partner_coords(
        self,
        partner_spec: dict[str, Any],
        anchor_point: np.ndarray,
        approach_dir: np.ndarray,
    ) -> np.ndarray:
        base_b = np.asarray(partner_spec["coordinates_angstrom"], dtype=np.float64)
        contact_idx = int(partner_spec["contact_atom_index"])
        local_axis = np.asarray(partner_spec["approach_axis_local"], dtype=np.float64)

        shifted = base_b - base_b[contact_idx]
        align_rot = rotation_matrix_align_vectors(local_axis, -approach_dir)
        aligned = shifted @ align_rot.T

        # Choose deterministic azimuthal orientation around approach_dir maximizing clearance
        best_coords = aligned + (anchor_point + self.r_angstrom * approach_dir)
        best_min_dist = check_interfragment_clash(self.monomer_a_coords, best_coords)["min_distance_angstrom"]
        for az_deg in (45.0, 90.0, 135.0, 180.0, 225.0, 270.0, 315.0):
            az_rot = rodrigues_rotation_matrix(approach_dir, az_deg)
            cand = (aligned @ az_rot.T) + (anchor_point + self.r_angstrom * approach_dir)
            cand_dist = check_interfragment_clash(self.monomer_a_coords, cand)["min_distance_angstrom"]
            if cand_dist > best_min_dist + 1e-6:
                best_min_dist = cand_dist
                best_coords = cand

        # Apply user 3D Euler/Rodrigues orientation around Partner B centroid
        rx, ry, rz = self.rotation_deg
        if abs(rx) > 1e-12 or abs(ry) > 1e-12 or abs(rz) > 1e-12:
            user_rot = euler_rotation_matrix(rx, ry, rz)
            center_b = np.mean(best_coords, axis=0)
            best_coords = ((best_coords - center_b) @ user_rot.T) + center_b

        # Apply user 3D translation (dx, dy, dz)
        shift_vec = np.asarray(self.translation_angstrom, dtype=np.float64)
        return best_coords + shift_vec

    def assemble(self, *, min_dist_angstrom: float = HARD_MIN_CLASH_ANGSTROM) -> dict[str, Any]:
        """Assemble current Monomer A (leading atoms) + optional Partner B geometry and metadata."""
        threshold = _validate_clash_threshold(min_dist_angstrom)
        anchors = detect_chemical_anchors(self.monomer_a_elements, self.monomer_a_coords)
        if self.anchor_preset not in anchors:
            raise ComplexEditorError(
                f"Unknown anchor preset {self.anchor_preset!r}; expected one of {sorted(VALID_ANCHOR_PRESETS)}."
            )
        anchor = anchors[self.anchor_preset]
        mon_a_isos, effective_iso_mode, substituted_indices = self._effective_monomer_a_isotopes()
        partner_spec = self._active_partner_spec()

        if partner_spec is None:
            elements = list(self.monomer_a_elements)
            coords = self.monomer_a_coords.copy()
            isos = list(mon_a_isos)
            partner_id: str | None = None
            mon_b_atoms = 0
            clash = check_interfragment_clash(
                self.monomer_a_coords,
                np.empty((0, 3), dtype=np.float64),
                min_dist_angstrom=threshold,
            )
            hbond_pairs: list[tuple[int, int]] = []
        else:
            coords_b = self._place_partner_coords(partner_spec, anchor["point"], anchor["direction"])
            elements_b = list(partner_spec["elements"])
            isos_b = [int(x) for x in partner_spec["isotope_numbers"]]
            elements = list(self.monomer_a_elements) + elements_b
            coords = np.vstack([self.monomer_a_coords, coords_b])
            isos = list(mon_a_isos) + isos_b
            partner_id = str(partner_spec["partner_id"])
            mon_b_atoms = len(elements_b)
            clash = check_interfragment_clash(
                self.monomer_a_coords,
                coords_b,
                min_dist_angstrom=threshold,
            )
            contact_global = self.monomer_a_atoms + int(partner_spec["contact_atom_index"])
            anchor_idx = int(anchor["atom_indices"][0])
            hbond_pairs = [(anchor_idx, contact_global)]

        masses_amu = resolve_atom_masses_amu(elements, isos)
        masses_sha = compute_masses_sha256(masses_amu)
        deuterium_count = sum(1 for sym, iso in zip(elements, isos, strict=True) if sym == "H" and iso == 2)
        explicit_isotope_count = sum(1 for iso in isos if int(iso) > 0)
        has_explicit_isotopes = explicit_isotope_count > 0
        if effective_iso_mode != "none":
            if not substituted_indices or not has_explicit_isotopes:
                raise ComplexEditorError(
                    f"Isotopologue mode {effective_iso_mode!r} produced zero substituted atoms."
                )
            if effective_iso_mode == "formyl_d1" and deuterium_count < 1:
                raise ComplexEditorError(
                    "Isotopologue mode 'formyl_d1' produced zero deuterium atoms."
                )
        if partner_id == "D2O" and deuterium_count < 2:
            raise ComplexEditorError(
                "Partner 'D2O' requires at least two deuterium atoms in the assembled complex."
            )
        nuclide_labels = [
            f"{int(iso)}{sym}" if int(iso) > 0 else sym
            for sym, iso in zip(elements, isos, strict=True)
        ]
        hill_formula = compute_hill_formula(elements)
        isotopic_hill_formula = compute_isotopic_hill_formula(elements, isos)
        iso_mode_tag = f" isotopologue={effective_iso_mode}" if effective_iso_mode != "none" else ""
        iso_tag = f" explicit_isotopes={explicit_isotope_count}" if has_explicit_isotopes else ""

        # Verify clash guard on BOTH full-precision and exact serialized 8-decimal XYZ coordinates
        if partner_id is not None:
            probe_xyz = format_xyz_text(elements, coords, "")
            _, serialized_coords, _, _ = parse_xyz_text(probe_xyz)
            serialized_clash = check_interfragment_clash(
                serialized_coords[: self.monomer_a_atoms],
                serialized_coords[self.monomer_a_atoms :],
                min_dist_angstrom=threshold,
            )
            if serialized_clash["has_clash"] and (
                not clash["has_clash"]
                or serialized_clash["min_distance_angstrom"] < clash["min_distance_angstrom"]
            ):
                clash = serialized_clash

        anchor_tag = self.anchor_preset if anchor["found"] else f"{self.anchor_preset}_fallback"
        if partner_id is None:
            comment = (
                f"{hill_formula} monomer_a_atoms={self.monomer_a_atoms} "
                f"isotopic_formula={isotopic_hill_formula}{iso_mode_tag}{iso_tag}"
            )
        else:
            comment = (
                f"{hill_formula} 1:1 NCI dimer partner_id={partner_id} "
                f"monomer_a_atoms={self.monomer_a_atoms} anchor={anchor_tag} "
                f"min_cross_dist_A={clash['min_distance_angstrom']:.3f}{iso_mode_tag}{iso_tag}"
            )
        xyz_text = format_xyz_text(elements, coords, comment)
        draft_atom_labels = [
            "D" if (sym == "H" and int(iso) == 2) else (f"{int(iso)}{sym}" if int(iso) > 0 else sym)
            for sym, iso in zip(elements, isos, strict=True)
        ]
        draft_xyz_text = format_xyz_text(draft_atom_labels, coords, comment)

        return {
            "elements": elements,
            "coordinates_angstrom": coords,
            "monomer_a_atoms": self.monomer_a_atoms,
            "monomer_b_atoms": mon_b_atoms,
            "total_atoms": len(elements),
            "partner_id": partner_id,
            "anchor_preset": self.anchor_preset,
            "anchor_found": bool(anchor["found"]),
            "anchor_info": anchor,
            "hbond_pairs": hbond_pairs,
            "clash": clash,
            "isotopologue_mode": effective_iso_mode,
            "substituted_atom_indices": substituted_indices,
            "isotope_numbers": isos,
            "nuclide_labels": nuclide_labels,
            "explicit_isotope_count": explicit_isotope_count,
            "has_explicit_isotopes": has_explicit_isotopes,
            "masses_amu": masses_amu,
            "masses_amu_sha256": masses_sha,
            "deuterium_count": deuterium_count,
            "hill_formula": hill_formula,
            "isotopic_hill_formula": isotopic_hill_formula,
            "xyz_text": xyz_text,
            "draft_xyz_text": draft_xyz_text,
        }

    def render_svg_2d(
        self,
        *,
        width: int = 420,
        height: int = 280,
        use_rdkit: bool = True,
    ) -> str:
        """Render the current monomer or 1:1 complex as a zero-CDN 2D SVG."""
        assembled = self.assemble()
        split = assembled["monomer_a_atoms"] if assembled["monomer_b_atoms"] > 0 else None
        title = (
            f"{self.monomer_a_label} + {assembled['partner_id']} ({assembled['isotopic_hill_formula']})"
            if assembled["partner_id"]
            else f"{self.monomer_a_label} ({assembled['isotopic_hill_formula']})"
        )
        return render_structure_svg_2d(
            assembled["xyz_text"],
            smiles=self.monomer_a_smiles if split is None else None,
            title=title,
            fragment_split_index=split,
            hbond_pairs=assembled["hbond_pairs"] or None,
            isotope_numbers=assembled["isotope_numbers"],
            width=width,
            height=height,
            use_rdkit=use_rdkit,
        )

    def render_viewer_3d_html(
        self,
        *,
        base_url: str | None = None,
        viewer_height_px: int = 280,
    ) -> str:
        """Render the current monomer or 1:1 complex with pinned local SRI ``3Dmol-2.5.5-min.js``."""
        assembled = self.assemble()
        split = assembled["monomer_a_atoms"] if assembled["monomer_b_atoms"] > 0 else None
        return molecule_viewer_html(
            assembled["xyz_text"],
            base_url=base_url,
            fragment_split_index=split,
            hbond_pairs=assembled["hbond_pairs"] or None,
            viewer_height_px=viewer_height_px,
        )


def export_complex_xyz_and_masses(
    state: ComplexEditorState,
    out_xyz_path: Path | str,
    *,
    masses_json_path: Path | str | None = None,
    min_dist_angstrom: float = HARD_MIN_CLASH_ANGSTROM,
    write_masses_always: bool = False,
) -> dict[str, Any]:
    """Export pure-LF ``.xyz`` (Monomer A first) and optional AME2020 ``masses_json``.

    Enforces the inviolable ``>= 1.2 Å`` inter-fragment steric clash guard fail-closed
    (raises ``ComplexEditorError`` / ``ValueError`` if ``min_dist_angstrom < 1.2`` and
    ``StericClashError`` without writing any file if a clash is present) and emits
    ``masses_json`` whenever ANY atom carries an explicit isotope mass number
    (e.g., ``13C``, ``18O``, ``15N``, ``D``/``2H``).
    """
    if not isinstance(state, ComplexEditorState):
        raise ComplexEditorError("state must be a ComplexEditorState instance.")
    threshold = _validate_clash_threshold(min_dist_angstrom)
    assembled = state.assemble(min_dist_angstrom=threshold)
    clash = assembled["clash"]
    if assembled["monomer_b_atoms"] > 0:
        _, serialized_coords, _, _ = parse_xyz_text(assembled["xyz_text"])
        mon_a_n = int(assembled["monomer_a_atoms"])
        serialized_clash = check_interfragment_clash(
            serialized_coords[:mon_a_n],
            serialized_coords[mon_a_n:],
            min_dist_angstrom=threshold,
        )
        if serialized_clash["has_clash"]:
            clash = serialized_clash
    if clash["has_clash"]:
        pair = clash["offending_pair"]
        raise StericClashError(
            f"Inter-fragment steric clash blocks export: minimum distance "
            f"{clash['min_distance_angstrom']:.8f} \u00c5 < {clash['threshold_angstrom']:.2f} \u00c5 "
            f"(Monomer A atom {pair[0]} vs Partner B atom {pair[1]}). Increase separation before exporting."
        )

    xyz_path = Path(out_xyz_path)
    if xyz_path.is_symlink():
        raise ComplexEditorError(f"Refusing to overwrite symlinked XYZ path: {xyz_path}")
    if xyz_path.is_dir():
        raise ComplexEditorError(f"XYZ destination must be a file, not a directory: {xyz_path}")

    written_masses_path: str | None = None
    has_explicit_isotopes = bool(assembled["has_explicit_isotopes"])
    should_write_masses = (
        masses_json_path is not None
        or write_masses_always
        or int(assembled["deuterium_count"]) > 0
        or has_explicit_isotopes
    )
    default_masses = xyz_path.with_name(f"{xyz_path.stem}_isotopes.json")
    target_masses = Path(masses_json_path) if masses_json_path is not None else default_masses
    if default_masses.is_symlink():
        raise ComplexEditorError(f"Refusing to touch symlinked masses JSON path: {default_masses}")
    if default_masses.is_dir():
        raise ComplexEditorError(f"Masses JSON path must be a file, not a directory: {default_masses}")
    if target_masses.is_symlink():
        raise ComplexEditorError(f"Refusing to touch symlinked masses JSON path: {target_masses}")
    if target_masses.is_dir():
        raise ComplexEditorError(f"Masses JSON path must be a file, not a directory: {target_masses}")
    if os.path.normcase(str(target_masses.resolve())) == os.path.normcase(str(xyz_path.resolve())):
        raise ComplexEditorError("xyz_path and masses_json_path must resolve to distinct files.")

    xyz_path.parent.mkdir(parents=True, exist_ok=True)

    xyz_bytes = assembled["xyz_text"].encode("utf-8")
    xyz_sha256 = hashlib.sha256(xyz_bytes).hexdigest()

    tmp_xyz = xyz_path.with_name(f".{xyz_path.name}.{uuid.uuid4().hex}.tmp")
    tmp_masses: Path | None = None
    try:
        with tmp_xyz.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(assembled["xyz_text"])

        if xyz_path.exists() and not (xyz_path.stat().st_mode & stat.S_IWRITE):
            raise PermissionError(f"Refusing to overwrite read-only XYZ path: {xyz_path}")

        if should_write_masses:
            target_masses.parent.mkdir(parents=True, exist_ok=True)
            if target_masses.exists() and not (target_masses.stat().st_mode & stat.S_IWRITE):
                raise PermissionError(f"Refusing to overwrite read-only masses JSON path: {target_masses}")
            masses_payload = {
                "schema": "cochem.isotope-masses/1",
                "xyz_file": xyz_path.name,
                "partner_id": assembled["partner_id"],
                "monomer_a_atoms": assembled["monomer_a_atoms"],
                "isotopologue_mode": assembled["isotopologue_mode"],
                "substituted_atom_indices": list(assembled["substituted_atom_indices"]),
                "hill_formula": assembled["hill_formula"],
                "isotopic_hill_formula": assembled["isotopic_hill_formula"],
                "deuterium_count": assembled["deuterium_count"],
                "explicit_isotope_count": assembled["explicit_isotope_count"],
                "symbols": assembled["elements"],
                "nuclide_labels": assembled["nuclide_labels"],
                "isotope_numbers": assembled["isotope_numbers"],
                "masses_amu": assembled["masses_amu"],
                "masses_amu_sha256": assembled["masses_amu_sha256"],
            }
            masses_text = json.dumps(masses_payload, indent=2) + "\n"
            tmp_masses = target_masses.with_name(f".{target_masses.name}.{uuid.uuid4().hex}.tmp")
            with tmp_masses.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write(masses_text)

            prior_xyz_bytes = xyz_path.read_bytes() if xyz_path.is_file() else None
            os.replace(tmp_xyz, xyz_path)
            try:
                os.replace(tmp_masses, target_masses)
            except Exception:
                try:
                    if prior_xyz_bytes is not None:
                        xyz_path.write_bytes(prior_xyz_bytes)
                    else:
                        xyz_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            written_masses_path = str(target_masses.resolve())
        else:
            if default_masses.exists():
                if not (default_masses.stat().st_mode & stat.S_IWRITE):
                    raise PermissionError(f"Refusing to remove read-only stale sidecar: {default_masses}")
                prior_sidecar_bytes = default_masses.read_bytes()
                default_masses.unlink()
                try:
                    os.replace(tmp_xyz, xyz_path)
                except Exception:
                    try:
                        default_masses.write_bytes(prior_sidecar_bytes)
                    except OSError:
                        pass
                    raise
            else:
                os.replace(tmp_xyz, xyz_path)
    finally:
        tmp_xyz.unlink(missing_ok=True)
        if tmp_masses is not None:
            tmp_masses.unlink(missing_ok=True)

    return {
        "xyz_path": str(xyz_path.resolve()),
        "xyz_sha256": xyz_sha256,
        "masses_json_path": written_masses_path,
        "masses_amu": assembled["masses_amu"],
        "masses_amu_sha256": assembled["masses_amu_sha256"],
        "monomer_a_atoms": assembled["monomer_a_atoms"],
        "monomer_b_atoms": assembled["monomer_b_atoms"],
        "total_atoms": assembled["total_atoms"],
        "partner_id": assembled["partner_id"],
        "anchor_preset": assembled["anchor_preset"],
        "anchor_found": assembled["anchor_found"],
        "isotopologue_mode": assembled["isotopologue_mode"],
        "substituted_atom_indices": assembled["substituted_atom_indices"],
        "hill_formula": assembled["hill_formula"],
        "isotopic_hill_formula": assembled["isotopic_hill_formula"],
        "deuterium_count": assembled["deuterium_count"],
        "explicit_isotope_count": assembled["explicit_isotope_count"],
        "has_explicit_isotopes": has_explicit_isotopes,
        "nuclide_labels": assembled["nuclide_labels"],
        "clash": clash,
        "xyz_text": assembled["xyz_text"],
        "draft_xyz_text": assembled["draft_xyz_text"],
    }


# ---------------------------------------------------------------------------
# Interactive Voilà / ipywidgets Complex Viewer & Editor Panel
# ---------------------------------------------------------------------------

import ipywidgets as widgets  # noqa: E402


class MolecularComplexEditorWidget(widgets.VBox):
    """Interactive 2D SVG + pinned 3Dmol 1:1 molecular complex builder/editor widget."""

    def __init__(
        self,
        *,
        initial_xyz: str | None = None,
        smiles: str | None = None,
        label: str = "Monomer A",
        export_dir: Path | None = None,
        on_send_to_calculation: Callable[[dict[str, Any]], None] | None = None,
        base_url: str | None = None,
    ) -> None:
        self._updating: bool = False
        self._export_dir: Path | None = Path(export_dir) if export_dir is not None else None
        self._on_send_to_calculation = on_send_to_calculation
        self._base_url = base_url
        self.state: ComplexEditorState | None = None
        self.last_assembled: dict[str, Any] | None = None
        self.last_3d_html: str = ""
        self.last_export_receipt: dict[str, Any] | None = None

        self.header_html = widgets.HTML(
            "<h4>Interactive 2D / 3D 1:1 Molecular Complex Viewer &amp; Editor</h4>"
            "<p style='margin:2px 0;color:#475569;'>Build clash-free 1:1 non-covalent complexes "
            "(+H<sub>2</sub>O, +D<sub>2</sub>O, +CO<sub>2</sub>) preserving Monomer A as leading atoms "
            "<code>[0 .. monomer_a_atoms-1]</code> for Workflows 04&ndash;07.</p>"
        )
        self.partner_selector = widgets.Dropdown(
            options=list(PARTNER_OPTIONS),
            value="NONE",
            description="Partner:",
            style={"description_width": "initial"},
            layout=widgets.Layout(width="240px"),
        )
        self.anchor_selector = widgets.Dropdown(
            options=list(ANCHOR_PRESETS),
            value="carbonyl_O",
            description="Anchor preset:",
            style={"description_width": "initial"},
            layout=widgets.Layout(width="320px"),
        )
        self.isotopologue_selector = widgets.Dropdown(
            options=[("Natural (d0)", "none")],
            value="none",
            description="Isotopologue:",
            style={"description_width": "initial"},
            layout=widgets.Layout(width="260px"),
        )

        self.r_slider = widgets.FloatSlider(
            value=2.0,
            min=0.8,
            max=6.0,
            step=0.05,
            description="Distance r (\u00c5):",
            readout_format=".2f",
            style={"description_width": "initial"},
            layout=widgets.Layout(width="98%"),
        )
        self.dx_slider = widgets.FloatSlider(
            value=0.0, min=-5.0, max=5.0, step=0.1, description="Translate dx (\u00c5):",
            readout_format=".2f", style={"description_width": "initial"}, layout=widgets.Layout(width="98%"),
        )
        self.dy_slider = widgets.FloatSlider(
            value=0.0, min=-5.0, max=5.0, step=0.1, description="Translate dy (\u00c5):",
            readout_format=".2f", style={"description_width": "initial"}, layout=widgets.Layout(width="98%"),
        )
        self.dz_slider = widgets.FloatSlider(
            value=0.0, min=-5.0, max=5.0, step=0.1, description="Translate dz (\u00c5):",
            readout_format=".2f", style={"description_width": "initial"}, layout=widgets.Layout(width="98%"),
        )
        self.rx_slider = widgets.FloatSlider(
            value=0.0, min=-180.0, max=180.0, step=5.0, description="Rotate rx (\u00b0):",
            readout_format=".0f", style={"description_width": "initial"}, layout=widgets.Layout(width="98%"),
        )
        self.ry_slider = widgets.FloatSlider(
            value=0.0, min=-180.0, max=180.0, step=5.0, description="Rotate ry (\u00b0):",
            readout_format=".0f", style={"description_width": "initial"}, layout=widgets.Layout(width="98%"),
        )
        self.rz_slider = widgets.FloatSlider(
            value=0.0, min=-180.0, max=180.0, step=5.0, description="Rotate rz (\u00b0):",
            readout_format=".0f", style={"description_width": "initial"}, layout=widgets.Layout(width="98%"),
        )
        self.dihedral_bond_selector = widgets.Dropdown(
            options=[("No acyclic rotatable bonds detected", None)],
            value=None,
            description="Dihedral bond:",
            style={"description_width": "initial"},
            layout=widgets.Layout(width="98%"),
        )
        self.dihedral_slider = widgets.FloatSlider(
            value=0.0, min=-180.0, max=180.0, step=5.0, description="Dihedral \u0394\u03c6 (\u00b0):",
            readout_format=".0f", style={"description_width": "initial"}, layout=widgets.Layout(width="98%"),
        )

        self.btn_reset_pose = widgets.Button(
            description="Reset Pose",
            disabled=True,
            layout=widgets.Layout(width="auto"),
        )
        self.btn_export_and_send = widgets.Button(
            description="Export Complex .xyz & Send to Calculation",
            button_style="success",
            disabled=True,
            layout=widgets.Layout(width="auto"),
        )

        self.clash_banner = widgets.HTML(
            "<p role='status'>Load a monomer geometry to inspect 2D/3D structure and dock a partner.</p>"
        )
        self.svg_2d_preview = widgets.HTML(
            "<p style='color:#64748b;'>2D SVG preview will appear here.</p>",
            layout=widgets.Layout(width="100%", overflow="auto"),
        )
        self.viewer_3d_output = widgets.Output(
            layout=widgets.Layout(
                width="100%",
                max_width="100%",
                height="320px",
                overflow="hidden",
                border="1px solid #cbd5e1",
            )
        )
        self.export_status = widgets.HTML("")

        self.partner_selector.observe(self._on_partner_changed, names="value")
        self.anchor_selector.observe(self._on_control_changed, names="value")
        self.isotopologue_selector.observe(self._on_control_changed, names="value")
        for slider in (
            self.r_slider,
            self.dx_slider,
            self.dy_slider,
            self.dz_slider,
            self.rx_slider,
            self.ry_slider,
            self.rz_slider,
        ):
            slider.observe(self._on_control_changed, names="value")
        self.dihedral_bond_selector.observe(self._on_dihedral_changed, names="value")
        self.dihedral_slider.observe(self._on_dihedral_changed, names="value")
        self.btn_reset_pose.on_click(self._on_reset_clicked)
        self.btn_export_and_send.on_click(self._on_export_clicked)

        controls_col = widgets.VBox(
            [
                widgets.HBox(
                    [self.partner_selector, self.anchor_selector, self.isotopologue_selector],
                    layout=widgets.Layout(flex_flow="row wrap", grid_gap="8px"),
                ),
                self.r_slider,
                self.dx_slider,
                self.dy_slider,
                self.dz_slider,
                self.rx_slider,
                self.ry_slider,
                self.rz_slider,
                self.dihedral_bond_selector,
                self.dihedral_slider,
                widgets.HBox([self.btn_reset_pose, self.btn_export_and_send], layout=widgets.Layout(grid_gap="8px")),
                self.clash_banner,
                self.export_status,
            ],
            layout=widgets.Layout(width="48%", min_width="280px"),
        )
        previews_col = widgets.VBox(
            [
                widgets.HTML("<b>2D Molecular Structure (Zero-CDN SVG)</b>"),
                self.svg_2d_preview,
                widgets.HTML("<b>Interactive 3D Complex Preview (Pinned 3Dmol 2.5.5)</b>"),
                self.viewer_3d_output,
            ],
            layout=widgets.Layout(width="50%", min_width="280px", padding="0 0 0 12px"),
        )
        super().__init__(
            [
                self.header_html,
                widgets.HBox([controls_col, previews_col], layout=widgets.Layout(width="100%", flex_flow="row wrap")),
            ],
            layout=widgets.Layout(border="1px solid #cbd5e1", padding="12px", margin="8px 0", width="100%"),
        )

        if initial_xyz is not None:
            self.load_monomer(initial_xyz, smiles=smiles, label=label)

    def clear_monomer(self, notice: str = "") -> None:
        """Clear loaded monomer state, 2D/3D previews, and export receipt, disabling export controls."""
        self._updating = True
        try:
            self.state = None
            self.last_assembled = None
            self.last_3d_html = ""
            self.last_export_receipt = None
            self.partner_selector.value = "NONE"
            self.anchor_selector.value = "carbonyl_O"
            self.isotopologue_selector.options = [("Natural (d0)", "none")]
            self.isotopologue_selector.value = "none"
            self.r_slider.value = 2.0
            self.dx_slider.value = 0.0
            self.dy_slider.value = 0.0
            self.dz_slider.value = 0.0
            self.rx_slider.value = 0.0
            self.ry_slider.value = 0.0
            self.rz_slider.value = 0.0
            self.dihedral_bond_selector.options = [("No acyclic rotatable bonds detected", None)]
            self.dihedral_bond_selector.value = None
            self.dihedral_slider.value = 0.0
            self.dihedral_slider.disabled = True
            self.btn_reset_pose.disabled = True
            self.btn_export_and_send.disabled = True
            self.viewer_3d_output.clear_output(wait=False)
            self.viewer_3d_output.outputs = ()
            self.svg_2d_preview.value = "<p style='color:#64748b;'>No monomer geometry loaded.</p>"
            cleaned_notice = str(notice or "").strip()
            if cleaned_notice:
                self.clash_banner.value = (
                    "<div role='alert' style='padding:8px;border:1px solid #d97706;background:#fffbeb;"
                    "color:#92400e;border-radius:6px;'>"
                    f"<b>No monomer loaded:</b> {html.escape(cleaned_notice)}</div>"
                )
            else:
                self.clash_banner.value = (
                    "<p role='status'>Load a monomer geometry to inspect 2D/3D structure and dock a partner.</p>"
                )
            self.export_status.value = ""
        finally:
            self._updating = False

    def load_monomer(
        self,
        xyz_text: str,
        *,
        smiles: str | None = None,
        label: str = "Monomer A",
        isotope_numbers: Sequence[int] | None = None,
    ) -> dict[str, Any]:
        """Load Monomer A into the editor, populate valid isotopologues/rotatable bonds, and refresh 2D/3D previews."""
        self._updating = True
        try:
            self.state = ComplexEditorState.from_xyz(
                xyz_text,
                smiles=smiles,
                label=label,
                isotope_numbers=isotope_numbers,
            )
            self.last_assembled = None
            self.last_export_receipt = None
            self.partner_selector.value = "NONE"
            self.anchor_selector.value = "carbonyl_O"
            self.isotopologue_selector.options = self.state.available_isotopologue_options()
            self.isotopologue_selector.value = "none"
            self.r_slider.value = 2.0
            self.dx_slider.value = 0.0
            self.dy_slider.value = 0.0
            self.dz_slider.value = 0.0
            self.rx_slider.value = 0.0
            self.ry_slider.value = 0.0
            self.rz_slider.value = 0.0
            self.dihedral_slider.value = 0.0
            self.btn_reset_pose.disabled = False

            rot_bonds = find_rotatable_bonds(self.state.monomer_a_elements, self.state.monomer_a_coords)
            if rot_bonds:
                self.dihedral_bond_selector.options = [
                    (f"{bond_label} (atoms {i + 1}-{j + 1})", (i, j)) for i, j, bond_label in rot_bonds
                ]
                self.dihedral_bond_selector.value = (rot_bonds[0][0], rot_bonds[0][1])
                self.dihedral_slider.disabled = False
            else:
                self.dihedral_bond_selector.options = [("No acyclic rotatable bonds (rigid ring)", None)]
                self.dihedral_bond_selector.value = None
                self.dihedral_slider.disabled = True
            self.export_status.value = ""
        finally:
            self._updating = False
        return self.refresh_views()

    def _sync_state_from_widgets(self) -> None:
        if self.state is None:
            return
        self.state.set_partner(str(self.partner_selector.value or "NONE"), reset_distance=False)
        self.state.set_anchor_preset(str(self.anchor_selector.value or "carbonyl_O"))
        self.state.set_isotopologue_mode(str(self.isotopologue_selector.value or "none"))
        self.state.set_transform(
            r_angstrom=float(self.r_slider.value),
            dx=float(self.dx_slider.value),
            dy=float(self.dy_slider.value),
            dz=float(self.dz_slider.value),
            rx_deg=float(self.rx_slider.value),
            ry_deg=float(self.ry_slider.value),
            rz_deg=float(self.rz_slider.value),
        )
        bond = self.dihedral_bond_selector.value
        if isinstance(bond, tuple) and len(bond) == 2 and abs(float(self.dihedral_slider.value)) > 1e-12:
            self.state.apply_dihedral(int(bond[0]), int(bond[1]), float(self.dihedral_slider.value))
        else:
            self.state.monomer_a_coords = self.state.monomer_a_base_coords.copy()
            self.state.dihedral_delta_deg = 0.0

    def _on_partner_changed(self, change: Any = None) -> None:
        if self._updating or self.state is None:
            return
        partner = str(self.partner_selector.value or "NONE").upper()
        self._updating = True
        try:
            if partner in PARTNER_GEOMETRIES:
                self.r_slider.value = float(PARTNER_GEOMETRIES[partner]["default_distance_angstrom"])
        finally:
            self._updating = False
        self.refresh_views()

    def _on_control_changed(self, change: Any = None) -> None:
        if self._updating or self.state is None:
            return
        self.refresh_views()

    def _on_dihedral_changed(self, change: Any = None) -> None:
        if self._updating or self.state is None:
            return
        self.refresh_views()

    def _on_reset_clicked(self, _: Any = None) -> None:
        if self.state is None:
            return
        self._updating = True
        try:
            self.state.reset_pose()
            self.r_slider.value = float(self.state.r_angstrom)
            self.dx_slider.value = 0.0
            self.dy_slider.value = 0.0
            self.dz_slider.value = 0.0
            self.rx_slider.value = 0.0
            self.ry_slider.value = 0.0
            self.rz_slider.value = 0.0
            self.dihedral_slider.value = 0.0
        finally:
            self._updating = False
        self.refresh_views()

    def refresh_views(self) -> dict[str, Any]:
        """Re-assemble geometry, update clash status banner, 2D SVG, and pinned 3Dmol preview."""
        if self.state is None:
            self.last_assembled = None
            self.last_3d_html = ""
            self.viewer_3d_output.clear_output(wait=False)
            self.viewer_3d_output.outputs = ()
            self.btn_reset_pose.disabled = True
            self.btn_export_and_send.disabled = True
            return {}
        try:
            self._sync_state_from_widgets()
            assembled = self.state.assemble()
        except ComplexEditorError as exc:
            self.last_assembled = None
            self.last_3d_html = ""
            self.viewer_3d_output.clear_output(wait=False)
            self.viewer_3d_output.outputs = ()
            self.btn_export_and_send.disabled = True
            self.clash_banner.value = (
                "<div role='alert' style='padding:8px;border:1px solid #dc2626;background:#fef2f2;"
                "color:#991b1b;border-radius:6px;'>"
                f"<b>Invalid configuration blocked:</b> {html.escape(str(exc))}</div>"
            )
            return {}
        self.last_assembled = assembled
        clash = assembled["clash"]
        mon_a_n = assembled["monomer_a_atoms"]
        total_n = assembled["total_atoms"]
        partner_id = assembled["partner_id"]

        if clash["has_clash"]:
            pair = clash["offending_pair"]
            self.clash_banner.value = (
                "<div role='alert' style='padding:8px;border:1px solid #dc2626;background:#fef2f2;"
                "color:#991b1b;border-radius:6px;'>"
                f"<b>Steric Clash Blocked (&lt; {clash['threshold_angstrom']:.1f} \u00c5):</b> "
                f"Minimum inter-fragment distance is <b>{clash['min_distance_angstrom']:.3f} \u00c5</b> "
                f"(Monomer A atom {pair[0] + 1} vs Partner B atom {pair[1] + 1}). "
                "Increase distance or adjust translation/rotation before exporting.</div>"
            )
            self.btn_export_and_send.disabled = True
        elif partner_id is not None:
            self.clash_banner.value = (
                "<div role='status' style='padding:8px;border:1px solid #16a34a;background:#f0fdf4;"
                "color:#166534;border-radius:6px;'>"
                f"<b>Clash-Free 1:1 Complex Ready:</b> {html.escape(assembled['isotopic_hill_formula'])} "
                f"| <code>monomer_a_atoms={mon_a_n}</code> (total {total_n} atoms) "
                f"| min cross-distance <b>{clash['min_distance_angstrom']:.2f} \u00c5</b> "
                f"| anchor: {html.escape(assembled['anchor_info']['description'])}</div>"
            )
            self.btn_export_and_send.disabled = False
        else:
            self.clash_banner.value = (
                "<div role='status' style='padding:8px;border:1px solid #0284c7;background:#f0f9ff;"
                "color:#0c4a6e;border-radius:6px;'>"
                f"<b>Monomer Ready:</b> {html.escape(assembled['isotopic_hill_formula'])} "
                f"| <code>monomer_a_atoms={mon_a_n}</code>. "
                "Choose a partner (+H<sub>2</sub>O, +D<sub>2</sub>O, +CO<sub>2</sub>) to dock a 1:1 complex.</div>"
            )
            self.btn_export_and_send.disabled = False

        self.svg_2d_preview.value = self.state.render_svg_2d()
        rendered_3d = self.state.render_viewer_3d_html(base_url=self._base_url)
        self.last_3d_html = rendered_3d
        self.viewer_3d_output.clear_output(wait=True)
        with self.viewer_3d_output:
            try:
                from IPython.display import display

                display({"application/3dmoljs_load.v0": rendered_3d, "text/html": rendered_3d}, raw=True)
            except ImportError:
                pass
        return assembled

    def _resolve_default_export_dir(self) -> Path:
        if self._export_dir is not None:
            return self._export_dir
        try:
            from cochem_base.config_loader import get_artifact_dir

            return get_artifact_dir() / "ComplexExports"
        except Exception:
            return Path.home() / "CoChem_Artifacts" / "ComplexExports"

    def export_and_send(self, out_dir: Path | None = None) -> dict[str, Any] | None:
        """Export clash-free pure-LF ``.xyz`` + optional ``masses_json`` and invoke calculation callback."""
        if self.state is None:
            self.btn_export_and_send.disabled = True
            self.export_status.value = "<p role='alert'>No monomer geometry is loaded.</p>"
            return None
        target_dir = Path(out_dir) if out_dir is not None else self._resolve_default_export_dir()
        safe_stem = re.sub(r"[^A-Za-z0-9_-]+", "_", self.state.monomer_a_label).strip("_")[:48] or "monomer_a"
        try:
            self._sync_state_from_widgets()
            assembled = self.state.assemble()
            partner_id = assembled["partner_id"]
            if partner_id is not None:
                safe_partner = re.sub(r"[^A-Za-z0-9_-]+", "_", str(partner_id).lower()).strip("_") or "partner"
                partner_suffix = f"_{safe_partner}"
            else:
                partner_suffix = "_monomer"
            effective_iso_mode = assembled["isotopologue_mode"]
            iso_suffix = (
                f"_{effective_iso_mode}"
                if effective_iso_mode != "none" and assembled["substituted_atom_indices"]
                else ""
            )
            out_xyz = target_dir / f"{safe_stem}{partner_suffix}{iso_suffix}.xyz"
            receipt = export_complex_xyz_and_masses(self.state, out_xyz)
        except StericClashError as exc:
            self.btn_export_and_send.disabled = True
            self.export_status.value = f"<p role='alert'><b>Export blocked:</b> {html.escape(str(exc))}</p>"
            return None
        except ComplexEditorError as exc:
            self.btn_export_and_send.disabled = True
            self.export_status.value = f"<p role='alert'><b>Export blocked:</b> {html.escape(str(exc))}</p>"
            return None
        except Exception as exc:
            self.export_status.value = f"<p role='alert'><b>Export failed:</b> {html.escape(str(exc))}</p>"
            return None

        self.last_export_receipt = receipt
        masses_note = (
            f"<br/><b>Isotope masses JSON:</b> <code>{html.escape(Path(receipt['masses_json_path']).name)}</code> "
            f"(explicit isotopes: {receipt['explicit_isotope_count']}, D count: {receipt['deuterium_count']})"
            if receipt["masses_json_path"]
            else ""
        )
        self.export_status.value = (
            "<div role='status' style='padding:8px;border:1px solid #0f766e;background:#f0fdfa;"
            "color:#115e59;border-radius:6px;'>"
            f"<b>Exported &amp; sent to Calculation draft:</b> "
            f"<code>{html.escape(Path(receipt['xyz_path']).name)}</code> "
            f"(<code>monomer_a_atoms={receipt['monomer_a_atoms']}</code>, "
            f"total={receipt['total_atoms']}, SHA-256={receipt['xyz_sha256'][:12]}&hellip;)"
            f"{masses_note}</div>"
        )
        if self._on_send_to_calculation is not None:
            self._on_send_to_calculation(receipt)
        return receipt

    def _on_export_clicked(self, _: Any = None) -> None:
        self.export_and_send()


__all__ = [
    "ANCHOR_PRESETS",
    "COVALENT_RADII_ANGSTROM",
    "CPK_COLORS",
    "DEFAULT_CLASH_THRESHOLD_ANGSTROM",
    "HARD_MIN_CLASH_ANGSTROM",
    "ISOTOPOLOGUE_OPTIONS",
    "PARTNER_GEOMETRIES",
    "PARTNER_OPTIONS",
    "VALID_ANCHOR_PRESETS",
    "ComplexEditorError",
    "ComplexEditorState",
    "MolecularComplexEditorWidget",
    "StericClashError",
    "check_interfragment_clash",
    "compute_dihedral_deg",
    "compute_hill_formula",
    "compute_isotopic_hill_formula",
    "compute_masses_sha256",
    "detect_chemical_anchors",
    "detect_covalent_bonds",
    "detect_formyl_hydrogen_index",
    "euler_rotation_matrix",
    "euler_xyz_to_quaternion",
    "export_complex_xyz_and_masses",
    "find_rotatable_bonds",
    "format_xyz_text",
    "load_custom_partner",
    "parse_xyz_text",
    "quaternion_to_rotation_matrix",
    "render_structure_svg_2d",
    "render_xyz_bond_graph_svg_2d",
    "resolve_atom_masses_amu",
    "rodrigues_rotation_matrix",
    "rotate_dihedral",
    "rotation_matrix_align_vectors",
]
