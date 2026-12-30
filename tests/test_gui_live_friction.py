"""Zero-mock (OWN-118) verification suite for the 7 live GUI UX friction fixes (T-W5-02)."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
from typing import Iterator, Optional

import ipywidgets as widgets
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
for _entry in (str(SRC_ROOT), str(REPO_ROOT)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

H2_OCS_XYZ = """\
5
H2...OCS T-shaped van der Waals complex (R=3.62 A)
H   0.370000   3.620000   0.000000
H  -0.370000   3.620000   0.000000
O   0.000000   0.000000  -1.158000
C   0.000000   0.000000   0.000000
S   0.000000   0.000000   1.561000
"""

HCOOH_OCS_XYZ = """\
8
HCOOH...OCS dimer (Angstrom)
C  -2.200000   0.000000   0.000000
O  -1.600000   1.060000   0.000000
O  -3.540000  -0.080000   0.000000
H  -1.750000  -1.000000   0.000000
H  -3.840000   0.840000   0.000000
O   1.800000   0.000000  -1.158000
C   1.800000   0.000000   0.000000
S   1.800000   0.000000   1.561000
"""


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


def _create_isolated_gui(tmp_path: Path):
    from ui.voila_layout import cochem_gui

    view = cochem_gui.create_gui()
    return view, view.gui


def _collect_html_values(root: widgets.Widget) -> list[str]:
    values: list[str] = []
    stack = [root]
    while stack:
        node = stack.pop()
        if isinstance(node, widgets.HTML):
            values.append(node.value)
        stack.extend(getattr(node, "children", ()))
    return values


def test_fix1_save_geometry_details_accepts_inline_xyz_and_persists_roundtrip(tmp_path: Path) -> None:
    """Fix 1: Inline-pasted XYZ registers a canonical SHA-256 StudentInputs record and restores cleanly."""
    art_dir = tmp_path / "artifacts"
    with _scoped_env(
        COCHEM_ARTIFACT_DIR=str(art_dir),
        COCHEM_CONFIG=str(tmp_path / "absent-registry.json"),
        COCHEM_STUDENT_AUTO_SETUP="0",
        COCHEM_STUDENT_AUTO_REMOTE_CHECK="0",
    ):
        _, gui = _create_isolated_gui(tmp_path)

        # Empty editor + no upload still emits the alert
        gui.matrix_geometry.value = ""
        gui._save_student_input_details()
        assert "Upload and select your XYZ before saving its details." in gui.student_upload_status.value
        assert "role='alert'" in gui.student_upload_status.value

        # Paste inline H2...OCS XYZ, set label/role/fragments/charge/multiplicity, save
        gui.matrix_geometry.value = H2_OCS_XYZ
        gui.student_input_label.value = "S01_H2_OCS_inline"
        gui.student_input_role.value = "complex"
        gui.charge_input.value = 0
        gui.multiplicity_input.value = 1
        gui.student_fragment_atoms.value = "1,2;3,4,5"
        gui._save_student_input_details()

        status_html = gui.student_upload_status.value
        assert "role='status'" in status_html
        assert "S01_H2_OCS_inline" in status_html
        selected_key = gui.student_geometry_choice.value
        assert selected_key in gui._student_uploads
        record = gui._student_uploads[selected_key]
        assert record["origin"] == "inline_editor_draft"
        assert record["atom_count"] == 5
        assert record["fragments"] == [[0, 1], [2, 3, 4]]

        frame_path = Path(record["path"])
        manifest_path = frame_path.parent / "input-manifest.json"
        assert frame_path.name == "canonical-frame.xyz"
        assert frame_path.is_file()
        assert manifest_path.is_file()
        assert hashlib.sha256(frame_path.read_bytes()).hexdigest() == record["sha256"]
        assert gui.module_artifact.value == str(frame_path)
        assert gui.btn_module_run.disabled is False

        # Re-open a fresh GUI against the same artifact dir and verify _restore_student_inputs restores it
        _, gui2 = _create_isolated_gui(tmp_path)
        assert selected_key in gui2._student_uploads
        restored = gui2._student_uploads[selected_key]
        assert restored["label"] == "S01_H2_OCS_inline"
        assert restored["origin"] == "inline_editor_draft"
        assert restored["fragments"] == [[0, 1], [2, 3, 4]]


def test_fix2_find_installed_engines_reports_open_source_and_escalation_guidance(tmp_path: Path) -> None:
    """Fix 2: _auto_detect reports open-source binaries in green and explains Escalation Packager for ORCA."""
    temp_bin_dir = tmp_path / "path_bins"
    temp_bin_dir.mkdir()
    suffix = ".exe" if os.name == "nt" else ""
    for tool in ("xtb", "crest", "spcat", "spfit"):
        exe = temp_bin_dir / f"{tool}{suffix}"
        exe.write_bytes(b"#!/bin/sh\n")
        exe.chmod(exe.stat().st_mode | stat.S_IEXEC)

    with _scoped_env(
        COCHEM_ARTIFACT_DIR=str(tmp_path / "artifacts"),
        COCHEM_CONFIG=str(tmp_path / "absent-registry.json"),
        COCHEM_STUDENT_AUTO_SETUP="0",
        COCHEM_STUDENT_AUTO_REMOTE_CHECK="0",
        PATH=str(temp_bin_dir),
    ):
        _, gui = _create_isolated_gui(tmp_path)
        gui.btn_detect_bins.click()
        out = gui.local_setup_output.value
        assert "Open-source engines ready in PATH:" in out
        for tool in ("xtb", "crest", "spcat", "spfit"):
            assert tool in out
        assert "color:green" in out
        assert "Escalation Packager" in out
        assert "ORCA 7.0.0" in out
        assert "No binaries found in system PATH." not in out


def test_fix3_run_geometry_analysis_guard_and_disabled_state(tmp_path: Path) -> None:
    """Fix 3: btn_module_run starts disabled when module_artifact is empty and guards direct clicks."""
    with _scoped_env(
        COCHEM_ARTIFACT_DIR=str(tmp_path / "artifacts"),
        COCHEM_CONFIG=str(tmp_path / "absent-registry.json"),
        COCHEM_STUDENT_AUTO_SETUP="0",
        COCHEM_STUDENT_AUTO_REMOTE_CHECK="0",
    ):
        _, gui = _create_isolated_gui(tmp_path)
        assert gui.module_artifact.value == ""
        assert gui.btn_module_run.disabled is True

        # Even if invoked directly, _run_module_geometry returns a friendly status instead of failing
        gui._run_module_geometry()
        assert "role='status'" in gui.module_handoff_status.value
        assert "Save geometry details in Step 3" in gui.module_handoff_status.value
        assert "Module operation failed" not in gui.module_handoff_status.value

        # Setting module_artifact enables the button; clearing disables it again
        sample_path = tmp_path / "sample.xyz"
        sample_path.write_text(H2_OCS_XYZ, encoding="utf-8", newline="\n")
        gui.module_artifact.value = str(sample_path)
        assert gui.btn_module_run.disabled is False
        gui.module_artifact.value = ""
        assert gui.btn_module_run.disabled is True


def test_fix4_3d_viewer_dimer_framing_zoom_and_overflow_hidden(tmp_path: Path) -> None:
    """Fix 4: 3D viewer adds zoom(0.85) after zoomTo() and enforces max-width:100% + overflow-x:hidden."""
    with _scoped_env(
        COCHEM_ARTIFACT_DIR=str(tmp_path / "artifacts"),
        COCHEM_CONFIG=str(tmp_path / "absent-registry.json"),
        COCHEM_STUDENT_AUTO_SETUP="0",
        COCHEM_STUDENT_AUTO_REMOTE_CHECK="0",
    ):
        _, gui = _create_isolated_gui(tmp_path)
        gui.matrix_geometry.value = H2_OCS_XYZ

        rendered = gui._last_viewer_html
        assert rendered, "Expected 3D viewer HTML to be rendered for H2...OCS dimer"
        zoom_to_idx = rendered.find("viewer.zoomTo();")
        zoom_pad_idx = rendered.find("viewer.zoom(0.85);")
        assert zoom_to_idx != -1 and zoom_pad_idx > zoom_to_idx
        assert "max-width:100%" in rendered or "max-width: 100%" in rendered
        assert "overflow-x:hidden" in rendered or "overflow-x: hidden" in rendered
        assert gui.viewer_output.layout.overflow == "hidden"
        assert gui.inputs_viewer_output.layout.overflow == "hidden"


def test_fix5_atomic_engine_dropdown_sync_rapid_switches(tmp_path: Path) -> None:
    """Fix 5: Rapid XTB <-> PYSCF switches keep tier, method, basis, and button description atomic."""
    with _scoped_env(
        COCHEM_ARTIFACT_DIR=str(tmp_path / "artifacts"),
        COCHEM_CONFIG=str(tmp_path / "absent-registry.json"),
        COCHEM_STUDENT_AUTO_SETUP="0",
        COCHEM_STUDENT_AUTO_REMOTE_CHECK="0",
    ):
        _, gui = _create_isolated_gui(tmp_path)
        for _ in range(4):
            gui.matrix_engine.value = "PYSCF"
            assert gui.matrix_tier.value == "T2"
            assert gui.matrix_method.value == "HF/STO-3G"
            assert gui.matrix_basis.value == "STO-3G"
            assert gui.btn_execute.description == "Run PySCF single point"

            gui.matrix_engine.value = "XTB"
            assert gui.matrix_tier.value == "T1"
            assert gui.matrix_method.value == "GFN2-xTB"
            assert gui.matrix_basis.value == "built-in"
            assert gui.btn_execute.description in {"Optimize geometry", "Calculate energy", "Run xTB optimization"}

        # Switching to None resets cleanly to T4 instead of Tier 0 MLFF
        gui.matrix_engine.value = None
        assert gui.matrix_tier.value == "T4"
        assert gui.btn_execute.description == "Select a calculation engine"


def test_fix6_target_card_quick_loader_prefills_and_forwards_to_escalation_packager(tmp_path: Path) -> None:
    """Fix 6: TargetCard Quick-Loader populates S01/S02 from disk, pre-fills fields, and forwards path."""
    with _scoped_env(
        COCHEM_ARTIFACT_DIR=str(tmp_path / "artifacts"),
        COCHEM_CONFIG=str(tmp_path / "absent-registry.json"),
        COCHEM_STUDENT_AUTO_SETUP="0",
        COCHEM_STUDENT_AUTO_REMOTE_CHECK="0",
    ), _scoped_cwd(tmp_path):
        view, gui = _create_isolated_gui(tmp_path)
        assert gui.target_card_quick_loader_box is not None
        assert gui.target_card_quick_loader_box in gui.tab_builder.children[0].children

        option_paths = [Path(val).name for _, val in gui.target_card_selector.options]
        assert "S01_H2_OCS_TargetCard.json" in option_paths
        assert "S02_HCOOH_OCS_TargetCard.json" in option_paths

        # Load S01 TargetCard
        s01_val = next(val for _, val in gui.target_card_selector.options if val.endswith("S01_H2_OCS_TargetCard.json"))
        gui.target_card_selector.value = s01_val
        gui.btn_load_target_card.click()

        assert gui.student_input_label.value == "S01_H2_OCS"
        assert gui.student_fragment_atoms.value == "1,2;3,4,5"
        assert gui.charge_input.value == 0
        assert gui.multiplicity_input.value == 1
        assert gui.escalation_slot_input.value == "S01_H2_OCS"
        assert gui._selected_target_card_path == (REPO_ROOT / "targets" / "S01_H2_OCS_TargetCard.json").resolve()
        assert "CH2OS" in gui.target_card_summary.value
        assert "1,2;3,4,5" in gui.target_card_summary.value

        # Step 4 Escalation Packager forwards the loaded S01 TargetCard and blocks wrong compound (HCOOH...OCS)
        view.xyz_input.value = HCOOH_OCS_XYZ
        view.escalation_run_id_input.value = "tc_wrong_compound_001"
        view.btn_build_escalation_packet.click()
        assert gui._last_escalation_packet is None
        assert "Target card guardrail mismatch" in view.escalation_packet_status.value

        # With authentic H2...OCS geometry, Escalation Packager succeeds
        view.xyz_input.value = H2_OCS_XYZ
        view.escalation_run_id_input.value = "tc_valid_s01_001"
        view.btn_build_escalation_packet.click()
        assert gui._last_escalation_packet is not None
        assert "#16a34a" in view.escalation_packet_status.value

        # Switch to S02 TargetCard and verify 8-atom split
        s02_val = next(val for _, val in gui.target_card_selector.options if val.endswith("S02_HCOOH_OCS_TargetCard.json"))
        gui.target_card_selector.value = s02_val
        gui.btn_load_target_card.click()
        assert gui.student_input_label.value == "S02_HCOOH_OCS"
        assert gui.student_fragment_atoms.value == "1,2,3,4,5;6,7,8"
        assert gui.escalation_slot_input.value == "S02_HCOOH_OCS"
        assert "C2H2O3S" in gui.target_card_summary.value


def test_fix7_prepare_download_feedback_and_step1_step2_wording(tmp_path: Path) -> None:
    """Fix 7: Prepare calculation download always gives visible feedback; Step 1 & Step 2 wording updated."""
    with _scoped_env(
        COCHEM_ARTIFACT_DIR=str(tmp_path / "artifacts"),
        COCHEM_CONFIG=str(tmp_path / "absent-registry.json"),
        COCHEM_STUDENT_AUTO_SETUP="0",
        COCHEM_STUDENT_AUTO_REMOTE_CHECK="0",
    ):
        _, gui = _create_isolated_gui(tmp_path)

        # Verify local_files_status & local_files_download are rendered right next to btn_save_local_files
        calc_section = next(
            child for child in gui.view_modules.children
            if hasattr(child, "children") and gui.btn_save_local_files in getattr(child, "children", ())
        )
        siblings = list(calc_section.children)
        btn_idx = siblings.index(gui.btn_save_local_files)
        assert siblings[btn_idx + 1] is gui.local_files_status
        assert siblings[btn_idx + 2] is gui.local_files_download

        # Calling _save_retained_local_files with no viewed local record emits immediate visible status
        gui._viewed_local_record_id = None
        gui._save_retained_local_files()
        assert "Run or reopen a local calculation first to prepare its download archive." in gui.local_files_status.value
        assert "role='status'" in gui.local_files_status.value

        # Step 2 hint wording updated
        step2_html = "\n".join(_collect_html_values(gui.view_inputs))
        assert "Check charge and spin in 3 · Run assigned calculation." in step2_html
        assert "Check charge and spin in Calculations." not in step2_html

        # Step 1 gh_setup_box wording clarified while keeping 'github-actions' dropdown value intact
        gh_html = "\n".join(_collect_html_values(gui.gh_setup_box))
        assert "Spring 2027 CHEM 490CDR" in gh_html
        assert "Escalation Packager" in gh_html
        assert "ORCA 7.0.0" in gh_html
        env_values = [val for _, val in gui.calc_env_dropdown.options]
        assert "github-actions" in env_values
