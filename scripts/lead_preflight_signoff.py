#!/usr/bin/env python3
"""Group Project Lead (Seat L) Biweekly Saturday 23:59 CT staging->checked promotion & TargetCard Gatekeeper.

Biweekly Saturday 23:59 CT staging->checked promotion (Seat PRs due Fri 23:59 CT -> Sun 06:00 CT sweep).
Verifies a team's `cochem.student-handoff/2` calculation bundle against the assigned
`targets/TEAM_0X_TargetCard.json` (formula/element counts, formal charge Q, multiplicity 2S+1),
enforces distinct 40-hex GitHub commit SHAs and declared 4-fork 2a provenance from rotating
8-pillar teammates (Rulings 5a/6a), scans every staged text file and image EXIF/metadata for
zero-PII and zero-secret hygiene (HC-4), validates absent-seat parity paths when
`Seat_Redistribution_Parity_Log.md` is present, embeds `seat_l_signoff: true` +
`pillar_owner_commits` into `handoff.json`, and emits `TEAM_0X_W<NN>_<sha8>.zip` + `.sha256`
ready for the biweekly Saturday 23:59 CT staging->checked promotion.
"""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import shutil
import struct
import sys
import tempfile
import zipfile
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "student") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "student"))
import handoff  # noqa: E402

HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
WEEK_RE = re.compile(r"^W(?:0[1-9]|1[0-5])$")
PARITY_CASE_REL_RE = re.compile(
    r"^results/seat_([A-Za-z0-9]+)/parity/(W(?:0[1-9]|1[0-5]))_for_seat_([A-Za-z0-9]+)/parity_case\.json$"
)
UPSTREAM_BASE_REPOS: frozenset[str] = frozenset(
    {
        "profjjk-cochem/cochem-base",
        "ansacs/cochem-base",
    }
)
VALID_PILLARS = frozenset(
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
STARTER_AI_LOG_MARKERS: tuple[str, ...] = (
    "_(fill in your name and Team ID",
    "_(fill in your assigned molecule",
    "_`<Your Name>, <YYYY-MM-DD>`_",
    "https://github.com/<your-username>/CoChem-BASE",
)

# Pre-seal HC-4 zero-PII & secret patterns (mirrors g0_g5_weekly_validator.py)
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![A-Za-z])"
)
_NOREPLY_GITHUB_EMAIL_SUFFIX = "@users.noreply.github.com"
_CUMBERLAND_A_NUM_RE = re.compile(r"(?<![A-Za-z0-9])A\d{8}(?![A-Za-z0-9])", re.IGNORECASE)
_SSN_RE = re.compile(r"(?:\b\d{3}[\s-]\d{2}[\s-]\d{4}\b|\bssn\s*[:=#]?\s*\d{9}\b)", re.IGNORECASE)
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
_IMAGE_SUFFIXES: frozenset[str] = frozenset({".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp"})
_EXIF_SENSITIVE_TAG_IDS: dict[int, str] = {
    0x013B: "Artist",
    0x8298: "Copyright",
    0x8825: "GPSInfo",
    0x9C9D: "XPAuthor",
    0xA430: "CameraOwnerName",
}


def scan_text_for_pii_and_secrets(text: str, *, source_label: str) -> list[dict[str, str]]:
    """Scan UTF-8 text for student PII (A########, non-noreply emails, SSN, phone) and secrets (HC-4)."""
    findings: list[dict[str, str]] = []
    if _CUMBERLAND_A_NUM_RE.search(text):
        findings.append(
            {
                "code": "PII_STUDENT_ID_DETECTED",
                "source": source_label,
                "detail": "Detected Cumberland A-number student ID token (A########).",
            }
        )
    for m_em in _EMAIL_RE.finditer(text):
        addr = m_em.group(0).strip().lower()
        if addr.endswith(_NOREPLY_GITHUB_EMAIL_SUFFIX):
            continue
        findings.append(
            {
                "code": "PII_EMAIL_DETECTED",
                "source": source_label,
                "detail": f"Detected non-noreply email address in {source_label}.",
            }
        )
        break
    if _SSN_RE.search(text):
        findings.append(
            {
                "code": "PII_SSN_DETECTED",
                "source": source_label,
                "detail": "Detected SSN-like digit sequence.",
            }
        )
    if _PHONE_RE.search(text):
        findings.append(
            {
                "code": "PII_PHONE_DETECTED",
                "source": source_label,
                "detail": "Detected phone number sequence.",
            }
        )
    for code, pat in _SECRET_PATTERNS:
        if pat.search(text):
            findings.append(
                {
                    "code": code,
                    "source": source_label,
                    "detail": f"Detected credential/secret pattern ({code}).",
                }
            )
    return findings


def _extract_image_metadata_strings(path: Path) -> tuple[list[str], list[str]]:
    """Extract embedded EXIF/XMP/PNG text strings and sensitive EXIF tags from an image file."""
    raw = path.read_bytes()
    extracted_texts: list[str] = []
    exif_flags: list[str] = []

    # 1. Try Pillow EXIF extraction when available
    try:
        from PIL import Image  # type: ignore[import-not-found]

        with Image.open(path) as img:
            exif_obj = img.getexif()
            if exif_obj:
                for tag_id, val in exif_obj.items():
                    if tag_id in _EXIF_SENSITIVE_TAG_IDS and val:
                        exif_flags.append(f"EXIF_{_EXIF_SENSITIVE_TAG_IDS[tag_id]}")
                    if isinstance(val, bytes):
                        extracted_texts.append(val.decode("utf-8", errors="ignore"))
                    elif val is not None:
                        extracted_texts.append(str(val))
            for info_k, info_v in (getattr(img, "info", {}) or {}).items():
                if info_k in ("exif", "xmp") and isinstance(info_v, bytes):
                    extracted_texts.append(info_v.decode("latin-1", errors="ignore"))
                elif isinstance(info_v, str):
                    extracted_texts.append(info_v)
    except (ImportError, OSError, ValueError, RuntimeError):
        pil_unavailable = True
        _ = pil_unavailable

    # 2. Pure-stdlib JPEG APP1/APP13/COM segment scan & PNG tEXt/iTXt/eXIf chunk scan
    if raw.startswith(b"\xff\xd8"):
        pos = 2
        n_raw = len(raw)
        while pos + 4 <= n_raw:
            if raw[pos] != 0xFF:
                break
            marker = raw[pos + 1]
            if marker in (0xDA, 0xD9):  # SOS / EOI
                break
            if marker == 0x00 or (0xD0 <= marker <= 0xD7):
                pos += 2
                continue
            seg_len = struct.unpack(">H", raw[pos + 2 : pos + 4])[0]
            seg_data = raw[pos + 4 : pos + 2 + seg_len]
            if marker in (0xE1, 0xE2, 0xED, 0xFE):
                seg_text = seg_data.decode("latin-1", errors="ignore")
                extracted_texts.append(seg_text)
                if b"GPS" in seg_data and b"Exif" in seg_data:
                    exif_flags.append("EXIF_GPSInfo")
            pos += 2 + seg_len
    elif raw.startswith(b"\x89PNG\r\n\x1a\n"):
        pos = 8
        n_raw = len(raw)
        while pos + 12 <= n_raw:
            chunk_len = struct.unpack(">I", raw[pos : pos + 4])[0]
            chunk_type = raw[pos + 4 : pos + 8]
            chunk_data = raw[pos + 8 : pos + 8 + chunk_len]
            if chunk_type in (b"tEXt", b"iTXt", b"eXIf"):
                extracted_texts.append(chunk_data.decode("latin-1", errors="ignore"))
            if chunk_type == b"IEND":
                break
            pos += 12 + chunk_len

    return extracted_texts, sorted(set(exif_flags))


def scan_directory_for_pii_and_secrets(stage: Path) -> list[dict[str, str]]:
    """Run pre-seal zero-PII & secret scan across every staged text file and image EXIF/metadata."""
    all_findings: list[dict[str, str]] = []
    for fpath in sorted(stage.rglob("*")):
        if not fpath.is_file():
            continue
        rel = fpath.relative_to(stage).as_posix()
        suffix = fpath.suffix.lower()
        if suffix in _IMAGE_SUFFIXES:
            meta_texts, exif_flags = _extract_image_metadata_strings(fpath)
            for flag in exif_flags:
                all_findings.append(
                    {
                        "code": "PII_IMAGE_EXIF_METADATA_DETECTED",
                        "source": rel,
                        "detail": f"Strip sensitive image EXIF metadata ({flag}) before sealing.",
                    }
                )
            if meta_texts:
                joined = "\n".join(meta_texts)
                all_findings.extend(scan_text_for_pii_and_secrets(joined, source_label=f"{rel}[metadata]"))
            continue

        raw = fpath.read_bytes()
        if b"\x00" in raw[:8192]:
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        all_findings.extend(scan_text_for_pii_and_secrets(text, source_label=rel))
    return all_findings


def parse_team_forks(raw: str | dict[str, str] | None) -> dict[str, str]:
    """Parse optional 4-fork mapping from JSON string, CSV `L=owner/repo,A=owner/repo,...`, or dict."""
    if raw is None:
        return {}
    if isinstance(raw, dict):
        items = raw.items()
    else:
        text = str(raw).strip()
        if not text:
            return {}
        if text.startswith("{"):
            parsed = json.loads(text)
            if not isinstance(parsed, dict):
                raise ValueError("--team-forks JSON must be an object mapping seat -> owner/repo.")
            items = parsed.items()
        else:
            pairs: list[tuple[str, str]] = []
            for part in text.split(","):
                tok = part.strip()
                if not tok:
                    continue
                if "=" not in tok:
                    raise ValueError(f"Invalid --team-forks entry {tok!r}; expected SEAT=owner/repo.")
                k, v = tok.split("=", 1)
                pairs.append((k.strip(), v.strip()))
            items = pairs
    out: dict[str, str] = {}
    for seat, repo in items:
        s_key = str(seat).strip().upper()
        r_val = str(repo).strip()
        if not s_key:
            raise ValueError("Team fork seat identifier cannot be empty.")
        if not REPO_SLUG_RE.match(r_val):
            raise ValueError(f"Invalid GitHub repository slug for seat {s_key}: {r_val!r} (expected owner/repo).")
        out[s_key] = r_val
    return dict(sorted(out.items()))


def parse_pillar_commit_spec(
    pillar_name: str,
    spec: str,
    default_repo: str | None,
    *,
    require_explicit_repo: bool = False,
) -> tuple[str, str]:
    """Parse `repo_owner/repo@40hex_sha` OR plain `40hex_sha` into `(repository, sha40)`."""
    raw = str(spec).strip()
    if "@" in raw:
        repo_part, sha_part = raw.rsplit("@", 1)
        repo_clean = repo_part.strip()
        sha_clean = sha_part.strip().lower()
        if not REPO_SLUG_RE.match(repo_clean):
            raise ValueError(
                f"Invalid repository slug in --pillar-commit for {pillar_name}: {repo_clean!r} (expected owner/repo@sha)."
            )
    else:
        if require_explicit_repo or not default_repo:
            raise ValueError(
                f"PILLAR_COMMIT_REPO_REQUIRED: --pillar-commit for {pillar_name} must use explicit "
                f"`owner/repo@40hex_sha` when --team-forks is supplied (refusing bare SHA {raw!r})."
            )
        repo_clean = str(default_repo).strip()
        sha_clean = raw.lower()
    if not HEX40_RE.match(sha_clean):
        raise ValueError(f"Invalid 40-hex commit SHA for {pillar_name}: {spec!r}")
    return repo_clean, sha_clean


def validate_four_fork_g1_rules(
    *,
    parsed_forks: dict[str, str],
    bundle_repository: str,
    norm_repos: dict[str, str],
    seat_l_exemption: bool = False,
) -> None:
    """Mirror G1 4-fork provenance rules before sealing (POD6-03 & POD6-15)."""
    if not parsed_forks:
        return

    declared_lower: dict[str, str] = {k: v.lower() for k, v in parsed_forks.items()}
    for seat_k, repo_low in declared_lower.items():
        if repo_low in UPSTREAM_BASE_REPOS:
            raise ValueError(
                f"UPSTREAM_FORK_REJECTED: Seat {seat_k} declared upstream template repo {parsed_forks[seat_k]!r}; "
                "4-fork protocol requires each seat's personal public fork (<handle>/CoChem-BASE)."
            )

    declared_fork_set = set(declared_lower.values())
    bundle_repo_low = str(bundle_repository or "").strip().lower()
    if not bundle_repo_low or bundle_repo_low in UPSTREAM_BASE_REPOS or bundle_repo_low not in declared_fork_set:
        raise ValueError(
            f"UNDECLARED_BUNDLE_FORK: Bundle repository {bundle_repository!r} is not one of the team's "
            f"declared personal public forks {sorted(parsed_forks.values())}."
        )

    pillar_repo_lows: dict[str, str] = {}
    for p_name, p_repo in norm_repos.items():
        p_low = p_repo.strip().lower()
        if p_low in UPSTREAM_BASE_REPOS:
            raise ValueError(
                f"UPSTREAM_FORK_REJECTED: Pillar {p_name} points to upstream template repo {p_repo!r} "
                "instead of a declared student fork."
            )
        if p_low not in declared_fork_set:
            raise ValueError(
                f"UNDECLARED_PILLAR_FORK: Pillar {p_name} references undeclared fork {p_repo!r} "
                f"(expected one of {sorted(parsed_forks.values())})."
            )
        pillar_repo_lows[p_name] = p_low

    if not seat_l_exemption and len(declared_fork_set) >= 2 and len(pillar_repo_lows) >= 2:
        min_required = min(len(pillar_repo_lows), len(declared_fork_set))
        distinct_count = len(set(pillar_repo_lows.values()))
        if distinct_count < min_required:
            raise ValueError(
                f"DUPLICATE_PILLAR_FORK_OR_AUTHOR: Rotated pillars reference only {distinct_count} distinct fork(s) "
                f"(expected >= {min_required} across declared team_forks unless --seat-l-exemption is authorized)."
            )

    seat_l_fork = declared_lower.get("L") or declared_lower.get("SEAT_L")
    if not seat_l_exemption and seat_l_fork is not None:
        if seat_l_fork not in set(pillar_repo_lows.values()):
            raise ValueError(
                f"MISSING_SEAT_L_FORK_COMMIT: When 4-fork team_forks is active and seat_l_signoff=True, "
                f"at least one pillar commit must originate from Seat L's declared personal fork ({seat_l_fork!r}) "
                "unless --seat-l-exemption is authorized."
            )


def validate_absent_seat_parity_paths(
    stage: Path,
    *,
    parity_root: Path | None = None,
) -> dict[str, Any]:
    """Accept and validate absent-seat swap paths when Seat_Redistribution_Parity_Log.md is present (POD4-13)."""
    roots_to_scan = [stage]
    if parity_root is not None and parity_root.is_dir():
        roots_to_scan.append(parity_root.resolve())

    parity_log_found = False
    parity_cases: list[dict[str, Any]] = []
    seen_rels: set[str] = set()

    for root in roots_to_scan:
        for fpath in sorted(root.rglob("Seat_Redistribution_Parity_Log.md")):
            if fpath.is_file():
                parity_log_found = True
                break

    if not parity_log_found:
        return {"parity_log_present": False, "parity_cases": []}

    for root in roots_to_scan:
        for fpath in sorted(root.rglob("parity_case.json")):
            if not fpath.is_file():
                continue
            rel = fpath.relative_to(root).as_posix()
            m = PARITY_CASE_REL_RE.match(rel)
            if not m:
                continue
            if rel in seen_rels:
                continue
            seen_rels.add(rel)
            absent_seat, case_week, covering_seat = m.group(1), m.group(2), m.group(3)
            try:
                doc = json.loads(fpath.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ValueError(f"INVALID_PARITY_CASE_JSON: Failed to parse {rel}: {exc}") from exc
            if not isinstance(doc, dict):
                raise ValueError(f"INVALID_PARITY_CASE_JSON: {rel} must contain a JSON object.")
            for req_k in ("absent_seat", "covering_seat", "week_id"):
                if not doc.get(req_k):
                    raise ValueError(f"INVALID_PARITY_CASE_JSON: {rel} missing required key {req_k!r}.")
            parity_cases.append(
                {
                    "path": rel,
                    "absent_seat": str(doc["absent_seat"]),
                    "covering_seat": str(doc["covering_seat"]),
                    "week_id": str(doc["week_id"]).upper(),
                    "path_absent_seat": absent_seat,
                    "path_covering_seat": covering_seat,
                    "path_week_id": case_week,
                    "sha256": hashlib.sha256(fpath.read_bytes()).hexdigest(),
                }
            )

    return {"parity_log_present": True, "parity_cases": parity_cases}


def is_untouched_starter_ai_usage_log(ai_log_bytes: bytes) -> bool:
    """Return True if bundled AI_Usage_Log.md matches the untouched repo starter template (`UX-08`)."""
    repo_template = REPO_ROOT / "AI_Usage_Log.md"
    if repo_template.is_file():
        norm_in = ai_log_bytes.replace(b"\r\n", b"\n")
        norm_tpl = repo_template.read_bytes().replace(b"\r\n", b"\n")
        if hashlib.sha256(norm_in).hexdigest() == hashlib.sha256(norm_tpl).hexdigest():
            return True
    text = ai_log_bytes.decode("utf-8", errors="replace")
    return any(marker in text for marker in STARTER_AI_LOG_MARKERS)


def _match_vdw_guardrail(
    card: dict[str, object],
    *,
    actual_counts: dict[str, int],
    charge: int,
    multiplicity: int,
    explicit_partner_id: str | None = None,
) -> dict[str, object]:
    """Match an NCI dimer across ALL `vdw_1to1_complex_guardrails` entries (fail closed on 0 or >1)."""
    guardrails = card.get("vdw_1to1_complex_guardrails")
    if not isinstance(guardrails, list) or not guardrails:
        raise ValueError("TargetCard is missing vdw_1to1_complex_guardrails entries.")

    if explicit_partner_id and explicit_partner_id.strip().lower() != "auto":
        req = explicit_partner_id.strip().lower()
        by_id = [g for g in guardrails if str(g.get("partner_id", "")).strip().lower() == req]
        if len(by_id) != 1:
            valid_ids = [str(g.get("partner_id")) for g in guardrails]
            raise ValueError(
                f"UNKNOWN_VDW_PARTNER_ID: partner_id={explicit_partner_id!r} not found in TargetCard "
                f"vdw_1to1_complex_guardrails (expected one of {valid_ids})."
            )
        chosen = by_id[0]
        exp_counts = chosen["complex_element_counts"]
        exp_q, exp_m = int(chosen["charge"]), int(chosen["multiplicity"])
        if actual_counts != exp_counts or charge != exp_q or multiplicity != exp_m:
            raise ValueError(
                f"TARGET_CARD_MISMATCH for partner_id={chosen['partner_id']}: bundle has {actual_counts} "
                f"(Q={charge}, M={multiplicity}), expected {exp_counts} (Q={exp_q}, M={exp_m})."
            )
        return chosen

    matches = [
        g
        for g in guardrails
        if g.get("complex_element_counts") == actual_counts
        and int(g.get("charge", 0)) == charge
        and int(g.get("multiplicity", 1)) == multiplicity
    ]
    if len(matches) == 0:
        expected_desc = [
            f"{g.get('partner_id')}: {g.get('complex_element_counts')} (Q={g.get('charge')}, M={g.get('multiplicity')})"
            for g in guardrails
        ]
        raise ValueError(
            f"TARGET_CARD_MISMATCH (nci_dimer): bundle stoichiometry {actual_counts} (Q={charge}, M={multiplicity}) "
            f"matched 0 vdw_1to1_complex_guardrails entries; expected one of {expected_desc}."
        )
    if len(matches) > 1:
        ambig_ids = [str(g.get("partner_id")) for g in matches]
        raise ValueError(
            f"AMBIGUOUS_VDW_PARTNER_ID: bundle stoichiometry {actual_counts} (Q={charge}, M={multiplicity}) "
            f"matched {len(matches)} TargetCard entries ({ambig_ids}); pass --partner-id explicitly to disambiguate."
        )
    return matches[0]


def signoff_weekly_bundle(
    *,
    team_id: str,
    week_id: str,
    target_card_path: Path,
    bundle_zip_path: Path,
    pillar_commits: dict[str, str],
    out_dir: Path,
    ai_usage_log_path: Path | None = None,
    seat_l_exemption: bool = False,
    partner_id: str | None = None,
    team_forks: dict[str, str] | str | None = None,
    strict_ai_log: bool = False,
    allow_root_ai_log: bool = False,
    parity_root: Path | None = None,
) -> tuple[Path, Path, str]:
    week_norm = week_id.upper()
    if not WEEK_RE.match(week_norm):
        raise ValueError(f"Invalid week_id {week_id!r}; expected W01..W15.")
    if not pillar_commits:
        raise ValueError("At least one --pillar-commit PILLAR-X=[owner/repo@]40hex_sha is required.")

    parsed_forks = parse_team_forks(team_forks)

    card = json.loads(target_card_path.read_text(encoding="utf-8"))
    if card.get("team_id") != team_id.upper():
        raise ValueError(f"TargetCard team_id {card.get('team_id')} != requested {team_id.upper()}")

    # Fail-closed integrity check on the incoming bundle BEFORE extracting or resealing
    incoming_sidecar = Path(f"{bundle_zip_path}.sha256")
    handoff.verify(
        bundle_zip_path,
        sidecar_path=incoming_sidecar if incoming_sidecar.is_file() else None,
    )

    with tempfile.TemporaryDirectory() as td:
        stage = Path(td) / "stage"
        stage.mkdir()
        with zipfile.ZipFile(bundle_zip_path, "r") as zf:
            zf.extractall(stage)

        h_file = stage / "handoff.json"
        if not h_file.is_file():
            raise FileNotFoundError("Input bundle is missing handoff.json")
        manifest = json.loads(h_file.read_text(encoding="utf-8"))

        default_repo = str(manifest.get("repository") or "ansacs/CoChem-BASE")
        norm_commits: dict[str, str] = {}
        norm_repos: dict[str, str] = {}
        pillar_records: dict[str, dict[str, str]] = {}
        for p_name, p_spec in pillar_commits.items():
            if p_name not in VALID_PILLARS:
                raise ValueError(f"Unknown pillar {p_name!r}; expected one of {sorted(VALID_PILLARS)}.")
            p_repo, sha_low = parse_pillar_commit_spec(
                p_name,
                p_spec,
                default_repo,
                require_explicit_repo=bool(parsed_forks),
            )
            norm_commits[p_name] = sha_low
            norm_repos[p_name] = p_repo
            pillar_records[p_name] = {"repository": p_repo, "commit": sha_low}

        if len(norm_commits) >= 2 and not seat_l_exemption:
            if len(set(norm_commits.values())) < len(norm_commits):
                raise ValueError(
                    "DUPLICATE_PILLAR_COMMIT_SHA: Distinct 40-hex GitHub commit SHAs are required across "
                    "rotated pillars unless --seat-l-exemption is explicitly authorized."
                )

        # POD6-03 & POD6-15: Mirror G1 4-fork provenance checks before sealing
        validate_four_fork_g1_rules(
            parsed_forks=parsed_forks,
            bundle_repository=str(manifest.get("repository") or ""),
            norm_repos=norm_repos,
            seat_l_exemption=seat_l_exemption,
        )

        # POD6-12: Never silently copy repo-root AI_Usage_Log.md into bundle
        warnings_list: list[str] = []
        ai_dest = stage / "AI_Usage_Log.md"
        ai_injected_from_root = False
        if not ai_dest.is_file():
            if ai_usage_log_path is not None:
                if not ai_usage_log_path.is_file():
                    raise FileNotFoundError(f"Explicit --ai-usage-log not found: {ai_usage_log_path}")
                ai_dest.write_bytes(ai_usage_log_path.read_bytes())
            elif allow_root_ai_log:
                root_ai = REPO_ROOT / "AI_Usage_Log.md"
                if not root_ai.is_file():
                    raise FileNotFoundError("AI_Usage_Log.md missing from bundle and repo root.")
                ai_dest.write_bytes(root_ai.read_bytes())
                ai_injected_from_root = True
                inj_warn = (
                    "AI_USAGE_LOG_INJECTED_FROM_REPO_ROOT: AI_Usage_Log.md was absent from bundle inputs "
                    "and copied from repo root via --allow-root-ai-log; flagged for Layer-5 review."
                )
                print(f"WARNING: {inj_warn}", file=sys.stderr)
                warnings_list.append(inj_warn)
            else:
                raise ValueError(
                    "MISSING_AI_USAGE_LOG: AI_Usage_Log.md is missing from the bundle. Include the teammate's "
                    "AI_Usage_Log.md in the bundle or pass --ai-usage-log <path> (or --allow-root-ai-log for "
                    "explicitly flagged repo-root fallback)."
                )

        ai_untouched = is_untouched_starter_ai_usage_log(ai_dest.read_bytes())
        if ai_untouched:
            warn_msg = (
                "AI_USAGE_LOG_UNTOUCHED_STARTER_TEMPLATE: Bundled AI_Usage_Log.md still matches the "
                "untouched starter template; fill in your team details and milestone disclosures before final submission."
            )
            if strict_ai_log:
                raise ValueError(warn_msg)
            print(f"WARNING: {warn_msg}", file=sys.stderr)
            warnings_list.append(warn_msg)

        # POD4-13: Accept & validate absent-seat swap paths when Seat_Redistribution_Parity_Log.md is present
        parity_info = validate_absent_seat_parity_paths(stage, parity_root=parity_root)

        # POD6-06: Pre-seal zero-PII & secret scan across every staged text file and image EXIF/metadata
        pii_secret_hits = scan_directory_for_pii_and_secrets(stage)
        if pii_secret_hits:
            summary_hits = "; ".join(f"{h['code']}@{h['source']}" for h in pii_secret_hits[:5])
            raise ValueError(
                f"PRE_SEAL_PII_OR_SECRET_BLOCKED: Refusing to seal bundle due to {len(pii_secret_hits)} "
                f"HC-4 PII/secret violation(s): {summary_hits}"
            )

        # Local TargetCard guardrail check before Seat L promotes staging -> checked/
        wf_type = str(manifest.get("workflow_type", "conformer"))
        prim_xyz = stage / str(manifest.get("primary_xyz", "refined.xyz"))
        fr = handoff.frames(
            prim_xyz.read_text(encoding="utf-8"),
            charge=int(manifest["charge"]),
            multiplicity=int(manifest["multiplicity"]),
        )[0]
        actual_counts = dict(sorted(Counter(fr["symbols"]).items()))
        matched_partner_id: str | None = None

        if wf_type == "rxn_profile":
            exp_guard = card["wk10_track_b_nas_guardrails"]
            exp_counts = exp_guard["conserved_element_counts"]
            exp_q, exp_m = int(exp_guard["charge"]), int(exp_guard["multiplicity"])
            if actual_counts != exp_counts or int(manifest["charge"]) != exp_q or int(manifest["multiplicity"]) != exp_m:
                raise ValueError(
                    f"TARGET_CARD_MISMATCH for {team_id.upper()} ({wf_type}): bundle has {actual_counts} "
                    f"(Q={manifest['charge']}, M={manifest['multiplicity']}), expected {exp_counts} (Q={exp_q}, M={exp_m})."
                )
        elif wf_type == "nci_dimer":
            eff_partner = partner_id or (manifest.get("metadata") or {}).get("partner_id")
            match_g = _match_vdw_guardrail(
                card,
                actual_counts=actual_counts,
                charge=int(manifest["charge"]),
                multiplicity=int(manifest["multiplicity"]),
                explicit_partner_id=str(eff_partner) if eff_partner else None,
            )
            matched_partner_id = str(match_g["partner_id"])
        else:
            mono_g = card["monomer_guardrails"]
            exp_counts = mono_g["element_counts"]
            exp_q, exp_m = int(mono_g["charge"]), int(mono_g["multiplicity"])
            if actual_counts != exp_counts or int(manifest["charge"]) != exp_q or int(manifest["multiplicity"]) != exp_m:
                raise ValueError(
                    f"TARGET_CARD_MISMATCH for {team_id.upper()} ({wf_type}): bundle has {actual_counts} "
                    f"(Q={manifest['charge']}, M={manifest['multiplicity']}), expected {exp_counts} (Q={exp_q}, M={exp_m})."
                )

        meta = dict(manifest.get("metadata") or {})
        meta["home_institution"] = "Cumberland University"
        meta["team_id"] = team_id.upper()
        meta["week_id"] = week_norm
        meta["target_card_sha256"] = hashlib.sha256(target_card_path.read_bytes()).hexdigest()
        meta["seat_l_signoff"] = True
        if seat_l_exemption:
            meta["seat_l_exemption"] = True
        if matched_partner_id is not None:
            meta["partner_id"] = matched_partner_id
        meta["pillar_owner_commits"] = {k: v for k, v in sorted(norm_commits.items())}
        meta["pillar_owner_repositories"] = {k: v for k, v in sorted(norm_repos.items())}
        meta["pillar_owner_records"] = {k: v for k, v in sorted(pillar_records.items())}
        # POD6-01: Omit team_forks completely when not supplied / empty so single-fork compat passes G1 cleanly
        if parsed_forks:
            meta["team_forks"] = parsed_forks
        else:
            meta.pop("team_forks", None)
        meta["ai_usage_log_starter_template_untouched"] = bool(ai_untouched)
        meta["ai_usage_log_injected_from_repo_root"] = bool(ai_injected_from_root)
        meta["pre_seal_pii_secret_scan_passed"] = True
        if parity_info["parity_log_present"]:
            meta["seat_redistribution_parity_log_present"] = True
            meta["absent_seat_parity_cases"] = parity_info["parity_cases"]
        if warnings_list:
            meta["preflight_warnings"] = warnings_list
        manifest["metadata"] = meta

        # Update sibling handoff_manifest.json inside bundle if present (UX-66/UX-74/POD6-01/POD6-12)
        hm_file = stage / "handoff_manifest.json"
        if hm_file.is_file():
            hm_doc = json.loads(hm_file.read_text(encoding="utf-8"))
            hm_meta = dict(hm_doc.get("metadata") or {})
            if matched_partner_id is not None:
                hm_meta["partner_id"] = matched_partner_id
            if parsed_forks:
                hm_meta["team_forks"] = parsed_forks
            else:
                hm_meta.pop("team_forks", None)
            hm_meta["pillar_owner_records"] = meta["pillar_owner_records"]
            hm_meta["ai_usage_log_injected_from_repo_root"] = bool(ai_injected_from_root)
            if parity_info["parity_log_present"]:
                hm_meta["absent_seat_parity_cases"] = parity_info["parity_cases"]
            hm_doc["metadata"] = hm_meta
            hm_file.write_text(json.dumps(hm_doc, indent=2) + "\n", encoding="utf-8", newline="\n")

        # Write 2a 4-Fork COMMIT_SHAS_REGISTRY.json into bundle (pure LF); omit team_forks if empty (POD6-01)
        registry_doc: dict[str, Any] = {
            "schema": "cochem.commit-shas-registry/2",
            "team_id": team_id.upper(),
            "week_id": week_norm,
            "default_repository": default_repo,
            "fork_protocol": "4_fork_2a" if parsed_forks or len(set(norm_repos.values())) > 1 else "single_fork_compat",
            "pillars": {k: v for k, v in sorted(pillar_records.items())},
        }
        if parsed_forks:
            registry_doc["team_forks"] = parsed_forks
        (stage / "COMMIT_SHAS_REGISTRY.json").write_text(
            json.dumps(registry_doc, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )

        manifest.pop("files_sha256", None)
        h_file.unlink()

        out_dir.mkdir(parents=True, exist_ok=True)
        tmp_out = Path(td) / "sealed"
        z_tmp, s_tmp, sha_full, _ = handoff.seal(stage, tmp_out, manifest)
        final_name = f"{team_id.upper()}_{week_norm}_{sha_full[:8]}.zip"
        final_zip = out_dir / final_name
        final_sha = out_dir / f"{final_name}.sha256"
        shutil.copyfile(z_tmp, final_zip)
        final_sha.write_text(f"{sha_full}  {final_name}\n", encoding="utf-8", newline="\n")
        handoff.verify(final_zip, sidecar_path=final_sha)
        return final_zip, final_sha, sha_full


def main() -> int:
    ap = argparse.ArgumentParser(
        description=(
            "Seat-L Preflight Sign-Off & TargetCard Gatekeeper: "
            "Biweekly Saturday 23:59 CT staging->checked promotion "
            "(Seat PRs due Fri 23:59 CT -> Sun 06:00 CT sweep)."
        )
    )
    ap.add_argument("--team-id", required=True, help="e.g. TEAM_01..TEAM_06")
    ap.add_argument("--week-id", required=True, help="W01..W15")
    ap.add_argument("--target-card", type=Path, required=True)
    ap.add_argument("--bundle-zip", type=Path, required=True)
    ap.add_argument(
        "--pillar-commit",
        action="append",
        default=[],
        help="PILLAR-X=[owner/repo@]<40hex_sha> (repeatable; owner/repo@sha required when --team-forks is set)",
    )
    ap.add_argument(
        "--team-forks",
        default=None,
        help="Optional 4-fork mapping as JSON or CSV (e.g. L=handleL/CoChem-BASE,A=handleA/CoChem-BASE,...)",
    )
    ap.add_argument(
        "--partner-id",
        default=None,
        help="Optional explicit NCI dimer partner_id (e.g. H2O, CO2, D2O) to disambiguate identical stoichiometries.",
    )
    ap.add_argument("--ai-usage-log", type=Path, default=None)
    ap.add_argument(
        "--allow-root-ai-log",
        action="store_true",
        help="Explicitly allow copying repo-root AI_Usage_Log.md when absent from bundle (sets ai_usage_log_injected_from_repo_root=true).",
    )
    ap.add_argument(
        "--strict-ai-log",
        action="store_true",
        help="Fail closed if bundled AI_Usage_Log.md matches the untouched starter template (UX-08).",
    )
    ap.add_argument(
        "--parity-root",
        type=Path,
        default=None,
        help="Optional repository/staging root containing Seat_Redistribution_Parity_Log.md and results/seat_<absent>/parity/<week>_for_seat_<covering>/parity_case.json.",
    )
    ap.add_argument("--seat-l-exemption", action="store_true", help="Explicitly authorize identical pillar SHAs (e.g. approved makeup/solo exemption).")
    ap.add_argument("--output-dir", type=Path, required=True)
    args = ap.parse_args()

    commits: dict[str, str] = {}
    for item in args.pillar_commit:
        if "=" not in item:
            raise ValueError(f"Expected PILLAR-ID=[owner/repo@]40hex_sha, got {item!r}")
        k, v = item.split("=", 1)
        commits[k.strip()] = v.strip()

    z_out, s_out, digest = signoff_weekly_bundle(
        team_id=args.team_id,
        week_id=args.week_id,
        target_card_path=args.target_card,
        bundle_zip_path=args.bundle_zip,
        pillar_commits=commits,
        out_dir=args.output_dir,
        ai_usage_log_path=args.ai_usage_log,
        seat_l_exemption=bool(args.seat_l_exemption),
        partner_id=args.partner_id,
        team_forks=args.team_forks,
        strict_ai_log=bool(args.strict_ai_log),
        allow_root_ai_log=bool(args.allow_root_ai_log),
        parity_root=args.parity_root,
    )
    print(json.dumps({"signed_zip": str(z_out), "sidecar": str(s_out), "sha256": digest}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
