"""Zero-mock verification suite for CHEM 490CDR 5-project dual-channel parity."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Iterator, Optional
import zipfile

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
SCRIPTS_ROOT = REPO_ROOT / "scripts"
TARGETS_DIR = REPO_ROOT / "targets"

for _entry in (str(SRC_ROOT), str(REPO_ROOT), str(SCRIPTS_ROOT)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

from cochem_base.escalation_packet import (
    EscalationPacketError,
    RUN_RECEIPT_SCHEMA_V1,
    STAGING_POINTER_SCHEMA_V1,
    build_escalation_packet,
    validate_slot_id,
)
from cochem_base.portal_binding import (
    PortalBindingError,
    assert_zero_pii_and_secrets,
    resolve_team_target_card,
)
from cochem_base.run_hook import RunHookError, post_signed_portal_receipt

# Authentic 8-atom HCOOH...H2S dimer (CH4O2S, Q=0, M=1)
HCOOH_HSH_XYZ = """\
8
HCOOH...H2S van der Waals dimer (Angstrom)
C  -2.200000   0.000000   0.000000
O  -1.600000   1.060000   0.000000
O  -3.540000  -0.080000   0.000000
H  -1.750000  -1.000000   0.000000
H  -3.840000   0.840000   0.000000
S   1.900000   0.000000   0.000000
H   2.850000   0.950000   0.000000
H   2.850000  -0.950000   0.000000
"""

# Authentic 5-atom H2...SO2 dimer (H2O2S, Q=0, M=1)
H2_SO2_XYZ = """\
5
H2...SO2 van der Waals dimer (Angstrom)
H   3.400000   0.370000   0.000000
H   3.400000  -0.370000   0.000000
S   0.000000   0.000000   0.000000
O   0.000000   1.236000   0.720000
O   0.000000  -1.236000   0.720000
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


def test_five_project_target_cards_schema_guardrails_and_verified_returns_ids() -> None:
    expected_cards = {
        "VDW01_HCOOH_HSH_TargetCard.json": (
            "VDW01_HCOOH_HSH",
            "hcooh-hsh",
            "CH4O2S",
            "O=CO.S",
            "NJDNOIYZZNZDAC-UHFFFAOYSA-N",
            "1wemsjb2g82z-PK0u5CNkD19_PGpJcaxJ",
            "1PAR_LhMrCQ0rZVbCqaAqKqAq02HknFUH",
            "1OmGI6-dYKRcoiJQq7zHspUd2LUBtIPAw",
        ),
        "VDW02_HCOOH_NNO_TargetCard.json": (
            "VDW02_HCOOH_NNO",
            "hcooh-nno",
            "CH2N2O3",
            "O=CO.[N-]=[N+]=O",
            "MNARCOFZPCXFDX-UHFFFAOYSA-N",
            "16JiS1E4hIGlEj9Vv_og6VOS9Sv5oduxN",
            "15wIqZiLplLqkIemByHwD9TMzjsjiAqP5",
            "1aMCdrrjRHeZ7-fqpdvXJBtKytimSYgoV",
        ),
        "VDW03_H2_SO2_TargetCard.json": (
            "VDW03_H2_SO2",
            "h2-so2",
            "H2O2S",
            "O=S=O.[H][H]",
            "ITXGKZIXDXKQJT-UHFFFAOYSA-N",
            "17ha-KI9ftv6kipbT5vhu64N_pvcugRtA",
            "1r-HZ5oCgk6NBfkvz4yB4JW0yASDqEylo",
            "15BbAfupuGK_heNmbj_lcMBaWcrN6JS92",
        ),
    }

    for fname, (slot_id, target_id, hill, smiles, inchikey, proj_id, stage_id, ret_id) in expected_cards.items():
        path = TARGETS_DIR / fname
        raw = path.read_bytes()
        assert b"\r" not in raw, f"CR byte found in {fname}"
        card = json.loads(raw.decode("utf-8"))
        assert_zero_pii_and_secrets(card)
        assert card["schema"] == "cochem.student-target-card/1"
        assert card["slot_id"] == slot_id
        assert card["team_id"] == slot_id
        assert card["target_id"] == target_id
        assert card["project_folder_id"] == proj_id
        assert card["staging_slot_id"] == stage_id
        assert card["verified_returns_id"] == ret_id
        cg = card["targets"][0]["complex_guardrails"]
        assert cg["hill_formula"] == hill
        assert cg["canonical_smiles"] == smiles
        assert cg["inchikey_full"] == inchikey
        assert cg["charge"] == 0
        assert cg["multiplicity"] == 1
        raw_text = raw.decode("utf-8")
        for forbidden in ("PW-", "HC-1", "HC-4", "OWN-118", "AETHERDESK", "Oracle MCP"):
            assert forbidden not in raw_text

    # Verify staging_slot_id and verified_returns_id stamped onto S01 and S02 while preserving existing fields
    s01 = json.loads((TARGETS_DIR / "S01_H2_OCS_TargetCard.json").read_text(encoding="utf-8"))
    s02 = json.loads((TARGETS_DIR / "S02_HCOOH_OCS_TargetCard.json").read_text(encoding="utf-8"))
    assert s01["staging_slot_id"] == "1f94X-2NKF7XkcapIsheegB6CVgpxgJOp"
    assert s01["verified_returns_id"] == "17Z4IeFqEiedSJuvS6hKEfoU67Vw2taeR"
    assert s01["slot_id"] == "S01"
    assert "legacy_lane_alias" not in s01
    assert s02["staging_slot_id"] == "1P5mtwz-RLn5pbNr9duwwUDIgY3SB6GMm"
    assert s02["verified_returns_id"] == "1dlsrpjXLnC2yaQGjcLvC0zdoMPlDvfbs"
    assert s02["slot_id"] == "S02"

    # Portal binding resolves all 5 projects + aliases cleanly (S01_LaneA aligned to VDW01_HCOOH_HSH)
    for alias, exp_formula in (
        ("VDW01_HCOOH_HSH", "CH4O2S"),
        ("VDW01", "CH4O2S"),
        ("VDW01_HCOOH-HSH", "CH4O2S"),
        ("SR3", "CH4O2S"),
        ("S01_LaneA", "CH4O2S"),
        ("VDW02_HCOOH_NNO", "CH2N2O3"),
        ("VDW02", "CH2N2O3"),
        ("SR4", "CH2N2O3"),
        ("VDW03_H2_SO2", "H2O2S"),
        ("VDW03", "H2O2S"),
        ("CS09", "H2O2S"),
        ("CS-09", "H2O2S"),
        ("S01_H2_OCS", "CH2OS"),
        ("S02_HCOOH_OCS", "C2H2O3S"),
    ):
        resolved = resolve_team_target_card(REPO_ROOT, alias)
        assert resolved["formula"] == exp_formula

    with pytest.raises(PortalBindingError):
        resolve_team_target_card(REPO_ROOT, "TEAM_00")


def test_validator_and_escalation_packet_five_project_parity_and_reject_team_00(tmp_path: Path) -> None:
    import g0_g5_490cdr_validator

    accepted = (
        ("VDW01_HCOOH_HSH", "VDW01_HCOOH_HSH"),
        ("VDW01", "VDW01_HCOOH_HSH"),
        ("VDW01_HCOOH-HSH", "VDW01_HCOOH_HSH"),
        ("SR3", "VDW01_HCOOH_HSH"),
        ("VDW02_HCOOH_NNO", "VDW02_HCOOH_NNO"),
        ("VDW02", "VDW02_HCOOH_NNO"),
        ("SR4", "VDW02_HCOOH_NNO"),
        ("VDW03_H2_SO2", "VDW03_H2_SO2"),
        ("VDW03", "VDW03_H2_SO2"),
        ("CS09", "VDW03_H2_SO2"),
        ("CS-09", "VDW03_H2_SO2"),
        ("S01_H2_OCS", "S01_H2_OCS"),
        ("S01", "S01"),
        ("S01_LaneA", "S01_LaneA"),
        ("S02_HCOOH_OCS", "S02_HCOOH_OCS"),
        ("S02", "S02"),
        ("S02_LaneB", "S02_LaneB"),
    )
    for raw_slot, expected_norm in accepted:
        assert g0_g5_490cdr_validator.normalize_slot_or_team_id(raw_slot) == expected_norm
        assert g0_g5_490cdr_validator.is_chem490cdr_slot(expected_norm) is True
        assert validate_slot_id(raw_slot) == raw_slot

    for invalid in ("TEAM_00", "VDW04", "S03", "INVALID_SLOT", ""):
        assert g0_g5_490cdr_validator.normalize_slot_or_team_id(invalid) is None
        with pytest.raises(EscalationPacketError):
            validate_slot_id(invalid)

    # Full end-to-end build + stage + G0..G5 validator pass for VDW01_HCOOH_HSH
    out_dir = tmp_path / "vdw01_out"
    staging_root = tmp_path / "staging"
    res = build_escalation_packet(
        HCOOH_HSH_XYZ,
        slot_id="VDW01_HCOOH_HSH",
        target_id="hcooh-hsh",
        run_id="b3_vdw01_001",
        out_dir=out_dir,
        staging_root=staging_root,
        charge=0,
        multiplicity=1,
        target_card_path=TARGETS_DIR / "VDW01_HCOOH_HSH_TargetCard.json",
    )
    assert res["ok"] is True
    assert res["hill_formula"] == "CH4O2S"
    assert "run_receipt.json" in res["generated_files"]

    # Check embedded run_receipt.json inside ZIP
    with zipfile.ZipFile(res["zip_path"], "r") as zf:
        assert "run_receipt.json" in zf.namelist()
        receipt = json.loads(zf.read("run_receipt.json").decode("utf-8"))
    assert_zero_pii_and_secrets(receipt)
    assert receipt["schema"] == RUN_RECEIPT_SCHEMA_V1
    assert receipt["outcome"] == "FINISHED"
    assert receipt["slot_id"] == "VDW01_HCOOH_HSH"
    assert receipt["run_id"] == "b3_vdw01_001"
    assert receipt["tier"] == "T2_WB97XV"
    assert receipt["grid_dim"] == "6D"
    assert receipt["points_done"] == 1
    assert receipt["points_total"] == 1
    assert receipt["oracle_status"] == "PENDING"

    # Verify VDW03_H2_SO2 emits exact grid_dim '4D' (never '4D/5D')
    res_vdw03 = build_escalation_packet(
        H2_SO2_XYZ,
        slot_id="VDW03_H2_SO2",
        target_id="h2-so2",
        run_id="b3_vdw03_001",
        out_dir=tmp_path / "vdw03_out",
        charge=0,
        multiplicity=1,
        target_card_path=TARGETS_DIR / "VDW03_H2_SO2_TargetCard.json",
    )
    with zipfile.ZipFile(res_vdw03["zip_path"], "r") as zf_v3:
        rec_v3 = json.loads(zf_v3.read("run_receipt.json").decode("utf-8"))
    assert rec_v3["tier"] == "T2_WB97XV"
    assert rec_v3["grid_dim"] == "4D"
    assert rec_v3["oracle_status"] == "PENDING"

    # Check unified LATEST_STAGED.json fields
    latest = json.loads(Path(res["latest_staged_path"]).read_text(encoding="utf-8"))
    assert latest["schema"] == STAGING_POINTER_SCHEMA_V1
    assert latest["slot_id"] == "VDW01_HCOOH_HSH"
    assert latest["team_id"] == "VDW01_HCOOH_HSH"
    assert latest["archive_filename"].endswith(".zip")
    assert latest["relative_path"] == latest["bundle_relpath"]
    assert latest["sha256"] == latest["archive_sha256"] == latest["bundle_sha256"] == res["archive_sha256"]

    # Validate staged VDW01_HCOOH_HSH packet across all 6 gates
    report = g0_g5_490cdr_validator.validate_490cdr_bundle(
        staging_slot_dir=staging_root / "VDW01_HCOOH_HSH",
        target_card_path=TARGETS_DIR / "VDW01_HCOOH_HSH_TargetCard.json",
    )
    assert report["passed"] is True, json.dumps(report, indent=2)
    for gate_id in ("G0", "G1", "G2", "G3", "G4", "G5"):
        assert report["gates"][gate_id]["status"] == "PASS"


def test_voila_gui_five_project_quick_loader_gap_and_step4_download_links(tmp_path: Path) -> None:
    from ui.voila_layout import cochem_gui

    with _scoped_env(
        COCHEM_ARTIFACT_DIR=str(tmp_path / "artifacts"),
        COCHEM_CONFIG=str(tmp_path / "absent-registry.json"),
        COCHEM_STUDENT_AUTO_SETUP="0",
        COCHEM_STUDENT_AUTO_REMOTE_CHECK="0",
    ), _scoped_cwd(tmp_path):
        view = cochem_gui.create_gui()
        gui = view.gui

        option_names = [Path(val).name for _, val in gui.target_card_selector.options]
        for expected_file in (
            "VDW01_HCOOH_HSH_TargetCard.json",
            "VDW02_HCOOH_NNO_TargetCard.json",
            "VDW03_H2_SO2_TargetCard.json",
            "S01_H2_OCS_TargetCard.json",
            "S02_HCOOH_OCS_TargetCard.json",
        ):
            assert expected_file in option_names

        # Verify deprecated grid_gap replaced with gap='8px' in Quick-Loader source & layout
        gui_src = (REPO_ROOT / "ui" / "voila_layout" / "cochem_gui.py").read_text(encoding="utf-8")
        assert 'grid_gap="8px"' not in gui_src
        assert "grid_gap='8px'" not in gui_src
        assert 'gap="8px"' in gui_src
        hbox = gui.target_card_quick_loader_box.children[1]
        assert not getattr(hbox.layout, "grid_gap", None)
        if hasattr(hbox.layout, "gap"):
            assert hbox.layout.gap == "8px"

        # Load VDW03 TargetCard and generate Escalation Packet -> verify download buttons & Portal link
        vdw03_val = next(
            val for _, val in gui.target_card_selector.options if val.endswith("VDW03_H2_SO2_TargetCard.json")
        )
        gui.target_card_selector.value = vdw03_val
        gui.btn_load_target_card.click()
        assert gui.escalation_slot_input.value == "VDW03_H2_SO2"

        view.xyz_input.value = H2_SO2_XYZ
        view.escalation_run_id_input.value = "b3_vdw03_gui_001"
        view.btn_build_escalation_packet.click()

        status_html = view.escalation_packet_status.value
        assert gui._last_escalation_packet is not None
        assert "href='data:application/zip;base64," in status_html
        assert "href='data:text/plain;charset=utf-8;base64," in status_html
        assert "href='data:application/json;charset=utf-8;base64," in status_html
        assert "download='LATEST_STAGED.json'" in status_html
        assert "AKfycbxueV0iKb5PWU3sLlHa7lhBvlJSHMKgREvbdWx1JpUfrICXqXYdDjsJerCr0mm57jNI-A/exec?view=learner" in status_html
        assert "Upload Run Escalation Packet" in status_html


def test_run_hook_and_drive_upload_fence_script_google_com_dopost(tmp_path: Path) -> None:
    dummy_zip = tmp_path / "run_001.zip"
    with zipfile.ZipFile(dummy_zip, "w") as zf:
        zf.writestr("handoff.json", "{}\n")
    receipt = {
        "schema": "cochem.run-receipt/1",
        "course_id": "CHEM490CDR",
        "term": "2027SP",
        "slot_id": "VDW01_HCOOH_HSH",
        "run_id": "run_001",
        "outcome": "FINISHED",
    }
    gas_url = (
        "https://script.google.com/a/macros/cumberland.edu/s/"
        "AKfycbxueV0iKb5PWU3sLlHa7lhBvlJSHMKgREvbdWx1JpUfrICXqXYdDjsJerCr0mm57jNI-A/exec"
    )
    with pytest.raises(RunHookError, match="GAS_DOPOST_RELAY_UNSUPPORTED"):
        post_signed_portal_receipt(
            portal_url=gas_url,
            receipt=receipt,
            archive_path=dummy_zip,
        )

    receipt_path = tmp_path / "run_receipt.json"
    receipt_path.write_text(json.dumps(receipt) + "\n", encoding="utf-8")
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_ROOT / "cochem_drive_upload.py"),
            "upload",
            "--receipt",
            str(receipt_path),
            "--bundle-zip",
            str(dummy_zip),
            "--portal-url",
            gas_url,
            "--json",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert proc.returncode == 2
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "GAS_DOPOST_RELAY_UNSUPPORTED" in payload["error"]


def test_validator_rejects_explicit_team_00_metadata_fail_closed(tmp_path: Path) -> None:
    import g0_g5_490cdr_validator

    h2_ocs_xyz = """\
5
H2...OCS van der Waals dimer (Angstrom)
H   3.500000   0.370000   0.000000
H   3.500000  -0.370000   0.000000
O  -1.160000   0.000000   0.000000
C   0.000000   0.000000   0.000000
S   1.560000   0.000000   0.000000
"""
    base_out = tmp_path / "s01_out"
    res = build_escalation_packet(
        h2_ocs_xyz,
        slot_id="S01_H2_OCS",
        target_id="h2-ocs",
        run_id="b3_s01_team00_001",
        out_dir=base_out,
        charge=0,
        multiplicity=1,
        target_card_path=TARGETS_DIR / "S01_H2_OCS_TargetCard.json",
    )
    assert res["ok"] is True

    # Repack ZIP keeping S01_H2_OCS in the filename while setting metadata.team_id = "TEAM_00"
    tampered_zip = tmp_path / "S01_H2_OCS_b3_team00_tampered.zip"
    with zipfile.ZipFile(res["zip_path"], "r") as zin, zipfile.ZipFile(tampered_zip, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == "handoff.json":
                manifest = json.loads(data.decode("utf-8"))
                manifest.setdefault("metadata", {})
                manifest["metadata"].pop("slot_id", None)
                manifest["metadata"]["team_id"] = "TEAM_00"
                data = (json.dumps(manifest, indent=2) + "\n").encode("utf-8")
            zout.writestr(info.filename, data)

    tampered_sha = Path(f"{tampered_zip}.sha256")
    digest = hashlib.sha256(tampered_zip.read_bytes()).hexdigest()
    tampered_sha.write_text(f"{digest}  {tampered_zip.name}\n", encoding="utf-8")

    report = g0_g5_490cdr_validator.validate_490cdr_bundle(
        bundle_zip=tampered_zip,
        sidecar_path=tampered_sha,
        target_card_path=TARGETS_DIR / "S01_H2_OCS_TargetCard.json",
    )
    assert report["passed"] is False, json.dumps(report, indent=2)
    assert report["gates"]["G0"]["status"] == "PASS"
    assert report["gates"]["G1"]["status"] == "FAIL"
    assert "INVALID_SLOT_OR_TEAM_ID" in report["gates"]["G1"]["codes"]

