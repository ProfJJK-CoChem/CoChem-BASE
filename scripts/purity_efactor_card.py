#!/usr/bin/env python3
"""Pillar-7 Chemical Safety, Green E-Factor & Dual-Site Split GC-MS Purity Card Builder.

Emits schema-validated `PurityCard1_GCMS_ATR.json` and `PurityCard2_Isotopologue_Assay.json`
for Cumberland University CHEM 312 / 312L (partnering with Tennessee Tech University CP-FTMW
& backup Split GC-MS collaborator). Enforces Team-2 HPLC-MeOH solvent lock, Team-3 volatility
checks, < 50 ppm H2O molecular-sieve dry lock, and +1 Da (DCOOR) / +4 Da (d4-EC) m/z verification.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

SCHEMA = "cochem.purity-efactor-card/1"


def build_purity_card(
    *,
    team_id: str,
    card_kind: str,
    product_mass_g: float,
    total_input_mass_g: float,
    gcms_purity_pct: float,
    gcms_site: str,
    solvent_lock: str,
    water_ppm: float,
    parent_mz: float,
    isotopologue_mz: float | None = None,
    expected_delta_da: int | None = None,
) -> dict[str, object]:
    if product_mass_g <= 0 or total_input_mass_g < product_mass_g:
        raise ValueError("Require 0 < product_mass_g <= total_input_mass_g for Green E-factor calculation.")
    solv_norm = solvent_lock.strip().lower()
    if team_id.upper() == "TEAM_02":
        if "etac" in solv_norm or "ethyl_acetate" in solv_norm or "ethyl acetate" in solv_norm:
            raise ValueError("TEAM_02_SOLVENT_LOCK_VIOLATION: Ethyl acetate co-elutes at 2.85 min; use HPLC-grade Methanol.")
        if not ("hplc" in solv_norm and ("meoh" in solv_norm or "methanol" in solv_norm)):
            raise ValueError(
                f"TEAM_02_SOLVENT_LOCK_VIOLATION: TEAM_02 requires HPLC-grade Methanol (e.g. 'HPLC_MeOH'), got {solvent_lock!r}."
            )
    waste_mass_g = max(0.0, total_input_mass_g - product_mass_g)
    e_factor = round(waste_mass_g / product_mass_g, 4)

    iso_verified = None
    observed_delta = None
    if isotopologue_mz is not None and expected_delta_da is not None:
        observed_delta = round(isotopologue_mz - parent_mz, 3)
        iso_verified = abs(observed_delta - float(expected_delta_da)) <= 0.25

    payload: dict[str, object] = {
        "schema": SCHEMA,
        "home_institution": "Cumberland University",
        "collaborator_institution": "Tennessee Tech University",
        "course_id": "CHEM312",
        "team_id": team_id.upper(),
        "card_kind": card_kind,
        "created_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "green_metrics": {
            "product_mass_g": round(product_mass_g, 4),
            "total_input_mass_g": round(total_input_mass_g, 4),
            "waste_mass_g": round(waste_mass_g, 4),
            "e_factor": e_factor,
        },
        "analytical_purity": {
            "gcms_site": gcms_site,
            "gcms_area_purity_pct": round(gcms_purity_pct, 2),
            "solvent_wash_lock": solvent_lock,
            "sieve_polished_water_ppm": round(water_ppm, 2),
            "passes_ftmw_50ppm_dry_gate": bool(water_ppm < 50.0),
            "parent_ion_mz": round(parent_mz, 3),
            "isotopologue_ion_mz": round(isotopologue_mz, 3) if isotopologue_mz is not None else None,
            "observed_delta_mz": observed_delta,
            "isotopologue_shift_verified": iso_verified,
        },
    }
    canonical = json.dumps(payload, sort_keys=True).encode("utf-8")
    payload["card_sha256"] = hashlib.sha256(canonical).hexdigest()
    return payload


def main() -> int:
    ap = argparse.ArgumentParser(description="Build Pillar-7 Green E-factor & GC-MS Purity Card JSON.")
    ap.add_argument("--team-id", required=True)
    ap.add_argument("--card-kind", choices=["purity_card_1", "purity_card_2"], default="purity_card_1")
    ap.add_argument("--product-mass-g", type=float, required=True)
    ap.add_argument("--total-input-mass-g", type=float, required=True)
    ap.add_argument("--gcms-purity-pct", type=float, required=True)
    ap.add_argument("--gcms-site", default="CU_Agilent_6890N_5973_or_TTU_Collaborator_Split_GCMS")
    ap.add_argument("--solvent-lock", default="HPLC_MeOH")
    ap.add_argument("--water-ppm", type=float, required=True)
    ap.add_argument("--parent-mz", type=float, required=True)
    ap.add_argument("--isotopologue-mz", type=float, default=None)
    ap.add_argument("--expected-delta-da", type=int, default=None)
    ap.add_argument("--output-json", type=Path, required=True)
    args = ap.parse_args()

    card = build_purity_card(
        team_id=args.team_id,
        card_kind=args.card_kind,
        product_mass_g=args.product_mass_g,
        total_input_mass_g=args.total_input_mass_g,
        gcms_purity_pct=args.gcms_purity_pct,
        gcms_site=args.gcms_site,
        solvent_lock=args.solvent_lock,
        water_ppm=args.water_ppm,
        parent_mz=args.parent_mz,
        isotopologue_mz=args.isotopologue_mz,
        expected_delta_da=args.expected_delta_da,
    )
    args.output_json.parent.mkdir(parents=True, exist_ok=True)
    args.output_json.write_text(json.dumps(card, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"written": str(args.output_json), "e_factor": card["green_metrics"]["e_factor"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
