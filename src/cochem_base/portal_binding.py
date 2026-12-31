"""Zero-PII student repository binding contract for CoChem-BASE.

Defines the ``cochem.project-binding/1`` schema, strict URI parser for
``cochem://bind/v1/<TERM>/<COURSE>/<TEAM_ID>/<SEAT_CODE>/<PROJECT_CODE>/<HMAC8>``,
deterministic HMAC-SHA256 verification, Git ``origin`` owner checks, team target
card resolution, and fail-closed PII/secret guards.

Only Python standard library modules are imported so this contract can run in
minimal student Codespaces, local laptops, and CI verification environments.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, NamedTuple
from urllib.parse import urlsplit

SCHEMA_PROJECT_BINDING_V1 = "cochem.project-binding/1"
SCHEMA_TEAM_DOSSIER_MANIFEST_V1 = "cochem.team-dossier-manifest/1"
BINDING_URI_PREFIX = "cochem://bind/v1/"
PORTAL_FRAGMENT_KEY = "cureBind"
BINDING_RELATIVE_PATH = Path(".cochem") / "project_binding.json"
DOSSIERS_DIR_NAME = "dossiers"
UPSTREAM_OWNERS: frozenset[str] = frozenset({"profjjk-cochem"})
CANONICAL_PUBLIC_FORK_REPO_NAME = "CoChem-BASE"
VALID_REPO_VISIBILITIES: frozenset[str] = frozenset({"private", "public"})

TERM_RE = re.compile(r"^\d{4}(?:SP|SU|FA)$")
COURSE_RE = re.compile(r"^[A-Z]{2,8}\d{3}[A-Z]{0,4}$")
SLOT_ID_RE = re.compile(
    r"^(?:"
    r"S01(?:_H2[_-]OCS|_LaneA)?|"
    r"S02(?:_HCOOH[_-]OCS|_LaneB)?|"
    r"VDW01(?:_HCOOH[_-]HSH)?|SR3|"
    r"VDW02(?:_HCOOH[_-]NNO)?|SR4|"
    r"VDW03(?:_H2[_-]SO2)?|CS-?09"
    r")$"
)
TEAM_ID_RE = re.compile(
    r"^(?:"
    r"TEAM_(?:0[1-9]|[1-9]\d)|"
    r"S01(?:_H2[_-]OCS|_LaneA)?|"
    r"S02(?:_HCOOH[_-]OCS|_LaneB)?|"
    r"VDW01(?:_HCOOH[_-]HSH)?|SR3|"
    r"VDW02(?:_HCOOH[_-]NNO)?|SR4|"
    r"VDW03(?:_H2[_-]SO2)?|CS-?09"
    r")$"
)
SEAT_CODE_RE = re.compile(r"^(?:SEAT_(?:L|A|B|C|A3|B3|L2|A2|SOLO|PI)|SOLO|PI)$")
PROJECT_CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{1,31}$")
HMAC8_RE = re.compile(r"^[0-9a-f]{8}$")
GITHUB_USERNAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
GITHUB_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
CONSENSUS_URL_RE = re.compile(r"https://consensus\.app/search/[A-Za-z0-9._~/%-]+")
_BASE64URL_RE = re.compile(r"^[A-Za-z0-9_-]+={0,2}$")
_FORBIDDEN_PORTAL_HOSTS: frozenset[str] = frozenset({"drive.google.com", "docs.google.com"})

_HTTPS_ORIGIN_RE = re.compile(
    r"^https://github\.com/(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+?)(?:\.git)?/?$",
    re.IGNORECASE,
)
_SSH_SCP_ORIGIN_RE = re.compile(
    r"^git@github\.com:(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+?)(?:\.git)?/?$",
    re.IGNORECASE,
)
_SSH_URL_ORIGIN_RE = re.compile(
    r"^ssh://git@github\.com/(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+?)(?:\.git)?/?$",
    re.IGNORECASE,
)

CANONICAL_SEAT_MAP: dict[str, str] = {
    "SEAT_L": "SEAT_L",
    "SEAT_A": "SEAT_A",
    "SEAT_B": "SEAT_B",
    "SEAT_C": "SEAT_C",
    "SEAT_A3": "SEAT_A3",
    "SEAT_B3": "SEAT_B3",
    "SEAT_L2": "SEAT_L",
    "SEAT_A2": "SEAT_A",
    "SOLO": "SOLO",
    "PI": "PI",
    "SEAT_SOLO": "SOLO",
    "SEAT_PI": "PI",
}

_SOLO_SLOT_CARD_CANDIDATES: dict[str, tuple[str, ...]] = {
    "S01": ("S01_TargetCard.json", "S01_H2_OCS_TargetCard.json", "S01_LaneA_TargetCard.json"),
    "S01_H2_OCS": ("S01_H2_OCS_TargetCard.json", "S01_TargetCard.json", "S01_LaneA_TargetCard.json"),
    "S01_H2-OCS": ("S01_H2_OCS_TargetCard.json", "S01_TargetCard.json", "S01_LaneA_TargetCard.json"),
    "S01_LaneA": ("S01_LaneA_TargetCard.json", "S01_H2_OCS_TargetCard.json", "S01_TargetCard.json"),
    "S02": ("S02_TargetCard.json", "S02_HCOOH_OCS_TargetCard.json", "S02_LaneB_TargetCard.json"),
    "S02_HCOOH_OCS": ("S02_HCOOH_OCS_TargetCard.json", "S02_TargetCard.json", "S02_LaneB_TargetCard.json"),
    "S02_HCOOH-OCS": ("S02_HCOOH_OCS_TargetCard.json", "S02_TargetCard.json", "S02_LaneB_TargetCard.json"),
    "S02_LaneB": ("S02_LaneB_TargetCard.json", "S02_HCOOH_OCS_TargetCard.json", "S02_TargetCard.json"),
    "VDW01": ("VDW01_HCOOH_HSH_TargetCard.json", "VDW01_TargetCard.json"),
    "VDW01_HCOOH_HSH": ("VDW01_HCOOH_HSH_TargetCard.json", "VDW01_TargetCard.json"),
    "VDW01_HCOOH-HSH": ("VDW01_HCOOH_HSH_TargetCard.json", "VDW01_TargetCard.json"),
    "SR3": ("VDW01_HCOOH_HSH_TargetCard.json", "VDW01_TargetCard.json"),
    "VDW02": ("VDW02_HCOOH_NNO_TargetCard.json", "VDW02_TargetCard.json"),
    "VDW02_HCOOH_NNO": ("VDW02_HCOOH_NNO_TargetCard.json", "VDW02_TargetCard.json"),
    "VDW02_HCOOH-NNO": ("VDW02_HCOOH_NNO_TargetCard.json", "VDW02_TargetCard.json"),
    "SR4": ("VDW02_HCOOH_NNO_TargetCard.json", "VDW02_TargetCard.json"),
    "VDW03": ("VDW03_H2_SO2_TargetCard.json", "VDW03_TargetCard.json"),
    "VDW03_H2_SO2": ("VDW03_H2_SO2_TargetCard.json", "VDW03_TargetCard.json"),
    "VDW03_H2-SO2": ("VDW03_H2_SO2_TargetCard.json", "VDW03_TargetCard.json"),
    "CS09": ("VDW03_H2_SO2_TargetCard.json", "VDW03_TargetCard.json"),
    "CS-09": ("VDW03_H2_SO2_TargetCard.json", "VDW03_TargetCard.json"),
}

_SOLO_SLOT_ALIAS_GROUPS: dict[str, frozenset[str]] = {
    "S01": frozenset({"S01", "S01_H2_OCS", "S01_H2-OCS", "S01_LaneA"}),
    "S01_H2_OCS": frozenset({"S01", "S01_H2_OCS", "S01_H2-OCS", "S01_LaneA"}),
    "S01_H2-OCS": frozenset({"S01", "S01_H2_OCS", "S01_H2-OCS", "S01_LaneA"}),
    "S01_LaneA": frozenset({"S01", "S01_H2_OCS", "S01_H2-OCS", "S01_LaneA"}),
    "S02": frozenset({"S02", "S02_HCOOH_OCS", "S02_HCOOH-OCS", "S02_LaneB"}),
    "S02_HCOOH_OCS": frozenset({"S02", "S02_HCOOH_OCS", "S02_HCOOH-OCS", "S02_LaneB"}),
    "S02_HCOOH-OCS": frozenset({"S02", "S02_HCOOH_OCS", "S02_HCOOH-OCS", "S02_LaneB"}),
    "S02_LaneB": frozenset({"S02", "S02_HCOOH_OCS", "S02_HCOOH-OCS", "S02_LaneB"}),
    "VDW01": frozenset({"VDW01", "VDW01_HCOOH_HSH", "VDW01_HCOOH-HSH", "SR3", "S01_LaneA"}),
    "VDW01_HCOOH_HSH": frozenset({"VDW01", "VDW01_HCOOH_HSH", "VDW01_HCOOH-HSH", "SR3", "S01_LaneA"}),
    "VDW01_HCOOH-HSH": frozenset({"VDW01", "VDW01_HCOOH_HSH", "VDW01_HCOOH-HSH", "SR3", "S01_LaneA"}),
    "SR3": frozenset({"VDW01", "VDW01_HCOOH_HSH", "VDW01_HCOOH-HSH", "SR3", "S01_LaneA"}),
    "VDW02": frozenset({"VDW02", "VDW02_HCOOH_NNO", "VDW02_HCOOH-NNO", "SR4"}),
    "VDW02_HCOOH_NNO": frozenset({"VDW02", "VDW02_HCOOH_NNO", "VDW02_HCOOH-NNO", "SR4"}),
    "VDW02_HCOOH-NNO": frozenset({"VDW02", "VDW02_HCOOH_NNO", "VDW02_HCOOH-NNO", "SR4"}),
    "SR4": frozenset({"VDW02", "VDW02_HCOOH_NNO", "VDW02_HCOOH-NNO", "SR4"}),
    "VDW03": frozenset({"VDW03", "VDW03_H2_SO2", "VDW03_H2-SO2", "CS09", "CS-09"}),
    "VDW03_H2_SO2": frozenset({"VDW03", "VDW03_H2_SO2", "VDW03_H2-SO2", "CS09", "CS-09"}),
    "VDW03_H2-SO2": frozenset({"VDW03", "VDW03_H2_SO2", "VDW03_H2-SO2", "CS09", "CS-09"}),
    "CS09": frozenset({"VDW03", "VDW03_H2_SO2", "VDW03_H2-SO2", "CS09", "CS-09"}),
    "CS-09": frozenset({"VDW03", "VDW03_H2_SO2", "VDW03_H2-SO2", "CS09", "CS-09"}),
}

_REQUIRED_BINDING_KEYS: frozenset[str] = frozenset({
    "schema",
    "binding_uri",
    "term",
    "course",
    "team_id",
    "seat_code",
    "canonical_seat_code",
    "project_code",
    "hmac8",
    "github_username",
    "repo_owner",
    "repo_name",
    "fork_url",
    "target_card_path",
    "target_name",
    "target_formula",
    "upstream_allowed",
})

_OPTIONAL_BINDING_KEYS: frozenset[str] = frozenset({
    "repo_visibility",
    "is_template_clone",
    "dossier_path",
    "slot_id",
    "public_cross_fork_prs_allowed",
    "github_secrets_required",
})

ALLOWED_BINDING_KEYS: frozenset[str] = _REQUIRED_BINDING_KEYS | _OPTIONAL_BINDING_KEYS

_FORBIDDEN_KEY_NAMES: frozenset[str] = frozenset({
    "email",
    "e_mail",
    "student_email",
    "a_number",
    "anumber",
    "banner_id",
    "student_id",
    "canvas_id",
    "d2l_id",
    "student_name",
    "full_name",
    "first_name",
    "last_name",
    "legal_name",
    "ssn",
    "token",
    "access_token",
    "refresh_token",
    "id_token",
    "github_token",
    "github_pat",
    "pat",
    "secret",
    "hmac_secret",
    "signing_secret",
    "password",
    "passwd",
    "api_key",
    "apikey",
    "authorization",
    "bearer",
    "private_key",
    "cookie",
    "credential",
    "credentials",
    "session",
    "session_id",
})

_FORBIDDEN_VALUE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("email_address", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("a_number", re.compile(r"(?<![A-Za-z0-9])[Aa]\d{8}(?![A-Za-z0-9])")),
    ("ssn", re.compile(r"(?<![A-Za-z0-9])\d{3}-\d{2}-\d{4}(?![A-Za-z0-9])")),
    ("github_token", re.compile(r"(?<![A-Za-z0-9])(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}(?![A-Za-z0-9])")),
    ("github_pat", re.compile(r"(?<![A-Za-z0-9])github_pat_[A-Za-z0-9_]{20,}(?![A-Za-z0-9])")),
    ("api_sk_token", re.compile(r"(?<![A-Za-z0-9])sk-(?:proj-)?[A-Za-z0-9_-]{20,}(?![A-Za-z0-9])")),
    ("aws_access_key", re.compile(r"(?<![A-Za-z0-9])AKIA[0-9A-Z]{16}(?![A-Za-z0-9])")),
    ("google_api_key", re.compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{20,}(?![A-Za-z0-9])")),
    ("slack_token", re.compile(r"(?<![A-Za-z0-9])xox[baprs]-[A-Za-z0-9-]{10,}(?![A-Za-z0-9])")),
    ("private_key_pem", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("bearer_token", re.compile(r"(?i)(?<![A-Za-z0-9])bearer\s+[A-Za-z0-9._-]{16,}(?![A-Za-z0-9])")),
    ("drive_or_docs_url", re.compile(r"(?i)(?:https?://)?(?:[A-Za-z0-9-]+\.)*(?:drive|docs)\.google\.com\b")),
    ("query_secret_param", re.compile(r"(?i)[?&](?:token|session|access_token|id_token|refresh_token|api_key|secret|auth)=")),
)


class PortalBindingError(ValueError):
    """Raised when a binding URI, repository origin, target card, or binding file is invalid."""


class GitOrigin(NamedTuple):
    """Parsed GitHub ``origin`` remote owner and repository name."""

    owner: str
    repo: str


@dataclass(frozen=True)
class CourseRepoPolicy:
    """Course-scoped GitHub repository visibility and topology policy (Ruling 1a)."""

    course: str
    mode: str
    default_visibility: str
    default_is_template_clone: bool
    require_public_fork: bool
    required_repo_name: str | None
    requires_mirror_app: bool

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable summary of this course policy."""
        return {
            "course": self.course,
            "mode": self.mode,
            "default_visibility": self.default_visibility,
            "default_is_template_clone": self.default_is_template_clone,
            "require_public_fork": self.require_public_fork,
            "required_repo_name": self.required_repo_name,
            "requires_mirror_app": self.requires_mirror_app,
        }


def course_repo_policy(course: str) -> CourseRepoPolicy:
    """Return the Ruling 1a repository visibility and topology policy for ``course``.

    - ``CHEM312`` / ``CHEM312L`` (any ``course`` containing ``CHEM312``):
      Personal Public Fork (``repo_visibility="public"``,
      ``is_template_clone=False``, repository named ``CoChem-BASE``, zero
      ``cochem-cure-mirror`` GitHub App required) for unlimited ``$0`` public
      GitHub Actions minutes.
    - ``CHEM490`` and other explicit private research courses:
      Private Template + ``cochem-cure-mirror`` App
      (``repo_visibility="private"``, ``is_template_clone=True``, arbitrary
      personal repository names allowed).
    """
    if not isinstance(course, str) or not COURSE_RE.fullmatch(course):
        raise PortalBindingError(
            f"Invalid course code {course!r}. Expected format like CHEM312L, CHEM312, or CHEM490."
        )
    if "CHEM312" in course.upper():
        return CourseRepoPolicy(
            course=course,
            mode="public_fork",
            default_visibility="public",
            default_is_template_clone=False,
            require_public_fork=True,
            required_repo_name=CANONICAL_PUBLIC_FORK_REPO_NAME,
            requires_mirror_app=False,
        )
    return CourseRepoPolicy(
        course=course,
        mode="private_template",
        default_visibility="private",
        default_is_template_clone=True,
        require_public_fork=False,
        required_repo_name=None,
        requires_mirror_app=True,
    )


def validate_course_repo_policy(
    course: str,
    *,
    repo_visibility: str,
    is_template_clone: bool,
    repo_name: str,
    team_id: str | None = None,
) -> CourseRepoPolicy:
    """Validate repository visibility, topology, and name against Ruling 1a & CHEM 490CDR solo policy."""
    policy = course_repo_policy(course)
    if not isinstance(repo_visibility, str) or repo_visibility not in VALID_REPO_VISIBILITIES:
        raise PortalBindingError(
            f"Invalid repo_visibility {repo_visibility!r}. Expected one of: "
            + ", ".join(sorted(VALID_REPO_VISIBILITIES))
        )
    if not isinstance(is_template_clone, bool):
        raise PortalBindingError("is_template_clone must be a boolean.")
    if policy.require_public_fork:
        if repo_visibility != "public":
            raise PortalBindingError(
                f"Course {course} requires a Personal Public Fork of {CANONICAL_PUBLIC_FORK_REPO_NAME} "
                "(repo_visibility='public', is_template_clone=False, zero cochem-cure-mirror App required) "
                "for unlimited $0 public GitHub Actions minutes. Private repositories are reserved for "
                "CHEM490; fork CoChem-BASE publicly to your personal GitHub account and re-run bind."
            )
        if is_template_clone:
            raise PortalBindingError(
                f"Course {course} requires a Personal Public Fork of {CANONICAL_PUBLIC_FORK_REPO_NAME} "
                "(is_template_clone=False), not a private template clone (reserved for CHEM490). "
                "Fork CoChem-BASE publicly to your personal GitHub account (no cochem-cure-mirror App "
                "needed) for unlimited $0 public GitHub Actions minutes."
            )
        if (
            policy.required_repo_name is not None
            and repo_name.lower() != policy.required_repo_name.lower()
        ):
            raise PortalBindingError(
                f"Course {course} requires your Personal Public Fork Git origin repository to be named "
                f"{policy.required_repo_name!r} (got {repo_name!r}). Fork {CANONICAL_PUBLIC_FORK_REPO_NAME} "
                "publicly without renaming it (zero cochem-cure-mirror App required) for unlimited "
                "$0 public GitHub Actions minutes."
            )
    is_solo_cdr = course.upper() == "CHEM490CDR" or (
        isinstance(team_id, str) and bool(SLOT_ID_RE.fullmatch(team_id))
    )
    if is_solo_cdr:
        if repo_visibility != "private":
            raise PortalBindingError(
                f"Course {course} solo research repositories MUST use repo_visibility='private' "
                "(embargoed CoChem-[target] workflow; zero public cross-fork PRs)."
            )
        if not repo_name.startswith("CoChem-") or len(repo_name) <= len("CoChem-") or repo_name == CANONICAL_PUBLIC_FORK_REPO_NAME:
            raise PortalBindingError(
                f"Course {course} requires a private repository named CoChem-[target] "
                f"(e.g. CoChem-H2-OCS or CoChem-HCOOH-OCS; got {repo_name!r})."
            )
    return policy


@dataclass(frozen=True)
class ProjectBinding:
    """Validated, zero-PII parsed representation of a ``cochem://bind/v1`` URI."""

    uri: str
    term: str
    course: str
    team_id: str
    seat_code: str
    canonical_seat_code: str
    project_code: str
    hmac8: str

    @property
    def slot_id(self) -> str:
        """Alias for ``team_id`` supporting CHEM 490CDR solo slots (S01/S02/S01_H2_OCS/S02_HCOOH_OCS)."""
        return self.team_id

    def to_uri_fields(self) -> dict[str, str]:
        """Return the URI-derived binding fields as a JSON-ready mapping."""
        return {
            "binding_uri": self.uri,
            "term": self.term,
            "course": self.course,
            "team_id": self.team_id,
            "seat_code": self.seat_code,
            "canonical_seat_code": self.canonical_seat_code,
            "project_code": self.project_code,
            "hmac8": self.hmac8,
        }


def canonical_cochem_base_seat(seat_code: str) -> str:
    """Map portal seat codes to canonical CoChem-BASE seat codes.

    Maps ``SEAT_L2 -> SEAT_L`` and ``SEAT_A2 -> SEAT_A``. All other validated
    seat codes (``SEAT_L``, ``SEAT_A``, ``SEAT_B``, ``SEAT_C``, ``SEAT_A3``,
    ``SEAT_B3``) remain unchanged.
    """
    if not isinstance(seat_code, str) or not SEAT_CODE_RE.fullmatch(seat_code):
        raise PortalBindingError(
            f"Invalid seat code {seat_code!r}. Expected one of: "
            + ", ".join(sorted(CANONICAL_SEAT_MAP))
        )
    return CANONICAL_SEAT_MAP[seat_code]


def _validate_binding_fields(
    term: str,
    course: str,
    team_id: str,
    seat_code: str,
    project_code: str,
    hmac8: str | None = None,
) -> None:
    if not isinstance(term, str) or not TERM_RE.fullmatch(term):
        raise PortalBindingError(
            f"Invalid term {term!r}. Expected format YYYYSN where SN is SP, SU, or FA (e.g. 2027SP)."
        )
    if not isinstance(course, str) or not COURSE_RE.fullmatch(course):
        raise PortalBindingError(
            f"Invalid course code {course!r}. Expected format like CHEM312L, CHEM312, CHEM490, or CHEM490CDR."
        )
    if not isinstance(team_id, str) or not TEAM_ID_RE.fullmatch(team_id):
        raise PortalBindingError(
            f"Invalid team ID {team_id!r}. Expected TEAM_01 through TEAM_99 or solo slot S01/S02/S01_H2_OCS/S02_HCOOH_OCS."
        )
    canonical_cochem_base_seat(seat_code)
    if not isinstance(project_code, str) or not PROJECT_CODE_RE.fullmatch(project_code):
        raise PortalBindingError(
            f"Invalid project code {project_code!r}. Expected 2-32 uppercase letters, digits, '_' or '-'."
        )
    if hmac8 is not None and (not isinstance(hmac8, str) or not HMAC8_RE.fullmatch(hmac8)):
        raise PortalBindingError(
            f"Invalid HMAC8 tag {hmac8!r}. Expected exactly 8 lowercase hex characters."
        )


def _validate_github_username(username: str) -> str:
    if not isinstance(username, str) or not username:
        raise PortalBindingError("GitHub username must be a non-empty string.")
    assert_zero_pii_and_secrets({"github_username": username})
    if not GITHUB_USERNAME_RE.fullmatch(username):
        raise PortalBindingError(
            f"Invalid GitHub username {username!r}. Use only letters, digits, and single hyphens (1-39 chars)."
        )
    return username


def _assert_clean_string_value(value: str, *, field_path: str) -> None:
    for label, pattern in _FORBIDDEN_VALUE_PATTERNS:
        if pattern.search(value):
            raise PortalBindingError(
                f"Refusing to store potential PII or secret ({label}) in field {field_path!r}."
            )


def assert_zero_pii_and_secrets(payload: Any, *, _path: str = "root") -> None:
    """Fail closed if any key or string value resembles student PII or a secret."""
    if isinstance(payload, Mapping):
        for raw_key, value in payload.items():
            key = str(raw_key)
            normalized = key.strip().lower().replace("-", "_").replace(" ", "_")
            if normalized in _FORBIDDEN_KEY_NAMES:
                raise PortalBindingError(
                    f"Refusing to store forbidden PII or secret key {key!r} at {_path}."
                )
            assert_zero_pii_and_secrets(value, _path=f"{_path}.{key}")
    elif isinstance(payload, (list, tuple)):
        for idx, item in enumerate(payload):
            assert_zero_pii_and_secrets(item, _path=f"{_path}[{idx}]")
    elif isinstance(payload, str):
        _assert_clean_string_value(payload, field_path=_path)


def _is_forbidden_portal_host(hostname: str) -> bool:
    host = hostname.strip().lower().rstrip(".")
    return any(host == blocked or host.endswith(f".{blocked}") for blocked in _FORBIDDEN_PORTAL_HOSTS)


def extract_binding_uri(raw_uri: str) -> str:
    """Extract a canonical zero-PII ``cochem://bind/v1/...`` URI from raw or ``#cureBind=`` input.

    Accepts either:
    - A raw ``cochem://bind/v1/<TERM>/<COURSE>/<TEAM_ID>/<SEAT_CODE>/<PROJECT_CODE>/<HMAC8>`` URI
    - An HTTPS portal Target Dossier Link with fragment
      ``https://.../exec#cureBind=<base64url(cochem://bind/v1/...)>``

    Rejects query parameters (e.g. ``?token=``, ``?session=``), Drive/Docs URLs,
    embedded credentials, whitespace, and any PII/secret markers fail-closed.
    """
    if not isinstance(raw_uri, str):
        raise PortalBindingError("Binding URI must be a string.")
    cleaned = raw_uri.strip()
    if not cleaned:
        raise PortalBindingError("Binding URI is empty.")
    if any(ch.isspace() for ch in cleaned):
        raise PortalBindingError("Binding URI must not contain whitespace or newlines.")
    _assert_clean_string_value(cleaned, field_path="binding_uri")

    if cleaned.startswith(BINDING_URI_PREFIX):
        if "?" in cleaned or "#" in cleaned:
            raise PortalBindingError("Binding URI must not contain query parameters or fragments.")
        return cleaned

    if cleaned.lower().startswith("https://"):
        try:
            parts = urlsplit(cleaned)
            hostname = parts.hostname or ""
        except ValueError as exc:
            raise PortalBindingError(
                f"Malformed Portal Target Dossier Link URL: {exc}"
            ) from exc
        if parts.scheme.lower() != "https":
            raise PortalBindingError("Portal Target Dossier Link must use https://.")
        if parts.username or parts.password:
            raise PortalBindingError("Portal Target Dossier Link must not embed credentials.")
        if parts.query or "?" in cleaned:
            raise PortalBindingError(
                "Portal Target Dossier Link must not contain query parameters (e.g. ?token= or ?session=)."
            )
        if not hostname:
            raise PortalBindingError("Portal Target Dossier Link is missing a valid hostname.")
        if _is_forbidden_portal_host(hostname):
            raise PortalBindingError(
                f"Refusing forbidden Drive/Docs host {hostname!r} in Target Dossier Link."
            )
        fragment = parts.fragment
        if not fragment:
            raise PortalBindingError(
                f"Portal Target Dossier Link must include #{PORTAL_FRAGMENT_KEY}=<base64url(...)>."
            )
        cure_bind_values: list[str] = []
        for item in fragment.split("&"):
            if not item:
                continue
            if "=" not in item:
                raise PortalBindingError("Malformed portal fragment; expected key=value pairs.")
            key, value = item.split("=", 1)
            norm_key = key.strip().lower().replace("-", "_")
            if norm_key in _FORBIDDEN_KEY_NAMES:
                raise PortalBindingError(
                    f"Refusing forbidden secret or session key {key!r} in portal fragment."
                )
            if key == PORTAL_FRAGMENT_KEY:
                cure_bind_values.append(value)
        if len(cure_bind_values) != 1 or not cure_bind_values[0]:
            raise PortalBindingError(
                f"Portal fragment must contain exactly one non-empty {PORTAL_FRAGMENT_KEY}= value."
            )
        encoded = cure_bind_values[0]
        if not _BASE64URL_RE.fullmatch(encoded):
            raise PortalBindingError(
                f"Invalid base64url encoding in #{PORTAL_FRAGMENT_KEY}= fragment."
            )
        padded = encoded + "=" * (-len(encoded) % 4)
        try:
            decoded_bytes = base64.urlsafe_b64decode(padded.encode("ascii"))
            decoded = decoded_bytes.decode("utf-8")
        except (ValueError, UnicodeDecodeError) as exc:
            raise PortalBindingError(
                f"Could not decode base64url payload in #{PORTAL_FRAGMENT_KEY}= fragment."
            ) from exc
        if any(ch.isspace() for ch in decoded):
            raise PortalBindingError("Decoded binding URI must not contain whitespace or newlines.")
        _assert_clean_string_value(decoded, field_path="binding_uri.decoded")
        if "?" in decoded or "#" in decoded:
            raise PortalBindingError("Decoded binding URI must not contain query parameters or fragments.")
        if not decoded.startswith(BINDING_URI_PREFIX):
            raise PortalBindingError(
                f"Decoded #{PORTAL_FRAGMENT_KEY}= payload must start with {BINDING_URI_PREFIX!r}."
            )
        return decoded

    raise PortalBindingError(
        f"Binding URI must start with {BINDING_URI_PREFIX!r} "
        f"or be an HTTPS Target Dossier Link with #{PORTAL_FRAGMENT_KEY}=<base64url(...)>."
    )


def parse_binding_uri(uri: str) -> ProjectBinding:
    """Parse and strictly validate a raw ``cochem://bind/v1/...`` or ``#cureBind=`` Target Dossier Link."""
    cleaned = extract_binding_uri(uri)
    remainder = cleaned[len(BINDING_URI_PREFIX):]
    parts = remainder.split("/")
    if len(parts) != 6:
        raise PortalBindingError(
            "Binding URI must have exactly 6 segments after cochem://bind/v1/: "
            "<TERM>/<COURSE>/<TEAM_ID>/<SEAT_CODE>/<PROJECT_CODE>/<HMAC8>."
        )
    term, course, team_id, seat_code, project_code, hmac8 = parts
    _validate_binding_fields(term, course, team_id, seat_code, project_code, hmac8)
    canonical_seat = canonical_cochem_base_seat(seat_code)
    return ProjectBinding(
        uri=cleaned,
        term=term,
        course=course,
        team_id=team_id,
        seat_code=seat_code,
        canonical_seat_code=canonical_seat,
        project_code=project_code,
        hmac8=hmac8,
    )


def compute_binding_hmac8(
    secret: str,
    term: str,
    course: str,
    team_id: str,
    seat_code: str,
    project_code: str,
    github_username: str,
) -> str:
    """Compute the deterministic 8-hex-char HMAC-SHA256 binding tag."""
    if not isinstance(secret, str) or not secret:
        raise PortalBindingError("HMAC secret must be a non-empty string.")
    _validate_binding_fields(term, course, team_id, seat_code, project_code)
    gh_user = _validate_github_username(github_username)
    message = f"{term}|{course}|{team_id}|{seat_code}|{project_code}|{gh_user.lower()}"
    return hmac.new(
        secret.encode("utf-8"),
        message.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()[:8]


def verify_binding_hmac8(
    binding: ProjectBinding,
    secret: str,
    github_username: str,
) -> bool:
    """Verify a parsed binding's HMAC8 tag using constant-time comparison."""
    expected = compute_binding_hmac8(
        secret=secret,
        term=binding.term,
        course=binding.course,
        team_id=binding.team_id,
        seat_code=binding.seat_code,
        project_code=binding.project_code,
        github_username=github_username,
    )
    return hmac.compare_digest(expected, binding.hmac8)


def _parse_github_remote_url(url: str) -> GitOrigin:
    cleaned = url.strip()
    if not cleaned:
        raise PortalBindingError("Git remote 'origin' URL is empty.")
    if "@" in cleaned and not (
        cleaned.startswith("git@github.com:") or cleaned.startswith("ssh://git@github.com/")
    ):
        raise PortalBindingError(
            "Git remote 'origin' URL must not embed credentials or tokens."
        )
    for pattern in (_HTTPS_ORIGIN_RE, _SSH_SCP_ORIGIN_RE, _SSH_URL_ORIGIN_RE):
        match = pattern.fullmatch(cleaned)
        if match:
            owner = match.group("owner")
            repo = match.group("repo")
            if not GITHUB_NAME_RE.fullmatch(owner) or not GITHUB_NAME_RE.fullmatch(repo):
                raise PortalBindingError("GitHub owner or repository name contains invalid characters.")
            if repo in {".", ".."} or owner in {".", ".."}:
                raise PortalBindingError("GitHub owner or repository name is invalid.")
            return GitOrigin(owner=owner, repo=repo)
    raise PortalBindingError(
        "Git remote 'origin' must point to a GitHub repository "
        "(https://github.com/<owner>/<repo>.git or git@github.com:<owner>/<repo>.git)."
    )


def canonical_github_url(owner: str, repo: str) -> str:
    """Return the canonical credential-free HTTPS URL for a GitHub repository."""
    if not GITHUB_NAME_RE.fullmatch(owner) or not GITHUB_NAME_RE.fullmatch(repo):
        raise PortalBindingError("Invalid GitHub owner or repository name.")
    return f"https://github.com/{owner}/{repo}"


def detect_git_origin_owner_and_repo(
    repo_root: Path | str,
    *,
    allow_upstream: bool = False,
) -> GitOrigin:
    """Read ``git remote get-url origin`` and return ``GitOrigin(owner, repo)``.

    Rejects the upstream ``ProfJJK-CoChem`` organization by default so students
    must bind inside their own GitHub fork. Pass ``allow_upstream=True`` only
    for instructor verification tests.
    """
    root = Path(repo_root).resolve()
    if not root.is_dir():
        raise PortalBindingError(f"Repository directory does not exist: {root}")
    git_executable = shutil.which("git")
    if not git_executable:
        raise PortalBindingError("Git is not installed or not found on PATH.")
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"}
    }
    env["GIT_TERMINAL_PROMPT"] = "0"
    result = subprocess.run(
        [git_executable, "-C", str(root), "remote", "get-url", "origin"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=15,
        check=False,
    )
    if result.returncode != 0:
        raise PortalBindingError(
            "Could not find a Git 'origin' remote in this folder. "
            "Make sure you are inside your forked CoChem-BASE repository."
        )
    origin = _parse_github_remote_url(result.stdout)
    if not allow_upstream and origin.owner.lower() in UPSTREAM_OWNERS:
        raise PortalBindingError(
            f"This repository points to the instructor upstream ({origin.owner}/{origin.repo}). "
            "Please fork CoChem-BASE publicly to your own GitHub account (CHEM312/CHEM312L) or "
            "create your own private template repo (CHEM490), clone your repository, and re-run "
            "the bind command there."
        )
    return origin


def resolve_team_target_card(repo_root: Path | str, team_id: str) -> dict[str, Any]:
    """Locate and parse ``targets/<TEAM_ID>_TargetCard.json`` (or solo ``S01_*``/``S02_*`` cards)."""
    if not isinstance(team_id, str) or not TEAM_ID_RE.fullmatch(team_id):
        raise PortalBindingError(
            f"Invalid team ID {team_id!r}. Expected TEAM_01 through TEAM_99 or solo slot S01/S02/S01_H2_OCS/S02_HCOOH_OCS."
        )
    root = Path(repo_root).resolve()
    targets_dir = (root / "targets").resolve()
    candidate_names = _SOLO_SLOT_CARD_CANDIDATES.get(team_id, (f"{team_id}_TargetCard.json",))
    resolved_card: Path | None = None
    relative_path = f"targets/{candidate_names[0]}"
    for fname in candidate_names:
        cand_rel = f"targets/{fname}"
        cand_path = root / "targets" / fname
        if cand_path.is_symlink():
            raise PortalBindingError(f"Target card must not be a symlink: {cand_rel}")
        cand_resolved = cand_path.resolve()
        if not cand_resolved.is_relative_to(targets_dir):
            raise PortalBindingError(f"Target card path escaped targets directory: {cand_rel}")
        if cand_resolved.is_file():
            resolved_card = cand_resolved
            relative_path = cand_rel
            break
    if resolved_card is None:
        raise PortalBindingError(
            f"Could not find target card {relative_path} in {root}. "
            "Check your TEAM_ID / slot ID or pull the latest updates from your course fork."
        )
    try:
        card = json.loads(resolved_card.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PortalBindingError(f"Target card {relative_path} is unreadable or invalid JSON.") from exc
    if not isinstance(card, dict):
        raise PortalBindingError(f"Target card {relative_path} must contain a JSON object.")
    allowed_ids = _SOLO_SLOT_ALIAS_GROUPS.get(team_id, frozenset({team_id}))
    card_ids: dict[str, str] = {}
    for field_name in ("team_id", "slot_id", "slot_alias"):
        raw_val = card.get(field_name)
        if raw_val is None:
            continue
        if not isinstance(raw_val, str) or not raw_val.strip():
            raise PortalBindingError(
                f"Target card {relative_path} has invalid empty/non-string {field_name}={raw_val!r}."
            )
        card_ids[field_name] = raw_val.strip()
    if not card_ids:
        raise PortalBindingError(
            f"Target card {relative_path} is missing required team_id/slot_id/slot_alias; expected {team_id!r}."
        )
    invalid_ids = {k: v for k, v in card_ids.items() if v not in allowed_ids}
    if invalid_ids:
        raise PortalBindingError(
            f"Target card {relative_path} reports conflicting/mismatched IDs {invalid_ids!r}, "
            f"expected one of {sorted(allowed_ids)!r} for {team_id!r}."
        )
    monomer = card.get("monomer_guardrails")
    if not isinstance(monomer, dict):
        targets_list = card.get("targets")
        if isinstance(targets_list, list) and targets_list and isinstance(targets_list[0], Mapping):
            cg = targets_list[0].get("complex_guardrails")
            monomer = dict(cg) if isinstance(cg, Mapping) else {}
        else:
            monomer = {}
    target_name = str(card.get("iupac_name") or card.get("target_name") or card.get("name") or "")
    formula = str(monomer.get("hill_formula") or card.get("hill_formula") or card.get("formula") or "")
    locks_raw = card.get("bench_safety_and_gcms_locks") or card.get("workflow_locks")
    locks = [str(item) for item in locks_raw] if isinstance(locks_raw, list) else []
    return {
        "team_id": team_id,
        "slot_id": team_id,
        "path": str(resolved_card),
        "relative_path": relative_path,
        "schema": str(card.get("schema") or ""),
        "course_id": str(card.get("course_id") or ""),
        "term": str(card.get("term") or ""),
        "family": str(card.get("family") or card.get("researcher_track") or ""),
        "target_name": target_name,
        "iupac_name": target_name,
        "formula": formula,
        "hill_formula": formula,
        "canonical_smiles": str(monomer.get("canonical_smiles") or ""),
        "inchikey_connectivity_14": str(monomer.get("inchikey_connectivity_14") or ""),
        "n_atoms_total": monomer.get("n_atoms_total"),
        "n_heavy_atoms": monomer.get("n_heavy_atoms"),
        "charge": monomer.get("charge"),
        "multiplicity": monomer.get("multiplicity"),
        "bench_safety_and_gcms_locks": locks,
        "card": card,
    }


def _resolve_starter_xyz_rel_path(root: Path, team_id: str) -> str | None:
    """Resolve the relative POSIX path to a team's starter monomer ``.xyz`` file if bundled."""
    examples_dir = (root / "examples" / "student_inputs").resolve()

    # 1. Check dossiers/manifest.json first when present and valid.
    manifest_path = root / DOSSIERS_DIR_NAME / "manifest.json"
    if manifest_path.is_file() and not manifest_path.is_symlink():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            manifest = None
        if isinstance(manifest, dict):
            teams = manifest.get("teams")
            entry: Mapping[str, Any] | None = None
            if isinstance(teams, Mapping):
                candidate = teams.get(team_id)
                if isinstance(candidate, Mapping):
                    entry = candidate
            elif isinstance(teams, list):
                for item in teams:
                    if isinstance(item, Mapping) and item.get("team_id") == team_id:
                        entry = item
                        break
            if entry is not None:
                rel = entry.get("starter_xyz_rel_path")
                if isinstance(rel, str) and rel and "\\" not in rel and ".." not in Path(rel).parts:
                    xyz_path = root / rel
                    if not xyz_path.is_symlink():
                        resolved_xyz = xyz_path.resolve()
                        if resolved_xyz.is_file() and resolved_xyz.is_relative_to(examples_dir):
                            return resolved_xyz.relative_to(root).as_posix()

    # 2. Fallback: deterministic lookup in examples/student_inputs/chem312_team<N>_*.xyz (TEAM_XX only).
    if not examples_dir.is_dir() or (root / "examples" / "student_inputs").is_symlink():
        return None
    if not team_id.startswith("TEAM_"):
        return None
    suffix = team_id.split("_", 1)[1]
    if not suffix.isdigit():
        return None
    team_num = int(suffix)
    candidates = sorted(
        p for p in examples_dir.glob(f"chem312_team{team_num}_*.xyz")
        if p.is_file() and not p.is_symlink()
    )
    if not candidates:
        return None
    return candidates[0].resolve().relative_to(root).as_posix()


def resolve_team_dossier(repo_root: Path | str, team_id: str) -> dict[str, Any]:
    """Locate and parse ``dossiers/<TEAM_ID>_Research_Dossier.md`` with zero-PII and Consensus checks."""
    if not isinstance(team_id, str) or not TEAM_ID_RE.fullmatch(team_id):
        raise PortalBindingError(
            f"Invalid team ID {team_id!r}. Expected TEAM_01 through TEAM_99 or solo slot S01/S02/S01_H2_OCS/S02_HCOOH_OCS."
        )
    root = Path(repo_root).resolve()
    dossiers_dir = (root / DOSSIERS_DIR_NAME).resolve()
    relative_path = f"{DOSSIERS_DIR_NAME}/{team_id}_Research_Dossier.md"
    dossier_path = root / DOSSIERS_DIR_NAME / f"{team_id}_Research_Dossier.md"
    if (root / DOSSIERS_DIR_NAME).is_symlink() or dossier_path.is_symlink():
        raise PortalBindingError(f"Team dossier must not be a symlink: {relative_path}")
    resolved_dossier = dossier_path.resolve()
    if not resolved_dossier.is_relative_to(dossiers_dir):
        raise PortalBindingError(f"Team dossier path escaped dossiers directory: {relative_path}")
    if not resolved_dossier.is_file():
        raise PortalBindingError(
            f"Could not find bundled research dossier {relative_path} in {root}."
        )
    try:
        markdown = resolved_dossier.read_text(encoding="utf-8")
    except OSError as exc:
        raise PortalBindingError(f"Team dossier {relative_path} is unreadable.") from exc

    assert_zero_pii_and_secrets({"markdown": markdown})

    title = ""
    for line in markdown.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            title = stripped.lstrip("#").strip()
            break
    if not title:
        for line in markdown.splitlines():
            if line.strip():
                title = line.strip()
                break

    match = CONSENSUS_URL_RE.search(markdown)
    if not match:
        raise PortalBindingError(
            f"Team dossier {relative_path} does not contain a valid https://consensus.app/search/... URL."
        )
    consensus_url = match.group(0)
    assert_zero_pii_and_secrets({"consensus_url": consensus_url})

    target_card = resolve_team_target_card(root, team_id)
    starter_xyz_relative_path = _resolve_starter_xyz_rel_path(root, team_id)
    return {
        "team_id": team_id,
        "path": str(resolved_dossier),
        "relative_path": relative_path,
        "title": title,
        "consensus_url": consensus_url,
        "target_card": target_card,
        "starter_xyz_relative_path": starter_xyz_relative_path,
        "markdown": markdown,
    }


def _validate_dossier_rel_path(dossier_path: Any) -> str | None:
    if dossier_path is None:
        return None
    if not isinstance(dossier_path, str) or not dossier_path.strip():
        raise PortalBindingError("Binding field 'dossier_path' must be a non-empty POSIX path or null.")
    if "\\" in dossier_path or not dossier_path.startswith(f"{DOSSIERS_DIR_NAME}/"):
        raise PortalBindingError(
            f"Binding field 'dossier_path' must be a relative POSIX path under '{DOSSIERS_DIR_NAME}/'."
        )
    if ".." in Path(dossier_path).parts:
        raise PortalBindingError("Binding field 'dossier_path' must not contain path traversal ('..').")
    return dossier_path


def _normalize_and_verify_fork_url(fork_url: str, origin: GitOrigin) -> str:
    if not isinstance(fork_url, str) or not fork_url.strip():
        raise PortalBindingError("Fork URL must be a non-empty string.")
    parsed_fork = _parse_github_remote_url(fork_url)
    if (
        parsed_fork.owner.lower() != origin.owner.lower()
        or parsed_fork.repo.lower() != origin.repo.lower()
    ):
        raise PortalBindingError(
            f"Fork URL ({parsed_fork.owner}/{parsed_fork.repo}) does not match "
            f"Git origin ({origin.owner}/{origin.repo})."
        )
    return canonical_github_url(origin.owner, origin.repo)


def _write_pure_lf_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise PortalBindingError(f"Refusing to overwrite symlink: {path}")
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        with tmp_path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        tmp_path.replace(path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()


def write_project_binding(
    repo_root: Path | str,
    binding: ProjectBinding,
    github_username: str | None = None,
    fork_url: str | None = None,
    *,
    allow_upstream: bool = False,
    repo_visibility: str | None = None,
    is_template_clone: bool | None = None,
) -> Path:
    """Validate and atomically write pure-LF ``.cochem/project_binding.json``."""
    if not isinstance(binding, ProjectBinding):
        raise PortalBindingError("binding must be a ProjectBinding instance.")
    reparsed = parse_binding_uri(binding.uri)
    if reparsed != binding:
        raise PortalBindingError("ProjectBinding fields do not match its binding URI.")
    policy = course_repo_policy(reparsed.course)
    resolved_visibility = policy.default_visibility if repo_visibility is None else repo_visibility
    resolved_is_template = (
        policy.default_is_template_clone if is_template_clone is None else is_template_clone
    )

    root = Path(repo_root).resolve()
    origin = detect_git_origin_owner_and_repo(root, allow_upstream=allow_upstream)
    validate_course_repo_policy(
        reparsed.course,
        repo_visibility=resolved_visibility,
        is_template_clone=resolved_is_template,
        repo_name=origin.repo,
        team_id=reparsed.team_id,
    )
    resolved_user = _validate_github_username(
        origin.owner if github_username is None else github_username
    )
    if not allow_upstream and resolved_user.lower() != origin.owner.lower():
        raise PortalBindingError(
            f"GitHub username {resolved_user!r} does not match this repository's owner {origin.owner!r}. "
            "Clone your own personal public fork of CoChem-BASE (CHEM312/CHEM312L) or private template "
            "repository (CHEM490) and try again."
        )

    if fork_url is None:
        resolved_fork_url = canonical_github_url(origin.owner, origin.repo)
    else:
        resolved_fork_url = _normalize_and_verify_fork_url(fork_url, origin)

    target = resolve_team_target_card(root, reparsed.team_id)

    dossier_path: str | None = None
    candidate_dossier = root / DOSSIERS_DIR_NAME / f"{reparsed.team_id}_Research_Dossier.md"
    if candidate_dossier.exists() or candidate_dossier.is_symlink():
        dossier_info = resolve_team_dossier(root, reparsed.team_id)
        dossier_path = dossier_info["relative_path"]

    payload: dict[str, Any] = {
        "schema": SCHEMA_PROJECT_BINDING_V1,
        "binding_uri": reparsed.uri,
        "term": reparsed.term,
        "course": reparsed.course,
        "team_id": reparsed.team_id,
        "seat_code": reparsed.seat_code,
        "canonical_seat_code": reparsed.canonical_seat_code,
        "project_code": reparsed.project_code,
        "hmac8": reparsed.hmac8,
        "github_username": resolved_user,
        "repo_owner": origin.owner,
        "repo_name": origin.repo,
        "fork_url": resolved_fork_url,
        "repo_visibility": resolved_visibility,
        "is_template_clone": resolved_is_template,
        "dossier_path": dossier_path,
        "target_card_path": target["relative_path"],
        "target_name": target["target_name"],
        "target_formula": target["formula"],
        "upstream_allowed": bool(allow_upstream),
    }
    assert_zero_pii_and_secrets(payload)
    binding_path = root / BINDING_RELATIVE_PATH
    _write_pure_lf_json(binding_path, payload)
    return binding_path


def load_binding_file(repo_root: Path | str) -> dict[str, Any]:
    """Load ``.cochem/project_binding.json`` with strict zero-PII and schema checks."""
    root = Path(repo_root).resolve()
    binding_path = root / BINDING_RELATIVE_PATH
    if binding_path.is_symlink():
        raise PortalBindingError("Binding file .cochem/project_binding.json must not be a symlink.")
    if not binding_path.is_file():
        raise PortalBindingError(
            "This repository is not linked to a course portal assignment yet. "
            "Run: python scripts/cochem_portal_link.py bind \"<your cochem://bind/v1/... URI>\""
        )
    try:
        data = json.loads(binding_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PortalBindingError(
            "Binding file .cochem/project_binding.json is unreadable or corrupted."
        ) from exc
    if not isinstance(data, dict):
        raise PortalBindingError("Binding file .cochem/project_binding.json must contain a JSON object.")
    assert_zero_pii_and_secrets(data)
    if data.get("schema") != SCHEMA_PROJECT_BINDING_V1:
        raise PortalBindingError(
            f"Unsupported binding schema {data.get('schema')!r}. Expected {SCHEMA_PROJECT_BINDING_V1!r}."
        )
    extra_keys = sorted(set(data) - ALLOWED_BINDING_KEYS)
    if extra_keys:
        raise PortalBindingError(
            "Binding file contains unexpected keys: " + ", ".join(extra_keys)
        )
    missing_keys = sorted(_REQUIRED_BINDING_KEYS - set(data))
    if missing_keys:
        raise PortalBindingError(
            "Binding file is missing required keys: " + ", ".join(missing_keys)
        )
    if not isinstance(data["upstream_allowed"], bool):
        raise PortalBindingError("Binding field 'upstream_allowed' must be a boolean.")
    if "repo_visibility" in data:
        if not isinstance(data["repo_visibility"], str) or data["repo_visibility"] not in VALID_REPO_VISIBILITIES:
            raise PortalBindingError(
                f"Binding field 'repo_visibility' must be one of: {', '.join(sorted(VALID_REPO_VISIBILITIES))}."
            )
    if "is_template_clone" in data and not isinstance(data["is_template_clone"], bool):
        raise PortalBindingError("Binding field 'is_template_clone' must be a boolean.")
    if "dossier_path" in data:
        _validate_dossier_rel_path(data["dossier_path"])
    return data


def load_and_verify_binding(
    repo_root: Path | str,
    *,
    expected_hmac_secret: str | None = None,
    allow_upstream: bool = False,
) -> dict[str, Any]:
    """Load and verify binding schema, PII safety, target card, dossier, Git origin, and optional HMAC."""
    root = Path(repo_root).resolve()
    data = load_binding_file(root)
    binding = parse_binding_uri(str(data["binding_uri"]))
    for key, expected_value in binding.to_uri_fields().items():
        if data.get(key) != expected_value:
            raise PortalBindingError(
                f"Binding field {key!r} ({data.get(key)!r}) does not match binding URI ({expected_value!r})."
            )
    gh_user = _validate_github_username(str(data["github_username"]))
    origin = detect_git_origin_owner_and_repo(root, allow_upstream=allow_upstream)
    if origin.owner.lower() != str(data["repo_owner"]).lower():
        raise PortalBindingError(
            f"Git origin owner {origin.owner!r} does not match bound owner {data['repo_owner']!r}."
        )
    if origin.repo.lower() != str(data["repo_name"]).lower():
        raise PortalBindingError(
            f"Git origin repository {origin.repo!r} does not match bound repository {data['repo_name']!r}."
        )
    if not allow_upstream and gh_user.lower() != origin.owner.lower():
        raise PortalBindingError(
            f"Bound GitHub username {gh_user!r} does not match repository owner {origin.owner!r}."
        )
    _normalize_and_verify_fork_url(str(data["fork_url"]), origin)
    policy = course_repo_policy(binding.course)
    effective_visibility = str(data.get("repo_visibility", policy.default_visibility))
    effective_is_template = (
        bool(data["is_template_clone"])
        if "is_template_clone" in data
        else policy.default_is_template_clone
    )
    validate_course_repo_policy(
        binding.course,
        repo_visibility=effective_visibility,
        is_template_clone=effective_is_template,
        repo_name=origin.repo,
        team_id=binding.team_id,
    )
    target = resolve_team_target_card(root, binding.team_id)
    if data["target_card_path"] != target["relative_path"]:
        raise PortalBindingError(
            f"Bound target card path {data['target_card_path']!r} does not match "
            f"expected {target['relative_path']!r}."
        )
    dossier_info: dict[str, Any] | None = None
    bound_dossier_path = data.get("dossier_path")
    if bound_dossier_path is not None:
        dossier_info = resolve_team_dossier(root, binding.team_id)
        if bound_dossier_path != dossier_info["relative_path"]:
            raise PortalBindingError(
                f"Bound dossier path {bound_dossier_path!r} does not match "
                f"expected {dossier_info['relative_path']!r}."
            )
    hmac_verified = False
    if expected_hmac_secret is not None:
        if not verify_binding_hmac8(binding, expected_hmac_secret, gh_user):
            raise PortalBindingError(
                "Binding HMAC8 verification failed. Confirm your binding URI matches your GitHub username."
            )
        hmac_verified = True
    return {
        "ok": True,
        "schema": SCHEMA_PROJECT_BINDING_V1,
        "binding": data,
        "parsed": binding,
        "repo_policy": policy.to_dict(),
        "target_card": target,
        "dossier": dossier_info,
        "git_origin": {"owner": origin.owner, "repo": origin.repo},
        "hmac_verified": hmac_verified,
    }


__all__ = [
    "ALLOWED_BINDING_KEYS",
    "BINDING_RELATIVE_PATH",
    "BINDING_URI_PREFIX",
    "CANONICAL_PUBLIC_FORK_REPO_NAME",
    "CANONICAL_SEAT_MAP",
    "CONSENSUS_URL_RE",
    "COURSE_RE",
    "CourseRepoPolicy",
    "DOSSIERS_DIR_NAME",
    "GITHUB_USERNAME_RE",
    "HMAC8_RE",
    "PORTAL_FRAGMENT_KEY",
    "PROJECT_CODE_RE",
    "PortalBindingError",
    "ProjectBinding",
    "SCHEMA_PROJECT_BINDING_V1",
    "SCHEMA_TEAM_DOSSIER_MANIFEST_V1",
    "SEAT_CODE_RE",
    "SLOT_ID_RE",
    "TEAM_ID_RE",
    "TERM_RE",
    "UPSTREAM_OWNERS",
    "VALID_REPO_VISIBILITIES",
    "GitOrigin",
    "assert_zero_pii_and_secrets",
    "canonical_cochem_base_seat",
    "canonical_github_url",
    "compute_binding_hmac8",
    "course_repo_policy",
    "detect_git_origin_owner_and_repo",
    "extract_binding_uri",
    "load_and_verify_binding",
    "load_binding_file",
    "parse_binding_uri",
    "resolve_team_dossier",
    "resolve_team_target_card",
    "validate_course_repo_policy",
    "verify_binding_hmac8",
    "write_project_binding",
]
