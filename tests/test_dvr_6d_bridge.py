"""Zero-mock tests for scripts/dvr_6d_bridge.py (1D CS-09 radial, 2D coupled, 3D adiabatic DVR)."""

from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path
import subprocess
import sys

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
BRIDGE_SCRIPT = REPO_ROOT / "scripts" / "dvr_6d_bridge.py"


def _load_bridge():
    spec = importlib.util.spec_from_file_location("dvr_6d_bridge", BRIDGE_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_radial_1d_morse_exact_eigenvalues_and_cs09_bridge(tmp_path: Path) -> None:
    mod = _load_bridge()
    # Analytical Morse oscillator: V(R) = D_e * (1 - exp(-a*(R - R_e)))^2
    # Parameters representative of H2...OCS radial well
    d_e = 180.0  # cm^-1
    r_e = 3.60   # Angstrom
    alpha = 1.45  # Angstrom^-1
    mu = 1.9519  # u (H2...OCS reduced mass)

    r_grid = np.linspace(2.2, 8.5, 90)
    v_cm1 = d_e * (1.0 - np.exp(-alpha * (r_grid - r_e))) ** 2

    res = mod.solve_radial_1d_cs09_bridge(
        r_grid,
        v_cm1,
        mass_amu=mu,
        energy_unit="cm-1",
        n_dvr_points=90,
        num_states=4,
        asymptote_energy=d_e,
        target_id="h2-ocs",
    )
    assert res["schema"] == "cochem.dvr-6d-bridge/1"
    assert res["mode"] == "radial_1d"
    assert res["cs09_radial_bridge"]["archetype_id"] == "CS09"

    # Analytical Morse eigenvalues: omega_e = alpha * sqrt(4 * K * D_e / mu), x_e = omega_e / (4 * D_e)
    k_factor = 16.857629206
    omega_e = alpha * math.sqrt(4.0 * k_factor * d_e / mu)
    omega_xe = (omega_e ** 2) / (4.0 * d_e)
    e0_exact = 0.5 * omega_e - 0.25 * omega_xe
    e1_exact = 1.5 * omega_e - 2.25 * omega_xe

    assert abs(res["eigenvalues_cm1"][0] - e0_exact) < 0.5
    assert abs(res["eigenvalues_cm1"][1] - e1_exact) < 0.8
    assert abs((res["d_e_cm1"] - res["zpe_cm1"]) - res["d_0_cm1"]) < 1e-9
    # Anharmonic Morse stretch shifts <R>_0 > R_e
    assert res["cs09_radial_bridge"]["r_0_angstrom"] > r_e

    # CLI roundtrip producing pure-LF JSON
    in_file = tmp_path / "radial_slice.json"
    out_file = tmp_path / "cs09_out.json"
    in_file.write_text(
        json.dumps(
            {
                "mode": "radial_1d",
                "target_id": "h2-ocs",
                "mass_amu": mu,
                "energy_unit": "cm-1",
                "asymptote_energy": d_e,
                "r_angstrom": r_grid.tolist(),
                "potential": v_cm1.tolist(),
                "n_dvr_points": 60,
                "num_states": 3,
            }
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )
    proc = subprocess.run(
        [sys.executable, str(BRIDGE_SCRIPT), "--input", str(in_file), "--output", str(out_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    raw = out_file.read_bytes()
    assert b"\r" not in raw
    parsed = json.loads(raw.decode("utf-8"))
    assert parsed["cs09_radial_bridge"]["archetype_id"] == "CS09"


def test_coupled_2d_and_adiabatic_3d_slices() -> None:
    mod = _load_bridge()

    # 2D coupled slice: radial harmonic + hindered 2-fold rotor
    q1 = np.linspace(2.8, 4.8, 18)
    q2 = np.linspace(0.0, 2.0 * math.pi, 15, endpoint=False)
    v2d = np.zeros((len(q1), len(q2)), dtype=np.float64)
    for i, r in enumerate(q1):
        for j, phi in enumerate(q2):
            v2d[i, j] = 120.0 * (r - 3.8) ** 2 + 25.0 * (1.0 - math.cos(2.0 * phi))

    res2d = mod.solve_coupled_2d_slice(
        q1,
        q2,
        v2d,
        masses_amu=(2.0, 1.0),
        grid_types=("sinc", "fourier"),
        f_rots_cm1=(None, 5.0),
        num_states=4,
        target_id="h2-ocs",
    )
    assert res2d["mode"] == "coupled_2d"
    assert res2d["zpe_cm1"] > 0.0
    assert res2d["eigenvalues_cm1"] == sorted(res2d["eigenvalues_cm1"])

    # 3D adiabatic slice (R, phi1, phi2)
    r_arr = np.linspace(3.0, 5.4, 12)
    p1 = np.linspace(0.0, 2.0 * math.pi, 9, endpoint=False)
    p2 = np.linspace(0.0, 2.0 * math.pi, 9, endpoint=False)
    v3d = np.zeros((len(r_arr), len(p1), len(p2)), dtype=np.float64)
    for ir, r in enumerate(r_arr):
        morse_r = 220.0 * (1.0 - math.exp(-1.3 * (r - 3.8))) ** 2
        for i1, a1 in enumerate(p1):
            for i2, a2 in enumerate(p2):
                v3d[ir, i1, i2] = morse_r + 18.0 * (1.0 - math.cos(a1)) + 12.0 * (1.0 - math.cos(a2))

    res3d = mod.solve_adiabatic_3d_slice(
        r_arr,
        p1,
        p2,
        v3d,
        radial_mass_amu=26.0,
        internal_grid_types=("fourier", "fourier"),
        internal_f_rots_cm1=(2.5, 4.0),
        n_adiabatic_channels=2,
        n_radial_dvr=30,
        num_radial_states=3,
        target_id="hcooh-ocs",
    )
    assert res3d["mode"] == "adiabatic_3d"
    assert len(res3d["channels"]) == 2
    assert res3d["channels"][0]["absolute_eigenvalues_cm1"][0] < res3d["channels"][1]["absolute_eigenvalues_cm1"][0]
    assert res3d["ground_state_energy_cm1"] > 0.0


def test_cli_mass_amu_fill_and_override(tmp_path: Path) -> None:
    d_e = 180.0
    r_e = 3.60
    alpha = 1.45
    r_grid = np.linspace(2.2, 8.5, 60)
    v_cm1 = d_e * (1.0 - np.exp(-alpha * (r_grid - r_e))) ** 2

    # 1. JSON omits mass_amu; CLI --mass-amu supplies it
    in_no_mass = tmp_path / "slice_no_mass.json"
    out_filled = tmp_path / "out_filled.json"
    in_no_mass.write_text(
        json.dumps(
            {
                "target_id": "h2-ocs",
                "energy_unit": "cm-1",
                "asymptote_energy": d_e,
                "r_angstrom": r_grid.tolist(),
                "potential": v_cm1.tolist(),
                "n_dvr_points": 60,
                "num_states": 3,
            }
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )
    proc_fill = subprocess.run(
        [
            sys.executable,
            str(BRIDGE_SCRIPT),
            "--input",
            str(in_no_mass),
            "--mode",
            "radial_1d",
            "--mass-amu",
            "1.950102",
            "--output",
            str(out_filled),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert proc_fill.returncode == 0, proc_fill.stderr
    raw_fill = out_filled.read_bytes()
    assert b"\r" not in raw_fill
    parsed_fill = json.loads(raw_fill.decode("utf-8"))
    assert abs(parsed_fill["mass_amu"] - 1.950102) < 1e-12
    assert parsed_fill["mode"] == "radial_1d"
    assert parsed_fill["zpe_cm1"] > 0.0

    # 2. JSON provides a heavier mass_amu; CLI --mass-amu overrides it
    in_heavy = tmp_path / "slice_heavy.json"
    out_heavy = tmp_path / "out_heavy.json"
    out_override = tmp_path / "out_override.json"
    in_heavy.write_text(
        json.dumps(
            {
                "mode": "radial_1d",
                "target_id": "h2-ocs",
                "mass_amu": 12.0,
                "energy_unit": "cm-1",
                "asymptote_energy": d_e,
                "r_angstrom": r_grid.tolist(),
                "potential": v_cm1.tolist(),
                "n_dvr_points": 60,
                "num_states": 3,
            }
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )
    proc_heavy = subprocess.run(
        [sys.executable, str(BRIDGE_SCRIPT), "--input", str(in_heavy), "--output", str(out_heavy)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert proc_heavy.returncode == 0, proc_heavy.stderr
    parsed_heavy = json.loads(out_heavy.read_text(encoding="utf-8"))

    proc_ov = subprocess.run(
        [
            sys.executable,
            str(BRIDGE_SCRIPT),
            "--input",
            str(in_heavy),
            "--mode",
            "radial_1d",
            "--mass-amu",
            "1.950102",
            "--output",
            str(out_override),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert proc_ov.returncode == 0, proc_ov.stderr
    parsed_ov = json.loads(out_override.read_text(encoding="utf-8"))
    assert abs(parsed_ov["mass_amu"] - 1.950102) < 1e-12
    assert abs(parsed_ov["zpe_cm1"] - parsed_fill["zpe_cm1"]) < 1e-9
    assert parsed_ov["zpe_cm1"] > parsed_heavy["zpe_cm1"]
