#!/usr/bin/env python3
"""Per-run Pickett SPCAT/SPFIT wrapper & parser emitting `cochem.run-receipt/1` JSON.

Supports both:
- Executing `spcat` or `spfit` directly (`--mode run`) with timeout and non-zero exit capture.
- Parsing finished or failed `.lin`, `.par`, `.fit`, `.cat`, `.var` outputs (`--parse-only`).

Emits a pure-LF, zero-PII `cochem.run-receipt/1` receipt ready for `cochem_run_hook.py`
Google Drive staging and `apiStudentCureUploadRunReceipt` Portal telemetry.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any, Mapping, Sequence

SCHEMA_RUN_RECEIPT_V1: str = "cochem.run-receipt/1"
PIPELINE_MATRIX_ID: str = "2026.12.21-v6.0.0-plus-invariant"
PICKETT_EXTENSIONS: tuple[str, ...] = (".lin", ".par", ".fit", ".cat", ".var", ".int")

CANONICAL_SLOT_IDS: frozenset[str] = frozenset(
    {
        "S01",
        "S02",
        "S01_H2_OCS",
        "S02_HCOOH_OCS",
    }
)
_RE_TEAM_SLOT_ID = re.compile(r"^TEAM_(?:0[1-9]|[1-9]\d)$")

_FLOAT_PAT = r"[-+]?(?:\d+\.\d*|\.\d+|\d+)(?:[EeDd][-+]?\d+)?"
_RE_MW_RMS = re.compile(r"MICROWAVE RMS\s*=\s*(" + _FLOAT_PAT + r")\s*MHz", re.IGNORECASE)
_RE_END_ITER = re.compile(
    r"END OF ITERATION\s+(\d+)\s+OLD,\s*NEW RMS ERROR\s*=\s*(" + _FLOAT_PAT + r")\s+(" + _FLOAT_PAT + r")",
    re.IGNORECASE,
)
_RE_RESIDUAL_LINE = re.compile(r"^\s*(\d+):\s+")
_RE_DIVERGING = re.compile(r"\b(?:DIVERGING|SINGULAR|REJECTED ALL|FATAL|ERROR)\b", re.IGNORECASE)
_RE_PARAM_LINE = re.compile(r"^\s*(-?\d+)\s+(" + _FLOAT_PAT + r")\s+(" + _FLOAT_PAT + r")")

_FORBIDDEN_PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("a_number", re.compile(r"(?<![A-Za-z0-9])[Aa]\d{8}(?![A-Za-z0-9])")),
    ("ssn", re.compile(r"(?<![A-Za-z0-9])\d{3}-\d{2}-\d{4}(?![A-Za-z0-9])")),
    ("token", re.compile(r"(?<![A-Za-z0-9])(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}(?![A-Za-z0-9])")),
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _to_float(raw: str) -> float:
    return float(raw.replace("D", "E").replace("d", "e"))


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_slot_id(slot_id: str) -> str:
    """Validate `--slot-id` against canonical CHEM 490CDR slots and TEAM_01..TEAM_99."""
    if not isinstance(slot_id, str):
        raise ValueError("Invalid slot_id: expected a non-empty canonical slot identifier.")
    cleaned = slot_id.strip()
    if not cleaned or cleaned != slot_id:
        raise ValueError(
            f"Invalid slot_id {slot_id!r}: empty or whitespace-padded slot identifiers are not allowed."
        )
    if cleaned in CANONICAL_SLOT_IDS or _RE_TEAM_SLOT_ID.fullmatch(cleaned):
        return cleaned
    raise ValueError(
        f"Invalid slot_id {slot_id!r}: must be one of {sorted(CANONICAL_SLOT_IDS)} or TEAM_01..TEAM_99."
    )


def _assert_zero_pii(payload: Any, *, path: str = "root") -> None:
    if isinstance(payload, Mapping):
        for k, v in payload.items():
            _assert_zero_pii(v, path=f"{path}.{k}")
    elif isinstance(payload, (list, tuple)):
        for i, item in enumerate(payload):
            _assert_zero_pii(item, path=f"{path}[{i}]")
    elif isinstance(payload, str):
        for label, pat in _FORBIDDEN_PII_PATTERNS:
            if pat.search(payload):
                raise ValueError(f"PRIVACY_PII_FORBIDDEN: FERPA zero-PII guard ({label}) detected at {path}")


def parse_fit_file(path: Path) -> dict[str, Any]:
    """Parse an SPFIT `.fit` file for RMS residual (MHz), weighted RMS, line count, and divergence."""
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    mw_rms_mhz: float | None = None
    weighted_rms: float | None = None
    iterations = 0
    diverging = False
    residual_lines = 0

    for line in lines:
        m_rms = _RE_MW_RMS.search(line)
        if m_rms:
            mw_rms_mhz = _to_float(m_rms.group(1))
        m_iter = _RE_END_ITER.search(line)
        if m_iter:
            iterations = max(iterations, int(m_iter.group(1)))
            weighted_rms = _to_float(m_iter.group(3))
        if _RE_RESIDUAL_LINE.match(line):
            residual_lines += 1
        if "DIVERGING" in line.upper() or "SINGULAR MATRIX" in line.upper():
            diverging = True

    return {
        "rms_residual_mhz": mw_rms_mhz,
        "weighted_rms_error": weighted_rms,
        "iterations": iterations,
        "fit_line_count": residual_lines,
        "diverging": diverging,
    }


def parse_cat_file(path: Path) -> dict[str, Any]:
    """Parse an SPCAT `.cat` catalog file for line count and frequency bounds (MHz)."""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    freqs: list[float] = []
    for line in lines:
        if len(line) < 13:
            continue
        freq_str = line[:13].strip()
        if not freq_str:
            continue
        try:
            freqs.append(float(freq_str))
        except ValueError:
            continue
    return {
        "cat_line_count": len(freqs),
        "freq_min_mhz": min(freqs) if freqs else None,
        "freq_max_mhz": max(freqs) if freqs else None,
    }


def parse_lin_file(path: Path) -> dict[str, Any]:
    """Parse an SPFIT `.lin` experimental line-list file for observed line count."""
    lines = [ln for ln in path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    return {"lin_line_count": len(lines)}


def parse_par_or_var_file(path: Path) -> dict[str, Any]:
    """Parse Pickett `.par` or `.var` parameter files for parameter count and A/B/C constants."""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    params: dict[int, float] = {}
    for line in lines[3:]:
        m = _RE_PARAM_LINE.match(line)
        if m:
            code = int(m.group(1))
            params[code] = _to_float(m.group(2))
    rotational_mhz: dict[str, float] = {}
    if 10000 in params:
        rotational_mhz["A"] = params[10000]
    if 20000 in params:
        rotational_mhz["B"] = params[20000]
    if 30000 in params:
        rotational_mhz["C"] = params[30000]
    return {
        "parameter_count": len(params),
        "rotational_constants_mhz": rotational_mhz,
    }


def collect_pickett_artifacts(work_dir: Path, stem: str | None = None) -> dict[str, Path]:
    """Discover Pickett `.lin`/`.par`/`.fit`/`.cat`/`.var`/`.int` artifacts in `work_dir`."""
    found: dict[str, Path] = {}
    if not work_dir.is_dir():
        return found
    for ext in PICKETT_EXTENSIONS:
        if stem:
            cand = work_dir / f"{stem}{ext}"
            if cand.is_file():
                found[ext] = cand
        else:
            matches = sorted(p for p in work_dir.glob(f"*{ext}") if p.is_file())
            if matches:
                found[ext] = matches[0]
    return found


def build_spcat_spfit_receipt(
    *,
    work_dir: Path | str,
    tool: str,
    target_id: str,
    run_id: str,
    slot_id: str = "S01",
    course_id: str = "CHEM490CDR",
    stem: str | None = None,
    exit_code: int = 0,
    timed_out: bool = False,
    walltime_seconds: float | None = None,
    stderr_tail: str = "",
) -> dict[str, Any]:
    """Parse finished or failed Pickett outputs and build a `cochem.run-receipt/1` dictionary."""
    tool_norm = tool.strip().lower()
    if tool_norm not in {"spcat", "spfit"}:
        raise ValueError(f"Unsupported Pickett tool {tool!r}; expected 'spcat' or 'spfit'.")
    slot_id = validate_slot_id(slot_id)

    wdir = Path(work_dir).resolve()
    artifacts = collect_pickett_artifacts(wdir, stem=stem)
    sha256s: dict[str, str] = {}
    for _, art_path in sorted(artifacts.items()):
        sha256s[art_path.name] = _sha256_file(art_path)

    rms_residual_mhz: float | None = None
    weighted_rms_error: float | None = None
    fit_line_count = 0
    cat_line_count = 0
    lin_line_count = 0
    parameter_count = 0
    diverging = False
    freq_min_mhz: float | None = None
    freq_max_mhz: float | None = None
    rotational_constants_mhz: dict[str, float] = {}

    if ".fit" in artifacts:
        fit_info = parse_fit_file(artifacts[".fit"])
        rms_residual_mhz = fit_info["rms_residual_mhz"]
        weighted_rms_error = fit_info["weighted_rms_error"]
        fit_line_count = fit_info["fit_line_count"]
        diverging = bool(fit_info["diverging"])

    if ".cat" in artifacts:
        cat_info = parse_cat_file(artifacts[".cat"])
        cat_line_count = cat_info["cat_line_count"]
        freq_min_mhz = cat_info["freq_min_mhz"]
        freq_max_mhz = cat_info["freq_max_mhz"]

    if ".lin" in artifacts:
        lin_info = parse_lin_file(artifacts[".lin"])
        lin_line_count = lin_info["lin_line_count"]

    param_ext = ".var" if ".var" in artifacts else (".par" if ".par" in artifacts else None)
    if param_ext is not None:
        par_info = parse_par_or_var_file(artifacts[param_ext])
        parameter_count = par_info["parameter_count"]
        rotational_constants_mhz = par_info["rotational_constants_mhz"]

    if tool_norm == "spfit":
        primary_line_count = fit_line_count or lin_line_count
    else:
        primary_line_count = cat_line_count or lin_line_count

    failure_code: str | None = None
    status = "finished"

    if timed_out:
        status = "failed"
        failure_code = "TIMEOUT"
    elif exit_code != 0:
        status = "failed"
        failure_code = "OOM_OR_SIGNAL_6" if exit_code in {6, 134, 137, -6, -9} else "SPCAT_SPFIT_NONZERO_EXIT"
    elif diverging:
        status = "failed"
        failure_code = "SPFIT_DIVERGED"
    elif tool_norm == "spfit" and ".fit" not in artifacts:
        status = "failed"
        failure_code = "MISSING_OUTPUT_ARTIFACT"
    elif tool_norm == "spcat" and ".cat" not in artifacts:
        status = "failed"
        failure_code = "MISSING_OUTPUT_ARTIFACT"
    elif tool_norm == "spcat" and cat_line_count == 0:
        status = "failed"
        failure_code = "EMPTY_CATALOG_OR_FIT"
    elif tool_norm == "spfit" and rms_residual_mhz is None and weighted_rms_error is None:
        status = "failed"
        failure_code = "MISSING_RMS_SUMMARY"

    receipt: dict[str, Any] = {
        "schema": SCHEMA_RUN_RECEIPT_V1,
        "matrix_id": PIPELINE_MATRIX_ID,
        "created_utc": _utc_now(),
        "course_id": course_id,
        "slot_id": slot_id,
        "target_id": target_id,
        "run_id": run_id,
        "engine": "spcat_spfit",
        "tool": tool_norm,
        "tier": tool_norm.upper(),
        "status": status,
        "exit_code": int(exit_code),
        "timed_out": bool(timed_out),
        "walltime_seconds": round(float(walltime_seconds), 4) if walltime_seconds is not None else None,
        "rms_residual_mhz": rms_residual_mhz,
        "weighted_rms_error": weighted_rms_error,
        "line_count": int(primary_line_count),
        "failure_code": failure_code,
        "metrics": {
            "cat_line_count": int(cat_line_count),
            "fit_line_count": int(fit_line_count),
            "lin_line_count": int(lin_line_count),
            "parameter_count": int(parameter_count),
            "diverging": bool(diverging),
            "freq_min_mhz": freq_min_mhz,
            "freq_max_mhz": freq_max_mhz,
            "rotational_constants_mhz": rotational_constants_mhz,
        },
        "sha256s": sha256s,
        "stderr_excerpt": stderr_tail[-500:] if stderr_tail else "",
        "drive_staging_ready": True,
    }
    _assert_zero_pii(receipt)
    return receipt


def run_spcat_spfit_with_hook(
    *,
    tool: str,
    work_dir: Path | str,
    target_id: str,
    run_id: str,
    slot_id: str = "S01",
    course_id: str = "CHEM490CDR",
    stem: str | None = None,
    command: Sequence[str] | None = None,
    binary: str | None = None,
    timeout_s: float = 120.0,
    parse_only: bool = False,
    output_receipt: Path | str | None = None,
) -> dict[str, Any]:
    """Invoke `spcat`/`spfit` (or parse outputs when `parse_only=True`) and emit a receipt JSON."""
    slot_id = validate_slot_id(slot_id)
    wdir = Path(work_dir).resolve()
    exit_code = 0
    timed_out = False
    stderr_tail = ""
    walltime_s: float | None = None

    if not parse_only:
        if command is not None:
            cmd = [str(c) for c in command]
        else:
            exe = binary or shutil.which(tool)
            if not exe:
                exit_code = 127
                stderr_tail = f"Executable not found on PATH: {tool}"
                cmd = []
            else:
                cmd = [exe, stem] if stem else [exe]

        if cmd:
            t0 = time.perf_counter()
            try:
                proc = subprocess.run(
                    cmd,
                    cwd=str(wdir),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout_s,
                    check=False,
                )
                exit_code = proc.returncode
                stderr_tail = (proc.stderr or "")[-1000:]
            except subprocess.TimeoutExpired as exc:
                exit_code = 124
                timed_out = True
                stderr_tail = f"Process timed out after {timeout_s}s: {exc}"
            walltime_s = time.perf_counter() - t0

    receipt = build_spcat_spfit_receipt(
        work_dir=wdir,
        tool=tool,
        target_id=target_id,
        run_id=run_id,
        slot_id=slot_id,
        course_id=course_id,
        stem=stem,
        exit_code=exit_code,
        timed_out=timed_out,
        walltime_seconds=walltime_s,
        stderr_tail=stderr_tail,
    )

    if output_receipt is not None:
        out_path = Path(output_receipt).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        payload_text = json.dumps(receipt, indent=2, sort_keys=True) + "\n"
        out_path.write_bytes(payload_text.replace("\r\n", "\n").encode("utf-8"))

    return receipt


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run_spcat_spfit_with_hook",
        description="Run or parse Pickett SPCAT/SPFIT outputs and emit a cochem.run-receipt/1 JSON.",
    )
    parser.add_argument("--tool", choices=("spcat", "spfit"), required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--target-id", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--slot-id", default="S01", type=validate_slot_id)
    parser.add_argument("--course-id", default="CHEM490CDR")
    parser.add_argument("--stem", default=None)
    parser.add_argument("--binary", default=None)
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--parse-only", action="store_true")
    parser.add_argument("--output-receipt", type=Path, default=None)
    parser.add_argument("--json", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    receipt = run_spcat_spfit_with_hook(
        tool=args.tool,
        work_dir=args.work_dir,
        target_id=args.target_id,
        run_id=args.run_id,
        slot_id=args.slot_id,
        course_id=args.course_id,
        stem=args.stem,
        binary=args.binary,
        timeout_s=args.timeout,
        parse_only=args.parse_only,
        output_receipt=args.output_receipt,
    )
    if args.json or args.output_receipt is None:
        print(json.dumps(receipt, indent=2, sort_keys=True))
    return 0 if receipt["status"] == "finished" else 1


if __name__ == "__main__":
    raise SystemExit(main())
