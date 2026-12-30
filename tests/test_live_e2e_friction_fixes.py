"""Zero-mock tests for live E2E student friction fixes (BUG-1, BUG-2, BUG-3)."""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import os
import py_compile
import stat
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
TORQ_ADAPTER_SCRIPT = REPO_ROOT / "scripts" / "module_adapter_torq.py"
BOOTSTRAP_SCRIPT = REPO_ROOT / "scripts" / "bootstrap_environment.py"
DVR_BRIDGE_SCRIPT = REPO_ROOT / "scripts" / "dvr_6d_bridge.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_torq_adapter_accepts_nbo7_and_gennbo_and_rejects_bogus_engines(tmp_path: Path) -> None:
    adapter = _load_module("module_adapter_torq_e2e_fix", TORQ_ADAPTER_SCRIPT)

    assert adapter._ALLOWED_REQUIRED_ENGINES == frozenset({"orca", "cfour", "pyscf", "nbo", "nbo7"})
    assert adapter._ALLOWED_SUPPORTED_ENGINES == frozenset({"orca", "pyscf", "gennbo", "nbo7"})
    assert adapter._EXECUTABLE_ENGINES == frozenset({"orca", "cfour", "nbo", "nbo7"})

    # 1. Unavailable nbo_analysis with live CoChem-TORQ manifest shape passes.
    unavailable_science = {
        "nbo_analysis": {
            "available": False,
            "required_engines": ["nbo7"],
            "supported_engines": ["orca", "gennbo"],
            "scope": "NBO7 donor-acceptor and NAO analysis",
        }
    }
    adapter._validate_scientific_apis(["nbo_analysis"], unavailable_science)

    # 2. Available nbo_analysis verifies nbo7 as an executable_path receipt with real SHA-256.
    probe_exe = tmp_path / "gennbo.exe"
    probe_exe.write_bytes(b"#!/bin/sh\necho nbo7\n")
    os.chmod(probe_exe, os.stat(probe_exe).st_mode | stat.S_IXUSR)
    exe_sha256 = hashlib.sha256(probe_exe.read_bytes()).hexdigest()

    available_science = {
        "nbo_analysis": {
            "available": True,
            "required_engines": ["nbo7"],
            "supported_engines": ["orca", "gennbo", "nbo7"],
            "scope": "NBO7 donor-acceptor and NAO analysis",
            "runtime_receipts": {
                "nbo7": {
                    "available": True,
                    "version": "7.0.10",
                    "executable_path": str(probe_exe),
                    "sha256": exe_sha256,
                }
            },
        }
    }
    adapter._validate_scientific_apis(["nbo_analysis"], available_science)

    # 3. Missing executable_path (only module_file supplied) must fail for nbo7.
    missing_exe_science = {
        "nbo_analysis": {
            "available": True,
            "required_engines": ["nbo7"],
            "supported_engines": ["orca", "gennbo"],
            "scope": "NBO7 donor-acceptor and NAO analysis",
            "runtime_receipts": {
                "nbo7": {
                    "available": True,
                    "version": "7.0.10",
                    "module_file": str(probe_exe),
                    "sha256": exe_sha256,
                }
            },
        }
    }
    with pytest.raises(ValueError, match="absent or is not a regular observed file"):
        adapter._validate_scientific_apis(["nbo_analysis"], missing_exe_science)

    # 4. Bogus engine in required_engines or supported_engines is still rejected.
    bad_required = {
        "nbo_analysis": {
            "available": False,
            "required_engines": ["unapproved_engine"],
            "supported_engines": ["orca", "gennbo"],
            "scope": "NBO7 donor-acceptor and NAO analysis",
        }
    }
    with pytest.raises(ValueError, match="actual required runtimes and supported execution engines"):
        adapter._validate_scientific_apis(["nbo_analysis"], bad_required)

    bad_supported = {
        "nbo_analysis": {
            "available": False,
            "required_engines": ["nbo7"],
            "supported_engines": ["orca", "fake_engine"],
            "scope": "NBO7 donor-acceptor and NAO analysis",
        }
    }
    with pytest.raises(ValueError, match="actual required runtimes and supported execution engines"):
        adapter._validate_scientific_apis(["nbo_analysis"], bad_supported)


def test_dvr_6d_bridge_radial_1d_aliases_and_clear_value_error() -> None:
    bridge = _load_module("dvr_6d_bridge_e2e_fix", DVR_BRIDGE_SCRIPT)

    d_e = 180.0
    r_e = 3.60
    alpha = 1.45
    mu = 1.9519
    r_grid = np.linspace(2.2, 8.5, 60)
    v_cm1 = d_e * (1.0 - np.exp(-alpha * (r_grid - r_e))) ** 2

    base_payload = {
        "mode": "radial_1d",
        "target_id": "h2-ocs",
        "mass_amu": mu,
        "energy_unit": "cm-1",
        "asymptote_energy": d_e,
        "r_angstrom": r_grid.tolist(),
        "potential": v_cm1.tolist(),
        "n_dvr_points": 60,
        "num_states": 4,
    }
    v_cm1_alias_payload = {
        "mode": "radial_1d",
        "target_id": "h2-ocs",
        "mass_amu": mu,
        "energy_unit": "cm-1",
        "asymptote_energy": d_e,
        "r_angstrom": r_grid.tolist(),
        "v_cm1": v_cm1.tolist(),
        "n_dvr_points": 60,
        "num_states": 4,
    }
    grid_energies_alias_payload = {
        "mode": "radial_1d",
        "target_id": "h2-ocs",
        "mass_amu": mu,
        "energy_unit": "cm-1",
        "asymptote_energy": d_e,
        "grid": r_grid.tolist(),
        "energies_cm1": v_cm1.tolist(),
        "n_dvr_points": 60,
        "num_states": 4,
    }
    r_grid_alias_payload = {
        "mode": "radial_1d",
        "target_id": "h2-ocs",
        "mass_amu": mu,
        "energy_unit": "cm-1",
        "asymptote_energy": d_e,
        "r_grid": r_grid.tolist(),
        "v_cm1": v_cm1.tolist(),
        "n_dvr_points": 60,
        "num_states": 4,
    }

    res_base = bridge.run_bridge_from_json(base_payload)
    res_v_cm1 = bridge.run_bridge_from_json(v_cm1_alias_payload)
    res_grid_energies = bridge.run_bridge_from_json(grid_energies_alias_payload)
    res_r_grid = bridge.run_bridge_from_json(r_grid_alias_payload)

    for res_alias in (res_v_cm1, res_grid_energies, res_r_grid):
        assert res_alias["schema"] == res_base["schema"]
        assert res_alias["mode"] == "radial_1d"
        assert res_alias["eigenvalues_cm1"] == res_base["eigenvalues_cm1"]
        assert res_alias["zpe_cm1"] == res_base["zpe_cm1"]
        assert res_alias["d_0_cm1"] == res_base["d_0_cm1"]
        assert res_alias["cs09_radial_bridge"] == res_base["cs09_radial_bridge"]

    expected_msg = (
        "Input radial_1d JSON must contain 'r_angstrom' (or 'grid') and 'potential' (or 'v_cm1')."
    )
    with pytest.raises(ValueError, match=r"Input radial_1d JSON must contain 'r_angstrom'"):
        bridge.run_bridge_from_json({"mode": "radial_1d", "mass_amu": mu, "r_angstrom": r_grid.tolist()})
    with pytest.raises(ValueError) as exc_info:
        bridge.run_bridge_from_json({"mode": "radial_1d", "mass_amu": mu, "potential": v_cm1.tolist()})
    assert str(exc_info.value) == expected_msg


def test_bootstrap_environment_syntax_and_tomllib_guard(tmp_path: Path) -> None:
    # 1. Compile check without leaving bytecode in the repo.
    compiled = tmp_path / "bootstrap_environment.pyc"
    py_compile.compile(str(BOOTSTRAP_SCRIPT), cfile=str(compiled), doraise=True)
    assert compiled.is_file()

    # 2. Verify AST contains guarded tomllib -> tomli -> SystemExit fallback (no bare top-level import tomllib).
    source = BOOTSTRAP_SCRIPT.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(BOOTSTRAP_SCRIPT))
    top_level_bare_tomllib = [
        node
        for node in tree.body
        if isinstance(node, ast.Import) and any(alias.name == "tomllib" for alias in node.names)
    ]
    assert not top_level_bare_tomllib, "bare top-level `import tomllib` must be guarded"
    assert "import tomli as tomllib" in source
    assert "CoChem-BASE requires Python 3.11 or newer" in source

    # 3. Real isolated subprocess import succeeds on current Python 3.11+.
    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            (
                "import importlib.util, pathlib; "
                "p = pathlib.Path(r'" + str(BOOTSTRAP_SCRIPT) + "'); "
                "spec = importlib.util.spec_from_file_location('bs_check', p); "
                "mod = importlib.util.module_from_spec(spec); "
                "spec.loader.exec_module(mod); "
                "assert hasattr(mod, 'tomllib')"
            ),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
