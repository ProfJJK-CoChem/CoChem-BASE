"""Zero-mock verification suite for CHEM 490CDR Escalation Packet Builder, CLI, and Voila GUI."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Iterator, Optional
import zipfile

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
for _entry in (str(SRC_ROOT), str(REPO_ROOT)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

from cochem_base.escalation_packet import (
    EscalationPacketError,
    HANDOFF_SCHEMA_V2,
    build_escalation_packet,
)

# Authentic 5-atom T-shaped H2...OCS van der Waals dimer (CH2OS, Q=0, M=1)
H2_OCS_XYZ = """\
5
H2...OCS T-shaped van der Waals complex (Angstrom)
H   3.500000   0.370000   0.000000
H   3.500000  -0.370000   0.000000
O   0.000000   0.000000  -1.158000
C   0.000000   0.000000   0.000000
S   0.000000   0.000000   1.561000
"""

# Single monomer OCS (3 atoms, 1 covalent fragment)
OCS_MONOMER_XYZ = """\
3
OCS monomer
O   0.000000   0.000000  -1.158000
C   0.000000   0.000000   0.000000
S   0.000000   0.000000   1.561000
"""

FORBIDDEN_LEAK_RE = re.compile(
    r"(?:PW-\d{2}|HC-1|HC-4|OWN-118|AETHERDESK|Oracle MCP|Scheduled Waterfall|S01_LaneA|S02_LaneB)",
    re.IGNORECASE,
)


@contextmanager
def _scoped_env(**updates: Optional[str]) -> Iterator[None]:
    previous = {key: os.environ.get(key) for key in updates}
    try:
        for key, value in updates.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        yield
    finally:
        for key, old in previous.items():
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old


@contextmanager
def _scoped_cwd(path: Path) -> Iterator[None]:
    previous = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


def test_build_escalation_packet_h2_ocs_dimer_complete_and_pure_lf(tmp_path: Path) -> None:
    out_dir = tmp_path / "packet_out"
    staging_root = tmp_path / "staging"

    result = build_escalation_packet(
        H2_OCS_XYZ,
        slot_id="S01_H2_OCS",
        target_id="H2_OCS",
        run_id="b3_escalation_001",
        out_dir=out_dir,
        staging_root=staging_root,
        charge=0,
        multiplicity=1,
    )

    assert result["ok"] is True
    assert result["hill_formula"] == "CH2OS"
    assert result["monomer_a_indices"] == [0, 1]
    assert result["monomer_b_indices"] == [2, 3, 4]
    assert result["monomer_a_formula"] == "H2"
    assert result["monomer_b_formula"] == "COS"
    assert result["handoff_schema"] == HANDOFF_SCHEMA_V2

    # Real rigid-geometry rotational constants A > B > C > 0 in MHz
    rot = result["rotational_constants_mhz"]
    assert rot["A"] > rot["B"] > rot["C"] > 0.0
    assert 5000.0 < rot["A"] < 60000.0
    assert 1000.0 < rot["B"] < 10000.0
    assert 1000.0 < rot["C"] < 10000.0

    expected_members = {
        "01_orca7_revdsd_opt.inp",
        "02_orca7_revdsd_numfreq.inp",
        "03_orca7_ccsdt_f12_cp5.inp",
        "04_orca7_nbo7.inp",
        "05_psi4_sapt2p3dmp2.py",
        "06_multiwfn_qtaim_igmh.txt",
        "06_pyscf_export_molden.py",
        "07_collaborator_pickett_bundle.json",
        "AI_Usage_Log.md",
        "README_HANDOFF.md",
        "handoff.json",
        "input.xyz",
        "refined.xyz",
    }
    assert set(result["generated_files"]) == expected_members

    # Verify pure LF (0 CR bytes) and zero internal leaks across all generated files
    for name in expected_members:
        raw = (out_dir / name).read_bytes()
        assert b"\r" not in raw, f"CR byte found in {name}"
        text = raw.decode("utf-8")
        assert not FORBIDDEN_LEAK_RE.search(text), f"Forbidden internal token in {name}"

    # Verify ORCA 7.0.0 decks: zero DLPNO, zero GPU-banned keywords, zero Calc_Hess true
    for orca_name in (
        "01_orca7_revdsd_opt.inp",
        "02_orca7_revdsd_numfreq.inp",
        "03_orca7_ccsdt_f12_cp5.inp",
        "04_orca7_nbo7.inp",
    ):
        deck = (out_dir / orca_name).read_text(encoding="utf-8")
        assert "DLPNO" not in deck.upper()
        assert "CALC_HESS" not in deck.upper()
        assert "GPU" not in deck.upper()
        assert "* xyz 0 1" in deck

    assert "VeryTightOpt" in (out_dir / "01_orca7_revdsd_opt.inp").read_text(encoding="utf-8")
    assert "NumFreq" in (out_dir / "02_orca7_revdsd_numfreq.inp").read_text(encoding="utf-8")
    assert "CCSD(T)-F12/RI" in (out_dir / "03_orca7_ccsdt_f12_cp5.inp").read_text(encoding="utf-8")
    nbo_deck = (out_dir / "04_orca7_nbo7.inp").read_text(encoding="utf-8")
    assert "NBOKEYLIST" in nbo_deck and "BNDIDX ARCHIVE FILE=nbo_job" in nbo_deck

    # Verify Psi4 SAPT script syntax, monomer split separator, and JSON output
    psi4_src = (out_dir / "05_psi4_sapt2p3dmp2.py").read_text(encoding="utf-8")
    compile(psi4_src, "05_psi4_sapt2p3dmp2.py", "exec")
    assert "  --" in psi4_src
    assert "sapt2+(3)dmp2/jun-cc-pvtz" in psi4_src
    assert "sapt_decomposition.json" in psi4_src

    # Verify Multiwfn batch commands and PySCF Molden script
    mwfn_txt = (out_dir / "06_multiwfn_qtaim_igmh.txt").read_text(encoding="utf-8")
    assert "1-2\n3-5\n" in mwfn_txt
    pyscf_src = (out_dir / "06_pyscf_export_molden.py").read_text(encoding="utf-8")
    compile(pyscf_src, "06_pyscf_export_molden.py", "exec")
    assert "complex.molden" in pyscf_src

    # Verify collaborator Pickett bundle JSON
    pickett = json.loads((out_dir / "07_collaborator_pickett_bundle.json").read_text(encoding="utf-8"))
    assert pickett["hill_formula"] == "CH2OS"
    assert pickett["rotational_constants_mhz"] == rot
    assert pickett["input_xyz_sha256"] == hashlib.sha256((out_dir / "input.xyz").read_bytes()).hexdigest()

    # Verify handoff.json schema and exact files_sha256 digests
    handoff = json.loads((out_dir / "handoff.json").read_text(encoding="utf-8"))
    assert handoff["schema"] == HANDOFF_SCHEMA_V2
    assert set(handoff["files_sha256"].keys()) == expected_members - {"handoff.json"}
    for fname, expected_hex in handoff["files_sha256"].items():
        actual_hex = hashlib.sha256((out_dir / fname).read_bytes()).hexdigest()
        assert actual_hex == expected_hex, f"SHA-256 mismatch for {fname}"

    # Verify ZIP archive, sidecar .sha256, and staging LATEST_STAGED.json
    zip_path = Path(result["zip_path"])
    sha_path = Path(result["sha256_path"])
    assert zip_path.is_file()
    assert sha_path.is_file()
    actual_zip_sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    assert actual_zip_sha == result["archive_sha256"]
    assert sha_path.read_text(encoding="utf-8").startswith(f"{actual_zip_sha}  {zip_path.name}")

    with zipfile.ZipFile(zip_path, "r") as zf:
        assert set(zf.namelist()) == expected_members
        for member in expected_members:
            assert b"\r" not in zf.read(member)

    staged_zip = Path(result["staged_zip_path"])
    staged_sha = Path(result["staged_sha256_path"])
    latest_path = Path(result["latest_staged_path"])
    assert staged_zip.is_file()
    assert staged_sha.is_file()
    assert latest_path.is_file()
    latest = json.loads(latest_path.read_text(encoding="utf-8"))
    assert latest["slot_id"] == "S01_H2_OCS"
    assert latest["archive_sha256"] == actual_zip_sha
    assert (staging_root / "S01_H2_OCS" / latest["bundle_relpath"]).resolve() == staged_zip.resolve()


def test_build_escalation_packet_fail_closed_validation(tmp_path: Path) -> None:
    with pytest.raises(EscalationPacketError, match="Invalid slot_id"):
        build_escalation_packet(
            H2_OCS_XYZ,
            slot_id="INVALID_SLOT",
            target_id="H2_OCS",
            run_id="r1",
            out_dir=tmp_path / "bad_slot",
        )

    with pytest.raises(EscalationPacketError, match="Electron parity mismatch"):
        build_escalation_packet(
            H2_OCS_XYZ,
            slot_id="S01",
            target_id="H2_OCS",
            run_id="r2",
            out_dir=tmp_path / "bad_parity",
            charge=0,
            multiplicity=2,
        )

    with pytest.raises(EscalationPacketError, match="2 non-covalent fragments"):
        build_escalation_packet(
            OCS_MONOMER_XYZ,
            slot_id="S01",
            target_id="OCS",
            run_id="r3",
            out_dir=tmp_path / "bad_monomer",
        )

    pii_xyz = H2_OCS_XYZ.replace("H2...OCS", "student@example.edu H2...OCS")
    with pytest.raises(EscalationPacketError, match="hygiene failure"):
        build_escalation_packet(
            pii_xyz,
            slot_id="S01",
            target_id="H2_OCS",
            run_id="r4",
            out_dir=tmp_path / "bad_pii",
        )


def test_build_escalation_packet_cli_json_exit_zero(tmp_path: Path) -> None:
    xyz_file = tmp_path / "h2_ocs.xyz"
    xyz_file.write_text(H2_OCS_XYZ, encoding="utf-8", newline="\n")
    out_dir = tmp_path / "cli_out"
    staging_root = tmp_path / "cli_staging"

    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            str(REPO_ROOT / "scripts" / "build_escalation_packet.py"),
            "--xyz",
            str(xyz_file),
            "--slot-id",
            "S01_H2_OCS",
            "--target-id",
            "H2_OCS",
            "--run-id",
            "cli_run_001",
            "--out-dir",
            str(out_dir),
            "--staging-root",
            str(staging_root),
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert proc.returncode == 0, f"CLI failed:\nstdout={proc.stdout}\nstderr={proc.stderr}"
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["hill_formula"] == "CH2OS"
    assert Path(payload["zip_path"]).is_file()
    assert Path(payload["latest_staged_path"]).is_file()


def test_voila_gui_escalation_packet_button_stages_zip_and_renders_green_status(tmp_path: Path) -> None:
    with _scoped_env(
        COCHEM_ARTIFACT_DIR=str(tmp_path / "artifacts"),
        COCHEM_CONFIG=str(tmp_path / "absent-registry.json"),
        COCHEM_STUDENT_AUTO_REMOTE_CHECK="0",
    ), _scoped_cwd(tmp_path):
        from ui.voila_layout import cochem_gui

        gui = cochem_gui.create_gui()
        assert hasattr(gui, "xyz_input")
        assert hasattr(gui, "escalation_slot_input")
        assert hasattr(gui, "escalation_run_id_input")
        assert hasattr(gui, "btn_build_escalation_packet")
        assert hasattr(gui, "escalation_packet_status")

        gui.xyz_input.value = H2_OCS_XYZ
        gui.escalation_slot_input.value = "S01_H2_OCS"
        gui.escalation_run_id_input.value = "gui_escalation_001"
        gui.btn_build_escalation_packet.click()

        status_html = gui.escalation_packet_status.value
        assert "#16a34a" in status_html
        assert "Escalation Packet Generated" in status_html
        assert "CH2OS" in status_html
        assert "01_orca7_revdsd_opt.inp" in status_html
        assert "05_psi4_sapt2p3dmp2.py" in status_html
        assert "07_collaborator_pickett_bundle.json" in status_html

        latest_pointer = tmp_path / "staging" / "S01_H2_OCS" / "LATEST_STAGED.json"
        assert latest_pointer.is_file()
        pointer_doc = json.loads(latest_pointer.read_text(encoding="utf-8"))
        staged_zip = tmp_path / "staging" / "S01_H2_OCS" / pointer_doc["bundle_relpath"]
        assert staged_zip.is_file()
