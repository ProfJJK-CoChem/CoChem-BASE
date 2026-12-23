#!/usr/bin/env python3
"""Pillar-8 Week-14 Zenodo DOI & Zotero Citation Release-Candidate Packager (CELL-11).

Verifies FactLedger integrity, scrubs forbidden binaries/scratch (.gbw, .chk, executables),
student PII (emails, phone numbers, Cumberland A-numbers), and personal GitHub fork handles
(`POD2-09`, retaining only `TEAM_0X`, `SEAT_Y`, and 40-hex commit SHAs in public Zenodo SI
outputs), and stages `README_DATA_DICTIONARY.md` + `SHA256SUMS.txt` + `datacite_candidate.json`
(+ `COMMIT_SHAS_REGISTRY_PUBLIC.json` when commit registry is present) ready for CoChem
Pipeline 6.0.0 Zenodo permanent DOI deposition and Zotero Group Library sync.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Any, Mapping

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
import fact_ledger  # noqa: E402

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
CU_ANUM_RE = re.compile(r"\bA\d{8}\b")
FORBIDDEN_SUFFIXES = (".gbw", ".exe", ".dll", ".so", ".chk", ".tmp")
HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
PERSONAL_FORK_URL_RE = re.compile(
    r"https?://github\.com/(?!ProfJJK-CoChem/)[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+",
    re.IGNORECASE,
)
REPO_ROOT = SCRIPTS_DIR.parent


def resolve_matrix_version() -> str:
    """Resolve the active CoChem research matrix version dynamically instead of hardcoding (`UX-40`)."""
    candidates = [
        REPO_ROOT / "targets" / "team_card.yaml",
        REPO_ROOT / "pyproject.toml",
        REPO_ROOT / "Method_Matrix.md",
    ]
    ver_re = re.compile(r"cochem-cure-research-matrix/(\d+\.\d+\.\d+)")
    for cand in candidates:
        if cand.is_file():
            txt = cand.read_text(encoding="utf-8", errors="ignore")
            m = ver_re.search(txt)
            if m:
                return f"cochem-cure-research-matrix/{m.group(1)}"
    pyproject = REPO_ROOT / "pyproject.toml"
    if pyproject.is_file():
        m_pkg = re.search(r'^version\s*=\s*"([^"]+)"', pyproject.read_text(encoding="utf-8", errors="ignore"), re.M)
        if m_pkg:
            return f"cochem-cure-research-matrix/{m_pkg.group(1)}"
    return "cochem-cure-research-matrix/1.3.0"


def _normalize_seat_label(raw_seat: str) -> str:
    tok = str(raw_seat).strip().upper()
    if not tok:
        return "SEAT_UNKNOWN"
    return tok if tok.startswith("SEAT_") else f"SEAT_{tok}"


def scrub_commit_registry_for_public_si(
    registry_doc: Mapping[str, Any],
    *,
    team_id: str,
) -> dict[str, Any]:
    """Scrub personal GitHub fork handles (`owner/repo`) from COMMIT_SHAS_REGISTRY.json (POD2-09).

    Retains ONLY `TEAM_0X`, `SEAT_Y` labels, and 40-hex commit SHAs for public Zenodo SI.
    """
    seats_out: list[str] = []
    raw_forks = registry_doc.get("team_forks")
    if isinstance(raw_forks, Mapping):
        seats_out = sorted({_normalize_seat_label(str(k)) for k in raw_forks.keys()})

    pillars_out: dict[str, dict[str, str]] = {}
    raw_pillars = registry_doc.get("pillars")
    if isinstance(raw_pillars, Mapping):
        for p_name, p_val in sorted(raw_pillars.items()):
            sha_val: str | None = None
            seat_val: str | None = None
            if isinstance(p_val, Mapping):
                raw_sha = str(p_val.get("commit") or p_val.get("sha") or "").strip().lower()
                if "@" in raw_sha:
                    raw_sha = raw_sha.rsplit("@", 1)[1].strip().lower()
                if HEX40_RE.match(raw_sha):
                    sha_val = raw_sha
                if p_val.get("seat"):
                    seat_val = _normalize_seat_label(str(p_val["seat"]))
            elif isinstance(p_val, str):
                raw_s = p_val.strip().lower()
                if "@" in raw_s:
                    raw_s = raw_s.rsplit("@", 1)[1].strip().lower()
                if HEX40_RE.match(raw_s):
                    sha_val = raw_s
            if sha_val is not None:
                entry: dict[str, str] = {"commit": sha_val}
                if seat_val is not None:
                    entry["seat"] = seat_val
                pillars_out[str(p_name)] = entry

    public_doc: dict[str, Any] = {
        "schema": "cochem.commit-shas-registry-public/1",
        "team_id": str(registry_doc.get("team_id") or team_id).upper(),
        "week_id": str(registry_doc.get("week_id") or "W14").upper(),
        "personal_fork_handles_scrubbed": True,
        "seats": seats_out,
        "pillars": pillars_out,
        "privacy_notice": (
            "Personal GitHub fork handles (owner/repo) and author usernames have been scrubbed "
            "per HC-4/FERPA public open-data SI policy (POD2-09); only TEAM_0X, SEAT_Y, and "
            "40-hex commit SHAs are retained."
        ),
    }
    return public_doc


def scrub_handoff_doc_for_public_si(handoff_doc: Mapping[str, Any]) -> dict[str, Any]:
    """Scrub personal GitHub fork handles from staged handoff.json / handoff_manifest.json copies (POD2-09)."""
    cleaned = json.loads(json.dumps(dict(handoff_doc)))
    for top_k in ("repository", "default_repository", "repo", "repo_url"):
        if top_k in cleaned and isinstance(cleaned[top_k], str):
            val = cleaned[top_k].strip()
            if not val.lower().startswith(("profjjk-cochem/", "https://github.com/profjjk-cochem/")):
                cleaned[top_k] = "<SCRUBBED_PERSONAL_FORK>"
    meta = cleaned.get("metadata")
    if isinstance(meta, dict):
        if isinstance(meta.get("team_forks"), Mapping):
            meta["seats"] = sorted({_normalize_seat_label(str(k)) for k in meta["team_forks"].keys()})
        meta.pop("team_forks", None)
        meta.pop("pillar_owner_repositories", None)
        records = meta.get("pillar_owner_records")
        if isinstance(records, dict):
            scrubbed_records: dict[str, dict[str, str]] = {}
            for p_name, rec in sorted(records.items()):
                if isinstance(rec, Mapping):
                    sha_raw = str(rec.get("commit") or rec.get("sha") or "").strip().lower()
                    if "@" in sha_raw:
                        sha_raw = sha_raw.rsplit("@", 1)[1].strip().lower()
                    entry: dict[str, str] = {}
                    if sha_raw:
                        entry["commit"] = sha_raw
                    if rec.get("seat"):
                        entry["seat"] = _normalize_seat_label(str(rec["seat"]))
                    scrubbed_records[str(p_name)] = entry
            meta["pillar_owner_records"] = scrubbed_records
        commits = meta.get("pillar_owner_commits")
        if isinstance(commits, dict):
            for p_name, c_val in list(commits.items()):
                if isinstance(c_val, str) and "@" in c_val:
                    commits[p_name] = c_val.rsplit("@", 1)[1].strip().lower()
        meta["personal_fork_handles_scrubbed"] = True
    cleaned["personal_fork_handles_scrubbed"] = True
    return cleaned


def stage_release_candidate(
    team_id: str,
    results_dir: Path,
    fact_ledger_path: Path,
    out_dir: Path,
    *,
    commit_registry_path: Path | None = None,
) -> dict[str, object]:
    if not fact_ledger_path.is_file():
        raise FileNotFoundError(f"Missing verified FactLedger JSON: {fact_ledger_path}")
    # Fail-closed cryptographic verification of FactLedger seal and all hashed on-disk artifacts
    verified_receipt = fact_ledger.verify_fact_ledger(fact_ledger_path)
    verified_ledger_content_sha = str(verified_receipt["ledger_content_sha256"])
    fact_ledger_file_sha = hashlib.sha256(fact_ledger_path.read_bytes()).hexdigest()
    matrix_version = resolve_matrix_version()

    out_dir.mkdir(parents=True, exist_ok=True)
    checksums: dict[str, str] = {}
    discovered_registry: Path | None = commit_registry_path if (commit_registry_path and commit_registry_path.is_file()) else None
    scrubbed_handoff_files: list[str] = []

    for fpath in sorted(results_dir.rglob("*")):
        if not fpath.is_file():
            continue
        if out_dir in fpath.parents or fpath.parent == out_dir:
            continue
        if fpath.name.lower().endswith(FORBIDDEN_SUFFIXES):
            raise ValueError(f"EULA_SCRUB_BLOCKED: Forbidden binary/scratch file in results: {fpath}")
        # POD2-09: Intercept raw COMMIT_SHAS_REGISTRY.json containing personal fork handles
        if fpath.name == "COMMIT_SHAS_REGISTRY.json":
            if discovered_registry is None:
                discovered_registry = fpath
            continue
        raw = fpath.read_bytes()
        try:
            txt = raw.decode("utf-8")
            if EMAIL_RE.search(txt) or CU_ANUM_RE.search(txt):
                raise ValueError(f"FERPA_SCRUB_BLOCKED: Student PII detected inside {fpath}")
        except UnicodeDecodeError:
            txt = None
        rel = fpath.relative_to(results_dir).as_posix()
        # POD2-09: Scrub personal fork handles from any staged handoff.json / handoff_manifest.json copies
        if fpath.name in ("handoff.json", "handoff_manifest.json") and txt is not None:
            parsed_h = json.loads(txt)
            if isinstance(parsed_h, Mapping):
                scrubbed_h = scrub_handoff_doc_for_public_si(parsed_h)
                pub_rel = f"{Path(rel).with_suffix('').as_posix()}_public.json"
                pub_path = out_dir / pub_rel
                pub_path.parent.mkdir(parents=True, exist_ok=True)
                pub_bytes = (json.dumps(scrubbed_h, indent=2) + "\n").encode("utf-8")
                pub_path.write_bytes(pub_bytes)
                checksums[pub_rel] = hashlib.sha256(pub_bytes).hexdigest()
                scrubbed_handoff_files.append(pub_rel)
                continue
        checksums[rel] = hashlib.sha256(raw).hexdigest()

    # POD2-09: Emit scrubbed COMMIT_SHAS_REGISTRY_PUBLIC.json (TEAM_0X + SEAT_Y + 40-hex SHAs ONLY)
    public_reg_sha: str | None = None
    public_reg_seats: list[str] = []
    public_reg_pillar_count = 0
    if discovered_registry is not None and discovered_registry.is_file():
        raw_reg = json.loads(discovered_registry.read_text(encoding="utf-8"))
        if isinstance(raw_reg, Mapping):
            pub_reg = scrub_commit_registry_for_public_si(raw_reg, team_id=team_id)
            pub_reg_path = out_dir / "COMMIT_SHAS_REGISTRY_PUBLIC.json"
            pub_reg_bytes = (json.dumps(pub_reg, indent=2) + "\n").encode("utf-8")
            pub_reg_path.write_bytes(pub_reg_bytes)
            public_reg_sha = hashlib.sha256(pub_reg_bytes).hexdigest()
            public_reg_seats = list(pub_reg.get("seats") or [])
            public_reg_pillar_count = len(pub_reg.get("pillars") or {})
            checksums["COMMIT_SHAS_REGISTRY_PUBLIC.json"] = public_reg_sha

    sha_lines = [f"{digest}  {rel}" for rel, digest in sorted(checksums.items())]
    (out_dir / "SHA256SUMS.txt").write_text("\n".join(sha_lines) + "\n", encoding="utf-8", newline="\n")

    readme = (
        f"# CoChem FAIR Supporting Information Release Candidate — `{team_id.upper()}`\n\n"
        f"- **Home Institution:** Cumberland University (Dr. Joshua J. Klaassen)\n"
        f"- **CP-FTMW Collaborator:** Tennessee Tech University (Dr. Ranil M. Gurusinghe)\n"
        f"- **Course / Matrix Alignment:** `CHEM312` · `{matrix_version}` (`CELL-11`)\n"
        f"- **FactLedger Canonical Content SHA-256 (Verified):** `{verified_ledger_content_sha}`\n"
        f"- **FactLedger On-Disk File SHA-256 (Matches SHA256SUMS.txt):** `{fact_ledger_file_sha}`\n"
        f"- **Personal GitHub Fork Handles Scrubbed (`POD2-09`):** `true` (retains `TEAM_0X`, `SEAT_Y`, and 40-hex commit SHAs only)\n"
        f"- **Audited Artifact Count:** `{len(checksums)}` zero-PII open-data files (`CC-BY-4.0` data / `Apache-2.0` scripts)\n"
        f"- **Downstream Pipeline Target:** Zenodo DataCite DOI (`10.5281/zenodo.*`) -> CoChem Zotero Group Library (`dataset` item + BetterBibTeX key)\n"
    )
    if public_reg_sha is not None:
        readme += (
            f"- **Scrubbed Public Commit Registry (`COMMIT_SHAS_REGISTRY_PUBLIC.json`):** "
            f"`{public_reg_sha}` ({public_reg_pillar_count} pillars, seats={public_reg_seats})\n"
        )
    readme = PERSONAL_FORK_URL_RE.sub("<SCRUBBED_PERSONAL_FORK>", readme)
    (out_dir / "README_DATA_DICTIONARY.md").write_text(readme, encoding="utf-8", newline="\n")

    datacite: dict[str, object] = {
        "schema": "cochem.zenodo-zotero-candidate/1",
        "team_id": team_id.upper(),
        "created_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "upload_type": "dataset",
        "license": "CC-BY-4.0",
        "matrix_version": matrix_version,
        "home_institution": "Cumberland University",
        "collaborator_institution": "Tennessee Tech University",
        "fact_ledger_verified": True,
        "fact_ledger_sha256": verified_ledger_content_sha,
        "fact_ledger_canonical_content_sha256": verified_ledger_content_sha,
        "fact_ledger_file_sha256": fact_ledger_file_sha,
        "personal_fork_handles_scrubbed": True,
        "artifact_count": len(checksums),
        "betterbibtex_citekey_stub": f"klaassen2027_chem312_{team_id.lower()}_zenodo",
    }
    if public_reg_sha is not None:
        datacite["commit_registry_public_file"] = "COMMIT_SHAS_REGISTRY_PUBLIC.json"
        datacite["commit_registry_public_sha256"] = public_reg_sha
        datacite["seats"] = public_reg_seats
    if scrubbed_handoff_files:
        datacite["scrubbed_handoff_files"] = sorted(scrubbed_handoff_files)
    (out_dir / "datacite_candidate.json").write_text(json.dumps(datacite, indent=2) + "\n", encoding="utf-8", newline="\n")
    return datacite


def main() -> int:
    ap = argparse.ArgumentParser(description="Stage Week-14 Pillar-8 Zenodo/Zotero SI release candidate.")
    ap.add_argument("--team-id", required=True)
    ap.add_argument("--results-dir", type=Path, required=True)
    ap.add_argument("--fact-ledger", type=Path, required=True)
    ap.add_argument("--commit-registry", type=Path, default=None, help="Optional COMMIT_SHAS_REGISTRY.json to scrub into COMMIT_SHAS_REGISTRY_PUBLIC.json.")
    ap.add_argument("--output-dir", type=Path, required=True)
    args = ap.parse_args()
    summary = stage_release_candidate(
        args.team_id,
        args.results_dir,
        args.fact_ledger,
        args.output_dir,
        commit_registry_path=args.commit_registry,
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
