<p align="center">
  <img src="docs/assets/hero.png" width="100%" alt="DiffractScout: Traceable powder-diffraction references. AI-generated conceptual illustration.">
</p>

# DiffractScout

**Turn local CIF structures or a chemical-system query into theoretical diffraction references with verifiable provenance.**

[Install and GUI](#graphical-interface) · [CLI guide](docs/CLI.md) · [External agents](docs/AGENT_PIPELINE.md) · [Scientific contracts](docs/SCIENTIFIC_CONTRACTS.md) · [中文说明](README.zh-CN.md)

[![CI](https://github.com/D-sudoasd/DiffractScout/actions/workflows/ci.yml/badge.svg)](https://github.com/D-sudoasd/DiffractScout/actions/workflows/ci.yml) [![MIT](https://img.shields.io/badge/License-MIT-455A64)](LICENSE) [![Python 3.10–3.13](https://img.shields.io/badge/Python-3.10--3.13-3776AB)](pyproject.toml)

![DiffractScout local CIF analysis interface / 本地CIF分析界面](docs/assets/gui-local.png)

**First use / 第一次使用：** install the checkout with `python -m pip install -e .`, launch `diffractscout-gui`, and analyze local CIF files. Base local analysis works offline; Materials Project access is optional and requires your own API key.

**Input → output / 输入到输出：** CIF + radiation settings → structure diagnostics and indexed theoretical peaks → tables, optional profiles and figures, provenance, and checksums. A theoretical reference supports comparison; it does not establish an experimental phase identification.

**Source and release / 源码与发行：** current source `v0.4.0 Unreleased`; latest formal release `v0.3.0`. The desktop target is Windows; detailed compatibility and installation choices follow below.

<details>
<summary>Platform, complete edition and release details / 平台、完整版与发布详情</summary>

Windows is the supported desktop platform. Linux CI remains for automated core
validation; macOS desktop support is not an acceptance requirement. CLI output
uses UTF-8, including when redirected; subprocess consumers should decode UTF-8.

The complete edition includes the inherited CIF2Peaks and PhaseScout workbenches
inside this package: install `.[complete]`, then use the desktop Compatibility
menu or `diffractscout compat --help`. Neither original checkout is required.
See the [replacement audit and capability matrix](docs/REPLACEMENT_AUDIT.md)
for retained formats, engine differences and validation limits.

> **Status:** The latest formal [GitHub Release is v0.3.0](https://github.com/D-sudoasd/DiffractScout/releases/tag/v0.3.0). The current source and package files in this checkout are **v0.4.0 Unreleased**. The supported Python range is **3.10–3.13**. Install this checkout from source, or install a built wheel; no PyPI release is claimed. A Windows portable build is available through `python scripts/package_windows_portable.py --build` after installing `.[complete,windows]`. Repository batch launchers require Python; generated portable launchers use the bundled executable. Local build validation does not constitute a published release.

[![CI](https://github.com/D-sudoasd/DiffractScout/actions/workflows/ci.yml/badge.svg)](https://github.com/D-sudoasd/DiffractScout/actions/workflows/ci.yml)
[![JOSS draft](https://github.com/D-sudoasd/DiffractScout/actions/workflows/draft-pdf.yml/badge.svg)](https://github.com/D-sudoasd/DiffractScout/actions/workflows/draft-pdf.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.10–3.13](https://img.shields.io/badge/python-3.10%E2%80%933.13-3776ab.svg)](pyproject.toml)

**DiffractScout turns a chemical-system question or a folder of CIF files into a verifiable theoretical powder-diffraction reference bundle.** It preserves database identity, exact CIF hashes, structural diagnostics, radiation settings, optional elastic-tensor provenance, indexed reflections, warnings, and file checksums in one workflow.

[中文说明](README.zh-CN.md) · [CLI guide](docs/CLI.md) · [API](docs/API.md) · [GUI guide](docs/GUI.md) · [Scientific contracts](docs/SCIENTIFIC_CONTRACTS.md) · [Validation](docs/VALIDATION.md) · [Release procedure](docs/RELEASE.md) · [JOSS readiness](docs/JOSS_READINESS.md)

</details>

## 原理示意 / Principle schematic

<p align="center">
  <img src="docs/assets/principle.png" width="100%" alt="Structure identity, radiation settings and reference provenance — conceptual schematic / 概念示意图">
</p>

*本地 CIF 或数据库候选结构在保留身份、辐射条件和诊断信息的情况下生成理论峰参考及可核验文件包；图中结构和峰线不代表实验物相鉴定。*

*Local CIFs or database candidate structures retain identity, radiation settings and diagnostics in theoretical reference bundles. Structures and peaks are conceptual and do not establish experimental phase identification.*

[查看完整示意图 / View full-size schematic](docs/assets/principle.png)

## Why this software exists

<p align="center"><img src="paper/fig_workflow.png" width="100%" alt="Workflow from structure inputs to a verified diffraction-reference bundle."></p>

Candidate-phase assessment commonly involves several disconnected operations: interpret an alloy grade, enumerate chemical subsystems, query a computed-materials database, download structures, inspect CIF metadata, calculate theoretical reflections, locate elastic constants, and prepare tables for experimental planning. Ad hoc scripts often lose the relationship between the provider record, exact CIF setting, tensor basis, diffraction settings, and final spreadsheet.

DiffractScout represents that chain as one research object. It supports four primary workflows across its CLI (`diffractscout`, `diffractscout-agent`, `diffractscout-mcp`, `diffractscout-quick-export`, `diffractscout-compat`), desktop (`diffractscout-gui`), and Python API entry points:

| Workflow | Input | Main output |
|---|---|---|
| Local structure analysis | CIF files or folders | Validated structures, indexed theoretical reflections, optional paired `Cij`, profiles, diagnostics, manifest |
| Candidate-phase pipeline | Alloy grade, formula, chemical system, or Materials Project IDs | Candidate catalogue, downloaded conventional CIFs, optional DFT tensors, diffraction tables, provenance, diagnostics, manifest |
| Symmetry prototype and explicit edit | Alloy system, then caller-supplied composition and a cited cell | `alpha.cif`, `beta.cif`, `alpha-double-prime.cif`, then a new CIF and an adapt sidecar |
| Initial CIF preparation | Alloy grade or explicit percentages, optional cited phase parameters | Validated starting CIFs, preserved sources, refinement guide, theoretical peak preview and integrity manifest |

The base installation works offline. Materials Project access is optional and uses the researcher's own API key.

## Graphical interface

```bash
python -m pip install -e .
diffractscout-gui
# equivalent: diffractscout gui
```

<p align="center">
  <img src="docs/assets/gui-local.png" width="49%" alt="DiffractScout local CIF analysis interface">
  <img src="docs/assets/gui-materials-project.png" width="49%" alt="DiffractScout Materials Project pipeline interface">
</p>

The desktop interface exposes the scientific controls used by the Python API: radiation definition, angular window, *d*-spacing filters, profile model and spacing, pseudo-Voigt parameters, pattern axis, optional continuous patterns and figures, elastic-tensor pairing, candidate limits, reciprocal-space resource guards, overwrite authorization, progress, structured diagnostics, Excel/lab-view dependencies, and result access. The API key remains in memory and is not written to project files. See [docs/GUI.md](docs/GUI.md).

The GUI defaults to Chinese (`zh`); use its language selector to switch to
English. Common controls appear first, with optional settings that expand on
demand. Completed runs open an in-app result overview with theoretical 2θ
patterns, sortable peak tables and filtered diagnostics. The screenshots are
illustrative and may show English even when a fresh launch starts in Chinese.

On Windows, double-click `启动DiffractScout.bat` after an editable install, or drag CIF files onto `quick_export_diffractscout.bat` for a one-shot lab export. Both repository launchers are source-checkout convenience entry points: they run the checkout source through `scripts/diffractscout_entry.py` and prefer the repository `.venv\Scripts\python.exe`, then the current/active `python`, then `py -3`. The quick-export launcher also uses an installed `diffractscout-quick-export` command when `.venv` is absent. Installed `diffractscout-gui` / `diffractscout gui` / `diffractscout-quick-export` do not require the repository launchers.

## External-agent workflows

The JSON CLI, Python workflow service and optional local stdio MCP adapter share
durable jobs with the desktop **Tasks / 任务** page. An external agent can plan
existing discovery, CIF preparation/adaptation, theoretical diffraction,
elasticity and export workflows, submit long work, inspect progress, resume
interrupted items and read verified results.

```bash
diffractscout agent context
diffractscout agent plan examples/agent/analyze-local.json
diffractscout agent run examples/agent/analyze-local.json
diffractscout agent list
```

These examples work offline after the base installation. For a long job, use
`submit` and follow its `run_id` with `status`, `events` and `result`. See the
[agent pipeline guide](docs/AGENT_PIPELINE.md),
[runnable requests](examples/agent/README.md) and
[project workflow skill](.agents/skills/diffractscout-agent-pipeline/SKILL.md).
Install `.[mcp]` only when connecting an MCP client. Database credentials remain
runtime inputs; the service does not contain an internal LLM or experimental
pattern-fitting engine.

## CIF2Peaks parity features

DiffractScout reimplements the CIF2Peaks desktop workflow inside a provenance-first package (Gemmi engine; not bit-identical intensities). Practical parity includes:

| Capability | Where |
|---|---|
| Laboratory Excel views (Chinese beginner peak table + usage guide sheets, when Excel and `export_lab_views` are enabled) | `export_lab_views` / CLI `--no-lab-views` to disable |
| Optional *d*-spacing window (intersects the 2θ search) | CLI/API `--d-min` / `--d-max` |
| Bilingual lab-facing tables with English canonical CSV/XLSX | Conditional Excel sheets `推荐峰表` / `使用说明` plus English `Peaks` |
| One-shot quick export (Cu Kα lab defaults, optional `.xlsx` shortcut) | `diffractscout-quick-export`, `diffractscout quick-export`, Windows drag-and-drop bat |
| Optional 2θ figure generation | CLI `--figures`; SVG/PNG bundle figures work in the base install, while `.[figures]` enables the matplotlib rendering path and paper-figure tooling |

Column-name mapping and intensity-channel aliases: [docs/SCHEMA_ALIASES.md](docs/SCHEMA_ALIASES.md). Engine semantics vs CIF2Peaks/pymatgen: [docs/ENGINE_PARITY.md](docs/ENGINE_PARITY.md).

Excel results include an overview with worksheet navigation, grouped table
headers, consistent scientific number formats, frozen phase columns, and
phase-relative intensity bars. The GUI can save/load analysis presets and
offers separate Excel preview, permanent-copy, and result-folder actions.
See [Working with Excel results](docs/EXCEL.md).

The CLI can save and reuse the same parameter presets and inspect a completed
bundle after verifying its integrity:

```bash
diffractscout preset save -o presets/energy-30.json --energy-keV 30
diffractscout analyze path/to/cifs -o outputs/run --preset presets/energy-30.json
diffractscout inspect outputs/run --json
```

Explicit command-line options override preset values. See the [CLI guide](docs/CLI.md)
for batch exit statuses, radiation overrides, and parameter-file handling.

When a *d*-spacing filter is used, the inclusive Bragg intersection is stored
separately from the requested angular window. `provenance.json` and phase
metadata distinguish `requested_two_theta_range_deg`,
`effective_two_theta_range_deg` (or `null` when empty), the compatibility
`two_theta_range_deg` configured analysis bounds, the actual
`profile_sampled_two_theta_range_deg` endpoints, `effective_window_empty`, and
`geometric_d_min_A` versus the filter `d_min_A`.

## First-run quick start

Run these commands from the DiffractScout checkout. They create a local virtual
environment, install the current source, print the source version, and execute
the offline synthetic demo followed by bundle verification.

### Bash

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
diffractscout --version
diffractscout demo -o outputs/first-run
diffractscout verify outputs/first-run
```

### PowerShell

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
diffractscout --version
diffractscout demo -o outputs/first-run
diffractscout verify outputs/first-run
```

The key successful output is `diffractscout 0.4.0`, `Analyzed phases: 1`, and
`PASS`. The demo is synthetic and offline; it is an installation and integrity
check, not experimental validation. A rerun needs a new output directory, or
an explicit `--overwrite` only after the existing directory has passed
`diffractscout verify` and is a recognized DiffractScout bundle.

## Installation

### Local CIF analysis

```bash
git clone https://github.com/D-sudoasd/DiffractScout.git
cd DiffractScout
python -m pip install -e .
```

### Materials Project support

Use the optional `mp` extra and provide your own key through the environment.
Keep the placeholder below; never commit, paste, or share a real key. Prefer a
secret manager or an interactive shell prompt for automation, and unset/remove
the variable after use. DiffractScout keeps the key in process memory and does
not write it to result bundles.

#### Bash

```bash
python -m pip install -e ".[mp]"
export MP_API_KEY="replace-with-your-key"
diffractscout discover "Ti-Al-V" -o outputs/ti_al_v_candidates
unset MP_API_KEY
```

#### PowerShell

```powershell
python -m pip install -e ".[mp]"
$env:MP_API_KEY = "replace-with-your-key"
diffractscout discover "Ti-Al-V" -o outputs/ti_al_v_candidates
Remove-Item Env:MP_API_KEY
```

### Symmetry prototypes

For ready-to-load starting models, use the desktop **Initial CIFs** menu or:

```bash
diffractscout prepare-cifs TC4 -o outputs/TC4_initial --offline
diffractscout verify outputs/TC4_initial
```

The three Ti phase families work offline with attributed packaged scaffolds.
Read `report.md` and load the CIFs in `initial/`. Without sample-specific
parameters, their lattice and internal coordinates remain prototype values;
nominal chemistry is a starting assumption. For cited per-phase lattice or
partitioned compositions, fill a copy of
[the parameter template](examples/phase_parameters.template.json) and pass
`--parameters your-parameters.json`. Online preparation tries ranked database
prototypes, restores P1 symmetry from actual atoms, checks the single metal
orbit, and falls back to the Ti scaffolds when needed. See the
[initial CIF guide](docs/INITIAL_CIFS.md) for output semantics and limitations.

`run` answers a chemical-system search. For one alpha, beta, or
alpha-double-prime cell, fetch the symmetry prototype and then edit a copy:

```bash
diffractscout fetch-prototypes "Ti-6Al-4V" -o prototypes \
  --phase alpha --phase beta --phase alpha-double-prime
diffractscout adapt prototypes/alpha.cif -o TC4_alpha.cif \
  --nominal tc4 --a 2.935 --c 4.673 \
  --citation "Author, Journal, volume, pages, year, DOI"
```

`fetch-prototypes` does not assign the alloy composition. The COD 1523304
fallback is a Ti–20 at% Nb Cmcm scaffold. `--nominal tc4` is only the
conventional 6 wt% Al, 4 wt% V grade, and a lattice or coordinate change
requires the citation you supply. The package does not read numbers out of
papers. The full sequence, including nominal versus partitioned chemistry, is
in the [CLI guide](docs/CLI.md).

### Optional extras

| Extra | Install | Use |
|---|---|---|
| base | `python -m pip install -e .` | Offline local CIF analysis, CLI/API, synthetic demo and verification |
| `mp` | `python -m pip install -e ".[mp]"` | Materials Project discovery/download and optional provider metadata; requires your own API key |
| `mcp` | `python -m pip install -e ".[mcp]"` | Optional local stdio MCP tools for the shared durable scientific workflow service |
| `figures` | `python -m pip install -e ".[figures]"` | Optional matplotlib rendering path and paper-figure tooling |
| `gui-dnd` | `python -m pip install -e ".[gui-dnd]"` | Optional `tkinterdnd2` file/folder drag-and-drop; button-based GUI use remains available without it |
| `test` | `python -m pip install -e ".[test]"` | Pytest, coverage, Ruff, YAML support, and development checks |
| `release` | `python -m pip install -e ".[release]"` | `build` and `twine` required for a complete local release preflight |

For a formal release, install the wheel attached to its GitHub Release in a
compatible environment. This project does not claim a published PyPI release.

### Development environment

```bash
python -m pip install -e ".[test]"
pytest -q
```

Normal development and test work only needs `.[test]`. Before running the
complete local release preflight, install both test and release tooling with
`python -m pip install -e ".[test,release]"`.

## Five-minute offline verification

The demo uses an explicitly synthetic FCC structure and a synthetic isotropic stiffness tensor. It contains no experimental property values.

```bash
diffractscout demo -o outputs/demo
diffractscout verify outputs/demo
```

Expected terminal result:

```text
Analyzed phases: 1
PASS
```

## Analytic scientific benchmark

The packaged benchmark compares the numerical core with closed-form simple-cubic, BCC, FCC, NaCl, and cubic-elasticity solutions. It writes exact fixtures, expectations, tolerances, software versions, portable runtime metadata, a human-readable report, and a self-verifying SHA-256 manifest.

```bash
diffractscout benchmark -o outputs/analytic_benchmark
```

Expected result:

```text
Checks: 45/45 passed
PASS
```

Set `SOURCE_DATE_EPOCH` when an archive requires reproducible generated timestamps. See [docs/ANALYTIC_BENCHMARKS.md](docs/ANALYTIC_BENCHMARKS.md).

An optional [independent-engine comparison](validation_cases/independent_engines/README.md)
checks the same synthetic CIFs and cubic directional moduli against pymatgen.
CI preserves the numerical reports and dependency versions.

## Analyze local CIF files

```bash
diffractscout analyze path/to/cifs -o outputs/local_cifs
```

Example for 83 keV synchrotron radiation:

```bash
diffractscout analyze path/to/cifs -o outputs/83keV \
  --energy-keV 83 \
  --two-theta-min 0.5 \
  --two-theta-max 15 \
  --step 0.005 \
  --fwhm 0.03
```

When a uniquely paired `{cif_stem}_elasticity.json`, compatible sidecar, or unambiguous elasticity index is present, DiffractScout validates the 6×6 matrix and can populate `young_modulus_hkl_normal_GPa`. Use `--no-elasticity` to disable discovery, copying, and evaluation of all elastic data.

Batch commands use machine-actionable exit codes: `0` for a complete successful analysis, `3` for a usable bundle containing one or more failed items, and `2` when no phase can be analyzed or a fatal input/configuration error occurs. Successful phases and failed items remain separated in `diagnostics.csv`.

## Discover candidate phases

```bash
diffractscout discover "Ti-6Al-4V" -o outputs/ti64_candidates \
  --mode near_stable \
  --e-hull-max 0.05 \
  --max-subsystem-order 3 \
  --max-subsystems 4096 \
  --max-total 100
```

This command records the query and candidate catalogue without downloading structures. Before provider access, DiffractScout estimates the number of chemical-subsystem queries and rejects expansions above `--max-subsystems` (default 4096). This guard prevents accidental combinatorial query growth; raising it is an explicit scope decision.

## Run the complete pipeline

```bash
diffractscout run "Ti-Al-V" -o outputs/ti_al_v \
  --mode near_stable \
  --e-hull-max 0.05 \
  --max-total 50
```

The Materials Project path requests conventional-standard cells by default. Raw/POSCAR-format and IEEE-format tensors are retained numerically for provenance, but both receive `frame_transform_required` because this provider does not persist enough upstream structure orientation to verify a transform into the emitted CIF Cartesian frame. Directional modulus fields remain empty until an explicit verified transformation is supplied. Primitive-cell acquisition therefore requires `--no-elasticity`.

Candidate counts above `--confirm-above` require `--yes`. The GUI applies an explicit maximum-candidate authorization for every download run.

## Result bundle

A successful run is first written to a sibling staging directory, verified, and then moved into place. An existing bundle can be replaced only when its manifest is recognized, its current contents pass integrity verification, and overwrite was explicitly authorized. A failed query, calculation, export, or verification leaves the previous valid bundle in place.

| File | Purpose |
|---|---|
| `inputs/` | Copied local inputs or provider-downloaded CIF and elasticity artifacts |
| `candidate_index.csv` | Candidate identity, subsystem, stability metadata, provider URL |
| `download_index.csv` | Structure download and elasticity-query outcomes, errors, hashes |
| `phase_summary.csv` | CIF hash, selected block, unit cell, space group, occupancy, warnings |
| `peak_reference.csv` | Indexed theoretical reflections and optional `hkl`-normal modulus |
| `pattern_profiles.csv` | Conditional continuous profiles using the selected `profile_model` (only when `include_patterns` is enabled) |
| `elasticity.csv` | Numerical tensors, coordinate frames, source records, warnings |
| `diagnostics.csv` | Structured discovery, download, elasticity, and analysis diagnostics |
| `results.xlsx` | Conditional human-readable workbook when Excel output is enabled |
| `provenance.json` | Settings, effective output flags, definitions, provider metadata, software versions, boundaries |
| `manifest.json` | SHA-256 and byte-size inventory checked by `diffractscout verify` |

The verifier rejects missing files, modified files, malformed entries, duplicate or unsafe paths, symbolic links, and files that are present but absent from the manifest.

## Scientific scope

DiffractScout calculates a kinematic theoretical powder reference from the average CIF structure. It does not perform experimental phase identification, Rietveld/Le Bail/Pawley refinement, quantitative phase analysis, detector calibration, background fitting, preferred-orientation correction, absorption correction, size/strain analysis, or absolute intensity calibration.

The reflection table reports:

```text
I_no_LP   = multiplicity × |F_xray|²
I_with_LP = I_no_LP × LP(θ)
J_with_LP = I_with_LP / V_cell²
J_no_LP   = I_no_LP / V_cell²
```

The legacy fields `material_scattering_factor_R_hkl` and `material_scattering_factor_R_hkl_no_lp` remain as compatibility aliases for the two project-defined `J` channels. They are not crystallographic residual factors, standardized quantitative-phase coefficients, or experimentally calibrated scattering factors.

The continuous pseudo-Voigt profile is a visualization product with user-supplied width and mixing fraction. Resource guards cap both profile-grid size and the conservative reciprocal-lattice candidate estimate before memory-intensive work begins.

The schema field `formula_weight_g_mol` means the expanded crystallographic
unit-cell mass in g/mol: it sums all occupied sites in the unit cell, including
the crystallographic multiplicity `Z`. It is not the empirical formula molar
mass. For continuous profiles, `pattern_axis` selects coordinates transformed
from a uniform `2theta` grid. `d`, `q`, and `g` are not uniformly resampled
axes, and no Jacobian is applied; the canonical schema names remain
`two_theta_deg`, `d_A`, `q_invA`, `g_invA`, `x_axis_mode`, and `x`.

Full equations, units, tensor convention, coordinate-frame rules, structure validation, and exclusions are defined in [docs/SCIENTIFIC_CONTRACTS.md](docs/SCIENTIFIC_CONTRACTS.md).

## Reliability and validation

The offline pytest suite covers composition parsing, subsystem enumeration, case-insensitive and collision-safe CIF collection, CIF block and space-group resolution, crystallographic occupancy conversion, systematic absences, analytic structure factors, Bragg geometry, intensity channels, boundary reflections, stiffness-unit conversion, resource limits, tensor validation, sidecar pairing, provider failure semantics, transactional replacement, spreadsheet safety, workbook schemas, end-to-end export, strict bundle verification, and the JOSS readiness machinery. Its collected-test count is reported by pytest/CI rather than copied into static documentation. The separate analytic suite performs a stable 45 closed-form checks.

GitHub Actions is configured for:

- Ubuntu tests on Python 3.10–3.13 with coverage and Ruff;
- Windows smoke tests;
- a headless Linux GUI startup check under Xvfb;
- wheel build and clean-environment installation;
- the offline scientific demo and bundle verification;
- Open Journals draft-PDF compilation;
- deterministic release evidence archives, monthly reproducibility snapshots, and monthly dependency-update pull requests.

The synthetic suite validates declared numerical contracts. Real-material comparisons and research-use evidence required for a JOSS submission are tracked separately in [docs/VALIDATION.md](docs/VALIDATION.md) and [docs/JOSS_READINESS.md](docs/JOSS_READINESS.md). The scheduled monthly audit records reproducibility at a public commit; it does not count as substantive development unless a resulting discrepancy, dependency update, validation result, documentation improvement, or user report is reviewed and committed publicly.

## Python API

```python
from diffractscout import AnalysisSettings, analyze_cifs

result = analyze_cifs(
    ["path/to/cifs"],
    "outputs/example",
    settings=AnalysisSettings(
        input_mode="energy",
        energy_keV=83.0,
        two_theta_min_deg=0.5,
        two_theta_max_deg=15.0,
        max_profile_points=500_000,
        max_reflection_estimate=1_000_000,
    ),
)
print(result.manifest_path)
print(result.diagnostics)
```

See [docs/API.md](docs/API.md) for provider and lower-level interfaces.

## Architecture and relationship to existing software

DiffractScout uses Gemmi for CIF and crystallographic computation, spglib for an independent symmetry cross-check, and optional `mp-api`/pymatgen for Materials Project access. GSAS-II, pyFAI, and related packages remain appropriate for experimental integration, calibration, fitting, and refinement. DiffractScout stops at candidate screening and auditable theoretical references.

The project integrates and restructures functionality from two MIT-licensed repositories maintained by the same author:

- [`D-sudoasd/PhaseScout`](https://github.com/D-sudoasd/PhaseScout)
- [`D-sudoasd/CIF2Peaks`](https://github.com/D-sudoasd/CIF2Peaks)

Those repositories remain independent and unchanged by this project. Source snapshots, retained behavior, architectural changes, and license notices are documented in [docs/SOURCE_LINEAGE.md](docs/SOURCE_LINEAGE.md) and [NOTICE.md](NOTICE.md). The build-vs-contribute rationale is in [docs/COMPARISON.md](docs/COMPARISON.md).

## JOSS preparation status

The repository includes an MIT license, installable package, tests, analytic and
independent numerical comparisons, CI, documentation, contribution and support
routes, reproducible release packaging, and a JOSS-format manuscript with AI
disclosure. The author reports use in published research; representative
citations and the associated software uses will be added to the submission
record. Public development began on 12 August 2026, so the JOSS requirement for
more than six months of active public history remains outstanding. The project
also tracks its own scientific-validation and engagement criteria separately
from official JOSS requirements. Run `python scripts/check_release.py` for the
current-source software acceptance checks; see [JOSS readiness](docs/JOSS_READINESS.md)
and the [review checklist](docs/JOSS_REVIEW_CHECKLIST.md) for the remaining
submission evidence and author confirmations. The final archive DOI is a
post-review publication step.

## Contributing, support, and citation

- Development and scientific-validation contributions: [CONTRIBUTING.md](CONTRIBUTING.md)
- Reproducible software bugs and feature requests: GitHub Issues
- Security-sensitive reports: [SECURITY.md](SECURITY.md)
- Citation metadata: [CITATION.cff](CITATION.cff)
- Governance and support: [GOVERNANCE.md](GOVERNANCE.md) · [SUPPORT.md](SUPPORT.md)
- Validation-case registry: [validation_cases/README.md](validation_cases/README.md)
- Six-month evidence plan: [docs/JOSS_6_MONTH_PLAN.md](docs/JOSS_6_MONTH_PLAN.md)
- Release procedure: [docs/RELEASE.md](docs/RELEASE.md)

Create a tagged, archived release before citing a specific production version or submitting to JOSS.

## License

MIT. See [LICENSE](LICENSE) and [NOTICE.md](NOTICE.md).

## JOSS preparation

See the [submission guide](docs/joss/README.md) for the manuscript, verified author metadata, research-use evidence and final checks. This repository is being prepared for submission; no JOSS acceptance is claimed.
