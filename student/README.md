# CoChem Student CURE & Research Guides (`student/`)

Choose your course at **Cumberland University** (partnering with **Tennessee Tech University** external CP-FTMW microwave spectroscopy collaborators):

- **[CHEM 312L Organic Chemistry II Lab Step-by-Step Guide (`CHEM312L_STEP_BY_STEP_GUIDE.md`)](CHEM312L_STEP_BY_STEP_GUIDE.md)** — **Public Fork** (`CoChem-BASE`) using **GitHub Actions** + **GitHub Codespaces** for Milestones `M1`–`M4` (`CREST 3.0.2`, `AIMNet2`, `PySCF 2.14.0` Method Matrix v4, KK-ATR, Fermi deperturbation, 6-shard Barone GVPT2, `CoChem-KINETIC`, Kraitchman $|r_s|$, exact-quantum-`Q_rot` SPCAT, `FactLedger`).
- **[CHEM 490 Directed Research Step-by-Step Guide (`CHEM490_STEP_BY_STEP_GUIDE.md`)](CHEM490_STEP_BY_STEP_GUIDE.md)** — **Private Template** (`CoChem-[target]`) using **GitHub Codespaces** (`port 8866` Voilà + `PySCF 2.14.0`, `xTB`, `CREST 3.0.2`, `TOPOS`, `BENCH`, `TORQ`, `GEOM`, `SCRIBE`, `spfit`/`spcat`, optional `CoChem-SPYFY`) plus canonical `CCSD`/`CCSD(T)` & `ORCA 7.0.0` Student ↔ Professor Handoff.

> **Course Boundaries (CHEM 312L & CHEM 490):**
> - **Browser-First GitHub Codespaces & GitHub Actions:** Students copy `ProfJJK-CoChem/CoChem-BASE` into their own GitHub account (**Public Fork** named `CoChem-BASE` for CHEM 312L; **Private Template** named `CoChem-[target]` for CHEM 490) and run everything in **GitHub Actions** and **GitHub Codespaces** with zero local WSL/Python setup, zero external cloud GPU notebooks, zero `classroom50`, and zero personal ORCA/CFOUR licenses.
> - **Validated Method Matrix v4 DFT Defaults:** Open-engine workflows use **`B3LYP-D3BJ`** and **`r2SCAN-D4`** (geometry optimization & 6-shard GVPT2) plus **`wB97M-V`** / **`wB97X-V`** (VV10 nonlocal correlation for counterpoise BSSE and PCM reaction profiles; Guard G7 blocks VV10 + D3/D4 double-counting).
> - **Dynamic `CoChem-CURE` Course Loader & `CoChem-ORACLE`:** `CoChem-BASE` runs standalone by default and dynamically loads course profiles when you answer **Yes** to *"Is this a course?"* (`1 · Setup` or `python -m cochem_base.course_loader`). `CoChem-ORACLE` is the zero-LLM Student Data Auditing Model.

---

## 1. Dashboard & Codespace Start

1. Copy `ProfJJK-CoChem/CoChem-BASE` into your personal GitHub account (**Public Fork** named `CoChem-BASE` for CHEM 312L; **Private Template** named `CoChem-[target]` for CHEM 490).
2. Open a GitHub Codespace on `main` and wait **~10–15 minutes on a fresh Codespace (or ~30 seconds with Prebuilds; `< 5 seconds` warm resume via `devcontainer-setup-sentinel.json`)** for port **8866 (`CoChem Voilà dashboard`)** to launch automatically (`< 14 GB` slimmed disk footprint).
3. Your Codespace terminal automatically places `/home/vscode/CoChem_Artifacts/bin` and `/home/vscode/CoChem_Artifacts/ui-env/bin` first on `PATH`, so `python`, `python3`, `xtb`, `crest`, `spfit`, `spcat`, and all `cochem-*` CLIs run directly without manual environment activation.
4. Starter files (`AI_Usage_Log.md`, `targets/team_card.yaml`, `data/`, `results/`) are already present on Day 1. Standardized CHEM 312L ATR-FTIR resolution is **`0.5 cm^-1`**.

---

## 2. Active Canonical Course Workflows (`workflow_dispatch` Only)

Upload your `.xyz` structures into **`examples/student_inputs/`** (via GitHub Web UI **Add file → Upload files** or via `git push` from your Codespace terminal), then dispatch the exact workflow from your fork's **Actions** tab (4-thread CPU runners, zero automatic `push:` or `schedule:` triggers):

| Workflow | Scientific Purpose (Method Matrix v4) | Course Track |
| --- | --- | --- |
| `.github/workflows/student_project_setup.yml` | Optional private-track setup check (`request_id`); skipped on public forks. CHEM 312L Day-1 smoke test uses `student_conformers.yml` on `ethanol.xyz`. | `CHEM490` private check |
| `.github/workflows/student_conformers.yml` | M1 Multi-conformer (`< 4 kcal/mol`, saddle-excluded Boltzmann at `298.15 K`/`2.0 K`) `XYZ -> CREST 3.0.2 -> AIMNet2/MACE -> CPU PySCF` (`B3LYP-D3BJ`, `r2SCAN-D4`, `wB97M-V`, `wB97X-V`, `RHF`) + $A_e/B_e/C_e$ & dipole | `CHEM312` M1, `CHEM490` |
| `.github/workflows/04_crest_nci_dimer_bsse.yml` | M3 `CREST --nci` + `r2SCAN-D4` dimer optimization + `wB97M-V` (or `wB97X-V`) 3-leg Boys–Bernardi counterpoise BSSE + `pyscf.log` | `CHEM312` M3 (Weeks 10–11) |
| `.github/workflows/05_gvpt2_6shard_anharmonic.yml` | M3 Deterministic 6-shard (`0..5`, `timeout: 300 min/shard`, `4` threads) Barone GVPT2 (`B3LYP-D3BJ` / `r2SCAN-D4`) + Mills/Barone $\Delta B_{\text{vib}}$, $A_0/B_0/C_0$, Watson A/S quartic distortion | `CHEM312` M3 |
| `.github/workflows/06_aimnet2_neb_pyscf_rxn_profile.yml` | Week 10 NAS charge-aware `AIMNet2` CI-NEB + Sella TS + IRC + PySCF `DF-wB97M-V/def2-TZVPP` (VV10, Guard G7) + PCM (`CoChem-KINETIC`) | `CHEM312` Week 10 NAS (M3 draft → M4 synthesis) |
| `.github/workflows/07_spcat_8_18ghz_prediction.yml` | M4 Watson A-reduction JPL `calpgm` SPCAT 8–18 GHz CP-FTMW prediction (`T_rot = 2.0 K`, exact quantum asymmetric-top $Q_{\text{rot}}(T)$) + L1–L3 `FactLedger` | `CHEM312` M4, `CHEM490` |

### Codespace Analysis CLI Tools (`scripts/`)

| Script | Module | Purpose |
| --- | --- | --- |
| `scripts/kk_atr_correct.py` | M2 | Single-bounce diamond ATR-FTIR (`0.5 cm^-1`, `n_1 = 2.417`, `45 deg`) Kramers–Kronig phase retrieval and Fresnel inversion (`--input`/`--csv`, `--n-inf`, `--angle-deg`/`--angle`, `--n-crystal`/`--crystal`, `--output-csv`/`--out`, `--output-json`) |
| `scripts/fermi_deperturb.py` | M3 | Exact 2×2 secular matrix Martin Fermi resonance deperturbation (`nu_1^0`, `2*nu_2^0`, `|W|`, mixing angle `theta`) |
| `scripts/vdw_titration_diff.py` | M3 | 1:1 `monomer...H2O` / `monomer...CO2` C=O vibrational shift + Boys–Bernardi counterpoise BSSE report (`PENDING` for unmeasured ATR spectra) |
| `scripts/gvpt2_shard_runner.py` | M3 | Deterministic 6-shard (`0..5`) GVPT2 displacement planner (`plan`), shard runner (`run-shard`), and fail-closed aggregator (`aggregate`) |
| `scripts/kraitchman_rs.py` | M4 | Planar, 3D asymmetric, & symmetric-top Kraitchman single-substitution `|r_s|` coordinates with honest Costain imaginary-axis (`r_s^2 < 0` → `null`) reporting |
| `scripts/fact_ledger.py` | M4 | Cryptographic L1–L3 SHA-256 `FactLedger.json` / `FactLedger.md` builder and fail-closed `--verify` tamper checker |

---

## 3. Generalized Scientific Domain (`cochem.student-handoff/2`)

- **Elements (11):** `H`, `B`, `C`, `N`, `O`, `F`, `Si`, `P`, `S`, `Cl`, `Br`
- **Electronic state:** `charge` in `{-2, -1, 0, +1, +2}`, `multiplicity` in `{1, 2, 3}` (checked for electron-spin parity)
- **Size budgets:** `1..64` atoms per frame, `1..256` frames per trajectory
- **MLFF routing rule:** Charge-aware **`AIMNet2`** is mandatory whenever `charge != 0`, `multiplicity != 1`, or any heteroatom (`F`, `S`, `Cl`, `Br`, `P`, `Si`, `B`) is present. Neutral-only `MACE-OFF24` is permitted only for neutral singlet `H/C/N/O` molecules.
- **CPU PySCF refinement (Method Matrix v4):** `RHF`/`UHF`, `B3LYP-D3BJ`, `r2SCAN-D4`, `wB97M-V`, or `wB97X-V` (with VV10 nonlocal correlation and Guard G7 rejecting double-counted Grimme dispersion) with `STO-3G`, `def2-SVP`, `def2-TZVP`, or `def2-TZVPP`, optional `gas` / `pcm` / `ddcosmo` solvation, and optional harmonic frequency check (`frequencies: true` → `hessian_calculated`, `n_imaginary_modes`).
- **Home course & collaborator metadata:** Cumberland University (`CHEM 312 / 312L`, `CHEM 490`) with `"collaborator_institution": "Tennessee Tech University"`.

---

## 4. Plain-English Professor Handoff & Atomic Bundle Verification

Every workflow seals a portable `cochem.student-handoff/2` ZIP archive together with a `.zip.sha256` sidecar (if self-verification fails during `seal`, partial `.zip` / `.sha256` artifacts are atomically removed). Verify any `v1` or `v2` bundle inside your Codespace using only the Python standard library:

```bash
python student/handoff.py path/to/CoChem-bundle.zip --sidecar path/to/CoChem-bundle.zip.sha256 --stage ./received
```

- **What you submit:**
  1. Upload your Milestone PDF (with your clickable GitHub Actions Run URL, Commit SHA, `FactLedger` SHA-256, and `AI_Usage_Log.md`) to your **Canvas assignment**.
  2. For **`CHEM 312L`** high-level compute handoffs, your team's **Project Lead (`Seat L`)** runs `python scripts/lead_preflight_signoff.py` and uploads your verified zero-PII `cochem.student-handoff/2` `.zip` + `.sha256` archive (`<= 16 MiB`) by **Friday 17:00 CT** to your **Seat-L Linked Weekly Google Drive Folder (`TEAM_0X/W01..W15`)**. For **`CHEM 490`** private research handoffs, submit your verified zero-PII archive through the **CU FERPA Grading Portal** -> **Tab `5. CompChem Lab`**. *(Never place student names, emails, or Canvas IDs inside the `.zip`; `CHEM 311` stays strictly on GitHub Codespaces and GitHub Actions with no Cloud Pipeline submission.)*
- **What CoChem Pipeline 6.0.0 + your professor does with it:** Verifies your SHA-256 digests, scans the bundle inside an isolated zero-PII sandbox, and runs `ORCA 7.0.0 (CUDA 13)` / Colab GPU refinements on Cumberland University's department and cloud research compute (Track-A gas-phase FTMW VdW surfaces use canonical `CCSD(T)-F12/RI`, where `DLPNO-CCSD(T)` is strictly banned under Pipeline 6.0.0 EXIT 408; Track-B 20–40 atom covalent Week-10 NAS surfaces use Ruling `3b` `DLPNO-CCSD(T1)/TightPNO/2026 + CPS(6/7) + SMD`).
- **What comes back to you:** Graded Canvas rubric feedback plus your **`CoChem-ORACLE` verified return package** (`<handle>__VERIFIED_RETURN.zip`, `.sha256`, and HMAC receipt—ready to download directly from **Seat-L Linked Weekly Google Drive Folder (`TEAM_0X/W01..W15`, CHEM 312L) / CU FERPA Grading Portal -> Tab `5. CompChem Lab` (CHEM 490)**), alongside the Tennessee Tech University CP-FTMW spectroscopy collaborator's experimental rotational comparison for your report and poster.
