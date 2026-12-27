#!/usr/bin/env python3
"""Parallel Decoupled 1:1 NCI Dimer Optimization & Boys-Bernardi Counterpoise BSSE Helper (`UX-63`, `UX-64`, `UX-66`, `UX-74`).

Supports 3-job GitHub Actions matrix parallelization (`K=3` conformers in ~85 min wall clock):
  1. `--plan-crest`: preflight validation + auto-detect `partner_id` (`H2O`, `CO2`, `D2O`, etc.)
     + CREST `--nci` conformer sampling -> emits `nci_plan.json` + matrix `conformer_indices`.
  2. `--refine-shard <idx>`: runs ONE conformer per runner with decoupled `opt_basis` (`def2-TZVP`,
     fast analytical Hessian) vs `bsse_basis` (`def2-TZVPD`, 5-leg `wB97M-V` CP BSSE + monomer
     deformation), emitting concise flushed stdout heartbeats + `shard_<idx>.json`.
  3. `--aggregate-shards`: merges all surviving shard outputs, deduplicates conformers, computes
     Boltzmann-weighted CP energies at the reservoir/nozzle temperature (`--nozzle-temp-k`,
     default 298.15 K; tagging barriers < 400 cm^-1 / 1.144 kcal/mol as `relaxes_in_ar`, while
     reserving 2.0 K strictly for SPCAT rotational partition function Q_rot), validates explicit
     `masses_amu` for `D2O` / deuterated species (`POD5-14`), stamps `basis_downgrade` provenance
     (`POD5-12`), writes `bsse_counterpoise.json` and `handoff_manifest.json` with
     `metadata.partner_id`, and optionally seals v2 handoff `.zip`.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import difflib
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sys
import time
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = Path(__file__).resolve().parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "student") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "student"))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import conformer_dedup_ops  # noqa: E402
import conformers  # noqa: E402
import handoff  # noqa: E402
import vdw_titration_diff  # noqa: E402

DEFAULT_OPT_METHOD = "r2SCAN-D4"
DEFAULT_OPT_BASIS = "def2-TZVP"
DEFAULT_BSSE_METHOD = "wB97M-V"
DEFAULT_BSSE_BASIS = "def2-TZVPD"
DEFAULT_NOZZLE_TEMP_K = 298.15
AR_RELAXATION_BARRIER_CM1 = 400.0
AR_RELAXATION_BARRIER_KCAL_MOL = AR_RELAXATION_BARRIER_CM1 / 349.7550112
DEUTERIUM_MASS_AMU = 2.01410177812
HARTREE_TO_KCAL_MOL = 627.5094740631
_NON_DIFFUSE_BSSE_BASES: frozenset[str] = frozenset({"def2-svp", "def2-tzvp", "def2-tzvpp"})
_DOWNGRADED_OPT_BASES: frozenset[str] = frozenset({"def2-svp"})

KNOWN_PARTNER_STOICHIOMETRIES: tuple[tuple[dict[str, int], str], ...] = (
    ({"H": 2, "O": 1}, "H2O"),
    ({"D": 2, "O": 1}, "D2O"),
    ({"C": 1, "O": 2}, "CO2"),
    ({"H": 3, "N": 1}, "NH3"),
    ({"C": 1, "H": 4}, "CH4"),
    ({"C": 1, "O": 1}, "CO"),
    ({"N": 2}, "N2"),
    ({"Ar": 1}, "Ar"),
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _heartbeat(msg: str) -> None:
    print(f"[{_utc_now()}] [nci_bsse_ops] {msg}", flush=True)


def _write_json_lf(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8", newline="\n")


def compute_masses_sha256(masses_amu: Sequence[float]) -> str:
    canonical = json.dumps([round(float(m), 9) for m in masses_amu], separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def load_masses_amu_from_json(path: Path) -> list[float]:
    resolved = Path(path).resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"Masses JSON file not found: {resolved}")
    raw = json.loads(resolved.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        return [float(x) for x in raw]
    if isinstance(raw, Mapping) and isinstance(raw.get("masses_amu"), list):
        return [float(x) for x in raw["masses_amu"]]
    raise ValueError(f"Masses JSON {resolved.name} must be a list of floats or contain 'masses_amu': [...].")


def validate_nci_isotope_masses(
    *,
    symbols: Sequence[str],
    partner_id: str,
    deuterium_count: int = 0,
    masses_amu: Sequence[float] | None = None,
) -> tuple[list[float] | None, str | None]:
    """Require explicit per-atom masses_amu whenever partner_id == D2O or deuterium_count > 0 (POD5-14)."""
    n_atoms = len(symbols)
    has_d_symbol = any(str(s).strip().upper() == "D" for s in symbols)
    is_d2o = str(partner_id).strip().upper() == "D2O"
    d_required = max(int(deuterium_count), 2 if is_d2o else 0, sum(1 for s in symbols if str(s).strip().upper() == "D"))
    requires_explicit = is_d2o or int(deuterium_count) > 0 or has_d_symbol

    if masses_amu is None:
        if requires_explicit:
            raise ValueError(
                f"EXPLICIT_MASSES_AMU_REQUIRED: partner_id={partner_id!r}, deuterium_count={deuterium_count} "
                f"requires an explicit per-atom masses_amu vector (length {n_atoms} with D={DEUTERIUM_MASS_AMU} u); "
                "refusing silent 1H principal-isotope fallback."
            )
        return None, None

    masses_list = [float(m) for m in masses_amu]
    if len(masses_list) != n_atoms:
        raise ValueError(f"masses_amu length ({len(masses_list)}) != atom count ({n_atoms}).")
    if not all(math.isfinite(m) and m > 0.0 for m in masses_list):
        raise ValueError("All entries in masses_amu must be finite and strictly positive.")

    if requires_explicit:
        d_found = sum(1 for m in masses_list if abs(m - DEUTERIUM_MASS_AMU) < 0.01)
        if d_found < max(1, d_required):
            raise ValueError(
                f"DEUTERIUM_MASS_MISMATCH: Expected at least {max(1, d_required)} deuterium atom(s) "
                f"(mass ~{DEUTERIUM_MASS_AMU} u) in masses_amu for partner_id={partner_id!r} / "
                f"deuterium_count={deuterium_count}, found {d_found}."
            )
    return masses_list, compute_masses_sha256(masses_list)


def assess_nci_basis_downgrade(
    *,
    opt_method: str,
    opt_basis: str,
    bsse_basis: str,
) -> tuple[bool, str | None]:
    """Check whether non-default lower basis or opt_method=none was selected (POD5-12)."""
    reasons: list[str] = []
    if str(opt_method).strip().lower() == "none":
        reasons.append("opt_method=none (skipped DFT dimer/monomer optimization and analytical Hessian)")
    elif str(opt_basis).strip().lower() in _DOWNGRADED_OPT_BASES:
        reasons.append(f"opt_basis={opt_basis} (< default {DEFAULT_OPT_BASIS})")
    if str(bsse_basis).strip().lower() in _NON_DIFFUSE_BSSE_BASES:
        reasons.append(f"bsse_basis={bsse_basis} (lacks diffuse functions vs default {DEFAULT_BSSE_BASIS})")
    if reasons:
        return True, "; ".join(reasons)
    return False, None


_EXPLICIT_PARTNER_CANONICAL: dict[str, str] = {
    "h2o": "H2O",
    "co2": "CO2",
    "d2o": "D2O",
    "ec_emc_heterodimer": "EC_EMC_heterodimer",
    "ec_homodimer": "EC_homodimer",
    "emc_h2o": "EMC_H2O",
    "emc_co2": "EMC_CO2",
}


def detect_partner_id(
    symbols_b: Sequence[str],
    *,
    explicit_partner_id: str | None = None,
    symbols_a: Sequence[str] | None = None,
    comment_hint: str | None = None,
) -> str:
    """Auto-detect partner_id (`H2O`, `CO2`, `D2O`, `EC_EMC_heterodimer`, `EC_homodimer`, etc.) (`UX-66`/`UX-74`)."""
    raw_explicit = (explicit_partner_id or "").strip()
    if raw_explicit and raw_explicit.lower() != "auto":
        return _EXPLICIT_PARTNER_CANONICAL.get(raw_explicit.lower(), raw_explicit)

    counts_b = dict(sorted(Counter(str(s).strip().capitalize() for s in symbols_b).items()))
    hint_low = (comment_hint or "").lower()
    if counts_b == {"H": 2, "O": 1} and ("d2o" in hint_low or "partner_id=d2o" in hint_low):
        return "D2O"
    for expected_counts, partner_label in KNOWN_PARTNER_STOICHIOMETRIES:
        if counts_b == expected_counts:
            return partner_label

    norm_b = ["H" if str(s).strip().capitalize() == "D" else str(s).strip().capitalize() for s in symbols_b]
    norm_counts_b = dict(sorted(Counter(norm_b).items()))

    if symbols_a is not None:
        norm_a = ["H" if str(s).strip().capitalize() == "D" else str(s).strip().capitalize() for s in symbols_a]
        norm_counts_a = dict(sorted(Counter(norm_a).items()))
        ec_counts = {"C": 3, "H": 4, "O": 3}
        emc_counts = {"C": 4, "H": 8, "O": 3}
        if norm_counts_a == ec_counts and norm_counts_b == emc_counts:
            return "EC_EMC_heterodimer"
        if norm_counts_a == ec_counts and norm_counts_b == ec_counts:
            return "EC_homodimer"
        if norm_counts_a == norm_counts_b:
            return f"{handoff.compute_hill_formula(norm_b)}_homodimer"

    return handoff.compute_hill_formula(norm_b)


def _resolve_input_xyz(xyz_arg: str) -> Path:
    examples_dir = REPO_ROOT / "examples" / "student_inputs"
    raw_p = Path(xyz_arg)
    if raw_p.is_file():
        return raw_p.resolve()
    cand = examples_dir / xyz_arg
    if cand.is_file():
        return cand.resolve()
    try:
        return conformers.input_file(xyz_arg)
    except (FileNotFoundError, OSError, ValueError):
        resolved_fallback = None
    _ = resolved_fallback
    available = sorted(p.name for p in examples_dir.rglob("*.xyz")) if examples_dir.is_dir() else []
    matches = difflib.get_close_matches(Path(xyz_arg).name, available, n=5, cutoff=0.35)
    hint = f" Did you mean: {', '.join(matches)}?" if matches else ""
    raise FileNotFoundError(f"Dimer XYZ input not found: {xyz_arg!r}.{hint}")


def read_dimer_xyz_normalized(
    src: Path,
    *,
    charge: int,
    multiplicity: int,
) -> tuple[dict[str, Any], list[str], str]:
    """Read dimer XYZ mapping literal `'D'` -> `'H'` for RDKit/xTB/CREST/PySCF while returning raw symbols."""
    raw_lines = src.read_text(encoding="utf-8").splitlines()
    if len(raw_lines) < 3:
        raise ValueError(f"XYZ file {src.name} is too short.")
    n_atoms = int(raw_lines[0].strip())
    comment = raw_lines[1]
    atom_lines = raw_lines[2 : 2 + n_atoms]
    if len(atom_lines) != n_atoms:
        raise ValueError(f"XYZ file {src.name} declared {n_atoms} atoms but has {len(atom_lines)} lines.")
    raw_syms: list[str] = []
    norm_lines: list[str] = [str(n_atoms), comment]
    for idx, line in enumerate(atom_lines):
        parts = line.split()
        if len(parts) < 4:
            raise ValueError(f"Malformed XYZ atom line {idx + 3} in {src.name}: {line!r}")
        sym = parts[0].strip().capitalize()
        raw_syms.append(sym)
        norm_sym = "H" if sym == "D" else sym
        norm_lines.append(f"{norm_sym:<2s}  {parts[1]}  {parts[2]}  {parts[3]}")
    norm_text = "\n".join(norm_lines) + "\n"
    frames = handoff.frames(norm_text, charge=int(charge), multiplicity=int(multiplicity))
    if not frames:
        raise ValueError(f"Failed to parse dimer XYZ frame from {src.name}.")
    return frames[0], raw_syms, norm_text


def plan_crest_nci(
    *,
    xyz: str,
    monomer_a_atoms: int,
    charge: int = 0,
    multiplicity: int = 1,
    monomer_a_charge: int = 0,
    monomer_a_multiplicity: int = 1,
    monomer_b_charge: int = 0,
    monomer_b_multiplicity: int = 1,
    max_refine_conformers: int = 3,
    partner_id: str = "auto",
    deuterium_count: int = 0,
    masses_amu: Sequence[float] | None = None,
    masses_json: Path | None = None,
    work_dir: Path | None = None,
    output_dir: Path | None = None,
    cores: int = 4,
    preflight_only: bool = False,
    github_output: Path | None = None,
) -> dict[str, Any]:
    """Validate dimer stoichiometry/spin parity, detect `partner_id`, enforce isotope masses, and run CREST `--nci` planning."""
    src = _resolve_input_xyz(xyz)
    original, raw_syms, norm_xyz_text = read_dimer_xyz_normalized(
        src, charge=int(charge), multiplicity=int(multiplicity)
    )
    n_total = len(original["symbols"])
    na = int(monomer_a_atoms)
    if not (1 <= na < n_total):
        raise ValueError(f"monomer_a_atoms ({na}) must be between 1 and {n_total - 1} for {src.name} ({n_total} atoms).")

    syms_a = original["symbols"][:na]
    syms_b = original["symbols"][na:]
    vdw_titration_diff.validate_dimer_fragment_states(
        syms_a,
        int(monomer_a_charge),
        int(monomer_a_multiplicity),
        syms_b,
        int(monomer_b_charge),
        int(monomer_b_multiplicity),
        int(charge),
        int(multiplicity),
    )

    comment_hint = str(original.get("comment") or "") + " " + src.name
    detected_partner = detect_partner_id(
        syms_b,
        explicit_partner_id=partner_id,
        symbols_a=syms_a,
        comment_hint=comment_hint,
    )
    resolved_masses_raw = list(masses_amu) if masses_amu is not None else (
        load_masses_amu_from_json(masses_json) if masses_json is not None else None
    )
    validated_masses, masses_sha256 = validate_nci_isotope_masses(
        symbols=raw_syms,
        partner_id=detected_partner,
        deuterium_count=int(deuterium_count),
        masses_amu=resolved_masses_raw,
    )
    k_cap = max(1, int(max_refine_conformers))

    if preflight_only:
        receipt = {
            "status": "PREFLIGHT_OK",
            "source_xyz": str(src),
            "input_name": src.name,
            "n_atoms_total": n_total,
            "monomer_a_atoms": na,
            "monomer_b_atoms": n_total - na,
            "partner_id": detected_partner,
            "deuterium_count": int(deuterium_count),
            "masses_amu": validated_masses,
            "masses_amu_sha256": masses_sha256,
            "charge": int(charge),
            "multiplicity": int(multiplicity),
            "max_refine_conformers": k_cap,
        }
        _heartbeat(f"Preflight OK: {src.name} (A={na}, B={n_total - na}, partner_id={detected_partner})")
        return receipt

    if work_dir is None or output_dir is None:
        raise ValueError("--work-dir and --output-dir are required unless --preflight-only is set.")

    work = work_dir.resolve()
    out = output_dir.resolve()
    native = work / "native"
    native.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    (native / "input.xyz").write_text(norm_xyz_text, encoding="utf-8", newline="\n")
    (out / "input.xyz").write_text(norm_xyz_text, encoding="utf-8", newline="\n")

    from verify_free_engines import execute  # noqa: E402

    xtb_exe, crest_exe, env = conformers._resolve_free_engines(out)
    argv = conformers.build_crest_argv(
        crest_exe,
        xtb_exe,
        charge=int(charge),
        multiplicity=int(multiplicity),
        cores=max(1, min(int(cores), 4)),
        nci=True,
        quick=True,
    )
    _heartbeat(f"Launching CREST --nci for {src.name} (partner_id={detected_partner}, K_max={k_cap})...")
    log = execute(argv, native, "crest.log", env, timeout=900)
    if "CREST terminated normally" not in log or str(xtb_exe) not in log:
        raise RuntimeError("CREST --nci did not terminate normally with external xTB")

    for fname in ("crest.log", "crest_conformers.xyz"):
        if (native / fname).is_file():
            shutil.copyfile(native / fname, out / fname)

    ens = handoff.frames(
        (out / "crest_conformers.xyz").read_text(encoding="utf-8"),
        energy=True,
        charge=int(charge),
        multiplicity=int(multiplicity),
    )
    dedup = conformer_dedup_ops.deduplicate_conformers_xtb_v13(ens, rot_const_rel_tol=0.01)
    selected = dedup["unique_conformers"][:k_cap]
    if not selected:
        selected = [dict(ens[0])]

    candidates: list[dict[str, Any]] = []
    for idx, frame in enumerate(selected, start=1):
        candidates.append(
            {
                "conformer_index": idx,
                "symbols": list(frame["symbols"]),
                "coords": frame["coords"],
                "energy_hartree": float(frame.get("energy_hartree", frame.get("energy", 0.0))),
            }
        )

    conformer_indices = [c["conformer_index"] for c in candidates]
    plan = {
        "schema": "cochem.nci-bsse-plan/1",
        "created_at_utc": _utc_now(),
        "input_name": src.name,
        "monomer_a_atoms": na,
        "monomer_b_atoms": n_total - na,
        "partner_id": detected_partner,
        "deuterium_count": int(deuterium_count),
        "masses_amu": validated_masses,
        "masses_amu_sha256": masses_sha256,
        "charge": int(charge),
        "multiplicity": int(multiplicity),
        "monomer_a_charge": int(monomer_a_charge),
        "monomer_a_multiplicity": int(monomer_a_multiplicity),
        "monomer_b_charge": int(monomer_b_charge),
        "monomer_b_multiplicity": int(monomer_b_multiplicity),
        "max_refine_conformers": k_cap,
        "crest_total_candidates": len(ens),
        "crest_unique_candidates": dedup["unique_count"],
        "conformer_indices": conformer_indices,
        "candidates": candidates,
    }
    _write_json_lf(out / "nci_plan.json", plan)

    if github_output is not None:
        with github_output.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(f"conformer_indices={json.dumps(conformer_indices)}\n")
            fh.write(f"partner_id={detected_partner}\n")

    _heartbeat(
        f"CREST --nci complete: {len(ens)} raw -> {dedup['unique_count']} unique -> "
        f"dispatching matrix conformer_indices={conformer_indices} (partner_id={detected_partner})"
    )
    return plan


def refine_nci_shard(
    *,
    plan_path: Path,
    shard_index: int,
    output_dir: Path,
    opt_method: str = DEFAULT_OPT_METHOD,
    opt_basis: str = DEFAULT_OPT_BASIS,
    bsse_method: str = DEFAULT_BSSE_METHOD,
    bsse_basis: str = DEFAULT_BSSE_BASIS,
    grid_level: int = 4,
    nlcgrid_level: int = 2,
    cores: int = 4,
) -> dict[str, Any]:
    """Refine one NCI dimer conformer shard with decoupled `opt_basis` vs `bsse_basis` (`UX-63`/`UX-64`)."""
    t0 = time.monotonic()
    plan = json.loads(plan_path.resolve().read_text(encoding="utf-8"))
    cand = next((c for c in plan["candidates"] if int(c["conformer_index"]) == int(shard_index)), None)
    if cand is None:
        raise ValueError(
            f"Conformer index {shard_index} not in plan (available: {plan.get('conformer_indices')})."
        )

    out = output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)

    charge = int(plan["charge"])
    mult = int(plan["multiplicity"])
    na = int(plan["monomer_a_atoms"])
    qa = int(plan["monomer_a_charge"])
    ma = int(plan["monomer_a_multiplicity"])
    qb = int(plan["monomer_b_charge"])
    mb = int(plan["monomer_b_multiplicity"])
    partner_id = str(plan["partner_id"])
    n_threads = max(1, int(cores))

    vdw_titration_diff.validate_bsse_solvation_gate("gas")
    opt_method_clean = opt_method.strip()
    bsse_spec, bsse_basis_label = conformers.normalize_method_and_basis(bsse_method, bsse_basis)
    pyscf_log_path = out / f"shard_{shard_index}_pyscf.log"

    dimer_opt_used: str | None = None
    e_dimer_opt: float | None = None
    g_298_opt: float | None = None
    e0_opt: float | None = None
    zpe_opt: float | None = None
    hessian_calculated = False
    n_imag: int | None = None
    freqs_cm1: list[float] | None = None
    saddle_escape_attempted = False
    saddle_escape_succeeded = False

    if opt_method_clean.lower() != "none":
        opt_spec, opt_basis_label = conformers.normalize_method_and_basis(opt_method_clean, opt_basis)
        _heartbeat(
            f"Shard {shard_index} ({partner_id}): Step 1/2 optimizing dimer + analytic Hessian "
            f"at {opt_spec['label']}/{opt_basis_label}..."
        )
        cdir = out / f"opt_work_{shard_index}"
        cdir.mkdir(parents=True, exist_ok=True)
        opt_summary = conformers.refine_with_pyscf(
            dict(cand),
            cdir,
            charge=charge,
            multiplicity=mult,
            method=opt_spec["label"],
            basis=opt_basis_label,
            solvation="gas",
            solvent_name=None,
            grid_level=int(grid_level),
            nlcgrid_level=int(nlcgrid_level),
            run_frequencies=True,
            cores=n_threads,
        )
        shutil.copyfile(cdir / "refined.xyz", out / f"shard_{shard_index}_refined.xyz")
        if (cdir / "pyscf.log").is_file():
            shutil.copyfile(cdir / "pyscf.log", pyscf_log_path)
        opt_frame = handoff.read_input(cdir / "refined.xyz", charge=charge, multiplicity=mult)
        atoms_all = list(zip(opt_frame["symbols"], opt_frame["coords"]))
        dimer_opt_used = f"{opt_spec['label']}/{opt_basis_label}"
        e_dimer_opt = float(opt_summary["energy_hartree"])
        g_298_opt = opt_summary.get("g_298_hartree", opt_summary.get("delta_g_298_hartree"))
        e0_opt = opt_summary.get("e0_hartree")
        zpe_opt = opt_summary.get("zpe_hartree")
        hessian_calculated = True
        n_imag = int(opt_summary["n_imaginary_modes"])
        freqs_cm1 = opt_summary.get("frequencies_cm1")
        saddle_escape_attempted = bool(opt_summary.get("saddle_escape_attempted", False))
        saddle_escape_succeeded = bool(opt_summary.get("saddle_escape_succeeded", False))
        _heartbeat(
            f"Shard {shard_index}: Step 1/2 done in {time.monotonic() - t0:.1f}s "
            f"(E_opt={e_dimer_opt:.6f} Eh, N_imag={n_imag})"
        )
    else:
        opt_basis_label = bsse_basis_label
        xyz_text = conformers._format_xyz_text(
            cand["symbols"],
            cand["coords"],
            f"{float(cand['energy_hartree']):.10f} CREST-NCI conformer {shard_index}",
        )
        (out / f"shard_{shard_index}_refined.xyz").write_text(xyz_text, encoding="utf-8", newline="\n")
        atoms_all = list(zip(cand["symbols"], cand["coords"]))

    atoms_a = atoms_all[:na]
    atoms_b = atoms_all[na:]
    _heartbeat(
        f"Shard {shard_index} ({partner_id}): Step 2/2 running 5-leg Boys-Bernardi CP BSSE + monomer deformation "
        f"at {bsse_spec['label']}/{bsse_basis_label} (monomer opt basis={opt_basis_label})..."
    )
    bsse_report = vdw_titration_diff.run_pyscf_counterpoise_bsse(
        atoms_a,
        atoms_b,
        charge_a=qa,
        mult_a=ma,
        charge_b=qb,
        mult_b=mb,
        total_charge=charge,
        total_mult=mult,
        method=bsse_spec["label"],
        basis=bsse_basis_label,
        opt_method=opt_method_clean if opt_method_clean.lower() != "none" else None,
        opt_basis=opt_basis_label,
        solvation="gas",
        grid_level=int(grid_level),
        nlcgrid_level=int(nlcgrid_level),
        optimize_monomers=(opt_method_clean.lower() != "none"),
        cores=n_threads,
        work_dir=out / f"bsse_work_{shard_index}",
        pyscf_log_path=pyscf_log_path,
    )

    basis_downgrade, downgrade_reason = assess_nci_basis_downgrade(
        opt_method=opt_method_clean,
        opt_basis=opt_basis_label,
        bsse_basis=bsse_basis_label,
    )
    shard_result: dict[str, Any] = {
        "schema": "cochem.nci-bsse-shard/1",
        "conformer_index": int(shard_index),
        "partner_id": partner_id,
        "status": "COMPLETE",
        "opt_method": opt_method_clean,
        "opt_basis": opt_basis_label,
        "bsse_method": bsse_spec["label"],
        "bsse_basis": bsse_basis_label,
        "basis_downgrade": basis_downgrade,
        "downgrade_reason": downgrade_reason,
        "publication_eligible": not basis_downgrade,
        "dimer_opt_method": dimer_opt_used,
        "e_dimer_opt_hartree": e_dimer_opt,
        "g_298_hartree": g_298_opt,
        "e0_hartree": e0_opt,
        "zpe_hartree": zpe_opt,
        "hessian_calculated": hessian_calculated,
        "n_imaginary_modes": n_imag,
        "frequencies_cm1": freqs_cm1,
        "saddle_escape_attempted": saddle_escape_attempted,
        "saddle_escape_succeeded": saddle_escape_succeeded,
        "symbols": [s for s, _ in atoms_all],
        "coords": [[float(x) for x in c] for _, c in atoms_all],
        "refined_xyz_name": f"shard_{shard_index}_refined.xyz",
        "pyscf_log_name": f"shard_{shard_index}_pyscf.log",
        "wall_seconds": round(time.monotonic() - t0, 2),
        "bsse_report": bsse_report,
    }
    _write_json_lf(out / f"shard_{shard_index}.json", shard_result)
    _heartbeat(
        f"Shard {shard_index} COMPLETE in {time.monotonic() - t0:.1f}s "
        f"(dE_int_CP={bsse_report['delta_e_int_cp_kcal_mol']:.3f} kcal/mol, "
        f"dE_bind_CP={bsse_report.get('delta_e_bind_cp_kcal_mol')}, N_imag={n_imag})"
    )
    return shard_result


def aggregate_nci_shards(
    *,
    plan_path: Path,
    shards_dir: Path,
    output_dir: Path,
    handoff_dir: Path | None = None,
    course_id: str = "CHEM312",
    target_continuation: str = "workstation",
    repository: str | None = None,
    commit: str | None = None,
    run_id: str | None = None,
    attempt: str | None = None,
    require_true_minimum: bool = True,
    nozzle_temp_k: float = DEFAULT_NOZZLE_TEMP_K,
) -> dict[str, Any]:
    """Merge surviving NCI BSSE conformer shards, compute nozzle-T Boltzmann CP energies, and emit manifest."""
    t_nozzle = float(nozzle_temp_k)
    if not math.isfinite(t_nozzle) or t_nozzle < 20.0:
        raise ValueError(
            f"INVALID_NOZZLE_TEMP_K: nozzle_temp_k must be >= 20 K (got {nozzle_temp_k!r}); "
            "2.0 K is reserved strictly for SPCAT rotational Q_rot, never conformer population weighting."
        )
    plan = json.loads(plan_path.resolve().read_text(encoding="utf-8"))
    plan_dir = plan_path.resolve().parent
    out = output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    s_root = shards_dir.resolve()

    # Copy base plan artifacts into output bundle dir when present
    for base_file in ("input.xyz", "crest_conformers.xyz", "crest.log", "engines.json", "nci_plan.json"):
        src_f = plan_dir / base_file
        if src_f.is_file() and src_f.resolve() != (out / base_file).resolve():
            shutil.copyfile(src_f, out / base_file)

    shard_files = sorted(s_root.rglob("shard_*.json"))
    loaded_shards: list[tuple[Path, dict[str, Any]]] = []
    for sf in shard_files:
        doc = json.loads(sf.read_text(encoding="utf-8"))
        if isinstance(doc, Mapping) and doc.get("schema") == "cochem.nci-bsse-shard/1":
            loaded_shards.append((sf, dict(doc)))

    if not loaded_shards:
        raise RuntimeError(f"No valid shard_*.json files found under {s_root}")

    loaded_shards.sort(key=lambda pair: int(pair[1]["conformer_index"]))
    shard_dir_by_idx = {int(doc["conformer_index"]): sf.parent for sf, doc in loaded_shards}

    # POD5-14: Enforce explicit per-atom masses_amu for D2O or deuterated complexes
    partner_id = str(plan["partner_id"])
    deut_count = int(plan.get("deuterium_count", 0))
    first_syms = loaded_shards[0][1]["symbols"]
    validated_masses, masses_sha256 = validate_nci_isotope_masses(
        symbols=first_syms,
        partner_id=partner_id,
        deuterium_count=deut_count,
        masses_amu=plan.get("masses_amu"),
    )

    # Build records for post-DFT deduplication & nozzle-temperature Boltzmann weighting (POD5-07)
    records_for_dedup: list[dict[str, Any]] = []
    for _, doc in loaded_shards:
        bsse = doc["bsse_report"]
        e_dimer_hl = float(bsse["e_dimer_hartree"])
        e_opt = doc.get("e_dimer_opt_hartree")
        g_corr = (float(doc["g_298_hartree"]) - float(e_opt)) if (doc.get("g_298_hartree") is not None and e_opt is not None) else None
        zpe = float(doc["zpe_hartree"]) if doc.get("zpe_hartree") is not None else None
        rec = {
            "conformer_index": int(doc["conformer_index"]),
            "symbols": doc["symbols"],
            "coords": doc["coords"],
            "energy_hartree": e_dimer_hl,
            "dft_energy_hartree": e_dimer_hl,
            "zpe_hartree": zpe,
            "e0_hartree": (e_dimer_hl + zpe) if zpe is not None else None,
            "delta_g_298_hartree": (e_dimer_hl + g_corr) if g_corr is not None else None,
            "n_imaginary_modes": doc.get("n_imaginary_modes"),
            "shard_doc": doc,
        }
        records_for_dedup.append(rec)

    post_dedup = conformer_dedup_ops.deduplicate_conformers_post_dft(
        records_for_dedup,
        masses_amu=validated_masses,
    )
    # POD5-07: Weight conformer populations strictly at T_nozzle (NEVER 2.0 K!)
    boltz = conformer_dedup_ops.compute_boltzmann_ensemble_with_degeneracy(
        post_dedup["unique_records"],
        temperatures_k=(t_nozzle,),
    )
    nozzle_weight_key = f"boltzmann_weight_{int(round(t_nozzle))}K"

    valid_minima = [
        r for r in boltz["conformers"]
        if r.get("n_imaginary_modes") is None or int(r["n_imaginary_modes"]) == 0
    ]
    if require_true_minimum and not valid_minima:
        raise RuntimeError(
            "NO_TRUE_MINIMUM_CONFORMER: Every refined dimer conformer retained imaginary modes (N_imag > 0)."
        )
    pool = valid_minima if valid_minima else boltz["conformers"]
    winner_rec = min(
        pool,
        key=lambda r: float(
            r["delta_g_298_hartree"]
            if r.get("delta_g_298_hartree") is not None
            else r["dft_energy_hartree"]
        ),
    )
    winner_e_ref = float(
        winner_rec["delta_g_298_hartree"]
        if winner_rec.get("delta_g_298_hartree") is not None
        else winner_rec["dft_energy_hartree"]
    )
    winner_doc = winner_rec["shard_doc"]
    winner_idx = int(winner_doc["conformer_index"])
    winner_dir = shard_dir_by_idx[winner_idx]

    ref_src = winner_dir / winner_doc["refined_xyz_name"]
    if ref_src.is_file():
        shutil.copyfile(ref_src, out / "refined.xyz")
    else:
        xyz_txt = conformers._format_xyz_text(
            winner_doc["symbols"],
            winner_doc["coords"],
            f"{float(winner_doc['bsse_report']['e_dimer_hartree']):.10f} winner conformer {winner_idx}",
        )
        (out / "refined.xyz").write_text(xyz_txt, encoding="utf-8", newline="\n")

    log_src = winner_dir / winner_doc["pyscf_log_name"]
    if log_src.is_file():
        shutil.copyfile(log_src, out / "pyscf.log")

    # Boltzmann-weighted counterpoise interaction & binding energies at T_nozzle
    def _weighted_avg(field: str, weight_key: str) -> float | None:
        num = 0.0
        den = 0.0
        for r in boltz["conformers"]:
            w = float(r.get(weight_key, 0.0))
            val = r["shard_doc"]["bsse_report"].get(field)
            if w > 0.0 and val is not None and math.isfinite(float(val)):
                num += w * float(val)
                den += w
        return (num / den) if den > 0.0 else None

    basis_downgrade, downgrade_reason = assess_nci_basis_downgrade(
        opt_method=str(winner_doc.get("opt_method", DEFAULT_OPT_METHOD)),
        opt_basis=str(winner_doc.get("opt_basis", DEFAULT_OPT_BASIS)),
        bsse_basis=str(winner_doc.get("bsse_basis", DEFAULT_BSSE_BASIS)),
    )

    avg_int_nozzle = _weighted_avg("delta_e_int_cp_kcal_mol", nozzle_weight_key)
    avg_bind_nozzle = _weighted_avg("delta_e_bind_cp_kcal_mol", nozzle_weight_key)

    winner_bsse = dict(winner_doc["bsse_report"])
    winner_bsse["partner_id"] = partner_id
    winner_bsse["opt_basis"] = winner_doc.get("opt_basis")
    winner_bsse["bsse_basis"] = winner_doc.get("bsse_basis")
    winner_bsse["basis_downgrade"] = basis_downgrade
    winner_bsse["downgrade_reason"] = downgrade_reason
    winner_bsse["publication_eligible"] = not basis_downgrade
    winner_bsse["dimer_opt_method"] = winner_doc.get("dimer_opt_method")
    winner_bsse["e_dimer_opt_hartree"] = winner_doc.get("e_dimer_opt_hartree")
    winner_bsse["hessian_calculated"] = bool(winner_doc.get("hessian_calculated", False))
    winner_bsse["n_imaginary_modes"] = winner_doc.get("n_imaginary_modes")
    if validated_masses is not None:
        winner_bsse["masses_amu"] = validated_masses
        winner_bsse["masses_amu_sha256"] = masses_sha256
    winner_bsse["boltzmann_weighted_cp_kcal_mol"] = {
        "energy_basis": boltz["boltzmann_energy_basis"],
        "nozzle_temp_k": t_nozzle,
        "ar_relaxation_barrier_cutoff_cm1": AR_RELAXATION_BARRIER_CM1,
        "ar_relaxation_barrier_cutoff_kcal_mol": round(AR_RELAXATION_BARRIER_KCAL_MOL, 4),
        "delta_e_int_cp_nozzle_T": avg_int_nozzle,
        "delta_e_bind_cp_nozzle_T": avg_bind_nozzle,
        "delta_e_int_cp_298K": avg_int_nozzle if abs(t_nozzle - 298.15) < 0.5 else None,
        "delta_e_bind_cp_298K": avg_bind_nozzle if abs(t_nozzle - 298.15) < 0.5 else None,
        "rotational_temp_note": (
            "Conformer populations are Boltzmann-weighted at nozzle/reservoir temperature T_nozzle "
            "(conformers with energy gap < 400 cm^-1 / 1.144 kcal/mol are flagged as Ar-relaxation candidates "
            "using an energy-gap proxy — true Ar relaxation depends on interconversion barrier height); "
            "2.0 K is reserved strictly for SPCAT rotational partition function Q_rot."
        ),
    }

    cand_rows: list[dict[str, Any]] = []
    for r in boltz["conformers"]:
        e_r = float(r["delta_g_298_hartree"] if r.get("delta_g_298_hartree") is not None else r["dft_energy_hartree"])
        rel_kcal = max(0.0, (e_r - winner_e_ref) * HARTREE_TO_KCAL_MOL)
        w_nozzle = float(r.get(nozzle_weight_key, 0.0))
        gap_below_400 = bool(rel_kcal > 0.0 and rel_kcal < AR_RELAXATION_BARRIER_KCAL_MOL)
        row_d: dict[str, Any] = {
            "conformer_index": int(r["conformer_index"]),
            "energy_hartree": float(r["dft_energy_hartree"]),
            "g_298_hartree": r.get("delta_g_298_hartree"),
            "rel_energy_kcal_mol": round(rel_kcal, 4),
            "relaxes_in_ar": gap_below_400,
            "energy_gap_below_400cm1_ar_relaxation_candidate": gap_below_400,
            "ar_relaxation_caveat": "barrier_height_not_computed_energy_gap_proxy",
            "n_imaginary_modes": r.get("n_imaginary_modes"),
            "degeneracy_g": int(r.get("degeneracy_g", 1)),
            "nozzle_temp_k": t_nozzle,
            "boltzmann_weight_nozzle_T": w_nozzle,
            "delta_e_int_cp_kcal_mol": r["shard_doc"]["bsse_report"].get("delta_e_int_cp_kcal_mol"),
            "delta_e_bind_cp_kcal_mol": r["shard_doc"]["bsse_report"].get("delta_e_bind_cp_kcal_mol"),
        }
        if abs(t_nozzle - 298.15) < 0.5:
            row_d["boltzmann_weight_298K"] = w_nozzle
        cand_rows.append(row_d)

    winner_bsse["dimer_conformer_refinement"] = {
        "max_refine_conformers": int(plan.get("max_refine_conformers", len(loaded_shards))),
        "expected_shards": plan.get("conformer_indices", []),
        "completed_shards": [int(d["conformer_index"]) for _, d in loaded_shards],
        "refined_count": len(loaded_shards),
        "unique_post_dft_count": post_dedup["unique_count"],
        "winner_index": winner_idx,
        "nozzle_temp_k": t_nozzle,
        "ar_relaxation_barrier_cutoff_cm1": AR_RELAXATION_BARRIER_CM1,
        "candidates": cand_rows,
    }
    _write_json_lf(out / "bsse_counterpoise.json", winner_bsse)

    ens_file = out / "crest_conformers.xyz"
    if ens_file.is_file():
        ens_frames_count = len(
            handoff.frames(
                ens_file.read_text(encoding="utf-8"),
                charge=int(plan["charge"]),
                multiplicity=int(plan["multiplicity"]),
            )
        )
        ensemble_xyz_name: str | None = "crest_conformers.xyz"
        candidate_count = max(1, ens_frames_count)
    else:
        ensemble_xyz_name = None
        candidate_count = int(plan.get("crest_total_candidates", len(loaded_shards)))

    meta_block: dict[str, Any] = {
        "partner_id": partner_id,
        "monomer_a_atoms": int(plan["monomer_a_atoms"]),
        "opt_basis": winner_doc.get("opt_basis"),
        "bsse_basis": winner_doc.get("bsse_basis"),
        "basis_downgrade": basis_downgrade,
        "downgrade_reason": downgrade_reason,
        "publication_eligible": not basis_downgrade,
        "nozzle_temp_k": t_nozzle,
        "energy_hartree": float(winner_bsse["e_dimer_hartree"]),
        "e_int_counterpoise_kcal_mol": winner_bsse["e_int_counterpoise_kcal_mol"],
        "delta_e_def_a_kcal_mol": winner_bsse.get("delta_e_def_a_kcal_mol"),
        "delta_e_def_b_kcal_mol": winner_bsse.get("delta_e_def_b_kcal_mol"),
        "delta_e_def_total_kcal_mol": winner_bsse.get("delta_e_def_total_kcal_mol"),
        "delta_e_bind_cp_kcal_mol": winner_bsse.get("delta_e_bind_cp_kcal_mol"),
        "bsse_correction_kcal_mol": winner_bsse["bsse_correction_kcal_mol"],
        "boltzmann_weighted_delta_e_int_cp_nozzle_T": avg_int_nozzle,
        "boltzmann_weighted_delta_e_bind_cp_nozzle_T": avg_bind_nozzle,
        "boltzmann_weighted_delta_e_int_cp_298K": winner_bsse["boltzmann_weighted_cp_kcal_mol"]["delta_e_int_cp_298K"],
        "boltzmann_weighted_delta_e_bind_cp_298K": winner_bsse["boltzmann_weighted_cp_kcal_mol"]["delta_e_bind_cp_298K"],
        "charge_a": int(plan["monomer_a_charge"]),
        "multiplicity_a": int(plan["monomer_a_multiplicity"]),
        "charge_b": int(plan["monomer_b_charge"]),
        "multiplicity_b": int(plan["monomer_b_multiplicity"]),
        "winner_conformer_index": winner_idx,
    }
    if validated_masses is not None:
        meta_block["masses_amu"] = validated_masses
        meta_block["masses_amu_sha256"] = masses_sha256

    manifest: dict[str, Any] = {
        "workflow_type": "nci_dimer",
        "input_name": str(plan["input_name"]),
        "charge": int(plan["charge"]),
        "multiplicity": int(plan["multiplicity"]),
        "length_unit": "angstrom",
        "method": f"CREST-NCI + {winner_bsse['method']}",
        "basis": str(winner_bsse["basis"]),
        "solvation": "gas",
        "solvent_name": None,
        "hessian_calculated": bool(winner_doc.get("hessian_calculated", False)),
        "n_imaginary_modes": winner_doc.get("n_imaginary_modes"),
        "course_id": str(course_id),
        "collaborator_institution": "Tennessee Tech University",
        "target_continuation": str(target_continuation),
        "starting_xyz": "input.xyz",
        "primary_xyz": "refined.xyz",
        "ensemble_xyz": ensemble_xyz_name,
        "candidate_count": candidate_count,
        "selected": "refined.xyz",
        "student_id": f"{str(course_id).lower()}_nci_student",
        "repository": repository or os.environ.get("GITHUB_REPOSITORY", "ProfJJK-CoChem/CoChem-BASE"),
        "commit": commit or os.environ.get("GITHUB_SHA", "0" * 40),
        "run_id": run_id or os.environ.get("GITHUB_RUN_ID", "0"),
        "attempt": attempt or os.environ.get("GITHUB_RUN_ATTEMPT", "1"),
        "metadata": meta_block,
    }
    _write_json_lf(out / "handoff_manifest.json", manifest)

    result_summary: dict[str, Any] = {
        "status": "COMPLETE",
        "partner_id": partner_id,
        "winner_conformer_index": winner_idx,
        "completed_shards": len(loaded_shards),
        "nozzle_temp_k": t_nozzle,
        "basis_downgrade": basis_downgrade,
        "downgrade_reason": downgrade_reason,
        "masses_amu_sha256": masses_sha256,
        "bsse_counterpoise_json": str(out / "bsse_counterpoise.json"),
        "handoff_manifest_json": str(out / "handoff_manifest.json"),
        "delta_e_int_cp_kcal_mol": winner_bsse["delta_e_int_cp_kcal_mol"],
        "delta_e_bind_cp_kcal_mol": winner_bsse.get("delta_e_bind_cp_kcal_mol"),
    }

    if handoff_dir is not None:
        h_out = handoff_dir.resolve()
        h_out.mkdir(parents=True, exist_ok=True)
        zip_path, sha_path, sha_full, _ = handoff.seal(out, h_out, manifest)
        handoff.verify(zip_path, sidecar_path=sha_path)
        result_summary["handoff_zip"] = str(zip_path)
        result_summary["handoff_sha256_sidecar"] = str(sha_path)
        result_summary["handoff_sha256"] = sha_full

    _heartbeat(
        f"Aggregation complete (partner_id={partner_id}, winner=conf_{winner_idx}, "
        f"shards={len(loaded_shards)}, dE_int_CP={winner_bsse['delta_e_int_cp_kcal_mol']:.3f} kcal/mol)"
    )
    return result_summary


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Parallel Decoupled 1:1 NCI Dimer BSSE Planner, Shard Runner, and Aggregator."
    )
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan-crest", action="store_true", help="Run preflight + CREST --nci planning and emit nci_plan.json.")
    mode.add_argument("--refine-shard", type=int, metavar="IDX", help="Refine 1-based conformer shard IDX with decoupled opt/bsse basis.")
    mode.add_argument("--aggregate-shards", action="store_true", help="Aggregate surviving shard_*.json outputs and emit handoff_manifest.json.")

    # Plan flags
    p.add_argument("--xyz", default=None, help="Dimer XYZ filename from examples/student_inputs/ or path (--plan-crest).")
    p.add_argument("--monomer-a-atoms", type=int, default=None, help="Leading atom count belonging to monomer A (--plan-crest).")
    p.add_argument("--charge", type=int, default=0)
    p.add_argument("--multiplicity", type=int, default=1)
    p.add_argument("--monomer-a-charge", type=int, default=0)
    p.add_argument("--monomer-a-multiplicity", type=int, default=1)
    p.add_argument("--monomer-b-charge", type=int, default=0)
    p.add_argument("--monomer-b-multiplicity", type=int, default=1)
    p.add_argument("--max-refine-conformers", type=int, default=3)
    p.add_argument("--partner-id", default="auto", help="Partner ID (auto, H2O, CO2, D2O, etc.).")
    p.add_argument("--deuterium-count", type=int, default=0, help="Number of deuterium atoms in complex (requires --masses-json if > 0 or partner_id == D2O).")
    p.add_argument("--masses-json", type=Path, default=None, help="JSON file with explicit per-atom masses_amu list (mandatory for D2O or deuterated species).")
    p.add_argument("--nozzle-temp-k", type=float, default=DEFAULT_NOZZLE_TEMP_K, help="Reservoir/nozzle temperature (K, default 298.15) for conformer Boltzmann weights (2.0 K reserved strictly for SPCAT Q_rot).")
    p.add_argument("--work-dir", type=Path, default=None)
    p.add_argument("--preflight-only", action="store_true")
    p.add_argument("--github-output", type=Path, default=None)

    # Shared / Shard / Aggregate flags
    p.add_argument("--plan", type=Path, default=None, help="Path to nci_plan.json (--refine-shard, --aggregate-shards).")
    p.add_argument("--output-dir", type=Path, default=None)
    p.add_argument("--opt-method", default=DEFAULT_OPT_METHOD)
    p.add_argument("--opt-basis", default=DEFAULT_OPT_BASIS)
    p.add_argument("--bsse-method", default=DEFAULT_BSSE_METHOD)
    p.add_argument("--bsse-basis", default=DEFAULT_BSSE_BASIS)
    p.add_argument("--grid-level", type=int, default=4)
    p.add_argument("--nlcgrid-level", type=int, default=2)
    p.add_argument("--cores", type=int, default=4)
    p.add_argument("--shards-dir", type=Path, default=None)
    p.add_argument("--handoff-dir", type=Path, default=None)
    p.add_argument("--course-id", default="CHEM312")
    p.add_argument("--target-continuation", choices=("workstation", "colab_gpu"), default="workstation")
    p.add_argument("--repository", default=None)
    p.add_argument("--commit", default=None)
    p.add_argument("--run-id", default=None)
    p.add_argument("--attempt", default=None)
    p.add_argument("--allow-no-true-minimum", action="store_true")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.plan_crest:
        if not args.xyz or args.monomer_a_atoms is None:
            print("ERROR: --plan-crest requires --xyz and --monomer-a-atoms.", file=sys.stderr)
            return 2
        res = plan_crest_nci(
            xyz=args.xyz,
            monomer_a_atoms=args.monomer_a_atoms,
            charge=args.charge,
            multiplicity=args.multiplicity,
            monomer_a_charge=args.monomer_a_charge,
            monomer_a_multiplicity=args.monomer_a_multiplicity,
            monomer_b_charge=args.monomer_b_charge,
            monomer_b_multiplicity=args.monomer_b_multiplicity,
            max_refine_conformers=args.max_refine_conformers,
            partner_id=args.partner_id,
            deuterium_count=args.deuterium_count,
            masses_json=args.masses_json,
            work_dir=args.work_dir,
            output_dir=args.output_dir,
            cores=args.cores,
            preflight_only=bool(args.preflight_only),
            github_output=args.github_output,
        )
        print(json.dumps({k: v for k, v in res.items() if k != "candidates"}, indent=2), flush=True)
        return 0

    if args.refine_shard is not None:
        if args.plan is None or args.output_dir is None:
            print("ERROR: --refine-shard requires --plan and --output-dir.", file=sys.stderr)
            return 2
        res = refine_nci_shard(
            plan_path=args.plan,
            shard_index=int(args.refine_shard),
            output_dir=args.output_dir,
            opt_method=args.opt_method,
            opt_basis=args.opt_basis,
            bsse_method=args.bsse_method,
            bsse_basis=args.bsse_basis,
            grid_level=args.grid_level,
            nlcgrid_level=args.nlcgrid_level,
            cores=args.cores,
        )
        print(
            json.dumps(
                {
                    "conformer_index": res["conformer_index"],
                    "partner_id": res["partner_id"],
                    "n_imaginary_modes": res["n_imaginary_modes"],
                    "delta_e_int_cp_kcal_mol": res["bsse_report"]["delta_e_int_cp_kcal_mol"],
                    "delta_e_bind_cp_kcal_mol": res["bsse_report"].get("delta_e_bind_cp_kcal_mol"),
                },
                indent=2,
            ),
            flush=True,
        )
        return 0

    if args.aggregate_shards:
        if args.plan is None or args.shards_dir is None or args.output_dir is None:
            print("ERROR: --aggregate-shards requires --plan, --shards-dir, and --output-dir.", file=sys.stderr)
            return 2
        res = aggregate_nci_shards(
            plan_path=args.plan,
            shards_dir=args.shards_dir,
            output_dir=args.output_dir,
            handoff_dir=args.handoff_dir,
            course_id=args.course_id,
            target_continuation=args.target_continuation,
            repository=args.repository,
            commit=args.commit,
            run_id=args.run_id,
            attempt=args.attempt,
            require_true_minimum=not bool(args.allow_no_true_minimum),
            nozzle_temp_k=args.nozzle_temp_k,
        )
        print(json.dumps(res, indent=2), flush=True)
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
