"""Pipeline 6.0.0 Finished + Failed Run Hook, Integrity Preflight & Dual Drive/Portal Upload.

Pure Python standard-library module powering:
- `scripts/cochem_run_hook.py` (subprocess wrapper around `orca`, `xtb`, `crest`, `mlff`,
  `pyscf`, `spcat`, `spfit` capturing BOTH exit==0 `finished` AND non-zero/timeout/OOM/
  SCF-fail/Signal-6/EXIT_407..409 `failed`/`timeout` runs)
- `scripts/cochem_drive_upload.py` (dual zero-secret upload transport: local Drive-mount
  atomic append-only staging + signed GAS Portal relay HTTP POST `apiStudentCureUploadRunReceipt`
  <=16 MiB + automatic `.cochem/upload_queue/` offline retry spool & `flush`).

Enforces:
- Matrix `2026.12.21-v6.0.0-plus-invariant`, `COCHEM_GCP_COMPUTE_FROZEN=1`, ORCA `7.0.0` (`PZ81`)
- FERPA zero-PII / zero-secret hygiene across receipts, diagnosis, and archived text files
- Deterministic stripping of binary / giant scratch artifacts (`.gbw`, `.chk`, `.exe`, `.tmp`, etc.)
- Hard `<= 16 MiB` archive cap (`MAX_ARCHIVE_BYTES = 16 * 1024 * 1024`)
- Pure LF (`\n`, 0 CR bytes) JSON outputs.
"""

from __future__ import annotations

import base64
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any
from urllib import error as urllib_error
from urllib import request as urllib_request
from urllib.parse import urlsplit
import zipfile

from cochem_base.portal_binding import PortalBindingError, TEAM_ID_RE, assert_zero_pii_and_secrets

SCHEMA_RUN_RECEIPT_V1: str = "cochem.run-receipt/1"
SCHEMA_FAILURE_DIAGNOSIS_V1: str = "cochem.failure-diagnosis/1"
SCHEMA_STAGING_POINTER_V1: str = "cochem.drive-staging-pointer/1"
SCHEMA_UPLOAD_SPOOL_V1: str = "cochem.upload-spool-entry/1"
PIPELINE_MATRIX_ID: str = "2026.12.21-v6.0.0-plus-invariant"

MAX_ARCHIVE_BYTES: int = 16 * 1024 * 1024  # 16 MiB hard cap
SUPPORTED_ENGINES: frozenset[str] = frozenset(
    {"orca", "xtb", "crest", "mlff", "pyscf", "spcat", "spfit"}
)
STRIPPED_BINARY_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".gbw",
        ".chk",
        ".fchk",
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".tmp",
        ".scfp",
        ".scfr",
        ".densities",
        ".ges",
        ".qro",
        ".uno",
        ".bin",
        ".o",
        ".a",
        ".pyc",
    }
)
_BINARY_MAGIC_PREFIXES: tuple[bytes, ...] = (
    b"\x7fELF",  # ELF
    b"MZ",       # Windows PE/EXE
    b"\xcf\xfa\xed\xfe",  # Mach-O
    b"\xfe\xed\xfa\xcf",  # Mach-O
)

_RUN_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_RE_ORCA_VERSION = re.compile(r"Program Version\s+([0-9]+\.[0-9]+\.[0-9]+)")
_RE_BANG_LINE = re.compile(r"^\s*(?:\|\s*\d+>\s*)?!(.*)$")
_RE_DLPNO_TOKEN = re.compile(r"\bDLPNO(?:-[A-Z0-9()+_-]+)?\b", re.IGNORECASE)
_RE_GPU_BLOCK = re.compile(r"^\s*(?:\|\s*\d+>\s*)?%gpu\b", re.IGNORECASE)
_RE_GPU_KEYWORD = re.compile(r"(?:^|\s)GPU(?:\s|$)", re.IGNORECASE)
_RE_GPU_BANNED = re.compile(r"\b(r2SCAN-3c|wB97X-V)\b", re.IGNORECASE)
_RE_OUT_CHARGE = re.compile(r"Total Charge\s+Charge\s+\.\.\.\.\s+(-?\d+)")
_RE_OUT_MULT = re.compile(r"Multiplicity\s+Mult\s+\.\.\.\.\s+(\d+)")
_RE_XYZ_HEADER = re.compile(r"^\s*(?:\|\s*\d+>\s*)?\*\s*(xyz|xyzfile)\s+(-?\d+)\s+(\d+)", re.IGNORECASE)
_RE_COORD_LINE = re.compile(
    r"^\s*(?:\|\s*\d+>\s*)?([A-Za-z]{1,2})(:)?\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s*$"
)
_RE_MONOMER_LEG = re.compile(r"(?:^|[\\/._-])(?:leg|run|monomer)_[AB](?:$|[\\/._-])", re.IGNORECASE)
_RE_DIMER_LEG = re.compile(r"(?:^|[\\/._-])(?:leg|run)_AB(?:$|[\\/._-])", re.IGNORECASE)

_RE_SCF_FAIL = re.compile(
    r"(?:SCF NOT CONVERGED|wavefunction IS NOT CONVERGED|error termination in SCF|did not converge)",
    re.IGNORECASE,
)
_RE_OOM_SIG6 = re.compile(
    r"(?:SIGABRT|signal\s*6\b|exit\s*(?:code|status)\s*[:=]?\s*(?:6|134|137)\b|SIGKILL|"
    r"out of memory|std::bad_alloc|cannot allocate memory|core dumped)",
    re.IGNORECASE,
)
_RE_TIMEOUT = re.compile(
    r"(?:timed\s*out|TIMEOUT|exit\s*(?:code|status)\s*[:=]?\s*124\b|SIGTERM|walltime limit)",
    re.IGNORECASE,
)
_RE_BASIS_METHOD_ERR = re.compile(
    r"(?:UNKNOWN KEYWORD|INPUT ERROR|UNRECOGNIZED.*BASIS|Basis set .* not found|EXIT\s*40[89])",
    re.IGNORECASE,
)

_PII_SCRUB_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("EMAIL", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("A_NUMBER", re.compile(r"(?<![A-Za-z0-9])[Aa]\d{8}(?![A-Za-z0-9])")),
    ("SSN", re.compile(r"(?<![A-Za-z0-9])\d{3}-\d{2}-\d{4}(?![A-Za-z0-9])")),
    ("GITHUB_TOKEN", re.compile(r"(?<![A-Za-z0-9])(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}(?![A-Za-z0-9])")),
    ("GITHUB_PAT", re.compile(r"(?<![A-Za-z0-9])github_pat_[A-Za-z0-9_]{20,}(?![A-Za-z0-9])")),
    ("API_SK_KEY", re.compile(r"(?<![A-Za-z0-9])sk-(?:proj-)?[A-Za-z0-9_-]{20,}(?![A-Za-z0-9])")),
    ("AWS_KEY", re.compile(r"(?<![A-Za-z0-9])AKIA[0-9A-Z]{16}(?![A-Za-z0-9])")),
    ("GOOGLE_KEY", re.compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{20,}(?![A-Za-z0-9])")),
    ("PRIVATE_KEY_PEM", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----")),
)

_COACHING_BY_CODE: dict[str, str] = {
    "SCF_NOT_CONVERGED": (
        "SCF failed to converge. Check interatomic distances for clashes, enable SlowConv/KDIIS "
        "with DefGrid3, and confirm neutral singlet charge/multiplicity."
    ),
    "OOM_OR_SIGNAL_6": (
        "OOM or Signal 6 (SIGABRT/SIGKILL). Reduce %maxcore per rank and %pal nprocs, verify "
        "scratch space, and ensure host-guard memory limits are respected."
    ),
    "TIMEOUT": (
        "Run hit walltime timeout. Split 6D PES slices into smaller batches or verify convergence tolerances."
    ),
    "WRONG_COMPOUND": (
        "EXIT 407 / WRONG_COMPOUND: Hill formula, charge, multiplicity, or dimer leg_AB atom count "
        "mismatched your assigned TargetCard.json. Rebuild the starting XYZ before rerunning."
    ),
    "BASIS_OR_METHOD_MISMATCH": (
        "Method/basis guardrail violated (EXIT 408 DLPNO banned on VdW dimers, EXIT 409 GPU-banned "
        "r2SCAN-3c/wB97X-V, or unrecognized basis keyword)."
    ),
    "MISSING_TERMINATION_MARKER": (
        "Missing normal termination marker ('ORCA TERMINATED NORMALLY'). Inspect stderr tail for crash cause."
    ),
    "NONZERO_EXIT": (
        "Calculation exited with a non-zero return code. Review stderr_tail and input deck syntax."
    ),
}

_STALL_TAG_BY_CODE: dict[str, str] = {
    "WRONG_COMPOUND": "COMPOUND_MISMATCH",
    "BASIS_OR_METHOD_MISMATCH": "METHOD_OR_BASIS_DEFECT",
    "SCF_NOT_CONVERGED": "FAILED_RUN_48H",
    "OOM_OR_SIGNAL_6": "FAILED_RUN_48H",
    "TIMEOUT": "FAILED_RUN_48H",
    "MISSING_TERMINATION_MARKER": "FAILED_RUN_48H",
    "NONZERO_EXIT": "FAILED_RUN_48H",
}


class RunHookError(ValueError):
    """Raised on invalid hook arguments, FERPA zero-PII violations, or archive size limit breaches."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _write_pure_lf_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise RunHookError(f"Refusing to overwrite symlink: {path}")
    text = (json.dumps(payload, indent=2, sort_keys=True) + "\n").replace("\r\n", "\n").replace("\r", "\n")
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        tmp.write_bytes(text.encode("utf-8"))
        tmp.replace(path)
    finally:
        if tmp.exists():
            tmp.unlink()


def compute_hill_formula(elements: Sequence[str] | Mapping[str, int]) -> str:
    """Compute canonical Hill molecular formula (C first, then H if C present, else alphabetical)."""
    if isinstance(elements, Mapping):
        counts = Counter({str(k).capitalize(): int(v) for k, v in elements.items() if int(v) > 0})
    else:
        counts = Counter(str(e).capitalize() for e in elements if str(e).strip())
    if not counts:
        return ""
    order: list[str] = []
    if "C" in counts:
        order.append("C")
        if "H" in counts:
            order.append("H")
        order.extend(sorted(el for el in counts if el not in {"C", "H"}))
    else:
        order.extend(sorted(counts))
    return "".join(f"{el}{counts[el] if counts[el] > 1 else ''}" for el in order)


def scrub_text_pii_and_secrets(text: str) -> tuple[str, list[str]]:
    """Deterministically scrub any accidental PII or credentials from text logs before upload."""
    redactions: list[str] = []
    cleaned = text
    for label, pat in _PII_SCRUB_PATTERNS:
        if pat.search(cleaned):
            cleaned = pat.sub(f"[REDACTED_{label}]", cleaned)
            redactions.append(label)
    return cleaned, redactions


def _extract_target_expectations(target_card: Mapping[str, Any], target_id: str | None = None) -> dict[str, Any]:
    guardrail: Mapping[str, Any] | None = None
    targets = target_card.get("targets")
    if isinstance(targets, list) and targets:
        chosen = None
        if target_id:
            for item in targets:
                if isinstance(item, Mapping) and str(item.get("target_id", "")).lower() == target_id.lower():
                    chosen = item
                    break
        if chosen is None and isinstance(targets[0], Mapping):
            chosen = targets[0]
        if chosen is not None and isinstance(chosen.get("complex_guardrails"), Mapping):
            guardrail = chosen["complex_guardrails"]
    if guardrail is None and isinstance(target_card.get("monomer_guardrails"), Mapping):
        guardrail = target_card["monomer_guardrails"]
    if guardrail is None:
        return {}
    return {
        "hill_formula": str(guardrail.get("hill_formula") or ""),
        "charge": int(guardrail.get("charge", 0)),
        "multiplicity": int(guardrail.get("multiplicity", 1)),
        "n_atoms_total": int(guardrail["n_atoms_total"]) if guardrail.get("n_atoms_total") is not None else None,
    }


def _parse_stoichiometry_from_text(text: str) -> dict[str, Any]:
    lines = text.splitlines()
    charge: int | None = None
    mult: int | None = None
    real_els: list[str] = []
    ghost_els: list[str] = []

    in_out = False
    out_real: list[str] = []
    out_ghost: list[str] = []
    for line in lines:
        mc = _RE_OUT_CHARGE.search(line)
        if mc:
            charge = int(mc.group(1))
        mm = _RE_OUT_MULT.search(line)
        if mm:
            mult = int(mm.group(1))
        if "CARTESIAN COORDINATES (ANGSTROEM)" in line:
            in_out = True
            out_real, out_ghost = [], []
            continue
        if in_out:
            st = line.strip()
            if not st:
                if out_real or out_ghost:
                    in_out = False
                continue
            if set(st) <= {"-"}:
                continue
            m = _RE_COORD_LINE.match(line)
            if m:
                (out_ghost if m.group(2) == ":" else out_real).append(m.group(1).capitalize())
            elif out_real or out_ghost:
                in_out = False
    if out_real or out_ghost:
        real_els, ghost_els = out_real, out_ghost
    else:
        in_inp = False
        for line in lines:
            mh = _RE_XYZ_HEADER.match(line)
            if mh:
                if charge is None:
                    charge = int(mh.group(2))
                if mult is None:
                    mult = int(mh.group(3))
                if mh.group(1).lower() == "xyz":
                    in_inp = True
                    real_els, ghost_els = [], []
                continue
            if in_inp:
                st = re.sub(r"^\|\s*\d+>\s*", "", line).strip()
                if st == "*" or st.lower() == "end":
                    in_inp = False
                    continue
                m = _RE_COORD_LINE.match(line)
                if m:
                    (ghost_els if m.group(2) == ":" else real_els).append(m.group(1).capitalize())

    return {
        "charge": charge,
        "multiplicity": mult,
        "n_real_atoms": len(real_els),
        "n_ghost_atoms": len(ghost_els),
        "hill_formula": compute_hill_formula(real_els) if real_els else None,
    }


def run_preflight_and_diagnose(
    *,
    engine: str,
    work_dir: Path,
    exit_code: int,
    timed_out: bool = False,
    stdout_text: str = "",
    stderr_text: str = "",
    target_card: Mapping[str, Any] | None = None,
    target_id: str | None = None,
    primary_output_path: Path | None = None,
    is_vdw_dimer: bool = True,
) -> tuple[str, dict[str, Any] | None, list[str]]:
    """Run deterministic local pre-upload integrity check & emit optional `FAILURE_DIAGNOSIS.json`."""
    eng = engine.strip().lower()
    warnings: list[str] = []
    codes: list[str] = []
    exit_override: int | None = None

    def _add(code: str) -> None:
        if code not in codes:
            codes.append(code)

    combined_text = stdout_text + "\n" + stderr_text
    inspected_path = primary_output_path
    if inspected_path is None and work_dir.is_dir():
        for pat in ("*leg_AB*.out", "*.out", "*.log", "*.inp", "*.fit"):
            hits = sorted(work_dir.glob(pat))
            if hits:
                inspected_path = hits[0]
                break
    if inspected_path is not None and inspected_path.is_file():
        file_text = inspected_path.read_text(encoding="utf-8", errors="replace")
        combined_text = file_text + "\n" + combined_text
    else:
        file_text = ""

    lines = combined_text.splitlines()
    bang_cmds: list[str] = []
    for ln in lines:
        mb = _RE_BANG_LINE.match(ln)
        if mb:
            cmd = mb.group(1).split("#", 1)[0].strip()
            if cmd:
                bang_cmds.append(cmd)
    all_bang = " ".join(bang_cmds)

    # ORCA 7.0.0 PZ81 vs 6.1.1 VWN5 drift warning
    orca_ver: str | None = None
    m_ver = _RE_ORCA_VERSION.search(combined_text)
    if m_ver:
        orca_ver = m_ver.group(1)
        if int(orca_ver.split(".", 1)[0]) < 7:
            warnings.append(
                f"ORCA {orca_ver} detected (VWN5 default); Pipeline 6.0.0 mandates ORCA 7.0.0 (PZ81)."
            )

    # EXIT 408: DLPNO ban on VdW dimers
    if eng == "orca" and is_vdw_dimer and _RE_DLPNO_TOKEN.search(all_bang):
        exit_override = 408
        _add("BASIS_OR_METHOD_MISMATCH")

    # EXIT 409: ORCA GPU-banned keywords (r2SCAN-3c / wB97X-V)
    gpu_requested = any(_RE_GPU_BLOCK.match(ln) for ln in lines) or bool(_RE_GPU_KEYWORD.search(all_bang))
    if eng == "orca" and gpu_requested and _RE_GPU_BANNED.search(all_bang):
        if exit_override is None:
            exit_override = 409
        _add("BASIS_OR_METHOD_MISMATCH")

    # Explicit EXIT_407..409 return codes
    if exit_code == 407:
        exit_override = 407
        _add("WRONG_COMPOUND")
    elif exit_code == 408:
        exit_override = 408
        _add("BASIS_OR_METHOD_MISMATCH")
    elif exit_code == 409:
        exit_override = 409
        _add("BASIS_OR_METHOD_MISMATCH")

    # TargetCard formula/charge/mult & leg_AB vs leg_A monomer-scrape trap
    stoich = _parse_stoichiometry_from_text(combined_text)
    if target_card is not None:
        exp = _extract_target_expectations(target_card, target_id=target_id)
        exp_hill = exp.get("hill_formula")
        if exp_hill and stoich["hill_formula"] and stoich["hill_formula"] != exp_hill:
            if exit_override is None:
                exit_override = 407
            _add("WRONG_COMPOUND")
        if stoich["charge"] is not None and "charge" in exp and stoich["charge"] != exp["charge"]:
            if exit_override is None:
                exit_override = 407
            _add("WRONG_COMPOUND")
        if stoich["multiplicity"] is not None and "multiplicity" in exp and stoich["multiplicity"] != exp["multiplicity"]:
            if exit_override is None:
                exit_override = 407
            _add("WRONG_COMPOUND")

    if eng == "orca" and is_vdw_dimer and inspected_path is not None:
        fname = inspected_path.name
        pname = inspected_path.parent.name if inspected_path.parent else ""
        if _RE_MONOMER_LEG.search(fname) or (_RE_MONOMER_LEG.search(pname) and not _RE_DIMER_LEG.search(fname)):
            _add("WRONG_COMPOUND")
        elif stoich["n_ghost_atoms"] > 0:
            _add("WRONG_COMPOUND")

    # Timeout / OOM / Signal 6 / SCF / Basis errors
    if timed_out or exit_code == 124 or _RE_TIMEOUT.search(combined_text):
        _add("TIMEOUT")
    if exit_code in {6, 134, 137, -6, -9} or _RE_OOM_SIG6.search(combined_text):
        _add("OOM_OR_SIGNAL_6")
    if _RE_SCF_FAIL.search(combined_text):
        _add("SCF_NOT_CONVERGED")
    if _RE_BASIS_METHOD_ERR.search(combined_text):
        _add("BASIS_OR_METHOD_MISMATCH")
    if eng == "orca" and file_text and "ORCA TERMINATED NORMALLY" not in file_text:
        _add("MISSING_TERMINATION_MARKER")
    if exit_code != 0 and not codes:
        _add("NONZERO_EXIT")

    if not codes:
        return ("WARN" if warnings else "PASS"), None, warnings

    priority = (
        "WRONG_COMPOUND",
        "BASIS_OR_METHOD_MISMATCH",
        "OOM_OR_SIGNAL_6",
        "TIMEOUT",
        "SCF_NOT_CONVERGED",
        "MISSING_TERMINATION_MARKER",
        "NONZERO_EXIT",
    )
    primary = next((c for c in priority if c in codes), codes[0])
    alert_kind = _STALL_TAG_BY_CODE.get(primary, "FAILED_RUN_48H")
    diagnosis: dict[str, Any] = {
        "schema": SCHEMA_FAILURE_DIAGNOSIS_V1,
        "matrix_id": PIPELINE_MATRIX_ID,
        "created_utc": _utc_now(),
        "engine": eng,
        "orca_version_detected": orca_ver,
        "exit_code": int(exit_code),
        "exit_code_override": exit_override,
        "primary_code": primary,
        "diagnosis_codes": list(codes),
        "alert_kind": alert_kind,
        "stall_triage_tags": sorted({_STALL_TAG_BY_CODE.get(c, "FAILED_RUN_48H") for c in codes}),
        "coaching_actions": [_COACHING_BY_CODE[c] for c in codes if c in _COACHING_BY_CODE],
        "warnings": warnings,
        "stoichiometry": stoich,
    }
    assert_zero_pii_and_secrets(diagnosis)
    return "FAIL", diagnosis, warnings


def _is_binary_file(path: Path) -> bool:
    if path.suffix.lower() in STRIPPED_BINARY_EXTENSIONS:
        return True
    try:
        head = path.read_bytes()[:4096]
    except OSError:
        return True
    if any(head.startswith(magic) for magic in _BINARY_MAGIC_PREFIXES):
        return True
    return b"\x00" in head


def build_stripped_run_archive(
    *,
    work_dir: Path,
    archive_path: Path,
    receipt: Mapping[str, Any],
    diagnosis: Mapping[str, Any] | None = None,
    max_bytes: int = MAX_ARCHIVE_BYTES,
) -> dict[str, Any]:
    """Package text/JSON/scientific outputs into a binary-stripped, PII-scrubbed <=16 MiB ZIP."""
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    stripped_files: list[str] = []
    included_sha256s: dict[str, str] = {}
    redaction_counts: dict[str, list[str]] = {}

    with zipfile.ZipFile(archive_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        if work_dir.is_dir():
            for item in sorted(work_dir.rglob("*")):
                if not item.is_file() or item.is_symlink():
                    continue
                rel = item.relative_to(work_dir).as_posix()
                if rel in {"run_receipt.json", "FAILURE_DIAGNOSIS.json"}:
                    continue
                if item.resolve() == archive_path.resolve():
                    continue
                if _is_binary_file(item):
                    stripped_files.append(rel)
                    continue
                raw_text = item.read_text(encoding="utf-8", errors="replace")
                cleaned_text, redactions = scrub_text_pii_and_secrets(raw_text)
                if redactions:
                    redaction_counts[rel] = redactions
                cleaned_bytes = cleaned_text.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")
                included_sha256s[rel] = hashlib.sha256(cleaned_bytes).hexdigest()
                zf.writestr(rel, cleaned_bytes)

        receipt_bytes = (json.dumps(receipt, indent=2, sort_keys=True) + "\n").encode("utf-8")
        zf.writestr("run_receipt.json", receipt_bytes)
        included_sha256s["run_receipt.json"] = hashlib.sha256(receipt_bytes).hexdigest()

        if diagnosis is not None:
            diag_bytes = (json.dumps(diagnosis, indent=2, sort_keys=True) + "\n").encode("utf-8")
            zf.writestr("FAILURE_DIAGNOSIS.json", diag_bytes)
            included_sha256s["FAILURE_DIAGNOSIS.json"] = hashlib.sha256(diag_bytes).hexdigest()

    raw_zip = archive_path.read_bytes()
    if len(raw_zip) > max_bytes:
        archive_path.unlink(missing_ok=True)
        raise RunHookError(
            f"Run archive size ({len(raw_zip)} bytes) exceeds hard 16 MiB cap ({max_bytes} bytes)."
        )
    zip_sha = hashlib.sha256(raw_zip).hexdigest()
    return {
        "archive_path": str(archive_path),
        "archive_sha256": zip_sha,
        "archive_sha8": zip_sha[:8],
        "archive_bytes": len(raw_zip),
        "stripped_binaries": stripped_files,
        "file_sha256s": included_sha256s,
        "pii_redactions": redaction_counts,
    }


def _validate_slot_and_run(slot_id: str, run_id: str) -> None:
    if not isinstance(slot_id, str) or not TEAM_ID_RE.fullmatch(slot_id):
        raise RunHookError(f"Invalid slot_id/team_id {slot_id!r}.")
    if not isinstance(run_id, str) or not _RUN_ID_RE.fullmatch(run_id):
        raise RunHookError(f"Invalid run_id {run_id!r}.")


def stage_run_to_drive_mount(
    *,
    staging_root: Path | str,
    slot_id: str,
    run_id: str,
    archive_path: Path | str,
    receipt: Mapping[str, Any],
    diagnosis: Mapping[str, Any] | None = None,
    utc_stamp: str | None = None,
) -> dict[str, Any]:
    """Append-only atomic write to `<staging_root>/<SLOT>/runs/<run_id>/` + `LATEST_STAGED.json`."""
    _validate_slot_and_run(slot_id, run_id)
    assert_zero_pii_and_secrets(receipt)
    if diagnosis is not None:
        assert_zero_pii_and_secrets(diagnosis)

    src_zip = Path(archive_path).resolve()
    if not src_zip.is_file() or src_zip.is_symlink():
        raise RunHookError(f"Archive ZIP not found: {src_zip}")
    raw_zip = src_zip.read_bytes()
    if len(raw_zip) > MAX_ARCHIVE_BYTES:
        raise RunHookError(f"Archive exceeds 16 MiB cap: {len(raw_zip)} bytes.")

    zip_sha = hashlib.sha256(raw_zip).hexdigest()
    sha8 = zip_sha[:8]
    stamp = utc_stamp or _utc_stamp()

    root = Path(staging_root).resolve()
    if not root.exists():
        raise OSError(f"Drive staging root is currently unavailable: {root}")

    slot_dir = root / slot_id
    run_dir = slot_dir / "runs" / run_id
    if run_dir.exists():
        run_dir = slot_dir / "runs" / f"{run_id}_{stamp}_{sha8}"
    run_dir.mkdir(parents=True, exist_ok=True)

    bundle_name = f"{stamp}_{run_id}_{sha8}.zip"
    dest_zip = run_dir / bundle_name
    dest_sidecar = run_dir / f"{bundle_name}.sha256"
    dest_zip.write_bytes(raw_zip)
    dest_sidecar.write_bytes(f"{zip_sha}  {bundle_name}\n".encode("utf-8"))

    _write_pure_lf_json(run_dir / "run_receipt.json", receipt)
    if diagnosis is not None:
        _write_pure_lf_json(run_dir / "FAILURE_DIAGNOSIS.json", diagnosis)

    pointer: dict[str, Any] = {
        "schema": SCHEMA_STAGING_POINTER_V1,
        "matrix_id": PIPELINE_MATRIX_ID,
        "course_id": str(receipt.get("course_id") or "CHEM490CDR"),
        "term": str(receipt.get("term") or "2027SP"),
        "slot_id": slot_id,
        "run_id": run_id,
        "status": str(receipt.get("status") or "failed"),
        "outcome": str(receipt.get("outcome") or "FAILED"),
        "oracle_status": str(receipt.get("oracle_status") or "FAIL"),
        "failure_code": receipt.get("failure_code"),
        "staged_at_utc": _utc_now(),
        "run_dir_relpath": run_dir.relative_to(slot_dir).as_posix(),
        "bundle_relpath": dest_zip.relative_to(slot_dir).as_posix(),
        "sidecar_relpath": dest_sidecar.relative_to(slot_dir).as_posix(),
        "archive_sha256": zip_sha,
        "archive_sha8": sha8,
        "archive_bytes": len(raw_zip),
        "append_only": True,
    }
    assert_zero_pii_and_secrets(pointer)
    pointer_path = slot_dir / "LATEST_STAGED.json"
    _write_pure_lf_json(pointer_path, pointer)
    return {
        "ok": True,
        "transport": "drive_mount",
        "run_dir": str(run_dir),
        "bundle_path": str(dest_zip),
        "sidecar_path": str(dest_sidecar),
        "pointer_path": str(pointer_path),
        "pointer": pointer,
    }


def post_signed_portal_receipt(
    *,
    portal_url: str,
    receipt: Mapping[str, Any],
    archive_path: Path | str,
    diagnosis: Mapping[str, Any] | None = None,
    hmac_secret: str | None = None,
    timeout_s: float = 20.0,
) -> dict[str, Any]:
    """POST `apiStudentCureUploadRunReceipt` payload (<=16 MiB) to GAS Portal relay."""
    parsed = urlsplit(portal_url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if host == "script.google.com" or host.endswith(".script.google.com"):
        raise RunHookError(
            "GAS_DOPOST_RELAY_UNSUPPORTED: Direct HTTP POST to script.google.com is unsupported because "
            "Google Apps Script doPost(e) intentionally ignores e.postData. Upload your Escalation Packet ZIP "
            "via the CU Chemistry Feedback Portal browser uploader (apiStudentCureUploadRunReceipt), "
            "or stage locally with --staging-root / GitHub Actions artifact mirror."
        )
    if parsed.scheme.lower() != "https" and host not in {"127.0.0.1", "localhost"}:
        raise RunHookError(f"Portal relay URL must use https:// (got {portal_url!r}).")
    if parsed.username or parsed.password:
        raise RunHookError("Portal relay URL must not embed credentials.")

    assert_zero_pii_and_secrets(receipt)
    if diagnosis is not None:
        assert_zero_pii_and_secrets(diagnosis)

    raw_zip = Path(archive_path).read_bytes()
    if len(raw_zip) > MAX_ARCHIVE_BYTES:
        raise RunHookError(f"Archive exceeds 16 MiB cap: {len(raw_zip)} bytes.")
    zip_sha = hashlib.sha256(raw_zip).hexdigest()

    body_dict: dict[str, Any] = {
        "action": "apiStudentCureUploadRunReceipt",
        "schema": SCHEMA_RUN_RECEIPT_V1,
        "course_id": str(receipt.get("course_id") or "CHEM490CDR"),
        "term": str(receipt.get("term") or "2027SP"),
        "slot_id": str(receipt.get("slot_id") or ""),
        "run_id": str(receipt.get("run_id") or ""),
        "run_receipt": dict(receipt),
        "failure_diagnosis": dict(diagnosis) if diagnosis is not None else None,
        "archive_filename": Path(archive_path).name,
        "archive_sha256": zip_sha,
        "archive_bytes": len(raw_zip),
        "archive_b64": base64.b64encode(raw_zip).decode("ascii"),
    }
    body_bytes = json.dumps(body_dict, sort_keys=True, separators=(",", ":")).encode("utf-8")

    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "X-CoChem-Action": "apiStudentCureUploadRunReceipt",
        "X-CoChem-Archive-SHA256": zip_sha,
    }
    if hmac_secret:
        sig = hmac.new(hmac_secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()
        headers["X-CoChem-Signature-SHA256"] = sig

    req = urllib_request.Request(portal_url, data=body_bytes, headers=headers, method="POST")
    try:
        with urllib_request.urlopen(req, timeout=timeout_s) as resp:
            status_code = int(getattr(resp, "status", 200))
            resp_raw = resp.read().decode("utf-8", errors="replace")
    except (urllib_error.URLError, TimeoutError, OSError) as exc:
        raise OSError(f"Portal relay HTTP POST failed: {exc}") from exc

    if status_code < 200 or status_code >= 300:
        raise OSError(f"Portal relay HTTP POST returned status {status_code}: {resp_raw[:300]}")
    try:
        parsed_resp = json.loads(resp_raw) if resp_raw.strip() else {"ok": True}
    except json.JSONDecodeError:
        parsed_resp = {"ok": True, "raw": resp_raw[:300]}
    return {
        "ok": True,
        "transport": "portal_http",
        "status_code": status_code,
        "response": parsed_resp,
    }


def spool_offline_upload(
    *,
    spool_dir: Path | str,
    receipt: Mapping[str, Any],
    archive_path: Path | str,
    diagnosis: Mapping[str, Any] | None = None,
    staging_root: Path | str | None = None,
    portal_url: str | None = None,
    error_reason: str = "",
) -> Path:
    """Persist failed upload to `.cochem/upload_queue/` so no finished/failed run drops silently."""
    qdir = Path(spool_dir).resolve()
    qdir.mkdir(parents=True, exist_ok=True)
    src_zip = Path(archive_path).resolve()
    raw_zip = src_zip.read_bytes()
    sha8 = hashlib.sha256(raw_zip).hexdigest()[:8]
    stamp = _utc_stamp()
    run_id = str(receipt.get("run_id") or "run")
    base = f"{stamp}_{run_id}_{sha8}"

    spooled_zip = qdir / f"{base}.zip"
    shutil.copy2(src_zip, spooled_zip)

    entry: dict[str, Any] = {
        "schema": SCHEMA_UPLOAD_SPOOL_V1,
        "queued_at_utc": _utc_now(),
        "run_id": run_id,
        "slot_id": str(receipt.get("slot_id") or ""),
        "archive_filename": spooled_zip.name,
        "archive_sha256": hashlib.sha256(raw_zip).hexdigest(),
        "receipt": dict(receipt),
        "diagnosis": dict(diagnosis) if diagnosis is not None else None,
        "staging_root": str(staging_root) if staging_root else None,
        "portal_url": portal_url,
        "last_error": error_reason[:400],
        "attempts": 1,
    }
    assert_zero_pii_and_secrets(entry)
    spool_json = qdir / f"{base}.spool.json"
    _write_pure_lf_json(spool_json, entry)
    return spool_json


def upload_run_bundle(
    *,
    receipt: Mapping[str, Any],
    archive_path: Path | str,
    diagnosis: Mapping[str, Any] | None = None,
    staging_root: Path | str | None = None,
    portal_url: str | None = None,
    hmac_secret: str | None = None,
    spool_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Attempt Drive-mount staging and/or Portal HTTP POST; spool automatically on failure."""
    slot_id = str(receipt.get("slot_id") or "")
    run_id = str(receipt.get("run_id") or "")
    results: dict[str, Any] = {"drive_mount": None, "portal_http": None, "spooled_path": None}
    errors: list[str] = []

    if staging_root is not None:
        try:
            results["drive_mount"] = stage_run_to_drive_mount(
                staging_root=staging_root,
                slot_id=slot_id,
                run_id=run_id,
                archive_path=archive_path,
                receipt=receipt,
                diagnosis=diagnosis,
            )
        except OSError as exc:
            errors.append(f"drive_mount: {exc}")

    if portal_url:
        try:
            results["portal_http"] = post_signed_portal_receipt(
                portal_url=portal_url,
                receipt=receipt,
                archive_path=archive_path,
                diagnosis=diagnosis,
                hmac_secret=hmac_secret,
            )
        except OSError as exc:
            errors.append(f"portal_http: {exc}")

    if errors:
        qdir = Path(spool_dir) if spool_dir is not None else (Path.cwd() / ".cochem" / "upload_queue")
        sp = spool_offline_upload(
            spool_dir=qdir,
            receipt=receipt,
            archive_path=archive_path,
            diagnosis=diagnosis,
            staging_root=staging_root if results["drive_mount"] is None else None,
            portal_url=portal_url if results["portal_http"] is None else None,
            error_reason="; ".join(errors),
        )
        results["spooled_path"] = str(sp)
        results["ok"] = False
        results["errors"] = errors
        return results

    results["ok"] = True
    results["errors"] = []
    return results


def flush_upload_queue(
    *,
    spool_dir: Path | str,
    staging_root: Path | str | None = None,
    portal_url: str | None = None,
    hmac_secret: str | None = None,
) -> dict[str, Any]:
    """Retry every `.spool.json` in `.cochem/upload_queue/` and delete only on confirmed delivery."""
    qdir = Path(spool_dir).resolve()
    if not qdir.is_dir():
        return {"ok": True, "flushed": 0, "remaining": 0, "items": []}

    flushed = 0
    remaining = 0
    items: list[dict[str, Any]] = []

    for sp_path in sorted(qdir.glob("*.spool.json")):
        entry = json.loads(sp_path.read_text(encoding="utf-8"))
        zip_path = qdir / str(entry["archive_filename"])
        if not zip_path.is_file():
            remaining += 1
            items.append({"spool": sp_path.name, "ok": False, "error": "missing archive zip"})
            continue

        target_staging = staging_root if staging_root is not None else entry.get("staging_root")
        target_portal = portal_url if portal_url is not None else entry.get("portal_url")
        delivery_errors: list[str] = []

        if target_staging:
            try:
                stage_run_to_drive_mount(
                    staging_root=target_staging,
                    slot_id=str(entry["slot_id"]),
                    run_id=str(entry["run_id"]),
                    archive_path=zip_path,
                    receipt=entry["receipt"],
                    diagnosis=entry.get("diagnosis"),
                )
            except (OSError, RunHookError) as exc:
                delivery_errors.append(f"drive_mount: {exc}")

        if target_portal:
            try:
                post_signed_portal_receipt(
                    portal_url=str(target_portal),
                    receipt=entry["receipt"],
                    archive_path=zip_path,
                    diagnosis=entry.get("diagnosis"),
                    hmac_secret=hmac_secret,
                )
            except (OSError, RunHookError) as exc:
                delivery_errors.append(f"portal_http: {exc}")

        if not delivery_errors:
            sp_path.unlink(missing_ok=True)
            zip_path.unlink(missing_ok=True)
            flushed += 1
            items.append({"spool": sp_path.name, "ok": True})
        else:
            entry["attempts"] = int(entry.get("attempts", 1)) + 1
            entry["last_error"] = "; ".join(delivery_errors)[:400]
            _write_pure_lf_json(sp_path, entry)
            remaining += 1
            items.append({"spool": sp_path.name, "ok": False, "errors": delivery_errors})

    return {
        "ok": remaining == 0,
        "flushed": flushed,
        "remaining": remaining,
        "items": items,
    }


def execute_wrapped_calculation(
    *,
    command: Sequence[str],
    engine: str,
    slot_id: str,
    target_id: str,
    run_id: str,
    work_dir: Path | str,
    course_id: str = "CHEM490CDR",
    term: str = "2027SP",
    tier: str = "T2_DFT",
    grid_dim: str = "4D",
    target_card_path: Path | str | None = None,
    staging_root: Path | str | None = None,
    portal_url: str | None = None,
    hmac_secret: str | None = None,
    spool_dir: Path | str | None = None,
    timeout_s: float = 3600.0,
    is_vdw_dimer: bool = True,
) -> dict[str, Any]:
    """Execute a calculation subprocess, validate finished/failed outputs, archive <=16 MiB, and upload/spool."""
    eng = engine.strip().lower()
    if eng not in SUPPORTED_ENGINES:
        raise RunHookError(f"Unsupported engine {engine!r}; expected one of {sorted(SUPPORTED_ENGINES)}.")
    _validate_slot_and_run(slot_id, run_id)

    wdir = Path(work_dir).resolve()
    wdir.mkdir(parents=True, exist_ok=True)

    target_card: dict[str, Any] | None = None
    if target_card_path is not None:
        tc_path = Path(target_card_path).resolve()
        target_card = json.loads(tc_path.read_text(encoding="utf-8"))

    t0 = time.perf_counter()
    exit_code = 0
    timed_out = False
    stdout_text = ""
    stderr_text = ""
    try:
        proc = subprocess.run(
            [str(c) for c in command],
            cwd=str(wdir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=False,
        )
        exit_code = int(proc.returncode)
        stdout_text = proc.stdout or ""
        stderr_text = proc.stderr or ""
    except subprocess.TimeoutExpired as exc:
        exit_code = 124
        timed_out = True
        stdout_text = (exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or ""))
        stderr_text = (exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or ""))
    walltime_s = round(time.perf_counter() - t0, 4)

    cleaned_stdout, _ = scrub_text_pii_and_secrets(stdout_text)
    cleaned_stderr, _ = scrub_text_pii_and_secrets(stderr_text)
    if cleaned_stdout:
        (wdir / "hook_stdout.log").write_bytes(cleaned_stdout.replace("\r\n", "\n").encode("utf-8"))
    if cleaned_stderr:
        (wdir / "hook_stderr.log").write_bytes(cleaned_stderr.replace("\r\n", "\n").encode("utf-8"))

    oracle_status, diagnosis, warnings = run_preflight_and_diagnose(
        engine=eng,
        work_dir=wdir,
        exit_code=exit_code,
        timed_out=timed_out,
        stdout_text=cleaned_stdout,
        stderr_text=cleaned_stderr,
        target_card=target_card,
        target_id=target_id,
        is_vdw_dimer=is_vdw_dimer,
    )

    if timed_out:
        status = "timeout"
        outcome = "TIMEOUT"
    elif exit_code == 0 and diagnosis is None:
        status = "finished"
        outcome = "FINISHED"
    else:
        status = "failed"
        outcome = "FAILED"

    receipt: dict[str, Any] = {
        "schema": SCHEMA_RUN_RECEIPT_V1,
        "matrix_id": PIPELINE_MATRIX_ID,
        "created_utc": _utc_now(),
        "course_id": course_id,
        "term": term,
        "slot_id": slot_id,
        "target_id": target_id,
        "run_id": run_id,
        "engine": eng,
        "tier": tier,
        "grid_dim": grid_dim,
        "status": status,
        "outcome": outcome,
        "exit_code": int(exit_code),
        "timed_out": bool(timed_out),
        "walltime_seconds": walltime_s,
        "oracle_status": oracle_status,
        "failure_code": diagnosis["primary_code"] if diagnosis else None,
        "diagnosis_codes": diagnosis["diagnosis_codes"] if diagnosis else [],
        "warnings": warnings,
        "archive_sha256": None,
        "archive_sha8": None,
        "archive_bytes": 0,
        "file_sha256s": {},
    }
    assert_zero_pii_and_secrets(receipt)

    archive_path = wdir / f"{run_id}_bundle.zip"
    # Build preliminary archive, stamp file_sha256s, then re-seal archive with final receipt
    arch_info = build_stripped_run_archive(
        work_dir=wdir,
        archive_path=archive_path,
        receipt=receipt,
        diagnosis=diagnosis,
    )
    receipt["archive_sha256"] = arch_info["archive_sha256"]
    receipt["archive_sha8"] = arch_info["archive_sha8"]
    receipt["archive_bytes"] = arch_info["archive_bytes"]
    receipt["file_sha256s"] = arch_info["file_sha256s"]

    _write_pure_lf_json(wdir / "run_receipt.json", receipt)
    if diagnosis is not None:
        _write_pure_lf_json(wdir / "FAILURE_DIAGNOSIS.json", diagnosis)

    upload_result: dict[str, Any] | None = None
    if staging_root is not None or portal_url:
        upload_result = upload_run_bundle(
            receipt=receipt,
            archive_path=archive_path,
            diagnosis=diagnosis,
            staging_root=staging_root,
            portal_url=portal_url,
            hmac_secret=hmac_secret,
            spool_dir=spool_dir or (wdir / ".cochem" / "upload_queue"),
        )

    return {
        "ok": status == "finished",
        "receipt": receipt,
        "diagnosis": diagnosis,
        "archive": arch_info,
        "upload": upload_result,
    }


__all__ = [
    "MAX_ARCHIVE_BYTES",
    "PIPELINE_MATRIX_ID",
    "RunHookError",
    "SCHEMA_FAILURE_DIAGNOSIS_V1",
    "SCHEMA_RUN_RECEIPT_V1",
    "SCHEMA_STAGING_POINTER_V1",
    "SCHEMA_UPLOAD_SPOOL_V1",
    "STRIPPED_BINARY_EXTENSIONS",
    "SUPPORTED_ENGINES",
    "build_stripped_run_archive",
    "compute_hill_formula",
    "execute_wrapped_calculation",
    "flush_upload_queue",
    "post_signed_portal_receipt",
    "run_preflight_and_diagnose",
    "scrub_text_pii_and_secrets",
    "spool_offline_upload",
    "stage_run_to_drive_mount",
    "upload_run_bundle",
]
