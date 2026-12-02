"""Generalized student workflow: XYZ -> Multi-Seed CREST 3.0.2 -> Stage-B Dedup -> CPU PySCF -> v2 Handoff.

Supports all 11 CoChem v2 elements (H, B, C, N, O, F, Si, P, S, Cl, Br),
charges in {-2..+2}, multiplicities in {1..3}, 1..64 atoms, and up to 256 frames.

Scientific routing invariants (Wave 1 DEC-01..DEC-04):
- CPU GitHub Actions runs multi-seed randomized parallel CREST 3.0.2 (K=4 default,
  configurable 1..6 via distinct RDKit ETKDGv3 or deterministic seeded perturbations,
  invoking external xTB via `--gfn2 --legacy --xnam <xtb> --nocross --chrg <Q> --uhf <mult-1>`),
  merges all shards with Stage-B ANDed deduplication (|dE| <= 0.05 kcal/mol,
  |dB|/B <= 0.1%, RMSD <= 0.125 A), computes an honest Chao-Jost / Good-Turing
  sampling coverage heuristic (explicitly labeled as a heuristic, NOT a completeness
  proof), and refines top conformers directly with `r2SCAN-D4` PySCF.
- Adaptive 5-MLFF GPU Sobol jiggle-quench runs on professor Colab GPU in Wave 2;
  CPU MLFF scoring (`aimnet2`/`mace`) remains available only when explicitly requested
  (neutral-only MACE-OFF24 remains strictly forbidden for charged, open-shell, or
  heteroatom F/S/Cl/Br/P/Si/B systems).
- CPU PySCF defaults to `r2SCAN-D4` (preserving `B3LYP-D3BJ`, `wB97X-V`, `wB97M-V`,
  `RHF`, `UHF`) with explicit `grids.level = 4` (`5` for Hessians/frequencies),
  `nlcgrids.level = 2` for VV10, unified `C-PCM` solvation default, exact principal
  monoisotopic nuclear masses (`isotope_avg=False`, `COMMON_ISOTOPE_MASSES`) for
  microwave rotational constants (`A_e/B_e/C_e`) and harmonic thermochemistry, and
  G(298.15 K) / E_0(2.0 K) Boltzmann weights when frequencies are computed.
- Emits a sealed, self-verified `cochem.student-handoff/2` ZIP + `.sha256` sidecar.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib.metadata as md
import json
import math
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
from typing import Any, Mapping, Sequence
import urllib.request

try:
    from .handoff import (
        DEFAULT_COLLABORATOR_INSTITUTION,
        V2_ALLOWED_CHARGES,
        V2_ALLOWED_COURSE_IDS,
        V2_ALLOWED_ELEMENTS,
        V2_ALLOWED_MULTIPLICITIES,
        V2_ALLOWED_SOLVATIONS,
        V2_ALLOWED_TARGET_CONTINUATIONS,
        V2_ALLOWED_WORKFLOW_TYPES,
        V2_MAX_FRAMES,
        frames,
        read_input,
        seal,
    )
except ImportError:
    from handoff import (  # type: ignore[no-redef]
        DEFAULT_COLLABORATOR_INSTITUTION,
        V2_ALLOWED_CHARGES,
        V2_ALLOWED_COURSE_IDS,
        V2_ALLOWED_ELEMENTS,
        V2_ALLOWED_MULTIPLICITIES,
        V2_ALLOWED_SOLVATIONS,
        V2_ALLOWED_TARGET_CONTINUATIONS,
        V2_ALLOWED_WORKFLOW_TYPES,
        V2_MAX_FRAMES,
        frames,
        read_input,
        seal,
    )

ROOT = Path(__file__).resolve().parents[1]

MACE_MODEL_URL = (
    "https://raw.githubusercontent.com/ACEsuit/mace-off/"
    "91a78c5a9c300d1104700d9352c8bfe449227737/mace_off24/MACE-OFF24_medium.model"
)
MACE_MODEL_SHA = "e5ccf5837f685899811a68754e7c994393bfd1a81720393b03c643b46c70bc69"

MACE_NEUTRAL_ONLY_ELEMENTS: frozenset[str] = frozenset({"H", "C", "N", "O"})
AIMNET2_REQUIRED_ELEMENTS: frozenset[str] = frozenset({"B", "F", "Si", "P", "S", "Cl", "Br"})

SUPPORTED_METHODS: dict[str, dict[str, Any]] = {
    "rhf": {"label": "RHF", "kind": "hf", "xc": None, "dispersion": None, "nlc": None},
    "uhf": {"label": "UHF", "kind": "hf", "xc": None, "dispersion": None, "nlc": None},
    "b3lyp-d3bj": {"label": "B3LYP-D3BJ", "kind": "dft", "xc": "b3lypg", "dispersion": "d3bj", "nlc": None},
    "r2scan-d4": {"label": "r2SCAN-D4", "kind": "dft", "xc": "r2scan", "dispersion": "d4", "nlc": None},
    "wb97x-v": {"label": "wB97X-V", "kind": "dft", "xc": "wb97x_v", "dispersion": None, "nlc": "vv10"},
    "wb97m-v": {"label": "wB97M-V", "kind": "dft", "xc": "wb97m_v", "dispersion": None, "nlc": "vv10"},
}

SUPPORTED_BASIS_SETS: dict[str, str] = {
    "sto-3g": "STO-3G",
    "def2-svp": "def2-SVP",
    "def2-svpd": "def2-SVPD",
    "def2-tzvp": "def2-TZVP",
    "def2-tzvpd": "def2-TZVPD",
    "ma-def2-tzvp": "ma-def2-TZVP",
    "def2-tzvpp": "def2-TZVPP",
}

SUPPORTED_PCM_VARIANTS: dict[str, str] = {
    "c-pcm": "C-PCM",
    "cpcm": "C-PCM",
    "ief-pcm": "IEF-PCM",
    "iefpcm": "IEF-PCM",
    "ss(v)pe": "SS(V)PE",
    "cosmo": "COSMO",
}

SOLVENT_DIELECTRICS: dict[str, float] = {
    "water": 78.3553,
    "acetonitrile": 35.688,
    "dmso": 46.826,
    "methanol": 32.613,
    "ethanol": 24.852,
    "dichloromethane": 8.93,
    "chloroform": 4.7113,
    "thf": 7.4257,
    "toluene": 2.3741,
}

DEFAULT_STUDENT_METHOD = "r2SCAN-D4"
DEFAULT_PCM_VARIANT = "C-PCM"
DEFAULT_CREST_SEEDS = 4
MIN_CREST_SEEDS = 1
MAX_CREST_SEEDS = 6
STAGE_B_ENERGY_TOL_KCAL = 0.05
STAGE_B_ROT_REL_TOL = 0.001  # 0.1%
STAGE_B_RMSD_TOL_ANG = 0.125
CHAO_JOST_CONVERGENCE_THRESHOLD = 0.95
WAVE2_GPU_MLFF_NOTE = (
    "Adaptive 5-MLFF GPU Sobol jiggle-quench runs on professor Colab GPU in Wave 2; "
    "CPU GitHub Actions runs multi-seed CREST 3.0.2 -> Stage-B ANDed dedup -> "
    "Chao-Jost heuristic -> direct r2SCAN-D4 PySCF refinement."
)

# Exact CODATA 2018 / SI physical constants
HARTREE_TO_EV = 27.211386245988
HARTREE_TO_KCAL_MOL = 627.5094740631
HARTREE_TO_CM1 = 219474.63136320
BOHR_TO_ANGSTROM = 0.529177210903
CONV_AMU_A2_TO_MHZ = 505379.04596
PLANCK_SI = 6.62607015e-34
BOLTZMANN_SI = 1.380649e-23
SPEED_OF_LIGHT_CM_S = 2.99792458e10
ATOMIC_MASS_KG = 1.66053906660e-27
HARTREE_TO_J = 4.3597447222071e-18
KB_HARTREE_PER_K = BOLTZMANN_SI / HARTREE_TO_J
V2_MAX_REFINE = 25


def validate_refinement_bounds(energy_window_kcal: float, max_refine: int) -> tuple[float, int]:
    """Fail closed on non-finite/negative energy windows or out-of-range max_refine values."""
    if isinstance(energy_window_kcal, bool) or not isinstance(energy_window_kcal, (int, float)):
        raise ValueError(f"energy_window_kcal must be a finite non-negative number, got {energy_window_kcal!r}")
    window_limit = float(energy_window_kcal)
    if not math.isfinite(window_limit) or window_limit < 0.0:
        raise ValueError(f"energy_window_kcal must be finite and >= 0.0, got {energy_window_kcal!r}")
    if isinstance(max_refine, bool) or not isinstance(max_refine, int):
        raise ValueError(f"max_refine must be an integer in 1..{V2_MAX_REFINE}, got {max_refine!r}")
    if not (1 <= max_refine <= V2_MAX_REFINE):
        raise ValueError(f"max_refine must be in 1..{V2_MAX_REFINE}, got {max_refine!r}")
    return window_limit, max_refine


def save_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")


def requires_charge_aware_aimnet2(
    elements: Sequence[str],
    charge: int = 0,
    multiplicity: int = 1,
) -> bool:
    """Return True when neutral-only MACE-OFF24 is scientifically invalid and AIMNet2 is mandatory."""
    if not isinstance(charge, int) or isinstance(charge, bool) or charge not in V2_ALLOWED_CHARGES:
        raise ValueError(f"Unsupported charge {charge!r}; expected one of {V2_ALLOWED_CHARGES}")
    if (
        not isinstance(multiplicity, int)
        or isinstance(multiplicity, bool)
        or multiplicity not in V2_ALLOWED_MULTIPLICITIES
    ):
        raise ValueError(f"Unsupported multiplicity {multiplicity!r}; expected one of {V2_ALLOWED_MULTIPLICITIES}")
    elem_set = set(elements)
    disallowed = elem_set - set(V2_ALLOWED_ELEMENTS)
    if disallowed:
        raise ValueError(f"Unsupported element(s) {sorted(disallowed)}; allowed: {sorted(V2_ALLOWED_ELEMENTS)}")
    if charge != 0 or multiplicity != 1:
        return True
    if elem_set & AIMNET2_REQUIRED_ELEMENTS:
        return True
    return not elem_set.issubset(MACE_NEUTRAL_ONLY_ELEMENTS)


def normalize_pcm_variant(pcm_variant: str | None = DEFAULT_PCM_VARIANT) -> str:
    """Resolve and validate the PySCF PCM variant (`C-PCM` default matching CoChem-KINETIC)."""
    key = (pcm_variant or DEFAULT_PCM_VARIANT).strip().lower()
    if key not in SUPPORTED_PCM_VARIANTS:
        raise ValueError(
            f"Unsupported pcm_variant {pcm_variant!r}; supported: {sorted(set(SUPPORTED_PCM_VARIANTS.values()))}"
        )
    return SUPPORTED_PCM_VARIANTS[key]


def validate_crest_seeds(n_seeds: int) -> int:
    """Fail closed on invalid multi-seed CREST shard counts outside 1..6."""
    if isinstance(n_seeds, bool) or not isinstance(n_seeds, int):
        raise ValueError(f"crest_seeds must be an integer in {MIN_CREST_SEEDS}..{MAX_CREST_SEEDS}, got {n_seeds!r}")
    if not (MIN_CREST_SEEDS <= n_seeds <= MAX_CREST_SEEDS):
        raise ValueError(f"crest_seeds must be in {MIN_CREST_SEEDS}..{MAX_CREST_SEEDS}, got {n_seeds!r}")
    return int(n_seeds)


def select_mlff_backend(
    elements: Sequence[str],
    charge: int = 0,
    multiplicity: int = 1,
    requested: str = "auto",
) -> str:
    """Resolve and validate the MLFF scoring engine (`none`, `aimnet2`, or `mace`).

    `requested="none"` (or `"crest_direct"`) selects direct CREST -> PySCF refinement
    per DEC-03 (CPU GitHub Actions skips heavy CPU PyTorch/MLFF install; Wave 2 runs
    adaptive 5-MLFF GPU Sobol jiggle-quench on professor Colab GPU).
    Strictly rejects `requested="mace"` for charged (Q != 0), open-shell
    (multiplicity != 1), or F/S/Cl/Br/P/Si/B molecules, routing them exclusively
    to charge-aware `aimnet2`.
    """
    choice = (requested or "auto").strip().lower()
    if choice in {"none", "crest_direct", "direct"}:
        # Still validate charge/multiplicity/elements fail-closed.
        requires_charge_aware_aimnet2(elements, charge=charge, multiplicity=multiplicity)
        return "none"
    if choice not in {"auto", "aimnet2", "mace"}:
        raise ValueError(f"Unsupported MLFF backend {requested!r}; expected 'none', 'auto', 'aimnet2', or 'mace'")
    needs_aimnet2 = requires_charge_aware_aimnet2(elements, charge=charge, multiplicity=multiplicity)
    if needs_aimnet2:
        if choice == "mace":
            raise ValueError(
                "Neutral-only MACE-OFF24 is forbidden for charged (Q != 0), open-shell, "
                "or heteroatom (F/S/Cl/Br/P/Si/B) species; use charge-aware AIMNet2."
            )
        return "aimnet2"
    if choice == "mace":
        return "mace"
    return "aimnet2"


def normalize_method_and_basis(method: str, basis: str) -> tuple[dict[str, Any], str]:
    method_key = (method or "").strip().lower()
    if method_key not in SUPPORTED_METHODS:
        raise ValueError(
            f"Unsupported PySCF method {method!r}; supported: {[v['label'] for v in SUPPORTED_METHODS.values()]}"
        )
    basis_key = (basis or "").strip().lower()
    if basis_key not in SUPPORTED_BASIS_SETS:
        raise ValueError(f"Unsupported basis set {basis!r}; supported: {list(SUPPORTED_BASIS_SETS.values())}")
    return SUPPORTED_METHODS[method_key], SUPPORTED_BASIS_SETS[basis_key]


def build_crest_argv(
    crest_exe: str | Path,
    xtb_exe: str | Path,
    *,
    input_xyz: str = "input.xyz",
    charge: int = 0,
    multiplicity: int = 1,
    cores: int = 1,
    nci: bool = False,
    quick: bool = False,
) -> list[str]:
    """Construct the CREST 3.0.2 command preserving the verified `--legacy --xnam --nocross` fix."""
    if charge not in V2_ALLOWED_CHARGES:
        raise ValueError(f"Unsupported charge {charge!r}")
    if multiplicity not in V2_ALLOWED_MULTIPLICITIES:
        raise ValueError(f"Unsupported multiplicity {multiplicity!r}")
    uhf = multiplicity - 1
    argv = [
        str(crest_exe),
        input_xyz,
        "--gfn2",
        "--legacy",
        "--xnam",
        str(xtb_exe),
    ]
    if nci:
        argv.append("--nci")
    if quick:
        argv.append("--quick")
    argv.extend(
        [
            "--nocross",
            "--chrg",
            str(charge),
            "--uhf",
            str(uhf),
            "--T",
            str(max(1, int(cores))),
        ]
    )
    return argv


def input_file(filename: str) -> Path:
    """Resolve an input XYZ file either from `examples/student_inputs/` or a direct regular file path."""
    candidate = Path(filename)
    if candidate.is_file() and not candidate.is_symlink() and candidate.suffix.lower() == ".xyz":
        return candidate.resolve()
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,96}\.xyz", filename):
        raise ValueError("Select a valid .xyz filename from examples/student_inputs or an existing .xyz file path")
    source = ROOT / "examples" / "student_inputs" / filename
    if source.is_symlink() or not source.is_file() or source.resolve().parent != (ROOT / "examples" / "student_inputs").resolve():
        raise ValueError("XYZ must be an ordinary file in examples/student_inputs")
    return source


def _probe_binary_version(exe_path: str) -> str | None:
    """Capture the first non-empty version line from an authentic local binary."""
    try:
        proc = subprocess.run(
            [exe_path, "--version"],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
    except OSError:
        return None
    combined = "\n".join(part for part in (proc.stdout, proc.stderr) if part)
    non_border: list[str] = []
    for line in combined.splitlines():
        cleaned = line.strip()
        if not cleaned or not any(ch.isalnum() for ch in cleaned):
            continue
        if "version" in cleaned.lower():
            return cleaned[:200]
        non_border.append(cleaned[:200])
    return non_border[0] if non_border else None


def _resolve_free_engines(payload_dir: Path) -> tuple[str, str, dict[str, str]]:
    """Resolve authentic local xTB and CREST binaries and bind SHA-256 + version provenance."""
    env = dict(os.environ)
    free_root_raw = env.get("COCHEM_FREE_ROOT", "").strip()
    source_kind = "local_workstation_env"
    xtb_path: str | None = None
    crest_path: str | None = None
    upstream_manifest: dict[str, Any] | None = None

    if free_root_raw:
        engine_root = Path(free_root_raw)
        xtb_candidate = engine_root / "xtb/xtb-dist/bin/xtb"
        crest_candidate = engine_root / "crest/crest/crest"
        if xtb_candidate.is_file() and crest_candidate.is_file():
            xtb_path = str(xtb_candidate.resolve())
            crest_path = str(crest_candidate.resolve())
            source_kind = "cochem_free_root"
            xtb_share = engine_root / "xtb/xtb-dist/share/xtb"
            if xtb_share.is_dir():
                env["XTBPATH"] = str(xtb_share)
            env["PATH"] = str(xtb_candidate.parent) + os.pathsep + env.get("PATH", "")
            engines_json = engine_root / "engines.json"
            if engines_json.is_file():
                try:
                    loaded = json.loads(engines_json.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        upstream_manifest = loaded
                except Exception as exc:
                    raise RuntimeError(f"Unreadable engines.json in COCHEM_FREE_ROOT: {exc}") from exc

    if not xtb_path:
        xtb_path = next(
            (
                str(Path(candidate).resolve())
                for candidate in (env.get("COCHEM_XTB_BIN"), env.get("XTB_CMD"), shutil.which("xtb"))
                if candidate and Path(candidate).is_file()
            ),
            None,
        )
    if not crest_path:
        crest_path = next(
            (
                str(Path(candidate).resolve())
                for candidate in (env.get("COCHEM_CREST_BIN"), env.get("CREST_CMD"), shutil.which("crest"))
                if candidate and Path(candidate).is_file()
            ),
            None,
        )
    if not xtb_path or not crest_path:
        raise RuntimeError(
            "Unable to locate authentic xTB and CREST binaries. "
            "Run inside GitHub Codespaces or GitHub Actions (with scripts/install_free_engines.py), "
            "or set COCHEM_FREE_ROOT / COCHEM_XTB_BIN / COCHEM_CREST_BIN."
        )

    def _sha256_path(path_str: str) -> str:
        with Path(path_str).open("rb") as handle:
            return hashlib.file_digest(handle, "sha256").hexdigest()

    xtb_sha = _sha256_path(xtb_path)
    crest_sha = _sha256_path(crest_path)

    # If COCHEM_FREE_ROOT provided a manifest with binary SHA-256 entries, verify them against disk.
    if isinstance(upstream_manifest, dict):
        for key, actual_sha in (("xtb", xtb_sha), ("crest", crest_sha)):
            entry = upstream_manifest.get(key)
            if isinstance(entry, dict):
                expected = entry.get("binary_sha256") or entry.get("executable_sha256") or entry.get("sha256")
                if isinstance(expected, str) and len(expected) == 64 and expected.lower() != actual_sha.lower():
                    raise RuntimeError(
                        f"COCHEM_FREE_ROOT manifest SHA-256 mismatch for {key}: "
                        f"expected {expected}, observed {actual_sha}"
                    )

    provenance: dict[str, Any] = {
        "schema": "cochem.local-free-engines/1",
        "source": source_kind,
        "xtb": {
            "path": xtb_path,
            "sha256": xtb_sha,
            "observed_version": _probe_binary_version(xtb_path),
        },
        "crest": {
            "path": crest_path,
            "sha256": crest_sha,
            "observed_version": _probe_binary_version(crest_path),
        },
        "xtbpath": env.get("XTBPATH"),
    }
    if upstream_manifest is not None:
        provenance["upstream_manifest"] = upstream_manifest
    save_json(payload_dir / "engines.json", provenance)
    return xtb_path, crest_path, env


def _evaluate_aimnet2_via_subprocess(
    python_exe: str,
    symbols: Sequence[str],
    coords: Sequence[Sequence[float]],
    *,
    charge: int,
    multiplicity: int,
    model_name: str,
) -> dict[str, Any]:
    """Run authentic AIMNet2ASE in the host's isolated COCHEM_AIMNET_PYTHON venv."""
    helper = (
        "import json, math, sys\n"
        "import numpy as np\n"
        "from ase import Atoms\n"
        "from aimnet.calculators import AIMNet2ASE\n"
        "req = json.loads(sys.stdin.read())\n"
        "atoms = Atoms(list(req['symbols']), positions=list(req['coords']))\n"
        "atoms.info['charge'] = int(req['charge'])\n"
        "atoms.info['spin'] = int(req['multiplicity'])\n"
        "atoms.calc = AIMNet2ASE(req['model_name'], charge=int(req['charge']), mult=int(req['multiplicity']))\n"
        "e_ev = float(atoms.get_potential_energy())\n"
        "f_ev_ang = np.asarray(atoms.get_forces(), dtype=float)\n"
        "if not math.isfinite(e_ev) or f_ev_ang.shape != (len(req['symbols']), 3) or not np.isfinite(f_ev_ang).all():\n"
        "    raise RuntimeError('AIMNet2 returned non-finite energy or forces')\n"
        "print(json.dumps({'energy_ev': e_ev, 'forces_ev_ang': f_ev_ang.tolist()}))\n"
    )
    req_json = json.dumps(
        {
            "symbols": list(symbols),
            "coords": [list(map(float, row)) for row in coords],
            "charge": int(charge),
            "multiplicity": int(multiplicity),
            "model_name": model_name,
        }
    )
    proc = subprocess.run(
        [python_exe, "-c", helper],
        input=req_json,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Isolated COCHEM_AIMNET_PYTHON ({python_exe}) failed (exit {proc.returncode}): "
            f"{proc.stderr.strip() or proc.stdout.strip()}"
        )
    import numpy as np

    out = json.loads(proc.stdout.strip().splitlines()[-1])
    energy_ev = float(out["energy_ev"])
    forces_ev_ang = np.asarray(out["forces_ev_ang"], dtype=float)
    energy_hartree = energy_ev / HARTREE_TO_EV
    gradient_eh_bohr = (-forces_ev_ang * BOHR_TO_ANGSTROM / HARTREE_TO_EV).tolist()
    return {
        "status": "SUCCESS",
        "backend": "aimnet2",
        "model": model_name,
        "charge": int(charge),
        "multiplicity": int(multiplicity),
        "energy_hartree": energy_hartree,
        "gradient_hartree_per_bohr": gradient_eh_bohr,
        "runtime_python": python_exe,
    }


def _evaluate_aimnet2_frame(
    symbols: Sequence[str],
    coords: Sequence[Sequence[float]],
    *,
    charge: int,
    multiplicity: int,
    model_name: str = "aimnet2",
) -> dict[str, Any]:
    """Evaluate single-point energy & gradient using charge-aware AIMNet2 on CPU."""
    import numpy as np
    from ase import Atoms

    try:
        from aimnet.calculators import AIMNet2ASE  # type: ignore[import-not-found]
    except ImportError as exc:
        aimnet_py = os.environ.get("COCHEM_AIMNET_PYTHON", "").strip()
        if aimnet_py and Path(aimnet_py).is_file():
            return _evaluate_aimnet2_via_subprocess(
                aimnet_py,
                symbols,
                coords,
                charge=charge,
                multiplicity=multiplicity,
                model_name=model_name,
            )
        raise RuntimeError(
            "Charge-aware AIMNet2 package (`aimnet`) is required for this system but is not installed "
            "in the current interpreter and COCHEM_AIMNET_PYTHON is not configured."
        ) from exc

    atoms = Atoms(list(symbols), positions=list(coords))
    atoms.info["charge"] = int(charge)
    atoms.info["spin"] = int(multiplicity)
    calc = AIMNet2ASE(model_name, charge=int(charge), mult=int(multiplicity))
    atoms.calc = calc
    energy_ev = float(atoms.get_potential_energy())
    forces_ev_ang = np.asarray(atoms.get_forces(), dtype=float)
    if not math.isfinite(energy_ev) or forces_ev_ang.shape != (len(symbols), 3) or not np.isfinite(forces_ev_ang).all():
        raise RuntimeError("AIMNet2 returned non-finite energy or forces")
    energy_hartree = energy_ev / HARTREE_TO_EV
    gradient_eh_bohr = (-forces_ev_ang * BOHR_TO_ANGSTROM / HARTREE_TO_EV).tolist()
    return {
        "status": "SUCCESS",
        "backend": "aimnet2",
        "model": model_name,
        "charge": int(charge),
        "multiplicity": int(multiplicity),
        "energy_hartree": energy_hartree,
        "gradient_hartree_per_bohr": gradient_eh_bohr,
    }


def _download_verified_mace_model(work: Path) -> Path:
    model = work / "MACE-OFF24_medium.model"
    if not model.is_file():
        with urllib.request.urlopen(MACE_MODEL_URL, timeout=90) as src, model.open("wb") as dst:
            shutil.copyfileobj(src, dst)
    with model.open("rb") as handle:
        if hashlib.file_digest(handle, "sha256").hexdigest() != MACE_MODEL_SHA:
            raise ValueError("MACE-OFF24 checkpoint SHA-256 mismatch")
    return model


def _apply_solvation(
    mf: Any,
    solvation: str,
    solvent_name: str | None,
    *,
    pcm_variant: str = DEFAULT_PCM_VARIANT,
) -> Any:
    if solvation == "gas":
        return mf
    eps_key = (solvent_name or "water").strip().lower()
    if eps_key not in SOLVENT_DIELECTRICS:
        raise ValueError(
            f"Unsupported solvent_name {solvent_name!r}; supported: {sorted(SOLVENT_DIELECTRICS)}"
        )
    eps = SOLVENT_DIELECTRICS[eps_key]
    if solvation == "pcm":
        variant = normalize_pcm_variant(pcm_variant)
        mf = mf.PCM()
        mf.with_solvent.method = variant
        mf.with_solvent.eps = eps
        return mf
    if solvation == "ddcosmo":
        mf = mf.DDCOSMO()
        mf.with_solvent.eps = eps
        return mf
    raise ValueError(f"Unsupported solvation {solvation!r}")


def _build_pyscf_mf(
    mol: Any,
    method_spec: dict[str, Any],
    *,
    solvation: str,
    solvent_name: str | None,
    grid_level: int = 4,
    nlcgrid_level: int = 2,
    pcm_variant: str = DEFAULT_PCM_VARIANT,
) -> Any:
    from pyscf import dft, scf

    if isinstance(grid_level, bool) or not isinstance(grid_level, int) or grid_level < 1:
        raise ValueError(f"grid_level must be an integer >= 1, got {grid_level!r}")
    if isinstance(nlcgrid_level, bool) or not isinstance(nlcgrid_level, int) or nlcgrid_level < 1:
        raise ValueError(f"nlcgrid_level must be an integer >= 1, got {nlcgrid_level!r}")

    unrestricted = mol.spin != 0 or method_spec["label"] == "UHF"
    if method_spec["kind"] == "hf":
        mf = scf.UHF(mol) if unrestricted else scf.RHF(mol)
    else:
        mf = (dft.UKS(mol) if unrestricted else dft.RKS(mol)).density_fit()
        mf.xc = method_spec["xc"]
        mf.grids.level = int(grid_level)
        nlc = method_spec.get("nlc")
        disp = method_spec.get("dispersion")
        if nlc and disp:
            raise ValueError(
                f"Method Matrix v4 Guard G7 violation: cannot combine nonlocal correlation {nlc!r} "
                f"with empirical dispersion {disp!r}."
            )
        if nlc:
            mf.nlc = nlc
            mf.nlcgrids.level = int(nlcgrid_level)
        elif disp:
            mf.disp = disp
    mf = _apply_solvation(mf, solvation, solvent_name, pcm_variant=pcm_variant)
    mf.conv_tol = 1e-9
    return mf


def get_monoisotopic_masses_amu(mol: Any) -> Any:
    """Return exact principal monoisotopic nuclear masses (amu) for a PySCF Mole.

    Explicitly calls `mol.atom_mass_list(isotope_avg=False, mass_table=elements.COMMON_ISOTOPE_MASSES)`
    so PySCF uses exact physical principal-isotope nuclear masses (e.g., ^1H = 1.007825,
    ^16O = 15.994915, ^35Cl = 34.968853 amu) rather than either natural abundance-averaged
    atomic weights (Cl = 35.45) or integer mass numbers (ISOTOPE_MAIN: H=1, Cl=35).
    """
    import numpy as np
    from pyscf.data import elements

    mass_table = getattr(elements, "COMMON_ISOTOPE_MASSES", None)
    if mass_table is not None:
        return np.asarray(
            mol.atom_mass_list(isotope_avg=False, mass_table=mass_table),
            dtype=np.float64,
        )
    return np.asarray(mol.atom_mass_list(isotope_avg=False), dtype=np.float64)


def resolve_monoisotopic_masses_for_symbols(symbols: Sequence[str]) -> Any:
    """Resolve exact principal monoisotopic masses (amu) for element symbols (never isotope-averaged)."""
    import numpy as np

    try:
        from cochem_base.core_engine.cochem_mass_resolver import get_dynamic_atomic_mass  # type: ignore[import-not-found]

        return np.asarray([float(get_dynamic_atomic_mass(s)) for s in symbols], dtype=np.float64)
    except Exception:
        pass
    try:
        from pyscf.data import elements as pyscf_elements

        table = getattr(pyscf_elements, "COMMON_ISOTOPE_MASSES", None)
        if table is not None:
            return np.asarray(
                [float(table[pyscf_elements.charge(s)]) for s in symbols],
                dtype=np.float64,
            )
    except Exception:
        pass
    try:
        from mendeleev import element as mendeleev_element  # type: ignore[import-not-found]

        resolved: list[float] = []
        for s in symbols:
            el = mendeleev_element(s)
            candidates = [
                iso
                for iso in el.isotopes
                if iso.mass is not None and iso.abundance is not None and float(iso.abundance) > 0.0
            ]
            if not candidates:
                raise RuntimeError(f"No natural principal isotope with abundance found for {s!r}")
            principal = max(candidates, key=lambda iso: (float(iso.abundance), -int(iso.mass_number)))
            resolved.append(float(principal.mass))
        return np.asarray(resolved, dtype=np.float64)
    except Exception as exc:
        raise RuntimeError(
            "Unable to resolve monoisotopic nuclear masses dynamically; install cochem_base, pyscf, or mendeleev."
        ) from exc


def apply_hessian_asr_and_validate(
    hess_raw: Any,
    *,
    enforce_asr: bool = True,
    max_post_tr_residual: float = 1e-3,
) -> tuple[Any, dict[str, Any]]:
    """Symmetrize a (natm, natm, 3, 3) Cartesian Hessian, enforce exact ASR, and fail-closed on residuals.

    Order of operations:
      1. Symmetrize off-diagonal (and all) blocks FIRST: `0.5 * (H + H^T)`.
      2. Enforce exact translational Acoustic Sum Rule on each atom self-block:
         `H[a, a] = -sum_{b != a} H[a, b]`.
      3. Re-symmetrize `H` once (`0.5 * (H + H^T)`) so diagonal blocks are strictly symmetric
         while off-diagonal blocks remain unchanged.
      4. Fail closed with `RuntimeError` if `post_tr_res > max_post_tr_residual` or
         `post_asymm > max_post_tr_residual`.
    """
    import numpy as np

    h_in = np.asarray(hess_raw, dtype=np.float64)
    if h_in.ndim != 4 or h_in.shape[0] != h_in.shape[1] or h_in.shape[2:] != (3, 3):
        raise ValueError(f"Expected Cartesian Hessian of shape (natm, natm, 3, 3); got {h_in.shape}.")
    if not np.all(np.isfinite(h_in)):
        raise RuntimeError("Cartesian Hessian contains non-finite (NaN/Inf) entries.")

    tol = float(max_post_tr_residual)
    if tol <= 0.0 or not math.isfinite(tol):
        raise ValueError(f"max_post_tr_residual must be a positive finite float; got {max_post_tr_residual!r}.")

    natm = int(h_in.shape[0])
    if natm > 0:
        raw_tr_res = float(max(np.max(np.abs(h_in.sum(axis=0))), np.max(np.abs(h_in.sum(axis=1)))))
        raw_asymm = float(np.max(np.abs(h_in - h_in.transpose(1, 0, 3, 2))))
    else:
        raw_tr_res = 0.0
        raw_asymm = 0.0

    hess = h_in.copy()
    asr_applied = False
    if enforce_asr and natm >= 2:
        # Step 1: Symmetrize off-diagonal blocks FIRST so raw off-diagonal asymmetry never pollutes H[a, a].
        hess = 0.5 * (hess + hess.transpose(1, 0, 3, 2))
        # Step 2: Enforce translational Acoustic Sum Rule on each atom self-block.
        for a in range(natm):
            hess[a, a] = -np.sum([hess[a, b] for b in range(natm) if b != a], axis=0)
        # Step 3: Re-symmetrize once to ensure exact diagonal symmetry (off-diagonals are already symmetric).
        hess = 0.5 * (hess + hess.transpose(1, 0, 3, 2))
        asr_applied = True
    elif enforce_asr and natm == 1:
        hess = np.zeros_like(h_in)
        asr_applied = True

    if natm > 0:
        post_tr_res = float(max(np.max(np.abs(hess.sum(axis=0))), np.max(np.abs(hess.sum(axis=1)))))
        post_asymm = float(np.max(np.abs(hess - hess.transpose(1, 0, 3, 2))))
    else:
        post_tr_res = 0.0
        post_asymm = 0.0

    diag_meta = {
        "asr_applied": asr_applied,
        "max_post_tr_residual_eh_bohr2": tol,
        "raw_translational_residual_eh_bohr2": raw_tr_res,
        "post_translational_residual_eh_bohr2": post_tr_res,
        "raw_max_asymmetry_eh_bohr2": raw_asymm,
        "post_max_asymmetry_eh_bohr2": post_asymm,
    }
    if post_tr_res > tol or post_asymm > tol:
        raise RuntimeError(
            "Cartesian Hessian failed post-ASR translational/symmetry validation: "
            f"post_tr_res={post_tr_res:.6e}, post_asymm={post_asymm:.6e} "
            f"(limit={tol:.6e} Eh/bohr^2; raw_tr_res={raw_tr_res:.6e}, raw_asymm={raw_asymm:.6e})."
        )
    return hess, diag_meta


def compute_validated_pyscf_hessian(
    mf: Any,
    *,
    enforce_asr: bool = True,
    max_post_tr_residual: float = 1e-3,
) -> tuple[Any, dict[str, Any]]:
    """Compute PySCF Cartesian Hessian and enforce exact translational acoustic sum rule (ASR).

    PySCF 2.14.0 (`pyscf-dispersion`) includes D3BJ/D4 dispersion 2nd derivatives in
    `mf.Hessian().kernel()` via `get_dispersion()`. However, meta-GGA functionals such as
    `r2SCAN` exhibit a nuclear-cusp Becke grid quadrature error strictly on the atom self-block
    `H[A, A]` (~2.4e-2 Eh/bohr^2 on O in H2O at `grids.level=5`) that violates translational
    invariance (`sum_B H[A, B] = 0`). Symmetrizing off-diagonal blocks first, setting
    `H[A, A] = -sum_{B != A} H[A, B]`, re-symmetrizing once, and enforcing
    `post_tr_res <= max_post_tr_residual` eliminates >99% of that quadrature error
    (~1e-4 Eh/bohr^2 vs central FD of complete gradients) while failing closed on corrupted Hessians.
    """
    import numpy as np

    hess_raw = np.asarray(mf.Hessian().kernel(), dtype=np.float64)
    return apply_hessian_asr_and_validate(
        hess_raw,
        enforce_asr=enforce_asr,
        max_post_tr_residual=max_post_tr_residual,
    )


def compute_rotational_and_dipole_properties(mol: Any, mf: Any) -> dict[str, Any]:
    """Compute principal rotational constants A_e/B_e/C_e (MHz) and principal-axis dipole (Debye).

    Uses exact principal monoisotopic nuclear masses (`isotope_avg=False`, `COMMON_ISOTOPE_MASSES`)
    matching rotational/microwave spectroscopy conventions.
    """
    import numpy as np

    coords_ang = np.asarray(mol.atom_coords(unit="Angstrom"), dtype=np.float64)
    masses_amu = get_monoisotopic_masses_amu(mol)
    total_mass = float(np.sum(masses_amu))
    com = np.sum(coords_ang * masses_amu[:, None], axis=0) / total_mass
    rel = coords_ang - com[None, :]
    r2 = np.sum(rel * rel, axis=1)
    inertia = np.zeros((3, 3), dtype=np.float64)
    for m_i, r_i, r2_i in zip(masses_amu, rel, r2):
        inertia += m_i * (r2_i * np.eye(3) - np.outer(r_i, r_i))
    eigvals, eigvecs = np.linalg.eigh(inertia)
    # Sort eigenvalues ascending: I_a <= I_b <= I_c -> A_e >= B_e >= C_e
    order = np.argsort(eigvals)
    eigvals = eigvals[order]
    axes = eigvecs[:, order]
    rot_mhz = [
        float(CONV_AMU_A2_TO_MHZ / val) if val > 1e-9 else None
        for val in eigvals
    ]

    dip_cart = np.asarray(mf.dip_moment(unit="Debye", verbose=0), dtype=np.float64)
    dip_pa = axes.T @ dip_cart
    return {
        "mass_convention": "monoisotopic_principal_isotope",
        "atomic_masses_amu": [float(m) for m in masses_amu],
        "rotational_constants_mhz": {
            "A_e": rot_mhz[0],
            "B_e": rot_mhz[1],
            "C_e": rot_mhz[2],
        },
        "moments_of_inertia_amu_ang2": [float(v) for v in eigvals],
        "dipole_principal_debye": {
            "mu_a": float(abs(dip_pa[0])),
            "mu_b": float(abs(dip_pa[1])),
            "mu_c": float(abs(dip_pa[2])),
            "mu_total": float(np.linalg.norm(dip_cart)),
        },
        "dipole_cartesian_debye": [float(v) for v in dip_cart],
    }


def compute_rrho_qrrho_thermochemistry(
    mol: Any,
    energy_hartree: float,
    freqs_cm1: Sequence[float],
    *,
    temperature_k: float = 298.15,
    pressure_pa: float = 101325.0,
    qrrho_cutoff_cm1: float = 100.0,
    qrrho_alpha: float = 4.0,
    b_av_si: float = 1.0e-44,
    symmetry_number: int | None = None,
) -> dict[str, Any]:
    """Compute exact monoisotopic harmonic ZPE, E_0, RRHO, and Grimme (2012) qRRHO G(T).

    Uses exact principal monoisotopic masses (`isotope_avg=False`, `COMMON_ISOTOPE_MASSES`)
    rather than PySCF `thermo.thermo`'s hardcoded `isotope_avg=True`.
    """
    import numpy as np

    temp = float(temperature_k)
    press = float(pressure_pa)
    if not math.isfinite(temp) or temp <= 0.0:
        raise ValueError(f"temperature_k must be finite and > 0, got {temperature_k!r}")
    if not math.isfinite(press) or press <= 0.0:
        raise ValueError(f"pressure_pa must be finite and > 0, got {pressure_pa!r}")

    masses_amu = get_monoisotopic_masses_amu(mol)
    coords_ang = np.asarray(mol.atom_coords(unit="Angstrom"), dtype=np.float64)
    total_mass_amu = float(np.sum(masses_amu))
    com = np.sum(coords_ang * masses_amu[:, None], axis=0) / total_mass_amu
    rel = coords_ang - com[None, :]
    inertia_amu_a2 = np.zeros((3, 3), dtype=np.float64)
    for m_i, r_i in zip(masses_amu, rel):
        inertia_amu_a2 += m_i * (float(np.dot(r_i, r_i)) * np.eye(3) - np.outer(r_i, r_i))
    eigvals_amu_a2 = np.sort(np.linalg.eigvalsh(inertia_amu_a2))
    eigvals_si = eigvals_amu_a2 * ATOMIC_MASS_KG * 1.0e-20  # kg * m^2

    # Electronic contribution
    mult = int(getattr(mol, "spin", 0)) + 1
    s_elec = KB_HARTREE_PER_K * math.log(max(1, mult))

    # Translational contribution (Sackur-Tetrode ideal gas at T, P)
    mass_si = total_mass_amu * ATOMIC_MASS_KG
    q_trans = (
        ((2.0 * math.pi * mass_si * BOLTZMANN_SI * temp) / (PLANCK_SI ** 2)) ** 1.5
        * (BOLTZMANN_SI * temp / press)
    )
    e_trans = 1.5 * KB_HARTREE_PER_K * temp
    h_trans = 2.5 * KB_HARTREE_PER_K * temp
    s_trans = KB_HARTREE_PER_K * (2.5 + math.log(max(q_trans, 1e-300)))

    # Rotational contribution
    if symmetry_number is None:
        try:
            from pyscf.hessian import thermo as pyscf_thermo

            sigma = int(pyscf_thermo.rotational_symmetry_number(mol))
        except Exception:
            sigma = 1
    else:
        sigma = max(1, int(symmetry_number))

    if float(eigvals_amu_a2[2]) < 1e-9:
        rotor_type = "atom"
        e_rot = 0.0
        s_rot = 0.0
    elif float(eigvals_amu_a2[0]) < 1e-6:
        rotor_type = "linear"
        i_lin_si = float(eigvals_si[1])
        theta_rot = (PLANCK_SI ** 2) / (8.0 * (math.pi ** 2) * i_lin_si * BOLTZMANN_SI)
        q_rot = temp / (sigma * theta_rot)
        e_rot = KB_HARTREE_PER_K * temp
        s_rot = KB_HARTREE_PER_K * (1.0 + math.log(max(q_rot, 1e-300)))
    else:
        rotor_type = "nonlinear"
        thetas = [
            (PLANCK_SI ** 2) / (8.0 * (math.pi ** 2) * float(i_si) * BOLTZMANN_SI)
            for i_si in eigvals_si
        ]
        q_rot = math.sqrt(math.pi * (temp ** 3) / (thetas[0] * thetas[1] * thetas[2])) / float(sigma)
        e_rot = 1.5 * KB_HARTREE_PER_K * temp
        s_rot = KB_HARTREE_PER_K * (1.5 + math.log(max(q_rot, 1e-300)))
    h_rot = e_rot

    # Vibrational contribution (positive real modes only) + Grimme (2012) qRRHO entropy damping
    pos_freqs = [float(f) for f in freqs_cm1 if math.isfinite(float(f)) and float(f) > 0.0]
    cm1_to_eh = 1.0 / HARTREE_TO_CM1
    zpe_eh = 0.5 * sum(pos_freqs) * cm1_to_eh
    e_vib_therm = 0.0
    s_vib_rrho = 0.0
    s_vib_qrrho = 0.0
    omega0 = float(qrrho_cutoff_cm1)
    alpha = float(qrrho_alpha)

    for nu in pos_freqs:
        freq_hz = nu * SPEED_OF_LIGHT_CM_S
        x = (PLANCK_SI * freq_hz) / (BOLTZMANN_SI * temp)
        if x < 700.0:
            ex = math.exp(x)
            emx = math.exp(-x)
            e_vib_therm += KB_HARTREE_PER_K * temp * (x / (ex - 1.0))
            s_rrho_i = KB_HARTREE_PER_K * (x / (ex - 1.0) - math.log(1.0 - emx))
        else:
            s_rrho_i = 0.0
        # Grimme (2012) free-rotor entropy S_R(omega)
        mu_i = PLANCK_SI / (8.0 * (math.pi ** 2) * freq_hz)
        mu_prime = (mu_i * b_av_si) / (mu_i + b_av_si)
        s_rot_i = KB_HARTREE_PER_K * (
            0.5 + 0.5 * math.log((8.0 * (math.pi ** 3) * mu_prime * BOLTZMANN_SI * temp) / (PLANCK_SI ** 2))
        )
        weight_i = 1.0 / (1.0 + (omega0 / nu) ** alpha)
        s_vib_rrho += s_rrho_i
        s_vib_qrrho += weight_i * s_rrho_i + (1.0 - weight_i) * s_rot_i

    h_vib = zpe_eh + e_vib_therm
    e_elec = float(energy_hartree)
    e0_eh = e_elec + zpe_eh
    h_corr_eh = h_trans + h_rot + h_vib
    h_tot_eh = e_elec + h_corr_eh

    s_tot_rrho = s_elec + s_trans + s_rot + s_vib_rrho
    s_tot_qrrho = s_elec + s_trans + s_rot + s_vib_qrrho
    g_corr_rrho = h_corr_eh - temp * s_tot_rrho
    g_corr_qrrho = h_corr_eh - temp * s_tot_qrrho
    g_rrho_eh = e_elec + g_corr_rrho
    g_qrrho_eh = e_elec + g_corr_qrrho

    return {
        "mass_convention": "monoisotopic_principal_isotope",
        "temperature_k": temp,
        "pressure_pa": press,
        "rotor_type": rotor_type,
        "symmetry_number": sigma,
        "qrrho_cutoff_cm1": omega0,
        "qrrho_alpha": alpha,
        "n_positive_modes": len(pos_freqs),
        "zpe_hartree": zpe_eh,
        "e0_hartree": e0_eh,
        "h_corr_298_hartree": h_corr_eh,
        "h_298_hartree": h_tot_eh,
        "s_rrho_eh_per_k": s_tot_rrho,
        "s_qrrho_eh_per_k": s_tot_qrrho,
        "g_corr_rrho_298_hartree": g_corr_rrho,
        "g_corr_298_hartree": g_corr_qrrho,
        "g_rrho_298_hartree": g_rrho_eh,
        "g_qrrho_298_hartree": g_qrrho_eh,
        "g_298_hartree": g_qrrho_eh,
        "delta_g_298_hartree": g_qrrho_eh,
    }


def displace_along_mode(
    coords_ang: Any,
    mode_vec: Any,
    *,
    max_step_ang: float = 0.10,
    sign: float = 1.0,
) -> Any:
    """Displace Cartesian coordinates (Angstrom) along a normal-mode eigenvector.

    Scales `mode_vec` so the largest per-atom displacement norm equals `max_step_ang`.
    """
    import numpy as np

    coords = np.asarray(coords_ang, dtype=float)
    vec = np.asarray(mode_vec, dtype=float).real
    if vec.ndim == 1 and vec.size == coords.size:
        vec = vec.reshape(coords.shape)
    if vec.shape != coords.shape:
        raise ValueError(f"Mode vector shape {vec.shape} does not match coordinates {coords.shape}")
    atom_norms = np.linalg.norm(vec, axis=1)
    max_norm = float(np.max(atom_norms)) if atom_norms.size else 0.0
    if not math.isfinite(max_norm) or max_norm < 1e-12:
        raise ValueError("Cannot displace along a zero or non-finite normal-mode eigenvector")
    return coords + (float(sign) * float(max_step_ang) / max_norm) * vec


def _harmonic_frequencies_and_imag_mode(
    optimized: Any,
    final_mf: Any,
    *,
    imag_threshold_cm1: float = 10.0,
) -> tuple[int, list[float], Any | None]:
    """Run PySCF harmonic analysis with monoisotopic masses and ASR-validated Hessian."""
    import numpy as np
    from pyscf.hessian import thermo

    hess, _ = compute_validated_pyscf_hessian(final_mf)
    masses_mono = get_monoisotopic_masses_amu(optimized)
    h_info = thermo.harmonic_analysis(optimized, hess, mass=masses_mono)
    raw_freqs = h_info["freq_wavenumber"]
    raw_modes = h_info.get("norm_mode")
    parsed_freqs: list[float] = []
    imag_count = 0
    most_neg_idx: int | None = None
    most_neg_val = 0.0
    for idx, val in enumerate(raw_freqs):
        if isinstance(val, complex):
            if abs(val.imag) > imag_threshold_cm1:
                imag_count += 1
                neg_f = -abs(val.imag)
                parsed_freqs.append(neg_f)
                if neg_f < most_neg_val:
                    most_neg_val = neg_f
                    most_neg_idx = idx
            else:
                parsed_freqs.append(float(val.real))
        else:
            fval = float(val)
            if fval < -imag_threshold_cm1:
                imag_count += 1
                if fval < most_neg_val:
                    most_neg_val = fval
                    most_neg_idx = idx
            parsed_freqs.append(fval)
    most_neg_vec = None
    if most_neg_idx is not None and raw_modes is not None and len(raw_modes) > most_neg_idx:
        most_neg_vec = np.asarray(raw_modes[most_neg_idx], dtype=float).real
    return imag_count, parsed_freqs, most_neg_vec


def refine_with_pyscf(
    frame: dict[str, Any],
    destination: Path,
    *,
    charge: int = 0,
    multiplicity: int = 1,
    method: str = DEFAULT_STUDENT_METHOD,
    basis: str = "def2-SVP",
    solvation: str = "gas",
    solvent_name: str | None = None,
    pcm_variant: str = DEFAULT_PCM_VARIANT,
    grid_level: int = 4,
    nlcgrid_level: int = 2,
    run_frequencies: bool = False,
    cores: int = 1,
    max_saddle_escape_attempts: int = 2,
    saddle_escape_step_ang: float = 0.10,
) -> dict[str, Any]:
    """Optimize geometry with CPU PySCF + geomeTRIC, compute monoisotopic frequencies/qRRHO G(298 K), and escape saddle points."""
    import numpy as np
    from pyscf import gto, lib
    from pyscf.geomopt import geometric_solver

    method_spec, basis_label = normalize_method_and_basis(method, basis)
    if solvation not in V2_ALLOWED_SOLVATIONS:
        raise ValueError(f"Unsupported solvation {solvation!r}")
    pcm_variant_canon = normalize_pcm_variant(pcm_variant) if solvation == "pcm" else None
    final_grid_level = max(5, int(grid_level)) if run_frequencies else int(grid_level)

    lib.num_threads(max(1, int(cores)))
    spin = multiplicity - 1
    symbols = list(frame["symbols"])

    def _opt_and_sp(coord_rows: Any, log_name: str) -> tuple[Any, Any, float, Any, Any]:
        mol_in = gto.M(
            atom=list(zip(symbols, np.asarray(coord_rows, dtype=float).tolist())),
            unit="Angstrom",
            basis=basis_label,
            spin=spin,
            charge=charge,
            verbose=4,
            output=str(destination / log_name),
        )
        mf_in = _build_pyscf_mf(
            mol_in,
            method_spec,
            solvation=solvation,
            solvent_name=solvent_name,
            grid_level=int(grid_level),
            nlcgrid_level=int(nlcgrid_level),
            pcm_variant=pcm_variant,
        )
        conv, opt_mol = geometric_solver.kernel(mf_in, maxsteps=80, assert_convergence=True)
        if not conv:
            raise RuntimeError("geomeTRIC geometry optimization did not converge")
        mf_fin = _build_pyscf_mf(
            opt_mol,
            method_spec,
            solvation=solvation,
            solvent_name=solvent_name,
            grid_level=final_grid_level,
            nlcgrid_level=int(nlcgrid_level),
            pcm_variant=pcm_variant,
        )
        e_fin = float(mf_fin.kernel())
        if not mf_fin.converged or not math.isfinite(e_fin):
            raise RuntimeError(f"Final PySCF {method_spec['label']}/{basis_label} SCF did not converge")
        grad_fin = mf_fin.nuc_grad_method().kernel()
        c_fin = opt_mol.atom_coords(unit="Angstrom")
        if grad_fin.shape != c_fin.shape or not np.isfinite(grad_fin).all() or not np.isfinite(c_fin).all():
            raise ValueError("Invalid final PySCF gradient or geometry")
        return opt_mol, mf_fin, e_fin, grad_fin, c_fin

    optimized, final_mf, energy, gradient, coords = _opt_and_sp(frame["coords"], "pyscf.log")

    n_imaginary_modes: int | None = None
    freq_cm1: list[float] | None = None
    thermo_298: dict[str, Any] | None = None
    saddle_escape_attempted = False
    saddle_escape_attempts = 0
    saddle_escape_succeeded = False
    initial_saddle_energy: float | None = None
    initial_saddle_n_imag: int | None = None

    if run_frequencies:
        n_imaginary_modes, freq_cm1, imag_vec = _harmonic_frequencies_and_imag_mode(optimized, final_mf)
        if n_imaginary_modes > 0 and imag_vec is not None and max_saddle_escape_attempts > 0:
            saddle_escape_attempted = True
            initial_saddle_energy = energy
            initial_saddle_n_imag = n_imaginary_modes
            for attempt_idx in range(1, int(max_saddle_escape_attempts) + 1):
                if n_imaginary_modes == 0 or imag_vec is None:
                    break
                step_ang = float(saddle_escape_step_ang) * (1.0 if attempt_idx == 1 else 1.5)
                base_coords = coords
                base_vec = imag_vec
                improved = False
                for sign, sign_tag in ((1.0, "plus"), (-1.0, "minus")):
                    saddle_escape_attempts += 1
                    displaced = displace_along_mode(base_coords, base_vec, max_step_ang=step_ang, sign=sign)
                    cand_opt, cand_mf, cand_e, cand_grad, cand_coords = _opt_and_sp(
                        displaced, f"pyscf_saddle_escape_{attempt_idx}_{sign_tag}.log"
                    )
                    cand_n_imag, cand_freqs, cand_vec = _harmonic_frequencies_and_imag_mode(cand_opt, cand_mf)
                    if cand_n_imag == 0 or (
                        cand_n_imag < n_imaginary_modes or (cand_n_imag == n_imaginary_modes and cand_e < energy - 1e-6)
                    ):
                        optimized, final_mf, energy, gradient, coords = (
                            cand_opt,
                            cand_mf,
                            cand_e,
                            cand_grad,
                            cand_coords,
                        )
                        n_imaginary_modes, freq_cm1, imag_vec = cand_n_imag, cand_freqs, cand_vec
                        improved = True
                    if n_imaginary_modes == 0:
                        saddle_escape_succeeded = True
                        break
                if n_imaginary_modes == 0 or not improved:
                    break
        thermo_298 = compute_rrho_qrrho_thermochemistry(
            optimized,
            energy,
            freq_cm1 or [],
            temperature_k=298.15,
        )

    method_label = method_spec["label"]
    if method_label == "RHF" and spin != 0:
        method_label = "UHF"
    lines = [
        str(len(symbols)),
        f"{energy:.14f} {method_label}/{basis_label} ({solvation}) hartree; coordinates in angstrom",
    ]
    lines.extend(f"{s} {x:.12f} {y:.12f} {z:.12f}" for s, (x, y, z) in zip(symbols, coords))
    (destination / "refined.xyz").write_text("\n".join(lines) + "\n", encoding="utf-8")

    rot_dip = compute_rotational_and_dipole_properties(optimized, final_mf)

    summary: dict[str, Any] = {
        "energy_hartree": energy,
        "gradient_hartree_per_bohr": gradient.tolist(),
        "optimizer_converged": True,
        "scf_converged": True,
        "method": method_label,
        "basis": basis_label,
        "grid_level": final_grid_level if method_spec["kind"] == "dft" else None,
        "nlcgrid_level": int(nlcgrid_level) if method_spec.get("nlc") else None,
        "charge": int(charge),
        "multiplicity": int(multiplicity),
        "solvation": solvation,
        "pcm_variant": pcm_variant_canon,
        "solvent_name": solvent_name if solvation != "gas" else None,
        "hessian_calculated": bool(run_frequencies),
        "n_imaginary_modes": n_imaginary_modes,
        "saddle_escape_attempted": saddle_escape_attempted,
        "saddle_escape_attempts": saddle_escape_attempts,
        "saddle_escape_succeeded": saddle_escape_succeeded,
        "initial_saddle_energy_hartree": initial_saddle_energy,
        "initial_saddle_n_imaginary_modes": initial_saddle_n_imag,
        **rot_dip,
    }
    if freq_cm1 is not None:
        summary["frequencies_cm1"] = freq_cm1
    if thermo_298 is not None:
        summary["zpe_hartree"] = thermo_298["zpe_hartree"]
        summary["e0_hartree"] = thermo_298["e0_hartree"]
        summary["h_298_hartree"] = thermo_298["h_298_hartree"]
        summary["g_corr_298_hartree"] = thermo_298["g_corr_298_hartree"]
        summary["g_rrho_298_hartree"] = thermo_298["g_rrho_298_hartree"]
        summary["g_qrrho_298_hartree"] = thermo_298["g_qrrho_298_hartree"]
        summary["g_298_hartree"] = thermo_298["g_298_hartree"]
        summary["delta_g_298_hartree"] = thermo_298["delta_g_298_hartree"]
        summary["thermochemistry_298K"] = thermo_298
    save_json(destination / "pyscf.json", summary)
    return summary


def _format_xyz_text(symbols: Sequence[str], coords_ang: Any, comment: str) -> str:
    import numpy as np

    arr = np.asarray(coords_ang, dtype=np.float64)
    lines = [str(len(symbols)), comment]
    for sym, (x, y, z) in zip(symbols, arr):
        lines.append(f"{sym} {x:.12f} {y:.12f} {z:.12f}")
    return "\n".join(lines) + "\n"


def compute_monoisotopic_rotational_constants_mhz(
    symbols: Sequence[str],
    coords_ang: Any,
    *,
    masses_amu: Sequence[float] | None = None,
) -> tuple[float | None, float | None, float | None]:
    """Compute equilibrium rotational constants (A_e, B_e, C_e) in MHz using principal monoisotopic masses."""
    import numpy as np

    coords = np.asarray(coords_ang, dtype=np.float64)
    if coords.shape != (len(symbols), 3):
        raise ValueError(f"Expected coords shape {(len(symbols), 3)}, got {coords.shape}")
    masses = (
        np.asarray(masses_amu, dtype=np.float64)
        if masses_amu is not None
        else resolve_monoisotopic_masses_for_symbols(symbols)
    )
    total_mass = float(np.sum(masses))
    if not math.isfinite(total_mass) or total_mass <= 0.0:
        raise ValueError("Total molecular mass must be finite and positive")
    com = np.sum(coords * masses[:, None], axis=0) / total_mass
    rel = coords - com[None, :]
    inertia = np.zeros((3, 3), dtype=np.float64)
    for m_i, r_i in zip(masses, rel):
        inertia += m_i * (float(np.dot(r_i, r_i)) * np.eye(3) - np.outer(r_i, r_i))
    eigvals = np.sort(np.linalg.eigvalsh(inertia))
    rot = tuple(
        float(CONV_AMU_A2_TO_MHZ / val) if float(val) > 1e-9 else None
        for val in eigvals
    )
    return rot  # type: ignore[return-value]


def compute_kabsch_rmsd_angstrom(
    coords_a: Any,
    coords_b: Any,
    *,
    allow_reflection: bool = False,
) -> float:
    """Compute exact optimal Kabsch-aligned heavy+H all-atom RMSD (Angstrom)."""
    import numpy as np

    a = np.asarray(coords_a, dtype=np.float64)
    b = np.asarray(coords_b, dtype=np.float64)
    if a.shape != b.shape or a.ndim != 2 or a.shape[1] != 3:
        raise ValueError(f"Mismatched coordinate shapes for Kabsch RMSD: {a.shape} vs {b.shape}")
    if a.shape[0] == 0:
        return 0.0
    a_c = a - np.mean(a, axis=0, keepdims=True)
    b_c = b - np.mean(b, axis=0, keepdims=True)
    cov = a_c.T @ b_c
    u, _, vt = np.linalg.svd(cov)
    d = np.linalg.det(vt.T @ u.T)
    diag = np.array([1.0, 1.0, -1.0 if (not allow_reflection and d < 0.0) else 1.0], dtype=np.float64)
    rot = vt.T @ np.diag(diag) @ u.T
    aligned = a_c @ rot.T
    diff = aligned - b_c
    return float(math.sqrt(float(np.mean(np.sum(diff * diff, axis=1)))))


def _max_relative_rot_const_diff(
    abc_a: Sequence[float | None],
    abc_b: Sequence[float | None],
) -> float:
    rel_diffs: list[float] = []
    for va, vb in zip(abc_a, abc_b):
        if va is None and vb is None:
            continue
        if va is None or vb is None:
            return float("inf")
        denom = max(abs(float(va)), abs(float(vb)), 1e-9)
        rel_diffs.append(abs(float(va) - float(vb)) / denom)
    return max(rel_diffs) if rel_diffs else 0.0


def deduplicate_conformers_stage_b(
    candidates: Sequence[Mapping[str, Any]],
    *,
    energy_tol_kcal: float = STAGE_B_ENERGY_TOL_KCAL,
    rot_rel_tol: float = STAGE_B_ROT_REL_TOL,
    rmsd_tol_ang: float = STAGE_B_RMSD_TOL_ANG,
    masses_amu: Sequence[float] | None = None,
) -> dict[str, Any]:
    """Merge multi-seed conformers using strict Stage-B ANDed deduplication.

    Two conformers are merged into the same unique basin IF AND ONLY IF all three
    criteria hold simultaneously:
      1. |dE| <= energy_tol_kcal (default 0.05 kcal/mol)
      2. max_alpha |dB_alpha| / B_alpha <= rot_rel_tol (default 0.001 = 0.1%)
      3. Kabsch RMSD <= rmsd_tol_ang (default 0.125 A)

    Tracks per-cluster observation counts and distinct seed_ids for Chao-Jost coverage.
    """
    if not candidates:
        raise ValueError("Cannot deduplicate an empty conformer candidate list.")

    enriched: list[dict[str, Any]] = []
    ref_symbols: list[str] | None = None
    resolved_masses = None
    for idx, raw in enumerate(candidates):
        rec = dict(raw)
        syms = list(rec["symbols"])
        if ref_symbols is None:
            ref_symbols = syms
            resolved_masses = (
                list(masses_amu)
                if masses_amu is not None
                else resolve_monoisotopic_masses_for_symbols(syms).tolist()
            )
        elif syms != ref_symbols:
            raise ValueError(f"Conformer candidate {idx} atom sequence {syms} differs from reference {ref_symbols}")
        energy_eh = rec.get("energy_hartree", rec.get("crest_energy_hartree"))
        if energy_eh is None or not math.isfinite(float(energy_eh)):
            raise ValueError(f"Conformer candidate {idx} missing finite energy_hartree")
        rec["energy_hartree"] = float(energy_eh)
        abc = rec.get("rotational_constants_abc_mhz")
        if abc is None:
            abc = list(
                compute_monoisotopic_rotational_constants_mhz(
                    syms,
                    rec["coords"],
                    masses_amu=resolved_masses,
                )
            )
        rec["rotational_constants_abc_mhz"] = [None if v is None else float(v) for v in abc]
        rec.setdefault("seed_id", 0)
        enriched.append(rec)

    # Sort ascending by energy so lowest-energy representative anchors each unique cluster
    enriched.sort(key=lambda item: float(item["energy_hartree"]))

    clusters: list[dict[str, Any]] = []
    for cand in enriched:
        matched_cluster: dict[str, Any] | None = None
        for cl in clusters:
            rep = cl["representative"]
            de_kcal = abs(float(cand["energy_hartree"]) - float(rep["energy_hartree"])) * HARTREE_TO_KCAL_MOL
            if de_kcal > float(energy_tol_kcal):
                continue
            rel_db = _max_relative_rot_const_diff(
                cand["rotational_constants_abc_mhz"],
                rep["rotational_constants_abc_mhz"],
            )
            if rel_db > float(rot_rel_tol):
                continue
            rmsd = compute_kabsch_rmsd_angstrom(cand["coords"], rep["coords"], allow_reflection=False)
            if rmsd <= float(rmsd_tol_ang):
                matched_cluster = cl
                break

        if matched_cluster is not None:
            matched_cluster["observation_count"] += 1
            matched_cluster["seed_ids"].add(int(cand["seed_id"]))
        else:
            clusters.append(
                {
                    "representative": cand,
                    "observation_count": 1,
                    "seed_ids": {int(cand["seed_id"])},
                }
            )

    unique_frames: list[dict[str, Any]] = []
    cluster_summaries: list[dict[str, Any]] = []
    seed_incidence_counts: list[int] = []
    for cl_idx, cl in enumerate(clusters, start=1):
        rep = dict(cl["representative"])
        seeds_sorted = sorted(cl["seed_ids"])
        rep["cluster_id"] = cl_idx
        rep["observation_count"] = int(cl["observation_count"])
        rep["seed_incidence_count"] = len(seeds_sorted)
        rep["seed_ids"] = seeds_sorted
        unique_frames.append(rep)
        seed_incidence_counts.append(len(seeds_sorted))
        cluster_summaries.append(
            {
                "cluster_id": cl_idx,
                "energy_hartree": float(rep["energy_hartree"]),
                "rotational_constants_abc_mhz": rep["rotational_constants_abc_mhz"],
                "observation_count": int(cl["observation_count"]),
                "seed_incidence_count": len(seeds_sorted),
                "seed_ids": seeds_sorted,
            }
        )

    return {
        "input_count": len(candidates),
        "unique_count": len(unique_frames),
        "duplicates_removed": len(candidates) - len(unique_frames),
        "thresholds": {
            "energy_tol_kcal_mol": float(energy_tol_kcal),
            "rot_const_rel_tol": float(rot_rel_tol),
            "rmsd_tol_angstrom": float(rmsd_tol_ang),
            "logic": "AND",
        },
        "unique_frames": unique_frames,
        "clusters": cluster_summaries,
        "seed_incidence_counts": seed_incidence_counts,
    }


def compute_chao_jost_coverage(
    incidence_counts: Sequence[int],
    *,
    n_seeds: int,
    threshold: float = CHAO_JOST_CONVERGENCE_THRESHOLD,
) -> dict[str, Any]:
    """Compute honest Chao-Jost / Good-Turing sample-coverage heuristic over multi-seed conformer clusters.

    Explicitly labeled as a sampling coverage heuristic (`is_completeness_proof: False`),
    NEVER a mathematical proof of global potential energy surface completeness.
    """
    t_seeds = int(n_seeds)
    if t_seeds < 1:
        raise ValueError(f"n_seeds must be >= 1, got {n_seeds!r}")
    counts = [int(c) for c in incidence_counts if int(c) > 0]
    s_obs = len(counts)
    u_total = sum(counts)
    q1 = sum(1 for c in counts if c == 1)
    q2 = sum(1 for c in counts if c == 2)

    if u_total == 0 or t_seeds < 2:
        gt_cov = 0.0
        cj_cov = 0.0
        status = "BUDGET_CAPPED"
        note = (
            "Single-seed run (K=1): cross-seed rediscovery coverage cannot be estimated; "
            "run >= 2 independent CREST seeds for Chao-Jost coverage."
            if t_seeds < 2
            else "No observed conformers."
        )
    else:
        gt_cov = max(0.0, min(1.0, 1.0 - (q1 / float(u_total))))
        if q1 == 0:
            cj_cov = 1.0
        elif q2 > 0:
            # Chao & Jost (2012) incidence-based sample coverage estimator
            adj = ((t_seeds - 1.0) * q1) / ((t_seeds - 1.0) * q1 + 2.0 * q2)
            cj_cov = 1.0 - (q1 / float(u_total)) * adj
        else:
            # Bias-corrected Chao fallback when Q2 == 0 and Q1 > 0
            if q1 == 1:
                cj_cov = gt_cov
            else:
                adj = ((t_seeds - 1.0) * (q1 - 1.0)) / ((t_seeds - 1.0) * (q1 - 1.0) + 2.0)
                cj_cov = 1.0 - (q1 / float(u_total)) * adj
        cj_cov = max(0.0, min(1.0, float(cj_cov)))
        status = "CONVERGED_95" if cj_cov >= float(threshold) else "BUDGET_CAPPED"
        note = (
            f"Multi-seed sampling heuristic reached >= {float(threshold) * 100.0:.1f}% estimated incidence coverage."
            if status == "CONVERGED_95"
            else f"Multi-seed sampling heuristic below {float(threshold) * 100.0:.1f}% threshold within K={t_seeds} seed budget."
        )

    return {
        "estimator": "chao_jost_good_turing_sampling_heuristic",
        "is_completeness_proof": False,
        "scientific_disclaimer": (
            "Chao-Jost / Good-Turing sample coverage is a statistical sampling heuristic over "
            "observed multi-seed CREST basins; it is NOT a proof of global conformational completeness."
        ),
        "n_seeds": t_seeds,
        "unique_conformers": s_obs,
        "total_incidences": u_total,
        "singletons_q1": q1,
        "doubletons_q2": q2,
        "good_turing_coverage": float(gt_cov),
        "coverage_estimate": float(cj_cov),
        "threshold": float(threshold),
        "status": status,
        "note": note,
    }


def generate_seeded_start_geometries(
    symbols: Sequence[str],
    coords_ang: Any,
    *,
    n_seeds: int = DEFAULT_CREST_SEEDS,
    base_seed: int = 20261202,
    charge: int = 0,
    perturbation_sigma_ang: float = 0.08,
) -> list[dict[str, Any]]:
    """Generate K distinct starting geometries for parallel multi-seed CREST 3.0.2 runs.

    Seed 0 preserves the canonical starting geometry verbatim. Seeds 1..K-1 attempt
    distinct RDKit ETKDGv3 random-seed 3D embeddings (preserving exact atom ordering)
    and fall back deterministically to bounded seeded Cartesian perturbations when
    RDKit is unavailable or cannot embed a complex/radical/ion without altering order.
    """
    import numpy as np

    k_seeds = validate_crest_seeds(n_seeds)
    base_coords = np.asarray(coords_ang, dtype=np.float64)
    syms = list(symbols)
    n_atoms = len(syms)
    if base_coords.shape != (n_atoms, 3):
        raise ValueError(f"Expected coords shape {(n_atoms, 3)}, got {base_coords.shape}")

    starts: list[dict[str, Any]] = [
        {
            "seed_id": 0,
            "random_seed": int(base_seed),
            "seed_method": "canonical_input",
            "coords": base_coords.tolist(),
        }
    ]
    if k_seeds == 1:
        return starts

    rdkit_template = None
    try:
        from rdkit import Chem
        from rdkit.Chem import AllChem, rdDetermineBonds

        xyz_block = _format_xyz_text(syms, base_coords, "rdkit_seed_template")
        mol = Chem.MolFromXYZBlock(xyz_block)
        if mol is not None and mol.GetNumAtoms() == n_atoms:
            try:
                rdDetermineBonds.DetermineBonds(mol, charge=int(charge))
            except Exception:
                rdDetermineBonds.DetermineConnectivity(mol)
            if mol.GetNumBonds() > 0:
                rdkit_template = (Chem, AllChem, mol)
    except Exception:
        rdkit_template = None

    for k in range(1, k_seeds):
        seed_val = int(base_seed) + 1009 * k
        embedded_coords = None
        seed_method = "seeded_cartesian_perturbation"

        if rdkit_template is not None:
            Chem, AllChem, tmpl = rdkit_template
            try:
                cand_mol = Chem.Mol(tmpl)
                cand_mol.RemoveAllConformers()
                params = AllChem.ETKDGv3()
                params.randomSeed = seed_val
                params.useRandomCoords = True
                status = AllChem.EmbedMolecule(cand_mol, params)
                if status == 0 and cand_mol.GetNumConformers() == 1:
                    conf = cand_mol.GetConformer()
                    arr = np.asarray(
                        [[conf.GetAtomPosition(i).x, conf.GetAtomPosition(i).y, conf.GetAtomPosition(i).z] for i in range(n_atoms)],
                        dtype=np.float64,
                    )
                    if arr.shape == (n_atoms, 3) and np.isfinite(arr).all():
                        # Verify atom order matches verbatim
                        if [a.GetSymbol() for a in cand_mol.GetAtoms()] == syms:
                            embedded_coords = arr
                            seed_method = "rdkit_etkdgv3"
            except Exception:
                embedded_coords = None

        if embedded_coords is None:
            rng = np.random.default_rng(seed_val)
            delta = rng.normal(loc=0.0, scale=float(perturbation_sigma_ang), size=(n_atoms, 3))
            # Remove net translation & cap per-atom shift at 0.15 A to preserve covalent bonding
            delta -= np.mean(delta, axis=0, keepdims=True)
            norms = np.linalg.norm(delta, axis=1)
            max_shift = float(np.max(norms)) if norms.size else 0.0
            if max_shift > 0.15:
                delta *= 0.15 / max_shift
            embedded_coords = base_coords + delta

        starts.append(
            {
                "seed_id": k,
                "random_seed": seed_val,
                "seed_method": seed_method,
                "coords": embedded_coords.tolist(),
            }
        )

    return starts


def run_multiseed_crest(
    crest_exe: str | Path,
    xtb_exe: str | Path,
    original_frame: Mapping[str, Any],
    native_root: Path,
    env: dict[str, str],
    *,
    charge: int = 0,
    multiplicity: int = 1,
    cores: int = 4,
    n_seeds: int = DEFAULT_CREST_SEEDS,
    nci: bool = False,
    quick: bool = False,
    base_seed: int = 20261202,
    timeout: int = 900,
) -> dict[str, Any]:
    """Run K parallel randomized-seed CREST 3.0.2 shards, merge with Stage-B ANDed dedup, and compute Chao-Jost coverage."""
    sys.path.insert(0, str(ROOT / "scripts"))
    from verify_free_engines import execute

    k_seeds = validate_crest_seeds(n_seeds)
    symbols = list(original_frame["symbols"])
    starts = generate_seeded_start_geometries(
        symbols,
        original_frame["coords"],
        n_seeds=k_seeds,
        base_seed=base_seed,
        charge=charge,
    )

    max_workers = min(k_seeds, max(1, int(cores)))
    threads_per_shard = max(1, int(cores) // max_workers)
    shard_env = dict(env)
    shard_env["OMP_NUM_THREADS"] = str(threads_per_shard)
    shard_env["OPENBLAS_NUM_THREADS"] = str(threads_per_shard)
    shard_env["MKL_NUM_THREADS"] = str(threads_per_shard)

    argv_template = build_crest_argv(
        crest_exe,
        xtb_exe,
        charge=charge,
        multiplicity=multiplicity,
        cores=threads_per_shard,
        nci=nci,
        quick=quick,
    )

    def _run_one_seed(start_spec: dict[str, Any]) -> dict[str, Any]:
        sid = int(start_spec["seed_id"])
        sdir = native_root / f"seed_{sid:02d}"
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / "input.xyz").write_text(
            _format_xyz_text(
                symbols,
                start_spec["coords"],
                f"CREST seed={sid} random_seed={start_spec['random_seed']} method={start_spec['seed_method']}",
            ),
            encoding="utf-8",
        )
        log = execute(argv_template, sdir, "crest.log", shard_env, timeout=timeout)
        if "CREST terminated normally" not in log or str(xtb_exe) not in log or "Use of GFN2-xTB requested" not in log:
            raise RuntimeError(f"CREST seed {sid} did not confirm external GFN2-xTB and normal termination")
        ens = frames(
            (sdir / "crest_conformers.xyz").read_text(encoding="utf-8"),
            energy=True,
            charge=charge,
            multiplicity=multiplicity,
        )
        for frame in ens:
            if frame["symbols"] != symbols:
                raise ValueError(f"CREST seed {sid} changed the atom sequence")
            frame["seed_id"] = sid
        return {
            "seed_id": sid,
            "random_seed": int(start_spec["random_seed"]),
            "seed_method": start_spec["seed_method"],
            "n_conformers": len(ens),
            "frames": ens,
            "log_text": log,
            "shard_dir": str(sdir),
        }

    if max_workers == 1:
        shard_results = [_run_one_seed(spec) for spec in starts]
    else:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            shard_results = list(pool.map(_run_one_seed, starts))
    shard_results.sort(key=lambda item: int(item["seed_id"]))

    all_candidates: list[dict[str, Any]] = []
    per_seed_meta: list[dict[str, Any]] = []
    combined_logs: list[str] = []
    for sr in shard_results:
        all_candidates.extend(sr["frames"])
        per_seed_meta.append(
            {
                "seed_id": sr["seed_id"],
                "random_seed": sr["random_seed"],
                "seed_method": sr["seed_method"],
                "raw_conformer_count": sr["n_conformers"],
            }
        )
        combined_logs.append(f"=== CREST Seed {sr['seed_id']} ({sr['seed_method']}, seed={sr['random_seed']}) ===\n{sr['log_text']}")

    dedup = deduplicate_conformers_stage_b(all_candidates)
    coverage = compute_chao_jost_coverage(dedup["seed_incidence_counts"], n_seeds=k_seeds)

    unique_frames = dedup["unique_frames"]
    if len(unique_frames) > V2_MAX_FRAMES:
        unique_frames = unique_frames[:V2_MAX_FRAMES]

    merged_xyz = "".join(frame["text"] for frame in unique_frames)
    (native_root / "crest_conformers.xyz").write_text(merged_xyz, encoding="utf-8")
    (native_root / "crest.log").write_text("\n".join(combined_logs), encoding="utf-8")

    summary = {
        "schema": "cochem.crest-multiseed-summary/1",
        "n_seeds": k_seeds,
        "threads_per_shard": threads_per_shard,
        "crest_options": argv_template[1:],
        "seeds": per_seed_meta,
        "stage_b_deduplication": {
            "input_count": dedup["input_count"],
            "unique_count": dedup["unique_count"],
            "retained_count": len(unique_frames),
            "duplicates_removed": dedup["duplicates_removed"],
            "thresholds": dedup["thresholds"],
        },
        "coverage_heuristic": coverage,
        "wave2_gpu_mlff_note": WAVE2_GPU_MLFF_NOTE,
    }
    return {
        "ensemble": unique_frames,
        "summary": summary,
        "argv": argv_template,
    }


def select_winner_conformer(
    per_conf_summaries: Sequence[tuple[int, Path, dict[str, Any]]],
    *,
    require_verified_minimum: bool = False,
) -> tuple[int, Path, dict[str, Any]]:
    """Select the lowest-energy winner in strict 3-tier priority:

    1. Verified true minima (`n_imaginary_modes == 0`) — ranked by G_298 when present
       on all verified minima, else electronic `energy_hartree`
    2. Unverified structures (`n_imaginary_modes is None`)
    3. Verified saddle points (`n_imaginary_modes > 0`)

    When `require_verified_minimum=True` (i.e. `frequencies=True`), fail closed
    if zero verified true minima exist.
    """
    if not per_conf_summaries:
        raise ValueError("Cannot select a winner from an empty conformer list.")
    verified_minima = [
        item for item in per_conf_summaries
        if item[2].get("n_imaginary_modes") is not None and int(item[2]["n_imaginary_modes"]) == 0
    ]
    if verified_minima:
        all_have_g298 = all(
            item[2].get("g_298_hartree") is not None or item[2].get("delta_g_298_hartree") is not None
            for item in verified_minima
        )
        if all_have_g298:
            return min(
                verified_minima,
                key=lambda item: float(item[2].get("g_298_hartree", item[2]["delta_g_298_hartree"])),
            )
        return min(verified_minima, key=lambda item: float(item[2]["energy_hartree"]))
    if require_verified_minimum:
        imag_counts = [item[2].get("n_imaginary_modes") for item in per_conf_summaries]
        raise RuntimeError(
            "Zero verified true minima (n_imaginary_modes == 0) found among DFT-refined conformers "
            f"(observed n_imaginary_modes={imag_counts}); refusing to promote a saddle point or unverified structure."
        )
    unverified = [
        item for item in per_conf_summaries
        if item[2].get("n_imaginary_modes") is None
    ]
    if unverified:
        return min(unverified, key=lambda item: float(item[2]["energy_hartree"]))
    return min(per_conf_summaries, key=lambda item: float(item[2]["energy_hartree"]))


def _resolve_conformer_gibbs_298(rec: Mapping[str, Any]) -> float | None:
    """Resolve G(298.15 K) in Hartree from conformer thermochemistry fields if present."""
    for key in ("g_298_hartree", "g_qrrho_298_hartree", "g_rrho_298_hartree", "delta_g_298_hartree"):
        if rec.get(key) is not None:
            val = float(rec[key])
            if math.isfinite(val):
                return val
    if rec.get("g_corr_298_hartree") is not None and rec.get("dft_energy_hartree") is not None:
        val = float(rec["dft_energy_hartree"]) + float(rec["g_corr_298_hartree"])
        if math.isfinite(val):
            return val
    return None


def _resolve_conformer_e0(rec: Mapping[str, Any]) -> float | None:
    """Resolve E_0 = E_elec + ZPE in Hartree from conformer thermochemistry fields if present."""
    if rec.get("e0_hartree") is not None:
        val = float(rec["e0_hartree"])
        if math.isfinite(val):
            return val
    if rec.get("zpe_hartree") is not None and rec.get("dft_energy_hartree") is not None:
        val = float(rec["dft_energy_hartree"]) + float(rec["zpe_hartree"])
        if math.isfinite(val):
            return val
    return None


def compute_boltzmann_ensemble(
    refined_records: list[dict[str, Any]],
    *,
    temperatures_k: Sequence[float] = (298.15, 2.0),
) -> dict[str, Any]:
    """Compute equilibrium Boltzmann weights excluding verified saddle points (n_imaginary_modes > 0).

    When harmonic thermochemistry (G_298 and E_0 = E_elec + ZPE) is present on all eligible
    conformers:
      - Ambient/elevated temperatures (T > 20 K, e.g., 298.15 K) use G_298 (`delta_g_298_hartree`).
      - Supersonic jet cryogenic temperatures (T <= 20 K, e.g., 2.0 K) use E_0 = E_elec + ZPE (`e0_hartree`).
      - Sets `"boltzmann_energy_basis": "gibbs_298K_and_E0_2K"`.

    Falls back to electronic `dft_energy_hartree` ONLY when frequencies/thermochemistry were not
    computed, setting `"boltzmann_energy_basis": "electronic_only_no_zpe"`.
    """
    hartree_to_kcal = HARTREE_TO_KCAL_MOL
    r_kcal_mol_k = 0.00198720425864083
    if not refined_records:
        raise ValueError("Cannot compute Boltzmann ensemble from empty conformer records.")
    for temp_k in temperatures_k:
        if isinstance(temp_k, bool) or not isinstance(temp_k, (int, float)) or not math.isfinite(float(temp_k)) or float(temp_k) <= 0.0:
            raise ValueError(f"Boltzmann temperature must be finite and > 0 K, got {temp_k!r}")
    records = [dict(rec) for rec in refined_records]
    all_frequencies_checked = bool(records) and all(rec.get("n_imaginary_modes") is not None for rec in records)
    any_verified_minimum = any(
        rec.get("n_imaginary_modes") is not None and int(rec["n_imaginary_modes"]) == 0
        for rec in records
    )
    eligible: list[dict[str, Any]] = []
    excluded_saddles = 0
    verified_minima_count = 0
    unverified_count = 0
    for rec in records:
        n_imag = rec.get("n_imaginary_modes")
        if n_imag is not None and int(n_imag) > 0:
            rec["is_true_minimum"] = False
            rec["excluded_from_boltzmann"] = True
            rec["exclusion_reason"] = f"non_minimum_{int(n_imag)}_imaginary_modes"
            excluded_saddles += 1
        elif n_imag is not None and int(n_imag) == 0:
            rec["is_true_minimum"] = True
            rec["excluded_from_boltzmann"] = False
            rec["exclusion_reason"] = None
            verified_minima_count += 1
            eligible.append(rec)
        else:
            rec["is_true_minimum"] = None
            unverified_count += 1
            if any_verified_minimum:
                rec["excluded_from_boltzmann"] = True
                rec["exclusion_reason"] = "unverified_frequencies_omitted_in_favor_of_verified_minima"
            else:
                rec["excluded_from_boltzmann"] = False
                rec["exclusion_reason"] = None
                eligible.append(rec)

    ref_pool = eligible if eligible else records
    min_dft_eh = min(float(r["dft_energy_hartree"]) for r in ref_pool)
    for rec in records:
        rec["rel_energy_kcal_mol"] = (float(rec["dft_energy_hartree"]) - min_dft_eh) * hartree_to_kcal

    has_thermo_basis = bool(eligible) and all(
        _resolve_conformer_gibbs_298(r) is not None and _resolve_conformer_e0(r) is not None
        for r in eligible
    )
    if has_thermo_basis:
        boltzmann_energy_basis = "gibbs_298K_and_E0_2K"
        min_g298_eh = min(float(_resolve_conformer_gibbs_298(r)) for r in eligible)  # type: ignore[arg-type]
        min_e0_eh = min(float(_resolve_conformer_e0(r)) for r in eligible)  # type: ignore[arg-type]
        for rec in records:
            g298_val = _resolve_conformer_gibbs_298(rec)
            e0_val = _resolve_conformer_e0(rec)
            rec["rel_g_298_kcal_mol"] = (
                (g298_val - min_g298_eh) * hartree_to_kcal if g298_val is not None else None
            )
            rec["rel_e0_kcal_mol"] = (
                (e0_val - min_e0_eh) * hartree_to_kcal if e0_val is not None else None
            )
    else:
        boltzmann_energy_basis = "electronic_only_no_zpe"

    for temp_k in temperatures_k:
        temp_f = float(temp_k)
        temp_key = f"boltzmann_weight_{int(round(temp_f))}K"
        if eligible:
            if has_thermo_basis:
                rel_key = "rel_e0_kcal_mol" if temp_f <= 20.0 else "rel_g_298_kcal_mol"
                rel_vals = [float(r[rel_key]) for r in eligible]
            else:
                rel_vals = [float(r["rel_energy_kcal_mol"]) for r in eligible]
            # Shift by minimum for numerical stability at cryogenic 2.0 K
            shift = min(rel_vals)
            raw_w = [math.exp(-(v - shift) / (r_kcal_mol_k * temp_f)) for v in rel_vals]
            z_sum = sum(raw_w) or 1.0
            for rec, w in zip(eligible, raw_w):
                rec[temp_key] = w / z_sum
            for rec in records:
                if rec["excluded_from_boltzmann"]:
                    rec[temp_key] = 0.0
        else:
            for rec in records:
                rec[temp_key] = 0.0

    if has_thermo_basis:
        records.sort(
            key=lambda r: (
                bool(r["excluded_from_boltzmann"]),
                float(_resolve_conformer_gibbs_298(r) or r["dft_energy_hartree"]),
            )
        )
    else:
        records.sort(key=lambda r: (bool(r["excluded_from_boltzmann"]), float(r["dft_energy_hartree"])))

    return {
        "boltzmann_energy_basis": boltzmann_energy_basis,
        "eligible_count": len(eligible),
        "verified_minima_count": verified_minima_count,
        "unverified_count": unverified_count,
        "excluded_saddle_count": excluded_saddles,
        "minima_only_filtered": all_frequencies_checked,
        "conformers": records,
    }


def calculate(
    filename: str,
    work: Path,
    out: Path,
    *,
    charge: int = 0,
    multiplicity: int = 1,
    mlff: str = "none",
    method: str = DEFAULT_STUDENT_METHOD,
    basis: str = "def2-SVP",
    solvation: str = "gas",
    solvent_name: str | None = None,
    pcm_variant: str = DEFAULT_PCM_VARIANT,
    run_frequencies: bool = False,
    workflow_type: str = "conformer",
    course_id: str = "CHEM312",
    target_continuation: str = "workstation",
    student_id: str | None = None,
    cores: int = 1,
    quick: bool = False,
    crest_seeds: int = DEFAULT_CREST_SEEDS,
    energy_window_kcal: float = 4.0,
    max_refine: int = 5,
) -> tuple[Path, Path, str, dict[str, Any]]:
    """Run XYZ -> Multi-Seed CREST 3.0.2 -> Stage-B Dedup -> CPU PySCF and seal a v2 handoff ZIP."""
    if workflow_type not in V2_ALLOWED_WORKFLOW_TYPES:
        raise ValueError(f"Unsupported workflow_type {workflow_type!r}")
    if course_id not in V2_ALLOWED_COURSE_IDS:
        raise ValueError(f"Unsupported course_id {course_id!r}")
    if target_continuation not in V2_ALLOWED_TARGET_CONTINUATIONS:
        raise ValueError(f"Unsupported target_continuation {target_continuation!r}")
    window_limit, refine_cap = validate_refinement_bounds(energy_window_kcal, max_refine)
    k_seeds = validate_crest_seeds(crest_seeds)
    pcm_variant_canon = normalize_pcm_variant(pcm_variant) if solvation == "pcm" else None

    source = input_file(filename)
    original = read_input(source, charge=charge, multiplicity=multiplicity)
    chosen_mlff = select_mlff_backend(
        original["symbols"],
        charge=charge,
        multiplicity=multiplicity,
        requested=mlff,
    )
    normalize_method_and_basis(method, basis)

    payload = work / "bundle"
    payload.mkdir(parents=True, exist_ok=True)
    conformers_dir = payload / "isomers"
    conformers_dir.mkdir(exist_ok=True)
    shutil.copyfile(source, payload / "input.xyz")

    native = work / "native"
    native.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, native / "input.xyz")

    xtb, crest, env = _resolve_free_engines(payload)

    crest_run = run_multiseed_crest(
        crest,
        xtb,
        original,
        native,
        env,
        charge=charge,
        multiplicity=multiplicity,
        cores=cores,
        n_seeds=k_seeds,
        nci=(workflow_type == "nci_dimer"),
        quick=quick,
    )
    argv = crest_run["argv"]
    ensemble = crest_run["ensemble"]
    crest_multiseed_summary = crest_run["summary"]
    for name in ("crest.log", "crest_conformers.xyz"):
        shutil.copyfile(native / name, payload / name)
    save_json(payload / "crest_multiseed_summary.json", crest_multiseed_summary)

    if len(ensemble) > V2_MAX_FRAMES:
        raise ValueError(f"Ensemble ({len(ensemble)}) exceeds the {V2_MAX_FRAMES}-conformer v2 budget")

    results: list[dict[str, Any]] = []
    if chosen_mlff == "none":
        for index, frame in enumerate(ensemble, start=1):
            if frame["symbols"] != original["symbols"]:
                raise ValueError("CREST changed the atom sequence")
            relative = f"isomers/crest-{index:03}.xyz"
            (payload / relative).write_text(frame["text"], encoding="utf-8")
            results.append(
                {
                    "xyz": relative,
                    "crest_energy_hartree": frame["energy_hartree"],
                    "ranking_energy_hartree": frame["energy_hartree"],
                    "seed_incidence_count": frame.get("seed_incidence_count", 1),
                    "seed_ids": frame.get("seed_ids", [0]),
                    "mlff": None,
                }
            )
        ranking_model = f"CREST-GFN2-xTB ({k_seeds}-seed)"
        ranking_sha = None
    elif chosen_mlff == "mace":
        model_path = _download_verified_mace_model(work)
        evaluate_mace = runpy.run_path(str(ROOT / "src/cochem_base/core_engine/mlff_worker.py"))["evaluate"]
        for index, frame in enumerate(ensemble, start=1):
            if frame["symbols"] != original["symbols"]:
                raise ValueError("CREST changed the atom sequence")
            relative = f"isomers/crest-{index:03}.xyz"
            (payload / relative).write_text(frame["text"], encoding="utf-8")
            calc = evaluate_mace(
                {
                    "elements": frame["symbols"],
                    "coordinates_angstrom": frame["coords"],
                    "cores": max(1, int(cores)),
                    "checkpoint": str(model_path),
                    "checkpoint_sha256": MACE_MODEL_SHA,
                }
            )
            if calc["status"] != "SUCCESS":
                raise RuntimeError(f"MACE evaluation {index}: {calc['status']}")
            results.append(
                {
                    "xyz": relative,
                    "crest_energy_hartree": frame["energy_hartree"],
                    "ranking_energy_hartree": calc["energy_hartree"],
                    "mlff": calc,
                }
            )
        ranking_model = "MACE-OFF24-medium"
        ranking_sha = MACE_MODEL_SHA
    else:
        for index, frame in enumerate(ensemble, start=1):
            if frame["symbols"] != original["symbols"]:
                raise ValueError("CREST changed the atom sequence")
            relative = f"isomers/crest-{index:03}.xyz"
            (payload / relative).write_text(frame["text"], encoding="utf-8")
            calc = _evaluate_aimnet2_frame(
                frame["symbols"],
                frame["coords"],
                charge=charge,
                multiplicity=multiplicity,
            )
            results.append(
                {
                    "xyz": relative,
                    "crest_energy_hartree": frame["energy_hartree"],
                    "ranking_energy_hartree": calc["energy_hartree"],
                    "mlff": calc,
                }
            )
        ranking_model = "AIMNet2"
        ranking_sha = None

    sorted_indices = sorted(range(len(results)), key=lambda i: results[i]["ranking_energy_hartree"])
    min_rank_eh = results[sorted_indices[0]]["ranking_energy_hartree"]
    # window_limit and refine_cap were validated fail-closed at entry.
    selected_indices = [
        idx
        for idx in sorted_indices
        if (results[idx]["ranking_energy_hartree"] - min_rank_eh) * HARTREE_TO_KCAL_MOL <= window_limit + 1e-9
    ][:refine_cap]
    if not selected_indices:
        selected_indices = [sorted_indices[0]]

    def _build_refined_record(idx: int, refined_rel: str, summary: dict[str, Any]) -> dict[str, Any]:
        rec: dict[str, Any] = {
            "conformer_index": idx + 1,
            "source_xyz": results[idx]["xyz"],
            "refined_xyz": refined_rel,
            "crest_energy_hartree": results[idx]["crest_energy_hartree"],
            "mlff_energy_hartree": results[idx]["mlff"]["energy_hartree"] if results[idx]["mlff"] else None,
            "dft_energy_hartree": summary["energy_hartree"],
            "rotational_constants_mhz": summary["rotational_constants_mhz"],
            "mass_convention": summary.get("mass_convention", "monoisotopic_principal_isotope"),
            "dipole_principal_debye": summary["dipole_principal_debye"],
            "n_imaginary_modes": summary["n_imaginary_modes"],
            "saddle_escape_attempted": bool(summary.get("saddle_escape_attempted", False)),
            "saddle_escape_attempts": int(summary.get("saddle_escape_attempts", 0)),
            "saddle_escape_succeeded": bool(summary.get("saddle_escape_succeeded", False)),
        }
        for thermo_key in (
            "zpe_hartree",
            "e0_hartree",
            "h_298_hartree",
            "g_corr_298_hartree",
            "g_rrho_298_hartree",
            "g_qrrho_298_hartree",
            "g_298_hartree",
            "delta_g_298_hartree",
        ):
            if thermo_key in summary:
                rec[thermo_key] = summary[thermo_key]
        return rec

    refined_records: list[dict[str, Any]] = []
    if len(selected_indices) == 1:
        idx0 = selected_indices[0]
        pyscf_summary = refine_with_pyscf(
            ensemble[idx0],
            payload,
            charge=charge,
            multiplicity=multiplicity,
            method=method,
            basis=basis,
            solvation=solvation,
            solvent_name=solvent_name,
            pcm_variant=pcm_variant,
            run_frequencies=run_frequencies,
            cores=cores,
        )
        winner = idx0
        if run_frequencies and (
            pyscf_summary.get("n_imaginary_modes") is None or int(pyscf_summary["n_imaginary_modes"]) != 0
        ):
            raise RuntimeError(
                "Zero verified true minima (n_imaginary_modes == 0) found among DFT-refined conformers "
                f"(observed n_imaginary_modes={[pyscf_summary.get('n_imaginary_modes')]}); refusing to promote a saddle point or unverified structure."
            )
        refined_records.append(_build_refined_record(idx0, "refined.xyz", pyscf_summary))
    else:
        conf_root = payload / "refined_conformers"
        conf_root.mkdir(exist_ok=True)
        per_conf_summaries: list[tuple[int, Path, dict[str, Any]]] = []
        for idx in selected_indices:
            cdir = conf_root / f"conf-{idx + 1:03d}"
            cdir.mkdir(exist_ok=True)
            c_summary = refine_with_pyscf(
                ensemble[idx],
                cdir,
                charge=charge,
                multiplicity=multiplicity,
                method=method,
                basis=basis,
                solvation=solvation,
                solvent_name=solvent_name,
                pcm_variant=pcm_variant,
                run_frequencies=run_frequencies,
                cores=cores,
            )
            per_conf_summaries.append((idx, cdir, c_summary))
            refined_records.append(
                _build_refined_record(idx, f"refined_conformers/conf-{idx + 1:03d}/refined.xyz", c_summary)
            )
        best_idx, best_dir, pyscf_summary = select_winner_conformer(
            per_conf_summaries,
            require_verified_minimum=bool(run_frequencies),
        )
        winner = best_idx
        for fname in ("refined.xyz", "pyscf.json", "pyscf.log"):
            src_f = best_dir / fname
            if src_f.is_file():
                shutil.copyfile(src_f, payload / fname)
        for esc_log in sorted(best_dir.glob("pyscf_saddle_escape_*.log")):
            shutil.copyfile(esc_log, payload / esc_log.name)

    # Compute exact equilibrium Boltzmann weights at 298.15 K (G_298) and 2.0 K (E_0), excluding verified saddles
    boltz = compute_boltzmann_ensemble(refined_records, temperatures_k=(298.15, 2.0))
    refined_records = boltz["conformers"]
    save_json(
        payload / "boltzmann_summary.json",
        {
            "schema": "cochem.boltzmann-conformers/1",
            "energy_window_kcal_mol": window_limit,
            "max_refine": refine_cap,
            "refined_count": len(refined_records),
            "eligible_count": boltz["eligible_count"],
            "verified_minima_count": boltz["verified_minima_count"],
            "unverified_count": boltz["unverified_count"],
            "excluded_saddle_count": boltz["excluded_saddle_count"],
            "minima_only_filtered": boltz["minima_only_filtered"],
            "boltzmann_energy_basis": boltz["boltzmann_energy_basis"],
            "mass_convention": "monoisotopic_principal_isotope",
            "method": pyscf_summary["method"],
            "basis": pyscf_summary["basis"],
            "solvation": solvation,
            "pcm_variant": pcm_variant_canon,
            "temperatures_k": [298.15, 2.0],
            "conformers": refined_records,
        },
    )

    save_json(
        payload / "ranking.json",
        {
            "backend": chosen_mlff,
            "model": ranking_model,
            "model_sha256": ranking_sha,
            "energy_window_kcal_mol": window_limit,
            "max_refine": refine_cap,
            "refined_count": len(refined_records),
            "crest_multiseed": crest_multiseed_summary,
            "wave2_gpu_mlff_note": WAVE2_GPU_MLFF_NOTE,
            "selection": (
                f"all Stage-B deduplicated conformers within {window_limit:.2f} kcal/mol of {ranking_model} minimum "
                f"(up to {refine_cap}) refined at {pyscf_summary['method']}/{pyscf_summary['basis']}; lowest verified minimum selected"
            ),
            "selected": results[winner]["xyz"],
            "candidates": results,
        },
    )

    pkg_versions: dict[str, str] = {}
    for pkg in ("pyscf", "pyscf-dispersion", "geometric", "rdkit", "numpy", "scipy", "torch", "aimnet", "mace-torch", "ase"):
        try:
            pkg_versions[pkg] = md.version(pkg)
        except md.PackageNotFoundError:
            continue

    commit_sha = os.environ.get("GITHUB_SHA", "0" * 40).strip().lower()
    if not re.fullmatch(r"[0-9a-f]{40}", commit_sha):
        commit_sha = "0" * 40

    manifest: dict[str, Any] = {
        "workflow_type": workflow_type,
        "input_name": Path(filename).name,
        "charge": int(charge),
        "multiplicity": int(multiplicity),
        "length_unit": "angstrom",
        "method": f"{ranking_model} + {pyscf_summary['method']}",
        "basis": pyscf_summary["basis"],
        "solvation": solvation,
        "solvent_name": solvent_name if solvation != "gas" else None,
        "hessian_calculated": bool(pyscf_summary["hessian_calculated"]),
        "n_imaginary_modes": pyscf_summary["n_imaginary_modes"],
        "course_id": course_id,
        "collaborator_institution": DEFAULT_COLLABORATOR_INSTITUTION,
        "target_continuation": target_continuation,
        "starting_xyz": "input.xyz",
        "primary_xyz": "refined.xyz",
        "ensemble_xyz": "crest_conformers.xyz",
        "candidate_count": len(results),
        "selected": results[winner]["xyz"],
        "student_id": student_id or f"{course_id.lower()}_student",
        "repository": os.environ.get("GITHUB_REPOSITORY", "ProfJJK-CoChem/CoChem-BASE"),
        "commit": commit_sha,
        "run_id": os.environ.get("GITHUB_RUN_ID", "local-run"),
        "attempt": os.environ.get("GITHUB_RUN_ATTEMPT", "1"),
        "metadata": {
            "energy_hartree": pyscf_summary["energy_hartree"],
            "mlff_backend": chosen_mlff,
            "pcm_variant": pcm_variant_canon,
            "mass_convention": "monoisotopic_principal_isotope",
            "boltzmann_energy_basis": boltz["boltzmann_energy_basis"],
            "crest_seeds": k_seeds,
            "chao_jost_coverage": crest_multiseed_summary["coverage_heuristic"],
            "wave2_gpu_mlff_note": WAVE2_GPU_MLFF_NOTE,
            "crest_options": argv[1:],
            "packages": pkg_versions,
        },
    }
    return seal(payload, out, manifest)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("filename", nargs="?", default=None, help="XYZ filename inside examples/student_inputs/ or path to .xyz")
    parser.add_argument("work", nargs="?", type=Path, default=None, help="Scratch working directory")
    parser.add_argument("output", nargs="?", type=Path, default=None, help="Output directory for sealed v2 ZIP + .sha256")
    parser.add_argument("--xyz", dest="xyz_opt", default=None, help="Optional named alias for input .xyz path")
    parser.add_argument("--work-dir", dest="work_opt", type=Path, default=None, help="Optional named alias for scratch working directory")
    parser.add_argument("--output-dir", dest="output_opt", type=Path, default=None, help="Optional named alias for output directory")
    parser.add_argument("--charge", type=int, default=0, choices=list(V2_ALLOWED_CHARGES))
    parser.add_argument("--multiplicity", type=int, default=1, choices=list(V2_ALLOWED_MULTIPLICITIES))
    parser.add_argument(
        "--mlff",
        default="none",
        choices=["none", "auto", "aimnet2", "mace"],
        help="Optional CPU MLFF scorer (default: none — direct multi-seed CREST -> r2SCAN-D4 PySCF per DEC-03)",
    )
    parser.add_argument("--method", default=DEFAULT_STUDENT_METHOD, help="PySCF method: r2SCAN-D4 (default), B3LYP-D3BJ, wB97X-V, wB97M-V, RHF, UHF")
    parser.add_argument("--basis", default="def2-SVP", help="PySCF basis: def2-SVP, def2-TZVP, def2-TZVPD, ma-def2-TZVP, def2-TZVPP, STO-3G")
    parser.add_argument("--solvation", default="gas", choices=list(V2_ALLOWED_SOLVATIONS))
    parser.add_argument("--solvent-name", default=None, help="Solvent name when solvation is pcm/ddcosmo")
    parser.add_argument("--pcm-variant", default=DEFAULT_PCM_VARIANT, help="PySCF PCM variant (default: C-PCM matching CoChem-KINETIC)")
    parser.add_argument("--frequencies", action="store_true", help="Compute harmonic Hessian (grids.level=5), ZPE, qRRHO G(298 K), and imaginary mode count")
    parser.add_argument("--quick", action="store_true", help="Pass --quick to CREST 3.0.2 (off by default for full conformer search)")
    parser.add_argument("--crest-seeds", type=int, default=DEFAULT_CREST_SEEDS, choices=list(range(MIN_CREST_SEEDS, MAX_CREST_SEEDS + 1)), help="Parallel randomized CREST 3.0.2 seed count (1..6, default: 4)")
    parser.add_argument("--energy-window", type=float, default=4.0, help="Energy window (kcal/mol) for multi-conformer DFT refinement (default: 4.0)")
    parser.add_argument("--max-refine", type=int, default=5, help="Maximum conformers within energy window to refine with PySCF (default: 5)")
    parser.add_argument("--workflow-type", default="conformer", choices=list(V2_ALLOWED_WORKFLOW_TYPES))
    parser.add_argument("--course-id", default="CHEM312", choices=list(V2_ALLOWED_COURSE_IDS))
    parser.add_argument("--target-continuation", default="workstation", choices=list(V2_ALLOWED_TARGET_CONTINUATIONS))
    parser.add_argument("--student-id", default=None)
    parser.add_argument("--cores", type=int, default=1)
    return parser


def resolve_cli_paths(args: argparse.Namespace) -> tuple[str, Path, Path]:
    """Accept either positional `(filename, work, output)` or named `--xyz`/`--output-dir` flags."""
    filename = args.xyz_opt if args.xyz_opt is not None else args.filename
    output = args.output_opt if args.output_opt is not None else args.output
    work = args.work_opt if args.work_opt is not None else args.work
    if not filename:
        raise ValueError("Provide an input .xyz file via positional `filename` or `--xyz <path>`.")
    if output is None:
        raise ValueError("Provide an output directory via positional `output` or `--output-dir <dir>`.")
    if work is None:
        work = output / "_work"
    return filename, work, output


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        filename, work, output = resolve_cli_paths(args)
    except ValueError as exc:
        parser.error(str(exc))
    zip_path, sha_path, archive_sha, _ = calculate(
        filename,
        work,
        output,
        charge=args.charge,
        multiplicity=args.multiplicity,
        mlff=args.mlff,
        method=args.method,
        basis=args.basis,
        solvation=args.solvation,
        solvent_name=args.solvent_name,
        pcm_variant=args.pcm_variant,
        run_frequencies=bool(args.frequencies),
        workflow_type=args.workflow_type,
        course_id=args.course_id,
        target_continuation=args.target_continuation,
        student_id=args.student_id,
        cores=args.cores,
        quick=bool(args.quick),
        crest_seeds=int(args.crest_seeds),
        energy_window_kcal=float(args.energy_window),
        max_refine=int(args.max_refine),
    )
    print(json.dumps({"zip_path": str(zip_path), "sha256_path": str(sha_path), "archive_sha256": archive_sha}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
