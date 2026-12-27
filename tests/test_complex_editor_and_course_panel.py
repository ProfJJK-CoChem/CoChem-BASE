"""Zero-mock (OWN-118) verification suite for Wave 2 Task T-04:
- Interactive 2D SVG (RDKit + deterministic XYZ fallback) & pinned 3Dmol 2.5.5 viewer
- Built-in partner geometries (H2O, D2O AME2020 mass, CO2) & custom partner loading
- Real NumPy SO(3) Rodrigues / quaternion 6-DOF complex assembly, anchor presets, & dihedrals
- Hard < 1.2 A inter-fragment steric clash guard & Workflow 04-07 XYZ / masses_json export
- Unified 1-step Course Dropdown & CHEM 312 Target Dossier Link loader in real CoChemGUI
"""
from __future__ import annotations

import ast
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
SCRIPTS_ROOT = REPO_ROOT / "scripts"
REAL_TARGETS_DIR = REPO_ROOT / "targets"
REAL_DOSSIERS_DIR = REPO_ROOT / "dossiers"
REAL_EXAMPLES_DIR = REPO_ROOT / "examples" / "student_inputs"

for _entry in (str(SRC_ROOT), str(REPO_ROOT), str(SCRIPTS_ROOT)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

from ci_tools.source_quarantine import source_paths
from cochem_base import course_loader
from cochem_base.interfaces.complex_editor import (
    ANCHOR_PRESETS,
    DEFAULT_CLASH_THRESHOLD_ANGSTROM,
    HARD_MIN_CLASH_ANGSTROM,
    ISOTOPOLOGUE_OPTIONS,
    PARTNER_GEOMETRIES,
    ComplexEditorError,
    ComplexEditorState,
    MolecularComplexEditorWidget,
    StericClashError,
    check_interfragment_clash,
    compute_dihedral_deg,
    detect_chemical_anchors,
    detect_covalent_bonds,
    detect_formyl_hydrogen_index,
    euler_rotation_matrix,
    euler_xyz_to_quaternion,
    export_complex_xyz_and_masses,
    find_rotatable_bonds,
    load_custom_partner,
    parse_xyz_text,
    quaternion_to_rotation_matrix,
    render_structure_svg_2d,
    render_xyz_bond_graph_svg_2d,
    rodrigues_rotation_matrix,
    rotate_dihedral,
    rotation_matrix_align_vectors,
)
from cochem_base.interfaces.molecule_viewer import molecule_viewer_html, verify_renderer_asset
import gvpt2_shard_runner


def _load_manifest() -> dict:
    return json.loads((REAL_DOSSIERS_DIR / "manifest.json").read_text(encoding="utf-8"))


def _starter_xyz_text(team_id: str) -> str:
    manifest = _load_manifest()
    rel = manifest["teams"][team_id]["starter_xyz_rel_path"]
    return (REPO_ROOT / rel).read_text(encoding="utf-8")


def _target_card(team_id: str) -> dict:
    return json.loads((REAL_TARGETS_DIR / f"{team_id}_TargetCard.json").read_text(encoding="utf-8"))


def _assert_safe_clean_svg(svg: str) -> None:
    assert svg.startswith("<svg")
    assert svg.endswith("</svg>")
    assert "<?" not in svg
    assert "<script" not in svg.lower()
    assert "javascript:" not in svg.lower()
    assert not re.search(r"\bon[a-z]+\s*=", svg, re.IGNORECASE)
    assert not re.search(r"https?://(?!www\.w3\.org/)", svg, re.IGNORECASE)


def _encode_cure_bind_link(uri: str) -> str:
    encoded = base64.urlsafe_b64encode(uri.encode("utf-8")).decode("ascii").rstrip("=")
    return f"https://script.google.com/a/macros/cumberland.edu/s/AKfycb_test_portal/exec#cureBind={encoded}"


def _init_student_private_repo(repo_dir: Path, origin_url: str) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo_dir), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "remote", "add", "origin", origin_url], check=True)

    shutil.copytree(REAL_TARGETS_DIR, repo_dir / "targets")
    shutil.copytree(REAL_DOSSIERS_DIR, repo_dir / "dossiers")
    ex_dest = repo_dir / "examples" / "student_inputs"
    ex_dest.mkdir(parents=True, exist_ok=True)
    for xyz_file in sorted(REAL_EXAMPLES_DIR.glob("chem312_team*.xyz")):
        shutil.copy2(xyz_file, ex_dest / xyz_file.name)
    return repo_dir


def test_partner_geometries_real_coordinates_and_d2o_ame2020_mass() -> None:
    assert set(PARTNER_GEOMETRIES) == {"H2O", "D2O", "CO2"}

    # Water bond lengths (~0.957 A) and bond angle (~104.5 deg)
    for key in ("H2O", "D2O"):
        spec = PARTNER_GEOMETRIES[key]
        assert spec["elements"] == ("O", "H", "H")
        coords = np.asarray(spec["coordinates_angstrom"], dtype=np.float64)
        oh1 = coords[1] - coords[0]
        oh2 = coords[2] - coords[0]
        assert math.isclose(float(np.linalg.norm(oh1)), 0.9573, abs_tol=0.005)
        assert math.isclose(float(np.linalg.norm(oh2)), 0.9573, abs_tol=0.005)
        cos_ang = float(np.dot(oh1, oh2) / (np.linalg.norm(oh1) * np.linalg.norm(oh2)))
        angle_deg = math.degrees(math.acos(cos_ang))
        assert math.isclose(angle_deg, 104.5, abs_tol=0.5)

    # D2O dynamically resolved AME2020 deuterium mass metadata
    d2o = PARTNER_GEOMETRIES["D2O"]
    assert d2o["isotope_numbers"] == (16, 2, 2)
    assert d2o["deuterium_count"] == 2
    assert math.isclose(float(d2o["deuterium_mass_amu"]), 2.01410177812, abs_tol=1e-6)

    # Linear CO2 geometry (C=O = 1.162 A, 180 deg)
    co2 = PARTNER_GEOMETRIES["CO2"]
    assert co2["elements"] == ("C", "O", "O")
    co2_coords = np.asarray(co2["coordinates_angstrom"], dtype=np.float64)
    assert math.isclose(float(np.linalg.norm(co2_coords[1] - co2_coords[0])), 1.162, abs_tol=1e-4)
    assert math.isclose(float(np.linalg.norm(co2_coords[2] - co2_coords[0])), 1.162, abs_tol=1e-4)
    assert math.isclose(float(np.linalg.norm(co2_coords[1] - co2_coords[2])), 2.324, abs_tol=1e-4)

    # Custom partner from real ethanol.xyz (read-only)
    ethanol_xyz = (REAL_EXAMPLES_DIR / "ethanol.xyz").read_text(encoding="utf-8")
    custom = load_custom_partner(ethanol_xyz, partner_id="ETHANOL")
    assert custom["partner_id"] == "ETHANOL"
    assert len(custom["elements"]) == 9


def test_so3_rodrigues_and_quaternion_rotation_invariants() -> None:
    axes = (
        np.array([1.0, 0.0, 0.0]),
        np.array([0.0, 1.0, 0.0]),
        np.array([0.0, 0.0, 1.0]),
        np.array([1.0, -2.0, 3.0]),
    )
    for axis in axes:
        for angle in (-135.0, -45.0, 0.0, 37.5, 90.0, 180.0, 360.0):
            rot = rodrigues_rotation_matrix(axis, angle)
            assert rot.shape == (3, 3)
            assert np.allclose(rot.T @ rot, np.eye(3), atol=1e-12)
            assert math.isclose(float(np.linalg.det(rot)), 1.0, abs_tol=1e-12)
        r_pos = rodrigues_rotation_matrix(axis, 73.25)
        r_neg = rodrigues_rotation_matrix(axis, -73.25)
        assert np.allclose(r_pos @ r_neg, np.eye(3), atol=1e-12)

    q = euler_xyz_to_quaternion(35.0, -60.0, 115.0)
    assert math.isclose(float(np.linalg.norm(q)), 1.0, abs_tol=1e-12)
    r_quat = quaternion_to_rotation_matrix(q)
    r_euler = euler_rotation_matrix(35.0, -60.0, 115.0)
    r_rodr = (
        rodrigues_rotation_matrix([0.0, 0.0, 1.0], 115.0)
        @ rodrigues_rotation_matrix([0.0, 1.0, 0.0], -60.0)
        @ rodrigues_rotation_matrix([1.0, 0.0, 0.0], 35.0)
    )
    assert np.allclose(r_quat, r_euler, atol=1e-12)
    assert np.allclose(r_euler, r_rodr, atol=1e-12)
    assert math.isclose(float(np.linalg.det(r_euler)), 1.0, abs_tol=1e-12)

    # Vector alignment including anti-parallel edge case
    src = np.array([1.0, 0.0, 0.0])
    for dst in (np.array([0.0, 1.0, 0.0]), np.array([-1.0, 0.0, 0.0]), np.array([1.0, 2.0, -3.0])):
        r_align = rotation_matrix_align_vectors(src, dst)
        assert np.allclose(r_align.T @ r_align, np.eye(3), atol=1e-12)
        assert math.isclose(float(np.linalg.det(r_align)), 1.0, abs_tol=1e-12)
        mapped = r_align @ src
        assert np.allclose(mapped, dst / np.linalg.norm(dst), atol=1e-12)


def test_2d_svg_renderer_rdkit_and_xyz_fallback_all_six_teams() -> None:
    manifest = _load_manifest()
    for team_id, entry in manifest["teams"].items():
        xyz = _starter_xyz_text(team_id)
        smiles = entry["canonical_smiles"]

        svg_rdkit = render_structure_svg_2d(xyz, smiles=smiles, title=f"{team_id} <script>xss</script>", use_rdkit=True)
        _assert_safe_clean_svg(svg_rdkit)
        assert "<script>xss</script>" not in svg_rdkit

        svg_fallback = render_structure_svg_2d(xyz, smiles=smiles, title=f"{team_id} Fallback", use_rdkit=False)
        _assert_safe_clean_svg(svg_fallback)
        assert "<line" in svg_fallback
        assert "<text" in svg_fallback

        # Deterministic output for identical XYZ
        svg_fallback_2 = render_xyz_bond_graph_svg_2d(xyz, title=f"{team_id} Fallback")
        assert svg_fallback == svg_fallback_2

    # 1:1 complex SVG includes dashed H-bond guide line and Angstrom annotation
    st = ComplexEditorState.from_xyz(_starter_xyz_text("TEAM_01"), smiles="C#CCOC=O", label="TEAM_01")
    st.set_partner("H2O")
    st.set_anchor_preset("carbonyl_O")
    complex_svg = st.render_svg_2d()
    _assert_safe_clean_svg(complex_svg)
    assert "stroke-dasharray" in complex_svg
    assert "cochem-hbond-guide" in complex_svg


def test_all_six_teams_6dof_assembly_presets_and_leading_monomer_a_invariant() -> None:
    manifest = _load_manifest()
    for team_id, entry in manifest["teams"].items():
        xyz = _starter_xyz_text(team_id)
        orig_elems, orig_coords, _, _ = parse_xyz_text(xyz)
        n_a = len(orig_elems)

        state = ComplexEditorState.from_xyz(xyz, smiles=entry["canonical_smiles"], label=team_id)
        assert state.monomer_a_atoms == n_a

        anchors = detect_chemical_anchors(orig_elems, orig_coords)
        assert anchors["carbonyl_O"]["found"] is True
        assert anchors["alkoxyl_O"]["found"] is True
        if team_id == "TEAM_01":
            assert anchors["terminal_alkyne_pi"]["found"] is True
        elif team_id == "TEAM_04":
            assert anchors["terminal_alkyne_pi"]["found"] is False

        for partner in ("H2O", "D2O", "CO2"):
            state.set_partner(partner)
            for _, preset in ANCHOR_PRESETS:
                state.set_anchor_preset(preset)
                state.set_transform(dx=0.0, dy=0.0, dz=0.0, rx_deg=0.0, ry_deg=0.0, rz_deg=0.0)
                assembled = state.assemble()
                assert assembled["monomer_a_atoms"] == n_a
                assert assembled["total_atoms"] == n_a + 3
                assert assembled["elements"][:n_a] == orig_elems
                assert np.allclose(assembled["coordinates_angstrom"][:n_a], orig_coords, atol=1e-12)
                assert assembled["clash"]["has_clash"] is False
                assert assembled["clash"]["min_distance_angstrom"] >= DEFAULT_CLASH_THRESHOLD_ANGSTROM

        # Verify 6-DOF partner rotation & translation preserves partner bond lengths and Monomer A coords
        state.set_partner("H2O")
        state.set_anchor_preset("carbonyl_O")
        base_b = state.assemble()["coordinates_angstrom"][n_a:]
        state.set_transform(r_angstrom=2.4, dx=0.5, dy=-0.3, dz=0.25, rx_deg=45.0, ry_deg=-30.0, rz_deg=70.0)
        moved = state.assemble()
        assert np.allclose(moved["coordinates_angstrom"][:n_a], orig_coords, atol=1e-12)
        moved_b = moved["coordinates_angstrom"][n_a:]
        assert not np.allclose(base_b, moved_b)
        for p_i, p_j in ((0, 1), (0, 2), (1, 2)):
            d_before = float(np.linalg.norm(base_b[p_i] - base_b[p_j]))
            d_after = float(np.linalg.norm(moved_b[p_i] - moved_b[p_j]))
            assert math.isclose(d_before, d_after, abs_tol=1e-11)

    # Custom partner docking also preserves Monomer A first
    state_custom = ComplexEditorState.from_xyz(_starter_xyz_text("TEAM_01"), label="TEAM_01")
    ethanol_xyz = (REAL_EXAMPLES_DIR / "ethanol.xyz").read_text(encoding="utf-8")
    state_custom.set_partner("CUSTOM", custom_xyz=ethanol_xyz)
    res_custom = state_custom.assemble()
    assert res_custom["monomer_a_atoms"] == 10
    assert res_custom["total_atoms"] == 19
    assert res_custom["partner_id"] == "CUSTOM"


def test_dihedral_torsion_preserves_bond_lengths_and_rejects_rings() -> None:
    # Acyclic rotatable bond in TEAM_01 (propargyl formate)
    elems1, coords1, _, _ = parse_xyz_text(_starter_xyz_text("TEAM_01"))
    rot_bonds_1 = find_rotatable_bonds(elems1, coords1)
    assert len(rot_bonds_1) >= 2
    bonds_1 = detect_covalent_bonds(elems1, coords1)
    adj_1: dict[int, list[int]] = {i: [] for i in range(len(elems1))}
    for a, b in bonds_1:
        adj_1[a].append(b)
        adj_1[b].append(a)

    # Pick a non-collinear rotatable bond (C2-O3 or O3-C4)
    chosen_i, chosen_j = next((i, j) for i, j, _ in rot_bonds_1 if "O" in (elems1[i], elems1[j]))
    nbr_i = next(n for n in adj_1[chosen_i] if n != chosen_j)
    nbr_j = next(n for n in adj_1[chosen_j] if n != chosen_i)

    phi_before = compute_dihedral_deg(coords1, nbr_i, chosen_i, chosen_j, nbr_j)
    rotated = rotate_dihedral(elems1, coords1, chosen_i, chosen_j, 60.0)
    phi_after = compute_dihedral_deg(rotated, nbr_i, chosen_i, chosen_j, nbr_j)
    delta = (phi_after - phi_before + 180.0) % 360.0 - 180.0
    assert math.isclose(delta, 60.0, abs_tol=1e-9)

    # All covalent bond lengths preserved to machine precision
    for a, b in bonds_1:
        d0 = float(np.linalg.norm(coords1[a] - coords1[b]))
        d1 = float(np.linalg.norm(rotated[a] - rotated[b]))
        assert math.isclose(d0, d1, abs_tol=1e-11)

    # Round-trip -60 deg recovers original coordinates
    restored = rotate_dihedral(elems1, rotated, chosen_i, chosen_j, -60.0)
    assert np.allclose(restored, coords1, atol=1e-11)

    # Ring bonds in TEAM_04 (ethylene carbonate) fail closed
    elems4, coords4, _, _ = parse_xyz_text(_starter_xyz_text("TEAM_04"))
    assert find_rotatable_bonds(elems4, coords4) == []
    with pytest.raises(ComplexEditorError, match="ring"):
        rotate_dihedral(elems4, coords4, 1, 2, 45.0)


def test_hard_clash_guard_and_workflow_04_05_exports(tmp_path: Path) -> None:
    assert HARD_MIN_CLASH_ANGSTROM == 1.2
    xyz_t1 = _starter_xyz_text("TEAM_01")
    state = ComplexEditorState.from_xyz(xyz_t1, smiles="C#CCOC=O", label="TEAM_01_propargyl_formate")
    state.set_partner("D2O")
    state.set_anchor_preset("carbonyl_O")

    # 1. Force steric clash (< 1.2 A) and confirm export is hard-blocked
    state.set_transform(r_angstrom=0.75)
    clashing = state.assemble()
    assert clashing["clash"]["has_clash"] is True
    assert clashing["clash"]["min_distance_angstrom"] < 1.2
    assert isinstance(clashing["clash"]["offending_pair"], tuple)
    assert len(clashing["clash"]["offending_pair"]) == 2

    blocked_xyz = tmp_path / "should_not_exist.xyz"
    with pytest.raises(StericClashError, match="steric clash"):
        export_complex_xyz_and_masses(state, blocked_xyz)
    assert not blocked_xyz.exists()

    # Inviolable 1.2 A floor: callers CANNOT lower min_dist_angstrom below 1.2 A
    bypass_xyz = tmp_path / "bypass_attempt.xyz"
    with pytest.raises(ValueError, match="1.2"):
        export_complex_xyz_and_masses(state, bypass_xyz, min_dist_angstrom=0.1)
    assert not bypass_xyz.exists()
    with pytest.raises(ValueError, match="1.2"):
        state.assemble(min_dist_angstrom=0.5)

    # Direct check_interfragment_clash unit boundary & floor check
    c_a = np.array([[0.0, 0.0, 0.0], [1.5, 0.0, 0.0]])
    c_b_close = np.array([[0.0, 1.19, 0.0]])
    c_b_ok = np.array([[0.0, 1.21, 0.0]])
    assert check_interfragment_clash(c_a, c_b_close, min_dist_angstrom=1.2)["has_clash"] is True
    assert check_interfragment_clash(c_a, c_b_close, min_dist_angstrom=1.2)["offending_pair"] == (0, 0)
    assert check_interfragment_clash(c_a, c_b_ok, min_dist_angstrom=1.2)["has_clash"] is False
    assert check_interfragment_clash(c_a, c_b_ok, min_dist_angstrom=1.2)["offending_pair"] is None
    with pytest.raises(ValueError, match="1.2"):
        check_interfragment_clash(c_a, c_b_close, min_dist_angstrom=0.1)
    with pytest.raises(ValueError, match="1.2"):
        check_interfragment_clash(c_a, c_b_ok, min_dist_angstrom=1.19)

    # Post-rounded 8-decimal XYZ boundary guard:
    # Carbonyl O at origin facing +x, H2O contact H at (0.8, 0.894427192, 0.0):
    # Raw distance = 1.200000000745 A >= 1.2 A, but 8-decimal rounded (0.80000000, 0.89442719, 0.0)
    # has distance 1.199999999255 A < 1.2 A -> MUST raise StericClashError and write zero files!
    co_monomer_xyz = "2\nCarbonyl O at origin facing +x\nC -1.20000000 0.00000000 0.00000000\nO 0.00000000 0.00000000 0.00000000\n"
    boundary_state = ComplexEditorState.from_xyz(co_monomer_xyz, label="CO_boundary")
    boundary_state.set_partner("H2O")
    boundary_state.set_anchor_preset("carbonyl_O")
    boundary_state.set_transform(r_angstrom=0.8, dx=0.0, dy=0.894427192, dz=0.0)
    boundary_assembled = boundary_state.assemble()
    assert boundary_assembled["clash"]["has_clash"] is True
    assert boundary_assembled["clash"]["min_distance_angstrom"] < 1.2
    boundary_out = tmp_path / "rounded_boundary_should_not_exist.xyz"
    with pytest.raises(StericClashError, match="steric clash"):
        export_complex_xyz_and_masses(boundary_state, boundary_out)
    assert not boundary_out.exists()

    # 2. Clash-free D2O export at realistic H-bond distance (1.9-2.8 A) -> pure LF .xyz + masses_json
    state.set_transform(r_angstrom=2.05)
    out_d2o = tmp_path / "team01_d2o.xyz"
    receipt_d2o = export_complex_xyz_and_masses(state, out_d2o)
    assert receipt_d2o["clash"]["has_clash"] is False
    assert 1.9 <= receipt_d2o["clash"]["min_distance_angstrom"] <= 2.8
    raw_xyz = out_d2o.read_bytes()
    assert b"\r" not in raw_xyz
    assert raw_xyz.endswith(b"\n")
    lines = out_d2o.read_text(encoding="utf-8").splitlines()
    assert lines[0].strip() == "13"
    assert "monomer_a_atoms=10" in lines[1]
    assert "partner_id=D2O" in lines[1]
    assert receipt_d2o["monomer_a_atoms"] == 10
    assert receipt_d2o["deuterium_count"] == 2
    assert receipt_d2o["isotopic_hill_formula"] == "C4H4D2O3"
    assert receipt_d2o["masses_json_path"] is not None

    masses_path = Path(receipt_d2o["masses_json_path"])
    assert b"\r" not in masses_path.read_bytes()
    loaded_masses = gvpt2_shard_runner.load_masses_amu_from_json(masses_path)
    elems_out, _, _, _ = parse_xyz_text(out_d2o.read_text(encoding="utf-8"))
    validated_masses, sha = gvpt2_shard_runner.validate_isotope_masses_amu(
        elems_out,
        loaded_masses,
        deuterium_count=2,
        isotopologue_mode=True,
    )
    assert validated_masses is not None and len(validated_masses) == 13
    assert sha == receipt_d2o["masses_amu_sha256"]

    # 3. Formyl-d1 export on TEAM_01 monomer + H2O
    state_d1 = ComplexEditorState.from_xyz(xyz_t1, smiles="C#CCOC=O", label="TEAM_01_d1")
    formyl_idx = detect_formyl_hydrogen_index(state_d1.monomer_a_elements, state_d1.monomer_a_coords)
    assert formyl_idx is not None
    state_d1.set_isotopologue_mode("formyl_d1")
    state_d1.set_partner("H2O")
    out_d1 = tmp_path / "team01_formyl_d1_h2o.xyz"
    receipt_d1 = export_complex_xyz_and_masses(state_d1, out_d1)
    assert receipt_d1["deuterium_count"] == 1
    assert receipt_d1["isotopic_hill_formula"] == "C4H5DO3"
    assert math.isclose(receipt_d1["masses_amu"][formyl_idx], 2.01410177812, abs_tol=1e-6)
    d1_masses_loaded = gvpt2_shard_runner.load_masses_amu_from_json(Path(receipt_d1["masses_json_path"]))
    gvpt2_shard_runner.validate_isotope_masses_amu(
        parse_xyz_text(out_d1.read_text(encoding="utf-8"))[0],
        d1_masses_loaded,
        deuterium_count=1,
        isotopologue_mode=True,
    )

    # 4. Explicit non-deuterium isotopes (13C and 18O, deuterium_count == 0) MUST emit AME2020 masses_json
    xyz_lines = xyz_t1.splitlines()
    # Replace carbonyl carbon (line index 6 = atom 4) with 13C and carbonyl oxygen (line index 7 = atom 5) with 18O
    c_parts = xyz_lines[6].split()
    o_parts = xyz_lines[7].split()
    assert c_parts[0] == "C" and o_parts[0] == "O"
    labeled_lines = list(xyz_lines)
    labeled_lines[6] = "13C " + " ".join(c_parts[1:])
    labeled_lines[7] = "18O " + " ".join(o_parts[1:])
    labeled_xyz = "\n".join(labeled_lines) + "\n"

    state_13c = ComplexEditorState.from_xyz(labeled_xyz, smiles="C#CCOC=O", label="TEAM_01_13C_18O")
    state_13c.set_partner("H2O")
    out_13c = tmp_path / "team01_13c_18o_h2o.xyz"
    receipt_13c = export_complex_xyz_and_masses(state_13c, out_13c)
    assert receipt_13c["deuterium_count"] == 0
    assert receipt_13c["has_explicit_isotopes"] is True
    assert receipt_13c["explicit_isotope_count"] == 2
    assert receipt_13c["nuclide_labels"][4] == "13C"
    assert receipt_13c["nuclide_labels"][5] == "18O"
    assert receipt_13c["masses_json_path"] is not None
    assert math.isclose(receipt_13c["masses_amu"][4], 13.003354835, abs_tol=1e-6)
    assert math.isclose(receipt_13c["masses_amu"][5], 17.999159613, abs_tol=1e-6)
    masses_13c_path = Path(receipt_13c["masses_json_path"])
    assert b"\r" not in masses_13c_path.read_bytes()
    masses_13c_loaded = gvpt2_shard_runner.load_masses_amu_from_json(masses_13c_path)
    validated_13c, sha_13c = gvpt2_shard_runner.validate_isotope_masses_amu(
        parse_xyz_text(out_13c.read_text(encoding="utf-8"))[0],
        masses_13c_loaded,
        deuterium_count=0,
        isotopologue_mode=True,
    )
    assert validated_13c is not None and len(validated_13c) == 13
    assert sha_13c == receipt_13c["masses_amu_sha256"]

    # 5. Re-exporting a natural monomer over the same stem MUST remove any stale <stem>_isotopes.json sidecar
    reexport_xyz = tmp_path / "reexport_test.xyz"
    reexport_sidecar = tmp_path / "reexport_test_isotopes.json"
    labeled_monomer_state = ComplexEditorState.from_xyz(labeled_xyz, smiles="C#CCOC=O", label="reexport_test")
    labeled_receipt = export_complex_xyz_and_masses(labeled_monomer_state, reexport_xyz)
    assert labeled_receipt["masses_json_path"] is not None
    assert reexport_sidecar.is_file()
    natural_monomer_state = ComplexEditorState.from_xyz(xyz_t1, smiles="C#CCOC=O", label="reexport_test")
    natural_receipt = export_complex_xyz_and_masses(natural_monomer_state, reexport_xyz)
    assert natural_receipt["masses_json_path"] is None
    assert not reexport_sidecar.exists()

    # 6. Atomic read-only sidecar failure MUST leave BOTH original .xyz AND sidecar untouched with zero .tmp files
    ro_dir = tmp_path / "readonly_reexport_dir"
    ro_xyz = ro_dir / "readonly_reexport.xyz"
    ro_sidecar = ro_dir / "readonly_reexport_isotopes.json"
    ro_labeled_receipt = export_complex_xyz_and_masses(labeled_monomer_state, ro_xyz)
    assert ro_labeled_receipt["masses_json_path"] is not None
    orig_ro_xyz_bytes = ro_xyz.read_bytes()
    orig_ro_sidecar_bytes = ro_sidecar.read_bytes()
    os.chmod(ro_sidecar, stat.S_IREAD)
    try:
        with pytest.raises(PermissionError):
            export_complex_xyz_and_masses(natural_monomer_state, ro_xyz)
        assert ro_xyz.read_bytes() == orig_ro_xyz_bytes
        assert ro_sidecar.read_bytes() == orig_ro_sidecar_bytes
        assert [p for p in ro_dir.iterdir() if p.suffix == ".tmp"] == []
    finally:
        os.chmod(ro_sidecar, stat.S_IREAD | stat.S_IWRITE)

    # 7. Coincident xyz_path & masses_json_path (including case-variant on Windows) and directories fail closed
    same_dir = tmp_path / "coincident_dest_dir"
    same_dir.mkdir(parents=True, exist_ok=True)
    same_dest = same_dir / "same_dest.xyz"
    sentinel_bytes = b"ORIGINAL_SENTINEL_GEOMETRY\n"
    same_dest.write_bytes(sentinel_bytes)
    with pytest.raises(ComplexEditorError, match="distinct files"):
        export_complex_xyz_and_masses(labeled_monomer_state, same_dest, masses_json_path=same_dest)
    if os.name == "nt":
        with pytest.raises(ComplexEditorError, match="distinct files"):
            export_complex_xyz_and_masses(
                labeled_monomer_state, same_dest, masses_json_path=same_dir / "SAME_DEST.xyz"
            )
    with pytest.raises(ComplexEditorError, match="not a directory"):
        export_complex_xyz_and_masses(labeled_monomer_state, same_dir)
    assert same_dest.read_bytes() == sentinel_bytes
    assert [p for p in same_dir.iterdir() if p.suffix == ".tmp"] == []

    # 7b. Existing directory at default sidecar path OR explicit masses_json_path fails closed
    sidecar_dir_guard = tmp_path / "sidecar_dir_guard"
    sidecar_dir_guard.mkdir(parents=True, exist_ok=True)
    guarded_xyz = sidecar_dir_guard / "guarded.xyz"
    guarded_xyz.write_bytes(sentinel_bytes)
    default_sidecar_dir = sidecar_dir_guard / "guarded_isotopes.json"
    default_sidecar_dir.mkdir()
    for state_variant in (labeled_monomer_state, natural_monomer_state):
        with pytest.raises(ComplexEditorError, match="not a directory"):
            export_complex_xyz_and_masses(state_variant, guarded_xyz)
    assert default_sidecar_dir.is_dir()
    assert guarded_xyz.read_bytes() == sentinel_bytes
    assert [p for p in sidecar_dir_guard.iterdir() if p.suffix == ".tmp"] == []

    explicit_dir_guard = tmp_path / "explicit_masses_dir_guard"
    explicit_dir_guard.mkdir(parents=True, exist_ok=True)
    explicit_xyz = explicit_dir_guard / "explicit_target.xyz"
    explicit_xyz.write_bytes(sentinel_bytes)
    explicit_masses_dir = explicit_dir_guard / "custom_masses_dir"
    explicit_masses_dir.mkdir()
    for state_variant in (labeled_monomer_state, natural_monomer_state):
        with pytest.raises(ComplexEditorError, match="not a directory"):
            export_complex_xyz_and_masses(state_variant, explicit_xyz, masses_json_path=explicit_masses_dir)
    assert explicit_masses_dir.is_dir()
    assert explicit_xyz.read_bytes() == sentinel_bytes
    assert [p for p in explicit_dir_guard.iterdir() if p.suffix == ".tmp"] == []


def test_molecule_viewer_html_fragment_split_and_hbond_extension() -> None:
    st = ComplexEditorState.from_xyz(_starter_xyz_text("TEAM_01"), smiles="C#CCOC=O", label="TEAM_01")
    st.set_partner("H2O")
    assembled = st.assemble()
    dimer_xyz = assembled["xyz_text"]
    hbond_pairs = assembled["hbond_pairs"]
    assert len(hbond_pairs) == 1

    rendered = molecule_viewer_html(
        dimer_xyz,
        fragment_split_index=10,
        hbond_pairs=hbond_pairs,
        viewer_height_px=300,
    )
    asset = verify_renderer_asset()
    expected_sha = hashlib.sha256(asset).hexdigest()
    expected_sri = "sha256-" + base64.b64encode(bytes.fromhex(expected_sha)).decode("ascii")
    assert expected_sha in rendered
    assert expected_sri in rendered
    assert "height:300px" in rendered
    cfg = json.loads(re.search(r"const config = (.*);", rendered).group(1))
    assert cfg["fragment_split_index"] == 10
    assert cfg["hbond_pairs"] == [list(hbond_pairs[0])]
    assert len(cfg["hbond_lines"]) == 1
    assert "start" in cfg["hbond_lines"][0] and "end" in cfg["hbond_lines"][0]

    # Fail-closed bounds checks
    with pytest.raises(ValueError, match="fragment_split_index"):
        molecule_viewer_html(dimer_xyz, fragment_split_index=0)
    with pytest.raises(ValueError, match="fragment_split_index"):
        molecule_viewer_html(dimer_xyz, fragment_split_index=13)
    with pytest.raises(ValueError, match="Invalid hbond"):
        molecule_viewer_html(dimer_xyz, hbond_pairs=[(0, 99)])
    with pytest.raises(ValueError, match="viewer_height_px"):
        molecule_viewer_html(dimer_xyz, viewer_height_px=50)


def test_molecular_complex_editor_widget_real_ipywidgets_flow(tmp_path: Path) -> None:
    received: list[dict] = []
    widget = MolecularComplexEditorWidget(
        initial_xyz=_starter_xyz_text("TEAM_01"),
        smiles="C#CCOC=O",
        label="TEAM_01_propargyl_formate",
        export_dir=tmp_path / "exports",
        on_send_to_calculation=received.append,
    )
    assert widget.state is not None
    assert widget.state.monomer_a_atoms == 10
    _assert_safe_clean_svg(widget.svg_2d_preview.value)
    assert "3Dmol" in widget.last_3d_html or "sha256-" in widget.last_3d_html
    assert not widget.dihedral_slider.disabled
    assert not widget.btn_export_and_send.disabled

    # Switch to + D2O and push into clash (< 1.2 A)
    widget.partner_selector.value = "D2O"
    assert widget.r_slider.value == 2.0
    assert not widget.btn_export_and_send.disabled
    widget.r_slider.value = 0.85
    assert widget.btn_export_and_send.disabled
    assert "Steric Clash Blocked" in widget.clash_banner.value
    assert widget.export_and_send() is None
    assert not received

    # Move back to clash-free separation, apply dihedral + rotation, export & send
    widget.r_slider.value = 2.10
    widget.rx_slider.value = 25.0
    widget.dihedral_slider.value = 45.0
    assert not widget.btn_export_and_send.disabled
    assert "Clash-Free 1:1 Complex Ready" in widget.clash_banner.value
    receipt = widget.export_and_send()
    assert receipt is not None
    assert len(received) == 1
    assert receipt["monomer_a_atoms"] == 10
    assert receipt["total_atoms"] == 13
    assert receipt["partner_id"] == "D2O"
    assert receipt["deuterium_count"] == 2
    assert Path(receipt["xyz_path"]).is_file()
    assert Path(receipt["masses_json_path"]).is_file()
    assert "monomer_a_atoms=10" in widget.export_status.value


def test_inapplicable_isotopologue_and_partner_mislabeling_fail_closed(tmp_path: Path) -> None:
    """Verify inapplicable isotopologues (e.g. formyl_d1 on carbonates) and unbacked partners fail closed."""
    manifest = _load_manifest()
    ec_xyz = _starter_xyz_text("TEAM_04")
    ec_elems, ec_coords, _, _ = parse_xyz_text(ec_xyz)
    assert detect_formyl_hydrogen_index(ec_elems, ec_coords) is None

    # 1. Widget dynamically restricts isotopologue options across all 6 CHEM 312 teams
    widget = MolecularComplexEditorWidget(export_dir=tmp_path / "widget_exports")
    assert [val for _, val in widget.isotopologue_selector.options] == ["none"]
    assert widget.btn_export_and_send.disabled is True
    assert widget.btn_reset_pose.disabled is True

    for team_id, entry in manifest["teams"].items():
        widget.load_monomer(_starter_xyz_text(team_id), smiles=entry["canonical_smiles"], label=team_id)
        option_vals = [val for _, val in widget.isotopologue_selector.options]
        assert widget.isotopologue_selector.value == "none"
        if team_id in {"TEAM_01", "TEAM_02", "TEAM_03"}:
            assert option_vals == ["none", "formyl_d1"]
        else:
            assert option_vals == ["none"], f"{team_id} has no formyl H and must not offer formyl_d1"

    # 2. Load TEAM_04 (ethylene carbonate): verify formyl_d1 is absent, and forcing it programmatically
    #    disables export, renders role='alert', and writes zero files
    received: list[dict] = []
    ec_widget = MolecularComplexEditorWidget(
        initial_xyz=ec_xyz,
        smiles="O=C1OCCO1",
        label="TEAM_04_ethylene_carbonate",
        export_dir=tmp_path / "forced_widget_out",
        on_send_to_calculation=received.append,
    )
    assert [val for _, val in ec_widget.isotopologue_selector.options] == ["none"]
    assert ec_widget.isotopologue_selector.value == "none"
    assert ec_widget.btn_export_and_send.disabled is False

    ec_widget.viewer_3d_output.outputs = (
        {"output_type": "display_data", "data": {"text/html": "<div>prior-3d</div>"}, "metadata": {}},
    )
    ec_widget.isotopologue_selector.options = list(ISOTOPOLOGUE_OPTIONS)
    ec_widget.isotopologue_selector.value = "formyl_d1"
    assert ec_widget.btn_export_and_send.disabled is True
    assert ec_widget.last_assembled is None
    assert ec_widget.last_3d_html == ""
    assert ec_widget.viewer_3d_output.outputs == ()
    assert "role='alert'" in ec_widget.clash_banner.value
    assert "formyl_d1" in ec_widget.clash_banner.value
    forced_dir = tmp_path / "forced_widget_out"
    assert ec_widget.export_and_send(out_dir=forced_dir) is None
    assert not forced_dir.exists() or list(forced_dir.iterdir()) == []
    assert not received
    assert "role='alert'" in ec_widget.export_status.value

    # 2b. Pre-deuterated formyl D (already mass number 2) MUST NOT offer formyl_d1 and MUST fail closed
    t1_xyz = _starter_xyz_text("TEAM_01")
    t1_elems, t1_coords, _, _ = parse_xyz_text(t1_xyz)
    t1_formyl_idx = detect_formyl_hydrogen_index(t1_elems, t1_coords)
    assert t1_formyl_idx is not None
    t1_lines = t1_xyz.splitlines()
    formyl_fields = t1_lines[2 + t1_formyl_idx].split()
    assert formyl_fields[0] == "H"
    t1_lines[2 + t1_formyl_idx] = "D " + " ".join(formyl_fields[1:])
    pre_deuterated_xyz = "\n".join(t1_lines) + "\n"

    pre_d_widget = MolecularComplexEditorWidget(
        initial_xyz=pre_deuterated_xyz,
        smiles="C#CCOC=O",
        label="TEAM_01_pre_deuterated",
        export_dir=tmp_path / "pre_d_out",
    )
    assert [val for _, val in pre_d_widget.isotopologue_selector.options] == ["none"]
    assert pre_d_widget.isotopologue_selector.value == "none"

    pre_d_state = ComplexEditorState.from_xyz(pre_deuterated_xyz, smiles="C#CCOC=O", label="TEAM_01_pre_d")
    with pytest.raises(ComplexEditorError, match="already carries mass number 2"):
        pre_d_state.set_isotopologue_mode("formyl_d1")
    pre_d_state.isotopologue_mode = "formyl_d1"
    pre_d_fail_xyz = tmp_path / "pre_d_formyl_d1_must_not_exist.xyz"
    with pytest.raises(ComplexEditorError, match="already carries mass number 2"):
        export_complex_xyz_and_masses(pre_d_state, pre_d_fail_xyz)
    assert not pre_d_fail_xyz.exists()
    # Natural ("none") mode still preserves the pre-existing formyl D in masses_json and draft_xyz_text
    pre_d_state.set_isotopologue_mode("none")
    pre_d_ok = export_complex_xyz_and_masses(pre_d_state, tmp_path / "pre_d_preserved.xyz")
    assert pre_d_ok["deuterium_count"] == 1
    assert pre_d_ok["draft_xyz_text"].splitlines()[2 + t1_formyl_idx].split()[0] == "D"
    assert pre_d_ok["xyz_text"].splitlines()[2 + t1_formyl_idx].split()[0] == "H"

    # 3. Direct ComplexEditorState & export_complex_xyz_and_masses fail-closed guards
    ec_state = ComplexEditorState.from_xyz(ec_xyz, smiles="O=C1OCCO1", label="TEAM_04")
    ec_state.set_isotopologue_mode("parent")
    assert ec_state.isotopologue_mode == "none"
    with pytest.raises(ComplexEditorError, match="formyl_d1"):
        ec_state.set_isotopologue_mode("formyl_d1")
    assert ec_state.isotopologue_mode == "none"

    # Direct attribute mutation cannot bypass fail-closed export
    ec_state.isotopologue_mode = "formyl_d1"
    with pytest.raises(ComplexEditorError, match="formyl_d1"):
        ec_state.assemble()
    ec_d1_path = tmp_path / "ec_formyl_d1_must_not_exist.xyz"
    with pytest.raises(ComplexEditorError, match="formyl_d1"):
        export_complex_xyz_and_masses(ec_state, ec_d1_path)
    assert not ec_d1_path.exists()
    assert not ec_d1_path.with_name(f"{ec_d1_path.stem}_isotopes.json").exists()

    # Unknown isotopologue mode also fails closed
    ec_state.isotopologue_mode = "perdeutero_bogus"
    with pytest.raises(ComplexEditorError, match="Unsupported isotopologue"):
        export_complex_xyz_and_masses(ec_state, ec_d1_path)
    assert not ec_d1_path.exists()

    # Reloading Monomer A from a formate (formyl_d1 active) onto a carbonate resets isotopologue_mode
    reload_state = ComplexEditorState.from_xyz(_starter_xyz_text("TEAM_01"), label="TEAM_01")
    reload_state.set_isotopologue_mode("formyl_d1")
    assert reload_state.isotopologue_mode == "formyl_d1"
    reload_state.load_monomer_xyz(ec_xyz, smiles="O=C1OCCO1", label="TEAM_04")
    assert reload_state.isotopologue_mode == "none"
    assert reload_state.assemble()["isotopologue_mode"] == "none"

    # Unbacked CUSTOM partner fails closed instead of silently exporting a monomer under a partner label
    reload_state.partner_name = "CUSTOM"
    reload_state.custom_partner = None
    custom_err_path = tmp_path / "missing_custom_partner.xyz"
    with pytest.raises(ComplexEditorError, match="CUSTOM"):
        export_complex_xyz_and_masses(reload_state, custom_err_path)
    assert not custom_err_path.exists()

    # Missing chemical anchor motif is explicitly labeled as fallback in XYZ comment & receipt
    reload_state.set_partner("H2O")
    reload_state.set_anchor_preset("terminal_alkyne_pi")
    fallback_assembled = reload_state.assemble()
    assert fallback_assembled["anchor_found"] is False
    assert "anchor=terminal_alkyne_pi_fallback" in fallback_assembled["xyz_text"].splitlines()[1]


def test_missing_starter_xyz_clears_stale_team_editor_geometry(tmp_path: Path) -> None:
    """Loading Team B without a starter .xyz MUST clear Team A's loaded editor geometry & disable export."""
    student_repo = _init_student_private_repo(
        tmp_path / "student_missing_starter_repo",
        "https://github.com/bob-chem/CoChem-BASE.git",
    )
    # Remove TEAM_05 starter .xyz and corrupt TEAM_03 starter .xyz with invalid UTF-8 ONLY inside
    # the temporary repo copy (never touch repo examples/student_inputs/)
    removed_any = False
    for xyz_file in (student_repo / "examples" / "student_inputs").glob("chem312_team5_*.xyz"):
        xyz_file.unlink()
        removed_any = True
    assert removed_any
    corrupted_any = False
    for xyz_file in (student_repo / "examples" / "student_inputs").glob("chem312_team3_*.xyz"):
        xyz_file.write_bytes(b"\xff\xfe\x00invalid-utf8-starter\n")
        corrupted_any = True
    assert corrupted_any

    art_dir = tmp_path / "missing_starter_artifacts"
    env = dict(
        os.environ,
        PYTHONPATH=os.pathsep.join(source_paths(REPO_ROOT)),
        PYTHONDONTWRITEBYTECODE="1",
        COCHEM_ARTIFACT_DIR=str(art_dir),
        COCHEM_CONFIG=str(tmp_path / "absent-registry.json"),
        COCHEM_PORTAL_REPO_ROOT=str(student_repo),
        COCHEM_STUDENT_AUTO_SETUP="0",
        COCHEM_STUDENT_AUTO_REMOTE_CHECK="0",
    )
    completed = subprocess.run(
        [
            sys.executable,
            "-B",
            str(Path(__file__).resolve()),
            "gui_missing_starter_clears_editor",
            str(student_repo),
            str(art_dir),
            str(tmp_path / "stale_export_dir"),
        ],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=90,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def _exercise_gui_missing_starter_clears_editor(
    student_repo: Path,
    art_dir: Path,
    stale_export_dir: Path,
) -> None:
    from cochem_base.portal_binding import load_binding_file
    from ui.voila_layout.cochem_gui import CoChemGUI

    gui = CoChemGUI()
    for worker_name in ("_student_setup_initial_worker", "_research_capability_worker"):
        worker = getattr(gui, worker_name, None)
        if worker is not None:
            worker.join(timeout=15)
            assert not worker.is_alive()

    gui.course_selector.value = "CHEM312"

    # 1. Load TEAM_01 (has starter .xyz) -> editor loaded and export enabled
    uri_t1 = "cochem://bind/v1/2027SP/CHEM312/TEAM_01/SEAT_A/PRJ-PF01/a1b2c3d4"
    res1 = gui._load_target_dossier_link(_encode_cure_bind_link(uri_t1), repo_root=student_repo)
    assert res1["ok"] is True
    assert res1["starter_loaded"] is True
    assert gui.complex_editor_widget.state is not None
    assert gui.complex_editor_widget.state.monomer_a_atoms == 10
    assert gui.complex_editor_widget.btn_export_and_send.disabled is False
    assert gui.complex_editor_widget.btn_reset_pose.disabled is False
    assert "sha256-" in gui.complex_editor_widget.last_3d_html
    assert [val for _, val in gui.complex_editor_widget.isotopologue_selector.options] == ["none", "formyl_d1"]
    gui.complex_editor_widget.viewer_3d_output.outputs = (
        {"output_type": "display_data", "data": {"text/html": "<div>team01-3d</div>"}, "metadata": {}},
    )

    # 2. Load TEAM_05 (valid dossier & TargetCard, starter .xyz missing) ->
    #    Team 01 geometry MUST be completely cleared and export disabled!
    uri_t5 = "cochem://bind/v1/2027SP/CHEM312/TEAM_05/SEAT_B/PRJ-PC05/5678efab"
    res5 = gui._load_target_dossier_link(_encode_cure_bind_link(uri_t5), repo_root=student_repo)
    assert res5["ok"] is True
    assert res5["starter_loaded"] is False
    assert res5["starter_xyz_relative_path"] is None
    assert res5["assembled"] == {}
    assert load_binding_file(student_repo)["team_id"] == "TEAM_05"
    assert "TEAM_05" in gui.target_dossier_card.value
    assert gui.complex_editor_widget.state is None
    assert gui.complex_editor_widget.last_assembled is None
    assert gui.complex_editor_widget.last_3d_html == ""
    assert gui.complex_editor_widget.viewer_3d_output.outputs == ()
    assert gui.complex_editor_widget.last_export_receipt is None
    assert gui._last_complex_export_receipt is None
    assert gui.complex_editor_widget.btn_export_and_send.disabled is True
    assert gui.complex_editor_widget.btn_reset_pose.disabled is True
    assert [val for _, val in gui.complex_editor_widget.isotopologue_selector.options] == ["none"]
    assert "TEAM_01" not in gui.complex_editor_widget.svg_2d_preview.value
    assert "propargyl" not in gui.complex_editor_widget.svg_2d_preview.value.lower()
    assert "role='alert'" in gui.complex_editor_widget.clash_banner.value
    assert "TEAM_05" in gui.complex_editor_widget.clash_banner.value
    assert gui.complex_editor_widget.export_and_send(out_dir=stale_export_dir) is None
    assert not stale_export_dir.exists()

    # 3. Load TEAM_04 (valid starter .xyz present) -> editor recovers cleanly without formyl_d1 option
    uri_t4 = "cochem://bind/v1/2027SP/CHEM312/TEAM_04/SEAT_C/PRJ-EC04/90abcdef"
    res4 = gui._load_target_dossier_link(_encode_cure_bind_link(uri_t4), repo_root=student_repo)
    assert res4["ok"] is True
    assert res4["starter_loaded"] is True
    assert gui.complex_editor_widget.state is not None
    assert "TEAM_04" in gui.complex_editor_widget.state.monomer_a_label
    assert gui.complex_editor_widget.btn_export_and_send.disabled is False
    assert [val for _, val in gui.complex_editor_widget.isotopologue_selector.options] == ["none"]

    # 4. Load TEAM_03 (invalid UTF-8 starter .xyz) -> MUST catch UnicodeDecodeError,
    #    clear Team 04 geometry & viewer outputs, and disable export!
    gui.complex_editor_widget.viewer_3d_output.outputs = (
        {"output_type": "display_data", "data": {"text/html": "<div>team04-3d</div>"}, "metadata": {}},
    )
    uri_t3 = "cochem://bind/v1/2027SP/CHEM312/TEAM_03/SEAT_L/PRJ-TFE3/fedcba09"
    res3 = gui._load_target_dossier_link(_encode_cure_bind_link(uri_t3), repo_root=student_repo)
    assert res3["ok"] is True
    assert res3["starter_loaded"] is False
    assert load_binding_file(student_repo)["team_id"] == "TEAM_03"
    assert gui.complex_editor_widget.state is None
    assert gui.complex_editor_widget.last_assembled is None
    assert gui.complex_editor_widget.last_3d_html == ""
    assert gui.complex_editor_widget.viewer_3d_output.outputs == ()
    assert gui.complex_editor_widget.btn_export_and_send.disabled is True
    assert "TEAM_04" not in gui.complex_editor_widget.svg_2d_preview.value
    assert "could not be parsed" in gui.complex_editor_widget.clash_banner.value
    assert gui.complex_editor_widget.export_and_send(out_dir=stale_export_dir) is None
    assert not stale_export_dir.exists()


def test_cochem_gui_one_step_course_panel_dossier_link_and_3d_editor_end_to_end(tmp_path: Path) -> None:
    """Exercise the real CoChemGUI 1-step Course Dropdown, CHEM 312 Target Dossier Link,
    fail-closed security guards, T-01 state preservation, and 3D Complex Editor in a fresh child process."""
    student_repo = _init_student_private_repo(
        tmp_path / "student_public_fork",
        "https://github.com/alice-chem/CoChem-BASE.git",
    )
    renamed_private_repo = _init_student_private_repo(
        tmp_path / "student_renamed_private",
        "https://github.com/alice-chem/chem312-private-lab.git",
    )
    upstream_repo = _init_student_private_repo(
        tmp_path / "upstream_checkout",
        "https://github.com/ProfJJK-CoChem/CoChem-BASE.git",
    )
    art_dir = tmp_path / "gui_artifacts"
    env = dict(
        os.environ,
        PYTHONPATH=os.pathsep.join(source_paths(REPO_ROOT)),
        PYTHONDONTWRITEBYTECODE="1",
        COCHEM_ARTIFACT_DIR=str(art_dir),
        COCHEM_CONFIG=str(tmp_path / "absent-registry.json"),
        COCHEM_PORTAL_REPO_ROOT=str(student_repo),
        COCHEM_STUDENT_AUTO_SETUP="0",
        COCHEM_STUDENT_AUTO_REMOTE_CHECK="0",
    )
    completed = subprocess.run(
        [
            sys.executable,
            "-B",
            str(Path(__file__).resolve()),
            "gui_t04_e2e",
            str(student_repo),
            str(upstream_repo),
            str(art_dir),
            str(renamed_private_repo),
        ],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=90,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def _exercise_gui_t04_e2e(
    student_repo: Path,
    upstream_repo: Path,
    art_dir: Path,
    renamed_private_repo: Path,
) -> None:
    from cochem_base import course_loader as cl
    from cochem_base.portal_binding import BINDING_RELATIVE_PATH, load_binding_file
    from ui.voila_layout.cochem_gui import CoChemGUI

    gui = CoChemGUI()
    for worker_name in ("_student_setup_initial_worker", "_research_capability_worker"):
        worker = getattr(gui, worker_name, None)
        if worker is not None:
            worker.join(timeout=15)
            assert not worker.is_alive()

    # 1. Verify 1-step canonical course dropdown & synced backward-compat radio attribute
    assert tuple(gui.course_selector.options) == cl.CANONICAL_UI_COURSES
    assert gui.course_selector.value == "NONE"
    assert gui.course_mode_selector.value == "research"
    assert gui.course_mode_selector.layout.display == "none"
    assert gui.chem312_dossier_panel.layout.display == "none"
    assert len(gui._initial_library_state_models) == 15

    # 2. Select CHEM 312 -> immediately reveals Target Dossier Link box & button
    gui.course_selector.value = "CHEM312"
    assert gui.course_mode_selector.value == "course"
    assert gui.chem312_dossier_panel.layout.display == ""
    assert "cochem://bind/v1/" in gui.target_dossier_link_input.placeholder
    assert gui.btn_load_target_dossier.description == "Load Target Dossier & Open 3D Complex Editor"

    # 3. Fail-closed rejection of ?token=, ?session=, drive.google.com, docs.google.com, PII,
    #    clearing rejected input from widget and NEVER echoing raw secrets/tokens in alert HTML
    raw_t1_uri = "cochem://bind/v1/2027SP/CHEM312/TEAM_01/SEAT_A/PRJ-PF01/a1b2c3d4"
    encoded_t1 = base64.urlsafe_b64encode(raw_t1_uri.encode("utf-8")).decode("ascii").rstrip("=")
    bad_inputs_with_sentinels = [
        (
            f"https://script.google.com/a/macros/cumberland.edu/s/demo/exec?token=SUPER_SECRET_TOK99#cureBind={encoded_t1}",
            "SUPER_SECRET_TOK99",
        ),
        (
            f"https://script.google.com/a/macros/cumberland.edu/s/demo/exec?session=SESS_PRIVATE_77#cureBind={encoded_t1}",
            "SESS_PRIVATE_77",
        ),
        (
            f"https://drive.google.com/file/d/DRIVE_FILE_SECRET_88/view#cureBind={encoded_t1}",
            "DRIVE_FILE_SECRET_88",
        ),
        (
            f"https://docs.google.com/document/d/DOCS_SECRET_66/edit#cureBind={encoded_t1}",
            "DOCS_SECRET_66",
        ),
        (
            f"https://portal.example.edu/student@cumberland.edu#cureBind={encoded_t1}",
            "student@cumberland.edu",
        ),
        (
            f"https://portal.example.edu/A00123456#cureBind={encoded_t1}",
            "A00123456",
        ),
        (
            "cochem://bind/v1/BAD_TERM_SECRET42/CHEM312/TEAM_01/SEAT_A/PRJ-PF01/a1b2c3d4",
            "BAD_TERM_SECRET42",
        ),
    ]
    for bad, secret_sentinel in bad_inputs_with_sentinels:
        gui.target_dossier_link_input.value = bad
        gui.btn_load_target_dossier.click()
        assert gui.target_dossier_link_input.value == ""
        assert "role='alert'" in gui.target_dossier_status.value
        assert "rejected" in gui.target_dossier_status.value.lower()
        assert secret_sentinel not in gui.target_dossier_status.value
        assert gui.target_dossier_card.layout.display == "none"
        assert not (student_repo / BINDING_RELATIVE_PATH).exists()

    # 4. Submit valid zero-PII #cureBind= link -> binds student repo, displays dossier, loads 3D editor
    portal_link = _encode_cure_bind_link(raw_t1_uri)
    gui.target_dossier_link_input.value = portal_link
    gui.btn_load_target_dossier.click()

    assert (student_repo / BINDING_RELATIVE_PATH).is_file()
    saved_binding = load_binding_file(student_repo)
    assert saved_binding["team_id"] == "TEAM_01"
    assert saved_binding["binding_uri"] == raw_t1_uri
    assert saved_binding["repo_owner"] == "alice-chem"
    assert saved_binding["repo_name"] == "CoChem-BASE"
    assert saved_binding["repo_visibility"] == "public"
    assert saved_binding["is_template_clone"] is False

    # Ruling 1a: Renamed private repo fails closed for CHEM312 while CHEM490 preserves private template
    renamed_res = gui._load_target_dossier_link(portal_link, repo_root=renamed_private_repo)
    assert renamed_res["ok"] is False
    assert renamed_res["binding_written"] is False
    assert renamed_res["error_code"] == "INVALID_GIT_ORIGIN"
    assert not (renamed_private_repo / BINDING_RELATIVE_PATH).exists()

    from cochem_base.portal_binding import parse_binding_uri, write_project_binding
    chem490_binding = parse_binding_uri("cochem://bind/v1/2027SP/CHEM490/TEAM_01/SEAT_L/PRJ-R490/1234abcd")
    write_project_binding(renamed_private_repo, chem490_binding)
    saved_490 = load_binding_file(renamed_private_repo)
    assert saved_490["course"] == "CHEM490"
    assert saved_490["repo_name"] == "chem312-private-lab"
    assert saved_490["repo_visibility"] == "private"
    assert saved_490["is_template_clone"] is True

    saved_mode = cl.load_course_mode_state(artifact_dir=art_dir)
    assert saved_mode["is_course"] is True
    assert saved_mode["selected_course_id"] == "CHEM312"
    assert saved_mode["target_dossier_link"] == raw_t1_uri
    assert saved_mode["team_id"] == "TEAM_01"

    # Verify offline Wave 8 Dossier summary + Consensus URL + Safety Locks + TargetCard metadata
    assert gui.target_dossier_card.layout.display == ""
    card_html = gui.target_dossier_card.value
    assert "Team 01: Propargyl Formate" in card_html
    assert "https://consensus.app/search/conduct-a-comprehensive-peer-reviewed-scientific-l/er9iveVnQhm6ZuMjUOt8Ew/" in card_html
    assert "target='_blank' rel='noopener noreferrer'" in card_html
    assert "Propargyl Alcohol" in card_html
    assert "C#CCOC=O" in card_html
    assert "KDIDLLIMHZHOHO" in card_html

    # Verify 2D/3D Complex Editor auto-loaded Team 1 starter monomer (10 atoms)
    assert gui.complex_editor_container.layout.display == ""
    assert gui.complex_editor_widget.state is not None
    assert gui.complex_editor_widget.state.monomer_a_atoms == 10
    _assert_safe_clean_svg(gui.complex_editor_widget.svg_2d_preview.value)
    assert "sha256-" in gui.complex_editor_widget.last_3d_html

    # Dock + D2O, export & send to Calculation draft -> preserves D labels in matrix_geometry
    # parsed by _update_isotope_selectors while disk .xyz + masses_json pass gvpt2_shard_runner
    gui.complex_editor_widget.partner_selector.value = "D2O"
    receipt = gui.complex_editor_widget.export_and_send()
    assert receipt is not None
    assert receipt["monomer_a_atoms"] == 10
    assert receipt["total_atoms"] == 13
    assert "monomer_a_atoms=10" in gui.matrix_geometry.value
    assert gui.student_fragment_atoms.value == "1,2,3,4,5,6,7,8,9,10;11,12,13"
    draft_d2o_tokens = [line.split()[0] for line in gui.matrix_geometry.value.splitlines()[2:] if line.strip()]
    assert draft_d2o_tokens[-3:] == ["16O", "D", "D"]
    assert gui._isotope_selector_parent_nuclides[-3:] == ("16O", "2H", "2H")
    assert [sel.value for sel in gui.isotope_selectors[-3:]] == ["16O", "2H", "2H"]
    disk_d2o_elems = parse_xyz_text(Path(receipt["xyz_path"]).read_text(encoding="utf-8"))[0]
    assert disk_d2o_elems[-3:] == ["O", "H", "H"]
    gvpt2_shard_runner.validate_isotope_masses_amu(
        disk_d2o_elems,
        gvpt2_shard_runner.load_masses_amu_from_json(Path(receipt["masses_json_path"])),
        deuterium_count=2,
        isotopologue_mode=True,
    )

    # Switch partner to NONE and enable formyl_d1 -> preserves formyl D in matrix_geometry & _update_isotope_selectors,
    # clears stale dimer fragment indices, and disk .xyz + masses_json pass gvpt2_shard_runner
    formyl_idx = detect_formyl_hydrogen_index(
        gui.complex_editor_widget.state.monomer_a_elements,
        gui.complex_editor_widget.state.monomer_a_coords,
    )
    assert formyl_idx is not None
    gui.complex_editor_widget.partner_selector.value = "NONE"
    gui.complex_editor_widget.isotopologue_selector.value = "formyl_d1"
    d1_receipt = gui.complex_editor_widget.export_and_send()
    assert d1_receipt is not None
    assert d1_receipt["monomer_a_atoms"] == 10
    assert d1_receipt["total_atoms"] == 10
    assert d1_receipt["deuterium_count"] == 1
    assert gui.student_fragment_atoms.value == ""
    draft_d1_tokens = [line.split()[0] for line in gui.matrix_geometry.value.splitlines()[2:] if line.strip()]
    assert draft_d1_tokens[formyl_idx] == "D"
    assert gui._isotope_selector_parent_nuclides[formyl_idx] == "2H"
    assert gui.isotope_selectors[formyl_idx].value == "2H"
    disk_d1_elems = parse_xyz_text(Path(d1_receipt["xyz_path"]).read_text(encoding="utf-8"))[0]
    assert disk_d1_elems[formyl_idx] == "H"
    gvpt2_shard_runner.validate_isotope_masses_amu(
        disk_d1_elems,
        gvpt2_shard_runner.load_masses_amu_from_json(Path(d1_receipt["masses_json_path"])),
        deuterium_count=1,
        isotopologue_mode=True,
    )

    # Reset isotopologue to natural monomer and export -> 10-atom natural monomer in matrix_geometry
    gui.complex_editor_widget.isotopologue_selector.value = "none"
    monomer_receipt = gui.complex_editor_widget.export_and_send()
    assert monomer_receipt is not None
    assert monomer_receipt["monomer_a_atoms"] == 10
    assert monomer_receipt["total_atoms"] == 10
    assert gui.student_fragment_atoms.value == ""
    assert gui.matrix_geometry.value.splitlines()[0].strip() == "10"

    # 5. Guard #5 (Opus V-A6): preserve target_dossier_link & team_id when save_course_mode_state runs again
    gui.course_selector.value = "CHEM410"
    assert gui.chem312_dossier_panel.layout.display == "none"
    preserved = cl.load_course_mode_state(artifact_dir=art_dir)
    assert preserved["is_course"] is True
    assert preserved["selected_course_id"] == "CHEM410"
    assert preserved["target_dossier_link"] == raw_t1_uri
    assert preserved["team_id"] == "TEAM_01"

    # 6. Upstream ProfJJK-CoChem checkout fails closed completely:
    #    ok=False, .cochem/project_binding.json NOT written, persisted state unchanged,
    #    editor & dossier card NOT replaced with rejected TEAM_04, input cleared, non-echoing alert
    raw_t4_uri = "cochem://bind/v1/2027SP/CHEM312/TEAM_04/SEAT_L2/PRJ-EC04/1234abcd"
    state_before_upstream = cl.load_course_mode_state(artifact_dir=art_dir)
    card_before_upstream = gui.target_dossier_card.value
    label_before_upstream = gui.complex_editor_widget.state.monomer_a_label
    gui.target_dossier_link_input.value = raw_t4_uri
    upstream_res = gui._load_target_dossier_link(raw_t4_uri, repo_root=upstream_repo)
    assert upstream_res["ok"] is False
    assert upstream_res["binding_written"] is False
    assert upstream_res["error_code"] == "UPSTREAM_REPO_FORBIDDEN"
    assert not (upstream_repo / BINDING_RELATIVE_PATH).exists()
    assert gui.target_dossier_link_input.value == ""
    assert "role='alert'" in gui.target_dossier_status.value
    assert "PRJ-EC04" not in gui.target_dossier_status.value
    assert "1234abcd" not in gui.target_dossier_status.value
    assert cl.load_course_mode_state(artifact_dir=art_dir) == state_before_upstream
    assert gui.target_dossier_card.value == card_before_upstream
    assert gui.complex_editor_widget.state.monomer_a_label == label_before_upstream
    assert "TEAM_04" not in gui.complex_editor_widget.state.monomer_a_label

    # 7. Switch back to No course ("NONE") -> clears course state & syncs course_mode_selector="research"
    gui.course_selector.value = "NONE"
    assert gui.course_mode_selector.value == "research"
    assert gui.chem312_dossier_panel.layout.display == "none"
    cleared = cl.load_course_mode_state(artifact_dir=art_dir)
    assert cleared["is_course"] is False
    assert cleared["selected_course_id"] is None
    assert cleared["target_dossier_link"] is None
    assert cleared["team_id"] is None


def test_single_course_selector_lockstep_when_cure_installed(tmp_path: Path) -> None:
    """Verify zero second-dropdown divergence when CoChem-CURE is installed (V-A6 Blocker 1)."""
    cure_src = tmp_path / "cure_pkg"
    pkg_dir = cure_src / "cochem_cure"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    (pkg_dir / "__init__.py").write_text(
        'from cochem_cure import provider\n__all__ = ["provider"]\n',
        encoding="utf-8",
        newline="\n",
    )
    (pkg_dir / "provider.py").write_text(
        '''"""Real temporary cochem.course-provider/1 fixture with CHEM312 (open-source) and CHEM410 (ORCA)."""
SCHEMA_VERSION = "cochem.course-provider/1"

_COURSES = {
    "CHEM312": {
        "course_id": "CHEM312",
        "title": "Organic Chemistry II CURE",
        "institution": "Cumberland University",
        "summary": "Open-source CURE track.",
        "engines": ["xTB", "PySCF", "CREST"],
        "licensed_engines_allowed": False,
        "milestones": [{"id": "M1", "title": "Monomer"}],
    },
    "CHEM410": {
        "course_id": "CHEM410",
        "title": "Physical Chemistry I",
        "institution": "Cumberland University",
        "summary": "Quantum mechanics track authorizing ORCA.",
        "engines": ["ORCA 6.1.1"],
        "licensed_engines_allowed": ["orca"],
        "milestones": [{"id": "P1", "title": "Thermochemistry"}],
    },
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
    return {"course_id": cid, "profile": get_course_profile(cid), "milestones": get_course_milestones(cid)}
''',
        encoding="utf-8",
        newline="\n",
    )

    art_dir = tmp_path / "cure_lockstep_artifacts"
    env = dict(
        os.environ,
        PYTHONPATH=os.pathsep.join([str(cure_src), *source_paths(REPO_ROOT)]),
        PYTHONDONTWRITEBYTECODE="1",
        COCHEM_ARTIFACT_DIR=str(art_dir),
        COCHEM_CONFIG=str(tmp_path / "absent-registry.json"),
        COCHEM_STUDENT_AUTO_SETUP="0",
        COCHEM_STUDENT_AUTO_REMOTE_CHECK="0",
    )
    completed = subprocess.run(
        [sys.executable, "-B", str(Path(__file__).resolve()), "gui_cure_lockstep", str(art_dir)],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=90,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def _exercise_gui_cure_lockstep(art_dir: Path) -> None:
    from cochem_base import course_loader as cl
    from ui.voila_layout.cochem_gui import CoChemGUI

    assert cl.is_cure_installed() is True
    gui = CoChemGUI()
    for worker_name in ("_student_setup_initial_worker", "_research_capability_worker"):
        worker = getattr(gui, worker_name, None)
        if worker is not None:
            worker.join(timeout=15)
            assert not worker.is_alive()

    # 1. Primary 1-step selector chooses CHEM312 -> second dropdown stays hidden, CHEM312 policy & state active
    gui.course_selector.value = "CHEM312"
    assert gui.cure_course_selector.layout.display == "none"
    assert gui.chem312_dossier_panel.layout.display == ""
    assert gui.cure_course_selector.value == "CHEM312"
    assert cl.load_course_mode_state(artifact_dir=art_dir)["selected_course_id"] == "CHEM312"
    auth_312, _ = gui._licensed_engines_policy()
    assert auth_312 == frozenset()

    # 2. Programmatic change on legacy cure_course_selector to CHEM410 keeps second dropdown hidden,
    #    syncs course_selector, hides CHEM312 panel, updates persisted state, and updates policy atomically
    gui.cure_course_selector.value = "CHEM410"
    assert gui.cure_course_selector.layout.display == "none"
    assert gui.course_selector.value == "CHEM410"
    assert gui.chem312_dossier_panel.layout.display == "none"
    assert cl.load_course_mode_state(artifact_dir=art_dir)["selected_course_id"] == "CHEM410"
    auth_410, _ = gui._licensed_engines_policy()
    assert auth_410 == frozenset({"orca"})

    # 3. GitHub Actions engine choices, execution gate, and job preparation enforce _licensed_engines_policy()
    # Synthetic prior widget state tests local UI restriction controls only (matching
    # tests/ui/test_optional_licensed_engines.py:77-112); not a live GitHub check or external readiness claim.
    target = ("course-organization/student-chem312", "main")
    gui.matrix_geometry.value = _starter_xyz_text("TEAM_01")
    gui.calc_env_dropdown.value = "github-actions"
    gui.gh_repo_input.value = target[0]
    gui.gh_branch_input.value = target[1]
    gui._remote_engine_target = target
    gui._remote_engine_availability = {
        "orca": {"status": "available", "provisionable": True, "reason": "Synthetic prior state for control regression; no external readiness claim."},
        "cfour": {"status": "available", "provisionable": True, "reason": "Synthetic prior state for control regression; no external readiness claim."},
    }
    gui._actions_admission_checked = target

    # Under CHEM410 (ORCA authorized, CFOUR denied): ORCA selectable & preparable; CFOUR omitted
    gui._refresh_engine_choices()
    opts_410 = {val for _, val in gui.matrix_engine.options}
    assert "ORCA" in opts_410 and "CFOUR" not in opts_410 and "XTB" in opts_410
    gui.matrix_engine.value = "ORCA"
    gui._refresh_execution_gate()
    assert not gui.btn_execute.disabled
    gui._prepare_actions_job()
    assert gui._last_actions_job is not None and gui._last_actions_job["config"]["engine"] == "orca"

    # Switching to open-source-only CHEM312 removes ORCA from GitHub Actions choices, disables execution gate,
    # and blocks ORCA job preparation even while archive availability stays provisionable=True
    gui.course_selector.value = "CHEM312"
    assert gui.cure_course_selector.layout.display == "none"
    assert gui.cure_course_selector.value == "CHEM312"
    assert gui.chem312_dossier_panel.layout.display == ""
    assert cl.load_course_mode_state(artifact_dir=art_dir)["selected_course_id"] == "CHEM312"
    auth_312_again, _ = gui._licensed_engines_policy()
    assert auth_312_again == frozenset()
    opts_312 = {val for _, val in gui.matrix_engine.options}
    assert "ORCA" not in opts_312 and "CFOUR" not in opts_312 and "XTB" in opts_312
    assert gui.matrix_engine.value is None
    assert gui.btn_execute.disabled
    assert gui._last_actions_job is None
    gui._prepare_actions_job()
    assert gui._last_actions_job is None

    # Switching back to CHEM410 re-enables ORCA cleanly; prepare an ORCA job and test ALL reset paths
    # clear _last_actions_job AND actions_job_download immediately via finally-guarded refresh
    gui.course_selector.value = "CHEM410"
    assert gui.cure_course_selector.layout.display == "none"
    opts_410_again = {val for _, val in gui.matrix_engine.options}
    assert "ORCA" in opts_410_again and "CFOUR" not in opts_410_again

    # 4a. Prepare ORCA job in CHEM410 -> reset via course_selector.value = "NONE"
    gui.matrix_engine.value = "ORCA"
    gui._prepare_actions_job()
    assert gui._last_actions_job is not None
    assert "Download ORCA request JSON" in gui.actions_job_download.value
    gui.course_selector.value = "NONE"
    assert gui._last_actions_job is None
    assert gui.actions_job_download.value == ""
    assert gui.course_mode_selector.value == "research"
    assert gui.cure_course_selector.layout.display == "none"
    cleared_none = cl.load_course_mode_state(artifact_dir=art_dir)
    assert cleared_none["is_course"] is False
    assert cleared_none["selected_course_id"] is None

    # 4b. Re-prepare ORCA job in CHEM410 -> reset via cure_course_selector.value = ""
    gui.course_selector.value = "CHEM410"
    gui.matrix_engine.value = "ORCA"
    gui._prepare_actions_job()
    assert gui._last_actions_job is not None
    assert "Download ORCA request JSON" in gui.actions_job_download.value
    gui.cure_course_selector.value = ""
    assert gui._last_actions_job is None
    assert gui.actions_job_download.value == ""
    assert gui.cure_course_selector.layout.display == "none"
    assert gui.course_selector.value == "NONE"
    assert gui.course_mode_selector.value == "research"
    assert gui.chem312_dossier_panel.layout.display == "none"
    cleared_empty = cl.load_course_mode_state(artifact_dir=art_dir)
    assert cleared_empty["is_course"] is False
    assert cleared_empty["selected_course_id"] is None

    # 4c. Re-prepare ORCA job in CHEM410 -> reset via cure_course_selector.value = None
    gui.course_selector.value = "CHEM410"
    gui.matrix_engine.value = "ORCA"
    gui._prepare_actions_job()
    assert gui._last_actions_job is not None
    assert "Download ORCA request JSON" in gui.actions_job_download.value
    gui.cure_course_selector.value = None
    assert gui._last_actions_job is None
    assert gui.actions_job_download.value == ""
    assert gui.cure_course_selector.layout.display == "none"
    assert gui.course_selector.value == "NONE"
    assert gui.course_mode_selector.value == "research"
    cleared_null = cl.load_course_mode_state(artifact_dir=art_dir)
    assert cleared_null["is_course"] is False
    assert cleared_null["selected_course_id"] is None


@pytest.mark.parametrize("mode", ["cure_absent", "cure_empty_catalog"])
def test_early_return_course_transitions_disable_licensed_engines(tmp_path: Path, mode: str) -> None:
    """Verify early-return paths (CoChem-CURE absent & empty catalog) still refresh engine choices & clear jobs."""
    extra_paths: list[str] = []
    if mode == "cure_empty_catalog":
        cure_src = tmp_path / "empty_cure_pkg"
        pkg_dir = cure_src / "cochem_cure"
        pkg_dir.mkdir(parents=True, exist_ok=True)
        (pkg_dir / "__init__.py").write_text(
            'from cochem_cure import provider\n__all__ = ["provider"]\n',
            encoding="utf-8",
            newline="\n",
        )
        (pkg_dir / "provider.py").write_text(
            '''"""Real temporary cochem.course-provider/1 fixture with an empty course catalog."""
SCHEMA_VERSION = "cochem.course-provider/1"

def get_allowed_course_ids():
    return ()

def validate_course_id(course_id):
    raise ValueError(f"Unknown course_id: {course_id!r}")

def list_courses():
    return []

def get_course_profile(course_id):
    raise KeyError(course_id)

def get_course_milestones(course_id):
    raise KeyError(course_id)

def get_course_pathway(course_id):
    raise KeyError(course_id)
''',
            encoding="utf-8",
            newline="\n",
        )
        extra_paths.append(str(cure_src))

    art_dir = tmp_path / f"artifacts_{mode}"
    env = dict(
        os.environ,
        PYTHONPATH=os.pathsep.join([*extra_paths, *source_paths(REPO_ROOT)]),
        PYTHONDONTWRITEBYTECODE="1",
        COCHEM_ARTIFACT_DIR=str(art_dir),
        COCHEM_CONFIG=str(tmp_path / "absent-registry.json"),
        COCHEM_STUDENT_AUTO_SETUP="0",
        COCHEM_STUDENT_AUTO_REMOTE_CHECK="0",
    )
    completed = subprocess.run(
        [sys.executable, "-B", str(Path(__file__).resolve()), "gui_early_return_policy", mode, str(art_dir)],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=90,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def _exercise_gui_early_return_policy(mode: str, art_dir: Path) -> None:
    from cochem_base import course_loader as cl
    from ui.voila_layout.cochem_gui import CoChemGUI

    if mode == "cure_absent":
        assert cl.is_cure_installed() is False
    elif mode == "cure_empty_catalog":
        assert cl.is_cure_installed() is True
        assert cl.list_cure_courses() == []

    gui = CoChemGUI()
    for worker_name in ("_student_setup_initial_worker", "_research_capability_worker"):
        worker = getattr(gui, worker_name, None)
        if worker is not None:
            worker.join(timeout=15)
            assert not worker.is_alive()

    # Synthetic prior widget state tests local UI restriction controls only (matching
    # tests/ui/test_optional_licensed_engines.py:77-112); not a live GitHub check or external readiness claim.
    target = ("course-organization/student-early-return", "main")
    gui.matrix_geometry.value = _starter_xyz_text("TEAM_01")
    gui.calc_env_dropdown.value = "github-actions"
    gui.gh_repo_input.value = target[0]
    gui.gh_branch_input.value = target[1]
    gui._remote_engine_target = target
    gui._remote_engine_availability = {
        "orca": {"status": "available", "provisionable": True, "reason": "Synthetic prior state for control regression; no external readiness claim."},
        "cfour": {"status": "available", "provisionable": True, "reason": "Synthetic prior state for control regression; no external readiness claim."},
    }
    gui._actions_admission_checked = target
    gui._refresh_engine_choices()

    # Research mode (NONE) allows ORCA selection and job preparation
    gui.matrix_engine.value = "ORCA"
    gui._refresh_execution_gate()
    assert not gui.btn_execute.disabled
    gui._prepare_actions_job()
    assert gui._last_actions_job is not None
    assert "Download ORCA request JSON" in gui.actions_job_download.value

    # Selecting CHEM312 triggers the early-return path (CURE absent or empty catalog) ->
    # finally block MUST still strip licensed engines, disable btn_execute, and clear prepared job!
    gui.course_selector.value = "CHEM312"
    opts_after = {val for _, val in gui.matrix_engine.options}
    assert "ORCA" not in opts_after and "CFOUR" not in opts_after and "XTB" in opts_after
    assert gui.matrix_engine.value is None
    assert gui.btn_execute.disabled
    assert gui._last_actions_job is None
    assert gui.actions_job_download.value == ""

    # Returning to NONE restores research-mode ORCA/CFOUR availability cleanly
    gui.course_selector.value = "NONE"
    opts_restored = {val for _, val in gui.matrix_engine.options}
    assert "ORCA" in opts_restored and "CFOUR" in opts_restored
    assert cl.load_course_mode_state(artifact_dir=art_dir)["is_course"] is False


@pytest.mark.parametrize("fault_kind", ["list_raises", "malformed_entry", "artifact_dir_failure"])
def test_course_loader_exception_paths_fail_closed_and_recover(tmp_path: Path, fault_kind: str) -> None:
    """Verify any exception during course transition latches _course_loader_error fail-closed and recovers cleanly."""
    cure_src = tmp_path / f"fault_cure_{fault_kind}"
    pkg_dir = cure_src / "cochem_cure"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    mode_file = tmp_path / f"cure_mode_{fault_kind}.txt"
    mode_file.write_text("ok", encoding="utf-8", newline="\n")
    (pkg_dir / "__init__.py").write_text(
        'from cochem_cure import provider\n__all__ = ["provider"]\n',
        encoding="utf-8",
        newline="\n",
    )
    (pkg_dir / "provider.py").write_text(
        '''"""Real temporary cochem.course-provider/1 package driven by an external mode file."""
import os
from pathlib import Path

SCHEMA_VERSION = "cochem.course-provider/1"

_COURSES = {
    "CHEM312": {
        "course_id": "CHEM312",
        "title": "Organic Chemistry II CURE",
        "institution": "Cumberland University",
        "summary": "Open-source CURE track.",
        "engines": ["xTB", "PySCF", "CREST"],
        "licensed_engines_allowed": False,
        "milestones": [{"id": "M1", "title": "Monomer"}],
    },
    "CHEM410": {
        "course_id": "CHEM410",
        "title": "Physical Chemistry I",
        "institution": "Cumberland University",
        "summary": "Quantum mechanics track authorizing ORCA.",
        "engines": ["ORCA 6.1.1"],
        "licensed_engines_allowed": ["orca"],
        "milestones": [{"id": "P1", "title": "Thermochemistry"}],
    },
}

def _mode():
    return Path(os.environ["COCHEM_TEST_CURE_MODE_FILE"]).read_text(encoding="utf-8").strip()

def get_allowed_course_ids():
    return tuple(_COURSES.keys())

def validate_course_id(course_id):
    cleaned = str(course_id or "").strip().upper()
    if cleaned in _COURSES:
        return cleaned
    raise ValueError(f"Unknown course_id: {course_id!r}")

def list_courses():
    mode = _mode()
    if mode == "list_raises":
        raise RuntimeError("SECRET_PROVIDER_TOKEN_DO_NOT_ECHO")
    if mode == "malformed_entry":
        return ["malformed_non_dict_entry"]
    return [dict(v) for v in _COURSES.values()]

def get_course_profile(course_id):
    return dict(_COURSES[validate_course_id(course_id)])

def get_course_milestones(course_id):
    return list(_COURSES[validate_course_id(course_id)]["milestones"])

def get_course_pathway(course_id):
    cid = validate_course_id(course_id)
    return {"course_id": cid, "profile": get_course_profile(cid), "milestones": get_course_milestones(cid)}
''',
        encoding="utf-8",
        newline="\n",
    )

    art_dir = tmp_path / f"artifacts_{fault_kind}"
    env = dict(
        os.environ,
        PYTHONPATH=os.pathsep.join([str(cure_src), *source_paths(REPO_ROOT)]),
        PYTHONDONTWRITEBYTECODE="1",
        COCHEM_ARTIFACT_DIR=str(art_dir),
        COCHEM_CONFIG=str(tmp_path / "absent-registry.json"),
        COCHEM_TEST_CURE_MODE_FILE=str(mode_file),
        COCHEM_STUDENT_AUTO_SETUP="0",
        COCHEM_STUDENT_AUTO_REMOTE_CHECK="0",
    )
    completed = subprocess.run(
        [
            sys.executable,
            "-B",
            str(Path(__file__).resolve()),
            "gui_course_exception_fail_closed",
            fault_kind,
            str(mode_file),
            str(art_dir),
        ],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=90,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def _exercise_gui_course_exception_fail_closed(fault_kind: str, mode_file: Path, art_dir: Path) -> None:
    from ui.voila_layout.cochem_gui import CoChemGUI

    gui = CoChemGUI()
    for worker_name in ("_student_setup_initial_worker", "_research_capability_worker"):
        worker = getattr(gui, worker_name, None)
        if worker is not None:
            worker.join(timeout=15)
            assert not worker.is_alive()

    assert gui._course_loader_error is False

    # Establish CHEM410 with synthetic prior widget state (matching
    # tests/ui/test_optional_licensed_engines.py:77-112; not a live GitHub check or external readiness claim)
    target = ("course-organization/student-fault-guard", "main")
    gui.matrix_geometry.value = _starter_xyz_text("TEAM_01")
    gui.calc_env_dropdown.value = "github-actions"
    gui.gh_repo_input.value = target[0]
    gui.gh_branch_input.value = target[1]
    gui._remote_engine_target = target
    gui._remote_engine_availability = {
        "orca": {"status": "available", "provisionable": True, "reason": "Synthetic prior state for control regression; no external readiness claim."},
        "cfour": {"status": "available", "provisionable": True, "reason": "Synthetic prior state for control regression; no external readiness claim."},
    }
    gui._actions_admission_checked = target

    gui.course_selector.value = "CHEM410"
    assert gui._course_loader_error is False
    assert gui._licensed_engines_policy()[0] == frozenset({"orca"})
    gui.matrix_engine.value = "ORCA"
    gui._refresh_execution_gate()
    assert not gui.btn_execute.disabled
    gui._prepare_actions_job()
    assert gui._last_actions_job is not None
    assert "Download ORCA request JSON" in gui.actions_job_download.value

    # Trigger the genuine fault during transition CHEM410 -> CHEM312
    saved_env_art = os.environ.get("COCHEM_ARTIFACT_DIR")
    if fault_kind in ("list_raises", "malformed_entry"):
        mode_file.write_text(fault_kind, encoding="utf-8", newline="\n")
    elif fault_kind == "artifact_dir_failure":
        # Real AirGapViolationError from get_artifact_dir() refusing immutable source checkout
        os.environ["COCHEM_ARTIFACT_DIR"] = str(REPO_ROOT)

    gui.course_selector.value = "CHEM312"

    # Must latch _course_loader_error=True and fail closed completely across policy, options, gate, and jobs
    assert gui._course_loader_error is True
    assert gui._active_course_id is None
    assert gui.chem312_dossier_panel.layout.display == "none"
    assert gui.cure_course_selector.layout.display == "none"
    assert gui.course_mode_selector.value == "course"
    assert "Course loader error" in gui.cure_pathway_status.value
    assert "SECRET_PROVIDER_TOKEN_DO_NOT_ECHO" not in gui.cure_pathway_status.value
    assert gui._licensed_engines_policy()[0] == frozenset()
    opts_failed = {val for _, val in gui.matrix_engine.options}
    assert "ORCA" not in opts_failed and "CFOUR" not in opts_failed and "XTB" in opts_failed
    assert gui.matrix_engine.value is None
    assert gui.btn_execute.disabled
    assert gui._last_actions_job is None
    assert gui.actions_job_download.value == ""
    gui._prepare_actions_job()
    assert gui._last_actions_job is None

    # Restore valid environment/provider and verify recovery clears _course_loader_error cleanly
    mode_file.write_text("ok", encoding="utf-8", newline="\n")
    if saved_env_art is not None:
        os.environ["COCHEM_ARTIFACT_DIR"] = saved_env_art
    else:
        os.environ["COCHEM_ARTIFACT_DIR"] = str(art_dir)

    gui.course_selector.value = "CHEM410"
    assert gui._course_loader_error is False
    assert gui._active_course_id == "CHEM410"
    assert gui._licensed_engines_policy()[0] == frozenset({"orca"})
    assert "ORCA" in {val for _, val in gui.matrix_engine.options}


def test_topos_and_orbital_tabs_enforce_licensed_engines_policy(tmp_path: Path) -> None:
    """Verify _licensed_engines_policy() uniformly gates TOPOS and orbital research tabs & provider dispatch."""
    cure_src = tmp_path / "cure_topos_policy"
    pkg_dir = cure_src / "cochem_cure"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    (pkg_dir / "__init__.py").write_text(
        'from cochem_cure import provider\n__all__ = ["provider"]\n',
        encoding="utf-8",
        newline="\n",
    )
    (pkg_dir / "provider.py").write_text(
        '''"""Real temporary cochem.course-provider/1 fixture with CHEM312 (no licensed) and CHEM410 (ORCA)."""
SCHEMA_VERSION = "cochem.course-provider/1"

_COURSES = {
    "CHEM312": {
        "course_id": "CHEM312",
        "title": "Organic Chemistry II CURE",
        "institution": "Cumberland University",
        "summary": "Open-source CURE track.",
        "engines": ["xTB", "PySCF", "CREST"],
        "licensed_engines_allowed": False,
        "milestones": [{"id": "M1", "title": "Monomer"}],
    },
    "CHEM410": {
        "course_id": "CHEM410",
        "title": "Physical Chemistry I",
        "institution": "Cumberland University",
        "summary": "Quantum mechanics track authorizing ORCA.",
        "engines": ["ORCA 6.1.1"],
        "licensed_engines_allowed": ["orca"],
        "milestones": [{"id": "P1", "title": "Thermochemistry"}],
    },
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
    return {"course_id": cid, "profile": get_course_profile(cid), "milestones": get_course_milestones(cid)}
''',
        encoding="utf-8",
        newline="\n",
    )

    art_dir = tmp_path / "topos_policy_artifacts"
    env = dict(
        os.environ,
        PYTHONPATH=os.pathsep.join([str(cure_src), *source_paths(REPO_ROOT)]),
        PYTHONDONTWRITEBYTECODE="1",
        COCHEM_ARTIFACT_DIR=str(art_dir),
        COCHEM_CONFIG=str(tmp_path / "absent-registry.json"),
        COCHEM_STUDENT_AUTO_SETUP="0",
        COCHEM_STUDENT_AUTO_REMOTE_CHECK="0",
    )
    completed = subprocess.run(
        [sys.executable, "-B", str(Path(__file__).resolve()), "gui_topos_orbital_policy", str(art_dir)],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=90,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def _exercise_gui_topos_orbital_policy(art_dir: Path) -> None:
    from cochem_base.interfaces.student_research import SCHEMA, build_topos_request
    from ui.voila_layout.cochem_gui import CoChemGUI

    gui = CoChemGUI()
    for worker_name in ("_student_setup_initial_worker", "_research_capability_worker"):
        worker = getattr(gui, worker_name, None)
        if worker is not None:
            worker.join(timeout=15)
            assert not worker.is_alive()

    # Synthetic prior widget state tests local UI policy controls only (matching
    # tests/ui/test_optional_licensed_engines.py:77-112); not a live GitHub check or external readiness claim.
    target = ("course-organization/student-topos-policy", "main")
    geom = _starter_xyz_text("TEAM_01")
    gui.matrix_geometry.value = geom
    gui.calc_env_dropdown.value = "github-actions"
    gui.gh_repo_input.value = target[0]
    gui.gh_branch_input.value = target[1]
    gui._remote_engine_target = target
    gui._remote_engine_availability = {
        "orca": {"status": "available", "provisionable": True, "reason": "Synthetic prior state for policy control regression; no external readiness claim."},
        "cfour": {"status": "available", "provisionable": True, "reason": "Synthetic prior state for policy control regression; no external readiness claim."},
    }
    gui._actions_admission_checked = target
    gui._research_capability_observations = {
        "topos": {"module_id": "topos", "operations": ["energy", "matrix"]},
        "torq": {
            "module_id": "torq",
            "operations": ["nbo_analysis", "wiberg_nao"],
            "provider_capabilities": {
                "scientific_apis": {
                    "nbo_analysis": {"available": True, "supported_engines": ["orca", "pyscf"]},
                    "wiberg_nao": {"available": True, "supported_engines": ["orca", "pyscf"]},
                }
            },
        },
    }
    gui.research_topos_operation.options = [
        ("Energy", "energy"),
        ("Matrix recipe", "matrix"),
    ]
    gui.research_topos_operation.value = "energy"

    # 1. Under CHEM410 (ORCA authorized): ORCA is available & enabled in both TOPOS and orbital tabs
    gui.course_selector.value = "CHEM410"
    assert "orca" in dict(gui.research_topos_engine.options).values()
    assert "orca" in dict(gui.research_orbital_backend.options).values()
    gui.research_topos_engine.value = "orca"
    gui.research_orbital_backend.value = "orca"
    assert not gui.btn_research_topos.disabled
    assert not gui.btn_research_nbo.disabled
    assert not gui.btn_research_wiberg_nao.disabled

    # 2. Switch to CHEM312 (open-source only): ORCA stripped from TOPOS & orbital tabs & matrix recipes,
    #    selections cleared to None, and buttons disabled fail-closed even while archive provisionable=True
    gui.course_selector.value = "CHEM312"
    assert "orca" not in dict(gui.research_topos_engine.options).values()
    assert "orca" not in dict(gui.research_orbital_backend.options).values()
    assert all(item["engine"] not in {"orca", "cfour"} for item in gui._student_matrix_recipes.values())
    assert gui.research_topos_engine.value is None
    assert gui.research_orbital_backend.value is None
    assert gui.btn_research_topos.disabled
    assert gui.btn_research_nbo.disabled
    assert gui.btn_research_wiberg_nao.disabled

    # Direct provider dispatch via _submit_student_actions, _run_student_provider, and _submit_student_hpc
    # MUST fail closed on ORCA TOPOS and ORCA orbital providers under CHEM312
    geom_sha = hashlib.sha256(geom.encode("utf-8")).hexdigest()
    orca_topos_provider = {
        "schema_version": SCHEMA,
        "module": "topos",
        "operation": "energy",
        "artifact": "inputs/starting-geometry.xyz",
        "artifact_sha256": geom_sha,
        "options": {
            "topos_request": build_topos_request(
                geom, operation="energy", charge=0, multiplicity=1, engine="orca", method="r2SCAN-3c"
            )
        },
    }
    orca_nbo_provider = {
        "schema_version": SCHEMA,
        "module": "torq",
        "operation": "nbo_analysis",
        "artifact": "inputs/starting-geometry.xyz",
        "artifact_sha256": geom_sha,
        "options": {
            "method": {"name": "hf", "basis": "sto-3g"},
            "charge": 0,
            "multiplicity": 1,
            "cores": 1,
            "memory_mb": 512,
            "engine": "orca",
        },
    }
    for blocked_provider in (orca_topos_provider, orca_nbo_provider):
        gui._submit_student_actions(provider=blocked_provider)
        assert not gui._actions_running
        assert "CHEM312" in gui.state.error_message
        assert "CHEM312" in gui.actions_status.value

        with pytest.raises(ValueError, match="CHEM312"):
            gui._run_student_provider(blocked_provider, geom)

        gui._submit_student_hpc(provider=blocked_provider, geometry=geom)
        assert not gui._hpc_running
        assert "CHEM312" in gui.slurm_status_output.value

    # Open-source engines (xtb for TOPOS, pyscf for orbital) remain selectable & enabled under CHEM312
    gui.research_topos_engine.value = "xtb"
    gui.research_orbital_backend.value = "pyscf"
    assert not gui.btn_research_topos.disabled
    assert not gui.btn_research_nbo.disabled
    assert not gui.btn_research_wiberg_nao.disabled

    # 3. Switching back to CHEM410 restores ORCA in TOPOS & orbital tabs; free-engines mode disables it again
    gui.course_selector.value = "CHEM410"
    assert "orca" in dict(gui.research_topos_engine.options).values()
    assert "orca" in dict(gui.research_orbital_backend.options).values()
    gui.research_topos_engine.value = "orca"
    gui.research_orbital_backend.value = "orca"
    assert not gui.btn_research_topos.disabled
    assert not gui.btn_research_nbo.disabled

    gui.license_mode.value = "orca"
    assert "orca" in dict(gui.research_topos_engine.options).values()
    assert "orca" in dict(gui.research_orbital_backend.options).values()
    gui.license_mode.value = "none"
    assert "orca" not in dict(gui.research_topos_engine.options).values()
    assert "orca" not in dict(gui.research_orbital_backend.options).values()
    assert gui.research_topos_engine.value is None
    assert gui.research_orbital_backend.value is None
    assert gui.btn_research_topos.disabled
    assert gui.btn_research_nbo.disabled
    assert gui.btn_research_wiberg_nao.disabled


def test_t04_deliverables_pure_lf_zero_mocks_and_examples_untouched() -> None:
    deliverables = [
        REPO_ROOT / "src" / "cochem_base" / "interfaces" / "complex_editor.py",
        REPO_ROOT / "src" / "cochem_base" / "interfaces" / "molecule_viewer.py",
        REPO_ROOT / "ui" / "voila_layout" / "cochem_gui.py",
        REPO_ROOT / ".core_infrastructure_hashring.json",
        Path(__file__).resolve(),
    ]
    for path in deliverables:
        raw = path.read_bytes()
        assert b"\r" not in raw, f"CR byte found in {path}"
        assert raw.endswith(b"\n"), f"Missing trailing LF in {path}"

    # Verify zero mock/monkeypatch imports in this test suite via AST inspection (OWN-118)
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.endswith(".mock") and alias.name != "mock"
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            assert not mod.endswith(".mock") and mod != "mock"

    # Confirm examples/student_inputs/ has zero local git modifications
    git_diff = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "status", "--porcelain", "--", "examples/student_inputs"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert git_diff.stdout.strip() == "", f"examples/student_inputs/ must stay read-only: {git_diff.stdout}"


if __name__ == "__main__":
    if len(sys.argv) == 6 and sys.argv[1] == "gui_t04_e2e":
        _exercise_gui_t04_e2e(Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]), Path(sys.argv[5]))
    elif len(sys.argv) == 3 and sys.argv[1] == "gui_cure_lockstep":
        _exercise_gui_cure_lockstep(Path(sys.argv[2]))
    elif len(sys.argv) == 4 and sys.argv[1] == "gui_early_return_policy":
        _exercise_gui_early_return_policy(sys.argv[2], Path(sys.argv[3]))
    elif len(sys.argv) == 5 and sys.argv[1] == "gui_course_exception_fail_closed":
        _exercise_gui_course_exception_fail_closed(sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]))
    elif len(sys.argv) == 5 and sys.argv[1] == "gui_missing_starter_clears_editor":
        _exercise_gui_missing_starter_clears_editor(Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]))
    elif len(sys.argv) == 3 and sys.argv[1] == "gui_topos_orbital_policy":
        _exercise_gui_topos_orbital_policy(Path(sys.argv[2]))
    else:
        raise SystemExit(
            "Pass: gui_t04_e2e | gui_cure_lockstep | gui_early_return_policy | "
            "gui_course_exception_fail_closed | gui_missing_starter_clears_editor | "
            "gui_topos_orbital_policy"
        )
