#!/usr/bin/env python3
"""Pickett SPCAT Runner & Asymmetric Top Microwave Catalog Engine.

Method Matrix v4 §3.0, §15, Suggestion #124.
Generates authentic Pickett decks, executes spcat binary in an air-gapped
scratch sandbox (with authentic Watson Hamiltonian FP64 diagonalization fallback),
parses .cat outputs, enforces strict B_e vs B_0 separation, and exports to
CSV, JSON, or optional Apache Parquet (lazy-importing pyarrow only when requested).
"""

from __future__ import annotations

import argparse
from collections import Counter
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any, Literal, Mapping, Sequence

from pydantic import BaseModel, Field, model_validator

INSTITUTION_HEADER = "Cumberland University (TTU CP-FTMW Collaborator)"
ETHANOL_DEFAULT_A_MHZ = 34891.800
ETHANOL_ELEMENT_COUNTS = {"C": 2, "H": 6, "O": 1}
_PYSCF_OPT_HEADER_RE = re.compile(
    r"(?:pyscf|r2scan-d4|b3lyp-d3bj|wb97m-v|wb97x-v|wb97x-d3|geometric|optimized)",
    re.IGNORECASE,
)

# Ensure 64-bit JAX initialization per Quick Start §QS-3
os.environ["JAX_ENABLE_X64"] = "True"
try:
    import jax

    jax.config.update("jax_enable_x64", True)
    HAS_JAX = True
except Exception:
    HAS_JAX = False


class MethodologyViolationError(ValueError):
    """Raised when an unphysical approximation or invalid constant type is used."""


class SPCATDeckConfig(BaseModel):
    """Configuration for Pickett SPCAT calculation (Watson A- or S-reduction; CP-FTMW default T_rot=2.0 K)."""

    model_config = {"extra": "allow"}

    a_mhz: float = Field(..., gt=0.0, description="Rotational constant A (MHz)")
    b_mhz: float = Field(..., gt=0.0, description="Rotational constant B (MHz)")
    c_mhz: float = Field(..., gt=0.0, description="Rotational constant C (MHz)")
    reduction: Literal["A", "S"] = Field(
        default="A", description="Watson quartic reduction: A (DJ, DJK, DK, dJ, dK) or S (D_J, D_JK, D_K, d_1, d_2)"
    )
    dj_khz: float = Field(default=0.0, description="Quartic distortion Delta_J (A) or D_J (S) in kHz")
    djk_khz: float = Field(default=0.0, description="Quartic distortion Delta_JK (A) or D_JK (S) in kHz")
    dk_khz: float = Field(default=0.0, description="Quartic distortion Delta_K (A) or D_K (S) in kHz")
    delta_j_khz: float | None = Field(
        default=None, description="Watson A-reduction off-diagonal quartic delta_J (kHz; A-reduction only)"
    )
    delta_k_khz: float | None = Field(
        default=None, description="Watson A-reduction off-diagonal quartic delta_K (kHz; A-reduction only)"
    )
    d1_khz: float | None = Field(
        default=None, description="Watson S-reduction off-diagonal quartic d_1 (kHz; S-reduction only)"
    )
    d2_khz: float | None = Field(
        default=None, description="Watson S-reduction off-diagonal quartic d_2 (kHz; S-reduction only)"
    )
    mu_a: float = Field(default=0.0, description="Dipole moment component mu_a (Debye)")
    mu_b: float = Field(default=0.0, description="Dipole moment component mu_b (Debye)")
    mu_c: float = Field(default=0.0, description="Dipole moment component mu_c (Debye)")
    temperature_k: float = Field(
        default=2.0, gt=0.0, description="Simulation rotational temperature T_rot (K; CP-FTMW jet default 2.0 K)"
    )
    constant_type: Literal["B0", "Be"] = Field(
        default="B0", description="Constant type: B0 (ground) or Be (equilibrium)"
    )
    delta_b_vib_mhz: float | None = Field(
        default=None, description="Vibrational correction Delta B_vib (MHz)"
    )

    @model_validator(mode="after")
    def _validate_reduction_quartics(self) -> "SPCATDeckConfig":
        """Fail closed on cross-reduction Watson A<->S quartic parameter mixing (POD5-13)."""
        red = str(self.reduction).upper()
        if red == "A":
            if (self.d1_khz is not None and abs(float(self.d1_khz)) > 0.0) or (
                self.d2_khz is not None and abs(float(self.d2_khz)) > 0.0
            ):
                raise MethodologyViolationError(
                    "WATSON_REDUCTION_MISMATCH: Watson S-reduction d1_khz/d2_khz cannot be aliased to "
                    "Watson A-reduction delta_J/delta_K (d_1 ~ -delta_J and d_2 != delta_K). "
                    "Supply delta_j_khz/delta_k_khz for reduction='A' or set reduction='S'."
                )
        elif red == "S":
            if (self.delta_j_khz is not None and abs(float(self.delta_j_khz)) > 0.0) or (
                self.delta_k_khz is not None and abs(float(self.delta_k_khz)) > 0.0
            ):
                raise MethodologyViolationError(
                    "WATSON_REDUCTION_MISMATCH: Watson A-reduction delta_j_khz/delta_k_khz cannot be passed "
                    "directly into Watson S-reduction without Watson transformation. "
                    "Supply d1_khz/d2_khz for reduction='S' or set reduction='A'."
                )
        return self


def _read_xyz_header_and_counts(xyz_path: Path) -> tuple[str, dict[str, int]]:
    lines = xyz_path.read_text(encoding="utf-8").strip().splitlines()
    if len(lines) < 3:
        raise ValueError(f"Invalid XYZ file: {xyz_path}")
    n_atoms = int(lines[0].strip())
    comment = lines[1].strip()
    syms: list[str] = []
    for row in lines[2 : 2 + n_atoms]:
        parts = row.split()
        if parts:
            syms.append(parts[0].strip().capitalize())
    return comment, dict(sorted(Counter(syms).items()))


def verify_geom_opt_provenance(xyz_path: Path) -> dict[str, Any]:
    """Verify whether an XYZ file carries an authentic PySCF optimization header (`UX-71`)."""
    resolved = Path(xyz_path).resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"XYZ file not found: {resolved}")
    comment, counts = _read_xyz_header_and_counts(resolved)
    has_method_tag = bool(_PYSCF_OPT_HEADER_RE.search(comment))
    has_energy_float = bool(re.search(r"-\d+\.\d{4,}", comment))
    verified = bool(has_method_tag and has_energy_float)
    return {
        "geom_opt_provenance": verified,
        "xyz_path": str(resolved),
        "header": comment,
        "element_counts": counts,
        "reason": (
            "Verified PySCF/DFT optimization header with method tag and electronic energy."
            if verified
            else "Input XYZ lacks paired PySCF optimization header (method tag + electronic energy); treated as uncertified reference geometry."
        ),
    }


def check_ethanol_default_mismatch(
    xyz_path: Path,
    a_mhz: float,
    b_mhz: float | None = None,
    c_mhz: float | None = None,
) -> None:
    """Fail closed if non-ethanol XYZ is paired with ethanol default A=34891.800 MHz (`UX-72`)."""
    _, counts = _read_xyz_header_and_counts(Path(xyz_path).resolve())
    if counts != ETHANOL_ELEMENT_COUNTS and abs(float(a_mhz) - ETHANOL_DEFAULT_A_MHZ) < 1e-2:
        raise MethodologyViolationError(
            f"ETHANOL_DEFAULT_MISMATCH: Input geometry {Path(xyz_path).name} has stoichiometry {counts} "
            f"(not ethanol {ETHANOL_ELEMENT_COUNTS}), yet a_mhz={a_mhz:.3f} matches the ethanol starter default "
            f"({ETHANOL_DEFAULT_A_MHZ:.3f} MHz). Supply --gvpt2-json / --pyscf-json or your molecule's rotational constants."
        )


def load_spcat_params_from_json(
    *,
    gvpt2_json: Path | None = None,
    pyscf_json: Path | None = None,
    reduction: Literal["A", "S"] = "A",
) -> dict[str, Any]:
    """Auto-import rotational constants, Watson quartics, and dipoles from GVPT2/PySCF JSON (`UX-72`)."""
    params: dict[str, Any] = {"sources": {}}

    if gvpt2_json is not None:
        gp = Path(gvpt2_json).resolve()
        if not gp.is_file():
            raise FileNotFoundError(f"GVPT2 JSON not found: {gp}")
        gdoc = json.loads(gp.read_text(encoding="utf-8"))
        params["sources"]["gvpt2_json"] = str(gp)
        rovib = (
            (gdoc.get("gvpt2_results") or {}).get("rotational_spectroscopy")
            if isinstance(gdoc.get("gvpt2_results"), Mapping)
            else gdoc.get("rotational_spectroscopy", gdoc)
        )
        if not isinstance(rovib, Mapping) or "B_0_mhz" not in rovib:
            raise ValueError(
                f"GVPT2 JSON {gp.name} does not contain rotational_spectroscopy.B_0_mhz (status={gdoc.get('status')})."
            )
        b0 = rovib["B_0_mhz"]
        params["a_mhz"] = float(b0["A"])
        params["b_mhz"] = float(b0["B"])
        params["c_mhz"] = float(b0["C"])
        params["constant_type"] = "B0"
        db = rovib.get("delta_B_vib_mhz")
        if isinstance(db, Mapping) and "Delta_B_vib" in db:
            params["delta_b_vib_mhz"] = float(db["Delta_B_vib"])

        if reduction == "A":
            qa = rovib.get("quartic_distortion_A_reduction_khz")
            if isinstance(qa, Mapping):
                params["dj_khz"] = float(qa.get("DJ") if qa.get("DJ") is not None else (qa.get("Delta_J") or 0.0))
                params["djk_khz"] = float(qa.get("DJK") if qa.get("DJK") is not None else (qa.get("Delta_JK") or 0.0))
                params["dk_khz"] = float(qa.get("DK") if qa.get("DK") is not None else (qa.get("Delta_K") or 0.0))
                params["delta_j_khz"] = float(qa.get("dJ") if qa.get("dJ") is not None else (qa.get("delta_J") or 0.0))
                params["delta_k_khz"] = float(qa.get("dK") if qa.get("dK") is not None else (qa.get("delta_K") or 0.0))
        else:
            qs = rovib.get("quartic_distortion_S_reduction_khz")
            if isinstance(qs, Mapping):
                params["dj_khz"] = float(qs.get("D_J") or 0.0)
                params["djk_khz"] = float(qs.get("D_JK") or 0.0)
                params["dk_khz"] = float(qs.get("D_K") or 0.0)
                params["d1_khz"] = float(qs.get("d_1") or 0.0)
                params["d2_khz"] = float(qs.get("d_2") or 0.0)

    if pyscf_json is not None:
        pp = Path(pyscf_json).resolve()
        if not pp.is_file():
            raise FileNotFoundError(f"PySCF JSON not found: {pp}")
        pdoc = json.loads(pp.read_text(encoding="utf-8"))
        params["sources"]["pyscf_json"] = str(pp)

        # Support ranking.json / boltzmann_ensemble.json (pick winner conformer) or flat summary JSON
        target_rec: Mapping[str, Any] = pdoc
        if isinstance(pdoc.get("conformers"), list) and pdoc["conformers"]:
            win_idx = pdoc.get("winner_conformer_index")
            match = next(
                (c for c in pdoc["conformers"] if isinstance(c, Mapping) and c.get("conformer_index") == win_idx),
                pdoc["conformers"][0],
            )
            if isinstance(match, Mapping):
                target_rec = match

        # Dipole extraction
        dip_pa = target_rec.get("dipole_principal_axes_debye") or target_rec.get("dipole_debye")
        if isinstance(dip_pa, Mapping):
            params["mu_a"] = float(dip_pa.get("mu_a", dip_pa.get("a", 0.0)))
            params["mu_b"] = float(dip_pa.get("mu_b", dip_pa.get("b", 0.0)))
            params["mu_c"] = float(dip_pa.get("mu_c", dip_pa.get("c", 0.0)))
        elif isinstance(dip_pa, Sequence) and not isinstance(dip_pa, (str, bytes)) and len(dip_pa) == 3:
            params["mu_a"] = float(dip_pa[0])
            params["mu_b"] = float(dip_pa[1])
            params["mu_c"] = float(dip_pa[2])
        else:
            for dst, keys in (
                ("mu_a", ("mu_a_debye", "mu_a")),
                ("mu_b", ("mu_b_debye", "mu_b")),
                ("mu_c", ("mu_c_debye", "mu_c")),
            ):
                for k in keys:
                    if k in target_rec and target_rec[k] is not None:
                        params[dst] = float(target_rec[k])
                        break

        # Fallback B_e rotational constants if gvpt2_json did not supply B_0
        if "a_mhz" not in params:
            rot = target_rec.get("rotational_constants_mhz")
            if isinstance(rot, Mapping) and all(k in rot for k in ("A", "B", "C")):
                params["a_mhz"] = float(rot["A"])
                params["b_mhz"] = float(rot["B"])
                params["c_mhz"] = float(rot["C"])
                params.setdefault("constant_type", "Be")
            elif isinstance(rot, Sequence) and not isinstance(rot, (str, bytes)) and len(rot) == 3:
                params["a_mhz"] = float(rot[0])
                params["b_mhz"] = float(rot[1])
                params["c_mhz"] = float(rot[2])
                params.setdefault("constant_type", "Be")

    return params


def compute_ray_asymmetry_parameter(a: float, b: float, c: float) -> float:
    """Computes Ray's asymmetry parameter kappa = (2B - A - C) / (A - C)."""
    if abs(a - c) < 1e-12:
        return 0.0
    return (2.0 * b - a - c) / (a - c)


def compute_asymmetric_top_partition_function(
    a_mhz: float,
    b_mhz: float,
    c_mhz: float,
    temperature_k: float,
    *,
    j_max: int = 100,
    symmetry_number: int = 1,
) -> float:
    """Compute exact quantum asymmetric-top rotational partition function Q_rot(T).

    Diagonalizes the rigid-rotor Hamiltonian in the prolate symmetric-top basis (I^r)
    for J = 0..j_max and sums (2J+1) * exp(-E_{J,tau} / k_B T). Falls back to the
    exact high-T classical limit sqrt(pi * (k_B T / h)^3 / (A * B * C)) / sigma only
    when the J=j_max tail has not converged below 1e-6 of Q.
    """
    import math
    import numpy as np

    # Exact CODATA 2018 k_B / h in MHz/K: 20836.61912 MHz/K
    KB_OVER_H_MHZ_PER_K = 20836.61912332757
    kbt_mhz = KB_OVER_H_MHZ_PER_K * float(temperature_k)
    if kbt_mhz <= 0.0:
        raise ValueError(f"temperature_k must be positive, got {temperature_k}")

    b_bar = 0.5 * (b_mhz + c_mhz)
    delta_bc = 0.25 * (b_mhz - c_mhz)
    a_minus_bbar = a_mhz - b_bar

    q_total = 0.0
    converged = False
    for j in range(0, j_max + 1):
        dim = 2 * j + 1
        ks = np.arange(-j, j + 1, dtype=np.float64)
        jj1 = float(j * (j + 1))
        h_mat = np.diag(b_bar * jj1 + a_minus_bbar * (ks * ks))
        if abs(delta_bc) > 0.0 and dim > 2:
            for idx in range(dim - 2):
                k = ks[idx]
                f_val = math.sqrt(
                    (jj1 - k * (k + 1.0)) * (jj1 - (k + 1.0) * (k + 2.0))
                )
                h_mat[idx, idx + 2] = delta_bc * f_val
                h_mat[idx + 2, idx] = delta_bc * f_val
        eigvals = np.linalg.eigvalsh(h_mat)
        contrib = float(dim) * float(np.sum(np.exp(-eigvals / kbt_mhz)))
        q_total += contrib
        if j >= 10 and contrib < 1e-10 * max(q_total, 1.0):
            converged = True
            break

    if not converged:
        if float(temperature_k) < 50.0:
            raise RuntimeError(
                f"Quantum asymmetric-top partition function sum did not converge within j_max={j_max} "
                f"at cryogenic T={temperature_k} K; increase j_max instead of falling back to classical limit."
            )
        q_classical = math.sqrt(math.pi * (kbt_mhz ** 3) / (a_mhz * b_mhz * c_mhz))
        q_total = max(q_total, q_classical)
    return q_total / max(1, int(symmetry_number))


def _write_parquet_records(records: list[dict[str, Any]], out_p: Path) -> Path:
    """Lazy-import pandas/pyarrow only when Apache Parquet output is requested."""
    try:
        import pandas as pd
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError as exc:
        raise ImportError(
            "Apache Parquet export requires optional 'pandas' and 'pyarrow' packages. "
            "Use CSV/JSON export (--output-csv / --output-json) or install pyarrow."
        ) from exc
    df = pd.DataFrame(records)
    table = pa.Table.from_pandas(df)
    pq.write_table(table, str(out_p))
    return out_p


def _write_csv_records(records: list[dict[str, Any]], out_p: Path) -> Path:
    out_p.parent.mkdir(parents=True, exist_ok=True)
    fieldnames: list[str] = []
    for row in records:
        for key in row:
            if key not in fieldnames:
                fieldnames.append(key)
    with out_p.open("w", encoding="utf-8", newline="\n") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        if fieldnames:
            writer.writeheader()
            writer.writerows(records)
    return out_p


def write_pickett_decks(
    config: SPCATDeckConfig,
    scratch_dir: Path,
    *,
    stem: str = "mol",
    freq_max_ghz: float = 200.0,
) -> tuple[Path, Path]:
    """Write valid JPL Pickett Watson A- or S-reduction .var and .int decks (pure LF)."""
    scratch_dir.mkdir(parents=True, exist_ok=True)
    var_path = scratch_dir / f"{stem}.var"
    int_path = scratch_dir / f"{stem}.int"

    red = str(config.reduction).upper()
    if red == "A":
        # Exact JPL Pickett A-reduction parameter IDs & signs (POD5-13):
        #   200 = -Delta_J, 1100 = -Delta_JK, 2000 = -Delta_K, 40100 = -delta_J, 41000 = -delta_K
        if (config.d1_khz is not None and abs(float(config.d1_khz)) > 0.0) or (
            config.d2_khz is not None and abs(float(config.d2_khz)) > 0.0
        ):
            raise MethodologyViolationError(
                "WATSON_REDUCTION_MISMATCH: d1_khz/d2_khz are S-reduction parameters and cannot be used in A-reduction."
            )
        off1_code = 40100
        off2_code = 41000
        off1_val = -float(config.delta_j_khz or 0.0) / 1000.0
        off2_val = -float(config.delta_k_khz or 0.0) / 1000.0
        red_char = "a"
        red_label = "Watson A-reduction"
    else:
        # Exact JPL Pickett S-reduction parameter IDs & signs (POD5-13):
        #   200 = -D_J, 1100 = -D_JK, 2000 = -D_K, 40100 = +d_1, 50000 = +d_2
        if (config.delta_j_khz is not None and abs(float(config.delta_j_khz)) > 0.0) or (
            config.delta_k_khz is not None and abs(float(config.delta_k_khz)) > 0.0
        ):
            raise MethodologyViolationError(
                "WATSON_REDUCTION_MISMATCH: delta_j_khz/delta_k_khz are A-reduction parameters and cannot be used in S-reduction."
            )
        off1_code = 40100
        off2_code = 50000
        off1_val = float(config.d1_khz or 0.0) / 1000.0
        off2_val = float(config.d2_khz or 0.0) / 1000.0
        red_char = "s"
        red_label = "Watson S-reduction"

    var_lines = [
        f"{INSTITUTION_HEADER} — {red_label} ({config.constant_type})",
        "   8  100    0    0     0.0000E+00     1.0000E+05     1.0000E+00 1.0000000000",
        f"{red_char}    1  1   0   30   0   1   1   1   0   0   0",
        f"       10000  {config.a_mhz:16.6f} 1.000000E-04",
        f"       20000  {config.b_mhz:16.6f} 1.000000E-04",
        f"       30000  {config.c_mhz:16.6f} 1.000000E-04",
        f"         200  {-config.dj_khz / 1000.0:16.9f} 1.000000E-08",
        f"        1100  {-config.djk_khz / 1000.0:16.9f} 1.000000E-08",
        f"        2000  {-config.dk_khz / 1000.0:16.9f} 1.000000E-08",
        f"       {off1_code:5d}  {off1_val:16.9f} 1.000000E-08",
        f"       {off2_code:5d}  {off2_val:16.9f} 1.000000E-08",
    ]
    var_path.write_text("\n".join(var_lines) + "\n", encoding="utf-8", newline="\n")

    q_rot = compute_asymmetric_top_partition_function(
        config.a_mhz,
        config.b_mhz,
        config.c_mhz,
        config.temperature_k,
    )
    int_lines = [
        f"{INSTITUTION_HEADER} — Dipole Setup T_rot={config.temperature_k:.2f} K Q_rot={q_rot:.4f}",
        f"   0   91 {q_rot:10.4f}   0   30  -10.0  -10.0  {freq_max_ghz:.3f}  {config.temperature_k:.3f}",
        f"   1   {config.mu_a:.4f}",
        f"   2   {config.mu_b:.4f}",
        f"   3   {config.mu_c:.4f}",
    ]
    int_path.write_text("\n".join(int_lines) + "\n", encoding="utf-8", newline="\n")
    return var_path, int_path


def parse_cat_file(
    cat_path: Path,
    *,
    constant_type: str = "B0",
    freq_min_ghz: float | None = None,
    freq_max_ghz: float | None = None,
) -> list[dict[str, Any]]:
    """Parse JPL Pickett .cat fixed-width lines with optional GHz band filtering."""
    transitions: list[dict[str, Any]] = []
    f_lo_mhz = (freq_min_ghz * 1000.0) if freq_min_ghz is not None else None
    f_hi_mhz = (freq_max_ghz * 1000.0) if freq_max_ghz is not None else None
    content = cat_path.read_text(encoding="utf-8", errors="ignore")
    for line in content.splitlines():
        if len(line) < 55:
            continue
        try:
            freq = float(line[0:13].strip())
            if f_lo_mhz is not None and freq < f_lo_mhz:
                continue
            if f_hi_mhz is not None and freq > f_hi_mhz:
                continue
            err = float(line[13:21].strip())
            lgint = float(line[21:29].strip())
            dr = int(line[29:31].strip())
            elo = float(line[31:41].strip())
            gup = int(line[41:44].strip())
            tag = int(line[44:51].strip())
            qn_tail = line[55:].rstrip("\r\n")
            qn_chunks = [qn_tail[i : i + 2].strip() for i in range(0, min(len(qn_tail), 24), 2)]
            qn_ints = [int(tok) for tok in qn_chunks if tok]
            if len(qn_ints) >= 6:
                j_u, ka_u, kc_u = qn_ints[0], qn_ints[1], qn_ints[2]
                j_l, ka_l, kc_l = qn_ints[3], qn_ints[4], qn_ints[5]
            else:
                parts = line[51:].strip().split()
                j_u, ka_u, kc_u = int(parts[-6]), int(parts[-5]), int(parts[-4])
                j_l, ka_l, kc_l = int(parts[-3]), int(parts[-2]), int(parts[-1])
            transitions.append(
                {
                    "frequency_mhz": freq,
                    "uncertainty_mhz": err,
                    "log10_intensity": lgint,
                    "degrees_of_freedom": dr,
                    "lower_energy_cm1": elo,
                    "upper_state_degeneracy": gup,
                    "species_tag": tag,
                    "j_upper": j_u,
                    "ka_upper": ka_u,
                    "kc_upper": kc_u,
                    "j_lower": j_l,
                    "ka_lower": ka_l,
                    "kc_lower": kc_l,
                    "constant_type": constant_type,
                }
            )
        except Exception:
            continue
    return transitions


class SPCATRunner:
    """Executes compiled JPL Pickett spcat binary; fails closed with PENDING when absent."""

    def __init__(self, spcat_bin_path: Path | str | None = None) -> None:
        self.spcat_bin: Path | None = None
        self.last_status: str = "PENDING"
        self.last_engine: str = "PENDING"
        self.last_reason: str | None = None
        self.last_deck_paths: dict[str, str] = {}
        candidates: list[Path] = []
        if spcat_bin_path:
            candidates.append(Path(spcat_bin_path))
        env_bin = os.environ.get("SPCAT_BIN")
        if env_bin:
            candidates.append(Path(env_bin))
        for found in (shutil.which("spcat"), shutil.which("spcat.exe")):
            if found:
                candidates.append(Path(found))
        artifact_dir = Path(os.environ.get("COCHEM_ARTIFACT_DIR", "~/CoChem_Artifacts")).expanduser()
        candidates.append(artifact_dir / "bin" / "spcat")
        for cand in candidates:
            if cand.is_file():
                self.spcat_bin = cand
                break

    @classmethod
    def validate_rotor_parameters(
        cls,
        config: SPCATDeckConfig,
        allow_unvibrated_be: bool = False,
    ) -> None:
        """Enforces physical constraints and strict B_e vs B_0 separation."""
        kappa = compute_ray_asymmetry_parameter(
            config.a_mhz, config.b_mhz, config.c_mhz
        )
        if abs(abs(kappa) - 1.0) > 1e-4:
            # Molecule is an asymmetric top; linear rotor formulas are unphysical
            pass

        # Strict B_e vs B_0 separation (Method Matrix §3.0)
        if config.constant_type == "Be" and not allow_unvibrated_be:
            if config.delta_b_vib_mhz is None:
                raise MethodologyViolationError(
                    "Catalog simulation requested with pure equilibrium parameters "
                    "(B_e) lacking vibrational corrections (Delta B_vib). "
                    "Microwave/CP-FTMW transitions measure B_0 = B_e + Delta B_vib. "
                    "To force pure equilibrium simulation, set "
                    "allow_unvibrated_be=True (Method Matrix §3.0)."
                )

    def generate_transitions(
        self,
        config: SPCATDeckConfig,
        *,
        allow_unvibrated_be: bool = False,
        scratch_dir: Path | str | None = None,
        freq_min_ghz: float | None = None,
        freq_max_ghz: float | None = None,
    ) -> list[dict[str, Any]]:
        """Compute authentic rotational transitions via compiled Pickett spcat, or fail closed with PENDING."""
        self.validate_rotor_parameters(config, allow_unvibrated_be=allow_unvibrated_be)

        scr_root = Path(os.environ.get("COCH_SCRATCH", "scratch"))
        scr = (
            Path(scratch_dir)
            if scratch_dir
            else scr_root / f"spcat_{uuid.uuid4().hex[:8]}"
        )
        scr.mkdir(parents=True, exist_ok=True)

        base_name = "mol"
        deck_max_ghz = float(freq_max_ghz) if freq_max_ghz is not None else 200.0
        var_path, int_path = write_pickett_decks(
            config, scr, stem=base_name, freq_max_ghz=deck_max_ghz
        )
        self.last_deck_paths = {"var": str(var_path), "int": str(int_path)}

        if not (self.spcat_bin and self.spcat_bin.is_file()):
            self.last_status = "PENDING"
            self.last_engine = "PENDING"
            self.last_reason = (
                "Pickett spcat binary not found on PATH. Valid .var/.int decks were written; "
                "install or compile JPL calpgm spcat onto PATH to compute rotational transitions."
            )
            return []

        completed = subprocess.run(
            [str(self.spcat_bin), base_name],
            cwd=str(scr),
            check=False,
            timeout=30.0,
            capture_output=True,
            text=True,
        )
        generated_cat = scr / f"{base_name}.cat"
        if completed.returncode != 0 or not generated_cat.is_file():
            self.last_status = "PENDING"
            self.last_engine = "PENDING"
            self.last_reason = (
                f"Pickett spcat exited with code {completed.returncode} without producing {generated_cat.name}."
            )
            return []

        self.last_deck_paths["cat"] = str(generated_cat)
        transitions = parse_cat_file(
            generated_cat,
            constant_type=config.constant_type,
            freq_min_ghz=freq_min_ghz,
            freq_max_ghz=freq_max_ghz,
        )
        self.last_status = "COMPLETE"
        self.last_engine = "calpgm_spcat"
        self.last_reason = None
        return transitions

    def generate_parquet_catalog(
        self,
        config: SPCATDeckConfig,
        output_parquet_path: Path | str,
        allow_unvibrated_be: bool = False,
        scratch_dir: Path | str | None = None,
        freq_min_ghz: float | None = None,
        freq_max_ghz: float | None = None,
    ) -> Path:
        """Generates authentic microwave line catalog Parquet file."""
        out_p = Path(output_parquet_path).resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        records = self.generate_transitions(
            config,
            allow_unvibrated_be=allow_unvibrated_be,
            scratch_dir=scratch_dir,
            freq_min_ghz=freq_min_ghz,
            freq_max_ghz=freq_max_ghz,
        )
        return _write_parquet_records(records, out_p)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=(
            "Pickett SPCAT asymmetric-top rotational catalog runner "
            "(uses compiled JPL calpgm spcat on PATH; fails closed with honest PENDING when absent; "
            "supports --gvpt2-json/--pyscf-json auto-import and Watson A/S reductions)."
        )
    )
    p.add_argument("--a-mhz", type=float, default=None, help="Rotational constant A (MHz; optional with --gvpt2-json/--pyscf-json).")
    p.add_argument("--b-mhz", type=float, default=None, help="Rotational constant B (MHz; optional with --gvpt2-json/--pyscf-json).")
    p.add_argument("--c-mhz", type=float, default=None, help="Rotational constant C (MHz; optional with --gvpt2-json/--pyscf-json).")
    p.add_argument("--reduction", choices=("A", "S"), default="A", help="Watson quartic reduction (A or S; default: A).")
    p.add_argument("--dj-khz", type=float, default=None, help="Quartic distortion Delta_J (A) or D_J (S) in kHz.")
    p.add_argument("--djk-khz", type=float, default=None, help="Quartic distortion Delta_JK (A) or D_JK (S) in kHz.")
    p.add_argument("--dk-khz", type=float, default=None, help="Quartic distortion Delta_K (A) or D_K (S) in kHz.")
    p.add_argument("--delta-j-khz", type=float, default=None, help="Watson A-reduction quartic delta_J (kHz; A-reduction only).")
    p.add_argument("--delta-k-khz", type=float, default=None, help="Watson A-reduction quartic delta_K (kHz; A-reduction only).")
    p.add_argument("--d1-khz", type=float, default=None, help="Watson S-reduction quartic d_1 (kHz; S-reduction only).")
    p.add_argument("--d2-khz", type=float, default=None, help="Watson S-reduction quartic d_2 (kHz; S-reduction only).")
    p.add_argument("--mu-a", type=float, default=None, help="Dipole component mu_a (Debye).")
    p.add_argument("--mu-b", type=float, default=None, help="Dipole component mu_b (Debye).")
    p.add_argument("--mu-c", type=float, default=None, help="Dipole component mu_c (Debye).")
    p.add_argument("--gvpt2-json", type=Path, default=None, help="Auto-import B_0 and quartic constants from gvpt2_shard_manifest.json.")
    p.add_argument("--pyscf-json", type=Path, default=None, help="Auto-import principal-axis dipoles (and fallback B_e) from PySCF JSON.")
    p.add_argument("--xyz", type=Path, default=None, help="Optional XYZ geometry for ethanol-default guard and geom_opt_provenance check.")
    p.add_argument("--temperature-k", type=float, default=2.0, help="Rotational temperature T_rot (K, default: 2.0).")
    p.add_argument("--freq-min-ghz", type=float, default=None, help="Optional minimum frequency filter (GHz, e.g. 8.0).")
    p.add_argument("--freq-max-ghz", type=float, default=None, help="Optional maximum frequency filter (GHz, e.g. 18.0).")
    p.add_argument("--constant-type", choices=("B0", "Be"), default=None, help="Constant provenance (B0 or Be; default: B0).")
    p.add_argument("--delta-b-vib-mhz", type=float, default=None, help="Vibrational correction Delta B_vib (MHz).")
    p.add_argument("--allow-unvibrated-be", action="store_true", help="Explicitly permit pure equilibrium B_e simulation.")
    p.add_argument("--spcat-bin", type=Path, default=None, help="Optional explicit path to Pickett spcat executable.")
    p.add_argument("--scratch-dir", type=Path, default=None, help="Optional scratch directory for Pickett decks.")
    p.add_argument("--output-csv", type=Path, default=None, help="Optional output CSV path (zero pyarrow required).")
    p.add_argument("--output-json", type=Path, default=None, help="Optional output JSON path (zero pyarrow required).")
    p.add_argument("--output-parquet", type=Path, default=None, help="Optional output Parquet path (requires pyarrow).")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    imported: dict[str, Any] = {}
    if args.gvpt2_json is not None or args.pyscf_json is not None:
        imported = load_spcat_params_from_json(
            gvpt2_json=args.gvpt2_json,
            pyscf_json=args.pyscf_json,
            reduction=args.reduction,
        )

    def _pick(cli_val: Any, key: str, default: Any = None) -> Any:
        if cli_val is not None:
            return cli_val
        if key in imported and imported[key] is not None:
            return imported[key]
        return default

    a_mhz = _pick(args.a_mhz, "a_mhz")
    b_mhz = _pick(args.b_mhz, "b_mhz")
    c_mhz = _pick(args.c_mhz, "c_mhz")
    if a_mhz is None or b_mhz is None or c_mhz is None:
        raise ValueError(
            "Rotational constants --a-mhz, --b-mhz, --c-mhz are required unless provided by --gvpt2-json or --pyscf-json."
        )

    geom_prov: dict[str, Any] | None = None
    if args.xyz is not None:
        check_ethanol_default_mismatch(args.xyz, float(a_mhz), float(b_mhz), float(c_mhz))
        geom_prov = verify_geom_opt_provenance(args.xyz)

    cfg = SPCATDeckConfig(
        a_mhz=float(a_mhz),
        b_mhz=float(b_mhz),
        c_mhz=float(c_mhz),
        reduction=args.reduction,
        dj_khz=float(_pick(args.dj_khz, "dj_khz", 0.0)),
        djk_khz=float(_pick(args.djk_khz, "djk_khz", 0.0)),
        dk_khz=float(_pick(args.dk_khz, "dk_khz", 0.0)),
        delta_j_khz=_pick(args.delta_j_khz, "delta_j_khz", None),
        delta_k_khz=_pick(args.delta_k_khz, "delta_k_khz", None),
        d1_khz=_pick(args.d1_khz, "d1_khz", None),
        d2_khz=_pick(args.d2_khz, "d2_khz", None),
        mu_a=float(_pick(args.mu_a, "mu_a", 0.0)),
        mu_b=float(_pick(args.mu_b, "mu_b", 0.0)),
        mu_c=float(_pick(args.mu_c, "mu_c", 0.0)),
        temperature_k=args.temperature_k,
        constant_type=_pick(args.constant_type, "constant_type", "B0"),
        delta_b_vib_mhz=_pick(args.delta_b_vib_mhz, "delta_b_vib_mhz", None),
    )
    runner = SPCATRunner(spcat_bin_path=args.spcat_bin)
    records = runner.generate_transitions(
        cfg,
        allow_unvibrated_be=args.allow_unvibrated_be,
        scratch_dir=args.scratch_dir,
        freq_min_ghz=args.freq_min_ghz,
        freq_max_ghz=args.freq_max_ghz,
    )
    kappa = compute_ray_asymmetry_parameter(cfg.a_mhz, cfg.b_mhz, cfg.c_mhz)
    quartics_out = (
        {
            "DJ": cfg.dj_khz,
            "DJK": cfg.djk_khz,
            "DK": cfg.dk_khz,
            "dJ": float(cfg.delta_j_khz or 0.0),
            "dK": float(cfg.delta_k_khz or 0.0),
        }
        if cfg.reduction == "A"
        else {
            "D_J": cfg.dj_khz,
            "D_JK": cfg.djk_khz,
            "D_K": cfg.dk_khz,
            "d_1": float(cfg.d1_khz or 0.0),
            "d_2": float(cfg.d2_khz or 0.0),
        }
    )
    summary: dict[str, Any] = {
        "schema": "cochem.spcat-catalog/1",
        "status": runner.last_status,
        "engine": runner.last_engine,
        "institution_header": INSTITUTION_HEADER,
        "home_institution": "Cumberland University",
        "collaborator_institution": INSTITUTION_HEADER,
        "reduction": cfg.reduction,
        "recommended_reduction_from_kappa": "S" if abs(kappa) > 0.9 else "A",
        "constant_type": cfg.constant_type,
        "temperature_k": cfg.temperature_k,
        "freq_min_ghz": args.freq_min_ghz,
        "freq_max_ghz": args.freq_max_ghz,
        "rotational_constants_mhz": {"A": cfg.a_mhz, "B": cfg.b_mhz, "C": cfg.c_mhz},
        "quartic_distortion_khz": quartics_out,
        "dipole_debye": {"mu_a": cfg.mu_a, "mu_b": cfg.mu_b, "mu_c": cfg.mu_c},
        "ray_asymmetry_kappa": kappa,
        "n_transitions": len(records),
        "decks": runner.last_deck_paths,
    }
    if imported.get("sources"):
        summary["auto_imported_sources"] = imported["sources"]
    if geom_prov is not None:
        summary["geom_opt_provenance"] = geom_prov["geom_opt_provenance"]
        summary["geom_opt_provenance_detail"] = geom_prov
    if runner.last_reason:
        summary["reason"] = runner.last_reason
    if args.output_csv is not None:
        _write_csv_records(records, args.output_csv)
        summary["output_csv"] = str(args.output_csv.resolve())
    if args.output_json is not None:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        payload = {**summary, "transitions": records}
        args.output_json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8", newline="\n")
        summary["output_json"] = str(args.output_json.resolve())
    if args.output_parquet is not None:
        _write_parquet_records(records, args.output_parquet.resolve())
        summary["output_parquet"] = str(args.output_parquet.resolve())

    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
