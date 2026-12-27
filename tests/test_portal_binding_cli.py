"""Zero-mock end-to-end tests for cochem_base.portal_binding and scripts/cochem_portal_link.py."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from cochem_base.portal_binding import (
    BINDING_RELATIVE_PATH,
    CANONICAL_PUBLIC_FORK_REPO_NAME,
    SCHEMA_PROJECT_BINDING_V1,
    PortalBindingError,
    canonical_cochem_base_seat,
    compute_binding_hmac8,
    course_repo_policy,
    detect_git_origin_owner_and_repo,
    load_and_verify_binding,
    parse_binding_uri,
    resolve_team_target_card,
    verify_binding_hmac8,
    write_project_binding,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
CLI_SCRIPT = REPO_ROOT / "scripts" / "cochem_portal_link.py"
REAL_TARGETS_DIR = REPO_ROOT / "targets"


def _init_git_repo(repo_dir: Path, origin_url: str, *, team_ids: tuple[str, ...] = ("TEAM_02",)) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo_dir), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "remote", "add", "origin", origin_url], check=True)
    targets_dir = repo_dir / "targets"
    targets_dir.mkdir(parents=True, exist_ok=True)
    for team_id in team_ids:
        src_card = REAL_TARGETS_DIR / f"{team_id}_TargetCard.json"
        shutil.copy2(src_card, targets_dir / src_card.name)
    return repo_dir


def _run_cli(
    args: list[str],
    *,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, str(CLI_SCRIPT), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
        check=False,
    )


def _sample_uri(
    *,
    term: str = "2027SP",
    course: str = "CHEM312L",
    team_id: str = "TEAM_02",
    seat_code: str = "SEAT_A",
    project_code: str = "PRJ-MF02",
    hmac8: str = "9f3a8c12",
) -> str:
    return f"cochem://bind/v1/{term}/{course}/{team_id}/{seat_code}/{project_code}/{hmac8}"


@pytest.mark.parametrize(
    ("seat_code", "expected_canonical"),
    [
        ("SEAT_L", "SEAT_L"),
        ("SEAT_A", "SEAT_A"),
        ("SEAT_B", "SEAT_B"),
        ("SEAT_C", "SEAT_C"),
        ("SEAT_A3", "SEAT_A3"),
        ("SEAT_B3", "SEAT_B3"),
        ("SEAT_L2", "SEAT_L"),
        ("SEAT_A2", "SEAT_A"),
    ],
)
def test_parse_binding_uri_and_seat_canonicalization(seat_code: str, expected_canonical: str) -> None:
    uri = _sample_uri(seat_code=seat_code)
    parsed = parse_binding_uri(uri)
    assert parsed.uri == uri
    assert parsed.term == "2027SP"
    assert parsed.course == "CHEM312L"
    assert parsed.team_id == "TEAM_02"
    assert parsed.seat_code == seat_code
    assert parsed.canonical_seat_code == expected_canonical
    assert canonical_cochem_base_seat(seat_code) == expected_canonical
    assert parsed.project_code == "PRJ-MF02"
    assert parsed.hmac8 == "9f3a8c12"


@pytest.mark.parametrize(
    "bad_uri",
    [
        "",
        "https://bind/v1/2027SP/CHEM312L/TEAM_02/SEAT_A/PRJ-MF02/9f3a8c12",
        "cochem://bind/v2/2027SP/CHEM312L/TEAM_02/SEAT_A/PRJ-MF02/9f3a8c12",
        "cochem://bind/v1/2027WI/CHEM312L/TEAM_02/SEAT_A/PRJ-MF02/9f3a8c12",
        "cochem://bind/v1/2027SP/chem312/TEAM_02/SEAT_A/PRJ-MF02/9f3a8c12",
        "cochem://bind/v1/2027SP/CHEM312L/TEAM_00/SEAT_A/PRJ-MF02/9f3a8c12",
        "cochem://bind/v1/2027SP/CHEM312L/TEAM_100/SEAT_A/PRJ-MF02/9f3a8c12",
        "cochem://bind/v1/2027SP/CHEM312L/TEAM_02/SEAT_Z/PRJ-MF02/9f3a8c12",
        "cochem://bind/v1/2027SP/CHEM312L/TEAM_02/SEAT_A/p/9f3a8c12",
        "cochem://bind/v1/2027SP/CHEM312L/TEAM_02/SEAT_A/PRJ-MF02/9F3A8C12",
        "cochem://bind/v1/2027SP/CHEM312L/TEAM_02/SEAT_A/PRJ-MF02/9f3a8c1",
        "cochem://bind/v1/2027SP/CHEM312L/TEAM_02/SEAT_A/PRJ-MF02/9f3a8c12/extra",
        "cochem://bind/v1/2027SP/CHEM312L/TEAM_02/SEAT_A/PRJ-MF02/9f3a8c12?foo=bar",
        "cochem://bind/v1/2027SP/CHEM312L/TEAM_02/SEAT_A/PRJ-MF02/9f3a8c12#frag",
        "cochem://bind/v1/2027SP/CHEM312L/TEAM_02/SEAT_A/PRJ MF02/9f3a8c12",
    ],
)
def test_parse_binding_uri_rejects_invalid_inputs(bad_uri: str) -> None:
    with pytest.raises(PortalBindingError):
        parse_binding_uri(bad_uri)


def test_hmac8_compute_and_verify() -> None:
    secret = "course-portal-signing-key-2027sp"
    tag = compute_binding_hmac8(
        secret,
        "2027SP",
        "CHEM312L",
        "TEAM_02",
        "SEAT_A2",
        "PRJ-MF02",
        "Alice-Chem",
    )
    assert len(tag) == 8
    assert tag == compute_binding_hmac8(
        secret,
        "2027SP",
        "CHEM312L",
        "TEAM_02",
        "SEAT_A2",
        "PRJ-MF02",
        "alice-chem",
    )
    binding = parse_binding_uri(_sample_uri(seat_code="SEAT_A2", hmac8=tag))
    assert verify_binding_hmac8(binding, secret, "alice-chem") is True
    assert verify_binding_hmac8(binding, secret, "ALICE-CHEM") is True
    assert verify_binding_hmac8(binding, "wrong-secret", "alice-chem") is False
    assert verify_binding_hmac8(binding, secret, "other-student") is False


@pytest.mark.parametrize(
    ("origin_url", "expected_owner", "expected_repo"),
    [
        ("https://github.com/alice-chem/CoChem-BASE.git", "alice-chem", "CoChem-BASE"),
        ("https://github.com/alice-chem/CoChem-BASE", "alice-chem", "CoChem-BASE"),
        ("https://github.com/alice-chem/CoChem-BASE/", "alice-chem", "CoChem-BASE"),
        ("git@github.com:alice-chem/CoChem-BASE.git", "alice-chem", "CoChem-BASE"),
        ("git@github.com:alice-chem/CoChem-BASE", "alice-chem", "CoChem-BASE"),
        ("ssh://git@github.com/alice-chem/CoChem-BASE.git", "alice-chem", "CoChem-BASE"),
    ],
)
def test_detect_git_origin_https_and_ssh(
    tmp_path: Path,
    origin_url: str,
    expected_owner: str,
    expected_repo: str,
) -> None:
    repo = _init_git_repo(tmp_path / "fork", origin_url)
    origin = detect_git_origin_owner_and_repo(repo)
    assert origin.owner == expected_owner
    assert origin.repo == expected_repo
    owner_unpacked, repo_unpacked = origin
    assert (owner_unpacked, repo_unpacked) == (expected_owner, expected_repo)


def test_detect_git_origin_rejects_upstream_and_bad_urls(tmp_path: Path) -> None:
    upstream = _init_git_repo(tmp_path / "upstream", "https://github.com/ProfJJK-CoChem/CoChem-BASE.git")
    with pytest.raises(PortalBindingError, match="fork CoChem-BASE"):
        detect_git_origin_owner_and_repo(upstream)
    allowed = detect_git_origin_owner_and_repo(upstream, allow_upstream=True)
    assert (allowed.owner, allowed.repo) == ("ProfJJK-CoChem", "CoChem-BASE")

    non_github = _init_git_repo(tmp_path / "gitlab", "https://gitlab.example.edu/alice/CoChem-BASE.git")
    with pytest.raises(PortalBindingError, match="GitHub repository"):
        detect_git_origin_owner_and_repo(non_github)

    cred_url = _init_git_repo(tmp_path / "cred", "https://alice:ghp_12345678901234567890@github.com/alice/CoChem-BASE.git")
    with pytest.raises(PortalBindingError, match="credentials"):
        detect_git_origin_owner_and_repo(cred_url)


def test_resolve_team_target_card_and_missing(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "repo", "https://github.com/alice-chem/CoChem-BASE.git", team_ids=("TEAM_02",))
    info = resolve_team_target_card(repo, "TEAM_02")
    assert info["team_id"] == "TEAM_02"
    assert info["target_name"] == "2,2-difluoroethyl formate"
    assert info["formula"] == "C3H4F2O2"
    assert info["relative_path"] == "targets/TEAM_02_TargetCard.json"
    assert info["canonical_smiles"] == "O=COCC(F)F"

    with pytest.raises(PortalBindingError, match="TEAM_09"):
        resolve_team_target_card(repo, "TEAM_09")
    with pytest.raises(PortalBindingError, match="Invalid team ID"):
        resolve_team_target_card(repo, "../TEAM_02")


def test_write_and_verify_binding_roundtrip_ssh_normalized(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "fork", "git@github.com:alice-chem/CoChem-BASE.git")
    secret = "unit-test-hmac-secret-2027"
    tag = compute_binding_hmac8(secret, "2027SP", "CHEM312L", "TEAM_02", "SEAT_L2", "PRJ-MF02", "alice-chem")
    binding = parse_binding_uri(_sample_uri(seat_code="SEAT_L2", hmac8=tag))
    out_path = write_project_binding(
        repo,
        binding,
        github_username="alice-chem",
        fork_url="git@github.com:alice-chem/CoChem-BASE.git",
    )
    assert out_path == (repo / BINDING_RELATIVE_PATH).resolve()
    raw = out_path.read_bytes()
    assert b"\r\n" not in raw
    assert raw.endswith(b"\n")
    saved = json.loads(raw.decode("utf-8"))
    assert saved["schema"] == SCHEMA_PROJECT_BINDING_V1
    assert saved["seat_code"] == "SEAT_L2"
    assert saved["canonical_seat_code"] == "SEAT_L"
    assert saved["fork_url"] == "https://github.com/alice-chem/CoChem-BASE"
    assert saved["repo_visibility"] == "public"
    assert saved["is_template_clone"] is False
    assert saved["target_name"] == "2,2-difluoroethyl formate"
    assert saved["target_formula"] == "C3H4F2O2"

    verified = load_and_verify_binding(repo, expected_hmac_secret=secret)
    assert verified["ok"] is True
    assert verified["hmac_verified"] is True
    assert verified["repo_policy"]["mode"] == "public_fork"
    assert verified["repo_policy"]["requires_mirror_app"] is False

    with pytest.raises(PortalBindingError, match="HMAC8"):
        load_and_verify_binding(repo, expected_hmac_secret="wrong-secret")

    subprocess.run(
        ["git", "-C", str(repo), "remote", "set-url", "origin", "https://github.com/bob-chem/CoChem-BASE.git"],
        check=True,
    )
    with pytest.raises(PortalBindingError, match="owner"):
        load_and_verify_binding(repo)


@pytest.mark.parametrize(
    ("bad_field", "bad_value"),
    [
        ("email", "student@cumberland.edu"),
        ("a_number", "A00123456"),
        ("student_id", "A00123456"),
        ("github_token", "ghp_0123456789abcdef0123456789abcdef"),
        ("target_name", "reach out to alice@cumberland.edu"),
        ("target_name", "student ID A00987654"),
        ("target_name", "github_pat_0123456789abcdef0123456789"),
        ("target_name", "-----BEGIN RSA PRIVATE KEY-----"),
    ],
)
def test_load_and_verify_binding_fails_closed_on_pii_or_secrets(
    tmp_path: Path,
    bad_field: str,
    bad_value: str,
) -> None:
    repo = _init_git_repo(tmp_path / "fork", "https://github.com/alice-chem/CoChem-BASE.git")
    binding = parse_binding_uri(_sample_uri())
    out_path = write_project_binding(repo, binding)
    data = json.loads(out_path.read_text(encoding="utf-8"))
    data[bad_field] = bad_value
    out_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    with pytest.raises(PortalBindingError, match="PII or secret"):
        load_and_verify_binding(repo)


def test_write_binding_rejects_pii_username_and_tampered_upstream_flag(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "fork", "https://github.com/alice-chem/CoChem-BASE.git")
    binding = parse_binding_uri(_sample_uri())
    with pytest.raises(PortalBindingError):
        write_project_binding(repo, binding, github_username="alice@cumberland.edu")
    with pytest.raises(PortalBindingError):
        write_project_binding(repo, binding, github_username="A00123456")
    with pytest.raises(PortalBindingError):
        write_project_binding(repo, binding, fork_url="https://ghp_0123456789abcdef0123456789@github.com/alice-chem/CoChem-BASE.git")

    upstream = _init_git_repo(tmp_path / "upstream", "https://github.com/ProfJJK-CoChem/CoChem-BASE.git")
    out_path = write_project_binding(upstream, binding, github_username="alice-chem", allow_upstream=True)
    assert out_path.is_file()
    with pytest.raises(PortalBindingError, match="upstream"):
        load_and_verify_binding(upstream)
    assert load_and_verify_binding(upstream, allow_upstream=True)["ok"] is True


def test_cli_end_to_end_bind_status_verify_target_card(tmp_path: Path) -> None:
    repo = _init_git_repo(
        tmp_path / "student_fork",
        "https://github.com/alice-chem/CoChem-BASE.git",
        team_ids=("TEAM_01", "TEAM_02"),
    )
    secret = "cli-hmac-secret-2027sp"
    tag = compute_binding_hmac8(secret, "2027SP", "CHEM312L", "TEAM_02", "SEAT_A2", "PRJ-MF02", "alice-chem")
    uri = _sample_uri(seat_code="SEAT_A2", hmac8=tag)

    unbound_status = _run_cli(["status", "--repo-root", str(repo), "--json"])
    assert unbound_status.returncode == 1
    assert json.loads(unbound_status.stdout)["ok"] is False

    bind_res = _run_cli(["bind", uri, "--repo-root", str(repo), "--json"])
    assert bind_res.returncode == 0, bind_res.stderr
    bind_payload = json.loads(bind_res.stdout)
    assert bind_payload["ok"] is True
    assert bind_payload["binding"]["canonical_seat_code"] == "SEAT_A"
    assert bind_payload["binding"]["schema"] == SCHEMA_PROJECT_BINDING_V1
    assert bind_payload["binding"]["repo_visibility"] == "public"
    assert bind_payload["binding"]["is_template_clone"] is False
    assert bind_payload["repo_policy"]["mode"] == "public_fork"
    assert bind_payload["repo_policy"]["requires_mirror_app"] is False

    status_res = _run_cli(["status", "--repo-root", str(repo)])
    assert status_res.returncode == 0, status_res.stderr
    assert "Portal Link Status: LINKED" in status_res.stdout
    assert "2,2-difluoroethyl formate" in status_res.stdout

    verify_ok = _run_cli(
        ["verify", "--repo-root", str(repo), "--hmac-secret-env", "TEST_COCHEM_HMAC", "--json"],
        extra_env={"TEST_COCHEM_HMAC": secret},
    )
    assert verify_ok.returncode == 0, verify_ok.stderr
    assert json.loads(verify_ok.stdout)["hmac_verified"] is True

    verify_bad = _run_cli(
        ["verify", "--repo-root", str(repo), "--hmac-secret-env", "TEST_COCHEM_HMAC", "--json"],
        extra_env={"TEST_COCHEM_HMAC": "wrong-key"},
    )
    assert verify_bad.returncode == 1
    assert json.loads(verify_bad.stdout)["ok"] is False

    card_res = _run_cli(["target-card", "--repo-root", str(repo), "--json"])
    assert card_res.returncode == 0, card_res.stderr
    card_payload = json.loads(card_res.stdout)
    assert card_payload["target_card"]["target_name"] == "2,2-difluoroethyl formate"
    assert card_payload["target_card"]["formula"] == "C3H4F2O2"

    team1_res = _run_cli(["target-card", "--repo-root", str(repo), "--team-id", "TEAM_01", "--json"])
    assert team1_res.returncode == 0, team1_res.stderr
    assert json.loads(team1_res.stdout)["target_card"]["team_id"] == "TEAM_01"

    upstream = _init_git_repo(tmp_path / "inst_upstream", "https://github.com/ProfJJK-CoChem/CoChem-BASE.git")
    rejected = _run_cli(["bind", uri, "--repo-root", str(upstream)])
    assert rejected.returncode == 1
    assert "fork CoChem-BASE" in rejected.stderr

    allowed = _run_cli(
        ["bind", uri, "--repo-root", str(upstream), "--github-user", "alice-chem", "--allow-upstream"]
    )
    assert allowed.returncode == 0, allowed.stderr
    verify_inst = _run_cli(["verify", "--repo-root", str(upstream), "--allow-upstream"])
    assert verify_inst.returncode == 0, verify_inst.stderr


@pytest.mark.parametrize("course_code", ["CHEM312", "CHEM312L"])
def test_ruling_1a_chem312_and_312l_enforce_public_fork_and_reject_private_or_renamed(
    tmp_path: Path,
    course_code: str,
) -> None:
    policy = course_repo_policy(course_code)
    assert policy.mode == "public_fork"
    assert policy.default_visibility == "public"
    assert policy.default_is_template_clone is False
    assert policy.require_public_fork is True
    assert policy.required_repo_name == CANONICAL_PUBLIC_FORK_REPO_NAME
    assert policy.requires_mirror_app is False

    public_fork = _init_git_repo(
        tmp_path / f"{course_code}_public_fork",
        "https://github.com/alice-chem/CoChem-BASE.git",
        team_ids=("TEAM_02",),
    )
    uri = _sample_uri(course=course_code, team_id="TEAM_02", seat_code="SEAT_A")
    binding = parse_binding_uri(uri)

    # Reject private visibility and template clone via Python API
    with pytest.raises(PortalBindingError, match="Personal Public Fork"):
        write_project_binding(public_fork, binding, repo_visibility="private")
    with pytest.raises(PortalBindingError, match="is_template_clone=False"):
        write_project_binding(public_fork, binding, is_template_clone=True)
    assert not (public_fork / BINDING_RELATIVE_PATH).exists()

    # Reject private visibility and --template-clone via CLI
    cli_priv = _run_cli(["bind", uri, "--repo-root", str(public_fork), "--repo-visibility", "private", "--json"])
    assert cli_priv.returncode == 1
    priv_err = json.loads(cli_priv.stdout)["error"]
    assert "Personal Public Fork" in priv_err
    assert "$0" in priv_err
    assert "CHEM490" in priv_err

    cli_tmpl = _run_cli(["bind", uri, "--repo-root", str(public_fork), "--template-clone", "--json"])
    assert cli_tmpl.returncode == 1
    assert "Personal Public Fork" in json.loads(cli_tmpl.stdout)["error"]

    # Reject non-CoChem-BASE repository name for CHEM312 / CHEM312L
    renamed_repo = _init_git_repo(
        tmp_path / f"{course_code}_renamed",
        "https://github.com/alice-chem/chem312-private-lab.git",
        team_ids=("TEAM_02",),
    )
    with pytest.raises(PortalBindingError, match="CoChem-BASE"):
        write_project_binding(renamed_repo, binding)
    cli_renamed = _run_cli(["bind", uri, "--repo-root", str(renamed_repo), "--json"])
    assert cli_renamed.returncode == 1
    assert "CoChem-BASE" in json.loads(cli_renamed.stdout)["error"]

    # Default bind succeeds as Personal Public Fork (CoChem-BASE, zero mirror App)
    cli_ok = _run_cli(["bind", uri, "--repo-root", str(public_fork), "--json"])
    assert cli_ok.returncode == 0, cli_ok.stderr
    payload = json.loads(cli_ok.stdout)
    assert payload["binding"]["repo_visibility"] == "public"
    assert payload["binding"]["is_template_clone"] is False
    assert payload["binding"]["repo_name"] == "CoChem-BASE"
    assert payload["repo_policy"]["requires_mirror_app"] is False

    # Tampering saved CHEM312/312L binding to private fails load_and_verify_binding & CLI verify
    bpath = public_fork / BINDING_RELATIVE_PATH
    tampered = json.loads(bpath.read_text(encoding="utf-8"))
    tampered["repo_visibility"] = "private"
    bpath.write_text(json.dumps(tampered, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    with pytest.raises(PortalBindingError, match="Personal Public Fork"):
        load_and_verify_binding(public_fork)
    verify_fail = _run_cli(["verify", "--repo-root", str(public_fork), "--json"])
    assert verify_fail.returncode == 1
    assert "Personal Public Fork" in json.loads(verify_fail.stdout)["error"]


def test_ruling_1a_chem490_preserves_private_template_and_arbitrary_repo_name(tmp_path: Path) -> None:
    policy = course_repo_policy("CHEM490")
    assert policy.mode == "private_template"
    assert policy.default_visibility == "private"
    assert policy.default_is_template_clone is True
    assert policy.require_public_fork is False
    assert policy.required_repo_name is None
    assert policy.requires_mirror_app is True

    repo = _init_git_repo(
        tmp_path / "chem490_private_research",
        "https://github.com/alice-chem/chem490-capstone-private.git",
        team_ids=("TEAM_02",),
    )
    secret = "chem490-private-secret-2027"
    tag = compute_binding_hmac8(secret, "2027SP", "CHEM490", "TEAM_02", "SEAT_L", "PRJ-R490", "alice-chem")
    uri = _sample_uri(course="CHEM490", team_id="TEAM_02", seat_code="SEAT_L", project_code="PRJ-R490", hmac8=tag)

    cli_bind = _run_cli(["bind", uri, "--repo-root", str(repo), "--json"])
    assert cli_bind.returncode == 0, cli_bind.stderr
    bind_payload = json.loads(cli_bind.stdout)
    assert bind_payload["ok"] is True
    assert bind_payload["binding"]["course"] == "CHEM490"
    assert bind_payload["binding"]["repo_name"] == "chem490-capstone-private"
    assert bind_payload["binding"]["repo_visibility"] == "private"
    assert bind_payload["binding"]["is_template_clone"] is True
    assert bind_payload["repo_policy"]["mode"] == "private_template"
    assert bind_payload["repo_policy"]["requires_mirror_app"] is True

    cli_verify = _run_cli(
        ["verify", "--repo-root", str(repo), "--hmac-secret-env", "TEST_CHEM490_HMAC", "--json"],
        extra_env={"TEST_CHEM490_HMAC": secret},
    )
    assert cli_verify.returncode == 0, cli_verify.stderr
    verify_payload = json.loads(cli_verify.stdout)
    assert verify_payload["ok"] is True
    assert verify_payload["hmac_verified"] is True
    assert verify_payload["repo_policy"]["requires_mirror_app"] is True

    # Explicit --repo-visibility private --template-clone also succeeds cleanly for CHEM490
    cli_explicit = _run_cli(
        ["bind", uri, "--repo-root", str(repo), "--repo-visibility", "private", "--template-clone", "--json"]
    )
    assert cli_explicit.returncode == 0, cli_explicit.stderr
    assert json.loads(cli_explicit.stdout)["binding"]["is_template_clone"] is True
