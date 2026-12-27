"""Zero-mock v2 verification suite for Ruling 1a course-scoped binding (CHEM312/312L
Personal Public 4-Fork vs CHEM490 Private Template), #cureBind=, unified 1-step course
catalog, offline TEAM_01..06 dossiers, and CLI helpers."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
CLI_SCRIPT = REPO_ROOT / "scripts" / "cochem_portal_link.py"
REAL_TARGETS_DIR = REPO_ROOT / "targets"
REAL_DOSSIERS_DIR = REPO_ROOT / "dossiers"
REAL_EXAMPLES_DIR = REPO_ROOT / "examples" / "student_inputs"

if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from cochem_base import course_loader
from cochem_base.portal_binding import (
    ALLOWED_BINDING_KEYS,
    BINDING_RELATIVE_PATH,
    SCHEMA_PROJECT_BINDING_V1,
    SCHEMA_TEAM_DOSSIER_MANIFEST_V1,
    PortalBindingError,
    assert_zero_pii_and_secrets,
    compute_binding_hmac8,
    detect_git_origin_owner_and_repo,
    extract_binding_uri,
    load_and_verify_binding,
    load_binding_file,
    parse_binding_uri,
    resolve_team_dossier,
    write_project_binding,
)


def _sample_uri(
    *,
    term: str = "2027SP",
    course: str = "CHEM312",
    team_id: str = "TEAM_03",
    seat_code: str = "SEAT_A",
    project_code: str = "PRJ-TFE03",
    hmac8: str = "a1b2c3d4",
) -> str:
    return f"cochem://bind/v1/{term}/{course}/{team_id}/{seat_code}/{project_code}/{hmac8}"


def _encode_cure_bind_link(
    uri: str,
    *,
    base_url: str = "https://script.google.com/a/macros/cumberland.edu/s/AKfycb_test_portal/exec",
    strip_padding: bool = True,
    extra_fragment: str = "",
) -> str:
    encoded = base64.urlsafe_b64encode(uri.encode("utf-8")).decode("ascii")
    if strip_padding:
        encoded = encoded.rstrip("=")
    frag = f"cureBind={encoded}"
    if extra_fragment:
        frag = f"{extra_fragment}&{frag}"
    return f"{base_url}#{frag}"


def _init_private_template_repo(
    repo_dir: Path,
    origin_url: str,
    *,
    team_ids: tuple[str, ...] = ("TEAM_01", "TEAM_03", "TEAM_05"),
    include_dossiers: bool = True,
    include_examples: bool = True,
) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo_dir), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "remote", "add", "origin", origin_url], check=True)

    targets_dir = repo_dir / "targets"
    targets_dir.mkdir(parents=True, exist_ok=True)
    for team_id in team_ids:
        src_card = REAL_TARGETS_DIR / f"{team_id}_TargetCard.json"
        shutil.copy2(src_card, targets_dir / src_card.name)

    if include_dossiers:
        dossiers_dir = repo_dir / "dossiers"
        dossiers_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REAL_DOSSIERS_DIR / "manifest.json", dossiers_dir / "manifest.json")
        for team_id in team_ids:
            src_dossier = REAL_DOSSIERS_DIR / f"{team_id}_Research_Dossier.md"
            shutil.copy2(src_dossier, dossiers_dir / src_dossier.name)

    if include_examples:
        ex_dir = repo_dir / "examples" / "student_inputs"
        ex_dir.mkdir(parents=True, exist_ok=True)
        for team_id in team_ids:
            num = int(team_id.split("_")[1])
            for xyz in sorted(REAL_EXAMPLES_DIR.glob(f"chem312_team{num}_*.xyz")):
                shutil.copy2(xyz, ex_dir / xyz.name)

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


def test_cure_bind_fragment_decoding_and_canonicalization() -> None:
    raw_uri = _sample_uri(team_id="TEAM_04", seat_code="SEAT_L2", project_code="PRJ-EC04")
    link_unpadded = _encode_cure_bind_link(raw_uri, strip_padding=True)
    link_padded = _encode_cure_bind_link(raw_uri, strip_padding=False, extra_fragment="tab=1")

    assert extract_binding_uri(link_unpadded) == raw_uri
    assert extract_binding_uri(link_padded) == raw_uri
    assert extract_binding_uri(raw_uri) == raw_uri

    parsed = parse_binding_uri(link_unpadded)
    assert parsed.uri == raw_uri
    assert parsed.team_id == "TEAM_04"
    assert parsed.seat_code == "SEAT_L2"
    assert parsed.canonical_seat_code == "SEAT_L"
    assert parsed.project_code == "PRJ-EC04"


@pytest.mark.parametrize(
    "bad_link",
    [
        # Query parameters (?token=, ?session=, generic query) rejected fail-closed
        "https://script.google.com/a/macros/cumberland.edu/s/demo/exec?token=abc123#cureBind="
        + base64.urlsafe_b64encode(_sample_uri().encode()).decode().rstrip("="),
        "https://script.google.com/a/macros/cumberland.edu/s/demo/exec?session=xyz987#cureBind="
        + base64.urlsafe_b64encode(_sample_uri().encode()).decode().rstrip("="),
        "https://portal.example.edu/exec?foo=bar#cureBind="
        + base64.urlsafe_b64encode(_sample_uri().encode()).decode().rstrip("="),
        # Drive and Docs hosts rejected fail-closed
        "https://drive.google.com/file/d/1234567890/view#cureBind="
        + base64.urlsafe_b64encode(_sample_uri().encode()).decode().rstrip("="),
        "https://docs.google.com/document/d/1234567890/edit#cureBind="
        + base64.urlsafe_b64encode(_sample_uri().encode()).decode().rstrip("="),
        "https://sub.drive.google.com/exec#cureBind="
        + base64.urlsafe_b64encode(_sample_uri().encode()).decode().rstrip("="),
        # Forbidden secret keys in fragment
        "https://script.google.com/a/macros/cumberland.edu/s/demo/exec#token=secret&cureBind="
        + base64.urlsafe_b64encode(_sample_uri().encode()).decode().rstrip("="),
        "https://script.google.com/a/macros/cumberland.edu/s/demo/exec#session=s123&cureBind="
        + base64.urlsafe_b64encode(_sample_uri().encode()).decode().rstrip("="),
        # Non-HTTPS scheme
        "http://portal.example.edu/exec#cureBind="
        + base64.urlsafe_b64encode(_sample_uri().encode()).decode().rstrip("="),
        # PII / token inside URL or decoded payload
        "https://portal.example.edu/student@cumberland.edu#cureBind="
        + base64.urlsafe_b64encode(_sample_uri().encode()).decode().rstrip("="),
        "https://portal.example.edu/A00123456#cureBind="
        + base64.urlsafe_b64encode(_sample_uri().encode()).decode().rstrip("="),
        "https://portal.example.edu/exec#cureBind="
        + base64.urlsafe_b64encode(b"https://drive.google.com/file/d/123").decode().rstrip("="),
        "https://portal.example.edu/exec#cureBind=!!!not-base64!!!",
        "cochem://bind/v1/2027SP/CHEM312/TEAM_03/SEAT_A/PRJ-TFE03/a1b2c3d4?token=abc",
        "cochem://bind/v1/2027SP/CHEM312/TEAM_03/SEAT_A/PRJ-TFE03/a1b2c3d4?session=abc",
    ],
)
def test_rejects_tokens_sessions_drive_docs_and_pii_links(bad_link: str) -> None:
    with pytest.raises(PortalBindingError):
        parse_binding_uri(bad_link)


@pytest.mark.parametrize(
    ("origin_url", "expected_owner", "expected_repo"),
    [
        ("https://github.com/alice-chem/my-chem490-private.git", "alice-chem", "my-chem490-private"),
        ("https://github.com/alice-chem/org2-research-2027", "alice-chem", "org2-research-2027"),
        ("git@github.com:bob-lab/private_template_clone.git", "bob-lab", "private_template_clone"),
        ("ssh://git@github.com/carol99/chem490.team05.git", "carol99", "chem490.team05"),
    ],
)
def test_private_template_arbitrary_repo_names_bind_and_verify(
    tmp_path: Path,
    origin_url: str,
    expected_owner: str,
    expected_repo: str,
) -> None:
    """Ruling 1a: CHEM490 preserves Private Template + cochem-cure-mirror App with arbitrary repo names."""
    repo = _init_private_template_repo(tmp_path / expected_repo, origin_url, team_ids=("TEAM_03",))
    origin = detect_git_origin_owner_and_repo(repo)
    assert (origin.owner, origin.repo) == (expected_owner, expected_repo)

    secret = "v2-template-clone-secret"
    tag = compute_binding_hmac8(
        secret, "2027SP", "CHEM490", "TEAM_03", "SEAT_A", "PRJ-TFE03", expected_owner
    )
    raw_uri = _sample_uri(course="CHEM490", team_id="TEAM_03", hmac8=tag)
    portal_link = _encode_cure_bind_link(raw_uri)

    binding = parse_binding_uri(portal_link)
    out_path = write_project_binding(repo, binding)
    raw_bytes = out_path.read_bytes()
    assert b"\r" not in raw_bytes
    assert raw_bytes.endswith(b"\n")

    saved = load_binding_file(repo)
    assert set(saved).issubset(ALLOWED_BINDING_KEYS)
    assert saved["schema"] == SCHEMA_PROJECT_BINDING_V1
    assert saved["binding_uri"] == raw_uri
    assert saved["course"] == "CHEM490"
    assert saved["repo_owner"] == expected_owner
    assert saved["repo_name"] == expected_repo
    assert saved["fork_url"] == f"https://github.com/{expected_owner}/{expected_repo}"
    assert saved["repo_visibility"] == "private"
    assert saved["is_template_clone"] is True
    assert saved["dossier_path"] == "dossiers/TEAM_03_Research_Dossier.md"

    verified = load_and_verify_binding(repo, expected_hmac_secret=secret)
    assert verified["ok"] is True
    assert verified["hmac_verified"] is True
    assert verified["repo_policy"]["mode"] == "private_template"
    assert verified["repo_policy"]["requires_mirror_app"] is True
    assert verified["dossier"] is not None
    assert verified["dossier"]["relative_path"] == "dossiers/TEAM_03_Research_Dossier.md"
    assert verified["dossier"]["starter_xyz_relative_path"] == (
        "examples/student_inputs/chem312_team3_trifluoroethyl_formate.xyz"
    )


@pytest.mark.parametrize("course_code", ["CHEM312", "CHEM312L"])
def test_chem312_and_312l_public_4fork_bind_verify_and_private_rejection(
    tmp_path: Path,
    course_code: str,
) -> None:
    """Ruling 1a: CHEM312/CHEM312L default to and enforce Personal Public Fork (CoChem-BASE)."""
    public_fork = _init_private_template_repo(
        tmp_path / f"{course_code}_CoChem_BASE",
        "https://github.com/alice-chem/CoChem-BASE.git",
        team_ids=("TEAM_03",),
    )
    secret = "v2-public-fork-secret"
    tag = compute_binding_hmac8(
        secret, "2027SP", course_code, "TEAM_03", "SEAT_A", "PRJ-TFE03", "alice-chem"
    )
    raw_uri = _sample_uri(course=course_code, team_id="TEAM_03", hmac8=tag)
    portal_link = _encode_cure_bind_link(raw_uri)
    binding = parse_binding_uri(portal_link)

    # Private repo and template clone explicitly rejected for CHEM312 / CHEM312L
    with pytest.raises(PortalBindingError, match="Personal Public Fork"):
        write_project_binding(public_fork, binding, repo_visibility="private")
    with pytest.raises(PortalBindingError, match="is_template_clone=False"):
        write_project_binding(public_fork, binding, is_template_clone=True)

    # Renamed non-CoChem-BASE repo rejected for CHEM312 / CHEM312L
    renamed = _init_private_template_repo(
        tmp_path / f"{course_code}_renamed",
        "https://github.com/alice-chem/chem312-private-lab.git",
        team_ids=("TEAM_03",),
    )
    with pytest.raises(PortalBindingError, match="CoChem-BASE"):
        write_project_binding(renamed, binding)

    # Valid Personal Public Fork binds and verifies cleanly
    out_path = write_project_binding(public_fork, binding)
    assert b"\r" not in out_path.read_bytes()
    saved = load_binding_file(public_fork)
    assert saved["course"] == course_code
    assert saved["repo_name"] == "CoChem-BASE"
    assert saved["repo_visibility"] == "public"
    assert saved["is_template_clone"] is False
    assert saved["dossier_path"] == "dossiers/TEAM_03_Research_Dossier.md"

    verified = load_and_verify_binding(public_fork, expected_hmac_secret=secret)
    assert verified["ok"] is True
    assert verified["hmac_verified"] is True
    assert verified["repo_policy"]["mode"] == "public_fork"
    assert verified["repo_policy"]["requires_mirror_app"] is False


def test_upstream_profjjk_still_hard_rejected_for_arbitrary_repo_name(tmp_path: Path) -> None:
    upstream = _init_private_template_repo(
        tmp_path / "upstream_any",
        "https://github.com/ProfJJK-CoChem/custom-repo-name.git",
        team_ids=("TEAM_01",),
    )
    with pytest.raises(PortalBindingError, match="ProfJJK-CoChem"):
        detect_git_origin_owner_and_repo(upstream)
    allowed = detect_git_origin_owner_and_repo(upstream, allow_upstream=True)
    assert (allowed.owner, allowed.repo) == ("ProfJJK-CoChem", "custom-repo-name")


def test_legacy_v1_binding_file_without_new_optional_keys_remains_valid(tmp_path: Path) -> None:
    repo = _init_private_template_repo(
        tmp_path / "legacy_v1",
        "https://github.com/alice-chem/CoChem-BASE.git",
        team_ids=("TEAM_01",),
        include_dossiers=False,
    )
    binding = parse_binding_uri(_sample_uri(team_id="TEAM_01", project_code="PRJ-PF01"))
    out_path = write_project_binding(repo, binding)
    data = json.loads(out_path.read_text(encoding="utf-8"))
    for opt_key in ("repo_visibility", "is_template_clone", "dossier_path"):
        data.pop(opt_key, None)
    out_path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")

    verified = load_and_verify_binding(repo)
    assert verified["ok"] is True
    assert verified["dossier"] is None


def test_canonical_ui_courses_and_normalize_course_selection() -> None:
    assert course_loader.CANONICAL_UI_COURSES == (
        ("No course \u2014 independent research or general calculations", "NONE"),
        ("CHEM 312 \u2014 Organic Chemistry II & CURE Lab", "CHEM312"),
        ("CHEM 410 \u2014 Physical Chemistry I", "CHEM410"),
        ("CHEM 411 \u2014 Physical Chemistry II", "CHEM411"),
        ("CHEM 490 \u2014 Independent Research", "CHEM490"),
    )

    none_inputs = [
        None,
        "",
        "   ",
        "None",
        "NONE",
        "No course",
        "No course \u2014 independent research or general calculations",
    ]
    for raw in none_inputs:
        assert course_loader.normalize_course_selection(raw) is None, raw

    cases = [
        ("312", "CHEM312"),
        ("CHEM 312", "CHEM312"),
        ("CHEM312", "CHEM312"),
        ("313", "CHEM312"),
        ("CHEM 313", "CHEM312"),
        ("CHEM313", "CHEM312"),
        ("chem 313", "CHEM312"),
        ("CHEM 312 \u2014 Organic Chemistry II & CURE Lab", "CHEM312"),
        ("410", "CHEM410"),
        ("CHEM 410", "CHEM410"),
        ("CHEM410", "CHEM410"),
        ("411", "CHEM411"),
        ("CHEM 411", "CHEM411"),
        ("CHEM411", "CHEM411"),
        ("490", "CHEM490"),
        ("CHEM 490", "CHEM490"),
        ("CHEM490", "CHEM490"),
        ("CHEM311", "CHEM311"),
        ("CHEM495", "CHEM495"),
    ]
    for raw, expected in cases:
        assert course_loader.normalize_course_selection(raw) == expected, raw

    with pytest.raises(ValueError):
        course_loader.normalize_course_selection("../CHEM312")
    with pytest.raises(ValueError):
        course_loader.normalize_course_selection("not a real course")


def test_course_mode_state_persists_redacted_dossier_link_and_team_id(tmp_path: Path) -> None:
    art_dir = tmp_path / "artifacts"
    raw_uri = _sample_uri(team_id="TEAM_05", seat_code="SEAT_B", project_code="PRJ-PC05")
    portal_link = _encode_cure_bind_link(raw_uri)

    state_path = course_loader.save_course_mode_state(
        True,
        "CHEM 313",
        artifact_dir=art_dir,
        target_dossier_link=portal_link,
    )
    raw_bytes = state_path.read_bytes()
    assert b"\r" not in raw_bytes
    assert b"script.google.com" not in raw_bytes
    assert b"#cureBind=" not in raw_bytes

    loaded = course_loader.load_course_mode_state(artifact_dir=art_dir)
    assert loaded["is_course"] is True
    assert loaded["selected_course_id"] == "CHEM312"
    assert loaded["target_dossier_link"] == raw_uri
    assert loaded["team_id"] == "TEAM_05"

    # Mismatched team_id fails closed
    with pytest.raises(ValueError, match="does not match"):
        course_loader.save_course_mode_state(
            True,
            "CHEM312",
            artifact_dir=art_dir,
            target_dossier_link=portal_link,
            team_id="TEAM_01",
        )

    # Query token / Drive URL / PII rejected fail-closed
    bad_links = [
        "https://script.google.com/exec?token=xyz#cureBind="
        + base64.urlsafe_b64encode(raw_uri.encode()).decode().rstrip("="),
        "https://drive.google.com/file/d/abc/view#cureBind="
        + base64.urlsafe_b64encode(raw_uri.encode()).decode().rstrip("="),
        "https://docs.google.com/document/d/abc/edit#cureBind="
        + base64.urlsafe_b64encode(raw_uri.encode()).decode().rstrip("="),
    ]
    for bad in bad_links:
        with pytest.raises(PortalBindingError):
            course_loader.save_course_mode_state(
                True,
                "CHEM312",
                artifact_dir=art_dir,
                target_dossier_link=bad,
            )

    # Switching back to research clears course, link, and team_id
    course_loader.save_course_mode_state(False, None, artifact_dir=art_dir)
    cleared = course_loader.load_course_mode_state(artifact_dir=art_dir)
    assert cleared["is_course"] is False
    assert cleared["selected_course_id"] is None
    assert cleared["target_dossier_link"] is None
    assert cleared["team_id"] is None


def test_all_six_bundled_dossiers_manifest_consensus_and_starter_xyz() -> None:
    manifest_path = REAL_DOSSIERS_DIR / "manifest.json"
    assert manifest_path.is_file()
    assert b"\r" not in manifest_path.read_bytes()

    # Guard 4: NO 'Student' in dossier filenames
    for path in REAL_DOSSIERS_DIR.iterdir():
        assert "student" not in path.name.lower(), f"Forbidden filename token in {path.name}"

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["schema"] == SCHEMA_TEAM_DOSSIER_MANIFEST_V1
    assert_zero_pii_and_secrets(manifest)
    teams = manifest["teams"]
    assert sorted(teams.keys()) == [f"TEAM_0{i}" for i in range(1, 7)]

    expected_xyz = {
        "TEAM_01": "examples/student_inputs/chem312_team1_propargyl_formate.xyz",
        "TEAM_02": "examples/student_inputs/chem312_team2_difluoroethyl_formate.xyz",
        "TEAM_03": "examples/student_inputs/chem312_team3_trifluoroethyl_formate.xyz",
        "TEAM_04": "examples/student_inputs/chem312_team4_ethylene_carbonate.xyz",
        "TEAM_05": "examples/student_inputs/chem312_team5_propylene_carbonate.xyz",
        "TEAM_06": "examples/student_inputs/chem312_team6_ethyl_methyl_carbonate.xyz",
    }

    for team_id, expected_xyz_rel in expected_xyz.items():
        entry = teams[team_id]
        dossier_file = REPO_ROOT / entry["dossier_rel_path"]
        assert dossier_file.is_file()
        raw_bytes = dossier_file.read_bytes()
        assert b"\r" not in raw_bytes
        assert hashlib.sha256(raw_bytes).hexdigest() == entry["sha256"]

        target_file = REPO_ROOT / entry["target_card_rel_path"]
        assert target_file.is_file()
        card = json.loads(target_file.read_text(encoding="utf-8"))
        assert entry["iupac_name"] == card["iupac_name"]
        assert entry["hill_formula"] == card["monomer_guardrails"]["hill_formula"]
        assert entry["canonical_smiles"] == card["monomer_guardrails"]["canonical_smiles"]

        assert entry["starter_xyz_rel_path"] == expected_xyz_rel
        assert (REPO_ROOT / expected_xyz_rel).is_file()
        assert entry["consensus_url"].startswith("https://consensus.app/search/")

        resolved = resolve_team_dossier(REPO_ROOT, team_id)
        for req_key in (
            "team_id",
            "relative_path",
            "title",
            "consensus_url",
            "target_card",
            "starter_xyz_relative_path",
            "markdown",
        ):
            assert req_key in resolved
        assert resolved["team_id"] == team_id
        assert resolved["relative_path"] == entry["dossier_rel_path"]
        assert resolved["consensus_url"] == entry["consensus_url"]
        assert resolved["starter_xyz_relative_path"] == expected_xyz_rel
        assert resolved["target_card"]["iupac_name"] == entry["iupac_name"]
        assert resolved["title"].startswith(f"Team {team_id.split('_')[1]}")


def test_cli_bind_cure_bind_dossier_subcommand_and_313_alias(tmp_path: Path) -> None:
    repo = _init_private_template_repo(
        tmp_path / "public_4fork",
        "https://github.com/alice-chem/CoChem-BASE.git",
        team_ids=("TEAM_01", "TEAM_03", "TEAM_05"),
    )
    raw_uri = _sample_uri(team_id="TEAM_03", seat_code="SEAT_B3", project_code="PRJ-TFE03")
    portal_link = _encode_cure_bind_link(raw_uri)

    # Ruling 1a: CHEM312 rejects --repo-visibility private on CLI
    priv_reject = _run_cli([
        "bind",
        portal_link,
        "--repo-root",
        str(repo),
        "--repo-visibility",
        "private",
        "--json",
    ])
    assert priv_reject.returncode == 1
    assert json.loads(priv_reject.stdout)["ok"] is False
    assert "Personal Public Fork" in json.loads(priv_reject.stdout)["error"]

    bind_res = _run_cli([
        "bind",
        portal_link,
        "--repo-root",
        str(repo),
        "--course",
        "313",
        "--json",
    ])
    assert bind_res.returncode == 0, bind_res.stderr
    bind_payload = json.loads(bind_res.stdout)
    assert bind_payload["ok"] is True
    assert bind_payload["course_selection"] == "CHEM312"
    assert bind_payload["binding"]["binding_uri"] == raw_uri
    assert bind_payload["binding"]["repo_name"] == "CoChem-BASE"
    assert bind_payload["binding"]["repo_visibility"] == "public"
    assert bind_payload["binding"]["is_template_clone"] is False
    assert bind_payload["repo_policy"]["mode"] == "public_fork"
    assert bind_payload["repo_policy"]["requires_mirror_app"] is False
    assert bind_payload["binding"]["dossier_path"] == "dossiers/TEAM_03_Research_Dossier.md"

    # Ruling 1a: CHEM490 CLI bind preserves Private Template + arbitrary repo name
    repo_490 = _init_private_template_repo(
        tmp_path / "chem490_private_clone",
        "https://github.com/alice-chem/chem490-private-lab.git",
        team_ids=("TEAM_03",),
    )
    uri_490 = _sample_uri(course="CHEM490", team_id="TEAM_03", seat_code="SEAT_L", project_code="PRJ-R490")
    bind_490 = _run_cli([
        "bind",
        _encode_cure_bind_link(uri_490),
        "--repo-root",
        str(repo_490),
        "--course",
        "CHEM 490",
        "--json",
    ])
    assert bind_490.returncode == 0, bind_490.stderr
    payload_490 = json.loads(bind_490.stdout)
    assert payload_490["ok"] is True
    assert payload_490["course_selection"] == "CHEM490"
    assert payload_490["binding"]["repo_name"] == "chem490-private-lab"
    assert payload_490["binding"]["repo_visibility"] == "private"
    assert payload_490["binding"]["is_template_clone"] is True
    assert payload_490["repo_policy"]["mode"] == "private_template"
    assert payload_490["repo_policy"]["requires_mirror_app"] is True

    # dossier subcommand uses bound TEAM_03 by default
    dossier_res = _run_cli(["dossier", "--repo-root", str(repo), "--course", "CHEM 313", "--json"])
    assert dossier_res.returncode == 0, dossier_res.stderr
    dossier_payload = json.loads(dossier_res.stdout)
    assert dossier_payload["ok"] is True
    assert dossier_payload["course_selection"] == "CHEM312"
    assert dossier_payload["dossier"]["team_id"] == "TEAM_03"
    assert dossier_payload["dossier"]["consensus_url"].startswith("https://consensus.app/search/")
    assert dossier_payload["dossier"]["starter_xyz_relative_path"] == (
        "examples/student_inputs/chem312_team3_trifluoroethyl_formate.xyz"
    )

    # dossier subcommand with explicit --team-id and text output
    dossier_txt = _run_cli(["dossier", "--repo-root", str(repo), "--team-id", "TEAM_05"])
    assert dossier_txt.returncode == 0, dossier_txt.stderr
    assert "Research Dossier for TEAM_05" in dossier_txt.stdout
    assert "https://consensus.app/search/" in dossier_txt.stdout
    assert "chem312_team5_propylene_carbonate.xyz" in dossier_txt.stdout

    # CLI rejects ?token= and drive.google.com fail-closed
    bad_tok = _run_cli([
        "bind",
        "https://script.google.com/exec?token=leak#cureBind="
        + base64.urlsafe_b64encode(raw_uri.encode()).decode().rstrip("="),
        "--repo-root",
        str(repo),
        "--json",
    ])
    assert bad_tok.returncode == 1
    assert json.loads(bad_tok.stdout)["ok"] is False

    bad_drive = _run_cli([
        "bind",
        "https://drive.google.com/file/d/abc/view#cureBind="
        + base64.urlsafe_b64encode(raw_uri.encode()).decode().rstrip("="),
        "--repo-root",
        str(repo),
        "--json",
    ])
    assert bad_drive.returncode == 1
    assert json.loads(bad_drive.stdout)["ok"] is False


def test_va6_round1_regressions_course_cli_underscore_pii_and_malformed_url(tmp_path: Path) -> None:
    # 1. Underscore-prefixed A-numbers and SSNs must be rejected fail-closed
    for bad_val in ("chem312_A00123456", "STU_A00123456", "prefix_a12345678_suffix", "id_123-45-6789"):
        with pytest.raises(PortalBindingError, match="PII or secret"):
            assert_zero_pii_and_secrets({"field": bad_val})
    with pytest.raises(PortalBindingError):
        parse_binding_uri(
            "https://portal.example.edu/chem312_A00123456#cureBind="
            + base64.urlsafe_b64encode(_sample_uri().encode()).decode().rstrip("=")
        )

    # 2. Malformed bracketed IPv6 URL raises clean PortalBindingError (not raw ValueError)
    with pytest.raises(PortalBindingError, match="Malformed"):
        parse_binding_uri(
            "https://[abc#cureBind="
            + base64.urlsafe_b64encode(_sample_uri().encode()).decode().rstrip("=")
        )

    # 3. course_loader CLI --target-dossier-link, --team-id, --course NONE, and ?token= rejection
    art_dir = tmp_path / "cli_artifacts"
    raw_uri = _sample_uri(team_id="TEAM_04", seat_code="SEAT_A", project_code="PRJ-EC04")
    portal_link = _encode_cure_bind_link(raw_uri)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC_ROOT)
    env["COCHEM_ARTIFACT_DIR"] = str(art_dir)

    # Non-interactive --target-dossier-link alone (must NOT enter interactive prompt)
    proc_link = subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "cochem_base.course_loader",
            "--target-dossier-link",
            portal_link,
            "--json",
        ],
        input="",
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert proc_link.returncode == 0, proc_link.stdout + proc_link.stderr
    link_data = json.loads(proc_link.stdout)
    assert link_data["ok"] is True
    assert link_data["state"]["is_course"] is True
    assert link_data["state"]["target_dossier_link"] == raw_uri
    assert link_data["state"]["team_id"] == "TEAM_04"

    # Non-interactive --team-id alone (must NOT enter interactive prompt)
    art_team = tmp_path / "cli_artifacts_team"
    env_team = dict(env, COCHEM_ARTIFACT_DIR=str(art_team))
    proc_team = subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "cochem_base.course_loader",
            "--team-id",
            "TEAM_02",
            "--json",
        ],
        input="",
        env=env_team,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert proc_team.returncode == 0, proc_team.stdout + proc_team.stderr
    team_data = json.loads(proc_team.stdout)
    assert team_data["state"]["is_course"] is True
    assert team_data["state"]["team_id"] == "TEAM_02"

    # --target-dossier-link with ?token= fails closed (exit 2)
    bad_tok_link = (
        "https://script.google.com/exec?token=leak#cureBind="
        + base64.urlsafe_b64encode(raw_uri.encode()).decode().rstrip("=")
    )
    proc_bad_tok = subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "cochem_base.course_loader",
            "--target-dossier-link",
            bad_tok_link,
            "--json",
        ],
        input="",
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert proc_bad_tok.returncode == 2
    assert json.loads(proc_bad_tok.stderr)["ok"] is False

    # --course NONE and --course "No course" explicitly clear active course to is_course=False
    for clear_arg in ("NONE", "No course"):
        course_loader.save_course_mode_state(
            True,
            "CHEM312",
            artifact_dir=art_dir,
            target_dossier_link=portal_link,
        )
        proc_clear = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "cochem_base.course_loader",
                "--course",
                clear_arg,
                "--json",
            ],
            input="",
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        assert proc_clear.returncode == 0, proc_clear.stdout + proc_clear.stderr
        clear_data = json.loads(proc_clear.stdout)
        assert clear_data["state"]["is_course"] is False
        assert clear_data["state"]["selected_course_id"] is None
        assert clear_data["state"]["target_dossier_link"] is None
        assert clear_data["state"]["team_id"] is None

    # 4. scripts/cochem_portal_link.py bind validates --course against binding URI course
    repo = _init_private_template_repo(
        tmp_path / "course_mismatch_repo",
        "https://github.com/alice-chem/CoChem-BASE.git",
        team_ids=("TEAM_03",),
    )
    mismatch = _run_cli([
        "bind",
        _sample_uri(course="CHEM312", team_id="TEAM_03"),
        "--repo-root",
        str(repo),
        "--course",
        "CHEM410",
        "--json",
    ])
    assert mismatch.returncode == 1
    assert json.loads(mismatch.stdout)["ok"] is False
    assert "does not match binding URI course" in json.loads(mismatch.stdout)["error"]


def test_t01_r4_r5_course_loader_mismatch_carry_forward_cp1252_and_token_boundaries(tmp_path: Path) -> None:
    """Zero-mock regressions for T-01 R4/R5:
    - course_loader CLI rejects mismatched --course vs --target-dossier-link fail-closed
    - course_loader CLI carries forward target_dossier_link on matching --course/--team-id
      and clears it across different courses or different teams
    - cochem_portal_link.py text output handles TEAM_01 Unicode '≡' safely on cp1252 pipes
      while preserving full UTF-8 on UTF-8 stdout
    - portal_binding.py token regexes reject underscore-delimited tokens without ReDoS
    """
    # 1. Hardened (?<![A-Za-z0-9]) token boundary checks in portal_binding.py
    underscore_tokens = [
        "tok_ghp_0123456789abcdef0123456789",
        "my_github_pat_0123456789abcdef0123456789",
        "key_sk-proj-0123456789abcdef0123456789",
        "key_sk-0123456789abcdef0123456789",
        "aws_AKIAIOSFODNN7EXAMPLE",
        "g_AIzaSyA0123456789abcdef012345",
        "sl_xoxb-0123456789-abcdef",
        "prefix_ghp_0123456789abcdef0123_suffix",
        "prefix_AKIAIOSFODNN7EXAMPLE_suffix",
        "hdr_bearer abcdef0123456789abcdef",
    ]
    for bad_token in underscore_tokens:
        with pytest.raises(PortalBindingError, match="PII or secret"):
            assert_zero_pii_and_secrets({"field": bad_token})

    # Non-boundary alphanumeric prefix should not false-positive; long benign strings finish linearly
    assert_zero_pii_and_secrets({"field": "abcAKIAIOSFODNN7EXAMPLE"})
    assert_zero_pii_and_secrets({"field": "_" + "a" * 5000})

    # 2. Create real temporary cochem_cure provider for course_loader CLI course-mismatch & carry-forward tests
    cure_src = tmp_path / "cure_pkg"
    pkg_dir = cure_src / "cochem_cure"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    (pkg_dir / "__init__.py").write_text(
        'from cochem_cure import provider\n__all__ = ["provider"]\n',
        encoding="utf-8",
        newline="\n",
    )
    (pkg_dir / "provider.py").write_text(
        '''"""Real temporary cochem.course-provider/1 fixture for T-01 CLI regression tests."""
SCHEMA_VERSION = "cochem.course-provider/1"

_COURSES = {
    "CHEM312": {"course_id": "CHEM312", "title": "Organic Chemistry II CURE", "milestones": []},
    "CHEM410": {"course_id": "CHEM410", "title": "Physical Chemistry I", "milestones": []},
}

def get_allowed_course_ids():
    return tuple(_COURSES.keys())

def validate_course_id(course_id):
    cleaned = str(course_id or "").strip().upper()
    if cleaned in _COURSES:
        return cleaned
    raise ValueError(f"Unknown course_id: {course_id!r}")

def list_courses():
    return [dict(v) for v in _COURSES.values()]

def get_course_profile(course_id):
    return dict(_COURSES[validate_course_id(course_id)])

def get_course_milestones(course_id):
    return list(_COURSES[validate_course_id(course_id)]["milestones"])

def get_course_pathway(course_id):
    cid = validate_course_id(course_id)
    return {"course_id": cid, "profile": get_course_profile(cid), "milestones": []}
''',
        encoding="utf-8",
        newline="\n",
    )

    art_dir = tmp_path / "course_cli_art"
    raw_t3_uri = _sample_uri(course="CHEM312L", team_id="TEAM_03", seat_code="SEAT_A", project_code="PRJ-TFE03")
    portal_t3_link = _encode_cure_bind_link(raw_t3_uri)

    env_no_cure = dict(os.environ, PYTHONPATH=str(SRC_ROOT), COCHEM_ARTIFACT_DIR=str(art_dir))
    env_with_cure = dict(
        os.environ,
        PYTHONPATH=os.pathsep.join([str(cure_src), str(SRC_ROOT)]),
        COCHEM_ARTIFACT_DIR=str(art_dir),
    )

    def _run_course_cli(cli_args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", "-m", "cochem_base.course_loader", *cli_args],
            input="",
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )

    # 2a. Mismatched --course vs --target-dossier-link fails closed BOTH without and with CoChem-CURE
    for env_choice in (env_no_cure, env_with_cure):
        bad_course = _run_course_cli(
            ["--course", "CHEM410", "--target-dossier-link", portal_t3_link, "--json"],
            env_choice,
        )
        assert bad_course.returncode == 2
        err_payload = json.loads(bad_course.stderr)
        assert err_payload["ok"] is False
        assert "does not match target dossier link course" in err_payload["error"]
        assert course_loader.load_course_mode_state(artifact_dir=art_dir)["is_course"] is False

        bad_none = _run_course_cli(
            ["--course", "NONE", "--target-dossier-link", portal_t3_link, "--json"],
            env_choice,
        )
        assert bad_none.returncode == 2
        assert "does not match target dossier link course" in json.loads(bad_none.stderr)["error"]

    # 2b. Matching alias (--course 313 with CHEM312L binding) succeeds and saves canonical CHEM312 + URI
    ok_bind = _run_course_cli(
        ["--course", "313", "--target-dossier-link", portal_t3_link, "--json"],
        env_with_cure,
    )
    assert ok_bind.returncode == 0, ok_bind.stdout + ok_bind.stderr
    ok_state = json.loads(ok_bind.stdout)["state"]
    assert ok_state["selected_course_id"] == "CHEM312"
    assert ok_state["target_dossier_link"] == raw_t3_uri
    assert ok_state["team_id"] == "TEAM_03"

    # 2c. --course-only (same course or alias) carries forward prior target_dossier_link & team_id
    for same_course_arg in ("CHEM312", "313"):
        carry_course = _run_course_cli(["--course", same_course_arg, "--json"], env_with_cure)
        assert carry_course.returncode == 0, carry_course.stdout + carry_course.stderr
        carried = json.loads(carry_course.stdout)["state"]
        assert carried["selected_course_id"] == "CHEM312"
        assert carried["target_dossier_link"] == raw_t3_uri
        assert carried["team_id"] == "TEAM_03"

    # 2d. --team-id-only (same team) carries forward prior target_dossier_link & course
    carry_team = _run_course_cli(["--team-id", "TEAM_03", "--json"], env_with_cure)
    assert carry_team.returncode == 0, carry_team.stdout + carry_team.stderr
    carried_team_state = json.loads(carry_team.stdout)["state"]
    assert carried_team_state["selected_course_id"] == "CHEM312"
    assert carried_team_state["target_dossier_link"] == raw_t3_uri
    assert carried_team_state["team_id"] == "TEAM_03"

    # 2e. --team-id-only (different team) updates team_id and clears stale TEAM_03 target_dossier_link
    diff_team = _run_course_cli(["--team-id", "TEAM_05", "--json"], env_with_cure)
    assert diff_team.returncode == 0, diff_team.stdout + diff_team.stderr
    diff_team_state = json.loads(diff_team.stdout)["state"]
    assert diff_team_state["selected_course_id"] == "CHEM312"
    assert diff_team_state["team_id"] == "TEAM_05"
    assert diff_team_state["target_dossier_link"] is None

    # 2f. Re-seed CHEM312 + link, then switch to --course CHEM410 -> MUST NOT carry CHEM312 link across course
    reseed = _run_course_cli(
        ["--course", "CHEM312", "--target-dossier-link", portal_t3_link, "--json"],
        env_with_cure,
    )
    assert reseed.returncode == 0
    switch_course = _run_course_cli(["--course", "CHEM410", "--json"], env_with_cure)
    assert switch_course.returncode == 0, switch_course.stdout + switch_course.stderr
    switched_state = json.loads(switch_course.stdout)["state"]
    assert switched_state["is_course"] is True
    assert switched_state["selected_course_id"] == "CHEM410"
    assert switched_state["target_dossier_link"] is None
    assert switched_state["team_id"] is None

    # 3. scripts/cochem_portal_link.py text output for TEAM_01 (contains Unicode '≡' U+2261)
    #    must not crash on Windows cp1252 piped stdout while preserving full UTF-8 on UTF-8 pipes
    repo = _init_private_template_repo(
        tmp_path / "cp1252_repo",
        "https://github.com/alice-chem/chem312-private-lab.git",
        team_ids=("TEAM_01",),
    )
    cp1252_env = dict(os.environ, PYTHONIOENCODING="cp1252", PYTHONUTF8="0")
    cp1252_proc = subprocess.run(
        [sys.executable, str(CLI_SCRIPT), "dossier", "--repo-root", str(repo), "--team-id", "TEAM_01"],
        capture_output=True,
        env=cp1252_env,
        timeout=30,
        check=False,
    )
    assert cp1252_proc.returncode == 0, cp1252_proc.stderr.decode("cp1252", errors="replace")
    cp1252_out = cp1252_proc.stdout.decode("cp1252")
    assert "Research Dossier for TEAM_01" in cp1252_out
    assert "Propargyl Formate" in cp1252_out
    assert "https://consensus.app/search/" in cp1252_out

    utf8_env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    utf8_proc = subprocess.run(
        [sys.executable, str(CLI_SCRIPT), "dossier", "--repo-root", str(repo), "--team-id", "TEAM_01"],
        capture_output=True,
        env=utf8_env,
        timeout=30,
        check=False,
    )
    assert utf8_proc.returncode == 0, utf8_proc.stderr.decode("utf-8", errors="replace")
    utf8_out = utf8_proc.stdout.decode("utf-8")
    assert "HC\u2261CCH2OCHO" in utf8_out


def test_all_v2_deliverables_pure_lf_and_zero_mocks() -> None:
    deliverables = [
        REPO_ROOT / "src" / "cochem_base" / "portal_binding.py",
        REPO_ROOT / "src" / "cochem_base" / "course_loader.py",
        REPO_ROOT / "scripts" / "cochem_portal_link.py",
        REPO_ROOT / "dossiers" / "manifest.json",
        *(REPO_ROOT / "dossiers" / f"TEAM_0{i}_Research_Dossier.md" for i in range(1, 7)),
        Path(__file__).resolve(),
    ]
    for path in deliverables:
        raw = path.read_bytes()
        assert b"\r" not in raw, f"CR byte found in {path}"
        assert raw.endswith(b"\n"), f"Missing trailing LF in {path}"

    # Verify zero mock imports in this test file via AST inspection (OWN-118)
    import ast
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.endswith(".mock") and alias.name != "mock"
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            assert not mod.endswith(".mock") and mod != "mock"
