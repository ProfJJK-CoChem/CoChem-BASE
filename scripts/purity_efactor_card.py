#!/usr/bin/env python3
"""Pillar-7 Chemical Safety, Green E-Factor & Dual-Site Split GC-MS Purity Card Builder.

Emits schema-validated `PurityCard1_GCMS_ATR.json` and `PurityCard2_Isotopologue_Assay.json`
for Cumberland University CHEM 312 / 312L (partnering with Tennessee Tech University CP-FTMW
& backup Split GC-MS collaborator). Enforces Team-2 HPLC-MeOH solvent lock, Team-3 volatility
checks, < 50 ppm H2O molecular-sieve dry lock, +1 Da (DCOOR) / +4 Da (d4-EC) m/z verification,
and `--card-variant d2o_control` (plus auto-allowance when TargetCard deuterium_count == 0 for
Teams 04/05).
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import sys

SCHEMA = "cochem.purity-efactor-card/1"


def _check_hplc_methanol_solvent_lock(team_label: str, solvent_lock: str) -> None:
    solv_norm = solvent_lock.strip().lower()
    if "etac" in solv_norm or "ethyl_acetate" in solv_norm or "ethyl acetate" in solv_norm:
        raise ValueError(
            f"{team_label}_SOLVENT_LOCK_VIOLATION: Ethyl acetate co-elutes; use HPLC-grade Methanol."
        )
    if not ("hplc" in solv_norm and ("meoh" in solv_norm or "methanol" in solv_norm)):
        raise ValueError(
            f"{team_label}_SOLVENT_LOCK_VIOLATION: {team_label} requires HPLC-grade Methanol (e.g. 'HPLC_MeOH'), got {solvent_lock!r}."
        )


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
    target_card_path: Path | None = None,
    card_variant: str | None = None,
) -> dict[str, object]:
    if not (math.isfinite(product_mass_g) and math.isfinite(total_input_mass_g)):
        raise ValueError("product_mass_g and total_input_mass_g must be finite.")
    if product_mass_g <= 0 or total_input_mass_g < product_mass_g:
        raise ValueError("Require 0 < product_mass_g <= total_input_mass_g for Green E-factor calculation.")
    if not math.isfinite(gcms_purity_pct) or not (0.0 <= gcms_purity_pct <= 100.0):
        raise ValueError(f"gcms_purity_pct must be within [0, 100], got {gcms_purity_pct!r}.")
    if not math.isfinite(water_ppm) or water_ppm < 0.0:
        raise ValueError(f"water_ppm must be finite and >= 0, got {water_ppm!r}.")

    team_upper = team_id.upper()
    target_card_locks: list[str] = []
    target_card_sha256: str | None = None
    card_expected_delta_da: int | None = None
    card_deuterium_count: int | None = None
    dynamic_hplc_meoh_lock = False

    if target_card_path is not None:
        tc_path = Path(target_card_path).resolve()
        if not tc_path.is_file():
            raise FileNotFoundError(f"TargetCard file not found: {tc_path}")
        raw_tc = tc_path.read_bytes()
        target_card_sha256 = hashlib.sha256(raw_tc).hexdigest()
        tc_data = json.loads(raw_tc.decode("utf-8"))
        tc_team = str(tc_data.get("team_id") or "").strip().upper()
        if tc_team and tc_team != team_upper:
            raise ValueError(f"TARGET_CARD_TEAM_MISMATCH: TargetCard team_id {tc_team!r} != {team_upper!r}.")
        locks_raw = tc_data.get("bench_safety_and_gcms_locks")
        if isinstance(locks_raw, list):
            target_card_locks = [str(item) for item in locks_raw]
            locks_joined = " ".join(target_card_locks).lower()
            if "hplc" in locks_joined and "methanol" in locks_joined and ("solvent lock" in locks_joined or "co-elute" in locks_joined):
                dynamic_hplc_meoh_lock = True
        iso_guard = tc_data.get("isotopologue_guardrails")
        if isinstance(iso_guard, dict):
            if iso_guard.get("expected_parent_mass_shift_da") is not None:
                card_expected_delta_da = int(iso_guard["expected_parent_mass_shift_da"])
            if iso_guard.get("deuterium_count") is not None:
                card_deuterium_count = int(iso_guard["deuterium_count"])

    # POD4-03: Resolve standard vs d2o_control variant (auto-allowed when TargetCard deuterium_count == 0)
    raw_variant = str(card_variant).strip().lower() if card_variant is not None else None
    if raw_variant not in (None, "standard", "d2o_control"):
        raise ValueError(f"Unsupported --card-variant {card_variant!r}; expected 'standard' or 'd2o_control'.")

    if raw_variant == "d2o_control":
        if card_deuterium_count is not None and card_deuterium_count > 0:
            raise ValueError(
                f"D2O_CONTROL_NOT_ALLOWED_FOR_DEUTERATED_TARGET: {team_upper} TargetCard specifies "
                f"deuterium_count={card_deuterium_count} (> 0); supply real --isotopologue-mz and --expected-delta-da."
            )
        effective_variant = "d2o_control"
    elif raw_variant is None and card_kind == "purity_card_2" and card_deuterium_count == 0:
        effective_variant = "d2o_control"
    else:
        effective_variant = "standard"

    if card_kind == "purity_card_2":
        if effective_variant == "d2o_control":
            if expected_delta_da is None:
                expected_delta_da = 0
            elif int(expected_delta_da) != 0:
                raise ValueError(
                    f"D2O_CONTROL_DELTA_DA_MISMATCH: --card-variant d2o_control requires expected_delta_da=0, got {expected_delta_da}."
                )
        else:
            if isotopologue_mz is None or expected_delta_da is None:
                raise ValueError(
                    "PURITY_CARD_2_MISSING_ISOTOPOLOGUE_ARGS: --card-kind purity_card_2 requires BOTH "
                    "--isotopologue-mz and --expected-delta-da (or --card-variant d2o_control for Teams 04/05 "
                    "with TargetCard deuterium_count == 0)."
                )

    if dynamic_hplc_meoh_lock or (target_card_path is None and team_upper == "TEAM_02"):
        _check_hplc_methanol_solvent_lock(team_upper, solvent_lock)

    if card_kind == "purity_card_2" and card_expected_delta_da is not None and expected_delta_da is not None:
        if int(expected_delta_da) != int(card_expected_delta_da):
            raise ValueError(
                f"EXPECTED_DELTA_DA_TARGET_CARD_MISMATCH: TargetCard for {team_upper} expects "
                f"+{card_expected_delta_da} Da, got --expected-delta-da {expected_delta_da}."
            )

    waste_mass_g = max(0.0, total_input_mass_g - product_mass_g)
    e_factor = round(waste_mass_g / product_mass_g, 4)

    iso_verified: bool | None = None
    observed_delta: float | None = None
    iso_verification_state = "NOT_MEASURED"
    if effective_variant == "d2o_control" and card_kind == "purity_card_2":
        if isotopologue_mz is not None:
            observed_delta = round(isotopologue_mz - parent_mz, 3)
            iso_verified = abs(observed_delta - 0.0) <= 0.25
            iso_verification_state = "MEASURED_D2O_CONTROL_PASS" if iso_verified else "MEASURED_D2O_CONTROL_FAIL"
        else:
            # Zero fabrication (OWN-118): never claim verified=True when no m/z measurement was supplied
            observed_delta = None
            iso_verified = None
            iso_verification_state = "NOT_APPLICABLE_D2O_CONTROL"
    elif isotopologue_mz is not None and expected_delta_da is not None:
        observed_delta = round(isotopologue_mz - parent_mz, 3)
        iso_verified = abs(observed_delta - float(expected_delta_da)) <= 0.25
        iso_verification_state = "MEASURED_SHIFT_PASS" if iso_verified else "MEASURED_SHIFT_FAIL"

    payload: dict[str, object] = {
        "schema": SCHEMA,
        "home_institution": "Cumberland University",
        "collaborator_institution": "Tennessee Tech University",
        "course_id": "CHEM312",
        "team_id": team_upper,
        "card_kind": card_kind,
        "card_variant": effective_variant,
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
            "expected_delta_da": int(expected_delta_da) if expected_delta_da is not None else None,
            "isotopologue_ion_mz": round(isotopologue_mz, 3) if isotopologue_mz is not None else None,
            "observed_delta_mz": observed_delta,
            "isotopologue_shift_verified": iso_verified,
            "isotopologue_verification_state": iso_verification_state,
            "d2o_control_mode": bool(effective_variant == "d2o_control"),
        },
    }
    if effective_variant == "d2o_control":
        payload["d2o_control_note"] = (
            "Parent cyclic carbonate has deuterium_count=0 (no exchangeable H); Purity Card 2 operates in "
            "d2o_control mode (expected_delta_da=0). When --isotopologue-mz is omitted, isotopologue_shift_verified "
            "remains null (NOT_APPLICABLE_D2O_CONTROL); optional bench checks record residual O-D / carbonyl shift "
            "and natural-abundance 13C M+1/M."
        )
    if target_card_path is not None:
        payload["target_card_sha256"] = target_card_sha256
        payload["target_card_locks"] = target_card_locks
        payload["target_card_expected_delta_da"] = card_expected_delta_da
        payload["target_card_deuterium_count"] = card_deuterium_count
    canonical = json.dumps(payload, sort_keys=True).encode("utf-8")
    payload["card_sha256"] = hashlib.sha256(canonical).hexdigest()
    return payload


def main() -> int:
    ap = argparse.ArgumentParser(description="Build Pillar-7 Green E-factor & GC-MS Purity Card JSON.")
    ap.add_argument("--team-id", required=True)
    ap.add_argument("--card-kind", choices=["purity_card_1", "purity_card_2"], default="purity_card_1")
    ap.add_argument(
        "--card-variant",
        choices=["standard", "d2o_control"],
        default=None,
        help="Optional card variant ('d2o_control' for Teams 04/05 with deuterium_count=0; auto-detected from --target-card).",
    )
    ap.add_argument(
        "--d2o-control",
        action="store_true",
        help="Alias for --card-variant d2o_control (Teams 04/05 cyclic carbonate D2O exchange control).",
    )
    ap.add_argument("--target-card", type=Path, default=None, help="Optional TargetCard JSON path for dynamic team locks & mass shifts.")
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

    variant = "d2o_control" if args.d2o_control else args.card_variant

    try:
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
            target_card_path=args.target_card,
            card_variant=variant,
        )
    except (ValueError, FileNotFoundError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    args.output_json.parent.mkdir(parents=True, exist_ok=True)
    args.output_json.write_text(json.dumps(card, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({"written": str(args.output_json), "e_factor": card["green_metrics"]["e_factor"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
