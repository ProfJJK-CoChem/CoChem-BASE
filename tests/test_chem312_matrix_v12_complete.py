"""Zero-mock end-to-end verification of CHEM 312 Research Matrix v1.2.0 tooling in CoChem-BASE."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
import zipfile

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "student") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "student"))
import handoff  # noqa: E402


def _extract_heredoc_py(step_run: str) -> str:
    body = step_run.split("python - <<'PY'\n", 1)[1]
    return body.split("\nPY", 1)[0] + "\n"


def test_all_6_target_cards_and_starter_monomers_match_stoichiometry() -> None:
    starters = {
        "TEAM_01": "chem312_team1_propargyl_formate.xyz",
        "TEAM_02": "chem312_team2_difluoroethyl_formate.xyz",
        "TEAM_03": "chem312_team3_trifluoroethyl_formate.xyz",
        "TEAM_04": "chem312_team4_ethylene_carbonate.xyz",
        "TEAM_05": "chem312_team5_propylene_carbonate.xyz",
        "TEAM_06": "chem312_team6_ethyl_methyl_carbonate.xyz",
    }
    for team_id, xyz_name in starters.items():
        card = json.loads((REPO_ROOT / "targets" / f"{team_id}_TargetCard.json").read_text(encoding="utf-8"))
        assert card["schema"] == "cochem.student-target-card/1"
        assert card["course_id"] == "CHEM312"
        xyz_p = REPO_ROOT / "examples" / "student_inputs" / xyz_name
        assert xyz_p.is_file()
        fr = handoff.frames(xyz_p.read_text(encoding="utf-8"), charge=0, multiplicity=1)[0]
        if team_id != "TEAM_06":  # Team 6 monomer card is parent EC (d4-EC +4 Da) + EMC partner
            assert fr["n_atoms"] == card["monomer_guardrails"]["n_atoms_total"]


def test_workflow_06_emits_rxn_export_v1_for_both_q_minus1_and_q0_shuttle(tmp_path: Path) -> None:
    wf06 = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "06_aimnet2_neb_pyscf_rxn_profile.yml").read_text(encoding="utf-8"))
    wf_inputs = wf06.get("on", wf06.get(True))["workflow_dispatch"]["inputs"]
    assert "def2-TZVPPD" in wf_inputs["dft_basis"]["options"]
    assert "--auto-diffuse-anions" in (REPO_ROOT / ".github" / "workflows" / "06_aimnet2_neb_pyscf_rxn_profile.yml").read_text(encoding="utf-8")
    assert "Cumberland University" in wf_inputs["course_id"]["description"]
    assert "Tennessee Tech University" in wf_inputs["course_id"]["description"]

    steps = {s.get("name"): s.get("run", "") for s in wf06["jobs"]["rxn_profile"]["steps"]}
    seal_script = _extract_heredoc_py(steps["Seal and verify cochem.student-handoff/2 reaction profile bundle"])

    # 1. Anionic Q=-1 Team 4 5-point stepwise NAS using real repo example geometries
    rt_an = tmp_path / "rt_team4"
    (rt_an / "rxn_input").mkdir(parents=True)
    out_an = rt_an / "rxn_out"
    (out_an / "geometries").mkdir(parents=True)
    t4_src = REPO_ROOT / "examples" / "student_inputs" / "chem312_team4_rxn"
    copy_fn = lambda s, d: d.write_bytes(s.read_bytes())
    copy_fn(t4_src / "R.xyz", rt_an / "rxn_input" / "R.xyz")
    for st in ("R", "TS1", "Int_tet", "TS2", "P"):
        copy_fn(t4_src / f"{st}.xyz", out_an / "geometries" / f"{st}.xyz")
    copy_fn(t4_src / "TS1.xyz", out_an / "ts_polished.xyz")
    (out_an / "results.json").write_text(
        json.dumps(
            {
                "pathway_mode": "stepwise_5pt",
                "stationary_points": ["R", "TS1", "Int_tet", "TS2", "P"],
                "primary_ts_state": "TS1",
                "standard_state": "1M_solution",
                "standard_state_shift_1atm_to_1M_kcal_mol": 1.8944,
                "ts_n_imaginary_modes": {"TS1": 1, "TS2": 1},
                "states": {
                    "R": {"hessian": {"thermo": {"n_imag": 0, "imag_freqs_cm1": []}}},
                    "TS1": {"hessian": {"thermo": {"n_imag": 1, "imag_freqs_cm1": [-284.5]}, "imag_mode_bond_activity": [{"atoms": [0, 3], "elements": ["C", "O"]}]}},
                    "Int_tet": {"hessian": {"thermo": {"n_imag": 0, "imag_freqs_cm1": []}}},
                    "TS2": {"hessian": {"thermo": {"n_imag": 1, "imag_freqs_cm1": [-239.2]}, "imag_mode_bond_activity": [{"atoms": [0, 4], "elements": ["C", "O"]}]}},
                    "P": {"hessian": {"thermo": {"n_imag": 0, "imag_freqs_cm1": []}}},
                },
            }
        ),
        encoding="utf-8",
    )
    env = dict(
        os.environ,
        RUNNER_TEMP=str(rt_an),
        INPUT_DIR="examples/student_inputs/chem312_team4_rxn",
        INPUT_NAME="auto",
        STAGE="all",
        CHARGE="-1",
        MULTIPLICITY="1",
        DFT_BASIS="def2-TZVPPD",
        SOLVENT_NAME="acetonitrile",
        TEMP_K="298.15",
        COURSE_ID="CHEM312",
        TARGET_CONTINUATION="colab_gpu",
        GITHUB_REPOSITORY="ProfJJK-CoChem/CoChem-BASE",
        GITHUB_SHA="356a34a20963e1df19bc3a37de699d71882afd27",
        GITHUB_RUN_ID="77001",
        GITHUB_RUN_ATTEMPT="1",
    )
    proc = subprocess.run([sys.executable, "-B", "-c", seal_script], cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    z_an = next((rt_an / "handoff").glob("*.zip"))
    with zipfile.ZipFile(z_an, "r") as zf:
        rxn_m = json.loads(zf.read("rxn_export_v1/rxn_manifest.json").decode("utf-8"))
        assert rxn_m["schema"] == "cochem.rxn-export/1"
        assert rxn_m["home_institution"] == "Cumberland University"
        assert rxn_m["collaborator_institution"] == "Tennessee Tech University"
        assert rxn_m["stationary_points"]["TS1"]["active_atom_indices"] == [0, 3]
        assert rxn_m["stationary_points"]["TS2"]["active_atom_indices"] == [0, 4]
        for st in ("R", "TS1", "Int_tet", "TS2", "P"):
            assert f"rxn_export_v1/{st}.xyz" in zf.namelist()

    # 2. Neutral Q=0 Team 1 CH3SO3H acid-shuttle NAS with missing Hessian (results.json = {}):
    #    must emit honest "PENDING" for n_imag and imag_freq_cm1 (zero OWN-118 fabrication, never -150.0)
    rt_q0 = tmp_path / "rt_team1_q0"
    (rt_q0 / "rxn_input").mkdir(parents=True)
    out_q0 = rt_q0 / "rxn_out"
    (out_q0 / "geometries").mkdir(parents=True)
    t1_src = REPO_ROOT / "examples" / "student_inputs" / "chem312_team1_nas_rxn"
    copy_fn(t1_src / "reactant.xyz", rt_q0 / "rxn_input" / "R.xyz")
    copy_fn(t1_src / "reactant.xyz", out_q0 / "geometries" / "R.xyz")
    copy_fn(t1_src / "reactant.xyz", out_q0 / "geometries" / "TS.xyz")
    copy_fn(t1_src / "product.xyz", out_q0 / "geometries" / "P.xyz")
    copy_fn(t1_src / "reactant.xyz", out_q0 / "ts_polished.xyz")
    (out_q0 / "results.json").write_text("{}", encoding="utf-8")
    env_q0 = dict(
        os.environ,
        RUNNER_TEMP=str(rt_q0),
        INPUT_DIR="examples/student_inputs/chem312_team1_nas_rxn",
        INPUT_NAME="auto",
        STAGE="mlff",
        CHARGE="0",
        MULTIPLICITY="1",
        DFT_BASIS="def2-TZVPP",
        SOLVENT_NAME="acetonitrile",
        TEMP_K="298.15",
        COURSE_ID="CHEM312",
        TARGET_CONTINUATION="workstation",
        GITHUB_REPOSITORY="ProfJJK-CoChem/CoChem-BASE",
        GITHUB_SHA="356a34a20963e1df19bc3a37de699d71882afd27",
        GITHUB_RUN_ID="77002",
        GITHUB_RUN_ATTEMPT="1",
    )
    proc_q0 = subprocess.run([sys.executable, "-B", "-c", seal_script], cwd=str(REPO_ROOT), env=env_q0, capture_output=True, text=True, check=False)
    assert proc_q0.returncode == 0, proc_q0.stderr
    z_q0 = next((rt_q0 / "handoff").glob("*.zip"))
    rec_q0 = handoff.verify(z_q0, sidecar_path=z_q0.with_suffix(".zip.sha256"))
    assert rec_q0["hessian_calculated"] is False
    assert rec_q0["n_imaginary_modes"] is None
    with zipfile.ZipFile(z_q0, "r") as zf_q0:
        raw_q0_manifest = zf_q0.read("rxn_export_v1/rxn_manifest.json").decode("utf-8")
        assert "-150" not in raw_q0_manifest
        rxn_m_q0 = json.loads(raw_q0_manifest)
        assert rxn_m_q0["charge"] == 0
        assert rxn_m_q0["pathway_mode"] == "elementary_3pt"
        for st in ("R", "TS", "P"):
            assert rxn_m_q0["stationary_points"][st]["n_imag"] == "PENDING"
            assert rxn_m_q0["stationary_points"][st]["imag_freq_cm1"] == "PENDING"

    # 3. Seat-L weekly signoff on verified Team 4 Q=-1 bundle
    signed_dir = tmp_path / "seat_l_signed"
    proc_sl = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "lead_preflight_signoff.py"),
            "--team-id",
            "TEAM_04",
            "--week-id",
            "W10",
            "--target-card",
            str(REPO_ROOT / "targets" / "TEAM_04_TargetCard.json"),
            "--bundle-zip",
            str(z_an),
            "--pillar-commit",
            "PILLAR-5-COMPUTATIONAL=0b2947a62f4dead2c2ccb1a3d90054d364291e37",
            "--pillar-commit",
            "PILLAR-8-PROVENANCE-ARCHIVAL=356a34a20963e1df19bc3a37de699d71882afd27",
            "--output-dir",
            str(signed_dir),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_sl.returncode == 0, proc_sl.stderr
    signed_info = json.loads(proc_sl.stdout)
    assert Path(signed_info["signed_zip"]).name.startswith("TEAM_04_W10_")


def test_pillar7_purity_efactor_and_pillar8_zenodo_si_packager(tmp_path: Path) -> None:
    res_dir = tmp_path / "results"
    res_dir.mkdir()
    purity_out = res_dir / "PurityCard1_GCMS_ATR.json"
    p7 = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "purity_efactor_card.py"),
            "--team-id",
            "TEAM_02",
            "--card-kind",
            "purity_card_1",
            "--product-mass-g",
            "0.410",
            "--total-input-mass-g",
            "1.230",
            "--gcms-purity-pct",
            "99.1",
            "--solvent-lock",
            "HPLC_MeOH",
            "--water-ppm",
            "32.5",
            "--parent-mz",
            "110.02",
            "--isotopologue-mz",
            "111.03",
            "--expected-delta-da",
            "1",
            "--output-json",
            str(purity_out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p7.returncode == 0, p7.stderr
    card_data = json.loads(purity_out.read_text(encoding="utf-8"))
    assert card_data["green_metrics"]["e_factor"] == 2.0
    assert card_data["analytical_purity"]["isotopologue_shift_verified"] is True

    fl_json = res_dir / "FactLedger.json"
    p_fl = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "fact_ledger.py"),
            "--artifacts",
            str(purity_out),
            "--output-json",
            str(fl_json),
            "--output-md",
            str(res_dir / "FactLedger.md"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_fl.returncode == 0, p_fl.stderr

    si_dir = res_dir / "si_release_candidate_v1"
    p8 = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "stage_si_archive_candidate.py"),
            "--team-id",
            "TEAM_02",
            "--results-dir",
            str(res_dir),
            "--fact-ledger",
            str(fl_json),
            "--output-dir",
            str(si_dir),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p8.returncode == 0, p8.stderr
    assert (si_dir / "SHA256SUMS.txt").is_file()
    assert (si_dir / "README_DATA_DICTIONARY.md").is_file()
    dc = json.loads((si_dir / "datacite_candidate.json").read_text(encoding="utf-8"))
    assert dc["betterbibtex_citekey_stub"] == "klaassen2027_chem312_team_02_zenodo"
