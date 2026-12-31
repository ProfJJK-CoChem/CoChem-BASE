#!/usr/bin/env python3
"""CHEM 490CDR Production Fail-Closed G0-G5 Validator (with Drive Staging & CHEM 312 Parity).

Validates student/researcher `cochem.student-handoff/2` submission bundles (`<SLOT>_<WEEK>_<sha8>.zip`
+ `.zip.sha256`) or append-only Drive staging directories (`--staging-slot-dir staging/<SLOT>`)
across six deterministic fail-closed gates:

- G0: Cryptographic & archive integrity (.sha256 sidecar, zip-slip/symlink/conflict-copy/encryption
      safety, handoff.json v2 schema, AI_Usage_Log.md, files_sha256 member checksums, and
      LATEST_STAGED.json pointer SHA-256 consistency when resolved via --staging-slot-dir).
- G1: Target identity, commit SHA provenance, and real forbidden placeholder scan:
      * Verifies stoichiometry (Hill formula & element counts), formal charge Q, and spin
        multiplicity 2S+1 against CHEM 490CDR or CHEM 312 TargetCard / TruthManifest.
      * Verifies 40-hex commit SHAs (solo-researcher CHEM 490CDR lanes & multi-seat TEAM_XX).
      * Scans all text/JSON/MD/CSV/BIB/XYZ-comment bundle files for standalone forbidden
        placeholders (TBD, TODO, INSERT, [STUDENT_FILL], ASSIGN_WEEK1, PENDING_WEEK1,
        fall2026_target_tbd, new_vdw_target_tbd, REPLACE_ME).
- G2: Geometry sanity & reflection-safe Kabsch + Hungarian permutation-invariant RMSD copy screen
      (finite coords, r_ij > 0.65 A clash floor, heavy-atom & all-atom MST fragment gap <= 8.0 A,
      peer/historical RMSD >= 1.0e-4 A). Uses scipy when installed and a pure-NumPy/Python exact
      Kuhn-Munkres Hungarian solver fallback so `python -I` runs cleanly with zero missing deps.
- G3: Diffuse-anion basis guard (Q < 0 requires diffuse functions) & stationary-point character
      (minima n_imag == 0 when Hessian calculated; tiered 1a TS gate >= 80 cm^-1 strict or
      50..80 cm^-1 ONLY with geometric IRC endpoint verification <= 0.25 A and active-bond
      displacement verified).
- G4: Mass-balance & frame conservation across starting/primary/ensemble XYZs (and optional
      rxn_export_v1 stationary points + IRC continuity).
- G5: FERPA zero-PII (email, Cumberland A-number, SSN, phone), zero-secrets (tokens/PATs/API/PEM),
      forbidden proprietary binaries (.gbw/.chk/.exe/.dll/.so/.dylib/orca/xcfour/nbo7),
      non-UTF8 binary rejection, and mirrored SUSPECTED_CROSS_GROUP_COPY enforcement.

Default `--verify-github-api` is False for private CoChem-[target] repositories (zero public
cross-fork PR assumptions). Pure LF (\\n, 0 CR bytes) UTF-8 output everywhere.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
from typing import Any, Mapping, Sequence
import unicodedata
import urllib.error
import urllib.request
import zipfile
import zlib

import numpy as np

try:
    from scipy.optimize import linear_sum_assignment as _scipy_lsa  # type: ignore[import-not-found]
except ImportError:
    _scipy_lsa = None

SCHEMA_HANDOFF_V2 = "cochem.student-handoff/2"
SCHEMA_RXN_EXPORT_V1 = "cochem.rxn-export/1"
SCHEMA_TRUTH_MANIFEST_V1 = "cochem.truth-manifest/1"
SCHEMA_TARGET_CARD_V1 = "cochem.student-target-card/1"
SCHEMA_VALIDATION_REPORT_V1 = "cochem.weekly-validation-report/1"
SCHEMA_PES_TRIGGER_V1 = "cochem.pes-trigger-manifest/1"
SCHEMA_INTAKE_SWEEP_V1 = "cochem.weekly-intake-sweep/1"
SCHEMA_STAGING_POINTER_V1 = "cochem.drive-staging-pointer/1"
SCHEMA_STALL_DIGEST_V1 = "cochem.cure-stall-digest/1"
ALLOWED_RUN_OUTCOMES: frozenset[str] = frozenset({"FINISHED", "FAILED", "TIMEOUT"})
_MINIMAL_VDW_BASIS_RE = re.compile(r"^(?:sto-?3g|3-?21g|6-?31g|def2-?sv\(p\)|mini|minix)$", re.IGNORECASE)
_DLPNO_KW_RE = re.compile(r"\bdlpno\b", re.IGNORECASE)
_GPU_EXPLICIT_FAULT_RE = re.compile(r"\b(?:mp2\s+gpu|gpu_banned_keyword|exit[_ ]?409)\b", re.IGNORECASE)
_GPU_BANNED_KW_RE = re.compile(
    r"(?:\b(?:numfreq|r2scan-3c|wb97x-v|wb97m-v|rijcosx)\b|\bccsd\(t\))",
    re.IGNORECASE,
)
_GPU_MODE_HINT_RE = re.compile(r"(?:%gpu\b|\bUseGPU\s+true\b|!\s*[^\n]*\bGPU\b)", re.IGNORECASE)
_ORCA_611_VWN5_RE = re.compile(r"\b(?:6\.1\.1|vwn5|orca[_ -]?6\.1\.1)\b", re.IGNORECASE)
_LEG_A_TRAP_RE = re.compile(r"\b(?:leg_a|leg_a_monomer_scrape_trap|monomer_scrape_trap)\b", re.IGNORECASE)

V2_ALLOWED_ELEMENTS: dict[str, int] = {
    "H": 1,
    "B": 5,
    "C": 6,
    "N": 7,
    "O": 8,
    "F": 9,
    "Si": 14,
    "P": 15,
    "S": 16,
    "Cl": 17,
    "Br": 35,
}
V2_ALLOWED_WORKFLOW_TYPES: frozenset[str] = frozenset(
    {"conformer", "rxn_profile", "nci_dimer", "geom_comparison", "vpt2_anharmonic"}
)
V2_ALLOWED_CHARGES: frozenset[int] = frozenset({-2, -1, 0, 1, 2})
V2_ALLOWED_MULTIPLICITIES: frozenset[int] = frozenset({1, 2, 3})
V2_ALLOWED_SOLVATIONS: frozenset[str] = frozenset({"gas", "pcm", "ddcosmo"})
V2_ALLOWED_TARGET_CONTINUATIONS: frozenset[str] = frozenset({"workstation", "colab_gpu", "gcp_spot"})

V2_MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
V2_MAX_UNCOMPRESSED_BYTES = 128 * 1024 * 1024
V2_MAX_MEMBERS = 512
V2_MIN_ATOMS = 1
V2_MAX_ATOMS = 64
V2_MAX_FRAMES = 256

CLASH_FLOOR_ANGSTROM = 0.65
EXPLODED_FRAGMENT_MAX_ANGSTROM = 8.0
CROSS_TEAM_COPY_RMSD_THRESHOLD_ANGSTROM = 1.0e-4
TS_STRICT_IMAG_FREQ_CM1 = 80.0
TS_MIN_IMAG_FREQ_CM1 = 50.0
IRC_ENDPOINT_RMSD_MAX_ANGSTROM = 0.25
RXN_MAX_ABS_DELTA_ENERGY_KCAL_MOL = 150.0
RXN_ACTIVE_BOND_MAX_ANGSTROM = 6.0
EV_TO_KCAL_MOL = 23.060548

COVALENT_RADII_ANGSTROM: dict[str, float] = {
    "H": 0.31,
    "B": 0.84,
    "C": 0.76,
    "N": 0.71,
    "O": 0.66,
    "F": 0.57,
    "Si": 1.11,
    "P": 1.07,
    "S": 1.05,
    "Cl": 1.02,
    "Br": 1.20,
}

DEFAULT_COMPUTE_TRIGGER_WEEKS: frozenset[str] = frozenset(
    {"W03", "W04", "W06", "W07", "W08", "W10", "W11", "W13", "W14", "B2", "B3", "B4", "B5"}
)

VALID_PILLARS: frozenset[str] = frozenset(
    {
        "PILLAR-1-SYNTHESIS",
        "PILLAR-2-PURIFICATION",
        "PILLAR-3-SPECTROSCOPY",
        "PILLAR-4-LITERATURE",
        "PILLAR-5-COMPUTATIONAL",
        "PILLAR-6-WRITING",
        "PILLAR-7-SAFETY-GREEN-QA",
        "PILLAR-8-PROVENANCE-ARCHIVAL",
    }
)

FORBIDDEN_BINARY_EXTENSIONS: frozenset[str] = frozenset(
    {".gbw", ".chk", ".exe", ".dll", ".so", ".dylib"}
)
FORBIDDEN_BINARY_NAMES: frozenset[str] = frozenset(
    {"nbo7.i8.exe", "gennbo.i8.exe", "xcfour", "orca"}
)

# Widened CHEM 490CDR (5 projects + aliases) + CHEM 312 (TEAM_01..TEAM_99, rejecting TEAM_00) regexes
SLOT_OR_TEAM_RE = re.compile(
    r"^(?:"
    r"VDW01(?:_HCOOH[_-]HSH)?|SR3|"
    r"VDW02(?:_HCOOH[_-]NNO)?|SR4|"
    r"VDW03(?:_H2[_-]SO2)?|CS-?09|"
    r"S01(?:_(?:LaneA|H2[_-]OCS))?|"
    r"S02(?:_(?:LaneB|HCOOH[_-]OCS))?|"
    r"TEAM_(?:0[1-9]|[1-9]\d)"
    r")$"
)
SLOT_OR_TEAM_INFER_RE = re.compile(
    r"(?<![A-Za-z0-9])("
    r"VDW01(?:_HCOOH[_-]HSH)?|SR3|"
    r"VDW02(?:_HCOOH[_-]NNO)?|SR4|"
    r"VDW03(?:_H2[_-]SO2)?|CS-?09|"
    r"S01(?:_(?:LaneA|H2[_-]OCS))?|"
    r"S02(?:_(?:LaneB|HCOOH[_-]OCS))?|"
    r"TEAM_(?:0[1-9]|[1-9]\d)"
    r")(?![A-Za-z0-9])",
    re.IGNORECASE,
)
WEEK_OR_CHECKPOINT_RE = re.compile(
    r"^(?:W(?:0[1-9]|1[0-6])|B[1-6](?:_W(?:0[1-9]|1[0-6]))?|W01_Onboarding|W08_Catchup|W15_Closure|W16_Final)$",
    re.IGNORECASE,
)
WEEK_OR_CHECKPOINT_INFER_RE = re.compile(
    r"(?<![A-Za-z0-9])(B[1-6]_W(?:0[1-9]|1[0-6])|W01_Onboarding|W08_Catchup|W15_Closure|W16_Final|W(?:0[1-9]|1[0-6])|B[1-6])(?![A-Za-z0-9])",
    re.IGNORECASE,
)

# Forbidden placeholder patterns (catches standalone TBD, TODO, INSERT, and template tags)
_FORBIDDEN_PLACEHOLDER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("TBD", re.compile(r"(?<![A-Za-z0-9_])TBD(?![A-Za-z0-9_])", re.IGNORECASE)),
    ("TODO", re.compile(r"(?<![A-Za-z0-9_])TODO(?![A-Za-z0-9_])", re.IGNORECASE)),
    ("INSERT", re.compile(r"(?<![A-Za-z0-9_])INSERT(?![A-Za-z0-9_])", re.IGNORECASE)),
    ("STUDENT_FILL", re.compile(r"\[STUDENT_FILL\]", re.IGNORECASE)),
    ("ASSIGN_WEEK1", re.compile(r"\bASSIGN_WEEK1\b", re.IGNORECASE)),
    ("PENDING_WEEK1", re.compile(r"\bPENDING_WEEK1\b", re.IGNORECASE)),
    ("TARGET_TBD_SLUG", re.compile(r"\b(?:fall2026_target_tbd|new_vdw_target_tbd)\b", re.IGNORECASE)),
    ("REPLACE_ME", re.compile(r"\bREPLACE_ME\b|<FILL_ME>", re.IGNORECASE)),
)

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_GH_URL_PREFIX_RE = re.compile(r"^(?:https?://)?github\.com/", re.IGNORECASE)
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_CONFLICT_NAME_RE = re.compile(r" \(\d+\)(\.[^.]+)?$")

_EMAIL_RE = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![A-Za-z])")
_CUMBERLAND_A_NUM_RE = re.compile(r"(?<![A-Za-z0-9])A\d{8}(?![A-Za-z0-9])", re.IGNORECASE)
_SSN_RE = re.compile(r"(?:\b\d{3}[\s-]\d{2}[\s-]\d{4}\b|\bssn\s*[:=#]?\s*\d{9}\b)", re.IGNORECASE)
_PHONE_RE = re.compile(r"(?<![0-9.])(?:\+?1[-.\s]?)?(?:\(\d{3}\)[-.\s]?|\b\d{3}[-.\s])\d{3}[-.\s]\d{4}(?![0-9.])")

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("SECRET_GITHUB_TOKEN_DETECTED", re.compile(r"(?<![A-Za-z0-9])(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{6,}")),
    ("SECRET_GITHUB_PAT_DETECTED", re.compile(r"(?<![A-Za-z0-9])github_pat_[A-Za-z0-9_]{6,}")),
    ("SECRET_API_KEY_DETECTED", re.compile(r"(?<![A-Za-z0-9])sk-(?:proj-|live-|test-|ant-|svcacct-)?[A-Za-z0-9_-]{8,}")),
    ("SECRET_GOOGLE_API_KEY_DETECTED", re.compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{8,}")),
    ("SECRET_AWS_ACCESS_KEY_DETECTED", re.compile(r"(?<![A-Za-z0-9])AKIA[0-9A-Z]{8,}")),
    ("SECRET_PRIVATE_KEY_DETECTED", re.compile(r"BEGIN[^\r\n]{0,40}PRIVATE KEY")),
)

_DIFFUSE_BASIS_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\+"),
    re.compile(r"(?:^|[^a-z])(?:aug|d-aug|t-aug|heavy-aug|jul|jun|may)-", re.IGNORECASE),
    re.compile(r"(?:^|[^a-z])ma-", re.IGNORECASE),
    re.compile(r"def2-(?:sv|tzv|qzv)p{1,2}d(?:$|[^a-z])", re.IGNORECASE),
    re.compile(r"(?:^|[-_])(?:svpd|tzvpd|tzvppd|qzvpd|qzvppd)(?:$|[^a-z])", re.IGNORECASE),
    re.compile(r"p{1,2}d(?:$|[^a-z])", re.IGNORECASE),
    re.compile(r"diffuse", re.IGNORECASE),
)

_BIDI_CODEPOINTS: frozenset[int] = frozenset(
    {
        0x061C, 0x200B, 0x200C, 0x200D, 0x200E, 0x200F,
        0x202A, 0x202B, 0x202C, 0x202D, 0x202E,
        0x2066, 0x2067, 0x2068, 0x2069, 0xFEFF,
    }
)
_HOMOGLYPH_TRANS = str.maketrans(
    {
        "\u0410": "A", "\u0412": "B", "\u0421": "C", "\u0415": "E", "\u041d": "H",
        "\u0406": "I", "\u041a": "K", "\u041c": "M", "\u041e": "O", "\u0420": "P",
        "\u0422": "T", "\u0425": "X", "\u0423": "Y", "\u0430": "a", "\u0435": "e",
        "\u0456": "i", "\u043e": "o", "\u0440": "p", "\u0441": "c", "\u0443": "y",
        "\u0445": "x", "\u0391": "A", "\u0392": "B", "\u0395": "E", "\u0396": "Z",
        "\u0397": "H", "\u0399": "I", "\u039a": "K", "\u039c": "M", "\u039d": "N",
        "\u039f": "O", "\u03a1": "P", "\u03a4": "T", "\u03a5": "Y", "\u03a7": "X",
        "\u03b1": "a", "\u03bf": "o", "\u03c1": "p", "\u03c7": "x",
    }
)


def _linear_sum_assignment(cost_matrix: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Exact minimum-weight bipartite assignment (uses scipy if available, else pure-Python Hungarian)."""
    if _scipy_lsa is not None:
        return _scipy_lsa(cost_matrix)
    # Exact O(n^3) Kuhn-Munkres / Jonker-Volgenant potential algorithm for square (n, n) matrices
    cost = np.asarray(cost_matrix, dtype=np.float64)
    n, m = cost.shape
    if n != m:
        raise ValueError("Pure-Python fallback requires a square cost matrix.")
    u = [0.0] * (n + 1)
    v = [0.0] * (n + 1)
    p = [0] * (n + 1)
    way = [0] * (n + 1)
    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = [float("inf")] * (n + 1)
        used = [False] * (n + 1)
        while True:
            used[j0] = True
            i0 = p[j0]
            delta = float("inf")
            j1 = 0
            for j in range(1, n + 1):
                if not used[j]:
                    cur = float(cost[i0 - 1, j - 1]) - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j] = cur
                        way[j] = j0
                    if minv[j] < delta:
                        delta = minv[j]
                        j1 = j
            for j in range(n + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    col_for_row = [0] * n
    for j in range(1, n + 1):
        if p[j] > 0:
            col_for_row[p[j] - 1] = j - 1
    return np.arange(n, dtype=np.int64), np.asarray(col_for_row, dtype=np.int64)


@dataclass
class ParsedXYZFrame:
    symbols: list[str]
    coords: np.ndarray
    comment: str
    formula: str
    element_counts: dict[str, int]


@dataclass
class GateResult:
    gate_id: str
    name: str
    status: str = "PASS"
    codes: list[str] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)

    def fail(self, code: str, message: str) -> None:
        self.status = "FAIL"
        if code not in self.codes:
            self.codes.append(code)
        if message not in self.messages:
            self.messages.append(message)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_finite_real(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_lf_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    clean = text.replace("\r\n", "\n").replace("\r", "\n")
    path.write_bytes(clean.encode("utf-8"))


_VDW_SLOT_ALIAS_TO_CANONICAL: dict[str, str] = {
    "VDW01": "VDW01_HCOOH_HSH",
    "VDW01_HCOOH_HSH": "VDW01_HCOOH_HSH",
    "SR3": "VDW01_HCOOH_HSH",
    "VDW02": "VDW02_HCOOH_NNO",
    "VDW02_HCOOH_NNO": "VDW02_HCOOH_NNO",
    "SR4": "VDW02_HCOOH_NNO",
    "VDW03": "VDW03_H2_SO2",
    "VDW03_H2_SO2": "VDW03_H2_SO2",
    "CS09": "VDW03_H2_SO2",
    "CS_09": "VDW03_H2_SO2",
}


def normalize_slot_or_team_id(raw: str | None) -> str | None:
    """Normalize 5 CHEM 490CDR project slots (VDW01..03, S01, S02 + aliases) or TEAM_01..TEAM_99."""
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip().replace("-", "_")
    upper = cleaned.upper()
    if upper in _VDW_SLOT_ALIAS_TO_CANONICAL:
        return _VDW_SLOT_ALIAS_TO_CANONICAL[upper]
    if upper in {"S01", "S02"}:
        return upper
    if upper == "S01_H2_OCS":
        return "S01_H2_OCS"
    if upper == "S02_HCOOH_OCS":
        return "S02_HCOOH_OCS"
    m_slot = re.fullmatch(r"(S0[12])_?LANE_?([AB])", upper)
    if m_slot:
        return f"{m_slot.group(1)}_Lane{m_slot.group(2)}"
    if re.fullmatch(r"TEAM_(?:0[1-9]|[1-9]\d)", upper):
        return upper
    return None


def is_chem490cdr_slot(slot_id: str | None) -> bool:
    return isinstance(slot_id, str) and bool(
        re.fullmatch(
            r"(?:VDW01(?:_HCOOH[_-]HSH)?|SR3|VDW02(?:_HCOOH[_-]NNO)?|SR4|"
            r"VDW03(?:_H2[_-]SO2)?|CS-?09|S0[12](?:_(?:Lane[AB]|H2[_-]OCS|HCOOH[_-]OCS))?)",
            slot_id,
        )
    )


def normalize_week_or_checkpoint_id(raw: str | None) -> str | None:
    """Normalize W01..W16, B1..B6, B1_W02..B6_W14, W01_Onboarding, W08_Catchup, W15_Closure, W16_Final."""
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned or not WEEK_OR_CHECKPOINT_RE.fullmatch(cleaned):
        return None
    low = cleaned.lower()
    if low == "w01_onboarding":
        return "W01_Onboarding"
    if low == "w08_catchup":
        return "W08_Catchup"
    if low == "w15_closure":
        return "W15_Closure"
    if low == "w16_final":
        return "W16_Final"
    return cleaned.upper()


def _infer_slot_or_team_from_text(text: str) -> str | None:
    m = SLOT_OR_TEAM_INFER_RE.search(text)
    return normalize_slot_or_team_id(m.group(1)) if m else None


def _infer_week_or_checkpoint_from_text(text: str) -> str | None:
    m = WEEK_OR_CHECKPOINT_INFER_RE.search(text)
    return normalize_week_or_checkpoint_id(m.group(1)) if m else None


def _normalize_scan_text(text: str) -> str:
    stripped = "".join(
        ch for ch in str(text)
        if ord(ch) not in _BIDI_CODEPOINTS and unicodedata.category(ch) != "Cf"
    )
    return unicodedata.normalize("NFKC", stripped).translate(_HOMOGLYPH_TRANS)


def _scan_text_for_pii(text: str) -> list[str]:
    norm = _normalize_scan_text(text)
    findings: list[str] = []
    if _EMAIL_RE.search(norm):
        findings.append("PII_EMAIL_DETECTED")
    if _CUMBERLAND_A_NUM_RE.search(norm):
        findings.append("PII_CUMBERLAND_A_NUMBER_DETECTED")
    if _SSN_RE.search(norm):
        findings.append("PII_SSN_DETECTED")
    if _PHONE_RE.search(norm):
        findings.append("PII_PHONE_DETECTED")
    return findings


def _scan_text_for_secrets(text: str) -> list[str]:
    norm = _normalize_scan_text(text)
    return [code for code, pat in _SECRET_PATTERNS if pat.search(norm)]


def scan_text_for_forbidden_placeholders(text: str) -> list[str]:
    """Scan normalized text for forbidden standalone placeholder tokens (TBD/TODO/INSERT/etc.)."""
    norm = _normalize_scan_text(text)
    hits: list[str] = []
    for label, pat in _FORBIDDEN_PLACEHOLDER_PATTERNS:
        if pat.search(norm):
            hits.append(label)
    return hits


def _redact_sensitive_text(text: str) -> str:
    raw = str(text)
    if not raw:
        return raw
    if not _scan_text_for_pii(raw) and not _scan_text_for_secrets(raw):
        return raw.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = _normalize_scan_text(raw)
    cleaned = _EMAIL_RE.sub("[REDACTED_EMAIL]", cleaned)
    cleaned = _CUMBERLAND_A_NUM_RE.sub("[REDACTED_ID]", cleaned)
    cleaned = _SSN_RE.sub("[REDACTED_SSN]", cleaned)
    cleaned = _PHONE_RE.sub("[REDACTED_PHONE]", cleaned)
    for _code, pat in _SECRET_PATTERNS:
        cleaned = pat.sub("[REDACTED_SECRET]", cleaned)
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n")
    if _scan_text_for_pii(cleaned) or _scan_text_for_secrets(cleaned):
        return f"[REDACTED_SENSITIVE_{_sha256_bytes(raw.encode('utf-8', errors='replace'))[:12]}]"
    return cleaned


def _sanitize_identifier_for_report(label: str, *, prefix: str = "item") -> str:
    raw = str(label)
    if _scan_text_for_pii(raw) or _scan_text_for_secrets(raw):
        digest = _sha256_bytes(raw.encode("utf-8", errors="replace"))[:12]
        return f"[REDACTED_{prefix.upper()}_{digest}]"
    return raw.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")


def _sanitize_json_for_persistence(obj: Any) -> Any:
    if isinstance(obj, Mapping):
        return {
            _sanitize_identifier_for_report(str(k), prefix="member"): _sanitize_json_for_persistence(v)
            for k, v in obj.items()
        }
    if isinstance(obj, (list, tuple)):
        return [_sanitize_json_for_persistence(item) for item in obj]
    if isinstance(obj, str):
        return _redact_sensitive_text(obj)
    return obj


def compute_hill_formula(symbols: Sequence[str], *, charge: int = 0) -> str:
    counts = Counter(symbols)
    parts: list[str] = []
    if "C" in counts:
        c_n = counts.pop("C")
        parts.append(f"C{c_n if c_n > 1 else ''}")
        if "H" in counts:
            h_n = counts.pop("H")
            parts.append(f"H{h_n if h_n > 1 else ''}")
    for sym in sorted(counts):
        cnt = counts[sym]
        parts.append(f"{sym}{cnt if cnt > 1 else ''}")
    formula = "".join(parts)
    if charge > 0:
        formula += "+" if charge == 1 else f"{charge}+"
    elif charge < 0:
        formula += "-" if charge == -1 else f"{abs(charge)}-"
    return formula


def has_diffuse_functions(basis: str) -> bool:
    cleaned = str(basis or "").strip()
    if not cleaned:
        return False
    return any(pat.search(cleaned) for pat in _DIFFUSE_BASIS_PATTERNS)


def parse_xyz_frames(text: str, *, charge: int = 0) -> list[ParsedXYZFrame]:
    """Parse one or more XYZ frames into float64 numpy coordinate arrays."""
    lines = text.strip().splitlines()
    if not lines:
        raise ValueError("Empty XYZ content")

    offset = 0
    frames_out: list[ParsedXYZFrame] = []
    while offset < len(lines):
        try:
            n_atoms = int(lines[offset].strip())
        except ValueError as exc:
            raise ValueError(f"Invalid XYZ atom count at line {offset + 1}: {lines[offset]!r}") from exc
        if not (V2_MIN_ATOMS <= n_atoms <= V2_MAX_ATOMS):
            raise ValueError(f"Atom count {n_atoms} outside allowed range {V2_MIN_ATOMS}..{V2_MAX_ATOMS}")
        end = offset + n_atoms + 2
        if end > len(lines):
            raise ValueError(f"Truncated XYZ frame at line {offset + 1}: expected {n_atoms} atoms")
        if len(frames_out) >= V2_MAX_FRAMES:
            raise ValueError(f"XYZ exceeds maximum frame count {V2_MAX_FRAMES}")

        comment = lines[offset + 1]
        symbols: list[str] = []
        coords_rows: list[list[float]] = []
        for row in lines[offset + 2 : end]:
            tokens = row.split()
            if len(tokens) != 4:
                raise ValueError(f"Expected 4 columns in XYZ row, got: {row!r}")
            sym = tokens[0]
            if sym not in V2_ALLOWED_ELEMENTS:
                raise ValueError(f"Disallowed element symbol {sym!r}")
            try:
                xyz = [float(tokens[1]), float(tokens[2]), float(tokens[3])]
            except ValueError as exc:
                raise ValueError(f"Non-numeric coordinate in XYZ row: {row!r}") from exc
            symbols.append(sym)
            coords_rows.append(xyz)

        coords_arr = np.asarray(coords_rows, dtype=np.float64)
        frames_out.append(
            ParsedXYZFrame(
                symbols=symbols,
                coords=coords_arr,
                comment=comment,
                formula=compute_hill_formula(symbols, charge=charge),
                element_counts=dict(sorted(Counter(symbols).items())),
            )
        )
        offset = end
    return frames_out


def kabsch_proper_rotation(p_centered: np.ndarray, q_centered: np.ndarray) -> np.ndarray:
    """Compute reflection-safe Kabsch proper rotation R in SO(3) (det(R) == +1)."""
    h_mat = p_centered.T @ q_centered
    u_mat, _s, vt_mat = np.linalg.svd(h_mat)
    det_sign = 1.0 if float(np.linalg.det(vt_mat.T @ u_mat.T)) >= 0.0 else -1.0
    diag = np.diag([1.0, 1.0, det_sign])
    return vt_mat.T @ diag @ u_mat.T


def _orthonormal_triad(v1: np.ndarray, v2: np.ndarray) -> np.ndarray | None:
    n1 = float(np.linalg.norm(v1))
    if n1 < 1e-8:
        return None
    e1 = v1 / n1
    proj = v2 - float(np.dot(v2, e1)) * e1
    n2 = float(np.linalg.norm(proj))
    if n2 < 1e-8:
        return None
    e2 = proj / n2
    e3 = np.cross(e1, e2)
    return np.column_stack([e1, e2, e3])


def _candidate_initial_rotations(
    p0: np.ndarray,
    q0: np.ndarray,
    sym_p: Sequence[str],
    sym_q: Sequence[str],
) -> list[np.ndarray]:
    w_p = np.asarray([float(V2_ALLOWED_ELEMENTS.get(s, 6)) for s in sym_p], dtype=np.float64)
    w_q = np.asarray([float(V2_ALLOWED_ELEMENTS.get(s, 6)) for s in sym_q], dtype=np.float64)
    cov_p = (p0.T * w_p) @ p0
    cov_q = (q0.T * w_q) @ q0
    evals_p, vecs_p = np.linalg.eigh(cov_p)
    _evals_q, vecs_q = np.linalg.eigh(cov_q)
    if float(np.linalg.det(vecs_p)) < 0.0:
        vecs_p[:, 0] *= -1.0
    if float(np.linalg.det(vecs_q)) < 0.0:
        vecs_q[:, 0] *= -1.0

    candidates: list[np.ndarray] = []
    for s0 in (-1.0, 1.0):
        for s1 in (-1.0, 1.0):
            s2 = s0 * s1
            candidates.append(vecs_q @ np.diag([s0, s1, s2]) @ vecs_p.T)

    scale = max(float(evals_p[-1]), 1e-12)
    is_degenerate = (
        abs(float(evals_p[1] - evals_p[0])) / scale < 1e-2
        or abs(float(evals_p[2] - evals_p[1])) / scale < 1e-2
    )
    if is_degenerate and len(p0) >= 3:
        norms_p = np.linalg.norm(p0, axis=1)
        i0 = int(np.argmax(norms_p))
        best_cross = -1.0
        i1 = -1
        for k in range(len(p0)):
            if k == i0:
                continue
            cr = float(np.linalg.norm(np.cross(p0[i0], p0[k])))
            if cr > best_cross:
                best_cross = cr
                i1 = k
        if i1 >= 0:
            triad_p = _orthonormal_triad(p0[i0], p0[i1])
            if triad_p is not None:
                d_01 = float(np.linalg.norm(p0[i0] - p0[i1]))
                r_i0 = float(norms_p[i0])
                norms_q = np.linalg.norm(q0, axis=1)
                for j0 in range(len(q0)):
                    if sym_q[j0] != sym_p[i0] or abs(float(norms_q[j0]) - r_i0) > 0.25:
                        continue
                    for j1 in range(len(q0)):
                        if j1 == j0 or sym_q[j1] != sym_p[i1]:
                            continue
                        if abs(float(np.linalg.norm(q0[j0] - q0[j1])) - d_01) > 0.25:
                            continue
                        triad_q = _orthonormal_triad(q0[j0], q0[j1])
                        if triad_q is not None:
                            candidates.append(triad_q @ triad_p.T)
    return candidates


def kabsch_hungarian_heavy_atom_rmsd(
    symbols_a: Sequence[str],
    coords_a: np.ndarray,
    symbols_b: Sequence[str],
    coords_b: np.ndarray,
    *,
    check_enantiomer_reflection: bool = True,
    ignore_elements: bool = False,
    include_hydrogens_if_small_heavy: bool = True,
) -> float | None:
    """Compute permutation-invariant RMSD via reflection-safe Kabsch + Hungarian assignment.

    Uses heavy atoms by default; for light VdW dimers like H2...OCS or H2...SO2 (<= 3 heavy atoms),
    includes all atoms when full compositions match so rotated/permuted copies of H2 positions are
    accurately screened.
    """
    idx_a = [i for i, s in enumerate(symbols_a) if s != "H"]
    idx_b = [i for i, s in enumerate(symbols_b) if s != "H"]
    if (
        include_hydrogens_if_small_heavy
        and not ignore_elements
        and len(idx_a) <= 3
        and len(symbols_a) > len(idx_a)
        and Counter(symbols_a) == Counter(symbols_b)
    ):
        idx_a = list(range(len(symbols_a)))
        idx_b = list(range(len(symbols_b)))

    sym_a = [symbols_a[i] for i in idx_a]
    sym_b = [symbols_b[i] for i in idx_b]
    if ignore_elements:
        if not sym_a or len(sym_a) != len(sym_b):
            return None
        sym_a = ["X"] * len(idx_a)
        sym_b = ["X"] * len(idx_b)
    else:
        if not sym_a or Counter(sym_a) != Counter(sym_b):
            return None

    pa = np.asarray(coords_a[idx_a], dtype=np.float64)
    qb = np.asarray(coords_b[idx_b], dtype=np.float64)
    if pa.ndim != 2 or qb.ndim != 2 or pa.shape[1] != 3 or qb.shape[1] != 3:
        return None
    if not (np.all(np.isfinite(pa)) and np.all(np.isfinite(qb))):
        return None

    n_pts = len(sym_a)
    if n_pts == 1:
        return 0.0
    if n_pts == 2:
        da = float(np.linalg.norm(pa[0] - pa[1]))
        db = float(np.linalg.norm(qb[0] - qb[1]))
        return abs(da - db) / 2.0

    p0 = pa - np.mean(pa, axis=0, keepdims=True)
    q0_base = qb - np.mean(qb, axis=0, keepdims=True)

    mismatch_mask = np.zeros((n_pts, n_pts), dtype=bool)
    if not ignore_elements:
        for i, sa in enumerate(sym_a):
            for j, sb in enumerate(sym_b):
                if sa != sb:
                    mismatch_mask[i, j] = True

    targets = [q0_base, -q0_base] if check_enantiomer_reflection else [q0_base]
    best_rmsd = float("inf")

    for q0 in targets:
        candidates = _candidate_initial_rotations(p0, q0, sym_a, sym_b)
        for rot_init in candidates:
            rot = rot_init
            prev_perm: tuple[int, ...] | None = None
            for _ in range(12):
                p_rot = p0 @ rot.T
                diff = p_rot[:, None, :] - q0[None, :, :]
                cost = np.sum(diff * diff, axis=2)
                cost[mismatch_mask] = 1.0e12
                row_ind, col_ind = _linear_sum_assignment(cost)
                if np.any(mismatch_mask[row_ind, col_ind]):
                    break
                perm = tuple(int(c) for c in col_ind)
                q_matched = q0[col_ind]
                rot = kabsch_proper_rotation(p0, q_matched)
                p_aligned = p0 @ rot.T
                rmsd = float(np.sqrt(np.mean(np.sum((p_aligned - q_matched) ** 2, axis=1))))
                if rmsd < best_rmsd:
                    best_rmsd = rmsd
                if perm == prev_perm:
                    break
                prev_perm = perm

    return best_rmsd if math.isfinite(best_rmsd) else None


def _mst_max_edge(coords: np.ndarray) -> float:
    m = int(coords.shape[0])
    if m < 2:
        return 0.0
    diff = coords[:, None, :] - coords[None, :, :]
    dist = np.sqrt(np.sum(diff * diff, axis=2))
    in_tree = [False] * m
    in_tree[0] = True
    min_edge = dist[0].copy()
    max_mst = 0.0
    for _ in range(m - 1):
        best_v = -1
        best_w = float("inf")
        for v in range(m):
            if not in_tree[v] and float(min_edge[v]) < best_w:
                best_w = float(min_edge[v])
                best_v = v
        if best_v < 0:
            break
        in_tree[best_v] = True
        if best_w > max_mst:
            max_mst = best_w
        for v in range(m):
            if not in_tree[v] and float(dist[best_v, v]) < float(min_edge[v]):
                min_edge[v] = dist[best_v, v]
    return float(max_mst)


def _geometry_sanity_metrics(frame: ParsedXYZFrame) -> dict[str, Any]:
    coords = frame.coords
    if not np.all(np.isfinite(coords)):
        return {
            "finite": False,
            "min_interatomic_distance_angstrom": None,
            "max_nearest_heavy_atom_distance_angstrom": None,
            "max_heavy_mst_edge_angstrom": None,
            "max_all_atom_mst_edge_angstrom": None,
        }

    n_atoms = len(frame.symbols)
    min_dist: float | None = None
    if n_atoms >= 2:
        diff = coords[:, None, :] - coords[None, :, :]
        dist_mat = np.sqrt(np.sum(diff * diff, axis=2))
        iu = np.triu_indices(n_atoms, k=1)
        min_dist = float(np.min(dist_mat[iu]))

    all_mst = _mst_max_edge(coords) if n_atoms >= 2 else 0.0

    heavy_idx = [i for i, s in enumerate(frame.symbols) if s != "H"]
    if len(heavy_idx) >= 2:
        h_coords = coords[heavy_idx]
        h_diff = h_coords[:, None, :] - h_coords[None, :, :]
        h_dist = np.sqrt(np.sum(h_diff * h_diff, axis=2))
        np.fill_diagonal(h_dist, np.inf)
        max_nearest_heavy = float(np.max(np.min(h_dist, axis=1)))
        max_heavy_mst = _mst_max_edge(h_coords)
    elif n_atoms >= 2:
        diff = coords[:, None, :] - coords[None, :, :]
        dist_mat = np.sqrt(np.sum(diff * diff, axis=2))
        np.fill_diagonal(dist_mat, np.inf)
        max_nearest_heavy = float(np.max(np.min(dist_mat, axis=1)))
        max_heavy_mst = all_mst
    else:
        max_nearest_heavy = 0.0
        max_heavy_mst = 0.0

    return {
        "finite": True,
        "min_interatomic_distance_angstrom": min_dist,
        "max_nearest_heavy_atom_distance_angstrom": max_nearest_heavy,
        "max_heavy_mst_edge_angstrom": max_heavy_mst,
        "max_all_atom_mst_edge_angstrom": all_mst,
    }


def _validate_member_relpath(name: str, *, allow_dir: bool = False) -> tuple[str | None, str | None]:
    if not isinstance(name, str) or not name:
        return None, "ZIP_SLIP"
    if "\x00" in name or "\\" in name:
        return None, "ZIP_SLIP"
    if name.startswith("/") or _WINDOWS_DRIVE_RE.match(name):
        return None, "ZIP_SLIP"
    is_dir = name.endswith("/")
    if is_dir and not allow_dir:
        return None, "ZIP_SLIP"
    trimmed = name[:-1] if is_dir else name
    parts = trimmed.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None, "ZIP_SLIP"
    norm = PurePosixPath(*parts).as_posix()
    leaf = parts[-1]
    if " (1)" in leaf or "(1)." in leaf or _CONFLICT_NAME_RE.search(leaf):
        return None, "CONFLICT_COPY_FILENAME"
    full_norm = norm + ("/" if is_dir else "")
    if full_norm != name:
        return None, "ZIP_SLIP"
    return full_norm, None


def _parse_sidecar_digest(sidecar_path: Path, expected_filename: str) -> tuple[str | None, str | None]:
    try:
        raw = sidecar_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"Unreadable .sha256 sidecar: {exc}"
    non_empty = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if len(non_empty) != 1:
        return None, f"Malformed .sha256 sidecar (expected 1 line, got {len(non_empty)})"
    parts = non_empty[0].split(None, 1)
    digest_hex = parts[0].lower()
    if not _HEX64_RE.fullmatch(digest_hex):
        return None, "Malformed 64-hex digest in .sha256 sidecar"
    if len(parts) == 2:
        rec_name = parts[1].strip().lstrip("*")
        if Path(rec_name).name != expected_filename:
            return None, f"Sidecar filename {rec_name!r} does not match bundle {expected_filename!r}"
    return digest_hex, None


def evaluate_tiered_g3_ts_frequency(
    n_imag: int,
    imag_freq_cm1: float | None,
    *,
    irc_connected_strict: bool = False,
    active_bond_displacement_verified: bool = False,
    state_label: str = "TS",
) -> tuple[bool, str, str]:
    """Evaluate Locked Owner Decision 1a tiered G3 transition-state saddle rule."""
    if not _is_strict_int(n_imag) or n_imag != 1:
        return (
            False,
            "TS_INVALID_IMAGINARY_MODE_COUNT",
            f"Transition state {state_label} has n_imag={n_imag!r} (expected exactly 1).",
        )
    if imag_freq_cm1 is None or not _is_finite_real(imag_freq_cm1):
        return (
            False,
            "TS_IMAGINARY_FREQ_MISSING",
            f"Transition state {state_label} missing numeric imag_freq_cm1 when n_imag=1.",
        )
    abs_nu = abs(float(imag_freq_cm1))
    if abs_nu >= TS_STRICT_IMAG_FREQ_CM1:
        return (
            True,
            "OK_STRICT_GE_80",
            f"Transition state {state_label} passed strict G3 (n_imag=1, |nu_imag|={abs_nu:.2f} >= 80.0 cm^-1).",
        )
    if abs_nu >= TS_MIN_IMAG_FREQ_CM1:
        if irc_connected_strict is True and active_bond_displacement_verified is True:
            return (
                True,
                "OK_TIERED_50_TO_80_IRC_ACTIVE_BOND",
                f"Transition state {state_label} passed tiered 1a G3 (|nu_imag|={abs_nu:.2f} cm^-1 in [50,80)).",
            )
        return (
            False,
            "TS_IMAGINARY_FREQ_REQUIRES_IRC_VERIFICATION",
            f"Transition state {state_label} |imag_freq| = {abs_nu:.2f} cm^-1 in [50,80) without both geometric IRC and active-bond displacement verification.",
        )
    return (
        False,
        "TS_IMAGINARY_FREQ_TOO_SMALL",
        f"Transition state {state_label} |imag_freq| = {abs_nu:.2f} cm^-1 < {TS_MIN_IMAG_FREQ_CM1:.1f} cm^-1.",
    )


def _normalize_repo_slug(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip().rstrip("/")
    if not cleaned:
        return None
    cleaned = _GH_URL_PREFIX_RE.sub("", cleaned)
    if cleaned.lower().endswith(".git"):
        cleaned = cleaned[:-4]
    cleaned = cleaned.strip("/")
    if not _REPO_SLUG_RE.fullmatch(cleaned):
        return None
    return cleaned.lower()


def _parse_pillar_commit_ref(value: Any) -> tuple[str | None, str | None, str | None]:
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None, None, None
        if "@" in s:
            repo_part, sha_part = s.rsplit("@", 1)
            repo_slug = _normalize_repo_slug(repo_part)
            sha_low = sha_part.strip().lower()
            if repo_slug is None or not _HEX40_RE.fullmatch(sha_low):
                return None, None, None
            return sha_low, repo_slug, None
        sha_low = s.lower()
        if not _HEX40_RE.fullmatch(sha_low):
            return None, None, None
        return sha_low, None, None
    if isinstance(value, Mapping):
        sha_raw = value.get("sha") or value.get("commit")
        if not isinstance(sha_raw, str):
            return None, None, None
        sha_low = sha_raw.strip().lower()
        if not _HEX40_RE.fullmatch(sha_low):
            return None, None, None
        repo_raw = value.get("repository") or value.get("repo") or value.get("repo_url")
        repo_slug = _normalize_repo_slug(repo_raw) if repo_raw is not None else None
        if repo_raw is not None and repo_slug is None:
            return None, None, None
        author_raw = value.get("author") or value.get("handle") or value.get("seat")
        author_norm = author_raw.strip().lower() if isinstance(author_raw, str) and author_raw.strip() else None
        return sha_low, repo_slug, author_norm
    return None, None, None


def _extract_slot_record_from_truth(
    truth_data: Mapping[str, Any] | None,
    target_card: Mapping[str, Any] | None,
    slot_id: str,
) -> dict[str, Any] | None:
    """Resolve slot/team guardrails from CHEM 490CDR or CHEM 312 TruthManifest and/or TargetCard."""
    norm_slot = normalize_slot_or_team_id(slot_id) or slot_id
    alias_lookup = {
        "S01": "S01_H2_OCS",
        "S02": "S02_HCOOH_OCS",
    }
    if isinstance(truth_data, Mapping):
        cand_keys = [norm_slot]
        if norm_slot in alias_lookup:
            cand_keys.append(alias_lookup[norm_slot])
        aliases_map = truth_data.get("slot_aliases")
        if isinstance(aliases_map, Mapping) and norm_slot in aliases_map:
            mapped = str(aliases_map[norm_slot])
            if mapped == "returning_reference_targets" and isinstance(truth_data.get("returning_reference_targets"), Mapping):
                return dict(truth_data["returning_reference_targets"])
            if mapped not in cand_keys:
                cand_keys.append(mapped)
        for container_key in ("slots", "teams", "targets"):
            container = truth_data.get(container_key)
            if isinstance(container, Mapping):
                for ck in cand_keys:
                    if ck in container and isinstance(container[ck], Mapping):
                        return dict(container[ck])
                for k, v in container.items():
                    if normalize_slot_or_team_id(str(k)) in cand_keys and isinstance(v, Mapping):
                        return dict(v)
    if isinstance(target_card, Mapping):
        card_slot = normalize_slot_or_team_id(
            str(target_card.get("slot_id") or target_card.get("team_id") or "")
        )
        card_alias = normalize_slot_or_team_id(str(target_card.get("slot_alias") or ""))
        card_aliases_raw = target_card.get("slot_aliases")
        card_aliases_norm: set[str] = set()
        if isinstance(card_aliases_raw, list):
            for item in card_aliases_raw:
                norm_item = normalize_slot_or_team_id(str(item))
                if norm_item:
                    card_aliases_norm.add(norm_item)
        if (
            not card_slot
            or card_slot == norm_slot
            or card_alias == norm_slot
            or norm_slot in card_aliases_norm
            or alias_lookup.get(norm_slot) == card_slot
        ):
            return dict(target_card)
    return None


def _resolve_expected_guardrails(
    slot_record: Mapping[str, Any],
    workflow_type: str,
    metadata: Mapping[str, Any],
    *,
    actual_element_counts: Mapping[str, int] | None = None,
    actual_charge: int | None = None,
    actual_multiplicity: int | None = None,
) -> tuple[dict[str, int] | None, int | None, int | None, str | None, str | None]:
    """Return (expected_element_counts, expected_charge, expected_multiplicity, expected_hill_formula, matched_target_id)."""
    # 1. CHEM 490CDR VdW dimer TargetCard / TruthManifest format (`targets: [...]`)
    targets_list = slot_record.get("targets")
    if isinstance(targets_list, list) and targets_list:
        req_target_id = str(metadata.get("target_id") or slot_record.get("target_id") or "").strip().lower()
        chosen_target: Mapping[str, Any] | None = None
        if req_target_id:
            for t in targets_list:
                if isinstance(t, Mapping) and str(t.get("target_id", "")).strip().lower() == req_target_id:
                    chosen_target = t
                    break
            if chosen_target is None:
                return None, None, None, None, None
        elif len(targets_list) == 1 and isinstance(targets_list[0], Mapping):
            chosen_target = targets_list[0]
        elif actual_element_counts is not None:
            norm_actual = {str(k): int(v) for k, v in sorted(actual_element_counts.items())}
            matches: list[Mapping[str, Any]] = []
            for t in targets_list:
                if not isinstance(t, Mapping):
                    continue
                for gkey in ("complex_guardrails", "monomer_a_guardrails", "monomer_b_guardrails"):
                    gb = t.get(gkey)
                    if not isinstance(gb, Mapping):
                        continue
                    ec = gb.get("element_counts")
                    if isinstance(ec, Mapping) and {str(k): int(v) for k, v in sorted(ec.items())} == norm_actual:
                        matches.append(t)
                        break
            if len(matches) == 1:
                chosen_target = matches[0]
        if chosen_target is None:
            return None, None, None, None, None

        t_id = str(chosen_target.get("target_id", ""))
        species_role = str(metadata.get("species_role") or "complex").strip().lower()
        candidate_blocks: list[Mapping[str, Any]] = []
        if species_role == "monomer_a" and isinstance(chosen_target.get("monomer_a_guardrails"), Mapping):
            candidate_blocks = [chosen_target["monomer_a_guardrails"]]
        elif species_role == "monomer_b" and isinstance(chosen_target.get("monomer_b_guardrails"), Mapping):
            candidate_blocks = [chosen_target["monomer_b_guardrails"]]
        else:
            for gkey in ("complex_guardrails", "monomer_a_guardrails", "monomer_b_guardrails"):
                gb = chosen_target.get(gkey)
                if isinstance(gb, Mapping):
                    candidate_blocks.append(gb)
        # Prefer complex_guardrails unless a monomer exact match is found for conformer/monomer runs
        selected_block = candidate_blocks[0] if candidate_blocks else None
        if actual_element_counts is not None and len(candidate_blocks) > 1:
            norm_actual = {str(k): int(v) for k, v in sorted(actual_element_counts.items())}
            for blk in candidate_blocks:
                ec = blk.get("element_counts")
                if isinstance(ec, Mapping) and {str(k): int(v) for k, v in sorted(ec.items())} == norm_actual:
                    selected_block = blk
                    break
        if isinstance(selected_block, Mapping) and isinstance(selected_block.get("element_counts"), Mapping):
            norm_counts = {str(k): int(v) for k, v in sorted(selected_block["element_counts"].items())}
            q = int(selected_block["charge"]) if "charge" in selected_block else None
            m = int(selected_block["multiplicity"]) if "multiplicity" in selected_block else None
            hf = str(selected_block.get("hill_formula") or "") or None
            return norm_counts, q, m, hf, t_id
        return None, None, None, None, t_id

    # 2. CHEM 312 TargetCard / TruthManifest compatibility format
    if workflow_type == "rxn_profile":
        nas = slot_record.get("wk10_track_b_nas_guardrails") or slot_record.get("nas_guardrails")
        if isinstance(nas, Mapping) and isinstance(nas.get("conserved_element_counts"), Mapping):
            counts = {str(k): int(v) for k, v in sorted(nas["conserved_element_counts"].items())}
            return counts, int(nas["charge"]), int(nas["multiplicity"]), None, None
    elif workflow_type == "nci_dimer":
        dimers = slot_record.get("vdw_1to1_complex_guardrails")
        if isinstance(dimers, list) and dimers:
            partner = str(metadata.get("partner_id") or "").strip()
            chosen = next(
                (d for d in dimers if isinstance(d, Mapping) and str(d.get("partner_id", "")).strip().lower() == partner.lower()),
                dimers[0] if len(dimers) == 1 else None,
            )
            if isinstance(chosen, Mapping) and isinstance(chosen.get("complex_element_counts"), Mapping):
                counts = {str(k): int(v) for k, v in sorted(chosen["complex_element_counts"].items())}
                return counts, int(chosen["charge"]), int(chosen["multiplicity"]), chosen.get("complex_hill_formula"), partner or None
    mono = slot_record.get("monomer_guardrails")
    if isinstance(mono, Mapping) and isinstance(mono.get("element_counts"), Mapping):
        counts = {str(k): int(v) for k, v in sorted(mono["element_counts"].items())}
        return counts, int(mono["charge"]), int(mono["multiplicity"]), mono.get("hill_formula"), None
    return None, None, None, None, None


def resolve_staging_slot_bundle(staging_slot_dir: Path | str) -> dict[str, Any]:
    """Fail-closed resolver for Drive append-only staging (`staging/<SLOT>/LATEST_STAGED.json`)."""
    slot_dir = Path(staging_slot_dir)
    if not slot_dir.is_dir() or slot_dir.is_symlink():
        raise FileNotFoundError(f"Staging slot directory missing or symlinked: {slot_dir}")

    pointer_path = slot_dir / "LATEST_STAGED.json"
    if not pointer_path.is_file() or pointer_path.is_symlink():
        raise FileNotFoundError(f"Missing or symlinked LATEST_STAGED.json in {slot_dir}")

    try:
        pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Malformed LATEST_STAGED.json: {exc}") from exc
    if not isinstance(pointer, Mapping):
        raise ValueError("LATEST_STAGED.json must contain a JSON object.")

    raw_slot = pointer.get("slot_id") or pointer.get("team_id") or slot_dir.name
    norm_slot = normalize_slot_or_team_id(str(raw_slot))
    if not norm_slot:
        raise ValueError(f"Invalid slot_id in LATEST_STAGED.json: {raw_slot!r}")

    bundle_rel = (
        pointer.get("bundle_relpath")
        or pointer.get("relative_path")
        or pointer.get("latest_bundle_relpath")
        or pointer.get("zip_relpath")
    )
    if not isinstance(bundle_rel, str) or not bundle_rel.strip():
        raise ValueError("LATEST_STAGED.json missing non-empty bundle_relpath (is staging slot still empty/unseeded?).")
    safe_rel, rel_err = _validate_member_relpath(bundle_rel.strip(), allow_dir=False)
    if rel_err is not None or safe_rel is None or not safe_rel.startswith("runs/") or not safe_rel.lower().endswith(".zip"):
        raise ValueError(f"Unsafe or non-canonical bundle_relpath in LATEST_STAGED.json: {bundle_rel!r}")

    resolved_slot_root = slot_dir.resolve()
    bundle_path = (resolved_slot_root / safe_rel).resolve()
    if not bundle_path.is_relative_to(resolved_slot_root / "runs"):
        raise ValueError(f"Staging bundle path escaped runs/ directory: {safe_rel!r}")
    if bundle_path.is_symlink() or not bundle_path.is_file():
        raise FileNotFoundError(f"Staged bundle missing or symlinked: {safe_rel}")

    sidecar_rel = pointer.get("sidecar_relpath") or f"{safe_rel}.sha256"
    if not isinstance(sidecar_rel, str) or not sidecar_rel.strip():
        raise ValueError("Invalid sidecar_relpath in LATEST_STAGED.json.")
    safe_sc_rel, sc_err = _validate_member_relpath(sidecar_rel.strip(), allow_dir=False)
    if sc_err is not None or safe_sc_rel is None or not safe_sc_rel.startswith("runs/"):
        raise ValueError(f"Unsafe sidecar_relpath in LATEST_STAGED.json: {sidecar_rel!r}")
    sidecar_path = (resolved_slot_root / safe_sc_rel).resolve()
    if not sidecar_path.is_relative_to(resolved_slot_root / "runs"):
        raise ValueError(f"Staging sidecar path escaped runs/ directory: {safe_sc_rel!r}")

    expected_sha_raw = pointer.get("archive_sha256") or pointer.get("sha256")
    expected_sha = expected_sha_raw.strip().lower() if isinstance(expected_sha_raw, str) and expected_sha_raw.strip() else None
    if expected_sha is not None and not _HEX64_RE.fullmatch(expected_sha):
        raise ValueError("Malformed 64-hex archive_sha256 in LATEST_STAGED.json.")

    return {
        "slot_id": norm_slot,
        "pointer_path": pointer_path,
        "bundle_zip": bundle_path,
        "sidecar_path": sidecar_path,
        "expected_pointer_sha256": expected_sha,
        "week_id": normalize_week_or_checkpoint_id(pointer.get("week_id") or pointer.get("checkpoint_id")),
        "pointer": dict(pointer),
    }


def _collect_peer_geometries(
    *,
    current_slot_id: str,
    current_bundle_path: Path,
    peer_dir: Path | None,
    truth_data: Mapping[str, Any] | None,
    explicit_peers: Sequence[Mapping[str, Any]] | None,
) -> list[dict[str, Any]]:
    peers: list[dict[str, Any]] = []
    cur_norm = (normalize_slot_or_team_id(current_slot_id) or current_slot_id).upper()
    cur_resolved = current_bundle_path.resolve()

    def _add_rec(rec: Mapping[str, Any], default_id: str, default_src: str) -> None:
        p_id = str(rec.get("slot_id") or rec.get("team_id") or default_id).upper()
        if p_id == cur_norm and rec.get("allow_same_team") is not True:
            return
        src = _sanitize_identifier_for_report(str(rec.get("source", default_src)), prefix="peer")
        raw_sha = rec.get("xyz_sha256")
        xyz_sha = raw_sha.strip().lower() if isinstance(raw_sha, str) and _HEX64_RE.fullmatch(raw_sha.strip().lower()) else None
        if isinstance(rec.get("xyz_text"), str):
            try:
                fr = parse_xyz_frames(rec["xyz_text"])[0]
                peers.append({"team_id": p_id, "source": src, "symbols": fr.symbols, "coords": fr.coords, "element_agnostic": False, "xyz_sha256": xyz_sha})
                return
            except ValueError:
                return
        for ck in ("coords", "heavy_coords", "heavy_atom_coords_angstrom", "heavy_atom_coords"):
            if isinstance(rec.get(ck), list) and rec[ck]:
                try:
                    arr = np.asarray(rec[ck], dtype=np.float64)
                except (TypeError, ValueError):
                    return
                if arr.ndim == 2 and arr.shape[1] == 3 and np.all(np.isfinite(arr)):
                    syms = None
                    for sk in ("symbols", "heavy_symbols", "heavy_atom_symbols"):
                        if isinstance(rec.get(sk), list) and len(rec[sk]) == arr.shape[0]:
                            syms = [str(s) for s in rec[sk]]
                            break
                    peers.append({
                        "team_id": p_id,
                        "source": src,
                        "symbols": syms if syms is not None else ["X"] * int(arr.shape[0]),
                        "coords": arr,
                        "element_agnostic": syms is None,
                        "xyz_sha256": xyz_sha,
                    })
                    return
        if xyz_sha is not None:
            peers.append({"team_id": p_id, "source": src, "symbols": [], "coords": np.zeros((0, 3)), "element_agnostic": True, "xyz_sha256": xyz_sha})

    if explicit_peers:
        for idx, item in enumerate(explicit_peers):
            if isinstance(item, Mapping):
                _add_rec(item, f"PEER_{idx}", f"explicit_peer_{idx}")

    if isinstance(truth_data, Mapping):
        hist = truth_data.get("historical_coordinate_fingerprints")
        entries = hist.get("entries") if isinstance(hist, Mapping) else (hist if isinstance(hist, list) else [])
        if isinstance(entries, list):
            for idx, rec in enumerate(entries):
                if isinstance(rec, Mapping):
                    _add_rec(rec, f"HIST_{idx}", f"truth_history_{idx}")

    if peer_dir is not None and peer_dir.is_dir():
        for p in sorted(peer_dir.rglob("*")):
            if not p.is_file() or p.is_symlink() or p.resolve() == cur_resolved:
                continue
            if p.suffix.lower() == ".xyz":
                p_id = (_infer_slot_or_team_from_text(p.as_posix()) or f"PEER_XYZ_{p.stem}").upper()
                if p_id == cur_norm:
                    continue
                try:
                    for f_idx, fr in enumerate(parse_xyz_frames(p.read_text(encoding="utf-8"))):
                        peers.append({"team_id": p_id, "source": f"{p.name}#frame{f_idx}", "symbols": fr.symbols, "coords": fr.coords, "element_agnostic": False, "xyz_sha256": None})
                except (OSError, UnicodeDecodeError, ValueError):
                    continue
            elif p.suffix.lower() == ".zip":
                try:
                    with zipfile.ZipFile(p, "r") as zf:
                        names = set(zf.namelist())
                        p_id = _infer_slot_or_team_from_text(p.as_posix())
                        if "handoff.json" in names:
                            h_obj = json.loads(zf.read("handoff.json").decode("utf-8"))
                            meta = h_obj.get("metadata") if isinstance(h_obj, Mapping) and isinstance(h_obj.get("metadata"), Mapping) else {}
                            if meta.get("slot_id") or meta.get("team_id"):
                                p_id = normalize_slot_or_team_id(str(meta.get("slot_id") or meta.get("team_id"))) or p_id
                        p_id_u = (p_id or f"PEER_ZIP_{p.stem}").upper()
                        if p_id_u == cur_norm:
                            continue
                        for m_name in sorted(n for n in names if n.lower().endswith(".xyz") and not n.endswith("/")):
                            safe_n, err = _validate_member_relpath(m_name, allow_dir=False)
                            if err or safe_n is None:
                                continue
                            try:
                                for f_idx, fr in enumerate(parse_xyz_frames(zf.read(safe_n).decode("utf-8"))):
                                    peers.append({"team_id": p_id_u, "source": f"{p.name}:{safe_n}#frame{f_idx}", "symbols": fr.symbols, "coords": fr.coords, "element_agnostic": False, "xyz_sha256": None})
                            except (UnicodeDecodeError, ValueError):
                                continue
                except (OSError, zipfile.BadZipFile, UnicodeDecodeError, json.JSONDecodeError):
                    continue
    return peers


def _verify_commit_via_github_api(repo_slug: str, sha: str, *, timeout_s: float = 10.0) -> tuple[bool, str, str]:
    url = f"https://api.github.com/repos/{repo_slug}/commits/{sha}"
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "CoChem-CHEM490CDR-G0G5-Validator/1.0"}
    gh_token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if isinstance(gh_token, str) and gh_token.strip():
        headers["Authorization"] = f"Bearer {gh_token.strip()}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            body = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        if exc.code in (404, 422):
            return False, "GITHUB_API_COMMIT_NOT_FOUND", f"GitHub API HTTP {exc.code} for {repo_slug}@{sha[:12]}."
        return False, "GITHUB_API_VERIFICATION_ERROR", f"GitHub API HTTP {exc.code} for {repo_slug}@{sha[:12]}."
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return False, "GITHUB_API_VERIFICATION_ERROR", f"GitHub API error for {repo_slug}@{sha[:12]}: {exc}"
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return False, "GITHUB_API_VERIFICATION_ERROR", "Malformed GitHub API response."
    if str(payload.get("sha", "")).strip().lower() != sha.lower():
        return False, "GITHUB_API_COMMIT_NOT_FOUND", f"GitHub API SHA mismatch for {repo_slug}@{sha[:12]}."
    return True, "OK", f"Verified {repo_slug}@{sha[:12]} via GitHub API."


def evaluate_neutral_vdw_protocol(
    manifest: Mapping[str, Any] | None,
    *,
    run_receipt: Mapping[str, Any] | None = None,
    failure_diagnosis: Mapping[str, Any] | None = None,
    extra_texts: Sequence[str] = (),
) -> list[tuple[str, str]]:
    """Enforce Spring 2027 neutral-VdW computational guardrails (ORCA 7.0.0 PZ81, EXIT 408/409, leg_A, basis)."""
    findings: list[tuple[str, str]] = []
    seen_codes: set[str] = set()

    def _add(code: str, msg: str) -> None:
        if code not in seen_codes:
            seen_codes.add(code)
            findings.append((code, msg))

    m = manifest if isinstance(manifest, Mapping) else {}
    meta = m.get("metadata") if isinstance(m.get("metadata"), Mapping) else {}
    rcpt = run_receipt if isinstance(run_receipt, Mapping) else {}
    diag = failure_diagnosis if isinstance(failure_diagnosis, Mapping) else {}

    method_str = str(m.get("method") or rcpt.get("method") or diag.get("attempted_method") or "")
    basis_str = str(m.get("basis") or rcpt.get("basis") or diag.get("attempted_basis") or "").strip()
    orca_ver = str(rcpt.get("orca_version") or meta.get("orca_version") or diag.get("orca_version") or "").strip()
    func_conv = str(
        rcpt.get("dft_functional_convention")
        or meta.get("dft_functional_convention")
        or diag.get("dft_functional_convention")
        or ""
    ).strip()
    exit_codes = {
        int(src["exit_code"])
        for src in (m, meta, rcpt, diag)
        if isinstance(src.get("exit_code"), int) and not isinstance(src.get("exit_code"), bool)
    }
    raw_codes: list[str] = []
    for src in (meta, rcpt, diag):
        for fc in src.get("failure_codes") or ():
            if isinstance(fc, str):
                raw_codes.append(fc)
        for k in ("error_code", "error_class", "bsse_leg", "orca_keywords"):
            if isinstance(src.get(k), str):
                raw_codes.append(src[k])
    corpus = " ".join([method_str, orca_ver, func_conv, *raw_codes, *extra_texts])

    if (orca_ver.startswith("6.1.1") or func_conv.upper() == "VWN5" or _ORCA_611_VWN5_RE.search(corpus)):
        _add(
            "ORCA_6_1_1_VWN5_VS_7_0_0_PZ81_MISMATCH",
            "Legacy ORCA 6.1.1 / VWN5 convention detected; Spring 2027 CHEM 490CDR locks ORCA 7.0.0 PZ81.",
        )
    if 408 in exit_codes or _DLPNO_KW_RE.search(corpus) or "EXIT_408" in corpus.upper():
        _add(
            "EXIT_408_DLPNO_BANNED",
            "DLPNO keyword or EXIT 408 detected; DLPNO approximations are banned in CHEM 490CDR VdW workflows.",
        )
    target_cont = str(
        m.get("target_continuation")
        or meta.get("target_continuation")
        or rcpt.get("target_continuation")
        or diag.get("target_continuation")
        or ""
    ).strip().lower()
    gpu_mode_indicated = target_cont == "colab_gpu" or bool(_GPU_MODE_HINT_RE.search(corpus))
    if (
        409 in exit_codes
        or _GPU_EXPLICIT_FAULT_RE.search(corpus)
        or (gpu_mode_indicated and _GPU_BANNED_KW_RE.search(corpus))
    ):
        _add(
            "EXIT_409_GPU_BANNED_KEYWORD",
            "GPU-banned keyword or EXIT 409 detected; remove unsupported GPU keywords or route to the department Linux workstation CPU.",
        )
    bsse_leg = str(rcpt.get("bsse_leg") or meta.get("bsse_leg") or diag.get("bsse_leg") or "").strip().lower()
    if (
        bsse_leg == "leg_a"
        or rcpt.get("monomer_scrape_trap") is True
        or diag.get("monomer_scrape_trap") is True
        or _LEG_A_TRAP_RE.search(corpus)
    ):
        _add(
            "LEG_A_MONOMER_SCRAPE_TRAP",
            "leg_A monomer-only scrape detected; BSSE dimer binding requires full complex + ghost-orbital monomer legs.",
        )
    wf_type = str(m.get("workflow_type") or "").strip().lower()
    if wf_type == "nci_dimer" and basis_str and _MINIMAL_VDW_BASIS_RE.fullmatch(basis_str):
        _add(
            "INVALID_VDW_BASIS",
            f"Basis {basis_str!r} is insufficient for neutral VdW dimer benchmarks; use augmented TZ/QZ (e.g., aug-cc-pVTZ).",
        )
    return findings


def triage_failed_run(
    *,
    outcome: str,
    failure_diagnosis: Mapping[str, Any] | None,
    protocol_findings: Sequence[tuple[str, str]],
) -> dict[str, Any]:
    """Validate FAILURE_DIAGNOSIS.json on FAILED/TIMEOUT runs and emit zero-PII coaching actions."""
    out_norm = str(outcome or "FINISHED").strip().upper()
    valid_diag = True
    diag_errors: list[str] = []
    coaching: list[str] = []

    if out_norm not in {"FAILED", "TIMEOUT"}:
        return {"is_failed_run": False, "outcome": out_norm, "diagnosis_valid": True, "diagnosis_errors": [], "coaching_actions": []}

    if not isinstance(failure_diagnosis, Mapping) or not failure_diagnosis:
        valid_diag = False
        diag_errors.append("MISSING_FAILURE_DIAGNOSIS_JSON")
        coaching.append("Include a zero-PII FAILURE_DIAGNOSIS.json capturing exit_code, error_class, and sanitized log excerpt.")
    else:
        diag_out = str(failure_diagnosis.get("outcome") or "").strip().upper()
        if diag_out not in {"FAILED", "TIMEOUT"}:
            valid_diag = False
            diag_errors.append("INVALID_FAILURE_DIAGNOSIS_OUTCOME")
        if not (failure_diagnosis.get("error_class") or failure_diagnosis.get("failure_codes") or failure_diagnosis.get("exit_code") is not None):
            valid_diag = False
            diag_errors.append("INCOMPLETE_FAILURE_DIAGNOSIS")
        serialized = json.dumps(dict(failure_diagnosis), sort_keys=True, ensure_ascii=False)
        if _scan_text_for_pii(serialized) or _scan_text_for_secrets(serialized):
            valid_diag = False
            diag_errors.append("PII_IN_FAILURE_DIAGNOSIS")

    code_set = {c for c, _ in protocol_findings}
    if isinstance(failure_diagnosis, Mapping):
        for fc in failure_diagnosis.get("failure_codes") or ():
            if isinstance(fc, str):
                code_set.add(fc.strip().upper())

    if "EXIT_408_DLPNO_BANNED" in code_set or "EXIT_408" in code_set:
        coaching.append("EXIT 408 (DLPNO ban): Replace DLPNO-CCSD(T) with canonical CCSD(T)-F12 or wB97M-V/aug-cc-pVTZ.")
    if "EXIT_409_GPU_BANNED_KEYWORD" in code_set or "EXIT_409" in code_set:
        coaching.append("EXIT 409 (GPU keyword ban): Remove GPU-incompatible keywords (e.g., NumFreq/CCSD(T) on GPU) or route to the department Linux workstation CPU.")
    if "ORCA_6_1_1_VWN5_VS_7_0_0_PZ81_MISMATCH" in code_set:
        coaching.append("ORCA 7.0.0 PZ81 lock: Re-run monomers and complex consistently under ORCA 7.0.0 PZ81 (never mix 6.1.1 VWN5 energies).")
    if "LEG_A_MONOMER_SCRAPE_TRAP" in code_set:
        coaching.append("leg_A monomer trap: Verify counterpoise BSSE parser extracts dimer + ghosted monomer A + ghosted monomer B energies.")
    if out_norm == "TIMEOUT":
        coaching.append("TIMEOUT triage: Check walltime budget, restart from last converged geometry/checkpoint, and split dense PES grids.")
    if not coaching:
        coaching.append("Inspect sanitized stderr/log excerpt in FAILURE_DIAGNOSIS.json, fix input keywords/geometry, and restage append-only.")

    return {
        "is_failed_run": True,
        "outcome": out_norm,
        "diagnosis_valid": valid_diag,
        "diagnosis_errors": sorted(set(diag_errors)),
        "coaching_actions": coaching,
    }


def _render_feedback_card_md(report: Mapping[str, Any]) -> str:
    slot_id = str(report.get("team_id") or "SLOT_UNVERIFIED")
    week_id = str(report.get("week_id") or "W00")
    status = "PASS" if report.get("overall_status") == "PASS" else "ACTION-REQUIRED"
    outcome = str(report.get("outcome") or "FINISHED")
    raw_sha = str(report.get("archive_sha256", "")).strip().lower()
    sha_short = raw_sha[:16] if _HEX64_RE.fullmatch(raw_sha) else "UNAVAILABLE"
    lines = [
        f"# CHEM 490CDR G0-G5 Validation Card — {slot_id} ({week_id})",
        "",
        f"- **Status:** `{status}` | **Outcome:** `{outcome}`",
        f"- **Archive Digest:** `sha256:{sha_short}...`",
        f"- **Validated (UTC):** `{report.get('validated_at_utc', '')}`",
        "",
        "| Gate | Status | Codes |",
        "| :--- | :--- | :--- |",
    ]
    for gid in ("G0", "G1", "G2", "G3", "G4", "G5"):
        g = report["gates"][gid]
        codes = ", ".join(f"`{c}`" for c in g.get("codes", [])) if g.get("codes") else "NONE"
        lines.append(f"| **{gid}** | `{g.get('status')}` | {codes} |")
    triage = report.get("failed_run_triage")
    if isinstance(triage, Mapping) and triage.get("is_failed_run"):
        lines.extend(["", "## Failed-Run Triage & Coaching", ""])
        for action in triage.get("coaching_actions") or ():
            lines.append(f"- {action}")
    lines.append("")
    rendered = "\n".join(lines) + "\n"
    if _scan_text_for_pii(rendered) or _scan_text_for_secrets(rendered):
        raise ValueError("FERPA zero-PII/secret invariant violated in rendered feedback card.")
    return rendered


def validate_490cdr_bundle(
    bundle_zip: Path | str | None = None,
    *,
    staging_slot_dir: Path | str | None = None,
    sidecar_path: Path | str | None = None,
    truth_manifest_path: Path | str | None = None,
    target_card_path: Path | str | None = None,
    peer_dir: Path | str | None = None,
    peer_geometries: Sequence[Mapping[str, Any]] | None = None,
    out_dir: Path | str | None = None,
    team_id: str | None = None,
    week_id: str | None = None,
    verify_github_api: bool = False,
) -> dict[str, Any]:
    """Run deterministic fail-closed G0-G5 validation on a CHEM 490CDR or CHEM 312 handoff bundle."""
    staging_info: dict[str, Any] | None = None
    expected_pointer_sha: str | None = None

    if staging_slot_dir is not None:
        staging_info = resolve_staging_slot_bundle(staging_slot_dir)
        zip_path = Path(staging_info["bundle_zip"])
        resolved_sidecar = Path(sidecar_path) if sidecar_path is not None else Path(staging_info["sidecar_path"])
        expected_pointer_sha = staging_info.get("expected_pointer_sha256")
        if team_id is None:
            team_id = staging_info["slot_id"]
        if week_id is None and staging_info.get("week_id"):
            week_id = staging_info["week_id"]
    elif bundle_zip is not None:
        zip_path = Path(bundle_zip)
        resolved_sidecar = Path(sidecar_path) if sidecar_path is not None else Path(f"{zip_path}.sha256")
    else:
        raise ValueError("Must provide either bundle_zip or staging_slot_dir.")

    truth_data: dict[str, Any] | None = None
    if truth_manifest_path is not None:
        truth_data = json.loads(Path(truth_manifest_path).read_text(encoding="utf-8"))

    target_card_data: dict[str, Any] | None = None
    if target_card_path is not None:
        target_card_data = json.loads(Path(target_card_path).read_text(encoding="utf-8"))

    g0 = GateResult("G0", "Cryptographic & Archive Integrity")
    g1 = GateResult("G1", "Target Identity, Commit Provenance & Placeholder Guard")
    g2 = GateResult("G2", "Geometry Sanity & Kabsch-Hungarian Copy Screen")
    g3 = GateResult("G3", "Diffuse-Anion Basis & Stationary-Point Character")
    g4 = GateResult("G4", "Mass-Balance & Frame Conservation")
    g5 = GateResult("G5", "Zero-PII, Secrets & Proprietary Binary Hygiene")

    archive_sha = ""
    manifest: dict[str, Any] | None = None
    member_bytes: dict[str, bytes] = {}
    safe_to_inspect_contents = False

    # ------------------------------------------------------------------
    # G0: Cryptographic & Archive Integrity
    # ------------------------------------------------------------------
    if not zip_path.is_file() or zip_path.is_symlink():
        g0.fail("ARCHIVE_MISSING", f"Bundle archive is missing or symlinked: {zip_path.name}")
    else:
        archive_size = zip_path.stat().st_size
        g0.metrics["archive_bytes"] = archive_size
        if archive_size > V2_MAX_ARCHIVE_BYTES:
            g0.fail("ARCHIVE_LIMIT_EXCEEDED", f"Bundle archive exceeds {V2_MAX_ARCHIVE_BYTES} bytes.")

        archive_sha = _sha256_file(zip_path)
        g0.metrics["archive_sha256"] = archive_sha

        if expected_pointer_sha is not None and expected_pointer_sha != archive_sha:
            g0.fail(
                "STAGING_POINTER_SHA256_MISMATCH",
                f"LATEST_STAGED.json archive_sha256 ({expected_pointer_sha[:16]}...) != bundle SHA-256 ({archive_sha[:16]}...).",
            )

        if not resolved_sidecar.is_file() or resolved_sidecar.is_symlink():
            g0.fail("MISSING_SHA256_SIDECAR", f"Missing required .sha256 sidecar for {zip_path.name}.")
        else:
            expected_digest, sidecar_err = _parse_sidecar_digest(resolved_sidecar, zip_path.name)
            if sidecar_err is not None or expected_digest is None:
                g0.fail("TAMPERED_SHA256", sidecar_err or "Malformed .sha256 sidecar.")
            elif expected_digest != archive_sha:
                g0.fail("TAMPERED_SHA256", f"SHA-256 sidecar mismatch for {zip_path.name}.")
            else:
                g0.metrics["sidecar_verified"] = True

        try:
            with zipfile.ZipFile(zip_path, "r") as zf:
                infos = zf.infolist()
                if len(infos) == 0 or len(infos) > V2_MAX_MEMBERS:
                    g0.fail("ARCHIVE_LIMIT_EXCEEDED", f"ZIP member count {len(infos)} outside 1..{V2_MAX_MEMBERS}.")
                seen_names: set[str] = set()
                file_names: set[str] = set()
                total_uncompressed = 0
                zip_structural_safe = True

                for info in infos:
                    raw_name = info.filename
                    if raw_name in seen_names:
                        g0.fail("DUPLICATE_ZIP_MEMBER", f"Duplicate ZIP member entry: {raw_name!r}")
                        zip_structural_safe = False
                        continue
                    seen_names.add(raw_name)
                    if info.flag_bits & 0x1:
                        g0.fail("ENCRYPTED_ZIP_MEMBER", f"Encrypted ZIP member forbidden: {raw_name!r}")
                        zip_structural_safe = False
                        continue
                    unix_mode = (info.external_attr >> 16) & 0o170000
                    if unix_mode == stat.S_IFLNK:
                        g0.fail("SYMLINK_FORBIDDEN", f"Symlink entry forbidden in archive: {raw_name!r}")
                        zip_structural_safe = False
                        continue
                    safe_name, path_err = _validate_member_relpath(raw_name, allow_dir=True)
                    if path_err is not None or safe_name is None:
                        g0.fail(path_err or "ZIP_SLIP", f"Unsafe archive member path: {raw_name!r}")
                        zip_structural_safe = False
                        continue
                    total_uncompressed += int(info.file_size)
                    if total_uncompressed > V2_MAX_UNCOMPRESSED_BYTES:
                        g0.fail("ARCHIVE_LIMIT_EXCEEDED", "Uncompressed archive size exceeds 128 MiB limit.")
                        zip_structural_safe = False
                        break
                    if not info.is_dir():
                        file_names.add(safe_name)

                if zip_structural_safe:
                    for fname in sorted(file_names):
                        member_bytes[fname] = zf.read(fname)

                    if "handoff.json" not in member_bytes:
                        g0.fail("HANDOFF_SCHEMA_INVALID", "Archive missing required handoff.json.")
                    else:
                        try:
                            parsed_h = json.loads(member_bytes["handoff.json"].decode("utf-8"))
                            if not isinstance(parsed_h, dict):
                                raise ValueError("handoff.json must be a JSON object")
                            manifest = parsed_h
                        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                            g0.fail("HANDOFF_SCHEMA_INVALID", f"Malformed handoff.json: {exc}")

                    if "AI_Usage_Log.md" not in member_bytes:
                        g0.fail("MISSING_AI_USAGE_LOG", "Archive missing required AI_Usage_Log.md.")
                    else:
                        try:
                            if not member_bytes["AI_Usage_Log.md"].decode("utf-8").strip():
                                g0.fail("MISSING_AI_USAGE_LOG", "AI_Usage_Log.md is empty.")
                        except UnicodeDecodeError:
                            g0.fail("MISSING_AI_USAGE_LOG", "AI_Usage_Log.md is not valid UTF-8.")

                    if manifest is not None:
                        if manifest.get("schema") != SCHEMA_HANDOFF_V2:
                            g0.fail("HANDOFF_SCHEMA_INVALID", f"Expected schema {SCHEMA_HANDOFF_V2!r}.")
                        if manifest.get("workflow_type") not in V2_ALLOWED_WORKFLOW_TYPES:
                            g0.fail("HANDOFF_SCHEMA_INVALID", "Invalid workflow_type in handoff.json.")
                        if not _is_strict_int(manifest.get("charge")) or manifest.get("charge") not in V2_ALLOWED_CHARGES:
                            g0.fail("HANDOFF_SCHEMA_INVALID", "Invalid charge in handoff.json.")
                        if not _is_strict_int(manifest.get("multiplicity")) or manifest.get("multiplicity") not in V2_ALLOWED_MULTIPLICITIES:
                            g0.fail("HANDOFF_SCHEMA_INVALID", "Invalid multiplicity in handoff.json.")
                        if manifest.get("length_unit") != "angstrom":
                            g0.fail("HANDOFF_SCHEMA_INVALID", "handoff.json length_unit must be 'angstrom'.")
                        if not isinstance(manifest.get("hessian_calculated"), bool):
                            g0.fail("HANDOFF_SCHEMA_INVALID", "hessian_calculated must be boolean.")
                        if manifest.get("solvation") not in V2_ALLOWED_SOLVATIONS:
                            g0.fail("HANDOFF_SCHEMA_INVALID", "Invalid solvation in handoff.json.")
                        if manifest.get("target_continuation") not in V2_ALLOWED_TARGET_CONTINUATIONS:
                            g0.fail("HANDOFF_SCHEMA_INVALID", "Invalid target_continuation in handoff.json.")
                        commit_raw = manifest.get("commit")
                        if not isinstance(commit_raw, str) or not _HEX40_RE.fullmatch(commit_raw.strip().lower()):
                            g0.fail("HANDOFF_SCHEMA_INVALID", "Invalid 40-hex commit SHA in handoff.json.")
                        for req_str in ("method", "basis", "primary_xyz", "starting_xyz", "course_id", "input_name", "repository", "run_id"):
                            val = manifest.get(req_str)
                            if not isinstance(val, str) or not val.strip():
                                g0.fail("HANDOFF_SCHEMA_INVALID", f"Missing/empty required field {req_str!r} in handoff.json.")
                        for ref_geom_key in ("primary_xyz", "starting_xyz", "ensemble_xyz"):
                            ref_val = manifest.get(ref_geom_key)
                            if isinstance(ref_val, str) and ref_val.strip():
                                s_ref, err_ref = _validate_member_relpath(ref_val, allow_dir=False)
                                if err_ref is not None or s_ref is None:
                                    g0.fail("HANDOFF_SCHEMA_INVALID", f"Unsafe relative path in {ref_geom_key!r}.")
                                elif s_ref not in file_names:
                                    g0.fail("MISSING_REFERENCED_GEOMETRY", f"Referenced {ref_geom_key} missing from archive.")

                        files_sha = manifest.get("files_sha256")
                        if not isinstance(files_sha, dict) or not files_sha:
                            g0.fail("INVENTORY_MISMATCH", "handoff.json missing non-empty files_sha256 mapping.")
                        else:
                            norm_checksums: dict[str, str] = {}
                            for m_raw, sha_raw in files_sha.items():
                                s_m, err_m = _validate_member_relpath(str(m_raw), allow_dir=False)
                                if err_m or s_m is None or s_m == "handoff.json":
                                    g0.fail("INVENTORY_MISMATCH", "Invalid files_sha256 member key.")
                                    continue
                                if not isinstance(sha_raw, str) or not _HEX64_RE.fullmatch(sha_raw.lower()):
                                    g0.fail("MEMBER_SHA256_MISMATCH", f"Malformed SHA-256 for {s_m}.")
                                    continue
                                norm_checksums[s_m] = sha_raw.lower()
                            if file_names != (set(norm_checksums.keys()) | {"handoff.json"}):
                                g0.fail("INVENTORY_MISMATCH", "Archive file inventory disagrees with files_sha256 + handoff.json.")
                            for m_name, exp_m_sha in sorted(norm_checksums.items()):
                                if m_name in member_bytes and _sha256_bytes(member_bytes[m_name]) != exp_m_sha:
                                    g0.fail("MEMBER_SHA256_MISMATCH", f"Checksum mismatch for member {m_name}.")

                        safe_to_inspect_contents = True
        except (zipfile.BadZipFile, NotImplementedError, RuntimeError, zlib.error, EOFError, OSError) as exc:
            g0.fail("CORRUPT_OR_UNSUPPORTED_ARCHIVE", f"Corrupted or unsupported ZIP archive: {exc}")

    meta = manifest.get("metadata") if (manifest and isinstance(manifest.get("metadata"), Mapping)) else {}
    meta_slot_raw = meta.get("slot_id") or meta.get("team_id")
    meta_week_raw = meta.get("checkpoint_id") or meta.get("week_id")
    tc_slot_raw = (
        (target_card_data.get("slot_id") or target_card_data.get("team_id"))
        if isinstance(target_card_data, Mapping)
        else None
    )

    resolved_slot_id = (
        normalize_slot_or_team_id(team_id)
        or normalize_slot_or_team_id(str(meta_slot_raw) if meta_slot_raw else None)
        or _infer_slot_or_team_from_text(zip_path.name)
        or normalize_slot_or_team_id(str(tc_slot_raw) if tc_slot_raw else None)
        or "SLOT_UNVERIFIED"
    )
    resolved_week_id = (
        normalize_week_or_checkpoint_id(week_id)
        or normalize_week_or_checkpoint_id(str(meta_week_raw) if meta_week_raw else None)
        or _infer_week_or_checkpoint_from_text(zip_path.name)
        or "W00"
    )

    parsed_xyz_by_member: dict[str, list[ParsedXYZFrame]] = {}
    rxn_manifest: dict[str, Any] | None = None
    run_receipt_doc: dict[str, Any] | None = None
    failure_diag_doc: dict[str, Any] | None = None
    run_outcome = "FINISHED"
    failed_run_triage_result: dict[str, Any] = {
        "is_failed_run": False,
        "outcome": "FINISHED",
        "diagnosis_valid": True,
        "diagnosis_errors": [],
        "coaching_actions": [],
    }

    if not safe_to_inspect_contents or manifest is None:
        for gate in (g1, g2, g3, g4, g5):
            gate.fail("UPSTREAM_G0_INTEGRITY_FAILED", "Skipped downstream inspection because G0 failed.")
    else:
        for target_name, attr_slot in (("run_receipt.json", "receipt"), ("FAILURE_DIAGNOSIS.json", "diag")):
            match_key = next((k for k in member_bytes if Path(k).name.lower() == target_name.lower()), None)
            if match_key is not None:
                try:
                    parsed_obj = json.loads(member_bytes[match_key].decode("utf-8"))
                    if isinstance(parsed_obj, dict):
                        if attr_slot == "receipt":
                            run_receipt_doc = parsed_obj
                        else:
                            failure_diag_doc = parsed_obj
                except (UnicodeDecodeError, json.JSONDecodeError):
                    g0.fail("INVALID_RUN_METADATA_JSON", f"Malformed JSON in {match_key}.")

        raw_outcome = (
            (staging_info["pointer"].get("outcome") if isinstance(staging_info, Mapping) and isinstance(staging_info.get("pointer"), Mapping) else None)
            or manifest.get("outcome")
            or (run_receipt_doc.get("outcome") if isinstance(run_receipt_doc, Mapping) else None)
            or (failure_diag_doc.get("outcome") if isinstance(failure_diag_doc, Mapping) else None)
            or ("FAILED" if failure_diag_doc is not None else "FINISHED")
        )
        run_outcome = str(raw_outcome).strip().upper()
        if run_outcome not in ALLOWED_RUN_OUTCOMES:
            g0.fail("INVALID_RUN_OUTCOME", f"Unsupported run outcome {run_outcome!r}.")
            run_outcome = "FAILED"
        charge = int(manifest["charge"]) if _is_strict_int(manifest.get("charge")) else 0
        mult = int(manifest["multiplicity"]) if _is_strict_int(manifest.get("multiplicity")) else 1
        wf_type = str(manifest.get("workflow_type", "nci_dimer"))
        primary_xyz_name = str(manifest.get("primary_xyz", "refined.xyz"))
        starting_xyz_name = str(manifest.get("starting_xyz", "input.xyz"))

        for m_name in sorted(member_bytes):
            if m_name.lower().endswith(".xyz"):
                try:
                    parsed_xyz_by_member[m_name] = parse_xyz_frames(member_bytes[m_name].decode("utf-8"), charge=charge)
                except (UnicodeDecodeError, ValueError) as exc:
                    g2.fail("XYZ_PARSE_ERROR", f"Failed to parse XYZ member {m_name}: {exc}")

        if "rxn_export_v1/rxn_manifest.json" in member_bytes:
            try:
                loaded_rxn = json.loads(member_bytes["rxn_export_v1/rxn_manifest.json"].decode("utf-8"))
                if isinstance(loaded_rxn, dict):
                    rxn_manifest = loaded_rxn
            except (UnicodeDecodeError, json.JSONDecodeError):
                rxn_manifest = None

        # ------------------------------------------------------------------
        # G1: Target Identity, Commit Provenance & Real Placeholder Guard
        # ------------------------------------------------------------------
        for _raw_lbl, _raw_val in (("team_id", team_id), ("metadata.slot_id/team_id", meta_slot_raw)):
            if _raw_val is not None and str(_raw_val).strip() and normalize_slot_or_team_id(str(_raw_val)) is None:
                g1.fail(
                    "INVALID_SLOT_OR_TEAM_ID",
                    f"Explicit {_raw_lbl} {_raw_val!r} is invalid; TEAM_00 and malformed slot/team IDs are rejected fail-closed.",
                )
        if not SLOT_OR_TEAM_RE.fullmatch(resolved_slot_id):
            g1.fail(
                "INVALID_SLOT_OR_TEAM_ID",
                f"Slot/Team ID {resolved_slot_id!r} must match VDW01_HCOOH_HSH, VDW02_HCOOH_NNO, "
                "VDW03_H2_SO2, S01_H2_OCS, S02_HCOOH_OCS (or aliases), or TEAM_01..TEAM_99.",
            )
        if resolved_week_id == "W00" or not WEEK_OR_CHECKPOINT_RE.fullmatch(resolved_week_id):
            g1.fail("INVALID_WEEK_OR_CHECKPOINT_ID", f"Week/checkpoint ID {resolved_week_id!r} must be W01..W16 or B1..B6.")

        # Check consistency across slot sources
        slot_sources: set[str] = set()
        for cand in (team_id, meta_slot_raw, _infer_slot_or_team_from_text(zip_path.name), tc_slot_raw):
            n_cand = normalize_slot_or_team_id(str(cand)) if cand else None
            if n_cand:
                slot_sources.add(n_cand)
        if len(slot_sources) > 1:
            g1.fail("CONFLICTING_SLOT_ID", f"Conflicting slot/team identifiers: {sorted(slot_sources)}.")

        # Scan all UTF-8 text artifacts in bundle for standalone forbidden placeholders
        placeholder_hits: dict[str, list[str]] = {}
        for m_name, raw_data in sorted(member_bytes.items()):
            if b"\x00" in raw_data:
                continue
            try:
                decoded_txt = raw_data.decode("utf-8")
            except UnicodeDecodeError:
                continue
            hits = scan_text_for_forbidden_placeholders(decoded_txt)
            if hits:
                safe_m = _sanitize_identifier_for_report(m_name, prefix="member")
                placeholder_hits[safe_m] = hits
                g1.fail(
                    "FORBIDDEN_PLACEHOLDER_DETECTED",
                    f"Forbidden placeholder token(s) {hits} detected in archive member {safe_m}.",
                )
        g1.metrics["forbidden_placeholder_hits"] = placeholder_hits

        # TargetCard / TruthManifest stoichiometry + Q + 2S+1 verification
        slot_rec: dict[str, Any] | None = None
        if truth_data is None and target_card_data is None:
            g1.fail("MISSING_TRUTH_OR_TARGET_CARD", "Target identity requires a TruthManifest or TargetCard.")
        else:
            slot_rec = _extract_slot_record_from_truth(truth_data, target_card_data, resolved_slot_id)

        primary_frames = parsed_xyz_by_member.get(primary_xyz_name)
        if not primary_frames:
            g1.fail("PRIMARY_XYZ_MISSING", f"Required primary_xyz member {primary_xyz_name!r} missing or unparseable.")
        else:
            prim = primary_frames[0]
            g1.metrics["actual_formula"] = prim.formula
            g1.metrics["actual_element_counts"] = prim.element_counts
            g1.metrics["charge"] = charge
            g1.metrics["multiplicity"] = mult

            n_electrons = sum(V2_ALLOWED_ELEMENTS[s] for s in prim.symbols) - charge
            unpaired = mult - 1
            if n_electrons < 1 or n_electrons < unpaired or (n_electrons % 2) != (unpaired % 2):
                g1.fail("ELECTRON_PARITY_MISMATCH", f"Electron count {n_electrons} incompatible with Q={charge}, 2S+1={mult}.")

            if slot_rec is None and (truth_data is not None or target_card_data is not None):
                g1.fail("TARGET_CARD_SLOT_MISMATCH", f"No TargetCard/TruthManifest entry matched {resolved_slot_id}.")
            elif slot_rec is not None:
                exp_counts, exp_q, exp_m, exp_formula, matched_tid = _resolve_expected_guardrails(
                    slot_rec,
                    wf_type,
                    meta,
                    actual_element_counts=prim.element_counts,
                    actual_charge=charge,
                    actual_multiplicity=mult,
                )
                g1.metrics["matched_target_id"] = matched_tid
                g1.metrics["expected_element_counts"] = exp_counts
                g1.metrics["expected_formula"] = exp_formula
                if exp_counts is None or exp_q is None or exp_m is None:
                    g1.fail("TARGET_IDENTITY_MISMATCH", f"Could not resolve target guardrails for {resolved_slot_id} ({wf_type}).")
                elif prim.element_counts != exp_counts or charge != exp_q or mult != exp_m:
                    if exp_formula and prim.formula != exp_formula:
                        g1.fail("WRONG_HILL_FORMULA", f"Hill formula {prim.formula} != expected {exp_formula}.")
                    g1.fail(
                        "TARGET_IDENTITY_MISMATCH",
                        f"Bundle ({prim.formula}, {prim.element_counts}, Q={charge}, 2S+1={mult}) disagrees with "
                        f"{resolved_slot_id} expected ({exp_formula}, {exp_counts}, Q={exp_q}, 2S+1={exp_m}).",
                    )
                elif exp_formula and prim.formula != exp_formula:
                    g1.fail("WRONG_HILL_FORMULA", f"Hill formula {prim.formula} != expected {exp_formula}.")
                    g1.fail("TARGET_IDENTITY_MISMATCH", f"Hill formula {prim.formula} != expected {exp_formula}.")

        # Signoff & Commit SHA provenance
        is_490_slot = is_chem490cdr_slot(resolved_slot_id)
        signoff_ok = (meta.get("seat_l_signoff") is True) or (is_490_slot and meta.get("researcher_signoff") is True)
        g1.metrics["signoff_verified"] = signoff_ok
        if not signoff_ok:
            g1.fail("MISSING_SEAT_L_SIGNOFF", "metadata.seat_l_signoff (or researcher_signoff for CHEM490CDR) must be True.")

        pillar_commits = meta.get("pillar_owner_commits")
        verified_shas: list[tuple[str, str | None]] = []
        manifest_commit = str(manifest.get("commit", "")).strip().lower()
        manifest_repo_slug = _normalize_repo_slug(manifest.get("repository"))
        if _HEX40_RE.fullmatch(manifest_commit):
            verified_shas.append((manifest_commit, manifest_repo_slug))

        if isinstance(pillar_commits, Mapping) and pillar_commits:
            norm_pillar_shas: dict[str, str] = {}
            for p_name, p_ref in pillar_commits.items():
                p_key = str(p_name)
                if not is_490_slot and p_key not in VALID_PILLARS:
                    g1.fail("INVALID_PILLAR_ID", f"Unknown pillar ID: {p_key!r}.")
                sha_str, repo_slug, _auth = _parse_pillar_commit_ref(p_ref)
                if sha_str is None:
                    g1.fail("INVALID_PILLAR_COMMIT_SHA", f"Invalid 40-hex commit SHA for {p_key}.")
                    continue
                norm_pillar_shas[p_key] = sha_str
                verified_shas.append((sha_str, repo_slug or manifest_repo_slug))
            if not is_490_slot and len(norm_pillar_shas) >= 2 and len(set(norm_pillar_shas.values())) < len(norm_pillar_shas):
                if meta.get("seat_l_exemption") is not True:
                    g1.fail("DUPLICATE_PILLAR_COMMIT_SHA", "Duplicate commit SHA across >=2 rotated pillars.")
        elif not is_490_slot:
            g1.fail("MISSING_PILLAR_OWNER_COMMITS", "metadata.pillar_owner_commits must be a non-empty mapping for TEAM_XX.")

        if verify_github_api:
            for sha_val, slug in verified_shas:
                if not slug:
                    g1.fail("GITHUB_API_VERIFICATION_ERROR", f"Missing owner/repo slug for commit {sha_val[:12]}.")
                    continue
                ok_gh, gh_code, gh_msg = _verify_commit_via_github_api(slug, sha_val)
                if not ok_gh:
                    g1.fail(gh_code, gh_msg)
        g1.metrics["verify_github_api"] = bool(verify_github_api)

        # ------------------------------------------------------------------
        # G2: Geometry Sanity & Kabsch-Hungarian Cross-Group Copy Screen
        # ------------------------------------------------------------------
        min_dist_overall: float | None = None
        max_gap_overall: float | None = None
        frames_for_copy_screen: list[tuple[str, ParsedXYZFrame]] = []

        for m_name, flist in sorted(parsed_xyz_by_member.items()):
            for f_idx, fr in enumerate(flist):
                label = f"{m_name}#frame{f_idx}"
                gm = _geometry_sanity_metrics(fr)
                if not gm["finite"]:
                    g2.fail("NON_FINITE_COORDINATES", f"Non-finite XYZ coordinates in {label}.")
                    continue
                md = gm["min_interatomic_distance_angstrom"]
                nh = gm["max_nearest_heavy_atom_distance_angstrom"]
                hmst = gm["max_heavy_mst_edge_angstrom"]
                amst = gm["max_all_atom_mst_edge_angstrom"]
                if md is not None:
                    min_dist_overall = md if min_dist_overall is None else min(min_dist_overall, md)
                    if md <= CLASH_FLOOR_ANGSTROM:
                        g2.fail("COVALENT_CLASH", f"Interatomic clash in {label}: min r_ij = {md:.4f} A <= {CLASH_FLOOR_ANGSTROM:.2f} A.")
                gap_val = max(x for x in (nh, hmst, amst) if x is not None)
                max_gap_overall = gap_val if max_gap_overall is None else max(max_gap_overall, gap_val)
                if gap_val > EXPLODED_FRAGMENT_MAX_ANGSTROM:
                    g2.fail("EXPLODED_FRAGMENT", f"Exploded/disconnected fragment in {label}: max gap = {gap_val:.3f} A > {EXPLODED_FRAGMENT_MAX_ANGSTROM:.1f} A.")
                if m_name == primary_xyz_name or m_name.startswith("rxn_export_v1/"):
                    frames_for_copy_screen.append((label, fr))

        g2.metrics["min_interatomic_distance_angstrom"] = min_dist_overall
        g2.metrics["max_fragment_gap_angstrom"] = max_gap_overall

        peers = _collect_peer_geometries(
            current_slot_id=resolved_slot_id,
            current_bundle_path=zip_path,
            peer_dir=Path(peer_dir) if peer_dir is not None else None,
            truth_data=truth_data,
            explicit_peers=peer_geometries,
        )
        g2.metrics["peers_screened_count"] = len(peers)

        min_peer_rmsd: float | None = None
        matched_peer: str | None = None
        suspected_copy = False
        for src_label, fr in frames_for_copy_screen:
            src_member = src_label.split("#", 1)[0]
            src_sha = _sha256_bytes(member_bytes[src_member]) if src_member in member_bytes else None
            for peer in peers:
                rmsd: float | None = None
                if peer.get("xyz_sha256") and src_sha and peer["xyz_sha256"] == src_sha:
                    rmsd = 0.0
                elif len(peer.get("symbols") or ()) > 0:
                    rmsd = kabsch_hungarian_heavy_atom_rmsd(
                        fr.symbols,
                        fr.coords,
                        peer["symbols"],
                        peer["coords"],
                        check_enantiomer_reflection=True,
                        ignore_elements=bool(peer.get("element_agnostic", False)),
                    )
                if rmsd is None:
                    continue
                if min_peer_rmsd is None or rmsd < min_peer_rmsd:
                    min_peer_rmsd = rmsd
                    matched_peer = str(peer["team_id"])
                if rmsd < CROSS_TEAM_COPY_RMSD_THRESHOLD_ANGSTROM:
                    suspected_copy = True
                    g2.fail(
                        "SUSPECTED_CROSS_GROUP_COPY",
                        f"Geometry {src_label} matches peer {peer['team_id']} with Kabsch-Hungarian RMSD = {rmsd:.3e} A < {CROSS_TEAM_COPY_RMSD_THRESHOLD_ANGSTROM:.1e} A.",
                    )
        g2.metrics["min_peer_rmsd_angstrom"] = min_peer_rmsd
        g2.metrics["matched_peer_team_id"] = matched_peer

        # ------------------------------------------------------------------
        # G3: Diffuse-Anion Basis & Stationary-Point Character
        # ------------------------------------------------------------------
        basis_str = str(manifest.get("basis", "")).strip()
        hess_calc = manifest.get("hessian_calculated") is True
        n_imag_top = manifest.get("n_imaginary_modes")
        g3.metrics["charge"] = charge
        g3.metrics["basis"] = basis_str
        g3.metrics["has_diffuse_basis"] = has_diffuse_functions(basis_str)
        g3.metrics["hessian_calculated"] = hess_calc
        g3.metrics["n_imaginary_modes"] = n_imag_top

        if charge < 0 and not has_diffuse_functions(basis_str):
            g3.fail("NON_DIFFUSE_ANION_BASIS", f"Anionic calculation (Q={charge}) uses non-diffuse basis {basis_str!r}.")

        # Neutral-VdW protocol guardrails (ORCA 7.0.0 PZ81 vs 6.1.1 VWN5, EXIT 408/409, leg_A, basis)
        inp_texts = [
            raw_b.decode("utf-8", errors="ignore")
            for m_n, raw_b in sorted(member_bytes.items())
            if m_n.lower().endswith((".inp", ".orca", ".out", ".log")) and b"\x00" not in raw_b
        ]
        protocol_findings = evaluate_neutral_vdw_protocol(
            manifest,
            run_receipt=run_receipt_doc,
            failure_diagnosis=failure_diag_doc,
            extra_texts=inp_texts,
        )
        for p_code, p_msg in protocol_findings:
            g3.fail(p_code, p_msg)
        g3.metrics["neutral_vdw_protocol_findings"] = [c for c, _ in protocol_findings]

        failed_run_triage_result = triage_failed_run(
            outcome=run_outcome,
            failure_diagnosis=failure_diag_doc,
            protocol_findings=protocol_findings,
        )
        if failed_run_triage_result["is_failed_run"]:
            g3.fail(f"RUN_OUTCOME_{run_outcome}", f"Staged calculation ended with outcome={run_outcome}.")
            for d_err in failed_run_triage_result["diagnosis_errors"]:
                g0.fail(d_err, f"FAILURE_DIAGNOSIS.json validation error: {d_err}.")

        if wf_type == "rxn_profile" or rxn_manifest is not None:
            if rxn_manifest is not None and isinstance(rxn_manifest.get("stationary_points"), Mapping):
                for st_name, st_entry in sorted(rxn_manifest["stationary_points"].items()):
                    if not isinstance(st_entry, Mapping):
                        continue
                    is_ts = str(st_name).upper().startswith("TS")
                    st_nimag = st_entry.get("n_imag")
                    st_freq = st_entry.get("imag_freq_cm1")
                    if st_nimag is None or st_nimag == "PENDING":
                        if hess_calc:
                            g3.fail("TS_HESSIAN_PENDING" if is_ts else "MINIMUM_HESSIAN_PENDING", f"{st_name} missing n_imag.")
                        continue
                    if not _is_strict_int(st_nimag) or st_nimag < 0:
                        g3.fail("INVALID_N_IMAG", f"{st_name} invalid n_imag={st_nimag!r}.")
                        continue
                    if is_ts:
                        freq_val = float(st_freq) if _is_finite_real(st_freq) else None
                        ts_pass, ts_code, ts_msg = evaluate_tiered_g3_ts_frequency(
                            st_nimag,
                            freq_val,
                            irc_connected_strict=bool(st_entry.get("irc_connected_strict") is True and "rxn_export_v1/irc_endpoints.json" in member_bytes),
                            active_bond_displacement_verified=bool(st_entry.get("active_bond_displacement_verified") is True),
                            state_label=str(st_name),
                        )
                        if not ts_pass:
                            g3.fail(ts_code, ts_msg)
                    elif st_nimag != 0:
                        g3.fail("MINIMUM_HAS_IMAGINARY_MODES", f"Minimum {st_name} has n_imag={st_nimag} (expected 0).")
            elif hess_calc:
                meta_freq = meta.get("imag_freq_cm1")
                freq_val = float(meta_freq) if _is_finite_real(meta_freq) else None
                ts_pass, ts_code, ts_msg = evaluate_tiered_g3_ts_frequency(
                    n_imag_top if _is_strict_int(n_imag_top) else -1,
                    freq_val,
                    irc_connected_strict=False,
                    active_bond_displacement_verified=False,
                    state_label="TS",
                )
                if not ts_pass:
                    g3.fail(ts_code, ts_msg)
        else:
            if hess_calc and (not _is_strict_int(n_imag_top) or n_imag_top != 0):
                g3.fail("MINIMUM_HAS_IMAGINARY_MODES", f"Minimum workflow ({wf_type}) with Hessian has n_imaginary_modes={n_imag_top!r} (expected 0).")

        # ------------------------------------------------------------------
        # G4: Mass-Balance & Frame Conservation
        # ------------------------------------------------------------------
        ref_counts: dict[str, int] | None = None
        xyz_targets: list[tuple[str, str]] = [
            (starting_xyz_name, "STARTING_XYZ_MISSING"),
            (primary_xyz_name, "MASS_BALANCE_VIOLATION"),
        ]
        ens_xyz_name = manifest.get("ensemble_xyz")
        if isinstance(ens_xyz_name, str) and ens_xyz_name.strip():
            xyz_targets.append((ens_xyz_name.strip(), "ENSEMBLE_XYZ_MISSING"))
        if rxn_manifest is not None and isinstance(rxn_manifest.get("stationary_points"), Mapping):
            for st_name, st_entry in sorted(rxn_manifest["stationary_points"].items()):
                if isinstance(st_entry, Mapping):
                    rel_p = str(st_entry.get("xyz_relpath") or f"rxn_export_v1/{st_name}.xyz")
                    xyz_targets.append((rel_p, "RXN_MISSING_STATIONARY_POINT"))
        for target_xyz, missing_code in xyz_targets:
            flist = parsed_xyz_by_member.get(target_xyz)
            if not flist:
                g4.fail(missing_code, f"Referenced XYZ member {target_xyz!r} missing or unparseable for G4 mass-balance.")
                continue
            for f_idx, fr_item in enumerate(flist):
                if ref_counts is None:
                    ref_counts = fr_item.element_counts
                elif fr_item.element_counts != ref_counts:
                    g4.fail("MASS_BALANCE_VIOLATION", f"XYZ {target_xyz}#frame{f_idx} violates atom/element conservation.")
        g4.metrics["conserved_element_counts"] = ref_counts

        # ------------------------------------------------------------------
        # G5: FERPA / Zero-PII, Secrets & Forbidden Binary Hygiene
        # ------------------------------------------------------------------
        forbidden_files: list[str] = []
        non_utf8_files: list[str] = []
        pii_hits_by_member: dict[str, list[str]] = {}
        secret_hits_by_member: dict[str, list[str]] = {}

        for code in _scan_text_for_pii(zip_path.name):
            pii_hits_by_member.setdefault("__bundle_filename__", []).append(code)
            g5.fail(code, f"FERPA / Zero-PII indicator {code} in bundle filename.")
        for code in _scan_text_for_secrets(zip_path.name):
            secret_hits_by_member.setdefault("__bundle_filename__", []).append(code)
            g5.fail(code, f"FERPA / Zero-PII secret indicator {code} in bundle filename.")

        for m_name, raw_data in sorted(member_bytes.items()):
            safe_m = _sanitize_identifier_for_report(m_name, prefix="member")
            for code in _scan_text_for_pii(m_name):
                pii_hits_by_member.setdefault(safe_m, []).append(code)
                g5.fail(code, f"FERPA / Zero-PII indicator {code} in member filename {safe_m}.")
            for code in _scan_text_for_secrets(m_name):
                secret_hits_by_member.setdefault(safe_m, []).append(code)
                g5.fail(code, f"FERPA / Zero-PII secret indicator {code} in member filename {safe_m}.")
            ext = Path(m_name).suffix.lower()
            leaf_lower = Path(m_name).name.lower()
            if ext in FORBIDDEN_BINARY_EXTENSIONS or leaf_lower in FORBIDDEN_BINARY_NAMES:
                forbidden_files.append(safe_m)
                g5.fail("FORBIDDEN_PROPRIETARY_BINARY", f"Forbidden proprietary/binary file: {safe_m}.")
                continue
            if b"\x00" in raw_data:
                non_utf8_files.append(safe_m)
                g5.fail("NON_UTF8_OR_BINARY_MEMBER", f"Binary NUL-byte file forbidden: {safe_m}.")
                continue
            try:
                decoded = raw_data.decode("utf-8")
            except UnicodeDecodeError:
                non_utf8_files.append(safe_m)
                g5.fail("NON_UTF8_OR_BINARY_MEMBER", f"Non-UTF-8 file forbidden: {safe_m}.")
                continue
            for code in _scan_text_for_pii(decoded):
                pii_hits_by_member.setdefault(safe_m, []).append(code)
                g5.fail(code, f"FERPA / Zero-PII indicator {code} in {safe_m}.")
            for code in _scan_text_for_secrets(decoded):
                secret_hits_by_member.setdefault(safe_m, []).append(code)
                g5.fail(code, f"FERPA / Zero-PII secret indicator {code} in {safe_m}.")

        if suspected_copy:
            g5.fail("SUSPECTED_CROSS_GROUP_COPY", f"Mirrored G2 copy flag against peer {matched_peer}.")

        g5.metrics["forbidden_binaries_found"] = forbidden_files
        g5.metrics["non_utf8_binaries_found"] = non_utf8_files
        g5.metrics["pii_member_hits"] = pii_hits_by_member
        g5.metrics["secret_member_hits"] = secret_hits_by_member
        g5.metrics["cross_team_copy_flagged"] = suspected_copy

    gates_dict = {
        "G0": g0.to_dict(),
        "G1": g1.to_dict(),
        "G2": g2.to_dict(),
        "G3": g3.to_dict(),
        "G4": g4.to_dict(),
        "G5": g5.to_dict(),
    }
    all_codes: list[str] = []
    for gid in ("G0", "G1", "G2", "G3", "G4", "G5"):
        for c in gates_dict[gid]["codes"]:
            if c not in all_codes:
                all_codes.append(c)

    passed = all(gates_dict[gid]["status"] == "PASS" for gid in ("G0", "G1", "G2", "G3", "G4", "G5"))
    overall_status = "PASS" if passed else "ACTION-REQUIRED"

    report: dict[str, Any] = {
        "schema": SCHEMA_VALIDATION_REPORT_V1,
        "course_id": str(manifest.get("course_id", "CHEM490CDR")) if manifest else "CHEM490CDR",
        "team_id": resolved_slot_id,
        "slot_id": resolved_slot_id,
        "week_id": resolved_week_id,
        "outcome": run_outcome,
        "bundle_name": _sanitize_identifier_for_report(zip_path.name, prefix="bundle"),
        "archive_sha256": archive_sha,
        "overall_status": overall_status,
        "passed": passed,
        "all_failure_codes": all_codes,
        "compute_trigger_week": resolved_week_id in DEFAULT_COMPUTE_TRIGGER_WEEKS,
        "failed_run_triage": _sanitize_json_for_persistence(failed_run_triage_result),
        "gates": _sanitize_json_for_persistence(gates_dict),
        "staging_resolution": (
            {
                "slot_id": staging_info["slot_id"],
                "bundle_name": zip_path.name,
                "sidecar_name": resolved_sidecar.name,
                "pointer_sha256": expected_pointer_sha,
            }
            if staging_info is not None
            else None
        ),
        "validated_at_utc": _utc_now(),
    }

    feedback_md = _render_feedback_card_md(report)
    report["feedback_card_markdown"] = feedback_md

    if out_dir is not None:
        out_path = Path(out_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        fb_path = out_path / f"{resolved_slot_id}_{resolved_week_id}_FEEDBACK.md"
        _write_lf_text(fb_path, feedback_md)
        report["feedback_card_path"] = str(fb_path)
        rep_path = out_path / f"{resolved_slot_id}_{resolved_week_id}_VALIDATION_REPORT.json"
        disk_payload = _sanitize_json_for_persistence({k: v for k, v in report.items() if k != "feedback_card_markdown"})
        serialized = json.dumps(disk_payload, indent=2, sort_keys=True) + "\n"
        if _scan_text_for_pii(serialized) or _scan_text_for_secrets(serialized):
            raise RuntimeError("HC4_REPORT_SANITIZATION_FAILED")
        _write_lf_text(rep_path, serialized)

    return report


def _parse_iso_utc_dt(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    txt = raw.strip()
    if re.fullmatch(r"\d{8}T\d{6}Z", txt):
        try:
            return datetime.strptime(txt, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    if txt.endswith(("Z", "z")):
        txt = txt[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(txt)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def build_cure_stall_digest(
    staging_root: Path | str,
    *,
    now_utc: str | None = None,
    include_chem312: bool = False,
    unack_failure_hours: float = 48.0,
    repeated_failure_threshold: int = 3,
    inactivity_days: float = 7.0,
) -> dict[str, Any]:
    """Scan staging/<SLOT>/runs/ + LATEST_STAGED.json and emit zero-PII `cochem.cure-stall-digest/1`."""
    now_dt = datetime.now(timezone.utc) if now_utc is None else _parse_iso_utc_dt(now_utc)
    if now_dt is None:
        raise ValueError(f"Invalid now_utc: {now_utc!r}")
    root = Path(staging_root)
    entries: list[dict[str, Any]] = []
    if root.is_dir():
        for child in sorted(root.iterdir()):
            if not child.is_dir() or child.is_symlink():
                continue
            slot_id = normalize_slot_or_team_id(child.name)
            if not slot_id or (not include_chem312 and not is_chem490cdr_slot(slot_id)):
                continue
            ptr_path = child / "LATEST_STAGED.json"
            ptr = json.loads(ptr_path.read_text(encoding="utf-8")) if ptr_path.is_file() and not ptr_path.is_symlink() else {}
            if not isinstance(ptr, dict):
                ptr = {}
            run_outcomes: list[tuple[float, str, list[str]]] = []
            runs_dir = child / "runs"
            if runs_dir.is_dir():
                for fp in sorted(runs_dir.iterdir()):
                    if not fp.is_file() or fp.is_symlink():
                        continue
                    r_out = "FINISHED"
                    r_codes: list[str] = []
                    r_ts = _parse_iso_utc_dt(fp.name[:16])
                    if fp.suffix.lower() == ".zip":
                        try:
                            with zipfile.ZipFile(fp, "r") as zf:
                                for mem in zf.namelist():
                                    leaf = Path(mem).name.lower()
                                    if leaf in {"failure_diagnosis.json", "run_receipt.json"}:
                                        obj = json.loads(zf.read(mem).decode("utf-8"))
                                        if isinstance(obj, dict):
                                            o = str(obj.get("outcome") or ("FAILED" if leaf == "failure_diagnosis.json" else "FINISHED")).upper()
                                            if o in {"FAILED", "TIMEOUT"}:
                                                r_out = o
                                            for fc in obj.get("failure_codes") or ():
                                                if isinstance(fc, str):
                                                    r_codes.append(fc.upper())
                                            if isinstance(obj.get("exit_code"), int) and obj["exit_code"] != 0:
                                                r_codes.append(f"EXIT_{obj['exit_code']}")
                                                if r_out == "FINISHED":
                                                    r_out = "FAILED"
                                            r_ts = _parse_iso_utc_dt(obj.get("finished_at_utc") or obj.get("staged_at_utc")) or r_ts
                        except (OSError, zipfile.BadZipFile, UnicodeDecodeError, json.JSONDecodeError):
                            r_out = "FAILED"
                            r_codes.append("CORRUPT_STAGED_ARCHIVE")
                    elif fp.suffix.lower() == ".json":
                        try:
                            obj = json.loads(fp.read_text(encoding="utf-8"))
                            if isinstance(obj, dict):
                                r_out = str(obj.get("outcome") or ("FAILED" if "failure" in fp.name.lower() else "FINISHED")).upper()
                                for fc in obj.get("failure_codes") or ():
                                    if isinstance(fc, str):
                                        r_codes.append(fc.upper())
                                r_ts = _parse_iso_utc_dt(obj.get("finished_at_utc") or obj.get("staged_at_utc")) or r_ts
                        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                            continue
                    else:
                        continue
                    run_outcomes.append((r_ts.timestamp() if r_ts else 0.0, r_out, r_codes))
            run_outcomes.sort(key=lambda item: item[0])
            consec_fail = 0
            for _, ro, _ in reversed(run_outcomes):
                if ro in {"FAILED", "TIMEOUT"}:
                    consec_fail += 1
                else:
                    break
            latest_out = str(ptr.get("outcome") or (run_outcomes[-1][1] if run_outcomes else "NO_RUNS")).upper()
            if consec_fail == 0 and latest_out in {"FAILED", "TIMEOUT"}:
                consec_fail = 1
            last_dt = _parse_iso_utc_dt(ptr.get("last_activity_utc") or ptr.get("staged_at_utc"))
            if last_dt is None and run_outcomes and run_outcomes[-1][0] > 0:
                last_dt = datetime.fromtimestamp(run_outcomes[-1][0], tz=timezone.utc)
            ack_dt = _parse_iso_utc_dt(ptr.get("instructor_acknowledged_utc") or ptr.get("acknowledged_at_utc"))
            acked = bool(ptr.get("acknowledged") is True or (ack_dt is not None and (last_dt is None or ack_dt >= last_dt)))

            all_codes: list[str] = [str(c).upper() for c in (ptr.get("failure_codes") or ()) if isinstance(c, str)]
            for _, _, rcs in run_outcomes[-5:]:
                all_codes.extend(rcs)
            proto = evaluate_neutral_vdw_protocol(
                None,
                run_receipt=ptr,
                failure_diagnosis={"failure_codes": all_codes},
                extra_texts=all_codes,
            )
            defect_codes = sorted({c for c, _ in proto} | ({c for c in all_codes if c in {"WRONG_HILL_FORMULA", "TARGET_IDENTITY_MISMATCH", "WRONG_COMPOUND"}}))
            stall_flags: list[str] = []
            hrs: float | None = None
            if last_dt is not None:
                hrs = round(max(0.0, (now_dt - last_dt).total_seconds() / 3600.0), 2)
                if latest_out in {"FAILED", "TIMEOUT"} and not acked and hrs >= unack_failure_hours:
                    stall_flags.append("FAILED_UNACKNOWLEDGED_48H")
                if hrs >= inactivity_days * 24.0:
                    stall_flags.append("STALLED_INACTIVE")
            if consec_fail >= repeated_failure_threshold:
                stall_flags.append("STALLED_REPEATED_FAILURE")
            attn = bool(stall_flags or defect_codes or (latest_out in {"FAILED", "TIMEOUT"} and not acked))
            entries.append(
                {
                    "slot_id": slot_id,
                    "status": "ATTENTION_REQUIRED" if attn else "HEALTHY",
                    "latest_outcome": latest_out,
                    "last_activity_utc": last_dt.strftime("%Y-%m-%dT%H:%M:%SZ") if last_dt else None,
                    "hours_since_activity": hrs,
                    "consecutive_failures": consec_fail,
                    "acknowledged": acked,
                    "stall_flags": sorted(set(stall_flags)),
                    "defect_codes": defect_codes,
                    "needs_instructor_attention": attn,
                }
            )
    gen_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    lines = [
        f"# CHEM 490CDR Stall & Failure Watchdog Digest ({gen_iso})",
        "",
        "| Slot | Status | Outcome | Consecutive Failures | Flags |",
        "| :--- | :--- | :--- | ---: | :--- |",
    ]
    for e in entries:
        fl = ", ".join(e["stall_flags"] + e["defect_codes"]) or "NONE"
        lines.append(f"| `{e['slot_id']}` | `{e['status']}` | `{e['latest_outcome']}` | {e['consecutive_failures']} | {fl} |")
    summary_md = "\n".join(lines) + "\n"
    digest: dict[str, Any] = {
        "schema": SCHEMA_STALL_DIGEST_V1,
        "generated_at_utc": gen_iso,
        "slots_scanned": len(entries),
        "attention_count": sum(1 for e in entries if e["needs_instructor_attention"]),
        "healthy_count": sum(1 for e in entries if not e["needs_instructor_attention"]),
        "hc4_zero_pii_verified": True,
        "slots": entries,
        "summary_markdown": summary_md,
    }
    serialized = json.dumps(digest, sort_keys=True, ensure_ascii=False)
    if _scan_text_for_pii(serialized) or _scan_text_for_secrets(serialized):
        raise ValueError("HC4_STALL_DIGEST_PII_FORBIDDEN")
    return digest


def _build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="CHEM 490CDR Deterministic Fail-Closed G0-G5 Validator (with --staging-slot-dir & --stall-digest-root)."
    )
    ap.add_argument("--bundle-zip", type=Path, default=None, help="Path to handoff ZIP bundle.")
    ap.add_argument(
        "--staging-slot-dir",
        type=Path,
        default=None,
        help="Path to Drive append-only staging slot directory containing LATEST_STAGED.json & runs/.",
    )
    ap.add_argument(
        "--stall-digest-root",
        type=Path,
        default=None,
        help="Emit zero-PII cochem.cure-stall-digest/1 across staging/<SLOT>/ directories.",
    )
    ap.add_argument("--now-utc", default=None, help="Optional ISO-8601 UTC timestamp for stall digest.")
    ap.add_argument("--sidecar", type=Path, default=None, help="Optional explicit .zip.sha256 sidecar path.")
    ap.add_argument("--truth-manifest", type=Path, default=None, help="Path to CHEM490CDR_TruthManifest.json.")
    ap.add_argument("--target-card", type=Path, default=None, help="Path to S01_H2_OCS or S02_HCOOH_OCS TargetCard.json.")
    ap.add_argument("--peer-dir", type=Path, default=None, help="Directory of peer XYZs/ZIPs for copy screening.")
    ap.add_argument("--out-dir", type=Path, default=None, help="Output directory for coaching card & JSON report.")
    ap.add_argument("--team-id", default=None, help="Override slot/team ID (e.g. S01_H2_OCS, S02_HCOOH_OCS, S01, S02, TEAM_01).")
    ap.add_argument("--week-id", default=None, help="Override week/checkpoint ID (W01..W16, B1..B6).")
    ap.add_argument(
        "--verify-github-api",
        action="store_true",
        default=False,
        help="Opt-in GitHub API verification (default False for private CoChem-[target] repos).",
    )
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    ap = _build_arg_parser()
    args = ap.parse_args(list(argv) if argv is not None else None)
    try:
        if args.stall_digest_root is not None:
            digest = build_cure_stall_digest(args.stall_digest_root, now_utc=args.now_utc)
            print(json.dumps(digest, indent=2, sort_keys=True))
            return 0
        if args.bundle_zip is None and args.staging_slot_dir is None:
            ap.error("Specify --bundle-zip, --staging-slot-dir, or --stall-digest-root.")
        report = validate_490cdr_bundle(
            bundle_zip=args.bundle_zip,
            staging_slot_dir=args.staging_slot_dir,
            sidecar_path=args.sidecar,
            truth_manifest_path=args.truth_manifest,
            target_card_path=args.target_card,
            peer_dir=args.peer_dir,
            out_dir=args.out_dir,
            team_id=args.team_id,
            week_id=args.week_id,
            verify_github_api=bool(args.verify_github_api),
        )
    except (ValueError, FileNotFoundError) as exc:
        msg = " ".join(str(exc).splitlines()).strip()
        print(f"ERROR: {msg}", file=sys.stderr)
        return 2
    printable = {k: v for k, v in report.items() if k != "feedback_card_markdown"}
    print(json.dumps(printable, indent=2, sort_keys=True))
    return 0 if report["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
