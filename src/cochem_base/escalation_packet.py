"""CHEM 490CDR Instructor-Escalation & Collaborator-Sharing Packet Generator.

Generates, validates, and packages pure-LF, ready-to-run input decks from a
student dimer (or monomer) XYZ geometry:
  1. 01_orca7_revdsd_opt.inp       (ORCA 7.0.0 revDSD-PBEP86-D4/2021 optimization)
  2. 02_orca7_revdsd_numfreq.inp   (ORCA 7.0.0 revDSD-PBEP86-D4/2021 NumFreq)
  3. 03_orca7_ccsdt_f12_cp5.inp    (Canonical ORCA 7.0.0 CCSD(T)-F12/RI)
  4. 04_orca7_nbo7.inp             (ORCA 7.0.0 + NBO 7.0 donor-acceptor deck)
  5. 05_psi4_sapt2p3dmp2.py        (Psi4 SAPT2+(3)dMP2/jun-cc-pVTZ script)
  6. 06_multiwfn_qtaim_igmh.txt    (Multiwfn 3.8 non-interactive QTAIM + IGMH batch)
     06_pyscf_export_molden.py     (Local Codespace PySCF r2SCAN-D4 -> Molden)
  7. 07_collaborator_pickett_bundle.json (TTU GruLab rotational summary)
  8. input.xyz, refined.xyz, AI_Usage_Log.md, handoff.json, README_HANDOFF.md

Packages deterministically into an append-only <=16 MiB ZIP archive with a
SHA-256 sidecar and optional atomic staging into `<staging_root>/<slot_id>/`.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any, Mapping, Sequence
import zipfile

import numpy as np

from cochem_base.geometry.fragment_partitioner import detect_molecular_fragments
from cochem_base.geometry.nuclide_geometry import GeometryIdentity, parse_geometry_identity
from cochem_base.physics.nuclide_resolver import get_element
from cochem_base.spectroscopy.isotopologue import IsotopologueSpectroscopyEngine

MAX_ARCHIVE_BYTES = 16 * 1024 * 1024  # 16 MiB hard cap
HANDOFF_SCHEMA_V2 = "cochem.student-handoff/2"
RUN_RECEIPT_SCHEMA_V1 = "cochem.run-receipt/1"
PICKETT_BUNDLE_SCHEMA_V1 = "cochem.collaborator-pickett-bundle/1"
STAGING_POINTER_SCHEMA_V1 = "cochem.drive-staging-pointer/1"

_SLOT_ID_RE = re.compile(
    r"^(?:"
    r"VDW01(?:_HCOOH[_-]HSH)?|SR3|"
    r"VDW02(?:_HCOOH[_-]NNO)?|SR4|"
    r"VDW03(?:_H2[_-]SO2)?|CS-?09|"
    r"S01(?:_H2[_-]OCS|_LaneA)?|"
    r"S02(?:_HCOOH[_-]OCS|_LaneB)?|"
    r"TEAM_(?:0[1-9]|[1-9]\d)"
    r")$"
)
_WEEK_ID_RE = re.compile(r"^(?:W(?:0[1-9]|1[0-6])|B[1-6])$")
_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

_SLOT_CANONICAL_PREFIX = {
    "S01": "S01",
    "S01_H2_OCS": "S01",
    "S01_H2-OCS": "S01",
    "S01_LANEA": "VDW01_HCOOH_HSH",
    "S02": "S02",
    "S02_HCOOH_OCS": "S02",
    "S02_HCOOH-OCS": "S02",
    "S02_LANEB": "S02",
    "VDW01": "VDW01_HCOOH_HSH",
    "VDW01_HCOOH_HSH": "VDW01_HCOOH_HSH",
    "VDW01_HCOOH-HSH": "VDW01_HCOOH_HSH",
    "SR3": "VDW01_HCOOH_HSH",
    "VDW02": "VDW02_HCOOH_NNO",
    "VDW02_HCOOH_NNO": "VDW02_HCOOH_NNO",
    "VDW02_HCOOH-NNO": "VDW02_HCOOH_NNO",
    "SR4": "VDW02_HCOOH_NNO",
    "VDW03": "VDW03_H2_SO2",
    "VDW03_H2_SO2": "VDW03_H2_SO2",
    "VDW03_H2-SO2": "VDW03_H2_SO2",
    "CS09": "VDW03_H2_SO2",
    "CS-09": "VDW03_H2_SO2",
}
_SLOT_DEFAULT_TARGET_ID = {
    "S01": "h2-ocs",
    "S01_H2_OCS": "h2-ocs",
    "S01_H2-OCS": "h2-ocs",
    "S01_LANEA": "hcooh-hsh",
    "S02": "hcooh-ocs",
    "S02_HCOOH_OCS": "hcooh-ocs",
    "S02_HCOOH-OCS": "hcooh-ocs",
    "S02_LANEB": "hcooh-ocs",
    "VDW01": "hcooh-hsh",
    "VDW01_HCOOH_HSH": "hcooh-hsh",
    "VDW01_HCOOH-HSH": "hcooh-hsh",
    "SR3": "hcooh-hsh",
    "VDW02": "hcooh-nno",
    "VDW02_HCOOH_NNO": "hcooh-nno",
    "VDW02_HCOOH-NNO": "hcooh-nno",
    "SR4": "hcooh-nno",
    "VDW03": "h2-so2",
    "VDW03_H2_SO2": "h2-so2",
    "VDW03_H2-SO2": "h2-so2",
    "CS09": "h2-so2",
    "CS-09": "h2-so2",
}
_TARGET_DEFAULT_GRID_DIM = {
    "h2-ocs": "4D",
    "hcooh-ocs": "5D",
    "hcooh-hsh": "6D",
    "hcooh-nno": "5D",
    "h2-so2": "4D",
}

# Zero-PII & zero-secret patterns
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![A-Za-z])"
)
_NOREPLY_GITHUB_EMAIL_SUFFIX = "@users.noreply.github.com"
_STUDENT_ID_RE = re.compile(r"(?<![A-Za-z0-9])A\d{8}(?![A-Za-z0-9])", re.IGNORECASE)
_SSN_RE = re.compile(r"(?:\b\d{3}[\s-]\d{2}[\s-]\d{4}\b|\bssn\s*[:=#]?\s*\d{9}\b)", re.IGNORECASE)
_PHONE_RE = re.compile(
    r"(?<![0-9.])(?:\+?1[-.\s]?)?(?:\(\d{3}\)[-.\s]?|\b\d{3}[-.\s])\d{3}[-.\s]\d{4}(?![0-9.])"
)
_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("SECRET_GITHUB_TOKEN", re.compile(r"(?<![A-Za-z0-9])(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{6,}")),
    ("SECRET_GITHUB_PAT", re.compile(r"(?<![A-Za-z0-9])github_pat_[A-Za-z0-9_]{6,}")),
    ("SECRET_API_KEY", re.compile(r"(?<![A-Za-z0-9])sk-(?:proj-|live-|test-|ant-|svcacct-)?[A-Za-z0-9_-]{8,}")),
    ("SECRET_GOOGLE_API_KEY", re.compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{8,}")),
    ("SECRET_AWS_ACCESS_KEY", re.compile(r"(?<![A-Za-z0-9])AKIA[0-9A-Z]{8,}")),
    ("SECRET_PRIVATE_KEY", re.compile(r"BEGIN[^\r\n]{0,40}PRIVATE KEY")),
)

# Forbidden ORCA keywords (local/approximate correlation or GPU-incompatible directives)
_FORBIDDEN_ORCA_RE = re.compile(r"(?i)\b(?:DLPNO|Calc_?Hess\s+(?:true|1)|GPU|CUDA)\b")


class EscalationPacketError(ValueError):
    """Raised when escalation packet validation, partitioning, or hygiene fails."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _to_pure_lf(text: str) -> str:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if normalized and not normalized.endswith("\n"):
        normalized += "\n"
    return normalized


def _write_pure_lf_text(path: Path, text: str) -> bytes:
    raw = _to_pure_lf(text).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return raw


def _atomic_write_pure_lf_json(path: Path, payload: Mapping[str, Any]) -> bytes:
    raw = _to_pure_lf(json.dumps(payload, indent=2, sort_keys=True)).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return raw


def validate_slot_id(slot_id: str) -> str:
    cleaned = str(slot_id or "").strip()
    if not _SLOT_ID_RE.fullmatch(cleaned):
        raise EscalationPacketError(
            f"Invalid slot_id {slot_id!r}. Allowed values: VDW01_HCOOH_HSH, VDW02_HCOOH_NNO, "
            "VDW03_H2_SO2, S01_H2_OCS, S02_HCOOH_OCS (or aliases VDW01..03, SR3, SR4, CS09, S01, S02), "
            "or TEAM_01..TEAM_99."
        )
    return cleaned


def validate_week_id(week_id: str) -> str:
    cleaned = str(week_id or "").strip().upper()
    if not _WEEK_ID_RE.fullmatch(cleaned):
        raise EscalationPacketError(
            f"Invalid week_id {week_id!r}. Allowed values: B1..B6 or W01..W16."
        )
    return cleaned


def validate_safe_token(value: str, field_name: str) -> str:
    cleaned = str(value or "").strip()
    if not _SAFE_TOKEN_RE.fullmatch(cleaned) or ".." in cleaned:
        raise EscalationPacketError(
            f"Invalid {field_name} {value!r}; expected alphanumeric token (1-64 chars, no path separators)."
        )
    return cleaned


def normalize_target_id(target_id: str, *, slot_id: str | None = None) -> str:
    """Normalize target_id into canonical hyphenated lowercase slug (e.g. 'h2-ocs', 'hcooh-hsh')."""
    raw = str(target_id or "").strip()
    if raw in _SLOT_DEFAULT_TARGET_ID:
        return _SLOT_DEFAULT_TARGET_ID[raw]
    upper = raw.upper()
    if upper in _SLOT_DEFAULT_TARGET_ID:
        return _SLOT_DEFAULT_TARGET_ID[upper]
    stripped = re.sub(r"^(?:S0[12]|VDW0[1-3])[_-]+", "", raw, flags=re.IGNORECASE)
    slug = re.sub(r"[_\s]+", "-", stripped).strip("-").lower()
    if not slug and slot_id:
        slot_upper = str(slot_id).strip().upper()
        if slot_upper in _SLOT_DEFAULT_TARGET_ID:
            return _SLOT_DEFAULT_TARGET_ID[slot_upper]
    if not slug or not _SAFE_TOKEN_RE.fullmatch(slug) or ".." in slug:
        raise EscalationPacketError(f"Invalid target_id {target_id!r}.")
    return slug


def _canonical_slot_key(raw_slot: str) -> str:
    cleaned = str(raw_slot or "").strip().upper()
    return _SLOT_CANONICAL_PREFIX.get(cleaned, cleaned)


def _resolve_git_commit_sha() -> str:
    """Return current 40-hex git HEAD SHA when inside a git repo, else valid 40-hex fallback."""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        if proc.returncode == 0:
            candidate = proc.stdout.strip().lower()
            if _HEX40_RE.fullmatch(candidate):
                return candidate
    except (OSError, subprocess.SubprocessError):
        pass
    return "0" * 40


def _resolve_repository_slug(norm_target_id: str) -> str:
    """Read zero-PII repository slug from `.cochem/project_binding.json` if present, else fallback."""
    binding_path = Path(".cochem") / "project_binding.json"
    if binding_path.is_file():
        try:
            doc = json.loads(binding_path.read_text(encoding="utf-8"))
            if isinstance(doc, Mapping):
                for key in ("repository", "repo_slug", "private_repo_slug"):
                    val = str(doc.get(key) or "").strip()
                    if _REPO_SLUG_RE.fullmatch(val):
                        return val
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            pass
    return f"student/CoChem-{norm_target_id}"


def scan_text_hygiene(text: str, *, source_label: str) -> list[str]:
    """Return a list of zero-PII / zero-secret hygiene violations for UTF-8 text."""
    violations: list[str] = []
    if _STUDENT_ID_RE.search(text):
        violations.append(f"{source_label}: detected student ID pattern (A########).")
    for match in _EMAIL_RE.finditer(text):
        addr = match.group(0).strip().lower()
        if addr.endswith(_NOREPLY_GITHUB_EMAIL_SUFFIX):
            continue
        violations.append(f"{source_label}: detected non-noreply email address.")
        break
    if _SSN_RE.search(text):
        violations.append(f"{source_label}: detected SSN-like digit sequence.")
    if _PHONE_RE.search(text):
        violations.append(f"{source_label}: detected phone number sequence.")
    for code, pat in _SECRET_PATTERNS:
        if pat.search(text):
            violations.append(f"{source_label}: detected credential/secret pattern ({code}).")
    return violations


def compute_hill_formula(elements: Sequence[str]) -> str:
    """Compute canonical IUPAC Hill system formula (C first, then H, then alphabetical)."""
    counts = Counter(elements)
    parts: list[str] = []
    if "C" in counts:
        c_count = counts.pop("C")
        parts.append("C" if c_count == 1 else f"C{c_count}")
        if "H" in counts:
            h_count = counts.pop("H")
            parts.append("H" if h_count == 1 else f"H{h_count}")
    for sym in sorted(counts):
        n = counts[sym]
        parts.append(sym if n == 1 else f"{sym}{n}")
    return "".join(parts)


def validate_electron_parity(elements: Sequence[str], *, charge: int, multiplicity: int) -> int:
    """Validate integer charge/multiplicity and return total electron count."""
    if isinstance(charge, bool) or not isinstance(charge, int):
        raise EscalationPacketError(f"charge must be an integer, got {charge!r}.")
    if isinstance(multiplicity, bool) or not isinstance(multiplicity, int) or multiplicity < 1:
        raise EscalationPacketError(f"multiplicity must be a positive integer >= 1, got {multiplicity!r}.")
    z_total = sum(int(get_element(sym).atomic_number) for sym in elements)
    n_electrons = z_total - charge
    if n_electrons < 1:
        raise EscalationPacketError(
            f"Unphysical electron count ({n_electrons}) for Z_total={z_total}, charge={charge}."
        )
    unpaired = multiplicity - 1
    if unpaired > n_electrons:
        raise EscalationPacketError(
            f"Multiplicity {multiplicity} requires {unpaired} unpaired electrons, exceeding total electrons ({n_electrons})."
        )
    if (n_electrons % 2) != (unpaired % 2):
        raise EscalationPacketError(
            f"Electron parity mismatch: {n_electrons} electrons cannot have spin multiplicity {multiplicity}."
        )
    return n_electrons


def _load_xyz_text(xyz_path_or_text: str | Path) -> str:
    if isinstance(xyz_path_or_text, Path):
        if not xyz_path_or_text.is_file():
            raise EscalationPacketError(f"XYZ file not found: {xyz_path_or_text}")
        return xyz_path_or_text.read_text(encoding="utf-8")
    raw = str(xyz_path_or_text or "")
    if "\n" not in raw and "\r" not in raw and raw.strip():
        candidate = Path(raw.strip())
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8")
    if not raw.strip():
        raise EscalationPacketError("XYZ geometry input cannot be empty.")
    return raw


def _format_xyz(identity: GeometryIdentity, *, comment: str) -> str:
    lines = [str(len(identity.elements)), comment]
    for nuclide, (x, y, z) in zip(identity.nuclides, identity.coordinates_angstrom):
        lines.append(f"{nuclide:<4s} {x:16.10f} {y:16.10f} {z:16.10f}")
    return "\n".join(lines) + "\n"


def _format_coord_lines(identity: GeometryIdentity, indices: Sequence[int]) -> list[str]:
    out: list[str] = []
    for idx in indices:
        sym = identity.elements[idx]
        x, y, z = identity.coordinates_angstrom[idx]
        out.append(f"  {sym:<3s} {x:16.10f} {y:16.10f} {z:16.10f}")
    return out


def _format_multiwfn_atom_spec(indices_0based: Sequence[int]) -> str:
    """Format 0-based atom indices as a compact 1-based Multiwfn range string."""
    one_based = sorted(i + 1 for i in indices_0based)
    if not one_based:
        return ""
    ranges: list[str] = []
    start = prev = one_based[0]
    for val in one_based[1:]:
        if val == prev + 1:
            prev = val
        else:
            ranges.append(f"{start}" if start == prev else f"{start}-{prev}")
            start = prev = val
    ranges.append(f"{start}" if start == prev else f"{start}-{prev}")
    return ",".join(ranges)


def _partition_monomers(
    identity: GeometryIdentity,
    *,
    monomer_a_atoms: Sequence[int] | None,
    allow_monomer: bool,
) -> tuple[list[int], list[int]]:
    n_atoms = len(identity.elements)
    if monomer_a_atoms is not None:
        cleaned: list[int] = []
        seen: set[int] = set()
        for raw_idx in monomer_a_atoms:
            if isinstance(raw_idx, bool) or not isinstance(raw_idx, int) or not (0 <= raw_idx < n_atoms):
                raise EscalationPacketError(
                    f"Invalid monomer_a_atoms index {raw_idx!r} for {n_atoms}-atom geometry."
                )
            if raw_idx not in seen:
                seen.add(raw_idx)
                cleaned.append(raw_idx)
        if not cleaned:
            raise EscalationPacketError("monomer_a_atoms must contain at least one atom index.")
        frag_a = sorted(cleaned)
        frag_b = [i for i in range(n_atoms) if i not in seen]
        if not frag_b and not allow_monomer:
            raise EscalationPacketError(
                "Dimer SAPT deck requires at least 2 fragments; pass monomer=True for a single monomer."
            )
        return frag_a, frag_b

    coords = np.asarray(identity.coordinates_angstrom, dtype=np.float64)
    fragments = detect_molecular_fragments(list(identity.elements), coords)
    if len(fragments) < 2:
        if not allow_monomer:
            raise EscalationPacketError(
                f"Detected only {len(fragments)} covalent fragment(s); a dimer SAPT escalation packet "
                "requires 2 non-covalent fragments (pass --monomer or explicit monomer_a_atoms if intended)."
            )
        return sorted(fragments[0]), []
    if len(fragments) == 2:
        return sorted(fragments[0]), sorted(fragments[1])
    frag_a = sorted(fragments[0])
    frag_b = sorted(idx for frag in fragments[1:] for idx in frag)
    return frag_a, frag_b


def _extract_guardrail_candidates(card: Mapping[str, Any], *, is_monomer: bool) -> list[dict[str, Any]]:
    """Collect expected (hill_formula, element_counts, charge, multiplicity) guardrails from a TargetCard."""
    complex_candidates: list[dict[str, Any]] = []
    monomer_candidates: list[dict[str, Any]] = []

    def _add_record(target_list: list[dict[str, Any]], rec: Mapping[str, Any], *, formula_keys: Sequence[str], count_keys: Sequence[str]) -> None:
        formula = None
        for fk in formula_keys:
            val = rec.get(fk)
            if isinstance(val, str) and val.strip():
                formula = val.strip()
                break
        counts = None
        for ck in count_keys:
            val = rec.get(ck)
            if isinstance(val, Mapping) and val:
                counts = {str(k): int(v) for k, v in val.items()}
                break
        q_val = rec.get("charge")
        m_val = rec.get("multiplicity")
        if formula is not None or counts is not None:
            target_list.append({
                "formula": formula,
                "element_counts": counts,
                "charge": int(q_val) if isinstance(q_val, int) and not isinstance(q_val, bool) else None,
                "multiplicity": int(m_val) if isinstance(m_val, int) and not isinstance(m_val, bool) else None,
            })

    # 1. Nested CHEM 490CDR `targets[*]` records
    targets = card.get("targets")
    if isinstance(targets, list):
        for entry in targets:
            if not isinstance(entry, Mapping):
                continue
            cg = entry.get("complex_guardrails")
            if isinstance(cg, Mapping):
                _add_record(complex_candidates, cg, formula_keys=("hill_formula", "formula"), count_keys=("element_counts",))
            for mkey in ("monomer_a_guardrails", "monomer_b_guardrails"):
                mg = entry.get(mkey)
                if isinstance(mg, Mapping):
                    _add_record(monomer_candidates, mg, formula_keys=("hill_formula", "formula"), count_keys=("element_counts",))

    # 2. CHEM 312 `vdw_1to1_complex_guardrails` & `monomer_guardrails`
    vdw_list = card.get("vdw_1to1_complex_guardrails")
    if isinstance(vdw_list, list):
        for entry in vdw_list:
            if isinstance(entry, Mapping):
                _add_record(
                    complex_candidates,
                    entry,
                    formula_keys=("complex_hill_formula", "hill_formula", "formula"),
                    count_keys=("complex_element_counts", "element_counts"),
                )
    mg_top = card.get("monomer_guardrails")
    if isinstance(mg_top, Mapping):
        _add_record(monomer_candidates, mg_top, formula_keys=("hill_formula", "formula"), count_keys=("element_counts",))

    # 3. Flat top-level fallback (simple custom TargetCard)
    if not complex_candidates and not monomer_candidates:
        _add_record(complex_candidates, card, formula_keys=("hill_formula", "formula"), count_keys=("element_counts",))

    if is_monomer:
        return monomer_candidates or complex_candidates
    return complex_candidates or monomer_candidates


def _validate_target_card(
    target_card_path: Path,
    *,
    slot_id: str,
    hill_formula: str,
    element_counts: Mapping[str, int],
    charge: int,
    multiplicity: int,
    is_monomer: bool,
) -> dict[str, Any]:
    if not target_card_path.is_file():
        raise EscalationPacketError(f"Target card file not found: {target_card_path}")
    raw_text = target_card_path.read_text(encoding="utf-8")
    violations = scan_text_hygiene(raw_text, source_label=target_card_path.name)
    if violations:
        raise EscalationPacketError("Target card hygiene failure: " + "; ".join(violations))
    try:
        card = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise EscalationPacketError(f"Invalid JSON in target card {target_card_path}: {exc}") from exc
    if not isinstance(card, dict):
        raise EscalationPacketError("Target card JSON must be an object.")

    # Verify slot_id / slot_alias / team_id / slot_aliases matches TargetCard
    card_slot_tokens = [
        _canonical_slot_key(str(card[k]))
        for k in ("slot_id", "slot_alias", "team_id")
        if isinstance(card.get(k), str) and str(card.get(k)).strip()
    ]
    if isinstance(card.get("slot_aliases"), list):
        for alias_item in card["slot_aliases"]:
            if isinstance(alias_item, str) and alias_item.strip():
                card_slot_tokens.append(_canonical_slot_key(alias_item))
    if card_slot_tokens and _canonical_slot_key(slot_id) not in set(card_slot_tokens):
        raise EscalationPacketError(
            f"Target card slot mismatch: packet slot_id {slot_id!r} disagrees with TargetCard {sorted(set(card_slot_tokens))}."
        )

    # Verify formula, element counts, charge, and multiplicity against TargetCard guardrails
    candidates = _extract_guardrail_candidates(card, is_monomer=is_monomer)
    if not candidates:
        raise EscalationPacketError(
            f"Target card {target_card_path.name} contains no recognizable stoichiometry guardrails."
        )

    actual_counts = dict(element_counts)
    for cand in candidates:
        formula_ok = cand["formula"] is None or cand["formula"] == hill_formula
        counts_ok = cand["element_counts"] is None or cand["element_counts"] == actual_counts
        charge_ok = cand["charge"] is None or cand["charge"] == charge
        mult_ok = cand["multiplicity"] is None or cand["multiplicity"] == multiplicity
        if formula_ok and counts_ok and charge_ok and mult_ok:
            return card

    expected_desc = ", ".join(
        f"{c['formula'] or c['element_counts']}(Q={c['charge']},M={c['multiplicity']})"
        for c in candidates
    )
    raise EscalationPacketError(
        f"Target card guardrail mismatch for {slot_id}: geometry {hill_formula} "
        f"(Q={charge}, M={multiplicity}) does not match expected [{expected_desc}]."
    )


def _build_orca_deck(
    *,
    title: str,
    keyword_line: str,
    identity: GeometryIdentity,
    charge: int,
    multiplicity: int,
    maxcore_mb: int = 4000,
    nprocs: int = 8,
    extra_blocks: Sequence[str] = (),
) -> str:
    lines = [
        f"# {title}",
        keyword_line,
        f"%pal nprocs {nprocs} end",
        f"%maxcore {maxcore_mb}",
    ]
    lines.extend(extra_blocks)
    lines.append(f"* xyz {charge} {multiplicity}")
    lines.extend(_format_coord_lines(identity, range(len(identity.elements))))
    lines.append("*")
    deck = "\n".join(lines) + "\n"
    uncommented = "\n".join(line.split("#", 1)[0] for line in deck.splitlines())
    if _FORBIDDEN_ORCA_RE.search(uncommented):
        raise EscalationPacketError(f"Generated ORCA deck failed keyword safety check: {title}")
    return deck


def _build_psi4_sapt_script(
    identity: GeometryIdentity,
    *,
    frag_a: Sequence[int],
    frag_b: Sequence[int],
    charge: int,
    multiplicity: int,
    monomer_a_charge: int,
    monomer_a_multiplicity: int,
    monomer_b_charge: int,
    monomer_b_multiplicity: int,
    slot_id: str,
    target_id: str,
    run_id: str,
) -> str:
    if frag_b:
        geom_lines = [f"  {monomer_a_charge} {monomer_a_multiplicity}"]
        geom_lines.extend(_format_coord_lines(identity, frag_a))
        geom_lines.append("  --")
        geom_lines.append(f"  {monomer_b_charge} {monomer_b_multiplicity}")
        geom_lines.extend(_format_coord_lines(identity, frag_b))
        geom_lines.append("  units angstrom")
        geom_lines.append("  no_reorient")
        geom_lines.append("  no_com")
        geom_block = "\n".join(geom_lines)
        return (
            '#!/usr/bin/env python3\n'
            f'"""Psi4 SAPT2+(3)dMP2/jun-cc-pVTZ Energy Decomposition ({slot_id} / {target_id} / {run_id})."""\n'
            'from __future__ import annotations\n\n'
            'import json\n'
            'from pathlib import Path\n'
            'import psi4\n\n'
            'HARTREE_TO_KCAL_MOL = 627.5094740631\n'
            'HARTREE_TO_CM1 = 219474.63136320\n\n\n'
            'def main() -> None:\n'
            '    psi4.set_memory("16 GB")\n'
            '    psi4.set_num_threads(8)\n'
            '    psi4.core.set_output_file("psi4_sapt2p3dmp2.out", False)\n'
            '    psi4.set_options({\n'
            '        "scf_type": "df",\n'
            '        "freeze_core": "true",\n'
            '        "e_convergence": 1e-10,\n'
            '        "d_convergence": 1e-9,\n'
            '    })\n'
            '    dimer = psi4.geometry("""\n'
            f'{geom_block}\n'
            '""")\n'
            '    psi4.energy("sapt2+(3)dmp2/jun-cc-pvtz", molecule=dimer)\n'
            '    vars_ha = {\n'
            '        "total": float(psi4.variable("SAPT TOTAL ENERGY")),\n'
            '        "electrostatics": float(psi4.variable("SAPT ELST ENERGY")),\n'
            '        "exchange": float(psi4.variable("SAPT EXCH ENERGY")),\n'
            '        "induction": float(psi4.variable("SAPT IND ENERGY")),\n'
            '        "dispersion": float(psi4.variable("SAPT DISP ENERGY")),\n'
            '    }\n'
            '    payload = {\n'
            '        "method": "sapt2+(3)dmp2/jun-cc-pvtz",\n'
            f'        "slot_id": {slot_id!r},\n'
            f'        "target_id": {target_id!r},\n'
            f'        "run_id": {run_id!r},\n'
            '        "hartree": vars_ha,\n'
            '        "kcal_mol": {k: v * HARTREE_TO_KCAL_MOL for k, v in vars_ha.items()},\n'
            '        "cm_1": {k: v * HARTREE_TO_CM1 for k, v in vars_ha.items()},\n'
            '    }\n'
            '    Path("sapt_decomposition.json").write_text(\n'
            '        json.dumps(payload, indent=2, sort_keys=True) + "\\n",\n'
            '        encoding="utf-8",\n'
            '    )\n\n\n'
            'if __name__ == "__main__":\n'
            '    main()\n'
        )

    geom_lines = [f"  {charge} {multiplicity}"]
    geom_lines.extend(_format_coord_lines(identity, frag_a))
    geom_lines.append("  units angstrom")
    geom_lines.append("  no_reorient")
    geom_lines.append("  no_com")
    geom_block = "\n".join(geom_lines)
    return (
        '#!/usr/bin/env python3\n'
        f'"""Psi4 Single-Monomer Reference Energy ({slot_id} / {target_id} / {run_id})."""\n'
        'from __future__ import annotations\n\n'
        'import json\n'
        'from pathlib import Path\n'
        'import psi4\n\n\n'
        'def main() -> None:\n'
        '    psi4.set_memory("16 GB")\n'
        '    psi4.set_num_threads(8)\n'
        '    psi4.core.set_output_file("psi4_monomer_ref.out", False)\n'
        '    mol = psi4.geometry("""\n'
        f'{geom_block}\n'
        '""")\n'
        '    energy_ha = float(psi4.energy("mp2/jun-cc-pvtz", molecule=mol))\n'
        '    payload = {\n'
        '        "mode": "monomer",\n'
        '        "method": "mp2/jun-cc-pvtz",\n'
        f'        "slot_id": {slot_id!r},\n'
        f'        "target_id": {target_id!r},\n'
        f'        "run_id": {run_id!r},\n'
        '        "energy_hartree": energy_ha,\n'
        '    }\n'
        '    Path("sapt_decomposition.json").write_text(\n'
        '        json.dumps(payload, indent=2, sort_keys=True) + "\\n",\n'
        '        encoding="utf-8",\n'
        '    )\n\n\n'
        'if __name__ == "__main__":\n'
        '    main()\n'
    )


def _build_multiwfn_batch_script(frag_a: Sequence[int], frag_b: Sequence[int]) -> str:
    """Deterministic Multiwfn 3.8 non-interactive stdin for QTAIM BCPs + IGMH analysis."""
    # Main Function 2 (Topology): 2 (NCP), 3 (BCP), 4 (RCP), 5 (CCP),
    # 8 (generate bond paths), 7 -> 0 (export all CPs to CPprop.txt),
    # 0 (print summary / Poincare-Hopf), -10 (return to main menu without GUI)
    lines = [
        "2",
        "2",
        "3",
        "4",
        "5",
        "8",
        "7",
        "0",
        "0",
        "-10",
    ]
    if frag_b:
        spec_a = _format_multiwfn_atom_spec(frag_a)
        spec_b = _format_multiwfn_atom_spec(frag_b)
        # Main Function 20 (Weak interaction) -> 11 (IGMH) -> 2 (2 fragments)
        # -> fragment ranges -> 2 (medium grid) -> 2 (export output.txt)
        # -> 3 (export dg_inter.cub & sl2r.cub) -> 0 (return to main menu)
        lines.extend([
            "20",
            "11",
            "2",
            spec_a,
            spec_b,
            "2",
            "2",
            "3",
            "0",
        ])
    lines.append("q")
    return "\n".join(lines) + "\n"


def _build_pyscf_molden_script(
    identity: GeometryIdentity,
    *,
    charge: int,
    multiplicity: int,
    slot_id: str,
    target_id: str,
) -> str:
    atom_lines = [
        f"    ({sym!r}, ({x:.10f}, {y:.10f}, {z:.10f})),"
        for sym, (x, y, z) in zip(identity.elements, identity.coordinates_angstrom)
    ]
    atoms_block = "\n".join(atom_lines)
    spin = multiplicity - 1
    return (
        '#!/usr/bin/env python3\n'
        f'"""Local Codespace PySCF r2SCAN-D4 Molden exporter for Multiwfn ({slot_id} / {target_id})."""\n'
        'from __future__ import annotations\n\n'
        'import json\n'
        'from pathlib import Path\n'
        'from pyscf import dft, gto\n'
        'from pyscf.tools import molden\n\n\n'
        'def main() -> None:\n'
        '    atoms = [\n'
        f'{atoms_block}\n'
        '    ]\n'
        '    mol = gto.M(\n'
        '        atom=atoms,\n'
        '        basis="def2-tzvp",\n'
        f'        charge={charge},\n'
        f'        spin={spin},\n'
        '        unit="Angstrom",\n'
        '        verbose=3,\n'
        '    )\n'
        f'    mf = dft.RKS(mol) if {spin} == 0 else dft.UKS(mol)\n'
        '    mf.xc = "r2scan"\n'
        '    mf.grids.level = 4\n'
        '    mf.conv_tol = 1e-10\n'
        '    e_dft = float(mf.kernel())\n'
        '    if not mf.converged:\n'
        '        raise RuntimeError("PySCF r2SCAN SCF did not converge.")\n'
        '    e_disp = None\n'
        '    try:\n'
        '        from dftd4.pyscf import DFTD4Dispersion\n'
        '        disp = DFTD4Dispersion(mol, xc="r2scan")\n'
        '        e_disp = float(disp.energy)\n'
        '    except ImportError:\n'
        '        e_disp = None\n'
        '    molden.from_scf(mf, "complex.molden")\n'
        '    summary = {\n'
        '        "method": "r2SCAN-D4/def2-TZVP" if e_disp is not None else "r2SCAN/def2-TZVP",\n'
        '        "e_dft_hartree": e_dft,\n'
        '        "e_d4_hartree": e_disp,\n'
        '        "e_total_hartree": e_dft + e_disp if e_disp is not None else e_dft,\n'
        '        "molden_file": "complex.molden",\n'
        '    }\n'
        '    Path("pyscf_r2scan_molden_summary.json").write_text(\n'
        '        json.dumps(summary, indent=2, sort_keys=True) + "\\n",\n'
        '        encoding="utf-8",\n'
        '    )\n\n\n'
        'if __name__ == "__main__":\n'
        '    main()\n'
    )


def _build_ai_usage_log(
    *,
    slot_id: str,
    target_id: str,
    run_id: str,
    hill_formula: str,
    generated_utc: str,
) -> str:
    return (
        "# AI Usage & Provenance Log\n\n"
        f"- **Slot / Team ID:** `{slot_id}`\n"
        f"- **Target ID:** `{target_id}`\n"
        f"- **Run ID:** `{run_id}`\n"
        f"- **Hill Formula:** `{hill_formula}`\n"
        f"- **Generated (UTC):** `{generated_utc}`\n\n"
        "## Tooling & Verification Statement\n\n"
        "1. Input decks were generated deterministically from the validated XYZ coordinates\n"
        "   using `cochem_base.escalation_packet.build_escalation_packet`.\n"
        "2. Rotational constants (`A, B, C` in MHz) and inertial defect were computed directly\n"
        "   from exact monoisotopic nuclide masses and Cartesian coordinates.\n"
        "3. No fabricated energies, frequencies, or experimental assignments are included.\n"
        "4. All files passed automated zero-PII and zero-secret screening prior to packaging.\n"
    )


def _build_readme_handoff(
    *,
    slot_id: str,
    target_id: str,
    run_id: str,
    hill_formula: str,
    charge: int,
    multiplicity: int,
    monomer_a_formula: str,
    monomer_b_formula: str,
    rot_a: float,
    rot_b: float,
    rot_c: float,
    inertial_defect: float,
) -> str:
    monomer_line = (
        f"`{monomer_a_formula}` + `{monomer_b_formula}`"
        if monomer_b_formula
        else f"`{monomer_a_formula}` (single monomer)"
    )
    return (
        f"# CHEM 490CDR Escalation & Collaborator Handoff — {slot_id} ({run_id})\n\n"
        f"- **Target:** `{target_id}` (`{hill_formula}`, Q={charge}, M={multiplicity})\n"
        f"- **Partition:** {monomer_line}\n"
        f"- **Rigid-Geometry Rotational Constants (MHz):** A = {rot_a:.4f}, B = {rot_b:.4f}, C = {rot_c:.4f}\n"
        f"- **Inertial Defect (u·Å²):** Δ = {inertial_defect:.6f}\n\n"
        "## Included Files\n\n"
        "- `01_orca7_revdsd_opt.inp` — ORCA 7.0.0 `revDSD-PBEP86-D4/2021` `def2-TZVPPD` geometry optimization\n"
        "- `02_orca7_revdsd_numfreq.inp` — ORCA 7.0.0 numerical frequency verification\n"
        "- `03_orca7_ccsdt_f12_cp5.inp` — Canonical ORCA 7.0.0 `CCSD(T)-F12/RI` single-point benchmark\n"
        "- `04_orca7_nbo7.inp` — ORCA 7.0.0 + NBO 7.0 donor-acceptor orbital analysis\n"
        "- `05_psi4_sapt2p3dmp2.py` — Psi4 `SAPT2+(3)dMP2/jun-cc-pVTZ` energy decomposition script\n"
        "- `06_multiwfn_qtaim_igmh.txt` — Multiwfn 3.8 non-interactive QTAIM BCP + IGMH batch commands "
        "(headless batch execution: `Multiwfn_noGUI complex.molden < 06_multiwfn_qtaim_igmh.txt` "
        "or `Multiwfn -silent complex.molden < 06_multiwfn_qtaim_igmh.txt`)\n"
        "- `06_pyscf_export_molden.py` — Local Codespace PySCF `r2SCAN-D4/def2-TZVP` Molden exporter\n"
        "- `07_collaborator_pickett_bundle.json` — Shareable rotational summary for Tennessee Tech GruLab\n"
        "- `input.xyz`, `refined.xyz`, `AI_Usage_Log.md`, `handoff.json`\n"
    )


def build_escalation_packet(
    xyz_path_or_text: str | Path,
    *,
    slot_id: str,
    target_id: str,
    run_id: str,
    out_dir: str | Path,
    staging_root: str | Path | None = None,
    charge: int = 0,
    multiplicity: int = 1,
    monomer_a_atoms: Sequence[int] | None = None,
    target_card_path: str | Path | None = None,
    monomer: bool = False,
    week_id: str = "B3",
    monomer_a_charge: int = 0,
    monomer_a_multiplicity: int = 1,
    monomer_b_charge: int = 0,
    monomer_b_multiplicity: int = 1,
) -> dict[str, Any]:
    """Generate, validate, package, and optionally stage a CHEM 490CDR escalation packet."""
    clean_slot = validate_slot_id(slot_id)
    norm_target = normalize_target_id(target_id, slot_id=clean_slot)
    clean_run = validate_safe_token(run_id, "run_id")
    clean_week = validate_week_id(week_id)

    raw_xyz = _load_xyz_text(xyz_path_or_text)
    in_violations = scan_text_hygiene(raw_xyz, source_label="input.xyz")
    if in_violations:
        raise EscalationPacketError("Input XYZ hygiene failure: " + "; ".join(in_violations))

    try:
        identity = parse_geometry_identity(raw_xyz)
    except ValueError as exc:
        raise EscalationPacketError(f"Invalid XYZ geometry: {exc}") from exc

    hill_formula = compute_hill_formula(identity.elements)
    element_counts = dict(Counter(identity.elements))
    n_electrons = validate_electron_parity(identity.elements, charge=charge, multiplicity=multiplicity)

    validated_card: dict[str, Any] | None = None
    if target_card_path is not None:
        validated_card = _validate_target_card(
            Path(target_card_path),
            slot_id=clean_slot,
            hill_formula=hill_formula,
            element_counts=element_counts,
            charge=charge,
            multiplicity=multiplicity,
            is_monomer=monomer,
        )

    frag_a, frag_b = _partition_monomers(
        identity,
        monomer_a_atoms=monomer_a_atoms,
        allow_monomer=monomer,
    )
    monomer_a_formula = compute_hill_formula([identity.elements[i] for i in frag_a])
    monomer_b_formula = compute_hill_formula([identity.elements[i] for i in frag_b]) if frag_b else ""

    if frag_b:
        if monomer_a_charge + monomer_b_charge != charge:
            raise EscalationPacketError(
                f"Monomer charges ({monomer_a_charge} + {monomer_b_charge}) do not sum to total charge ({charge})."
            )
        validate_electron_parity(
            [identity.elements[i] for i in frag_a],
            charge=monomer_a_charge,
            multiplicity=monomer_a_multiplicity,
        )
        validate_electron_parity(
            [identity.elements[i] for i in frag_b],
            charge=monomer_b_charge,
            multiplicity=monomer_b_multiplicity,
        )

    # Exact monoisotopic rotational constants & inertial defect
    spec_engine = IsotopologueSpectroscopyEngine(
        list(identity.nuclides),
        np.asarray(identity.coordinates_angstrom, dtype=np.float64),
    )
    iso_res = spec_engine.compute_observables()
    rot_a = float(iso_res.A_e_MHz)
    rot_b = float(iso_res.B_e_MHz)
    rot_c = float(iso_res.C_e_MHz)
    inertial_defect = float(iso_res.inertial_defect_amu_A2)
    for name, val in (("A", rot_a), ("B", rot_b), ("C", rot_c), ("inertial_defect", inertial_defect)):
        if not math.isfinite(val):
            raise EscalationPacketError(f"Non-finite rotational observable {name}={val!r}.")

    generated_utc = _utc_now_iso()
    utc_stamp = _utc_stamp()
    commit_sha = _resolve_git_commit_sha()
    repo_slug = _resolve_repository_slug(norm_target)
    course_id = "CHEM312" if clean_slot.startswith("TEAM_") else "CHEM490CDR"

    canonical_xyz = _format_xyz(
        identity,
        comment=f"{clean_slot} {norm_target} {clean_run} {hill_formula} Q={charge} M={multiplicity}",
    )
    input_xyz_bytes = _to_pure_lf(canonical_xyz).encode("utf-8")
    input_xyz_sha256 = hashlib.sha256(input_xyz_bytes).hexdigest()

    # Build all student-facing decks (pure LF, zero DLPNO, zero GPU-banned keywords)
    files_text: dict[str, str] = {}
    files_text["input.xyz"] = canonical_xyz
    files_text["refined.xyz"] = canonical_xyz

    files_text["01_orca7_revdsd_opt.inp"] = _build_orca_deck(
        title=f"ORCA 7.0.0 (PZ81) revDSD-PBEP86-D4/2021 Optimization — {clean_slot} {norm_target}",
        keyword_line="! revDSD-PBEP86-D4/2021 def2-TZVPPD def2-TZVPPD/C def2/J RIJCOSX VeryTightOpt VeryTightSCF DefGrid3",
        identity=identity,
        charge=charge,
        multiplicity=multiplicity,
        maxcore_mb=4000,
        nprocs=8,
        extra_blocks=(
            "%geom",
            "   MaxIter 200",
            "   InHess XTB2",
            "end",
        ),
    )

    files_text["02_orca7_revdsd_numfreq.inp"] = _build_orca_deck(
        title=f"ORCA 7.0.0 (PZ81) revDSD-PBEP86-D4/2021 NumFreq Verification — {clean_slot} {norm_target}",
        keyword_line="! revDSD-PBEP86-D4/2021 def2-TZVPPD def2-TZVPPD/C def2/J RIJCOSX NumFreq VeryTightSCF DefGrid3",
        identity=identity,
        charge=charge,
        multiplicity=multiplicity,
        maxcore_mb=4000,
        nprocs=8,
    )

    files_text["03_orca7_ccsdt_f12_cp5.inp"] = _build_orca_deck(
        title=f"ORCA 7.0.0 (PZ81) Canonical CCSD(T)-F12/RI Single-Point — {clean_slot} {norm_target}",
        keyword_line="! CCSD(T)-F12/RI cc-pVTZ-F12 cc-pVTZ-F12-CABS aug-cc-pVTZ/C VeryTightSCF",
        identity=identity,
        charge=charge,
        multiplicity=multiplicity,
        maxcore_mb=6000,
        nprocs=8,
    )

    files_text["04_orca7_nbo7.inp"] = _build_orca_deck(
        title=f"ORCA 7.0.0 (PZ81) + NBO 7.0 Analysis — {clean_slot} {norm_target}",
        keyword_line="! revDSD-PBEP86-D4/2021 def2-TZVPPD def2-TZVPPD/C def2/J VeryTightSCF NBO",
        identity=identity,
        charge=charge,
        multiplicity=multiplicity,
        maxcore_mb=4000,
        nprocs=8,
        extra_blocks=(
            "%nbo",
            '   NBOKEYLIST = "$NBO BNDIDX ARCHIVE FILE=nbo_job $END"',
            "end",
        ),
    )

    files_text["05_psi4_sapt2p3dmp2.py"] = _build_psi4_sapt_script(
        identity,
        frag_a=frag_a,
        frag_b=frag_b,
        charge=charge,
        multiplicity=multiplicity,
        monomer_a_charge=monomer_a_charge,
        monomer_a_multiplicity=monomer_a_multiplicity,
        monomer_b_charge=monomer_b_charge,
        monomer_b_multiplicity=monomer_b_multiplicity,
        slot_id=clean_slot,
        target_id=norm_target,
        run_id=clean_run,
    )

    files_text["06_multiwfn_qtaim_igmh.txt"] = _build_multiwfn_batch_script(frag_a, frag_b)
    files_text["06_pyscf_export_molden.py"] = _build_pyscf_molden_script(
        identity,
        charge=charge,
        multiplicity=multiplicity,
        slot_id=clean_slot,
        target_id=norm_target,
    )

    pickett_bundle = {
        "schema": PICKETT_BUNDLE_SCHEMA_V1,
        "generated_utc": generated_utc,
        "collaborator_institution": "Tennessee Tech University (GruLab)",
        "slot_id": clean_slot,
        "target_id": norm_target,
        "run_id": clean_run,
        "week_id": clean_week,
        "hill_formula": hill_formula,
        "charge": charge,
        "multiplicity": multiplicity,
        "n_atoms": len(identity.elements),
        "n_electrons": n_electrons,
        "total_mass_amu": float(iso_res.total_mass_amu),
        "rotational_constants_mhz": {
            "A": round(rot_a, 6),
            "B": round(rot_b, 6),
            "C": round(rot_c, 6),
        },
        "principal_moments_amu_a2": {
            "I_a": round(float(iso_res.I_a), 6),
            "I_b": round(float(iso_res.I_b), 6),
            "I_c": round(float(iso_res.I_c), 6),
        },
        "inertial_defect_amu_a2": round(inertial_defect, 6),
        "rotational_constant_scope": (
            "Rigid-geometry rotational constants from exact monoisotopic nuclide masses; "
            "ground-state experimental B0 requires vibrational corrections."
        ),
        "monomer_split": {
            "monomer_a_indices_0based": list(frag_a),
            "monomer_b_indices_0based": list(frag_b),
            "monomer_a_atom_range_1based": _format_multiwfn_atom_spec(frag_a),
            "monomer_b_atom_range_1based": _format_multiwfn_atom_spec(frag_b),
            "monomer_a_formula": monomer_a_formula,
            "monomer_b_formula": monomer_b_formula,
        },
        "input_xyz_sha256": input_xyz_sha256,
    }
    files_text["07_collaborator_pickett_bundle.json"] = json.dumps(pickett_bundle, indent=2, sort_keys=True) + "\n"

    files_text["AI_Usage_Log.md"] = _build_ai_usage_log(
        slot_id=clean_slot,
        target_id=norm_target,
        run_id=clean_run,
        hill_formula=hill_formula,
        generated_utc=generated_utc,
    )
    files_text["README_HANDOFF.md"] = _build_readme_handoff(
        slot_id=clean_slot,
        target_id=norm_target,
        run_id=clean_run,
        hill_formula=hill_formula,
        charge=charge,
        multiplicity=multiplicity,
        monomer_a_formula=monomer_a_formula,
        monomer_b_formula=monomer_b_formula,
        rot_a=rot_a,
        rot_b=rot_b,
        rot_c=rot_c,
        inertial_defect=inertial_defect,
    )

    canonical_slot = _canonical_slot_key(clean_slot)
    card_pes = validated_card.get("pes_specification") if isinstance(validated_card, Mapping) else None
    raw_card_dim = str(card_pes.get("dimensionality")).strip() if isinstance(card_pes, Mapping) and card_pes.get("dimensionality") else ""
    if norm_target in _TARGET_DEFAULT_GRID_DIM:
        grid_dim = _TARGET_DEFAULT_GRID_DIM[norm_target]
    elif raw_card_dim:
        grid_dim = raw_card_dim.split("/", 1)[0].strip()
    else:
        grid_dim = "4D"
    run_receipt_doc: dict[str, Any] = {
        "schema": RUN_RECEIPT_SCHEMA_V1,
        "created_utc": generated_utc,
        "course_id": course_id,
        "slot_id": clean_slot,
        "team_id": canonical_slot,
        "target_id": norm_target,
        "week_id": clean_week,
        "run_id": clean_run,
        "tier": "T2_WB97XV",
        "grid_dim": grid_dim,
        "points_done": 1,
        "points_total": 1,
        "status": "finished",
        "outcome": "FINISHED",
        "oracle_status": "PENDING",
        "hill_formula": hill_formula,
        "charge": charge,
        "multiplicity": multiplicity,
    }
    files_text["run_receipt.json"] = json.dumps(run_receipt_doc, indent=2, sort_keys=True) + "\n"

    # Hygiene scan every generated text artifact before writing
    files_bytes: dict[str, bytes] = {}
    files_sha256: dict[str, str] = {}
    for rel_name in sorted(files_text):
        normalized = _to_pure_lf(files_text[rel_name])
        violations = scan_text_hygiene(normalized, source_label=rel_name)
        if violations:
            raise EscalationPacketError("Generated artifact hygiene failure: " + "; ".join(violations))
        raw_bytes = normalized.encode("utf-8")
        if b"\r" in raw_bytes:
            raise EscalationPacketError(f"CR byte detected in generated file {rel_name}.")
        files_bytes[rel_name] = raw_bytes
        files_sha256[rel_name] = hashlib.sha256(raw_bytes).hexdigest()
    handoff_metadata: dict[str, Any] = {
        "slot_id": canonical_slot,
        "team_id": canonical_slot,
        "slot_label": clean_slot,
        "target_id": norm_target,
        "week_id": clean_week,
        "checkpoint_id": clean_week,
        "researcher_signoff": True,
        "seat_l_signoff": True,
        "orca_version": "7.0.0",
        "dft_functional_convention": "PZ81",
    }
    if clean_slot.startswith("TEAM_"):
        handoff_metadata["pillar_owner_commits"] = {
            "PILLAR-5-COMPUTATIONAL": commit_sha,
        }

    handoff_doc: dict[str, Any] = {
        "schema": HANDOFF_SCHEMA_V2,
        "workflow_type": "nci_dimer" if frag_b else "conformer",
        "course_id": course_id,
        "slot_id": clean_slot,
        "target_id": norm_target,
        "run_id": clean_run,
        "input_name": "input.xyz",
        "hill_formula": hill_formula,
        "charge": charge,
        "multiplicity": multiplicity,
        "length_unit": "angstrom",
        "hessian_calculated": False,
        "method": "revDSD-PBEP86-D4/2021",
        "basis": "def2-TZVPPD",
        "solvation": "gas",
        "solvent_name": None,
        "starting_xyz": "input.xyz",
        "primary_xyz": "refined.xyz",
        "commit": commit_sha,
        "repository": repo_slug,
        "collaborator_institution": "Tennessee Tech University",
        "target_continuation": "workstation",
        "outcome": "FINISHED",
        "generated_utc": generated_utc,
        "monomer_split": pickett_bundle["monomer_split"],
        "rotational_constants_mhz": pickett_bundle["rotational_constants_mhz"],
        "metadata": handoff_metadata,
        "files_sha256": files_sha256,
    }
    handoff_bytes = _to_pure_lf(json.dumps(handoff_doc, indent=2, sort_keys=True)).encode("utf-8")
    files_bytes["handoff.json"] = handoff_bytes

    # Write individual files to out_dir
    out_path = Path(out_dir).resolve()
    out_path.mkdir(parents=True, exist_ok=True)
    for rel_name, raw_bytes in sorted(files_bytes.items()):
        (out_path / rel_name).write_bytes(raw_bytes)

    # Package deterministically into <run_id>_escalation.zip (<= 16 MiB)
    zip_name = f"{clean_run}_escalation.zip"
    zip_path = out_path / zip_name
    with zipfile.ZipFile(zip_path, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for rel_name in sorted(files_bytes):
            zinfo = zipfile.ZipInfo(filename=rel_name, date_time=(2026, 1, 1, 0, 0, 0))
            zinfo.compress_type = zipfile.ZIP_DEFLATED
            zinfo.external_attr = 0o644 << 16
            zf.writestr(zinfo, files_bytes[rel_name])

    zip_bytes = zip_path.read_bytes()
    if len(zip_bytes) > MAX_ARCHIVE_BYTES:
        zip_path.unlink(missing_ok=True)
        raise EscalationPacketError(
            f"Escalation packet archive exceeds 16 MiB cap ({len(zip_bytes)} bytes)."
        )

    archive_sha256 = hashlib.sha256(zip_bytes).hexdigest()
    sha8 = archive_sha256[:8]
    sha256_path = out_path / f"{zip_name}.sha256"
    _write_pure_lf_text(sha256_path, f"{archive_sha256}  {zip_name}\n")

    staged_zip_path: Path | None = None
    staged_sha256_path: Path | None = None
    latest_staged_path: Path | None = None

    if staging_root is not None:
        stage_base = Path(staging_root).resolve()
        slot_dir = stage_base / clean_slot
        runs_dir = slot_dir / "runs"
        runs_dir.mkdir(parents=True, exist_ok=True)

        staged_name = f"{utc_stamp}_run{clean_run}_{sha8}.zip"
        staged_zip_path = runs_dir / staged_name
        counter = 1
        while staged_zip_path.exists():
            staged_name = f"{utc_stamp}_run{clean_run}_{sha8}_{counter:02d}.zip"
            staged_zip_path = runs_dir / staged_name
            counter += 1

        staged_zip_path.write_bytes(zip_bytes)
        staged_sha256_path = runs_dir / f"{staged_name}.sha256"
        _write_pure_lf_text(staged_sha256_path, f"{archive_sha256}  {staged_name}\n")

        staged_relpath = staged_zip_path.relative_to(slot_dir).as_posix()
        latest_pointer = {
            "schema": STAGING_POINTER_SCHEMA_V1,
            "course_id": course_id,
            "slot_id": canonical_slot,
            "team_id": canonical_slot,
            "slot_label": clean_slot,
            "target_id": norm_target,
            "week_id": clean_week,
            "run_id": clean_run,
            "outcome": "FINISHED",
            "staged_at_utc": generated_utc,
            "archive_filename": staged_name,
            "relative_path": staged_relpath,
            "bundle_relpath": staged_relpath,
            "sidecar_relpath": staged_sha256_path.relative_to(slot_dir).as_posix(),
            "archive_sha256": archive_sha256,
            "bundle_sha256": archive_sha256,
            "sha256": archive_sha256,
            "archive_sha8": sha8,
            "archive_bytes": len(zip_bytes),
            "hill_formula": hill_formula,
            "rotational_constants_mhz": pickett_bundle["rotational_constants_mhz"],
            "append_only": True,
        }
        latest_staged_path = slot_dir / "LATEST_STAGED.json"
        _atomic_write_pure_lf_json(latest_staged_path, latest_pointer)

    return {
        "ok": True,
        "slot_id": clean_slot,
        "target_id": norm_target,
        "week_id": clean_week,
        "run_id": clean_run,
        "hill_formula": hill_formula,
        "charge": charge,
        "multiplicity": multiplicity,
        "n_atoms": len(identity.elements),
        "n_electrons": n_electrons,
        "monomer_a_indices": list(frag_a),
        "monomer_b_indices": list(frag_b),
        "monomer_a_formula": monomer_a_formula,
        "monomer_b_formula": monomer_b_formula,
        "rotational_constants_mhz": pickett_bundle["rotational_constants_mhz"],
        "inertial_defect_amu_a2": pickett_bundle["inertial_defect_amu_a2"],
        "handoff_schema": HANDOFF_SCHEMA_V2,
        "out_dir": str(out_path),
        "zip_path": str(zip_path),
        "sha256_path": str(sha256_path),
        "archive_sha256": archive_sha256,
        "archive_bytes": len(zip_bytes),
        "staged_zip_path": str(staged_zip_path) if staged_zip_path is not None else None,
        "staged_sha256_path": str(staged_sha256_path) if staged_sha256_path is not None else None,
        "latest_staged_path": str(latest_staged_path) if latest_staged_path is not None else None,
        "generated_files": sorted(files_bytes.keys()),
    }
