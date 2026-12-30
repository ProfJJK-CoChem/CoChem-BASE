"""Zero-mock student-readiness tests for CHEM 490CDR CLI scripts in CoChem-BASE."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import zipfile

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
PYTHON = sys.executable

DVR_BRIDGE_SCRIPT = SCRIPTS_DIR / "dvr_6d_bridge.py"
SPCAT_HOOK_SCRIPT = SCRIPTS_DIR / "run_spcat_spfit_with_hook.py"
SPYFY_INSTALLER = SCRIPTS_DIR / "install_optional_spyfy.sh"
SETUP_DEVCONTAINER = SCRIPTS_DIR / "setup_devcontainer.sh"
VALIDATOR_SCRIPT = SCRIPTS_DIR / "g0_g5_490cdr_validator.py"
PORTAL_LINK_SCRIPT = SCRIPTS_DIR / "cochem_portal_link.py"
MODULE_DIST_JSON = SCRIPTS_DIR / "module-distribution.json"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_dvr_6d_bridge_cli_mass_amu(tmp_path: Path) -> None:
    r_grid = np.linspace(2.2, 8.5, 50)
    v_cm1 = 180.0 * (1.0 - np.exp(-1.45 * (r_grid - 3.60))) ** 2
    in_file = tmp_path / "slice.json"
    out_file = tmp_path / "out.json"
    in_file.write_text(
        json.dumps(
            {
                "target_id": "h2-ocs",
                "energy_unit": "cm-1",
                "asymptote_energy": 180.0,
                "r_angstrom": r_grid.tolist(),
                "potential": v_cm1.tolist(),
                "n_dvr_points": 50,
                "num_states": 3,
            }
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )

    proc = subprocess.run(
        [
            PYTHON,
            str(DVR_BRIDGE_SCRIPT),
            "--input",
            str(in_file),
            "--mode",
            "radial_1d",
            "--mass-amu",
            "1.950102",
            "--output",
            str(out_file),
        ],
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
    assert parsed["mode"] == "radial_1d"
    assert abs(parsed["mass_amu"] - 1.950102) < 1e-12
    assert parsed["zpe_cm1"] > 0.0


def test_run_spcat_spfit_with_hook_parse_only_and_slot_validation(tmp_path: Path) -> None:
    work_dir = tmp_path / "spfit_run"
    work_dir.mkdir()
    (work_dir / "h2_ocs.par").write_text(
        "H2-OCS test\n"
        " 3 10 1 0 0 0 0 0 0 0 0 0\n"
        "a 1 0 0 99 0 0 0 0 0 0\n"
        "   10000  18500.1234  1.0E+03\n"
        "   20000   2150.5678  1.0E+03\n"
        "   30000   1925.4321  1.0E+03\n",
        encoding="utf-8",
        newline="\n",
    )
    (work_dir / "h2_ocs.lin").write_text(
        "  1 0 1  0 0 0  4076.0000  0.0050\n"
        "  2 0 2  1 0 1  8151.8000  0.0050\n",
        encoding="utf-8",
        newline="\n",
    )
    (work_dir / "h2_ocs.fit").write_text(
        "  1: 1 0 1 0 0 0  4076.0000  0.0001\n"
        "  2: 2 0 2 1 0 1  8151.8000 -0.0002\n"
        "END OF ITERATION  1  OLD, NEW RMS ERROR = 1.200 0.150\n"
        "MICROWAVE RMS = 0.0018 MHz\n",
        encoding="utf-8",
        newline="\n",
    )
    receipt_path = tmp_path / "receipt.json"

    proc = subprocess.run(
        [
            PYTHON,
            str(SPCAT_HOOK_SCRIPT),
            "--tool",
            "spfit",
            "--work-dir",
            str(work_dir),
            "--target-id",
            "h2-ocs",
            "--run-id",
            "fit-001",
            "--slot-id",
            "S01_H2_OCS",
            "--stem",
            "h2_ocs",
            "--parse-only",
            "--output-receipt",
            str(receipt_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    raw = receipt_path.read_bytes()
    assert b"\r" not in raw
    receipt = json.loads(raw.decode("utf-8"))
    assert receipt["schema"] == "cochem.run-receipt/1"
    assert receipt["status"] == "finished"
    assert receipt["slot_id"] == "S01_H2_OCS"
    assert abs(receipt["rms_residual_mhz"] - 0.0018) < 1e-9
    assert receipt["metrics"]["rotational_constants_mhz"]["B"] == pytest.approx(2150.5678)

    # Invalid slot_id must be rejected cleanly
    bad = subprocess.run(
        [
            PYTHON,
            str(SPCAT_HOOK_SCRIPT),
            "--tool",
            "spfit",
            "--work-dir",
            str(work_dir),
            "--target-id",
            "h2-ocs",
            "--run-id",
            "fit-002",
            "--slot-id",
            "INVALID_SLOT",
            "--parse-only",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert bad.returncode != 0


def test_spyfy_rev_parity_and_markers() -> None:
    dist = json.loads(MODULE_DIST_JSON.read_text(encoding="utf-8"))
    expected_rev = dist["modules"]["spyfy"]["revision"]
    raw = SPYFY_INSTALLER.read_bytes()
    assert b"\r" not in raw
    text = raw.decode("utf-8")
    assert f'SPYFY_REV="{expected_rev}"' in text
    assert '"scikit-learn"' in text
    assert "DEFAULT_INSTRUMENT_PROFILE" in text


def test_setup_devcontainer_private_oracle_guard() -> None:
    raw = SETUP_DEVCONTAINER.read_bytes()
    assert b"\r" not in raw
    text = raw.decode("utf-8")
    assert 'if [ "${COCHEM_INSTALL_PRIVATE_ORACLE:-0}" = "1" ]; then' in text
    assert (
        '"git+https://github.com/ProfJJK-CoChem/CoChem-ORACLE.git@efa0adda6657d6a5efccb59164c0f04ac53e38a5"'
        in text
    )
    assert (
        "Info: CoChem-ORACLE is private; skipping external install "
        "(built-in ORCA 7.0.0 validation active via scripts/cochem_run_hook.py)."
    ) in text


def test_g0_g5_validator_clean_pre_staging_error(tmp_path: Path) -> None:
    assert VALIDATOR_SCRIPT.is_file()
    assert b"\r" not in VALIDATOR_SCRIPT.read_bytes()

    empty_slot = tmp_path / "staging" / "S01_H2_OCS"
    empty_slot.mkdir(parents=True)
    proc = subprocess.run(
        [
            PYTHON,
            str(VALIDATOR_SCRIPT),
            "--staging-slot-dir",
            str(empty_slot),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert proc.returncode == 2
    assert "ERROR:" in proc.stderr
    assert "Traceback" not in proc.stderr


def test_cochem_portal_link_stage_append_only_roundtrip(tmp_path: Path) -> None:
    src_zip = tmp_path / "bundle.zip"
    with zipfile.ZipFile(src_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("handoff.json", '{"schema": "cochem.student-handoff/2"}\n')
    expected_sha = hashlib.sha256(src_zip.read_bytes()).hexdigest()
    staging_root = tmp_path / "staging"

    proc = subprocess.run(
        [
            PYTHON,
            str(PORTAL_LINK_SCRIPT),
            "stage",
            "--bundle-zip",
            str(src_zip),
            "--staging-root",
            str(staging_root),
            "--slot-id",
            "S02_HCOOH_OCS",
            "--run-id",
            "run01",
            "--week-id",
            "B2",
            "--json",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True

    bundle_path = Path(payload["bundle_path"])
    sidecar_path = Path(payload["sidecar_path"])
    pointer_path = Path(payload["pointer_path"])
    assert bundle_path.is_file()
    assert sidecar_path.is_file()
    assert pointer_path.is_file()

    assert b"\r" not in sidecar_path.read_bytes()
    assert b"\r" not in pointer_path.read_bytes()
    assert sidecar_path.read_text(encoding="utf-8").startswith(f"{expected_sha}  {bundle_path.name}\n")

    pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
    assert pointer["schema"] == "cochem.drive-staging-pointer/1"
    assert pointer["slot_id"] == "S02_HCOOH_OCS"
    assert pointer["run_id"] == "run01"
    assert pointer["week_id"] == "B2"
    assert pointer["archive_sha256"] == expected_sha
    assert pointer["append_only"] is True

    # Direct API append-only collision check with identical utc_stamp
    mod = _load_module("cochem_portal_link", PORTAL_LINK_SCRIPT)
    mod.stage_append_only_bundle(
        bundle_zip=src_zip,
        staging_root=staging_root,
        slot_id="S02_HCOOH_OCS",
        run_id="dup01",
        week_id="B2",
        utc_stamp="20270201T120000Z",
    )
    with pytest.raises(mod.PortalBindingError, match="Append-only violation"):
        mod.stage_append_only_bundle(
            bundle_zip=src_zip,
            staging_root=staging_root,
            slot_id="S02_HCOOH_OCS",
            run_id="dup01",
            week_id="B2",
            utc_stamp="20270201T120000Z",
        )


def test_student_scripts_pure_lf_and_zero_internal_leaks() -> None:
    forbidden = re.compile(
        r"PW-\d{2}|HC-1|HC-4|OWN-118|AETHERDESK|Oracle MCP|Scheduled Waterfall|S01_LaneA|S02_LaneB"
    )
    for script_path in (
        DVR_BRIDGE_SCRIPT,
        SPCAT_HOOK_SCRIPT,
        SPYFY_INSTALLER,
        SETUP_DEVCONTAINER,
        VALIDATOR_SCRIPT,
        PORTAL_LINK_SCRIPT,
    ):
        raw = script_path.read_bytes()
        assert b"\r" not in raw, f"CR byte found in {script_path.name}"
        text = raw.decode("utf-8")
        match = forbidden.search(text)
        assert match is None, f"Forbidden internal token {match.group(0)!r} found in {script_path.name}"
