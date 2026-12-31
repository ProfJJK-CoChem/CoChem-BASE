"""Zero-mock tests for scripts/cochem_run_hook.py, scripts/cochem_drive_upload.py, and run_hook.py."""

from __future__ import annotations

import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import zipfile

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
HOOK_CLI = REPO_ROOT / "scripts" / "cochem_run_hook.py"
UPLOAD_CLI = REPO_ROOT / "scripts" / "cochem_drive_upload.py"
S01_CARD = REPO_ROOT / "targets" / "S01_H2_OCS_TargetCard.json"

if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from cochem_base.run_hook import (
    MAX_ARCHIVE_BYTES,
    SCHEMA_FAILURE_DIAGNOSIS_V1,
    SCHEMA_RUN_RECEIPT_V1,
    RunHookError,
    build_stripped_run_archive,
    execute_wrapped_calculation,
    flush_upload_queue,
)

VALID_ORCA7_LOG = """\
Program Version 7.0.0 - RELEASE
| 1> ! revDSD-PBEP86-D4/2021 PZ81 def2-TZVPPD def2-TZVPPD/C def2/J RIJCOSX VeryTightSCF DefGrid3
| 2> * xyz 0 1
Total Charge           Charge          ....    0
Multiplicity           Mult            ....    1
CARTESIAN COORDINATES (ANGSTROEM)
---------------------------------
  O      0.000000    0.000000   -1.157000
  C      0.000000    0.000000    0.000000
  S      0.000000    0.000000    1.561000
  H      3.200000    0.000000    0.370000
  H      3.200000    0.000000   -0.370000
FINAL SINGLE POINT ENERGY     -512.712345678901
Contact: researcher@cumberland.edu ID A00123456
****ORCA TERMINATED NORMALLY****
"""


def _start_local_portal_server(received: list[dict], expected_secret: str) -> tuple[ThreadingHTTPServer, str]:
    class PortalRelayHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length)
            sig = self.headers.get("X-CoChem-Signature-SHA256", "")
            expected_sig = hmac.new(expected_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
            payload = json.loads(raw_body.decode("utf-8"))
            received.append(
                {
                    "action": payload.get("action"),
                    "slot_id": payload.get("slot_id"),
                    "run_id": payload.get("run_id"),
                    "outcome": payload.get("run_receipt", {}).get("outcome"),
                    "signature_valid": hmac.compare_digest(sig, expected_sig),
                    "archive_bytes": payload.get("archive_bytes"),
                }
            )
            resp = json.dumps({"ok": True, "accepted": True}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

        def log_message(self, format: str, *args) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), PortalRelayHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}/apiStudentCureUploadRunReceipt"


def test_finished_orca7_run_strips_binaries_scrubs_pii_and_stages(tmp_path: Path) -> None:
    work_dir = tmp_path / "run_AB"
    work_dir.mkdir()
    staging_root = tmp_path / "staging"
    staging_root.mkdir()

    # Create valid ORCA 7.0.0 output plus prohibited binaries (.gbw, .chk, .exe)
    (work_dir / "leg_AB.out").write_text(VALID_ORCA7_LOG, encoding="utf-8", newline="\n")
    (work_dir / "orbitals.gbw").write_bytes(b"\x00\x01\x02BINARY_GBW")
    (work_dir / "wavefn.chk").write_bytes(b"\x00\x01\x02BINARY_CHK")
    (work_dir / "helper.exe").write_bytes(b"MZ\x90\x00EXECUTABLE")

    received: list[dict] = []
    secret = "portal-test-signing-key-2027"
    server, portal_url = _start_local_portal_server(received, secret)
    try:
        res = execute_wrapped_calculation(
            command=[sys.executable, "-c", "print('ORCA wrapper ok')"],
            engine="orca",
            slot_id="S01",
            target_id="h2-ocs",
            run_id="run_ok_001",
            work_dir=work_dir,
            target_card_path=S01_CARD,
            staging_root=staging_root,
            portal_url=portal_url,
            hmac_secret=secret,
        )
    finally:
        server.shutdown()
        server.server_close()

    assert res["ok"] is True
    rec = res["receipt"]
    assert rec["schema"] == SCHEMA_RUN_RECEIPT_V1
    assert rec["status"] == "finished"
    assert rec["outcome"] == "FINISHED"
    assert rec["oracle_status"] == "PASS"
    assert res["diagnosis"] is None

    # Binaries stripped & PII scrubbed inside archive ZIP
    stripped = set(res["archive"]["stripped_binaries"])
    assert {"orbitals.gbw", "wavefn.chk", "helper.exe"} <= stripped
    with zipfile.ZipFile(res["archive"]["archive_path"], "r") as zf:
        names = set(zf.namelist())
        assert "orbitals.gbw" not in names
        assert "wavefn.chk" not in names
        assert "helper.exe" not in names
        assert "run_receipt.json" in names
        leg_content = zf.read("leg_AB.out").decode("utf-8")
        assert "researcher@cumberland.edu" not in leg_content
        assert "A00123456" not in leg_content
        assert "[REDACTED_EMAIL]" in leg_content
        assert "[REDACTED_A_NUMBER]" in leg_content

    # Local Drive staging + LATEST_STAGED.json written with pure LF
    pointer_path = staging_root / "S01" / "LATEST_STAGED.json"
    assert pointer_path.is_file()
    assert b"\r" not in pointer_path.read_bytes()
    pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
    assert pointer["run_id"] == "run_ok_001"
    assert pointer["outcome"] == "FINISHED"

    # Portal HTTP relay received signed payload
    assert len(received) == 1
    assert received[0]["action"] == "apiStudentCureUploadRunReceipt"
    assert received[0]["signature_valid"] is True
    assert received[0]["outcome"] == "FINISHED"


def test_failed_runs_exit408_exit409_sig6_timeout_and_offline_spool_flush(tmp_path: Path) -> None:
    staging_root = tmp_path / "staging"
    staging_root.mkdir()
    spool_dir = tmp_path / ".cochem" / "upload_queue"

    # 1. EXIT 408 DLPNO ban on VdW dimer -> failed + FAILURE_DIAGNOSIS.json
    w408 = tmp_path / "w408"
    w408.mkdir()
    (w408 / "leg_AB.out").write_text(
        "Program Version 7.0.0\n| 1> ! DLPNO-CCSD(T1) TightPNO def2-TZVPPD\n****ORCA TERMINATED NORMALLY****\n",
        encoding="utf-8",
        newline="\n",
    )
    res408 = execute_wrapped_calculation(
        command=[sys.executable, "-c", "print('done')"],
        engine="orca",
        slot_id="S01",
        target_id="h2-ocs",
        run_id="run_408",
        work_dir=w408,
        staging_root=staging_root,
    )
    assert res408["ok"] is False
    assert res408["receipt"]["status"] == "failed"
    assert res408["diagnosis"]["schema"] == SCHEMA_FAILURE_DIAGNOSIS_V1
    assert res408["diagnosis"]["exit_code_override"] == 408
    assert res408["diagnosis"]["primary_code"] == "BASIS_OR_METHOD_MISMATCH"
    assert (w408 / "FAILURE_DIAGNOSIS.json").is_file()
    assert b"\r" not in (w408 / "FAILURE_DIAGNOSIS.json").read_bytes()

    # 2. EXIT 409 GPU-banned keyword (wB97X-V in %gpu)
    w409 = tmp_path / "w409"
    w409.mkdir()
    (w409 / "leg_AB.out").write_text(
        "Program Version 7.0.0\n| 1> ! wB97X-V def2-TZVPPD\n| 2> %gpu\n| 3> end\n****ORCA TERMINATED NORMALLY****\n",
        encoding="utf-8",
        newline="\n",
    )
    res409 = execute_wrapped_calculation(
        command=[sys.executable, "-c", "print('done')"],
        engine="orca",
        slot_id="S01",
        target_id="h2-ocs",
        run_id="run_409",
        work_dir=w409,
    )
    assert res409["diagnosis"]["exit_code_override"] == 409
    assert "BASIS_OR_METHOD_MISMATCH" in res409["diagnosis"]["diagnosis_codes"]

    # 3. Signal 6 / OOM + offline spooling when staging root is temporarily unmounted -> then flush via CLI!
    missing_mount = tmp_path / "unmounted_drive"
    w_oom = tmp_path / "w_oom"
    w_oom.mkdir()
    res_oom = execute_wrapped_calculation(
        command=[sys.executable, "-c", "import sys; sys.stderr.write('SIGABRT std::bad_alloc\\n'); sys.exit(134)"],
        engine="orca",
        slot_id="S02",
        target_id="hcooh-ocs",
        run_id="run_sig6_001",
        work_dir=w_oom,
        staging_root=missing_mount,
        spool_dir=spool_dir,
    )
    assert res_oom["receipt"]["status"] == "failed"
    assert res_oom["diagnosis"]["primary_code"] == "OOM_OR_SIGNAL_6"
    assert res_oom["upload"]["ok"] is False
    assert res_oom["upload"]["spooled_path"] is not None
    assert Path(res_oom["upload"]["spooled_path"]).is_file()

    # Now mount comes back online -> flush via scripts/cochem_drive_upload.py CLI
    missing_mount.mkdir()
    flush_proc = subprocess.run(
        [sys.executable, str(UPLOAD_CLI), "flush", "--spool-dir", str(spool_dir), "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert flush_proc.returncode == 0, flush_proc.stderr
    flush_payload = json.loads(flush_proc.stdout)
    assert flush_payload["ok"] is True
    assert flush_payload["flushed"] == 1
    assert flush_payload["remaining"] == 0
    assert (missing_mount / "S02" / "LATEST_STAGED.json").is_file()

    # 4. Timeout via CLI scripts/cochem_run_hook.py
    w_to = tmp_path / "w_to"
    w_to.mkdir()
    to_proc = subprocess.run(
        [
            sys.executable,
            str(HOOK_CLI),
            "--slot-id",
            "S01",
            "--target-id",
            "h2-ocs",
            "--run-id",
            "run_to_001",
            "--engine",
            "xtb",
            "--work-dir",
            str(w_to),
            "--timeout",
            "0.3",
            "--json",
            "--",
            sys.executable,
            "-c",
            "import time; time.sleep(5)",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert to_proc.returncode == 1
    to_data = json.loads(to_proc.stdout)
    assert to_data["receipt"]["status"] == "timeout"
    assert to_data["diagnosis"]["primary_code"] == "TIMEOUT"


def test_archive_size_cap_enforced_fail_closed(tmp_path: Path) -> None:
    wdir = tmp_path / "oversized"
    wdir.mkdir()
    # Write a small text file and pass an artificially tiny max_bytes cap to verify fail-closed guard
    (wdir / "sample.out").write_text("A" * 4096 + "\n", encoding="utf-8", newline="\n")
    try:
        build_stripped_run_archive(
            work_dir=wdir,
            archive_path=wdir / "cap.zip",
            receipt={"schema": SCHEMA_RUN_RECEIPT_V1, "run_id": "cap_test"},
            max_bytes=128,
        )
        raise AssertionError("Expected RunHookError for archive exceeding max_bytes")
    except RunHookError as exc:
        assert "16 MiB" in str(exc) or "exceeds" in str(exc)
    assert MAX_ARCHIVE_BYTES == 16 * 1024 * 1024


def test_run_hook_accepts_canonical_solo_slot_aliases_s01_h2_ocs_and_s02_hcooh_ocs(tmp_path: Path) -> None:
    staging_root = tmp_path / "staging"
    staging_root.mkdir()
    s02_card = REPO_ROOT / "targets" / "S02_HCOOH_OCS_TargetCard.json"

    for slot_id, target_id, card_path in (
        ("S01_H2_OCS", "h2-ocs", S01_CARD),
        ("S02_HCOOH_OCS", "hcooh-ocs", s02_card),
    ):
        wdir = tmp_path / f"work_{slot_id}"
        wdir.mkdir()
        res = execute_wrapped_calculation(
            command=[sys.executable, "-c", "print('xtb ok')"],
            engine="xtb",
            slot_id=slot_id,
            target_id=target_id,
            run_id=f"run_{slot_id.lower()}",
            work_dir=wdir,
            target_card_path=card_path,
            staging_root=staging_root,
        )
        assert res["ok"] is True
        assert res["receipt"]["slot_id"] == slot_id
        pointer_path = staging_root / slot_id / "LATEST_STAGED.json"
        assert pointer_path.is_file()
        assert b"\r" not in pointer_path.read_bytes()
        pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
        assert pointer["slot_id"] == slot_id
        assert pointer["outcome"] == "FINISHED"

    # Cross-paired invalid slot ID must fail closed
    bad_dir = tmp_path / "bad_slot"
    bad_dir.mkdir()
    try:
        execute_wrapped_calculation(
            command=[sys.executable, "-c", "print('no')"],
            engine="xtb",
            slot_id="S01_HCOOH_OCS",
            target_id="h2-ocs",
            run_id="run_bad",
            work_dir=bad_dir,
        )
        raise AssertionError("Expected RunHookError for cross-paired slot_id")
    except RunHookError as exc:
        assert "Invalid slot_id" in str(exc)


def test_flush_upload_queue_isolates_script_google_com_run_hook_error_and_flushes_loopback(tmp_path: Path) -> None:
    spool_dir = tmp_path / ".cochem" / "upload_queue"
    spool_dir.mkdir(parents=True)

    # Item 1 (sorted first): stale script.google.com spool item that triggers RunHookError
    bad_zip = spool_dir / "01_stale_gas.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("handoff.json", "{}\n")
    bad_spool = spool_dir / "01_stale_gas.spool.json"
    bad_spool.write_text(
        json.dumps(
            {
                "slot_id": "S01_H2_OCS",
                "run_id": "run_stale_gas",
                "archive_filename": bad_zip.name,
                "portal_url": "https://script.google.com/a/macros/cumberland.edu/s/AKfycbdemo/exec",
                "receipt": {
                    "schema": SCHEMA_RUN_RECEIPT_V1,
                    "course_id": "CHEM490CDR",
                    "term": "2027SP",
                    "slot_id": "S01_H2_OCS",
                    "run_id": "run_stale_gas",
                    "outcome": "FINISHED",
                },
                "attempts": 1,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )

    # Item 2 (sorted second): valid loopback portal item that MUST flush cleanly
    good_zip = spool_dir / "02_valid_loopback.zip"
    with zipfile.ZipFile(good_zip, "w") as zf:
        zf.writestr("handoff.json", "{}\n")

    received: list[dict] = []
    secret = "loopback-flush-test-secret-2027"
    server, portal_url = _start_local_portal_server(received, secret)
    try:
        good_spool = spool_dir / "02_valid_loopback.spool.json"
        good_spool.write_text(
            json.dumps(
                {
                    "slot_id": "VDW01_HCOOH_HSH",
                    "run_id": "run_valid_loopback",
                    "archive_filename": good_zip.name,
                    "portal_url": portal_url,
                    "receipt": {
                        "schema": SCHEMA_RUN_RECEIPT_V1,
                        "course_id": "CHEM490CDR",
                        "term": "2027SP",
                        "slot_id": "VDW01_HCOOH_HSH",
                        "run_id": "run_valid_loopback",
                        "outcome": "FINISHED",
                    },
                    "attempts": 1,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
            newline="\n",
        )
        res = flush_upload_queue(spool_dir=spool_dir, hmac_secret=secret)
    finally:
        server.shutdown()
        server.server_close()

    assert res["ok"] is False
    assert res["flushed"] == 1
    assert res["remaining"] == 1
    assert len(received) == 1
    assert received[0]["run_id"] == "run_valid_loopback"
    assert received[0]["signature_valid"] is True
    assert not good_spool.exists()
    assert not good_zip.exists()
    assert bad_spool.is_file()
    updated_bad = json.loads(bad_spool.read_text(encoding="utf-8"))
    assert updated_bad["attempts"] == 2
    assert "GAS_DOPOST_RELAY_UNSUPPORTED" in updated_bad["last_error"]
