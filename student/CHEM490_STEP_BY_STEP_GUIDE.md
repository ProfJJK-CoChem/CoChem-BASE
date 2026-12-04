# CHEM 490 Directed Research — Step-by-Step Student Guide (Cumberland University)

Welcome to **CHEM 490 Directed Research in Computational Chemistry** at **Cumberland University** (Dr. Joshua J. Klaassen), partnering with **Tennessee Tech University** (external CP-FTMW / GruLab SURF microwave spectroscopy collaborator).

This is your **single end-to-end guide** for Weeks 1–16 of CHEM 490. Every repository step, browser button label, workflow name, and Codespace terminal command below matches the live `CoChem-BASE` repository and your GitHub Codespace environment verbatim.

> **Course Boundaries (Read First):**
> - **Private Template Repository:** Click **Use this template → Create a new repository** on [`ProfJJK-CoChem/CoChem-BASE`](https://github.com/ProfJJK-CoChem/CoChem-BASE), set visibility to **Private**, and name your project **`CoChem-[target]`** (for example, `CoChem-h2o-hf`).
> - **Browser-Only GitHub Codespaces & GitHub Actions (Zero Local WSL/Python Required):** Everything runs in your browser via **GitHub Codespaces** (`basicLinux32gb` — `2-core / 8 GB RAM / 32 GB disk`; **`~12.85–20.04 minutes`** on a fresh cold boot [`12.85 min` slimmed post-fix; up to `20.04 min` on unslimmed/slow runners], `~30 seconds` when Prebuilds are enabled, `< 5 seconds` warm resume via `devcontainer-setup-sentinel.json` and `_dashboard_already_ready()`; slimmed **`9.1–12.93 GB / 32 GB`** disk footprint vs. GitHub Free's **15 GB/month** storage allowance) and **GitHub Actions**. No local WSL, local Python installation, root/admin permissions, or Google Drive Desktop client is required.
> - **Zero Direct Google Colab, Zero Classroom50, Zero Personal ORCA/CFOUR Licenses:** CHEM 490 students do **not** use Google Colab directly, do **not** join Classroom50, and do **not** register on the ORCA Forum or install personal ORCA/CFOUR licenses. All open-source engines (`PySCF 2.14.0`, `xTB`, `CREST 3.0.2`, `TOPOS`, `BENCH`, `TORQ`, `GEOM`, `SCRIBE`, `spfit`/`spcat`, plus the optional `CoChem-SPYFY` add-on via `bash scripts/install_optional_spyfy.sh`) run in your Codespace.
> - **Mandatory `>= 8` Heavy-Atom Cloud Pipeline 5.0.0 Handoff Warning:** Do **not** assume that the **`~30 s` 3-atom $\text{H}_2\text{O}$ `CCSD/cc-pVDZ`** Codespace benchmark scales to real **15–25 atom** (or any **`>= 8` heavy-atom**) research targets! Canonical `CCSD` / `CCSD(T)` scales as $\sim N^7$, and high-level `ORCA 6.1.1` (`revDSD-PBEP86-D4/2021` `2–15 hr`, `B3LYP-D4 VPT2` `1.5–5.1 hr/isomer`, canonical `CCSD(T)/CBS` `1–72+ hr`; `DLPNO-CCSD(T)` is banned under Pipeline 5.0.0) **MUST** route through **CU FERPA Grading Portal -> Tab `5. CompChem Lab`** -> Cloud Pipeline 5.0.0 via a sealed zero-PII `cochem.student-handoff/2` ZIP bundle (`<= 16 MiB`) submitted by **Week 5/6 (before Spring Break)** so results return before Week 9.

---

## Plain-English CHEM 490 Student ↔ Professor Research Handoff (CU FERPA Grading Portal -> Tab `5. CompChem Lab`)

- **What you submit to Dr. Klaassen:** Commit your verified structures, scripts, and `FactLedger` outputs to your private `CoChem-[target]` repository, export your verified zero-PII `cochem.student-handoff/2` calculation bundle (`.zip` `<= 16 MiB`) from the Voilà dashboard (`4 · Read and save results → Download calculation files (.zip)`) or `student/handoff.py`, then sign in to the **CU FERPA Grading Portal** (CU SSO, Access Key, or Magic-QR), open **Tab `5. CompChem Lab`**, and upload the `.zip` under your assigned CHEM 490 team. *(Never put student names, emails, or Canvas IDs inside the `.zip`.)*
- **What Cloud Pipeline 5.0.0 + Dr. Klaassen runs on Cumberland's department/cloud compute:** After automated SHA-256 verification, isolated zero-PII sandbox scanning, and Model Council / Live Jev gating, Cloud Pipeline 5.0.0 executes high-level licensed calculations (`ORCA 6.1.1 revDSD-PBEP86-D4/2021` + VPT2 and canonical `CCSD` / `CCSD(T)` CBS benchmarks — never `DLPNO-CCSD(T)`) on Cumberland University's department and cloud research compute (required for all **`>= 8` heavy-atom** canonical correlated and anharmonic targets).
- **What comes back to you:** Download your **`CoChem-ORACLE` verified return package** (`<handle>__VERIFIED_RETURN.zip`, `.sha256`, and HMAC receipt containing converged canonical ORCA `.out`/`.xyz` files such as `professor_orca_return_h2o_ccsd.out`) directly from **CU FERPA Grading Portal -> Tab `5. CompChem Lab`** for local parsing and two-point Helgaker CBS extrapolation with `cochem-bench` (and VPT2 $\Delta B_{\text{vib}}$ parsing with `cochem-torq parse-vpt2`) inside your Codespace, plus experimental rotational spectroscopy data from our **Tennessee Tech University** CP-FTMW collaborators for Kraitchman $r_s$, weighted $r_0$, and Pickett `spfit`/`spcat` analysis.

---

## Stage 1 — Private Template Creation & Codespace Launch

### Step 1: Create Your Private `CoChem-[target]` Repository
1. Sign in to [GitHub](https://github.com/).
2. Open [`ProfJJK-CoChem/CoChem-BASE`](https://github.com/ProfJJK-CoChem/CoChem-BASE).
3. Click the green **Use this template** button → **Create a new repository**.
4. Set **Owner** to your personal GitHub username, **Repository name** to **`CoChem-[target]`**, and visibility to **Private**.
5. Click **Create repository**.

### Step 2: Optional Actions Self-Check (`student_project_setup.yml`)
If you open your repository's **Actions** tab and run **`CoChem project setup check`** (`student_project_setup.yml`):
- Leave `request_id` at its default **`self-check`** and click **Run workflow**.
- On a personal open-engine template repository without ORCA/CFOUR secrets, the workflow exits **green (`0`)** in `~13 s` confirming your open-source Codespace research stack is ready and noting that optional ORCA/CFOUR jobs route through Dr. Klaassen's Student ↔ Professor Handoff.

### Step 3: Launch Your GitHub Codespace
1. On your private `CoChem-[target]` repository page, click **Code** → **Codespaces** → **Create codespace on main** (verify machine type `basicLinux32gb` — `2-core / 8 GB RAM / 32 GB disk`).
2. Wait **`~12.85–20.04 minutes` on a fresh cold boot** (`~12.85 min` slimmed post-fix; up to `~20.04 min` on slower runners; `~30 seconds` when Prebuilds are enabled; `< 5 seconds` on warm resume via `devcontainer-setup-sentinel.json`) while automatic setup provisions `PySCF 2.14.0`, `xTB`, `CREST 3.0.2`, `spfit`, `spcat`, `TOPOS`, `BENCH`, `TORQ`, `GEOM`, `SCRIBE`, and the 11-phase Stage 0 verification (`9.1–12.93 GB / 32 GB` disk footprint).
3. Port **8866 (`CoChem Voilà dashboard`)** displays an auto-refreshing setup progress page and switches automatically to the live CoChem dashboard as soon as setup finishes. (A brief **`HTTP 502`** during the final server handoff is normal — wait 30 seconds and reload. If needed, open VS Code's **Ports** panel and click the globe icon next to **8866**, or run `python3 scripts/hosted_dashboard.py start --ensure-setup` in the terminal to verify `_dashboard_already_ready()`.)
4. **Always stop your Codespace when finished (Quota Discipline):** A 2-core Codespace burns **2 core-hours per active hour** against GitHub Free's **120 core-hours/month** (`60 active hr/mo`; **180 core-hours/mo** with GitHub Education), and keeping multiple Codespaces alive exceeds GitHub Free's **15 GB/month** storage allowance. Open [github.com/codespaces](https://github.com/codespaces), click **`...`** next to your Codespace, and choose **Stop codespace** (and delete old unused Codespaces after pushing your work).

---

## Stage 2 — Live Voilà Browser Dashboard Walkthrough (`port 8866`)

Use the four numbered buttons across the top of the dashboard:

1. **`1 · Setup`**
   - Confirm **Where will calculations run?** is set to **Local computer (Linux)** (your Codespace, where `PySCF`, `xTB`, `CREST`, `TOPOS`, and `TORQ` run inside your cloud container).
   - Expand **Installation details and software versions** to verify **TOPOS**, **TORQ**, **XTB**, **CREST**, and **PySCF** in the `CoChem components` table.
   - Ignore optional ORCA/CFOUR notices when running open-source engines in your Codespace — use the Student ↔ Professor Handoff whenever a milestone requires ORCA or canonical `CCSD(T)` (`>= 8` heavy atoms).
2. **`2 · Add your molecule`**
   - Click **Upload scientific inputs** and upload your `.xyz` structure (for example, `h2o_start.xyz`).
   - Inspect the interactive **3D Structure preview** directly on **2 · Add your molecule** (drag to rotate, scroll to zoom).
   - Select your file and frame, click **Use selected starting geometry**, then click **Continue to calculation settings**.
3. **`3 · Run assigned calculation`**
   - Confirm your molecule summary, **Total charge**, and **Spin multiplicity**.
   - **To run an `xTB` geometry optimization:** Select **Engine: `xTB`** (`GFN2-xTB`), choose **Optimize the geometry**, and click **Optimize geometry**.
   - **To run a `PySCF` calculation:** Select **Engine: `PySCF`** (for example, `RHF/STO-3G` screening check where water yields `E ≈ -74.96 Ha`, or Method Matrix v4 `B3LYP-D3BJ` / `r2SCAN-D4` / `wB97M-V` / `wB97X-V`), verify `Current settings` shows `program PYSCF`, and run.
4. **`4 · Read and save results`**
   - Review the converged energy, units, and provenance details.
   - Click **Prepare calculation download**, wait for the link, and click **Download calculation files (.zip)** to save your verified bundle locally.

---

## Stage 3 — Week-by-Week CHEM 490 Codespace CLI Reference

Your Codespace terminal automatically puts `/home/vscode/CoChem_Artifacts/bin` and `/home/vscode/CoChem_Artifacts/ui-env/bin` first on `PATH`. In the default Codespace terminal:
- **Direct Python imports (`python`):** `cochem_base`, `pyscf`, `cochem_bench`, `cochem_scribe` (plus `cochem_spyfy` after installing the optional `CoChem-SPYFY` add-on)
- **Direct binaries & module CLIs on `PATH`:** `cochem-cli`, `xtb`, `crest`, `spfit`, `spcat`, `topos` (`cochem-topos`), `cochem-bench`, `cochem-torq`, `cochem-geom`, `cochem-scribe` (plus `cochem-spyfy` after installing the optional `CoChem-SPYFY` add-on)

### Week 4 — Environment Health Check (`CoChem-BASE` & `CoChem-TOPOS`)
```bash
cochem-cli status --json
cochem-cli audit
cochem-cli addons
topos capabilities
topos doctor
cochem-torq doctor
python -c "import cochem_base, pyscf, cochem_bench, cochem_scribe; print('PySCF', pyscf.__version__)"
which xtb crest spfit spcat topos cochem-bench cochem-torq cochem-geom cochem-scribe
```

### Week 5 — Conformer Discovery (`CoChem-TOPOS`, `xTB`, `CREST 3.0.2`)
Always pass **`--legacy --xnam "$(which xtb)" --nocross`** when running CREST 3.0.2:
```bash
topos --help
xtb h2o_hf_dimer.xyz --opt tight --gfn 2
crest h2o_hf_dimer.xyz --gfn2 --nci --legacy --xnam "$(which xtb)" --nocross -T 2
```
*(Benchmark timing: 5-atom `H2O···HF` takes `~30–37 s`; 8-atom `HCOOH···H2S` takes `~3.4 min`; 14–16 atom VdW complexes take `~15–60 min` on 2-core Codespaces. Stage and submit your `cochem.student-handoff/2` ZIP before Spring Break for `>= 8` heavy-atom workstation ORCA runs.)*

### Week 6 — ORCA Output Parsing & CBS Extrapolation (`CoChem-BENCH`)
Parse returned department-computer canonical ORCA outputs (such as `professor_orca_return_h2o_ccsd.out`), run diagnostic audits (`T1` / `D1`), and perform two-point Helgaker CBS extrapolation:
```bash
cochem-bench --help
cochem-bench parse-orca professor_orca_return_h2o_ccsd.out --output results/h2o_orca_parsed.json
cochem-bench audit professor_orca_return_h2o_ccsd.out --output results/h2o_orca_audit.json
cochem-bench cbs --help
```

### Week 7 — Qualified Recipes, Reviewed Approval Lifecycle & 1D Torsional PES (`CoChem-TORQ`)
Inspect qualified `CoChem-TORQ` recipes and Method Matrix v4 identities, run the reviewed plan/approval lifecycle before executing or submitting requests (`cochem-torq execute` on GitHub Actions requires `--approved-plan`), and run relaxed 1D torsional PES scans (`~24.5 s` for 4-atom `H2O2` at `RHF/6-31G*`; `15–90 min` for 8–14 atom targets at `B3LYP-D3BJ/def2-SVP`):
```bash
cochem-torq doctor
cochem-torq recipes
cochem-torq matrix | head -n 20
cochem-torq validate --request request.json --execution local_validation
cochem-torq plan --request request.json --execution local_validation --output results/torq_plan.json
cochem-torq approve-plan --plan results/torq_plan.json --actor "$USER" --output results/torq_approved.json
cochem-torq execute --request request.json --approved-plan results/torq_approved.json --output-dir results/torq_run

# For hosted GitHub Actions dispatch (private repo quota: 2,000 free runner-min/month):
# cochem-torq submit --approved-plan results/torq_approved.json --idempotency-key <unique-key>

# Direct Week 7 relaxed 1D torsional PES scan (default H2O2 0..180 deg step 15):
cochem-torq torsional-scan --molecule-id H2O2 --method rhf --basis "6-31g*" --output results/h2o2_torsion_scan.json
```

### Weeks 9–10 — Weighted $r_0$, Kraitchman $r_s$ & ORCA VPT2 Parsing (`CoChem-GEOM`, `CoChem-TORQ`, & `scripts/kraitchman_rs.py`)
Use `cochem-geom` (isolated from BASE's internal constraint broker) for the `H2O` geometry benchmark and weighted $r_0$ fitting, `cochem-torq parse-vpt2` to ingest professor-returned ORCA 6.1.1 VPT2 $\Delta B_{\text{vib}}$ shifts, and `scripts/kraitchman_rs.py --course-id CHEM490` for exact rigid-rotor Kraitchman single-substitution $|r_s|$ coordinates (honestly flagging Costain imaginary coordinates where $r_s^2 < 0$):
```bash
cochem-geom --help
cochem-geom benchmark-h2o --output-dir results/geom_h2o
cochem-torq parse-vpt2 --help
python scripts/kraitchman_rs.py \
  --parent-abc 835840.3 435351.7 278139.8 \
  --iso-abc 701931.5 272912.6 192055.2 \
  --parent-mass-amu 18.010565 \
  --delta-mass-amu 1.006277 \
  --course-id CHEM490 \
  --label H2O_HDO \
  --output-json results/h2o_hdo_kraitchman.json \
  --output-md results/h2o_hdo_kraitchman.md
```
*(Note: The `~30 s` 3-atom $\text{H}_2\text{O}$ `CCSD/cc-pVDZ` benchmark is a tiny 10-electron verification target and does **not** scale to 15–25 atom research targets in Codespaces. Also, a large rigid-rotor `r_0` RMS on light `H2O/D2O/HDO` [`~3914 MHz`] reflects zero-point vibrational mismatch in light hydrides, not a fitting error.)*

### Week 10 — 8–18 GHz CP-FTMW Prediction & Pickett Fitting (`spfit`, `spcat`, `scripts/spcat_runner.py`, & Optional `CoChem-SPYFY` Add-On)
Generate Watson A-reduction Pickett `.var`/`.int` decks (with exact quantum asymmetric-top $Q_{\text{rot}}(T)$) and execute compiled JPL `calpgm` `spcat` for 8–18 GHz CP-FTMW predictions at $T_{\text{rot}} = 2.0\text{ K}$. If your project uses the optional **`CoChem-SPYFY`** rotational-fitting / GruLab SURF add-on (not installed by default), install it once with `bash scripts/install_optional_spyfy.sh`:
```bash
python scripts/spcat_runner.py \
  --a-mhz 410000 --b-mhz 7260 --c-mhz 7140 \
  --mu-a 4.07 --temperature-k 2.0 \
  --freq-min-ghz 8.0 --freq-max-ghz 18.0 \
  --constant-type Be --allow-unvibrated-be \
  --output-json results/h2o_hf_8_18ghz.json \
  --output-csv results/h2o_hf_8_18ghz.csv

# Optional CoChem-SPYFY add-on (install on demand for Pickett/GruLab SURF workflows):
bash scripts/install_optional_spyfy.sh
cochem-spyfy info
```
*(Remember Method Matrix §3.0: distinguish equilibrium $B_e$ from vibrationally corrected ground-state $B_0 = B_e + \Delta B_{\text{vib}}$ before comparing with Tennessee Tech CP-FTMW line frequencies.)*

### Weeks 11–16 — Publication Figures, Provenance & FactLedger (`CoChem-SCRIBE` & `scripts/fact_ledger.py`)
Generate publication-grade figures (note: `cochem-scribe render-geom` gracefully renders uncomputed `PENDING` columns as hatched slots unless `--strict` is passed) and SHA-256-verified provenance manifests for your *J. Phys. Chem. A* Dual-Path Capstone manuscript:
```bash
cochem-scribe --help
cochem-scribe render-geom \
  --input results/geom_h2o/h2o_t_geom_01_comparison.json \
  --out-png results/h2o_geom.png \
  --out-pdf results/h2o_geom.pdf
python scripts/fact_ledger.py --help
```

---

## Grounded Weekly Student Time & GitHub Quota Budget (Weeks 1–16)

> **GitHub Free Private-Repo Quota Limits:**
> - **GitHub Actions (Private Repo):** **2,000 free runner-minutes/month**. A single 10-atom 6-shard GVPT2 run (`05_gvpt2_6shard_anharmonic.yml`) consumes **`~309–379` runner-minutes** (`~15–19%` of monthly quota); `student_research.yml` caps at `95` runner-minutes (`5m` admission + `90m` research).
> - **GitHub Codespaces (`basicLinux32gb`, 2-core):** **120 core-hours/month** (`60 active hr/mo`; **180 core-hours/mo** with GitHub Education) and **15 GB/month** storage. Always stop/delete unused Codespaces.
> - **Physical Justification for `< 20 min` Steps:** Short steps (`< 20 min`) below are physically justified ONLY for small benchmarks (3–8 atoms), semi-empirical xTB/CREST, deterministic post-processing/parsing, or rigid-rotor SPCAT diagonalization. All **`>= 8` heavy-atom** canonical `CCSD(T)`, `revDSD-PBEP86-D4/2021`, and VPT2 jobs MUST run via workstation handoff.

| Week | Phase / Key Tasks | Active Student Effort | Active Codespace Compute (`2-core`) | Private Actions Runner-Min | Async Workstation ORCA Handoff (`>= 8` Heavy Atoms) |
| :---: | :--- | :---: | :---: | :---: | :---: |
| **1** | Private template, `student_project_setup.yml` (`13 s`), fresh Codespace cold boot (`12.85–20.04 min`) | `2.0 hr` | `0.6 hr` (`1.2 core-hr`) | `~1 min` | `0 hr` |
| **2–3** | Literature search, spectroscopic triage & Lit Review (10%) | `3.0–3.5 hr/wk` | `0.0 hr` | `0 min` | `0 hr` |
| **4** | Voilà GUI (`h2o_start.xyz`: `xTB` `~8 s`, `RHF/STO-3G` `~31 s`) + CLI health check (`34 s`) | `2.0 hr` | `1.0 hr` (`2.0 core-hr`) | `0 min` | `0 hr` |
| **5** | `xTB` + `CREST --nci` (`H2O···HF` `~30–37 s`; `HCOOH···H2S` `~3.4 min`; 14–16 at `15–60 min`) + stage handoff `.zip` | `2.0 hr` | `1.0–2.0 hr` (`2–4 core-hr`) | `0–20 min` | `0.5–2 hr` (optional GOAT) |
| **6** | `cochem-bench` ORCA parse (`< 1 s`), `H2O` `CCSD(T)/TZ→QZ` (`34 s`), **submit pre-Break handoff `.zip`** | `2.0 hr` | `0.8 hr` (`1.6 core-hr`) | `0 min` | **`2–15 hr`** (`revDSD`) + **`1–72+ hr`** (`CCSD(T)`) |
| **7** | `cochem-torq` lifecycle + 1D torsional scan (`H2O2` `24.5 s`; 8–14 at `15–90 min`), Midterm (10%) | `2.0 hr` | `0.5–2.0 hr` (`1–4 core-hr`) | `0–95 min` (if Actions) | *(Queue drains over Wk 8)* |
| **8** | **Spring Break** (Zero student coursework; workstation ORCA/VPT2 queue drains) | `0.0 hr` | `0.0 hr` | `0 min` | *(Async queue window)* |
| **9** | `cochem-geom` (`~2–30 s`), `kraitchman_rs.py` (`< 1 s`), `cochem-torq parse-vpt2` | `2.5 hr` | `0.5 hr` (`1.0 core-hr`) | `0 min` | **`1.5–5.1 hr/isomer`** (`B3LYP-D4 VPT2`) |
| **10** | `spcat_runner.py` (`~1–2 s`) + optional `CoChem-SPYFY` (`~36 s` install) | `2.5 hr` | `0.5 hr` (`1.0 core-hr`) | `0–1 min` | `0 hr` |
| **11** | `cochem-scribe render-geom` (`< 2 s`) + `fact_ledger.py --verify` (`< 1 s`) | `2.5 hr` | `0.5 hr` (`1.0 core-hr`) | `0 min` | `0 hr` |
| **12–16** | Manuscript drafting, Colloquium presentation (20%), final GitHub/FactLedger closeout | `3.0–4.5 hr/wk` | `0.2–0.5 hr/wk` | `0 min` | `0 hr` |

---

## Troubleshooting Quick Reference

| Symptom | Cause & Fix |
| --- | --- |
| Codespace still starting on port `8866` or shows brief `HTTP 502` | Cold setup takes `~12.85–20.04 minutes` (`~30 s` with Prebuilds; `< 5 s` warm resume). A brief `HTTP 502` during the final server handoff resolves after ~30 s on reload. To verify status manually in the terminal, run `python3 scripts/hosted_dashboard.py start --ensure-setup` (prints `CoChem dashboard is already ready on port 8866.` when healthy). |
| `cochem-torq execute` fails on GitHub Actions with `PrerequisiteError` | Canonical hosted execution (`GITHUB_ACTIONS=true`) requires a reviewed approval file. Run `cochem-torq plan` → `cochem-torq approve-plan` first, then pass `--approved-plan results/torq_approved.json`. |
| ORCA/CFOUR listed as optional/unavailable | Expected in student Codespaces. Use open-source engines (`PySCF`, `xTB`, `CREST 3.0.2`, `TOPOS`, `TORQ`) in your Codespace and upload your verified zero-PII `cochem.student-handoff/2` `.zip` bundle (`<= 16 MiB`) via **CU FERPA Grading Portal -> Tab `5. CompChem Lab`** for Cloud Pipeline 5.0.0 ORCA / canonical `CCSD(T)` / VPT2 runs (`>= 8` heavy atoms), then download your verified return `.zip` from the same tab. |
| CREST 3.0.2 cannot locate `xtb` or hangs in GC | Pass `--legacy --xnam "$(which xtb)" --nocross` on every CREST 3.0.2 command. |
| `scripts/spcat_runner.py` reports `"status": "PENDING"` | `spcat` binary is not on `PATH` (for example, outside Codespaces). Inside your Codespace, `/home/vscode/CoChem_Artifacts/bin/spcat` is automatically compiled and placed on `PATH`. |
| Imaginary Kraitchman coordinate (`r_s^2 < 0`) | Real physical Costain zero-point vibrational effect near a principal axis or symmetry plane (for example, $c$-axis of planar $\text{H}_2\text{O}$). Report `null` / `IMAGINARY` honestly; never replace with `0.0`. |
