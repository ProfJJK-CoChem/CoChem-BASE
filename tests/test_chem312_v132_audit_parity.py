"""Zero-mock verification suite for CoChem-BASE v1.3.2 Wave 5 audit parity rulings (2a, 3b, 4a).

Covers:
  - 2a: TEAM_01..03 Paper A family labels, TEAM_01/TEAM_02 verified TTU nozzle regimes,
        and W09/W10/W11/W13 compute_trigger_weeks alignment across all 6 TargetCards.
  - 3b: RDKit-verified d4-EC monomer + 4 AME2020 isotope JSONs, complete 6-team W10 Track-B
        NAS starter directories (check-nas exit 0 + InChIKey-14 + min_d >= 0.90 A + intact
        chem312_team4_rxn), zero pre-built W11 VdW dimer XYZs, and EC_EMC_heterodimer /
        EC_homodimer support across build_student_xyz.py, nci_bsse_ops.py, and Workflow 04.
  - 4a: SEAT_L2/SEAT_A2 CLI/YAML ingress auto-canonicalization in lead_preflight_signoff.py
        and ampoule_manifest.py with fail-closed INVALID_MISSING_SEAT_SELF_L and unchanged
        targets/ampoule_manifest.schema.json.
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import zipfile
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
STUDENT_DIR = REPO_ROOT / "student"
for _p in (SCRIPTS_DIR, STUDENT_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import ampoule_manifest  # noqa: E402
import build_student_xyz  # noqa: E402
import gvpt2_shard_runner  # noqa: E402
import handoff  # noqa: E402
import lead_preflight_signoff  # noqa: E402
import nci_bsse_ops  # noqa: E402

FILLED_AI_LOG = (
    "# AI Usage Log\n"
    "TEAM_04: Zero unauthorized generative AI used for raw data.\n"
    "Contact: 12345+seatl@users.noreply.github.com\n"
)


def _seal_ec_bundle(tmp_path: Path, *, name: str, repository: str) -> Path:
    ec_xyz = (REPO_ROOT / "examples" / "student_inputs" / "chem312_team4_ethylene_carbonate.xyz").read_text(
        encoding="utf-8"
    )
    src = tmp_path / f"src_{name}"
    src.mkdir(parents=True, exist_ok=True)
    (src / "input.xyz").write_text(ec_xyz, encoding="utf-8", newline="\n")
    (src / "refined.xyz").write_text(ec_xyz, encoding="utf-8", newline="\n")
    (src / "handoff_manifest.json").write_text(
        json.dumps({"workflow_type": "conformer", "metadata": {}}) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (src / "AI_Usage_Log.md").write_text(FILLED_AI_LOG, encoding="utf-8", newline="\n")
    manifest: dict[str, Any] = {
        "workflow_type": "conformer",
        "input_name": f"{name}.xyz",
        "charge": 0,
        "multiplicity": 1,
        "length_unit": "angstrom",
        "method": "r2SCAN-D4",
        "basis": "def2-TZVP",
        "solvation": "gas",
        "solvent_name": None,
        "hessian_calculated": True,
        "n_imaginary_modes": 0,
        "course_id": "CHEM312",
        "collaborator_institution": "Tennessee Tech University",
        "target_continuation": "workstation",
        "starting_xyz": "input.xyz",
        "primary_xyz": "refined.xyz",
        "ensemble_xyz": None,
        "candidate_count": 1,
        "selected": "refined.xyz",
        "student_id": f"chem312_{name}",
        "repository": repository,
        "commit": "a" * 40,
        "run_id": "9320",
        "attempt": "1",
        "metadata": {},
    }
    zip_path, _, _, _ = handoff.seal(src, tmp_path / f"sealed_{name}", manifest)
    return zip_path


# ---------------------------------------------------------------------------
# 2a: TargetCard Scientific & Schedule Alignment
# ---------------------------------------------------------------------------


def test_2a_target_cards_paper_a_nozzle_regimes_and_trigger_weeks() -> None:
    expected_weeks = ["W03", "W07", "W09", "W10", "W11", "W13", "W14"]
    for idx in range(1, 7):
        tp = REPO_ROOT / "targets" / f"TEAM_0{idx}_TargetCard.json"
        raw = tp.read_bytes()
        assert b"\r\n" not in raw, f"CRLF detected in {tp.name}"
        card = json.loads(raw.decode("utf-8"))
        assert "Paper B1" not in card["family"]
        if idx in (1, 2, 3):
            assert card["family"] == "Family_A_Formates (Paper A)"
        else:
            assert card["family"] == "Family_B_Battery_Carbonates (Paper B2)"

        sched = card["weekly_checkpoint_schedule"]
        assert "W09" not in sched["coaching_only_weeks"]
        trigger = sched["compute_trigger_weeks"]
        assert list(trigger.keys()) == expected_weeks
        assert set(sched["coaching_only_weeks"]).isdisjoint(set(trigger.keys()))
        assert "Workflow 06" in trigger["W09"]
        assert "SPCAT" in trigger["W10"]
        assert "Workflow 04" in trigger["W11"]
        assert "SPCAT" in trigger["W13"]

    t1 = json.loads((REPO_ROOT / "targets" / "TEAM_01_TargetCard.json").read_text(encoding="utf-8"))
    nr1 = t1["ttu_nozzle_regime"]
    assert nr1["bp_C"] == pytest.approx(105.5)
    assert nr1["P_25C_torr"] == pytest.approx(24.5)
    assert nr1["reservoir_T_C"] == pytest.approx(22.5)
    assert nr1["regime_class"] == "ambient_pass_over"
    assert "22.5 C ambient pass-over" in nr1["valve_T_limit_check"]
    assert "ZERO Cu/Ag/brass" in nr1["valve_T_limit_check"]

    t2 = json.loads((REPO_ROOT / "targets" / "TEAM_02_TargetCard.json").read_text(encoding="utf-8"))
    nr2 = t2["ttu_nozzle_regime"]
    assert nr2["bp_C"] == pytest.approx(82.0)
    assert nr2["P_25C_torr"] == pytest.approx(77.0)
    assert nr2["reservoir_T_C"] == pytest.approx(5.0)
    assert "5.0 C chilled reservoir" in nr2["valve_T_limit_check"]


# ---------------------------------------------------------------------------
# 3b: Monomer/Isotope Corpus + 6-Team W10 NAS Corpus + Zero Pre-Built Dimers
# ---------------------------------------------------------------------------


def test_3b_monomer_and_4_ame2020_isotope_jsons_pass_gvpt2_validation() -> None:
    inp = REPO_ROOT / "examples" / "student_inputs"
    d4_ec_xyz = inp / "chem312_team6_d4_ethylene_carbonate.xyz"
    assert d4_ec_xyz.is_file()
    assert b"\r\n" not in d4_ec_xyz.read_bytes()

    iso_files = {
        "chem312_team1_propargyl_formate_d1_isotopes.json": (10, 1, "C4H3DO2"),
        "chem312_team2_difluoroethyl_formate_d1_isotopes.json": (11, 1, "C3H3DF2O2"),
        "chem312_team3_trifluoroethyl_formate_d1_isotopes.json": (11, 1, "C3H2DF3O2"),
        "chem312_team6_d4_ethylene_carbonate_isotopes.json": (10, 4, "C3D4O3"),
    }
    for fname, (exp_n, exp_d, exp_formula) in iso_files.items():
        fp = inp / fname
        assert fp.is_file(), f"Missing isotope JSON: {fname}"
        raw = fp.read_bytes()
        assert b"\r\n" not in raw, f"CRLF in {fname}"
        doc = json.loads(raw.decode("utf-8"))
        assert doc["schema"] == "cochem.isotope-masses/1"
        assert doc["deuterium_count"] == exp_d
        assert doc["isotopic_hill_formula"] == exp_formula
        masses, sha = gvpt2_shard_runner.validate_isotope_masses_amu(
            doc["symbols"],
            doc["masses_amu"],
            deuterium_count=exp_d,
            isotopologue_mode=True,
        )
        assert masses is not None and len(masses) == exp_n
        assert sha == doc["masses_amu_sha256"]

    # Ruling 3b: Confirm NO pre-built W11 1:1 VdW dimer .xyz files were added to student_inputs/
    top_xyz = sorted(p.name for p in inp.glob("*.xyz"))
    for name in top_xyz:
        low = name.lower()
        if name == "water_dimer.xyz":
            continue
        assert "dimer" not in low and "h2o" not in low and "co2" not in low and "d2o" not in low


def test_3b_all_6_teams_w10_nas_dirs_and_team4_rxn_pass_check_nas() -> None:
    inp = REPO_ROOT / "examples" / "student_inputs"
    checks: list[tuple[Path, Path]] = [
        (inp / f"chem312_team{i}_nas_rxn", REPO_ROOT / "targets" / f"TEAM_0{i}_TargetCard.json")
        for i in range(1, 7)
    ]
    checks.append((inp / "chem312_team4_rxn", REPO_ROOT / "targets" / "TEAM_04_TargetCard.json"))

    for nas_dir, card_path in checks:
        assert nas_dir.is_dir(), f"Missing NAS directory: {nas_dir}"
        for req_name in ("R.xyz", "Int_tet.xyz", "P.xyz", "reactant.xyz", "product.xyz"):
            fp = nas_dir / req_name
            assert fp.is_file(), f"Missing {req_name} in {nas_dir.name}"
            assert b"\r\n" not in fp.read_bytes(), f"CRLF in {nas_dir.name}/{req_name}"

        proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "build_student_xyz.py"),
                "--mode",
                "check-nas",
                "--input-dir",
                str(nas_dir),
                "--target-card",
                str(card_path),
                "--min-dist-ang",
                "0.90",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"check-nas failed for {nas_dir.name}:\n{proc.stdout}\n{proc.stderr}"
        rep = json.loads(proc.stdout)
        assert rep["valid"] is True
        assert rep["errors"] == []
        for f_rec in rep["files_checked"]:
            assert f_rec["clash_free"] is True
            assert f_rec["min_interatomic_dist_ang"] >= 0.90

    # Negative fail-closed check: mismatched TargetCard fails check-nas
    proc_bad = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "build_student_xyz.py"),
            "--mode",
            "check-nas",
            "--input-dir",
            str(inp / "chem312_team1_nas_rxn"),
            "--target-card",
            str(REPO_ROOT / "targets" / "TEAM_02_TargetCard.json"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_bad.returncode != 0
    bad_rep = json.loads(proc_bad.stdout)
    assert bad_rep["valid"] is False
    assert any("TARGET_CARD_" in e for e in bad_rep["errors"])


# ---------------------------------------------------------------------------
# 3b: EC_EMC_heterodimer & EC_homodimer Tooling Fix
# ---------------------------------------------------------------------------


def test_3b_monomer_b_dimer_builder_nci_partner_detection_and_workflow04(tmp_path: Path) -> None:
    inp = REPO_ROOT / "examples" / "student_inputs"
    d4_ec_xyz = inp / "chem312_team6_d4_ethylene_carbonate.xyz"
    emc_xyz = inp / "chem312_team6_ethyl_methyl_carbonate.xyz"
    ec_xyz = inp / "chem312_team4_ethylene_carbonate.xyz"

    # 1. Build d4-EC + EMC heterodimer via --monomer-b (auto partner detection + isotope JSON propagation)
    het_out = tmp_path / "d4_ec_emc_heterodimer.xyz"
    p_het = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "build_student_xyz.py"),
            "--mode",
            "dimer",
            "--monomer-a",
            str(d4_ec_xyz),
            "--monomer-b",
            str(emc_xyz),
            "--out",
            str(het_out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_het.returncode == 0, p_het.stderr
    assert "monomer_a_atoms=10" in p_het.stdout
    het_json = json.loads(p_het.stdout[: p_het.stdout.rindex("}") + 1])
    assert het_json["partner_id"] == "EC_EMC_heterodimer"
    assert het_json["monomer_a_atoms"] == 10
    assert het_json["monomer_b_atoms"] == 15
    assert het_json["total_atoms"] == 25
    assert het_json["formula"] == "C7H12O6"
    assert het_json["isotopic_hill_formula"] == "C7H8D4O6"
    assert het_json["deuterium_count"] == 4
    assert het_json["min_inter_monomer_dist_ang"] >= 1.95
    assert het_json["min_interatomic_dist_ang"] >= 0.90

    het_syms, _, het_comment = build_student_xyz.read_xyz(het_out)
    assert len(het_syms) == 25
    assert "D" not in het_syms  # H-normalized for V2_ALLOWED_ELEMENTS compatibility
    assert "partner_id=EC_EMC_heterodimer" in het_comment
    assert "monomer_a_atoms=10" in het_comment
    assert b"\r\n" not in het_out.read_bytes()

    iso_path = Path(het_json["isotopes_json"])
    assert iso_path.is_file()
    iso_doc = json.loads(iso_path.read_text(encoding="utf-8"))
    assert iso_doc["deuterium_count"] == 4
    assert len(iso_doc["masses_amu"]) == 25
    m_val, m_sha = gvpt2_shard_runner.validate_isotope_masses_amu(
        iso_doc["symbols"],
        iso_doc["masses_amu"],
        deuterium_count=4,
        isotopologue_mode=True,
    )
    assert m_val is not None and m_sha == iso_doc["masses_amu_sha256"]

    # Feed built dimer + propagated isotope JSON directly into nci_bsse_ops.py --plan-crest --preflight-only
    p_pf_het = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "nci_bsse_ops.py"),
            "--plan-crest",
            "--xyz",
            str(het_out),
            "--monomer-a-atoms",
            "10",
            "--partner-id",
            "auto",
            "--deuterium-count",
            "4",
            "--masses-json",
            str(iso_path),
            "--preflight-only",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_pf_het.returncode == 0, p_pf_het.stderr
    pf_het = json.loads(p_pf_het.stdout[p_pf_het.stdout.index("{") :])
    assert pf_het["status"] == "PREFLIGHT_OK"
    assert pf_het["partner_id"] == "EC_EMC_heterodimer"
    assert pf_het["n_atoms_total"] == 25
    assert pf_het["masses_amu_sha256"] == iso_doc["masses_amu_sha256"]

    # 2. Build EC + EC homodimer via --monomer-b
    homo_out = tmp_path / "ec_homodimer.xyz"
    p_homo = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "build_student_xyz.py"),
            "--mode",
            "dimer",
            "--monomer-a",
            str(ec_xyz),
            "--monomer-b",
            str(ec_xyz),
            "--partner",
            "EC_homodimer",
            "--out",
            str(homo_out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_homo.returncode == 0, p_homo.stderr
    homo_syms, _, homo_comment = build_student_xyz.read_xyz(homo_out)
    assert len(homo_syms) == 20
    assert "partner_id=EC_homodimer" in homo_comment
    assert "monomer_a_atoms=10" in homo_comment

    p_pf_homo = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "nci_bsse_ops.py"),
            "--plan-crest",
            "--xyz",
            str(homo_out),
            "--monomer-a-atoms",
            "10",
            "--preflight-only",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_pf_homo.returncode == 0, p_pf_homo.stderr
    pf_homo = json.loads(p_pf_homo.stdout[p_pf_homo.stdout.index("{") :])
    assert pf_homo["partner_id"] == "EC_homodimer"

    # 3. Direct detect_partner_id checks
    ec_syms = ["C"] * 3 + ["H"] * 4 + ["O"] * 3
    d4_ec_syms = ["C"] * 3 + ["D"] * 4 + ["O"] * 3
    emc_syms = ["C"] * 4 + ["H"] * 8 + ["O"] * 3
    assert nci_bsse_ops.detect_partner_id(emc_syms, symbols_a=ec_syms) == "EC_EMC_heterodimer"
    assert nci_bsse_ops.detect_partner_id(emc_syms, symbols_a=d4_ec_syms) == "EC_EMC_heterodimer"
    assert nci_bsse_ops.detect_partner_id(ec_syms, symbols_a=ec_syms) == "EC_homodimer"
    assert nci_bsse_ops.detect_partner_id(emc_syms, explicit_partner_id="EC_EMC_heterodimer") == "EC_EMC_heterodimer"
    assert nci_bsse_ops.detect_partner_id(ec_syms, explicit_partner_id="EC_homodimer") == "EC_homodimer"
    assert nci_bsse_ops.detect_partner_id(["O", "H", "H"], explicit_partner_id="EMC_H2O") == "EMC_H2O"
    assert nci_bsse_ops.detect_partner_id(["C", "O", "O"], explicit_partner_id="EMC_CO2") == "EMC_CO2"

    # 4. Workflow 04 partner_id dropdown options
    wf04_path = REPO_ROOT / ".github" / "workflows" / "04_crest_nci_dimer_bsse.yml"
    assert b"\r\n" not in wf04_path.read_bytes()
    wf04 = yaml.safe_load(wf04_path.read_text(encoding="utf-8"))
    on_block = wf04.get("on") if "on" in wf04 else wf04.get(True)
    opts = on_block["workflow_dispatch"]["inputs"]["partner_id"]["options"]
    assert opts == ["auto", "H2O", "CO2", "D2O", "EC_EMC_heterodimer", "EC_homodimer"]


# ---------------------------------------------------------------------------
# 4a: SEAT_L2 / SEAT_A2 CLI Ingress Auto-Canonicalization
# ---------------------------------------------------------------------------


def test_4a_seat_l2_a2_ingress_canonicalization_and_fail_closed_self_l(tmp_path: Path) -> None:
    # 1. Direct helper checks
    for mod in (lead_preflight_signoff, ampoule_manifest):
        assert mod.canonical_seat_code("L2") == "SEAT_L"
        assert mod.canonical_seat_code("seat_l2") == "SEAT_L"
        assert mod.canonical_seat_code("  SEAT-L2 ") == "SEAT_L"
        assert mod.canonical_seat_code("A2") == "SEAT_A"
        assert mod.canonical_seat_code("SEAT_A2") == "SEAT_A"
        assert mod.canonical_seat_code("seat-a2") == "SEAT_A"
        assert mod.canonical_seat_code("B3") == "SEAT_B3"
        with pytest.raises(ValueError, match="INVALID_SEAT_CODE"):
            mod.canonical_seat_code("Jane Doe")

    # 2. --missing-seat SEAT_A2 -> SEAT_A; --missing-seat L2 / SEAT_L2 -> INVALID_MISSING_SEAT_SELF_L
    assert lead_preflight_signoff.normalize_missing_seats(["SEAT_A2"]) == ["SEAT_A"]
    assert lead_preflight_signoff.normalize_missing_seats(["a2"]) == ["SEAT_A"]
    for self_l in ("L2", "SEAT_L2", "seat_l2", "seat-l2"):
        with pytest.raises(ValueError, match="INVALID_MISSING_SEAT_SELF_L"):
            lead_preflight_signoff.normalize_missing_seats([self_l])

    # 3. End-to-end signoff_weekly_bundle with SEAT_L2/SEAT_A2 in --team-forks & --missing-seat SEAT_A2
    t4_path = REPO_ROOT / "targets" / "TEAM_04_TargetCard.json"
    z_in = _seal_ec_bundle(tmp_path, name="seat2_test", repository="lead2-org/CoChem-BASE")
    forks_csv = "SEAT_L2=lead2-org/CoChem-BASE,SEAT_A2=seata2-org/CoChem-BASE,SEAT_B=seatb-org/CoChem-BASE"
    commits = {
        "PILLAR-5-COMPUTATIONAL": f"lead2-org/CoChem-BASE@{'1' * 40}",
        "PILLAR-6-WRITING": f"seatb-org/CoChem-BASE@{'2' * 40}",
    }
    out_dir = tmp_path / "out_seat2"
    signed_zip, _, _ = lead_preflight_signoff.signoff_weekly_bundle(
        team_id="TEAM_04",
        week_id="W07",
        target_card_path=t4_path,
        bundle_zip_path=z_in,
        pillar_commits=commits,
        team_forks=forks_csv,
        missing_seats=["SEAT_A2"],
        out_dir=out_dir,
    )
    with zipfile.ZipFile(signed_zip, "r") as zf:
        hj = json.loads(zf.read("handoff.json").decode("utf-8"))
        delinq = json.loads(zf.read("SEAT_DELINQUENCY_MANIFEST.json").decode("utf-8"))
    meta = hj["metadata"]
    assert meta["missing_seats"] == ["SEAT_A"]
    assert delinq["missing_seats"] == ["SEAT_A"]
    assert delinq["compliant_active_seats"] == ["SEAT_B", "SEAT_L"]
    assert set(meta["team_forks"].keys()) == {"SEAT_L", "SEAT_A", "SEAT_B"}
    assert "SEAT_L2" not in json.dumps(meta) and "SEAT_A2" not in json.dumps(meta)

    # 4. Parity YAML front-matter ingress canonicalization
    p_dir = tmp_path / "parity_l2_a2"
    p_dir.mkdir()
    (p_dir / "W07_Seat_Redistribution_Parity_Log.md").write_text(
        "---\n"
        "team_id: TEAM_04\n"
        "block_id: B3_W06_W07\n"
        "week_id: W07\n"
        "excused_absent_seat: SEAT_A2\n"
        "instructor_and_lead_notified_in_advance: true\n"
        "redistribution_case_applied: Case_2Seat_Pause\n"
        "parity_commit_path: results/seat_A/parity/W07_for_seat_L/\n"
        "confirming_seats: [SEAT_L2, SEAT_A2]\n"
        "---\n"
        "2-seat compaction parity record.\n",
        encoding="utf-8",
        newline="\n",
    )
    p_res = lead_preflight_signoff.validate_absent_seat_parity_paths(p_dir)
    assert p_res["parity_log_present"] is True
    assert p_res["parity_cases"][0]["absent_seat"] == "SEAT_A"
    assert p_res["parity_cases"][0]["confirming_seats"] == ["SEAT_L", "SEAT_A"]

    # Collapsing [SEAT_L, SEAT_L2] leaves only 1 distinct canonical seat -> fails closed
    p_dup = tmp_path / "parity_dup_l"
    p_dup.mkdir()
    (p_dup / "W07_Seat_Redistribution_Parity_Log.md").write_text(
        "---\n"
        "team_id: TEAM_04\n"
        "block_id: B3_W06_W07\n"
        "week_id: W07\n"
        "excused_absent_seat: SEAT_A2\n"
        "instructor_and_lead_notified_in_advance: true\n"
        "redistribution_case_applied: Case_2Seat_Pause\n"
        "parity_commit_path: results/seat_A/parity/W07_for_seat_L/\n"
        "confirming_seats: [SEAT_L, SEAT_L2]\n"
        "---\n",
        encoding="utf-8",
        newline="\n",
    )
    with pytest.raises(ValueError, match="INVALID_PARITY_LOG_FRONTMATTER"):
        lead_preflight_signoff.validate_absent_seat_parity_paths(p_dup)

    # 5. ampoule_manifest.py template --prepared-by SEAT_L2,SEAT_A2 -> ["SEAT_L", "SEAT_A"] passing schema
    amp_out = tmp_path / "team06_ampoule_2seat.json"
    p_tpl = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "ampoule_manifest.py"),
            "template",
            "--team-id",
            "TEAM_06",
            "--week-id",
            "W13",
            "--prepared-by",
            "SEAT_L2,SEAT_A2",
            "--out",
            str(amp_out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_tpl.returncode == 0, p_tpl.stderr
    assert b"\r\n" not in amp_out.read_bytes()
    amp_doc = json.loads(amp_out.read_text(encoding="utf-8"))
    assert amp_doc["prepared_by_seats"] == ["SEAT_L", "SEAT_A"]

    p_val = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "ampoule_manifest.py"),
            "validate",
            "--manifest",
            str(amp_out),
            "--team-id",
            "TEAM_06",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_val.returncode == 0, p_val.stdout + p_val.stderr
    assert json.loads(p_val.stdout)["valid"] is True

    # Verify unchanged targets/ampoule_manifest.schema.json validates the emitted doc AND rejects raw SEAT_L2
    schema_path = REPO_ROOT / "targets" / "ampoule_manifest.schema.json"
    schema_doc = json.loads(schema_path.read_text(encoding="utf-8"))
    assert schema_doc["properties"]["prepared_by_seats"]["items"]["pattern"] == "^SEAT_(?:L|A|B|C|A3|B3)$"
    try:
        import jsonschema  # type: ignore[import-not-found]

        jsonschema.validate(instance=amp_doc, schema=schema_doc)
    except ImportError:
        pass

    raw_unnormalized = dict(amp_doc)
    raw_unnormalized["prepared_by_seats"] = ["SEAT_L2", "SEAT_A2"]
    bad_val = ampoule_manifest.validate_ampoule_manifest(raw_unnormalized, team_id="TEAM_06")
    assert bad_val["valid"] is False
    assert any(e["code"] == "INVALID_PREPARED_BY_SEATS" for e in bad_val["errors"])
