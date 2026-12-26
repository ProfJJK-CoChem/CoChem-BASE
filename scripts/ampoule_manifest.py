#!/usr/bin/env python3
"""CHEM 312 Week 13/15 TTU Sample-Box Ampoule Chain-of-Custody Manifest Builder & Validator.

Pure-stdlib generator and fail-closed validator for `cochem.ampoule-manifest/1` manifests
governing sealed sample transport from Cumberland University to Tennessee Tech University
under instructor/EHS DOT Class 3 custody (HC-4 zero PII / zero secrets).
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping
import datetime
import hashlib
import json
import math
from pathlib import Path
import re
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]

SCHEMA_ID = "cochem.ampoule-manifest/1"
COURSE_ID = "CHEM312"
TERM = "2027SP"
DESTINATION_INSTITUTION = "Tennessee Tech University"
TRANSPORT_AUTHORITY = "INSTRUCTOR_OR_EHS_DOT_CLASS3_ONLY"
HAZARD_CLASS = "DOT_CLASS_3"
WATER_PPM_MAX = 50.0

TEAM_ID_RE = re.compile(r"^TEAM_0[1-6]$")
VALID_WEEKS: frozenset[str] = frozenset({"W13", "W14", "W15", "W15_Closure"})
SEAT_CODE_RE = re.compile(r"^SEAT_(?:L|A|B|C|A3|B3)$")
SEAT_INPUT_RE = re.compile(r"^(?:SEAT[-_])?(L|A|B|C|A3|B3|L2|A2)$", re.IGNORECASE)
_SEAT_ALIAS_MAP: dict[str, str] = {
    "L2": "SEAT_L",
    "SEAT_L2": "SEAT_L",
    "A2": "SEAT_A",
    "SEAT_A2": "SEAT_A",
}


def canonical_seat_code(raw: str) -> str:
    """Canonicalize HC-4 seat codes at CLI ingress (mapping L2/SEAT_L2->SEAT_L, A2/SEAT_A2->SEAT_A)."""
    tok = str(raw or "").strip().upper().replace("-", "_")
    if tok in _SEAT_ALIAS_MAP:
        return _SEAT_ALIAS_MAP[tok]
    m = SEAT_INPUT_RE.match(tok)
    if not m:
        raise ValueError(
            f"INVALID_SEAT_CODE: Invalid seat token {raw!r}; expected "
            "L|A|B|C|A3|B3|L2|A2 or SEAT_L|SEAT_A|SEAT_B|SEAT_C|SEAT_A3|SEAT_B3|SEAT_L2|SEAT_A2 (HC-4 seat codes only)."
        )
    suffix = m.group(1).upper()
    if suffix == "L2":
        return "SEAT_L"
    if suffix == "A2":
        return "SEAT_A"
    return f"SEAT_{suffix}"


def _normalize_prepared_by_seats(prepared_by: Any) -> list[str]:
    if prepared_by is None:
        return ["SEAT_L", "SEAT_A", "SEAT_B", "SEAT_C"]
    raw_items: list[str] = []
    if isinstance(prepared_by, str):
        raw_items = [p.strip() for p in prepared_by.split(",") if p.strip()]
    else:
        for item in prepared_by:
            for part in str(item).split(","):
                tok = part.strip()
                if tok:
                    raw_items.append(tok)
    if not raw_items:
        raise ValueError("INVALID_PREPARED_BY_SEATS: --prepared-by must specify at least one HC-4 seat code.")
    out: list[str] = []
    seen: set[str] = set()
    for tok in raw_items:
        canon = canonical_seat_code(tok)
        if canon in seen:
            raise ValueError(f"DUPLICATE_PREPARED_BY_SEAT: Duplicate canonical seat code {canon!r} in --prepared-by.")
        seen.add(canon)
        out.append(canon)
    return out
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ISO_DATE_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}(?:Z|[+-]\d{2}:\d{2}))?$"
)
CYCLIC_CARBONATE_TEAMS: frozenset[str] = frozenset({"TEAM_04", "TEAM_05", "TEAM_06"})
SPLIT_NOZZLE_TEAMS: frozenset[str] = frozenset({"TEAM_06"})

# HC-4 zero-PII & secret patterns (pure stdlib)
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![A-Za-z])"
)
_NOREPLY_GITHUB_EMAIL_SUFFIX = "@users.noreply.github.com"
_CUMBERLAND_A_NUM_RE = re.compile(r"(?<![A-Za-z0-9])A\d{8}(?![A-Za-z0-9])", re.IGNORECASE)
_SSN_RE = re.compile(
    r"(?:\b\d{3}[\s-]\d{2}[\s-]\d{4}\b|\bssn\s*[:=#]?\s*\d{9}\b)",
    re.IGNORECASE,
)
_PHONE_RE = re.compile(
    r"(?<![0-9.])(?:\+?1[-.\s]?)?(?:\(\d{3}\)[-.\s]?|\b\d{3}[-.\s])\d{3}[-.\s]\d{4}(?![0-9.])"
)
_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("SECRET_GITHUB_TOKEN_DETECTED", re.compile(r"(?<![A-Za-z0-9])(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{6,}")),
    ("SECRET_GITHUB_PAT_DETECTED", re.compile(r"(?<![A-Za-z0-9])github_pat_[A-Za-z0-9_]{6,}")),
    ("SECRET_API_KEY_DETECTED", re.compile(r"(?<![A-Za-z0-9])sk-(?:proj-|live-|test-|ant-|svcacct-)?[A-Za-z0-9_-]{8,}")),
    ("SECRET_GOOGLE_API_KEY_DETECTED", re.compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{8,}")),
    ("SECRET_AWS_ACCESS_KEY_DETECTED", re.compile(r"(?<![A-Za-z0-9])AKIA[0-9A-Z]{8,}")),
    ("SECRET_PRIVATE_KEY_DETECTED", re.compile(r"BEGIN[^\r\n]{0,40}PRIVATE KEY")),
)

_TEAM_TEMPLATE_SPECS: dict[str, dict[str, Any]] = {
    "TEAM_01": {
        "silica_plug_k2co3_removed": False,
        "split_nozzle_separate_vials": False,
        "note": (
            "Instructor/EHS DOT Class 3 custody transfer to Tennessee Tech University; "
            "stainless steel/PTFE contact only (zero Cu/Ag/brass acetylide hazard)."
        ),
        "ampoules": [
            {
                "ampoule_id": "TEAM_01-AMP-01",
                "label": "TEAM_01_propargyl_formate_parent",
                "chemical_name": "prop-2-yn-1-yl formate (propargyl formate)",
                "formula": "C4H4O2",
                "isotopologue": "parent",
                "mass_mg": 250.0,
                "seal_type": "stainless_ptfe_sealed_ampoule",
                "water_ppm": 25.0,
                "water_ppm_confirmed_le_50": True,
                "silica_plug_k2co3_removed": False,
                "vial_role": "primary_monomer",
            },
            {
                "ampoule_id": "TEAM_01-AMP-02",
                "label": "TEAM_01_propargyl_formate_d1",
                "chemical_name": "prop-2-yn-1-yl formate-d1 (formyl-DCOOCH2C#CH)",
                "formula": "C4H3DO2",
                "isotopologue": "formyl-d1",
                "mass_mg": 150.0,
                "seal_type": "stainless_ptfe_sealed_ampoule",
                "water_ppm": 25.0,
                "water_ppm_confirmed_le_50": True,
                "silica_plug_k2co3_removed": False,
                "vial_role": "isotopologue",
            },
        ],
    },
    "TEAM_02": {
        "silica_plug_k2co3_removed": False,
        "split_nozzle_separate_vials": False,
        "note": (
            "Instructor/EHS DOT Class 3 custody transfer to Tennessee Tech University; "
            "2,2-difluoroethyl formate dried over 3A sieves (<50 ppm H2O)."
        ),
        "ampoules": [
            {
                "ampoule_id": "TEAM_02-AMP-01",
                "label": "TEAM_02_difluoroethyl_formate_parent",
                "chemical_name": "2,2-difluoroethyl formate",
                "formula": "C3H4F2O2",
                "isotopologue": "parent",
                "mass_mg": 250.0,
                "seal_type": "flame_sealed_borosilicate_ampoule",
                "water_ppm": 25.0,
                "water_ppm_confirmed_le_50": True,
                "silica_plug_k2co3_removed": False,
                "vial_role": "primary_monomer",
            },
            {
                "ampoule_id": "TEAM_02-AMP-02",
                "label": "TEAM_02_difluoroethyl_formate_d1",
                "chemical_name": "2,2-difluoroethyl formate-d1 (formyl-DCOOCH2CHF2)",
                "formula": "C3H3DF2O2",
                "isotopologue": "formyl-d1",
                "mass_mg": 150.0,
                "seal_type": "flame_sealed_borosilicate_ampoule",
                "water_ppm": 25.0,
                "water_ppm_confirmed_le_50": True,
                "silica_plug_k2co3_removed": False,
                "vial_role": "isotopologue",
            },
        ],
    },
    "TEAM_03": {
        "silica_plug_k2co3_removed": False,
        "split_nozzle_separate_vials": False,
        "note": (
            "Instructor/EHS DOT Class 3 custody transfer to Tennessee Tech University; "
            "volatile chilled 2,2,2-trifluoroethyl formate sealed cold (<50 ppm H2O)."
        ),
        "ampoules": [
            {
                "ampoule_id": "TEAM_03-AMP-01",
                "label": "TEAM_03_trifluoroethyl_formate_parent",
                "chemical_name": "2,2,2-trifluoroethyl formate",
                "formula": "C3H3F3O2",
                "isotopologue": "parent",
                "mass_mg": 250.0,
                "seal_type": "flame_sealed_borosilicate_ampoule",
                "water_ppm": 25.0,
                "water_ppm_confirmed_le_50": True,
                "silica_plug_k2co3_removed": False,
                "vial_role": "primary_monomer",
            },
            {
                "ampoule_id": "TEAM_03-AMP-02",
                "label": "TEAM_03_trifluoroethyl_formate_d1",
                "chemical_name": "2,2,2-trifluoroethyl formate-d1 (formyl-DCOOCH2CF3)",
                "formula": "C3H2DF3O2",
                "isotopologue": "formyl-d1",
                "mass_mg": 150.0,
                "seal_type": "flame_sealed_borosilicate_ampoule",
                "water_ppm": 25.0,
                "water_ppm_confirmed_le_50": True,
                "silica_plug_k2co3_removed": False,
                "vial_role": "isotopologue",
            },
        ],
    },
    "TEAM_04": {
        "silica_plug_k2co3_removed": True,
        "split_nozzle_separate_vials": False,
        "note": (
            "Instructor/EHS DOT Class 3 custody transfer to Tennessee Tech University; "
            "Pasteur silica plug verified K2CO3 removal before 90 C heated nozzle vaporization."
        ),
        "ampoules": [
            {
                "ampoule_id": "TEAM_04-AMP-01",
                "label": "TEAM_04_ethylene_carbonate_parent",
                "chemical_name": "1,3-dioxolan-2-one (ethylene carbonate, EC)",
                "formula": "C3H4O3",
                "isotopologue": "parent_natural_abundance_13C_18O",
                "mass_mg": 300.0,
                "seal_type": "flame_sealed_borosilicate_ampoule",
                "water_ppm": 20.0,
                "water_ppm_confirmed_le_50": True,
                "silica_plug_k2co3_removed": True,
                "vial_role": "primary_monomer",
            }
        ],
    },
    "TEAM_05": {
        "silica_plug_k2co3_removed": True,
        "split_nozzle_separate_vials": False,
        "note": (
            "Instructor/EHS DOT Class 3 custody transfer to Tennessee Tech University; "
            "Pasteur silica plug verified K2CO3 removal before 85 C heated nozzle vaporization."
        ),
        "ampoules": [
            {
                "ampoule_id": "TEAM_05-AMP-01",
                "label": "TEAM_05_propylene_carbonate_parent",
                "chemical_name": "4-methyl-1,3-dioxolan-2-one (propylene carbonate, PC)",
                "formula": "C4H6O3",
                "isotopologue": "parent_natural_abundance_13C_18O",
                "mass_mg": 300.0,
                "seal_type": "flame_sealed_borosilicate_ampoule",
                "water_ppm": 20.0,
                "water_ppm_confirmed_le_50": True,
                "silica_plug_k2co3_removed": True,
                "vial_role": "primary_monomer",
            }
        ],
    },
    "TEAM_06": {
        "silica_plug_k2co3_removed": True,
        "split_nozzle_separate_vials": True,
        "note": (
            "Instructor/EHS DOT Class 3 custody transfer to Tennessee Tech University; "
            "d4-EC passed through Pasteur silica plug to remove K2CO3 and sealed separately "
            "from volatile EMC for split dual-nozzle operation (NEVER co-load EMC into heated reservoir)."
        ),
        "ampoules": [
            {
                "ampoule_id": "TEAM_06-AMP-01",
                "label": "TEAM_06_d4_EC_heated_nozzle",
                "chemical_name": "1,3-dioxolan-2-one-4,4,5,5-d4 (ethylene carbonate-d4, d4-EC)",
                "formula": "C3D4O3",
                "isotopologue": "4,4,5,5-d4",
                "mass_mg": 250.0,
                "seal_type": "flame_sealed_borosilicate_ampoule",
                "water_ppm": 20.0,
                "water_ppm_confirmed_le_50": True,
                "silica_plug_k2co3_removed": True,
                "vial_role": "d4_ec_heated_nozzle",
            },
            {
                "ampoule_id": "TEAM_06-AMP-02",
                "label": "TEAM_06_EMC_ambient_carrier",
                "chemical_name": "ethyl methyl carbonate (EMC)",
                "formula": "C4H8O3",
                "isotopologue": "parent",
                "mass_mg": 300.0,
                "seal_type": "flame_sealed_borosilicate_ampoule",
                "water_ppm": 20.0,
                "water_ppm_confirmed_le_50": True,
                "silica_plug_k2co3_removed": True,
                "vial_role": "emc_ambient_carrier",
            },
        ],
    },
}


def _normalize_manifest_week_id(raw: str) -> str:
    tok = str(raw or "").strip()
    low = tok.lower()
    if low == "w15_closure":
        return "W15_Closure"
    up = tok.upper()
    if up in VALID_WEEKS:
        return up
    raise ValueError(
        f"Invalid ampoule manifest week_id {raw!r}; expected one of {sorted(VALID_WEEKS)}."
    )


def _scan_text_for_pii_and_secrets(text: str) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    if _CUMBERLAND_A_NUM_RE.search(text):
        findings.append(
            {
                "code": "PII_STUDENT_ID_DETECTED",
                "field": "$",
                "detail": "Detected Cumberland A-number student ID token (A########); HC-4 forbids PII.",
            }
        )
    for m_em in _EMAIL_RE.finditer(text):
        addr = m_em.group(0).strip().lower()
        if addr.endswith(_NOREPLY_GITHUB_EMAIL_SUFFIX):
            continue
        findings.append(
            {
                "code": "PII_EMAIL_DETECTED",
                "field": "$",
                "detail": "Detected non-noreply email address in ampoule manifest; HC-4 forbids PII.",
            }
        )
        break
    if _SSN_RE.search(text):
        findings.append(
            {
                "code": "PII_SSN_DETECTED",
                "field": "$",
                "detail": "Detected SSN-like digit sequence in ampoule manifest.",
            }
        )
    if _PHONE_RE.search(text):
        findings.append(
            {
                "code": "PII_PHONE_DETECTED",
                "field": "$",
                "detail": "Detected phone number sequence in ampoule manifest.",
            }
        )
    for code, pat in _SECRET_PATTERNS:
        if pat.search(text):
            findings.append(
                {
                    "code": code,
                    "field": "$",
                    "detail": f"Detected credential/secret pattern ({code}) in ampoule manifest.",
                }
            )
    return findings


def _is_finite_number(val: Any) -> bool:
    if isinstance(val, bool):
        return False
    if not isinstance(val, (int, float)):
        return False
    return math.isfinite(float(val))


def _is_nonempty_str(val: Any) -> bool:
    return isinstance(val, str) and bool(val.strip())


def _is_d4_ec_ampoule(amp: Mapping[str, Any]) -> bool:
    formula = str(amp.get("formula") or "").strip().upper()
    blob = " ".join(
        str(amp.get(k) or "")
        for k in ("label", "chemical_name", "isotopologue", "vial_role")
    ).lower()
    return (
        formula in ("C3D4O3", "C3H4O3")
        or "d4-ec" in blob
        or "d4_ec" in blob
        or "ethylene carbonate" in blob
        or "dioxolan-2-one" in blob
    )


def _is_emc_ampoule(amp: Mapping[str, Any]) -> bool:
    formula = str(amp.get("formula") or "").strip().upper()
    blob = " ".join(
        str(amp.get(k) or "")
        for k in ("label", "chemical_name", "isotopologue", "vial_role")
    ).lower()
    return (
        formula == "C4H8O3"
        or "ethyl methyl carbonate" in blob
        or re.search(r"(?<![a-z0-9])emc(?![a-z0-9])", blob) is not None
        or "emc_" in blob
        or "_emc" in blob
    )


def build_ampoule_manifest_template(
    team_id: str,
    week_id: str = "W13",
    *,
    target_card_path: Path | None = None,
    handoff_date_iso: str = "2027-04-20",
    prepared_by_seats: Any = None,
) -> dict[str, Any]:
    """Generate a valid `cochem.ampoule-manifest/1` template for TEAM_01..TEAM_06."""
    t_norm = str(team_id or "").strip().upper()
    if not TEAM_ID_RE.match(t_norm):
        raise ValueError(f"Invalid team_id {team_id!r}; expected TEAM_01..TEAM_06.")
    w_norm = _normalize_manifest_week_id(week_id)

    date_clean = str(handoff_date_iso or "").strip()
    if not ISO_DATE_RE.match(date_clean):
        raise ValueError(f"Invalid handoff_date_iso {handoff_date_iso!r}; expected YYYY-MM-DD or ISO-8601 timestamp.")
    datetime.date.fromisoformat(date_clean[:10])
    canon_seats = _normalize_prepared_by_seats(prepared_by_seats)

    spec = _TEAM_TEMPLATE_SPECS[t_norm]
    doc: dict[str, Any] = {
        "schema": SCHEMA_ID,
        "course_id": COURSE_ID,
        "term": TERM,
        "team_id": t_norm,
        "week_id": w_norm,
        "destination_institution": DESTINATION_INSTITUTION,
        "ampoules": [dict(a) for a in spec["ampoules"]],
        "water_ppm_confirmed_le_50": True,
        "silica_plug_k2co3_removed": bool(spec["silica_plug_k2co3_removed"]),
        "split_nozzle_separate_vials": bool(spec["split_nozzle_separate_vials"]),
        "prepared_by_seats": canon_seats,
        "custody_handoff": {
            "transport_authority": TRANSPORT_AUTHORITY,
            "student_courier_shipping_allowed": False,
            "hazard_class": HAZARD_CLASS,
            "handoff_date_iso": date_clean,
            "chain_of_custody_note": str(spec["note"]),
        },
    }

    tc_path = target_card_path
    if tc_path is None:
        candidate = REPO_ROOT / "targets" / f"{t_norm}_TargetCard.json"
        if candidate.is_file():
            tc_path = candidate
    if tc_path is not None and tc_path.is_file():
        doc["sha256_target_card"] = hashlib.sha256(tc_path.read_bytes()).hexdigest()

    return doc


def validate_ampoule_manifest(
    data_or_path: Mapping[str, Any] | Path | str,
    *,
    team_id: str | None = None,
) -> dict[str, Any]:
    """Validate an ampoule manifest dict or JSON file path; returns structured JSON diagnostics."""
    errors: list[dict[str, str]] = []
    warnings: list[str] = []

    raw_text = ""
    raw_sha256 = ""
    source_label = "<in-memory>"

    if isinstance(data_or_path, (Path, str)):
        p = Path(data_or_path)
        source_label = str(p)
        try:
            raw_bytes = p.read_bytes()
        except OSError as exc:
            return {
                "schema": SCHEMA_ID,
                "valid": False,
                "source": source_label,
                "team_id": None,
                "week_id": None,
                "destination_institution": None,
                "ampoule_count": 0,
                "sha256": None,
                "errors": [
                    {
                        "code": "AMPOULE_MANIFEST_READ_ERROR",
                        "field": "$",
                        "detail": f"Unable to read ampoule manifest {source_label}: {exc}",
                    }
                ],
                "warnings": warnings,
            }
        raw_sha256 = hashlib.sha256(raw_bytes).hexdigest()
        try:
            raw_text = raw_bytes.decode("utf-8")
            doc = json.loads(raw_text)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return {
                "schema": SCHEMA_ID,
                "valid": False,
                "source": source_label,
                "team_id": None,
                "week_id": None,
                "destination_institution": None,
                "ampoule_count": 0,
                "sha256": raw_sha256,
                "errors": [
                    {
                        "code": "AMPOULE_MANIFEST_JSON_ERROR",
                        "field": "$",
                        "detail": f"Malformed UTF-8/JSON in ampoule manifest {source_label}: {exc}",
                    }
                ],
                "warnings": warnings,
            }
    elif isinstance(data_or_path, Mapping):
        doc = dict(data_or_path)
        raw_text = json.dumps(doc, sort_keys=True, ensure_ascii=False)
        raw_sha256 = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
    else:
        return {
            "schema": SCHEMA_ID,
            "valid": False,
            "source": source_label,
            "team_id": None,
            "week_id": None,
            "destination_institution": None,
            "ampoule_count": 0,
            "sha256": None,
            "errors": [
                {
                    "code": "INVALID_MANIFEST_TYPE",
                    "field": "$",
                    "detail": "Ampoule manifest must be a JSON object or path to a JSON file.",
                }
            ],
            "warnings": warnings,
        }

    if not isinstance(doc, dict):
        return {
            "schema": SCHEMA_ID,
            "valid": False,
            "source": source_label,
            "team_id": None,
            "week_id": None,
            "destination_institution": None,
            "ampoule_count": 0,
            "sha256": raw_sha256,
            "errors": [
                {
                    "code": "INVALID_MANIFEST_ROOT",
                    "field": "$",
                    "detail": "Ampoule manifest root JSON value must be an object.",
                }
            ],
            "warnings": warnings,
        }

    def _err(code: str, field: str, detail: str) -> None:
        errors.append({"code": code, "field": field, "detail": detail})

    # Top-level schema/course/term/institution checks
    if doc.get("schema") != SCHEMA_ID:
        _err("INVALID_SCHEMA", "schema", f"Expected schema {SCHEMA_ID!r}, got {doc.get('schema')!r}.")
    if doc.get("course_id") != COURSE_ID:
        _err("INVALID_COURSE_ID", "course_id", f"Expected course_id {COURSE_ID!r}, got {doc.get('course_id')!r}.")
    if doc.get("term") != TERM:
        _err("INVALID_TERM", "term", f"Expected term {TERM!r}, got {doc.get('term')!r}.")

    doc_team = doc.get("team_id")
    doc_team_str = str(doc_team).strip() if isinstance(doc_team, str) else ""
    if not TEAM_ID_RE.match(doc_team_str):
        _err("INVALID_TEAM_ID", "team_id", f"Expected team_id matching TEAM_01..TEAM_06, got {doc_team!r}.")
    elif team_id is not None:
        req_team = str(team_id).strip().upper()
        if doc_team_str != req_team:
            _err(
                "TEAM_ID_MISMATCH",
                "team_id",
                f"Ampoule manifest team_id {doc_team_str!r} != expected {req_team!r}.",
            )

    doc_week = doc.get("week_id")
    if not isinstance(doc_week, str) or doc_week not in VALID_WEEKS:
        _err(
            "INVALID_WEEK_ID",
            "week_id",
            f"Expected week_id in {sorted(VALID_WEEKS)}, got {doc_week!r}.",
        )

    doc_dest = doc.get("destination_institution")
    if doc_dest != DESTINATION_INSTITUTION:
        _err(
            "INVALID_DESTINATION_INSTITUTION",
            "destination_institution",
            f"Collaborator destination_institution MUST be {DESTINATION_INSTITUTION!r} "
            f"(never Texas Tech), got {doc_dest!r}.",
        )

    # Top-level safety booleans
    top_water_ok = doc.get("water_ppm_confirmed_le_50")
    if top_water_ok is not True:
        _err(
            "WATER_PPM_NOT_CONFIRMED_LE_50",
            "water_ppm_confirmed_le_50",
            "water_ppm_confirmed_le_50 must be boolean true.",
        )

    top_silica = doc.get("silica_plug_k2co3_removed")
    if not isinstance(top_silica, bool):
        _err(
            "INVALID_SILICA_PLUG_FLAG",
            "silica_plug_k2co3_removed",
            "silica_plug_k2co3_removed must be a boolean.",
        )
    elif doc_team_str in CYCLIC_CARBONATE_TEAMS and top_silica is not True:
        _err(
            "SILICA_PLUG_K2CO3_REQUIRED",
            "silica_plug_k2co3_removed",
            f"{doc_team_str} cyclic carbonate requires silica_plug_k2co3_removed=true before heated nozzle vaporization.",
        )

    top_split = doc.get("split_nozzle_separate_vials")
    if not isinstance(top_split, bool):
        _err(
            "INVALID_SPLIT_NOZZLE_FLAG",
            "split_nozzle_separate_vials",
            "split_nozzle_separate_vials must be a boolean.",
        )
    elif doc_team_str in SPLIT_NOZZLE_TEAMS and top_split is not True:
        _err(
            "SPLIT_NOZZLE_SEPARATE_VIALS_REQUIRED",
            "split_nozzle_separate_vials",
            "TEAM_06 requires split_nozzle_separate_vials=true (EMC and d4-EC must be sealed in separate vials).",
        )

    # Seat-code-only preparers (HC-4 zero PII)
    seats = doc.get("prepared_by_seats")
    if not isinstance(seats, list) or len(seats) == 0:
        _err(
            "INVALID_PREPARED_BY_SEATS",
            "prepared_by_seats",
            "prepared_by_seats must be a non-empty list of seat codes (SEAT_L, SEAT_A, SEAT_B, SEAT_C, SEAT_A3, SEAT_B3).",
        )
    else:
        seen_seats: set[str] = set()
        for idx, seat in enumerate(seats):
            if not isinstance(seat, str) or not SEAT_CODE_RE.match(seat):
                _err(
                    "INVALID_PREPARED_BY_SEATS",
                    f"prepared_by_seats[{idx}]",
                    f"HC-4 requires seat code matching ^SEAT_(?:L|A|B|C|A3|B3)$ (no student names), got {seat!r}.",
                )
            elif seat in seen_seats:
                _err(
                    "DUPLICATE_PREPARED_BY_SEAT",
                    f"prepared_by_seats[{idx}]",
                    f"Duplicate seat code {seat!r} in prepared_by_seats.",
                )
            else:
                seen_seats.add(seat)

    # Custody handoff checks
    custody = doc.get("custody_handoff")
    if not isinstance(custody, dict):
        _err("MISSING_CUSTODY_HANDOFF", "custody_handoff", "custody_handoff must be an object.")
    else:
        if custody.get("transport_authority") != TRANSPORT_AUTHORITY:
            _err(
                "INVALID_TRANSPORT_AUTHORITY",
                "custody_handoff.transport_authority",
                f"Expected transport_authority={TRANSPORT_AUTHORITY!r}, got {custody.get('transport_authority')!r}.",
            )
        if custody.get("student_courier_shipping_allowed") is not False:
            _err(
                "STUDENT_COURIER_FORBIDDEN",
                "custody_handoff.student_courier_shipping_allowed",
                "student_courier_shipping_allowed MUST be boolean false (instructor/EHS DOT Class 3 transport only).",
            )
        if custody.get("hazard_class") != HAZARD_CLASS:
            _err(
                "INVALID_HAZARD_CLASS",
                "custody_handoff.hazard_class",
                f"Expected hazard_class={HAZARD_CLASS!r}, got {custody.get('hazard_class')!r}.",
            )
        h_date = custody.get("handoff_date_iso")
        if not isinstance(h_date, str) or not ISO_DATE_RE.match(h_date):
            _err(
                "INVALID_HANDOFF_DATE",
                "custody_handoff.handoff_date_iso",
                f"Expected ISO-8601 date/timestamp for handoff_date_iso, got {h_date!r}.",
            )
        else:
            try:
                datetime.date.fromisoformat(h_date[:10])
            except ValueError as exc:
                _err(
                    "INVALID_HANDOFF_DATE",
                    "custody_handoff.handoff_date_iso",
                    f"Invalid calendar date in handoff_date_iso {h_date!r}: {exc}",
                )
        if not _is_nonempty_str(custody.get("chain_of_custody_note")):
            _err(
                "MISSING_CHAIN_OF_CUSTODY_NOTE",
                "custody_handoff.chain_of_custody_note",
                "chain_of_custody_note must be a non-empty string.",
            )

    # Optional TargetCard SHA-256
    if "sha256_target_card" in doc and doc["sha256_target_card"] is not None:
        tc_sha = doc["sha256_target_card"]
        if not isinstance(tc_sha, str) or not SHA256_RE.match(tc_sha):
            _err(
                "INVALID_SHA256_TARGET_CARD",
                "sha256_target_card",
                f"Expected 64-hex lowercase sha256_target_card, got {tc_sha!r}.",
            )

    # Ampoules array validation
    ampoules = doc.get("ampoules")
    if not isinstance(ampoules, list) or len(ampoules) == 0:
        _err("MISSING_OR_EMPTY_AMPOULES", "ampoules", "ampoules must be a non-empty array of ampoule records.")
    else:
        seen_ids: set[str] = set()
        t6_has_d4_ec = False
        t6_has_emc = False
        for idx, amp in enumerate(ampoules):
            prefix = f"ampoules[{idx}]"
            if not isinstance(amp, dict):
                _err("INVALID_AMPOULE_ENTRY", prefix, "Each ampoule entry must be an object.")
                continue
            for req_str in (
                "ampoule_id",
                "label",
                "chemical_name",
                "formula",
                "isotopologue",
                "seal_type",
                "vial_role",
            ):
                if not _is_nonempty_str(amp.get(req_str)):
                    _err(
                        "MISSING_AMPOULE_FIELD",
                        f"{prefix}.{req_str}",
                        f"Ampoule field {req_str!r} must be a non-empty string.",
                    )
            aid = amp.get("ampoule_id")
            if isinstance(aid, str) and aid.strip():
                if aid in seen_ids:
                    _err(
                        "DUPLICATE_AMPOULE_ID",
                        f"{prefix}.ampoule_id",
                        f"Duplicate ampoule_id {aid!r}.",
                    )
                seen_ids.add(aid)

            mass_mg = amp.get("mass_mg")
            if not _is_finite_number(mass_mg) or float(mass_mg) <= 0.0:
                _err(
                    "INVALID_AMPOULE_MASS",
                    f"{prefix}.mass_mg",
                    f"mass_mg must be a finite positive number (> 0), got {mass_mg!r}.",
                )

            w_ppm = amp.get("water_ppm")
            if not _is_finite_number(w_ppm) or float(w_ppm) < 0.0:
                _err(
                    "INVALID_AMPOULE_WATER_PPM",
                    f"{prefix}.water_ppm",
                    f"water_ppm must be a finite number >= 0.0, got {w_ppm!r}.",
                )
            elif float(w_ppm) > WATER_PPM_MAX:
                _err(
                    "AMPOULE_WATER_PPM_EXCEEDS_50",
                    f"{prefix}.water_ppm",
                    f"Ampoule {aid!r} water_ppm={float(w_ppm):.2f} exceeds 50.0 ppm TTU limit.",
                )

            if amp.get("water_ppm_confirmed_le_50") is not True:
                _err(
                    "AMPOULE_WATER_PPM_NOT_CONFIRMED",
                    f"{prefix}.water_ppm_confirmed_le_50",
                    f"Ampoule {aid!r} must confirm water_ppm_confirmed_le_50=true.",
                )

            amp_silica = amp.get("silica_plug_k2co3_removed")
            if not isinstance(amp_silica, bool):
                _err(
                    "INVALID_AMPOULE_SILICA_PLUG_FLAG",
                    f"{prefix}.silica_plug_k2co3_removed",
                    "silica_plug_k2co3_removed must be a boolean.",
                )
            elif doc_team_str in ("TEAM_04", "TEAM_05") and amp_silica is not True:
                _err(
                    "AMPOULE_SILICA_PLUG_REQUIRED",
                    f"{prefix}.silica_plug_k2co3_removed",
                    f"{doc_team_str} cyclic carbonate ampoule {aid!r} requires silica_plug_k2co3_removed=true.",
                )

            if doc_team_str == "TEAM_06":
                is_d4 = _is_d4_ec_ampoule(amp)
                is_emc = _is_emc_ampoule(amp)
                if is_d4 and is_emc:
                    _err(
                        "SPLIT_NOZZLE_COLOAD_FORBIDDEN",
                        prefix,
                        f"TEAM_06 ampoule {aid!r} appears to co-load d4-EC and EMC in one vial; separate vials are mandatory.",
                    )
                if is_d4:
                    t6_has_d4_ec = True
                    if amp_silica is not True:
                        _err(
                            "AMPOULE_SILICA_PLUG_REQUIRED",
                            f"{prefix}.silica_plug_k2co3_removed",
                            f"TEAM_06 d4-EC ampoule {aid!r} requires silica_plug_k2co3_removed=true.",
                        )
                if is_emc:
                    t6_has_emc = True

        if doc_team_str == "TEAM_06":
            if len(ampoules) < 2:
                _err(
                    "SPLIT_NOZZLE_REQUIRES_SEPARATE_VIALS",
                    "ampoules",
                    "TEAM_06 requires at least 2 separate ampoule vials (one for d4-EC, one for EMC).",
                )
            elif not (t6_has_d4_ec and t6_has_emc):
                _err(
                    "SPLIT_NOZZLE_MISSING_PAIR_VIAL",
                    "ampoules",
                    "TEAM_06 split-nozzle manifest must include separate d4-EC and EMC vials.",
                )

    # HC-4 zero-PII & secret scan across the manifest
    pii_hits = _scan_text_for_pii_and_secrets(raw_text)
    errors.extend(pii_hits)

    return {
        "schema": SCHEMA_ID,
        "valid": len(errors) == 0,
        "source": source_label,
        "team_id": doc_team_str or None,
        "week_id": doc_week if isinstance(doc_week, str) else None,
        "destination_institution": doc_dest if isinstance(doc_dest, str) else None,
        "ampoule_count": len(ampoules) if isinstance(ampoules, list) else 0,
        "sha256": raw_sha256,
        "errors": errors,
        "warnings": warnings,
    }


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description=(
            "CHEM 312 Week 13/15 Tennessee Tech University sample-box ampoule "
            "chain-of-custody manifest template generator and validator (cochem.ampoule-manifest/1)."
        )
    )
    sub = ap.add_subparsers(dest="command", required=True)

    p_tpl = sub.add_parser("template", help="Generate a valid cochem.ampoule-manifest/1 template JSON.")
    p_tpl.add_argument("--team-id", required=True, help="TEAM_01..TEAM_06")
    p_tpl.add_argument("--week-id", default="W13", help="W13, W14, W15, or W15_Closure (default: W13)")
    p_tpl.add_argument("--target-card", type=Path, default=None, help="Optional TargetCard JSON path to hash.")
    p_tpl.add_argument("--handoff-date", default="2027-04-20", help="ISO-8601 handoff date (default: 2027-04-20)")
    p_tpl.add_argument(
        "--prepared-by",
        action="append",
        default=None,
        help="Optional comma-separated or repeatable HC-4 seat codes (e.g. SEAT_L2,SEAT_A2 -> ['SEAT_L','SEAT_A']).",
    )
    p_tpl.add_argument("--out", type=Path, default=None, help="Optional output file path (prints to stdout if omitted).")

    p_val = sub.add_parser("validate", help="Validate an ampoule_manifest.json file (exit 0 valid, exit 2 invalid).")
    p_val.add_argument("--manifest", type=Path, required=True, help="Path to ampoule_manifest.json.")
    p_val.add_argument("--team-id", default=None, help="Optional expected team_id (TEAM_01..TEAM_06).")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "template":
        try:
            doc = build_ampoule_manifest_template(
                team_id=args.team_id,
                week_id=args.week_id,
                target_card_path=args.target_card,
                handoff_date_iso=args.handoff_date,
                prepared_by_seats=args.prepared_by,
            )
        except ValueError as exc:
            print(json.dumps({"valid": False, "error": str(exc)}, indent=2), file=sys.stderr)
            return 2
        rendered = json.dumps(doc, indent=2) + "\n"
        if args.out is not None:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(rendered, encoding="utf-8", newline="\n")
        else:
            sys.stdout.write(rendered)
        return 0

    if args.command == "validate":
        report = validate_ampoule_manifest(args.manifest, team_id=args.team_id)
        sys.stdout.write(json.dumps(report, indent=2) + "\n")
        return 0 if report["valid"] else 2

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
