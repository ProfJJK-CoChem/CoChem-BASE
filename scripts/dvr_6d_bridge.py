#!/usr/bin/env python3
"""Adiabatic / Sliced 1D-3D DVR & CS-09 Radial Bridge (`scripts/dvr_6d_bridge.py`).

Connects 4D/5D/6D VdW PES sampler slices (H2···OCS, HCOOH···OCS) directly to
`cochem_base.core_engine.cochem_core_dvr_solver`:
- `radial_1d` (CS-09 radial bridge): solves 1D Colbert-Miller radial/Cartesian Sinc-DVR
  along intermolecular distance `R` (Angstrom), computing bound eigenvalues `E_v` (cm^-1, MHz),
  ZPE, `D_e` vs `D_0`, vibrational averages `<R>_v`, `Delta R_rms`, and a CoChem-SCRIBE
  CS-09 radial datasource block.
- `coupled_2d`: solves 2D direct-product DVR (`DVR2DSolver`) on a 2D slice `(q1, q2)`.
- `adiabatic_3d`: adiabatic Born-Oppenheimer separation of a 3D slice `(R, q1, q2)`:
  diagonalizes the 2D internal/angular Hamiltonian via `DVR2DSolver` at each radial point `R_i`
  to build adiabatic effective curves `V_eff^(n)(R)`, then solves 1D radial `DVR1DSolver` on
  each channel `n` to obtain 3D adiabatic bound states + CS-09 effective radial curves.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence

import numpy as np

_SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from cochem_base.core_engine.cochem_core_dvr_solver import (
    CM_INV_TO_MHZ,
    DVR1DSolver,
    DVR2DSolver,
    DVRGridType,
    HARTREE_TO_CM_INV,
    compute_vibrational_averages_1d,
)

SCHEMA_DVR_6D_BRIDGE_V1: str = "cochem.dvr-6d-bridge/1"
PIPELINE_MATRIX_ID: str = "2026.12.21-v6.0.0-plus-invariant"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _convert_energy_to_cm1(values: np.ndarray, unit: str) -> np.ndarray:
    u = unit.strip().lower()
    if u in {"cm-1", "cm^-1", "cm1", "wavenumber"}:
        return np.asarray(values, dtype=np.float64)
    if u in {"eh", "hartree", "ha", "au"}:
        return np.asarray(values, dtype=np.float64) * HARTREE_TO_CM_INV
    if u in {"kcal/mol", "kcal_mol"}:
        return np.asarray(values, dtype=np.float64) * 349.755088
    if u in {"kj/mol", "kj_mol"}:
        return np.asarray(values, dtype=np.float64) * 83.593472
    raise ValueError(f"Unsupported energy_unit {unit!r}; expected cm-1, hartree, kcal/mol, or kj/mol.")


def solve_radial_1d_cs09_bridge(
    r_angstrom: Sequence[float] | np.ndarray,
    potential: Sequence[float] | np.ndarray,
    *,
    mass_amu: float,
    energy_unit: str = "cm-1",
    n_dvr_points: int = 80,
    num_states: int = 6,
    asymptote_energy: float | None = None,
    target_id: str = "h2-ocs",
) -> dict[str, Any]:
    """Solve 1D radial DVR on a 6D PES radial cut and emit a CS-09 SCRIBE-ready summary."""
    r_arr = np.asarray(r_angstrom, dtype=np.float64)
    v_cm1 = _convert_energy_to_cm1(np.asarray(potential, dtype=np.float64), energy_unit)
    if r_arr.ndim != 1 or v_cm1.ndim != 1 or len(r_arr) != len(v_cm1) or len(r_arr) < 4:
        raise ValueError("Radial slice requires 1D arrays r_angstrom and potential of equal length >= 4.")

    order = np.argsort(r_arr)
    r_sorted = r_arr[order]
    v_sorted = v_cm1[order]
    v_min = float(np.min(v_sorted))
    v_asymp = (
        float(_convert_energy_to_cm1(np.array([asymptote_energy]), energy_unit)[0])
        if asymptote_energy is not None
        else float(v_sorted[-1])
    )
    v_rel = v_sorted - v_min
    de_cm1 = float(v_asymp - v_min)

    solver = DVR1DSolver(
        grid_type=DVRGridType.SINC,
        n_points=int(n_dvr_points),
        x_min=float(r_sorted[0]),
        x_max=float(r_sorted[-1]),
        mass_amu=float(mass_amu),
    )
    v_interp = np.interp(solver.grid, r_sorted, v_rel)
    spec = solver.solve(v_interp, num_states=int(num_states))

    mean_r_arr = compute_vibrational_averages_1d(
        solver.grid, spec.wavefunctions, solver.grid, grid_weights=solver.weights
    )
    mean_r2_arr = compute_vibrational_averages_1d(
        solver.grid, spec.wavefunctions, solver.grid ** 2, grid_weights=solver.weights
    )
    state_averages: list[dict[str, float | int]] = []
    for idx in range(spec.num_states_solved):
        mean_r = float(mean_r_arr[idx])
        rms_r = float(np.sqrt(max(0.0, float(mean_r2_arr[idx]) - mean_r * mean_r)))
        e_cm1 = float(spec.eigenvalues_cm1[idx])
        state_averages.append(
            {
                "v": idx,
                "energy_rel_cm1": e_cm1,
                "energy_rel_mhz": float(e_cm1 * CM_INV_TO_MHZ),
                "mean_r_angstrom": mean_r,
                "rms_r_angstrom": rms_r,
                "bound": bool(e_cm1 < de_cm1),
            }
        )

    zpe_cm1 = float(spec.zero_point_energy_cm1)
    d0_cm1 = float(de_cm1 - zpe_cm1)
    fundamental_cm1 = (
        float(spec.eigenvalues_cm1[1] - spec.eigenvalues_cm1[0])
        if spec.num_states_solved >= 2
        else None
    )

    return {
        "schema": SCHEMA_DVR_6D_BRIDGE_V1,
        "matrix_id": PIPELINE_MATRIX_ID,
        "created_utc": _utc_now(),
        "mode": "radial_1d",
        "target_id": target_id,
        "mass_amu": float(mass_amu),
        "n_dvr_points": int(n_dvr_points),
        "d_e_cm1": de_cm1,
        "zpe_cm1": zpe_cm1,
        "d_0_cm1": d0_cm1,
        "fundamental_stretch_cm1": fundamental_cm1,
        "eigenvalues_cm1": [float(x) for x in spec.eigenvalues_cm1],
        "eigenvalues_mhz": [float(x) for x in spec.eigenvalues_mhz],
        "states": state_averages,
        "cs09_radial_bridge": {
            "archetype_id": "CS09",
            "r_grid_angstrom": [float(x) for x in solver.grid],
            "v_rel_cm1": [float(x) for x in v_interp],
            "ground_state_density": [float(x * x) for x in spec.wavefunctions[:, 0]],
            "r_eq_angstrom": float(r_sorted[int(np.argmin(v_sorted))]),
            "r_0_angstrom": float(state_averages[0]["mean_r_angstrom"]),
        },
        "provenance": "[M]",
    }


def solve_coupled_2d_slice(
    q1_grid: Sequence[float] | np.ndarray,
    q2_grid: Sequence[float] | np.ndarray,
    potential_2d: np.ndarray | Sequence[Sequence[float]],
    *,
    masses_amu: tuple[float, float] = (1.0, 1.0),
    grid_types: tuple[str, str] = ("sinc", "fourier"),
    f_rots_cm1: tuple[float | None, float | None] = (None, None),
    energy_unit: str = "cm-1",
    num_states: int = 8,
    target_id: str = "h2-ocs",
) -> dict[str, Any]:
    """Solve coupled 2D direct-product DVR on a 2D slice of a 6D PES."""
    g1 = np.asarray(q1_grid, dtype=np.float64)
    g2 = np.asarray(q2_grid, dtype=np.float64)
    v2d = _convert_energy_to_cm1(np.asarray(potential_2d, dtype=np.float64), energy_unit)
    if v2d.shape != (len(g1), len(g2)):
        raise ValueError(f"potential_2d shape {v2d.shape} != ({len(g1)}, {len(g2)}).")

    v_min = float(np.min(v2d))
    v_rel = v2d - v_min

    solver = DVR2DSolver(
        grid_types=(DVRGridType(grid_types[0]), DVRGridType(grid_types[1])),
        n_points=(len(g1), len(g2)),
        domains=((float(g1[0]), float(g1[-1])), (float(g2[0]), float(g2[-1]))),
        masses_amu=(float(masses_amu[0]), float(masses_amu[1])),
        f_rots_cm1=f_rots_cm1,
    )
    spec = solver.solve(v_rel, num_states=int(num_states))
    return {
        "schema": SCHEMA_DVR_6D_BRIDGE_V1,
        "matrix_id": PIPELINE_MATRIX_ID,
        "created_utc": _utc_now(),
        "mode": "coupled_2d",
        "target_id": target_id,
        "grid_types": list(grid_types),
        "grid_shape": [len(g1), len(g2)],
        "zpe_cm1": float(spec.zero_point_energy_cm1),
        "eigenvalues_cm1": [float(x) for x in spec.eigenvalues_cm1],
        "eigenvalues_mhz": [float(x) for x in spec.eigenvalues_mhz],
        "provenance": "[M]",
    }


def solve_adiabatic_3d_slice(
    r_angstrom: Sequence[float] | np.ndarray,
    q1_grid: Sequence[float] | np.ndarray,
    q2_grid: Sequence[float] | np.ndarray,
    potential_3d: np.ndarray | Sequence[Any],
    *,
    radial_mass_amu: float,
    internal_masses_amu: tuple[float, float] = (1.0, 1.0),
    internal_grid_types: tuple[str, str] = ("fourier", "fourier"),
    internal_f_rots_cm1: tuple[float | None, float | None] = (None, None),
    energy_unit: str = "cm-1",
    n_adiabatic_channels: int = 2,
    n_radial_dvr: int = 40,
    num_radial_states: int = 4,
    target_id: str = "hcooh-ocs",
) -> dict[str, Any]:
    """Adiabatic 3D (R + 2D internal) DVR bridge producing effective radial curves + bound levels."""
    r_arr = np.asarray(r_angstrom, dtype=np.float64)
    g1 = np.asarray(q1_grid, dtype=np.float64)
    g2 = np.asarray(q2_grid, dtype=np.float64)
    v3d = _convert_energy_to_cm1(np.asarray(potential_3d, dtype=np.float64), energy_unit)
    if v3d.shape != (len(r_arr), len(g1), len(g2)):
        raise ValueError(f"potential_3d shape {v3d.shape} != ({len(r_arr)}, {len(g1)}, {len(g2)}).")

    v_global_min = float(np.min(v3d))
    v_rel = v3d - v_global_min

    ang_solver = DVR2DSolver(
        grid_types=(DVRGridType(internal_grid_types[0]), DVRGridType(internal_grid_types[1])),
        n_points=(len(g1), len(g2)),
        domains=((float(g1[0]), float(g1[-1])), (float(g2[0]), float(g2[-1]))),
        masses_amu=(float(internal_masses_amu[0]), float(internal_masses_amu[1])),
        f_rots_cm1=internal_f_rots_cm1,
    )

    n_ch = max(1, int(n_adiabatic_channels))
    adiabatic_curves = np.zeros((n_ch, len(r_arr)), dtype=np.float64)
    for ir in range(len(r_arr)):
        ang_spec = ang_solver.solve(v_rel[ir], num_states=n_ch)
        adiabatic_curves[:, ir] = ang_spec.eigenvalues_cm1[:n_ch]

    channels: list[dict[str, Any]] = []
    for ch in range(n_ch):
        rad_res = solve_radial_1d_cs09_bridge(
            r_arr,
            adiabatic_curves[ch],
            mass_amu=radial_mass_amu,
            energy_unit="cm-1",
            n_dvr_points=n_radial_dvr,
            num_states=num_radial_states,
            target_id=target_id,
        )
        curve_min = float(np.min(adiabatic_curves[ch]))
        channels.append(
            {
                "channel_index": ch,
                "v_eff_min_cm1": curve_min,
                "v_eff_cm1": [float(x) for x in adiabatic_curves[ch]],
                "absolute_eigenvalues_cm1": [float(curve_min + e) for e in rad_res["eigenvalues_cm1"]],
                "radial_zpe_cm1": float(rad_res["zpe_cm1"]),
                "d_0_cm1": float(rad_res["d_0_cm1"]),
                "r_0_angstrom": float(rad_res["cs09_radial_bridge"]["r_0_angstrom"]),
            }
        )

    return {
        "schema": SCHEMA_DVR_6D_BRIDGE_V1,
        "matrix_id": PIPELINE_MATRIX_ID,
        "created_utc": _utc_now(),
        "mode": "adiabatic_3d",
        "target_id": target_id,
        "radial_mass_amu": float(radial_mass_amu),
        "r_angstrom": [float(x) for x in r_arr],
        "channels": channels,
        "ground_state_energy_cm1": float(channels[0]["absolute_eigenvalues_cm1"][0]),
        "provenance": "[M]",
    }


def run_bridge_from_json(
    payload: Mapping[str, Any],
    *,
    mode_override: str | None = None,
    mass_amu_override: float | None = None,
) -> dict[str, Any]:
    """Dispatch `radial_1d`, `coupled_2d`, or `adiabatic_3d` from a slice JSON object."""
    mode = (mode_override or str(payload.get("mode") or "radial_1d")).strip().lower()
    target_id = str(payload.get("target_id") or "h2-ocs")
    energy_unit = str(payload.get("energy_unit") or "cm-1")

    if mode == "radial_1d":
        resolved_mass = mass_amu_override if mass_amu_override is not None else payload.get("mass_amu")
        if resolved_mass is None:
            raise ValueError("radial_1d requires 'mass_amu' in input JSON or --mass-amu on the CLI.")
        r_values = None
        for r_key in ("r_angstrom", "r_grid", "grid"):
            if r_key in payload and payload[r_key] is not None:
                r_values = payload[r_key]
                break
        v_values = None
        for v_key in ("potential", "v_cm1", "energies_cm1"):
            if v_key in payload and payload[v_key] is not None:
                v_values = payload[v_key]
                break
        if r_values is None or v_values is None:
            raise ValueError(
                "Input radial_1d JSON must contain 'r_angstrom' (or 'grid') and 'potential' (or 'v_cm1')."
            )
        return solve_radial_1d_cs09_bridge(
            r_values,
            v_values,
            mass_amu=float(resolved_mass),
            energy_unit=energy_unit,
            n_dvr_points=int(payload.get("n_dvr_points", 80)),
            num_states=int(payload.get("num_states", 6)),
            asymptote_energy=payload.get("asymptote_energy"),
            target_id=target_id,
        )
    if mode == "coupled_2d":
        m_pair = payload.get("masses_amu", [1.0, 1.0])
        g_pair = payload.get("grid_types", ["sinc", "fourier"])
        f_pair = payload.get("f_rots_cm1", [None, None])
        return solve_coupled_2d_slice(
            payload["q1_grid"],
            payload["q2_grid"],
            payload["potential_2d"],
            masses_amu=(float(m_pair[0]), float(m_pair[1])),
            grid_types=(str(g_pair[0]), str(g_pair[1])),
            f_rots_cm1=(
                float(f_pair[0]) if f_pair[0] is not None else None,
                float(f_pair[1]) if f_pair[1] is not None else None,
            ),
            energy_unit=energy_unit,
            num_states=int(payload.get("num_states", 8)),
            target_id=target_id,
        )
    if mode == "adiabatic_3d":
        resolved_radial_mass = (
            mass_amu_override if mass_amu_override is not None else payload.get("radial_mass_amu")
        )
        if resolved_radial_mass is None:
            raise ValueError("adiabatic_3d requires 'radial_mass_amu' in input JSON or --mass-amu on the CLI.")
        m_pair = payload.get("internal_masses_amu", [1.0, 1.0])
        g_pair = payload.get("internal_grid_types", ["fourier", "fourier"])
        f_pair = payload.get("internal_f_rots_cm1", [None, None])
        return solve_adiabatic_3d_slice(
            payload["r_angstrom"],
            payload["q1_grid"],
            payload["q2_grid"],
            payload["potential_3d"],
            radial_mass_amu=float(resolved_radial_mass),
            internal_masses_amu=(float(m_pair[0]), float(m_pair[1])),
            internal_grid_types=(str(g_pair[0]), str(g_pair[1])),
            internal_f_rots_cm1=(
                float(f_pair[0]) if f_pair[0] is not None else None,
                float(f_pair[1]) if f_pair[1] is not None else None,
            ),
            energy_unit=energy_unit,
            n_adiabatic_channels=int(payload.get("n_adiabatic_channels", 2)),
            n_radial_dvr=int(payload.get("n_radial_dvr", 40)),
            num_radial_states=int(payload.get("num_radial_states", 4)),
            target_id=target_id,
        )
    raise ValueError(f"Unsupported mode {mode!r}; expected radial_1d, coupled_2d, or adiabatic_3d.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dvr_6d_bridge",
        description="Adiabatic / sliced 1D-3D DVR & CS-09 radial bridge for 6D VdW PES slices.",
    )
    parser.add_argument("--input", type=Path, required=True, help="Input slice JSON file")
    parser.add_argument("--mode", choices=("radial_1d", "coupled_2d", "adiabatic_3d"), default=None)
    parser.add_argument(
        "--mass-amu",
        type=float,
        default=None,
        help="Optional reduced mass in amu (fills or overrides payload mass_amu / radial_mass_amu)",
    )
    parser.add_argument("--output", type=Path, default=None, help="Output pure-LF JSON path")
    parser.add_argument("--json", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    payload = json.loads(args.input.read_text(encoding="utf-8"))
    result = run_bridge_from_json(payload, mode_override=args.mode, mass_amu_override=args.mass_amu)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(result, indent=2, sort_keys=True) + "\n"
        args.output.write_bytes(text.replace("\r\n", "\n").encode("utf-8"))
    if args.json or args.output is None:
        print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
