# CoChem-BASE

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

You can use CoChem to study molecular shapes, energies, vibrational spectra, and rotational spectroscopy through open quantum chemistry calculations. **CoChem-BASE is the one repository you start with.** There is no need for local installation. The browser interface (**GitHub Codespaces**) and **GitHub Actions** workflows prepare `PySCF 2.14.0`, `xTB`, `CREST 3.0.2`, `AIMNet2`, `TOPOS`, `BENCH`, `TORQ`, `GEOM`, `SCRIBE`, and `SPCAT`/`SPFIT` for you.

---

## Choose Your Course Track First

| Course Track | How to Copy `CoChem-BASE` | Visibility & Repo Name | Where to Start |
| --- | --- | --- | --- |
| **CHEM 312L Organic Chemistry II Lab (Cumberland University)** | Click **Fork** near the top right | Keep visibility **Public** · Keep name **`CoChem-BASE`** *(gives unlimited free GitHub Actions minutes; required by M1 Rubric C4)* | **[`student/CHEM312L_STEP_BY_STEP_GUIDE.md`](student/CHEM312L_STEP_BY_STEP_GUIDE.md)** |
| **CHEM 490 Directed Research (Cumberland University)** | Click **Use this template → Create a new repository** | **Private** · Name `CoChem-[target-molecule]` | **[`student/CHEM490_STEP_BY_STEP_GUIDE.md`](student/CHEM490_STEP_BY_STEP_GUIDE.md)** |

> **Course Rule (CHEM 312L & CHEM 490):** **Students do NOT install local Python/WSL, do NOT use Google Colab directly, Classroom50, or personal ORCA Forum licenses, and never enter API tokens.** Open-source engines (`PySCF 2.14.0`, `xTB`, `CREST 3.0.2`, `TOPOS`, `BENCH`, `TORQ`, `GEOM`, `SCRIBE`, `spfit`/`spcat`, plus optional `CoChem-SPYFY`) run in your **GitHub Codespace** (`2-core` default) and **GitHub Actions** using validated defaults (`r2SCAN-D4`, `B3LYP-D3BJ`, `wB97M-V`, `wB97X-V`; Guard G7 blocks VV10 + D3/D4 double-counting). Optional `ORCA 7.0.0 (CUDA 13)` / canonical `CCSD(T)-F12/RI` / `revDSD-PBEP86-D4/2021` / `VPT2` benchmarks (`DLPNO-CCSD(T)` is strictly banned on noncovalent van der Waals complexes; scoped `DLPNO-CCSD(T1) TightPNO/2026 + CPS(6/7)` applies only to covalent Week-10 nucleophilic acyl substitution surfaces) are run by Dr. Klaassen on Cumberland University's department research computers via the Student ↔ Professor Handoff. `CoChem-ORACLE` is the zero-LLM Student Data Auditing Model.

---

## Students: start your project here (4 clicks — no secrets or enrollment needed)

- **CHEM 312L (Cumberland University, partnering with Tennessee Tech University CP-FTMW collaborators):** Follow **[`student/CHEM312L_STEP_BY_STEP_GUIDE.md`](student/CHEM312L_STEP_BY_STEP_GUIDE.md)** for the complete Day-1 through Milestone 4 (`M1`–`M4`) walkthrough.
- **CHEM 490 Directed Research (Cumberland University, partnering with Tennessee Tech University CP-FTMW collaborators):** Follow **[`student/CHEM490_STEP_BY_STEP_GUIDE.md`](student/CHEM490_STEP_BY_STEP_GUIDE.md)** for private template setup, Voilà GUI (`xTB` & `PySCF`), Weeks 4–16 CLI tools (`TOPOS`, `BENCH`, `TORQ`, `GEOM`, `SCRIBE`, `spfit`/`spcat`, optional `CoChem-SPYFY`), and the Student ↔ Professor Handoff.
- **All Student Guides Index:** **[`student/README.md`](student/README.md)** · **[General browser dashboard reference](.docs/GET_STARTED.md#student-personal-project)**.

You use buttons and menus in your web browser. You do not need to install Python,
configure WSL, request organization invites, or install a GitHub App. `CoChem-BASE`
automatically provisions **`PySCF`**, **`xTB`**, **`CREST 3.0.2`**, **`TOPOS`**,
and **`TORQ`** inside your GitHub Codespace and runs your assigned calculations
cleanly on CPU.

### 1. Create your GitHub account and copy `CoChem-BASE`

1. Sign in to your [GitHub account](https://github.com/signup) (or create one).
2. Open [ProfJJK-CoChem/CoChem-BASE](https://github.com/ProfJJK-CoChem/CoChem-BASE).
3. **For CHEM 312L (Cumberland University):** Click **Fork** near the top right,
   keep **Owner** set to your personal username, keep visibility **Public**, and
   keep the repository name **`CoChem-BASE`**, then click **Create fork**.
   *(For instructor-invited CHEM 490 private research projects: click **Use
   this template → Create a new repository** and create a private
   `CoChem-[target-molecule]` repository.)*

### 2. Open CoChem in GitHub Codespaces

1. On **your repository's page**, click the green **Code** button.
2. Select the **Codespaces** tab, then click **Create codespace on main**.
3. Wait **~10–15 minutes on a fresh Codespace (or ~30 seconds when Prebuilds are
   enabled; `< 5 seconds` warm resume via `devcontainer-setup-sentinel.json`)**
   while your Codespace prepares `PySCF 2.14.0`, `xTB`, `CREST 3.0.2`, `TOPOS`,
   `BENCH`, `TORQ`, `GEOM`, `SCRIBE`, and `spfit`/`spcat` (`< 14 GB` slimmed storage).
   Port **8866 (`CoChem Voilà dashboard`)** displays a live auto-refreshing setup
   progress page and automatically opens the CoChem dashboard as soon as setup
   finishes. (If the browser tab did not open automatically, open VS Code's
   **Ports** panel at the bottom and click the globe icon next to
   **8866 — CoChem Voilà dashboard**.)
4. Your Codespace terminal automatically puts `/home/vscode/CoChem_Artifacts/bin`
   and `/home/vscode/CoChem_Artifacts/ui-env/bin` first on `PATH`, so `python`,
   `python3`, `xtb`, `crest`, `spfit`, `spcat`, and all `cochem-*` CLI commands are
   ready immediately. Starter templates (`AI_Usage_Log.md`,
   `targets/team_card.yaml`, `data/`, and `results/`) are included on Day 1.

### 3. Work through the CoChem dashboard

| In CoChem, open… | What you do |
| --- | --- |
| **Start here** | Answer *"Is this a course?"* (optional dynamic `CoChem-CURE` loader) and confirm **Run calculations on** is set to **Local computer (Linux)** (your Codespace, where `PySCF`, `xTB`, `CREST`, `TOPOS`, and `TORQ` are ready immediately) or **GitHub Actions** for course workflows. |
| **Your files** | Upload your own scientific inputs (such as Avogadro 2 `.xyz` files) and select the starting structure. |
| **Calculations** | Inspect **Starting structure**, choose **`PySCF`** or **`xTB`**, enter your study's charge, multiplicity, method, and basis set, and run the calculation. |
| **Results** | Inspect the available values, structures, tables, and figures, and click **Download calculation bundle** to save a copy to your computer. |

**[Continue with the full instructions: upload, calculate, save and submit](.docs/GET_STARTED.md#6-upload-your-own-scientific-files)**

Open **Explain…** beside a setting, or **Scientific terms** in the sidebar,
whenever a word is unfamiliar. You can read the help without losing your draft.

Do not lose your progress. Keep your original input files on your own computer. After a calculation has been run and you get the result, use Download calculation bundle. Follow the guide's [save and submit steps](.docs/GET_STARTED.md#9-save-and-submit-your-work), then [stop your Codespace](.docs/GET_STARTED.md#10-stop-and-reopen-your-workspace) when finished.

---

## Public-Fork CURE Route (4-Fork Team Protocol: `XYZ -> Multi-Seed CREST 3.0.2 -> Direct CPU PySCF`)

In this CHEM 312 / 312L Organic Chemistry II Lab at Cumberland University, we work alongside Tennessee Tech University, our external CP-FTMW microwave spectroscopy collaborator. We use an open-engine 4-Fork public CURE route. This method covers H, B, C, N, O, F, Si, P, S, Cl, Br, charges -2..+2, and multiplicities 1..3. You can model up to 64 atoms and 256 conformer/trajectory frames. For students working on separate private/template research projects for CHEM 490, we also provide access to ORCA 7.0.0 (CUDA 13), CFOUR, SPFIT, and SPCAT workflows through the Student ↔ Professor Handoff.

### How to Submit to Your Professor (Plain-English Organic Chemistry 2 Handoff)

- **What you submit to your professor:** Upload your Milestone PDF (with your clickable public-fork GitHub Actions Run URL, Commit SHA, `FactLedger` SHA-256, and `AI_Usage_Log.md`) to your **Canvas assignment**. Teammate cross-fork PRs & `staging/` files are due **Friday 5:00 PM CT** (automated reminder **Friday 8:00 PM CT**). Your team's **Project Lead (`Seat L`)** merges cross-fork PRs strictly with **Create a merge commit**, runs `python scripts/lead_preflight_signoff.py --team-forks`, and promotes your verified zero-PII `cochem.student-handoff/2` `.zip` + `.zip.sha256` bundle (`staging/` → `checked/`) by **Saturday 11:59 PM CT** (`→ Sunday 6:00 AM CT` sweep) in your **Seat-L Linked Weekly Google Drive Folder (`TEAM_0X/W01..W15`)**.
- **What CoChem Pipeline 6.0.0 + your professor does with it (in Organic Chemistry 2 terms):** Verifies your SHA-256 hashes (with `CoChem-ORACLE` zero-LLM Student Data Auditing Model checks), grades your rubric, and runs high-precision `ORCA 7.0.0 (CUDA 13)` coupled-cluster calculations on Cumberland's department research compute using your verified 3D structures on compute-trigger weeks (`W03, W07, W09, W10, W11, W13, W14`): Track-A gas-phase FTMW VdW surfaces use canonical `CCSD(T)-F12/RI` (`DLPNO-CCSD(T)` is strictly banned on noncovalent van der Waals complexes), while Track-B covalent Week-10 NAS surfaces use scoped `DLPNO-CCSD(T1)/TightPNO/2026 + CPS(6/7) + SMD`.
- **What your professor hands back to you:** Graded Canvas rubric feedback, your `CoChem-ORACLE` verified return package in **Seat-L Linked Weekly Google Drive Folder (`TEAM_0X/W01..W15`)**, the unblinded Week 12 research-grade reference key (so you can compare your DFT energies, carbonyl shifts, and barriers against high-accuracy theory), and the Tennessee Tech University CP-FTMW spectroscopy collaborator's experimental rotational comparison for your M3/M4 report and poster.

### Course Workflows & Codespace CLI Tools

1. **Full CHEM 312L Walkthrough:** Read **[`student/CHEM312L_STEP_BY_STEP_GUIDE.md`](student/CHEM312L_STEP_BY_STEP_GUIDE.md)** for click-by-click `.xyz` upload instructions, exact `workflow_dispatch` inputs, and copy-pasteable Codespace CLI commands.
2. **Manual GitHub Actions Workflows (`workflow_dispatch` only — zero automatic `push:` or `schedule:` triggers, 4-thread CPU defaults):**
   - **[Day-1 Optional Setup Check](.github/workflows/student_project_setup.yml):** Private-track setup diagnostic (skipped on public forks; CHEM 312L Day-1 smoke test uses `student_conformers.yml` with `ethanol.xyz`).
   - **[Student conformers](.github/workflows/student_conformers.yml):** M1 multi-seed randomized `CREST 3.0.2` (`crest_seeds=4`, zero CPU PyTorch/MLFF) -> reflection-safe Hungarian dedup -> direct CPU `PySCF` (`r2SCAN-D4/def2-TZVP` default, `def2-SVP` smoke; optional `B3LYP-D3BJ`, `wB97M-V`, `wB97X-V`, `RHF`) with `frequencies: true`, IR intensities, exact monoisotopic masses (`masses_json` supported for `d4-EC`/`DCOOR`), saddle-excluded ZPE/$\Delta G$ Boltzmann weighting (`298.15 K` / `2.0 K`), $A_e/B_e/C_e$, and dipole.
   - **[CHEM 312 NCI Dimer & BSSE](.github/workflows/04_crest_nci_dimer_bsse.yml):** M3 parallel `K=3` `CREST --nci` + `r2SCAN-D4/def2-TZVP` dimer optimization + gas-only `wB97M-V/def2-TZVPD` 5-leg Boys–Bernardi counterpoise BSSE + monomer deformation (`xyz`, `monomer_a_atoms`, `partner_id` for `H2O`, `CO2`, `D2O`, `EC_EMC_heterodimer`, `EC_homodimer`, and `masses_json`).
   - **[CHEM 312 12-Shard GVPT2](.github/workflows/05_gvpt2_6shard_anharmonic.yml):** M3 12-shard variational Fermi-polyad GVPT2 + deperturbed DVPT2 anharmonic IR (`r2SCAN-D4/def2-TZVP` default, `step_size=0.04`, `grids.level=5`, `4` threads, `masses_json` for deuterated runs, LAM `< 120 cm^-1` diagnostics) + Mills/Barone $\Delta B_{\text{vib}}$, $A_0/B_0/C_0$, and all 5 Watson A-reduction quartics (`DJ, DJK, DK, dJ, dK`).
   - **[CHEM 312 Reaction Profile](.github/workflows/06_aimnet2_neb_pyscf_rxn_profile.yml):** Week 10 NAS reaction profile (M3 draft → M4 synthesis) via 2-stage charge-aware `AIMNet2` CI-NEB + Sella TS + IRC (`stage=mlff` pre-check gating 5-job parallel `stage=all` `DF-wB97M-V/def2-TZVPP(D)+PCM` with `--auto-diffuse-anions` upgrading `Q=-1` anions to `def2-TZVPPD`, Guard G7, canonical 1a tiered G3 saddle gate, and `1 atm -> 1 M` standard state).
   - **[CHEM 312 SPCAT 8–18 GHz](.github/workflows/07_spcat_8_18ghz_prediction.yml):** Initial W10/W11 (B4/B5 before M3) and optional W12/M4 8–18 GHz CP-FTMW prediction at `T_rot = 2.0 K` with Watson A-reduction (`gvpt2_json` + `pyscf_json` auto-import) and exact quantum asymmetric-top $Q_{\text{rot}}(T)$.
3. **Codespace Analysis Scripts (`scripts/`):** `scripts/build_student_xyz.py` (3D monomer/dimer builder & `check-nas`), `scripts/kk_atr_correct.py` (M2 `0.5 cm^-1` diamond ATR Kramers–Kronig), `scripts/fermi_deperturb.py` (M3 Fermi dyad), `scripts/vdw_titration_diff.py` (M3 1:1 complexation & BSSE), `scripts/gvpt2_shard_runner.py` (M3 12-shard GVPT2), `scripts/kraitchman_rs.py` (M4 singly-substituted Kraitchman $|r_s|$), `scripts/purity_efactor_card.py`, `scripts/ampoule_manifest.py`, `scripts/lead_preflight_signoff.py`, and `scripts/fact_ledger.py` (M4 L1–L3 SHA-256 `FactLedger`).
4. **Verify your `cochem.student-handoff/2` ZIP bundle locally (pure Python stdlib):**

   ```bash
   python student/handoff.py path/to/CoChem-bundle.zip --sidecar path/to/CoChem-bundle.zip.sha256 --stage ./received
   ```

   See [`student/CHEM312L_STEP_BY_STEP_GUIDE.md`](student/CHEM312L_STEP_BY_STEP_GUIDE.md) and [`student/README.md`](student/README.md) for full details.

---

## Find the right guide

| You need… | Open… |
| --- | --- |
| Complete CHEM 312L Organic Chemistry II Lab walkthrough (Public Fork, M1–M4 Actions workflows, Codespace CLI, Canvas handoff) | [CHEM 312L Step-by-Step Guide](student/CHEM312L_STEP_BY_STEP_GUIDE.md) |
| Complete CHEM 490 Directed Research walkthrough (Private Template, Browser Codespace Voilà & CLI, Professor Handoff) | [CHEM 490 Step-by-Step Guide](student/CHEM490_STEP_BY_STEP_GUIDE.md) |
| Dashboard setup, Codespaces lifecycle, and personal-project steps | [Student start guide](.docs/GET_STARTED.md#student-personal-project) |
| Help with a missing button, unavailable engine, or setup message | [Troubleshooting](.docs/GET_STARTED.md#understand-a-setup-message) |
| Supported inputs, monomers/complexes, TOPOS/TORQ analyses, and interpreting results | [Scientific research guide](.docs/Student_Research_No_Code.md) |

<details>
<summary><strong>Advanced / CHEM 490 Instructor-Invited Track Only (ORCA, CFOUR, Optional Cloud/Local Engines)</strong></summary>

*Not used in CHEM 312L.* For instructor-invited CHEM 490 private research projects
or department workstation/HPC deployments:

- ORCA and CFOUR are optional licensed engines managed strictly by the instructor;
  students never enter tokens or download licensed engine archives.
- [ORCA setup](.docs/ORCA_Actions_Setup.md) ·
  [CFOUR setup](.docs/CFOUR_Actions_Setup.md) ·
  [Ecosystem module setup](.docs/Ecosystem_Modules_Setup.md) ·
  [Optional cloud GPU notes (Instructor backend only — never used directly by students)](.docs/Google_Colab_GPU_Setup.md) ·
  [Legacy private-project assignment deployment](.docs/Classroom50_Assignment_Deployment.md)

The interface and calculation location are separate choices. BASE also supports
local Linux, Windows/WSL2, macOS, and configured HPC schedulers for instructor
workstations and developers.

</details>

<details>
<summary><strong>Instructor deployment and release records</strong></summary>

The [instructor-managed App guide](.docs/Personal_Project_App_Deployment.md)
contains the one-time configuration for students' personal private projects.
An App is GitHub's way to grant the lab's setup service permission to configure
selected projects. Team membership alone does not copy an organization's
credentials into a personal repository.

Run this [single-student pilot](.docs/Student_Deployment_Pilot.md) prior to rolling out the class
support. This **1.1 release candidate** is not a guarantee for the
class support or a student use of all the scientific methods. See the
[SRS conformance record](.docs/SRS_Student_1_1_Conformance_Trace.md) for the evidences and some open questions. There are
records of the earlier releases [1.0.1](.docs/Release_1_0_1.md) and
[1.0.0](.docs/Release_1_0_0.md).

</details>

<details>
<summary><strong>Workstation and developer installation (Maintainers & Department Computers Only — Not Used by Students)</strong></summary>

## Expert local and developer setup

The following commands set up a local department developer checkout and the workstation.
For the pinned Stage 0 environments, use Python 3.12. Students do not use local Python
or local WSL2. For students, see the GitHub Codespaces & GitHub Actions guides
above.

The [private-project expert alternatives](.docs/Private_Student_Projects.md#expert-alternatives-for-authorized-repository-owners)
retain manual GitHub CLI and licensed local-provisioning procedures for experienced
maintainers. Those commands are not part of the student deployment route.

From an upstream development checkout:

```bash
git clone https://github.com/ProfJJK-CoChem/CoChem-BASE.git
cd CoChem-BASE
./Launch_CoChem_Mac_Linux.sh
```

An unpacked source distribution provides the same launcher. In Windows
PowerShell, use `.\Launch_CoChem_Windows.bat --native`. The launchers prepare the UI environment and open
`Start_Here.ipynb` with Voilà. To prepare without launching:

```bash
python3 scripts/bootstrap_environment.py
```

Interaction and calculation environment are two different things; they must be set separately. BASE submits Actions requests and retrieves their verified results through the interface. To run this natively, you must use the audited setup of your selected host.

## Python installation and CLI

The wheel supplies Python packages and `cochem-cli`. The complete notebook and
launcher pathway uses a source checkout or source distribution. Installing the
package does not install licensed engines or authorize their use.

For development in a separate virtual environment:

```bash
python3.12 -m venv /path/outside/checkout/cochem-env
source /path/outside/checkout/cochem-env/bin/activate
python -m pip install -e '.[dev,ui,catalog,symmetry,scribe]'
cochem-cli --version
cochem-cli --help
```

It is called as `python -m cochem_base.cli` in the installed module form and
`python cli.py` in the source form. For a prepared host:

```bash
cochem-cli setup --all --artifact-dir /path/outside/checkout/artifacts
cochem-cli status --json
cochem-cli run --help
```

The default setup storage profile requires 50 GB free. Small hosted examples
use an explicit bounded profile after provisioner disk checks; that does not
reduce the requirements of larger calculations.

</details>

<details>
<summary><strong>Architecture, development checks and completion handoff</strong></summary>

Replacement agents should start with the [current takeover brief](.docs/AGENT_TAKEOVER.md),
then read the [complete implementation backlog](.docs/WORKSTATION_COMPLETION_HANDOFF.md).
The governing requirements are [SRS Chunk 17](.docs/SRS_Chunk_17_CoChem_BASE_Architecture.md)
plus [proposal additions](.docs/SRS_Chunk_Proposal_CoChem_BASE_Architectural_Review.md).
The [ingestion specification](.docs/task1_subsystems_architectural_specification.md)
and [Method Matrix](Method_Matrix.md) define input and scientific requirements.

In a prepared development environment, the canonical check is:

```bash
python ci_tools/base_ci.py all --output /path/outside/checkout/acceptance
```

[Scientific acceptance](.docs/ORCA_Scientific_Acceptance.md) distinguishes actual
calculations from setup, browser and software checks. Code, managed runtimes,
original inputs and results are stored separately.

</details>
