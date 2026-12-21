# CHEM 312L Step-by-Step Student Guide (Cumberland University)

Welcome to **CHEM 312 / 312L Organic Chemistry II Laboratory** at **Cumberland University** (Dr. Joshua J. Klaassen), partnering with **Tennessee Tech University** (external CP-FTMW microwave spectroscopy collaborator).

This is your **single end-to-end guide** from Day 1 through Milestone 4 (`M1`–`M4`). Every workflow name, folder path, input field, and Codespace terminal command below matches the live `CoChem-BASE` repository verbatim.

> **Course Boundaries (Read First):**
> - **Public Fork Required (Actions Quota Warning):** Every CHEM 312L student clicks **Fork** on [`ProfJJK-CoChem/CoChem-BASE`](https://github.com/ProfJJK-CoChem/CoChem-BASE), keeps visibility **Public**, and keeps the repository name **`CoChem-BASE`**. Public forks get unlimited free GitHub Actions minutes and are required by **M1 Rubric C4**. Do **not** create a private repo for CHEM 312L: GitHub Free limits private repositories to **2,000 runner-minutes/month**, and a single 10-atom 6-shard GVPT2 run (`05_gvpt2_6shard_anharmonic.yml`) consumes **~310 runner-minutes** (~15.5% of the monthly private quota; plus ~41 runner-min for BSSE and ~81 runner-min for Week 10 NAS).
> - **100% Browser GitHub Actions + GitHub Codespaces (Zero Local Installs, Zero Licenses):** CHEM 312L runs entirely in your personal GitHub account using **GitHub Actions** (4-thread CPU runners) and **GitHub Codespaces** with open-source engines only (`PySCF 2.14.0`, `xTB`, `CREST 3.0.2`, `AIMNet2`, `CoChem-KINETIC`, `calpgm spcat/spfit`). Students never install local Python/WSL, never touch external cloud GPU notebooks, never use licensed programs (`ORCA`/`CFOUR`), and never enter API tokens.
> - **Validated Method Matrix v4 DFT Defaults:** Use **`B3LYP-D3BJ`** or **`r2SCAN-D4`** for geometry optimizations and 6-shard Barone GVPT2 (`timeout: 300 min/shard`, `OMP_NUM_THREADS=4`), and **`wB97M-V`** / **`wB97X-V`** (range-separated hybrid DFT with VV10 nonlocal correlation; Guard G7 blocks VV10 + D3/D4 double-counting) for 3-leg counterpoise BSSE and PCM reaction barrier single points.
> - **Canvas (Milestone PDFs) + Seat-L Weekly Friday Google Drive Intake (`W01`–`W15`, Zero-PII Calculation Bundles & Agent Coaching Cards):** Every Milestone PDF (`M1`–`M4`) goes to your **Canvas** assignment, and your verified zero-PII `cochem.student-handoff/2` `.zip` calculation bundles (`<= 16 MiB`) and `CoChem-ORACLE` verified return downloads go through **Seat-L Linked Weekly Google Drive Folder (`TEAM_0X/W01..W15`)** (`CoChem-ORACLE` zero-LLM Student Data Auditing Model checks provenance digests).
> - **Standardized Lab Conventions:** Nicolet iS50 diamond ATR-FTIR spectra are recorded at **`0.5 cm^-1` resolution** (`n_1 = 2.417`, `45.0 deg`). Your AI disclosure log is **`AI_Usage_Log.md`** (starter template already committed at the root of your fork).

---

## Plain-English Organic Chemistry 2 Professor Handoff Box (Seat-L Linked Weekly Google Drive Folder (`TEAM_0X/W01..W15`))

- **What you submit:**
  1. Upload your Milestone PDF (with your clickable public-fork GitHub Actions Run URL, Commit SHA, `FactLedger` SHA-256, and `AI_Usage_Log.md`) to your **Canvas assignment**.
  2. Your team's **Project Lead (`Seat L`)** runs `python scripts/lead_preflight_signoff.py` (verifying your `targets/TEAM_0X_TargetCard.json` guardrails and distinct 8-pillar teammate Git commit SHAs) and uploads the zero-PII `TEAM_0X_W<NN>_<sha8>.zip` + `.sha256` bundle by **Friday 17:00 CT** to your team's linked Google Drive intake folder. *(Never put student names, emails, or Canvas IDs inside the `.zip`.)*
- **What CoChem Pipeline 6.0.0 + your professor does with it (in Organic Chemistry 2 terms):** Verifies your SHA-256 hashes, scans your bundle in an isolated zero-PII sandbox, and runs high-precision canonical coupled-cluster calculations (Track-A gas-phase FTMW VdW surfaces use canonical `CCSD(T)-F12/RI` where `DLPNO-CCSD(T)` remains strictly banned under EXIT 408; Track-B 20–40 atom covalent NAS reaction surfaces use Ruling `3b` `DLPNO-CCSD(T1)/TightPNO/2026 + CPS(6/7) + SMD`) and `ORCA 7.0.0` (CUDA 13) / Colab GPU refinements on Cumberland's department and cloud research compute using your verified 3D structures to pin down subtle hydrogen-bond strengths, exact transition-state barrier heights, and microwave rotational constants too demanding for free classroom runners.
- **What comes back to your team:** Graded Canvas rubric feedback, your **`CoChem-ORACLE` verified return package** (`<handle>__VERIFIED_RETURN.zip`, `.sha256`, and HMAC receipt—available to download directly in **Seat-L Linked Weekly Google Drive Folder (`TEAM_0X/W01..W15`)** for every team member), the unblinded Week 12 research-grade reference key, and the Tennessee Tech University CP-FTMW spectroscopy collaborator's experimental rotational comparison for your M3/M4 report and poster.

---

## Stage 0 — Day-1 Setup (10 Minutes)

### Step 1: Fork `CoChem-BASE` as a Public Repository

1. Sign in to your personal [GitHub](https://github.com/) account.
2. Open [`ProfJJK-CoChem/CoChem-BASE`](https://github.com/ProfJJK-CoChem/CoChem-BASE).
3. Click **Fork** near the top right.
4. Keep **Owner** set to your personal username, keep **Repository name** as **`CoChem-BASE`**, and keep visibility **Public**. Click **Create fork**.
5. Open your fork's **Actions** tab and click **I understand my workflows, go ahead and enable them** (GitHub asks once on new forks).

### Step 2: Run Your Day-1 Smoke Test on GitHub Actions

1. On your public fork, click **Actions** → select **`Student conformers (CREST 3.0.2, AIMNet2/MACE, CPU PySCF)`** (`student_conformers.yml`) in the left sidebar.
2. Click **Run workflow** → leave the default **`xyz: ethanol.xyz`**, **`method: B3LYP-D3BJ`**, **`basis: def2-SVP`**, check **`frequencies: true`**, and keep `course_id: CHEM312` → click the green **Run workflow** button (~6 minutes on GitHub's 4-core runner).
3. Wait for the green checkmark, open the completed run, and download the `CoChem-student-handoff-v2` artifact ZIP (contains your inner `.zip` and `.zip.sha256` sidecar, `boltzmann_summary.json`, `pyscf.json`, and `pyscf.log`).

*(Note: `student_project_setup.yml` in the Actions sidebar is an optional private-track setup diagnostic for CHEM 490 repositories and is skipped on public forks—use `student_conformers.yml` on `ethanol.xyz` for your CHEM 312L Day-1 smoke test.)*

### Step 3: Open Your Personal GitHub Codespace (for Local Analysis & Dashboard)

1. On your public fork's home page, click the green **Code** button → **Codespaces** tab → **Create codespace on main**.
2. Wait **~10–15 minutes on a fresh Codespace (measured: `12.85 min` cold boot; `< 5 seconds` on warm resume via `devcontainer-setup-sentinel.json`)** while `PySCF`, `xTB`, `CREST 3.0.2`, `TOPOS`, `TORQ`, and `spcat`/`spfit` finish preparing (`< 14 GB` slimmed storage). Port **8866 (`CoChem Voilà dashboard`)** opens automatically when ready; on Tab **`1 · Setup`**, select **Yes** to *"Is this a course?"* and choose **`CHEM312`** (or run `cochem-cli course-setup --course CHEM312` in the Codespace terminal) to load your `CoChem-CURE` course profile.
3. Starter folders and templates are already committed in your fork on Day 1:
   - `AI_Usage_Log.md` — Fill in as you complete `M1`–`M4`.
   - `targets/team_card.yaml` — Record your team's assigned molecule, dimer, and reaction inputs.
   - `data/` — Place your wet-lab Nicolet iS50 ATR-FTIR `.csv` files here.
   - `results/` — Save all local Codespace script outputs (`.csv`, `.json`, `.md`, `FactLedger.*`) here.
4. Your Codespace terminal automatically puts `/home/vscode/CoChem_Artifacts/bin` and `/home/vscode/CoChem_Artifacts/ui-env/bin` first on `PATH`, so `python`, `python3`, `xtb`, `crest`, `spcat`, and `cochem-cli` are ready immediately with zero manual `venv` activation.
5. **Always stop your Codespace when finished:** open [github.com/codespaces](https://github.com/codespaces), click **`...`** next to your Codespace, and choose **Stop codespace**. (Stopping a Codespace does not cancel a running GitHub Actions job.)

---

## How to Upload `.xyz` Molecules to Your Fork (Required Before Running Workflows)

All GitHub Actions course workflows read your starting structures from **`examples/student_inputs/`** in your public fork. Use **either** Option A (zero terminal) or Option B (Codespace terminal):

### Option A — GitHub Web UI (Click-by-Click, Zero Terminal)

1. Open your public fork (`https://github.com/<your-username>/CoChem-BASE`) in your browser.
2. Click the **`examples`** folder, then click **`student_inputs`**.
3. Click **Add file** → **Upload files** near the top right.
4. Drag and drop your `.xyz` file (for example, `hcooh_start.xyz` or `hcooh_water_dimer.xyz`) into the upload box.
   - For a Week 10 NAS reaction folder (e.g., `hcof_fluoride_rxn/` containing `reactant.xyz` and `product.xyz`), drag the entire folder into the upload box so it appears at `examples/student_inputs/hcof_fluoride_rxn/reactant.xyz` and `product.xyz`.
5. Scroll down, enter a short commit message (e.g., `Add HCOOH starting geometry`), leave **Commit directly to the `main` branch** selected, and click **Commit changes**.

### Option B — Codespace Terminal

```bash
# Single monomer or dimer .xyz file:
cp my_molecule.xyz examples/student_inputs/
git add examples/student_inputs/my_molecule.xyz
git commit -m "Add molecule"
git push

# Week 10 NAS reaction folder (reactant.xyz + product.xyz):
mkdir -p examples/student_inputs/my_rxn
cp reactant.xyz product.xyz examples/student_inputs/my_rxn/
git add examples/student_inputs/my_rxn/
git commit -m "Add NAS reaction inputs"
git push
```

---

## Exact Canonical Course Workflows (GitHub Actions Tab)

All course workflows are strictly manual **`workflow_dispatch`** (zero automatic `push` triggers, zero scheduled crons) running on 4-thread CPU runners (`OMP_NUM_THREADS=4`). Open your fork's **Actions** tab, pick the exact workflow filename below, click **Run workflow**, and fill in these exact inputs:

| # | Milestone / Timing | Exact Workflow Filename | Exact `workflow_dispatch` Inputs to Fill In | Typical Wall Time (Measured Anchors) |
| --- | --- | --- | --- | --- |
| 1 | Day-1 Optional Diagnostic | `student_project_setup.yml` | Private-track / instructor setup check (`request_id`); **skipped on public forks**. CHEM 312L Day-1 smoke test uses `student_conformers.yml` with `xyz: ethanol.xyz`. | N/A on public fork |
| 2 | **M1** (Weeks 1–4) | `student_conformers.yml` | `xyz`: filename in `examples/student_inputs/`, `charge`: `'0'` (or `'-1'`, etc.), `multiplicity`: `'1'`, `mlff`: `auto`, `method`: `B3LYP-D3BJ` (or `r2SCAN-D4`, `wB97M-V`, `wB97X-V`, `RHF`), `basis`: `def2-SVP` (or `def2-TZVP`), `solvation`: `gas`, **`frequencies`: `true`** (auto-escapes imaginary-mode saddle points via `±0.10 Å` displacement + re-opt, excludes remaining saddles from Boltzmann populations at `298.15 K` / `2.0 K`, and reports $A_e, B_e, C_e$ + dipole), `energy_window_kcal`: `'4.0'`, `max_refine`: `'5'` (cap `1–25`), `course_id`: `CHEM312`, `target_continuation`: `workstation`. | `~6 min` (`ethanol`, `def2-SVP`, 4 confs); **`~18.2 min`** (measured 10-atom EC `def2-TZVP` incl. saddle escape); `~25–95 min` for flexible 11–15 atom multi-conformer ensembles |
| 3 | **M3** (Weeks 10–11 Dimer NCI & BSSE) | `04_crest_nci_dimer_bsse.yml` | `xyz`: dimer filename in `examples/student_inputs/` (e.g., `ec_water_dimer.xyz`), **`monomer_a_atoms`**: leading atom count for monomer A (e.g., `'10'` for `EC···H2O`), `charge`: `'0'`, `multiplicity`: `'1'`, `monomer_a_charge`: `'0'`, `monomer_b_charge`: `'0'`, **`opt_method`**: `r2SCAN-D4` (dimer optimization), **`method`**: `wB97M-V` (or `wB97X-V`, 3-leg counterpoise BSSE + `pyscf.log`), `basis`: `def2-TZVP`, `solvation`: `gas`, `course_id`: `CHEM312`. | `~6 min` (6-atom water dimer); **`~40.7 min`** (measured 13-atom `EC···H2O`); `~60–180 min` for 15–25 atom 1:1 complexes |
| 4 | **M3** (Weeks 7–9 Anharmonic IR & $\Delta B_{\text{vib}}$) | `05_gvpt2_6shard_anharmonic.yml` | `xyz`: monomer filename in `examples/student_inputs/`, `charge`: `'0'`, `multiplicity`: `'1'`, `method`: `B3LYP-D3BJ` (or `r2SCAN-D4`), `basis`: `def2-SVP` (or `def2-TZVP`), `solvation`: `gas`, **`pre_optimize`: `true`**, `step_size`: `'0.01'`, `course_id`: `CHEM312`. Runs 6 parallel shards (`0..5`, `timeout: 300 min/shard`, `4` threads) and aggregates anharmonic Barone GVPT2 frequencies + Mills/Barone $\Delta B_{\text{vib}}$, $A_0/B_0/C_0$, and Watson A/S quartic centrifugal distortion. | `~9 min` (`ethanol`, `def2-SVP`); **`~67.6 min` wall / `~309.5` runner-min** (measured 10-atom EC, `def2-TZVP`, 4 threads); use `def2-SVP` (`~15–45 min/shard`) or workstation handoff for 15–25 atom targets |
| 5 | **Week 10 NAS** (M3 draft → **M4** synthesis) | `06_aimnet2_neb_pyscf_rxn_profile.yml` | `input_dir`: `examples/student_inputs/chem312_team4_rxn` (or your folder with `reactant.xyz` + `product.xyz` or `R.xyz`/`Int_tet.xyz`/`P.xyz`), `input_name`: `auto`, **`charge`**: `'-1'` (for anionic NAS) or `'0'`, **`multiplicity`**: `'1'`, `solvent_name`: `acetonitrile` (or `water`), `temp_k`: `'298.15'`, `dft_basis`: `def2-TZVPP` (Method Matrix v4 `DF-wB97M-V` + VV10 + PCM, Guard G7 verified), `stage`: `all`, `course_id`: `CHEM312`. | **`~81 min`** (measured 15-atom `C4H7O4-` 5-point `DF-wB97M-V/def2-TZVPP` + PCM) |
| 6 | **M4** (Weeks 12–15 Rotational Prediction) | `07_spcat_8_18ghz_prediction.yml` | `xyz`: **MUST match your M1/M3 monomer** in `examples/student_inputs/` (replace default `ethanol.xyz`!), `charge`: `'0'`, `multiplicity`: `'1'`, **`a_mhz`**, **`b_mhz`**, **`c_mhz`** (from your M3 GVPT2 $B_0$ output), **`mu_a`**, **`mu_b`**, **`mu_c`** (from your M1 `pyscf.json` principal dipole), optional Watson A-reduction quartic distortion (`dj_khz`..`d2_khz` from M3 GVPT2), `t_rot_k`: `'2.0'`, `freq_min_ghz`: `'8.0'`, `freq_max_ghz`: `'18.0'`, `constant_type`: `B0`, `course_id`: `CHEM312`. Computes exact quantum asymmetric-top $Q_{\text{rot}}(T)$ automatically. | **`~0.7 min`** (rigid-rotor diagonalization; `< 20 min` physically expected) |

*(Note on M3/M4 placement of Week 10 NAS: `06_aimnet2_neb_pyscf_rxn_profile.yml` is dispatched during Week 10 for your initial M3 reaction-profile draft and synthesized into your final M4 dossier and poster. CHEM 312L uses PySCF Boys–Bernardi counterpoise BSSE in `04_crest_nci_dimer_bsse.yml`—there is no PSI4 SAPT0 step.)*

### Realistic Weekly Time & Actions Runner-Minute Budget (10-Atom Anchor vs. 15–25 Atom Complexes)

Launch heavy Actions workflows asynchronously outside the 2.9-hour Tuesday lab block. On a **Public Fork**, Actions runner-minutes are free and unlimited; the runner-minute column below shows why a **Private repo** (`2,000` free runner-min/month) will exhaust its quota rapidly during M3/Week 10:

| Milestone / Stage | 10-Atom Benchmark (Measured Anchor, 4-Thread Runner) | 15–25 Atom Real Study Complex (Projected) | Actions Runner-Min (10-At / 15–25 At) | `< 20 min` Physical Note |
| --- | --- | --- | --- | --- |
| **W1–W3 Setup & Smoke** | `12.85 min` fresh Codespace cold boot; `6.0 min` `ethanol` smoke (`def2-SVP`) | Same (`< 5 s` warm Codespace resume) | `~6` / `~6` | Small 9-atom `def2-SVP` benchmark (`nao=72`). |
| **M1 Conformers (`student_conformers.yml`)** | **`18.15 min`** (`ethylene_carbonate`, `def2-TZVP`, 1 conf + saddle escape) | `25–95 min` (3–5 flexible conformers at `def2-TZVP`) | `~18` / `~25–95` | 10-atom single-conformer EC + 1 saddle-escape attempt legitimately finishes in `18.2 min`. |
| **M3 6-Shard GVPT2 (`05_gvpt2_6shard_anharmonic.yml`)** | **`67.55 min` wall** (`47–58 min/shard`, `def2-TZVP`) | **`def2-TZVP` exceeds 300/360-min shard cap** → use **`def2-SVP` (`~15–45 min/shard`)** or workstation handoff | **`~309.5`** / `~90–270` (`def2-SVP`) | Heavy parallel compute (`> 20 min`). |
| **M3 Dimer BSSE (`04_crest_nci_dimer_bsse.yml`)** | **`40.72 min`** (13-atom `EC···H2O`, `r2SCAN-D4` opt + `wB97M-V/def2-TZVP`) | `60–180 min` (15–25 atom 1:1 heterodimer) | `~40.7` / `~60–180` | Heavy DFT opt + 3-leg CP BSSE (`> 20 min`). |
| **W10 NAS Profile (`06_aimnet2_neb_pyscf_rxn_profile.yml`)** | **`81.03 min`** (15-atom `C4H7O4-`, `DF-wB97M-V/def2-TZVPP` + PCM) | `90–170 min` (keep targets `<= 20` atoms for 180-min cap) | `~81.0` / `~90–170` | Heavy 5-point VV10+PCM DFT (`> 20 min`). |
| **M4 SPCAT (`07_spcat_8_18ghz_prediction.yml`)** | **`0.68 min`** (EC `B_0`, 45 lines in `8–18 GHz`) | `~0.7–1.5 min` (any asymmetric top) | `~0.7` / `~1` | Pure rotational Hamiltonian diagonalization (`< 1 s` compute + `calpgm` compile). |

---

## Codespace Terminal CLI Cheat-Sheet (All 6 Analysis Scripts)

Run these commands directly inside your **GitHub Codespace terminal** (`python` already points to `/home/vscode/CoChem_Artifacts/ui-env/bin/python`). Every command below uses real script names and verified flags.

### 1. M2 — Kramers–Kronig ATR-FTIR Correction (`scripts/kk_atr_correct.py`)

Corrects optical red-shifts in single-bounce diamond ATR-FTIR spectra (`0.5 cm^-1` resolution, `n_1 = 2.417`, `45.0 deg`):

```bash
python scripts/kk_atr_correct.py \
  --input data/nicolet_is50_hcooh_atr.csv \
  --n-inf 1.3714 \
  --angle-deg 45.0 \
  --n-crystal 2.417 \
  --output-csv results/hcooh_kk.csv \
  --output-json results/hcooh_kk.json
```

*(Backward-compatible shorthand aliases `--csv`, `--angle`, `--crystal diamond` (`diamond`/`znse`/`ge`), and `--out` are also accepted and produce identical output.)*

### 2. M3 — 2×2 Martin Fermi Resonance Deperturbation (`scripts/fermi_deperturb.py`)

Recovers unperturbed $\nu_1^0$, dark overtone $2\nu_2^0$, coupling $|W|$, and mixing angle $\theta$ from an observed Fermi doublet:

```bash
python scripts/fermi_deperturb.py \
  --nu-plus 1742.0 \
  --nu-minus 1712.0 \
  --intensity-ratio 0.65 \
  --label HCOOH_CO_dyad \
  --output-json results/fermi_dyad.json \
  --output-md results/fermi_dyad.md
```

### 3. M3 — 1:1 Complexation Shift & Counterpoise BSSE Analyzer (`scripts/vdw_titration_diff.py`)

Combines monomer harmonic IR JSON, `bsse_counterpoise.json` from `04_crest_nci_dimer_bsse.yml`, and optional dimer harmonic IR JSON or experimental ATR CSVs (unmeasured or omitted slots are honestly marked `PENDING`):

```bash
python scripts/vdw_titration_diff.py \
  --complex-label "HCOOH...H2O" \
  --monomer-json results/monomer_ir.json \
  --bsse-json results/bsse_counterpoise.json \
  --output-csv results/vdw_diff.csv \
  --output-md results/vdw_diff.md \
  --output-json results/vdw_diff.json
```

*(Note: `--dimer-json results/dimer_ir.json` is optional if you also run a separate dimer frequency calculation—`04_crest_nci_dimer_bsse.yml` emits `bsse_counterpoise.json` without a dimer Hessian. Add `--exp-monomer-csv data/monomer_atr.csv --exp-complex-csv data/complex_atr.csv --kk-correct` once experimental titration spectra are collected.)*

### 4. M3 — 6-Shard Barone GVPT2 Planner, Shard Runner & Aggregator (`scripts/gvpt2_shard_runner.py`)

Used automatically inside `05_gvpt2_6shard_anharmonic.yml`, or inside your Codespace terminal to inspect/aggregate downloaded shard JSONs:

```bash
# Plan K=6 displaced-geometry shards:
python scripts/gvpt2_shard_runner.py plan \
  --xyz examples/student_inputs/ethanol.xyz \
  --output-dir results/gvpt2_plan \
  --n-shards 6 \
  --step-size 0.01

# Run a single shard (shard_id in 0..5):
python scripts/gvpt2_shard_runner.py run-shard \
  --plan results/gvpt2_plan/gvpt2_plan.json \
  --shard-id 0 \
  --output-dir results/gvpt2_shards \
  --method B3LYP-D3BJ \
  --basis def2-SVP

# Aggregate all 6 shards into gvpt2_shard_manifest.json (fail-closed if any shard is missing):
python scripts/gvpt2_shard_runner.py aggregate \
  --plan results/gvpt2_plan/gvpt2_plan.json \
  --shards-dir results/gvpt2_shards \
  --output-dir results/gvpt2_out
```

### 5. M4 — Kraitchman Single-Substitution $|r_s|$ Coordinates (`scripts/kraitchman_rs.py`)

Computes planar or 3D rigid-rotor substitution coordinates $|a|, |b|, |c|$ from parent vs. singly-substituted isotopologue rotational constants ($A, B, C$ in MHz). Costain imaginary coordinates ($r_s^2 < 0$) are flagged honestly (`imaginary: true`, `abs_rs_angstrom: null`):

```bash
# From JSON files (containing a_mhz/b_mhz/c_mhz and optional molecular_mass_amu):
python scripts/kraitchman_rs.py \
  --parent results/parent_rot.json \
  --iso results/iso_rot.json \
  --parent-mass-amu 46.005479 \
  --delta-mass-amu 1.006277 \
  --mode nonplanar \
  --output-json results/kraitchman_rs.json \
  --output-md results/kraitchman_rs.md

# Or directly from CLI rotational constants (A B C in MHz):
python scripts/kraitchman_rs.py \
  --parent-abc 77512.23 12055.11 10416.12 \
  --iso-abc 75900.10 11680.45 10112.88 \
  --parent-mass-amu 46.005479 \
  --delta-mass-amu 1.006277 \
  --mode planar \
  --output-json results/kraitchman_rs.json \
  --output-md results/kraitchman_rs.md
```

### 6. M4 — Cryptographic L1–L3 Provenance Ledger (`scripts/fact_ledger.py`) & Handoff Verification (`student/handoff.py`)

Hashes every primary (`L1`) and derived (`L2`) artifact into a tamper-evident `FactLedger.json` and `FactLedger.md`, then verifies all digests fail-closed before uploading to Canvas:

```bash
# Build FactLedger.json and FactLedger.md:
python scripts/fact_ledger.py \
  --artifacts results/hcooh_kk.json results/fermi_dyad.json results/kraitchman_rs.json \
  --output-json results/FactLedger.json \
  --output-md results/FactLedger.md

# Verify fail-closed (must print "verified": true):
python scripts/fact_ledger.py --verify results/FactLedger.json

# Verify your downloaded GitHub Actions cochem.student-handoff/2 ZIP + .sha256 sidecar:
python student/handoff.py path/to/CoChem-bundle.zip \
  --sidecar path/to/CoChem-bundle.zip.sha256 \
  --stage ./received
```

---

## Pre-Submission Checklist (Every Milestone `M1`–`M4`)

1. Public fork URL (`https://github.com/<your-username>/CoChem-BASE`) is **Public** and clickable.
2. GitHub Actions Run URL and Commit SHA are pasted into your Milestone PDF.
3. `python scripts/fact_ledger.py --verify results/FactLedger.json` prints `"verified": true`.
4. `python student/handoff.py bundle.zip --sidecar bundle.zip.sha256 --stage ./received` exits `0`.
5. `AI_Usage_Log.md` is updated, committed, and attached/included.
6. Milestone PDF is uploaded to your **Canvas** assignment, and your verified zero-PII `.zip` calculation bundle (`<= 16 MiB`) is uploaded to **Seat-L Linked Weekly Google Drive Folder (`TEAM_0X/W01..W15`)** under your assigned lab team (where you will also download your `CoChem-ORACLE` verified return package).
7. Your GitHub Codespace is **stopped** at [github.com/codespaces](https://github.com/codespaces).

---

## Seat-L Project Lead, Weekly 8-Pillar Role Rotation & Friday Google Drive Checkpoints (`W01`–`W15`)

1. **Group Project Lead (`Seat L` — Fixed All Semester, Ruling `6a`):** Selected in Week 1 by merit application (`10%` Leadership/Cross-Pillar Integration rubric component; first-student co-author priority on Track-A FTMW + anchor co-author seat on Track-B Paper B1/B2). `Seat L` tutors rotating teammates, verifies cross-pillar bridges ($\Delta\nu_{\text{C=O}} \leftrightarrow k_\sigma$ and `rxn_export_v1` `TS1`/`TS2` modes), and holds the **sole check-off and Friday `17:00 CT` Google Drive upload seat** (`scripts/lead_preflight_signoff.py`).
2. **Weekly All-Hands 8-Pillar Rotation (Weeks 2–13):** Every student rotates across all 8 pillars (2 paired pillars per 2-week block): **(1)** Synthesis & Isotopologues, **(2)** Purification & `< 50 ppm` $\text{H}_2\text{O}$ Polishing, **(3)** Spectroscopy & Split GC-MS Metrology (CU or TTU contingency), **(4)** Literature & Benchmarks, **(5)** Computational Chemistry, **(6)** Scientific Writing, **(7)** Chemical Safety, Green E-Factor & Sample-Chain QA (`scripts/purity_efactor_card.py`), and **(8)** Data Provenance & Zenodo/Zotero Open-Data Packaging (`scripts/stage_si_archive_candidate.py`).
3. **Two-Tier Target Guardrails (`targets/TEAM_01..06_TargetCard.json`):** Check your assigned `TEAM_0X_TargetCard.json` before running workflows so your molecular formula, formal charge $Q$, multiplicity $2S+1$, isotopic site (`+1 Da` `DCOOR` on Teams 1–3; `+4 Da` $d_4$-EC on Team 6), and Week-10 NAS reacting atom-pair indices match 100%.
4. **Coaching Weeks vs. Compute-Trigger Weeks:** Every Friday drop returns an automated zero-PII `TEAM_0X_W<NN>_FEEDBACK.md` Coaching Card (`G0`–`G5` pre-flight check). Passing bundles on **`W03` (`M1`)**, **`W07` (`M2`/`GVPT2`)**, **`W10`–`W11` (`M3` + `rxn_export_v1`)**, and **`W13`–`W14` (`M4` SPCAT + Zenodo SI Candidate)** automatically trigger CoChem Pipeline 6.0.0 (`PW-04` 4-Tier Colab GPU + `PW-06` AETHERDESK / `PW-05` Ruling `4c` Spot Pool) and emit offline `PW-12` Canvas Gradebook CSV scores.
5. **ICMJE Co-Authorship & 7-Day Dual-Channel Revision SLA + Zenodo/Zotero Archival:** Optional post-semester journal co-authorship requires all 4 ICMJE criteria plus the Week-14 offline opt-in contract (personal non-`.edu` email + SMS cell phone + ORCID iD, **7-calendar-day** response SLA with a **10-day** Finals/Dec-holiday buffer; unresponsiveness converts credit to a named CRediT Acknowledgement prior to submission). Final audited datasets are compressed and archived to **Zenodo** (permanent `10.5281/zenodo.*` DOI) and synced into the **CoChem Zotero Group Library**.

```bash
# Pillar 7: Build Purity Card 1/2 & Green E-Factor JSON
python scripts/purity_efactor_card.py \
  --team-id TEAM_02 \
  --card-kind purity_card_1 \
  --product-mass-g 0.385 \
  --total-input-mass-g 1.420 \
  --gcms-purity-pct 98.7 \
  --gcms-site CU_or_TTU_Split_GCMS \
  --solvent-lock HPLC_MeOH \
  --water-ppm 38.0 \
  --parent-mz 110.0 \
  --output-json results/PurityCard1_GCMS_ATR.json

# Pillar 8 (Week 14): Stage Zenodo/Zotero SI Release Candidate
python scripts/stage_si_archive_candidate.py \
  --team-id TEAM_02 \
  --results-dir results \
  --fact-ledger results/FactLedger.json \
  --output-dir results/si_release_candidate_v1

# Seat L (Every Friday by 17:00 CT): Verify TargetCard + 8-Pillar Commits & Seal Weekly Bundle
python scripts/lead_preflight_signoff.py \
  --team-id TEAM_02 \
  --week-id W10 \
  --target-card targets/TEAM_02_TargetCard.json \
  --bundle-zip results/CoChem-bundle.zip \
  --pillar-commit PILLAR-5-COMPUTATIONAL=0b2947a62f4dead2c2ccb1a3d90054d364291e37 \
  --pillar-commit PILLAR-8-PROVENANCE-ARCHIVAL=356a34a20963e1df19bc3a37de699d71882afd27 \
  --output-dir results/weekly_drive_ready
```
