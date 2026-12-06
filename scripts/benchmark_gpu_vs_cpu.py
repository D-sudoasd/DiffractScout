#!/usr/bin/env python3
"""Reproducible end-to-end RTX 5060 Ti (CuPy / OpenCL) vs CPU float64 benchmark.

Measures wall-clock latency (host prep + H2D/D2H transfers + kernel compute +
output assembly) across DiffractScout's production diffraction and correlation
workloads, verifying float64 numerical parity against ``device="cpu"``.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import statistics
import sys
import tempfile
import time
from typing import Any, Callable

import gemmi
import numpy as np

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPOSITORY_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from diffractscout import (  # noqa: E402
    AnalysisSettings,
    correlate_candidate_phases,
    resolve_compute_backend,
)
from diffractscout.diffraction import simulate_powder_pattern  # noqa: E402
from diffractscout.gpu import (  # noqa: E402
    compute_powder_profile,
    compute_structure_factors_sq,
)
from diffractscout.structure import load_structure  # noqa: E402

RTOL = 1e-12
ATOL = 1e-11


def _write_p1_64_site_supercell_cif(
    cif_path: Path,
    *,
    a_A: float,
    b_A: float,
    c_A: float,
    alpha_deg: float = 91.5,
    beta_deg: float = 92.0,
    gamma_deg: float = 89.0,
) -> Path:
    """Create a genuine low-symmetry P 1 64-site Ti-Nb supercell CIF."""
    rng = np.random.default_rng(20261206)
    lines = [
        "data_p1_64site_tibb_bench",
        f"_cell_length_a    {a_A:.6f}",
        f"_cell_length_b    {b_A:.6f}",
        f"_cell_length_c    {c_A:.6f}",
        f"_cell_angle_alpha {alpha_deg:.4f}",
        f"_cell_angle_beta  {beta_deg:.4f}",
        f"_cell_angle_gamma {gamma_deg:.4f}",
        "_space_group_name_H-M_alt 'P 1'",
        "_space_group_IT_number 1",
        "loop_",
        "_atom_site_label",
        "_atom_site_type_symbol",
        "_atom_site_fract_x",
        "_atom_site_fract_y",
        "_atom_site_fract_z",
        "_atom_site_occupancy",
        "_atom_site_U_iso_or_equiv",
    ]
    idx = 0
    for ix in range(4):
        for iy in range(4):
            for iz in range(4):
                elem = "Nb" if (ix + iy + iz) % 5 == 0 else "Ti"
                dx, dy, dz = rng.uniform(-0.012, 0.012, size=3)
                fx = (ix + 0.25 + dx) / 4.0
                fy = (iy + 0.25 + dy) / 4.0
                fz = (iz + 0.25 + dz) / 4.0
                u_iso = 0.008 + 0.002 * ((idx % 3) + 1)
                lines.append(
                    f"{elem}{idx + 1} {elem} {fx:.6f} {fy:.6f} {fz:.6f} 1.000000 {u_iso:.6f}"
                )
                idx += 1
    cif_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return cif_path


def _max_abs_and_rel_diff(candidate: np.ndarray, reference: np.ndarray) -> tuple[float, float]:
    cand = np.asarray(candidate, dtype=np.float64)
    ref = np.asarray(reference, dtype=np.float64)
    mask = np.isfinite(cand) & np.isfinite(ref)
    if not np.any(mask):
        return 0.0, 0.0
    abs_err = np.abs(cand[mask] - ref[mask])
    max_abs = float(np.max(abs_err))
    denom = np.maximum(np.abs(ref[mask]), ATOL)
    max_rel = float(np.max(abs_err / denom))
    return max_abs, max_rel


def _measure_cupy_peak_vram_mib(fn: Callable[[], Any]) -> tuple[Any, float, float]:
    import cupy as cp  # type: ignore[import-not-found]

    pool = cp.get_default_memory_pool()
    cp.cuda.runtime.deviceSynchronize()
    free_before, total_bytes = cp.cuda.runtime.memGetInfo()
    pool_before = int(pool.total_bytes())
    t0 = time.perf_counter()
    out = fn()
    cp.cuda.runtime.deviceSynchronize()
    elapsed = time.perf_counter() - t0
    free_after, _ = cp.cuda.runtime.memGetInfo()
    pool_after = int(pool.total_bytes())
    peak_bytes = max(pool_after, max(0, int(free_before) - int(free_after)) + pool_before)
    return out, elapsed, peak_bytes / (1024.0 * 1024.0)


def _reset_cupy_pool_if_loaded() -> None:
    cp = sys.modules.get("cupy")
    if cp is not None:
        cp.get_default_memory_pool().free_all_blocks()


def _time_workload(
    fn: Callable[[], Any],
    *,
    backend_kind: str,
    warmup: int,
    repeats: int,
) -> tuple[Any, list[float], float]:
    if backend_kind == "cuda":
        _reset_cupy_pool_if_loaded()
    last_out: Any = None
    peak_vram_mib = 0.0
    for _ in range(warmup):
        if backend_kind == "cuda":
            last_out, _, vram = _measure_cupy_peak_vram_mib(fn)
            peak_vram_mib = max(peak_vram_mib, vram)
        else:
            last_out = fn()
    timings: list[float] = []
    for _ in range(repeats):
        if backend_kind == "cuda":
            last_out, elapsed, vram = _measure_cupy_peak_vram_mib(fn)
            peak_vram_mib = max(peak_vram_mib, vram)
        else:
            t0 = time.perf_counter()
            last_out = fn()
            elapsed = time.perf_counter() - t0
        timings.append(elapsed)
    return last_out, timings, peak_vram_mib


def _make_benchmark_backends() -> list[tuple[str, str, Any]]:
    backends: list[tuple[str, str, Any]] = []
    for label, req in (("cupy", "cupy"), ("opencl", "opencl"), ("cpu", "cpu")):
        resolved = resolve_compute_backend(req)
        if label != "cpu" and resolved.kind == "cpu":
            continue
        backends.append((label, req, resolved))
    return backends


def _build_supercell_hkl_inputs(
    structure: Any,
    *,
    d_min_A: float,
    wavelength_A: float = 1.5406,
) -> tuple[Any, Any, list[tuple[int, int, int]], np.ndarray, np.ndarray, np.ndarray]:
    small = structure.structure_factor_structure or structure.small_structure
    sg = structure.space_group_object
    cell = small.cell
    miller = gemmi.make_miller_array(cell, sg, d_min_A, 0.0, False)
    hkls: list[tuple[int, int, int]] = []
    d_vals: list[float] = []
    two_thetas: list[float] = []
    lp_vals: list[float] = []
    for raw_hkl in miller:
        hkl = tuple(int(v) for v in raw_hkl)
        if hkl == (0, 0, 0):
            continue
        d_sp = float(cell.calculate_d(hkl))
        arg = wavelength_A / (2.0 * d_sp)
        if arg <= 0.0 or arg >= 1.0:
            continue
        theta = math.asin(arg)
        tt = math.degrees(2.0 * theta)
        if tt < 5.0 or tt > 120.0:
            continue
        denom = (math.sin(theta) ** 2) * math.cos(theta)
        if denom <= 1e-12:
            continue
        lp = (1.0 + math.cos(2.0 * theta) ** 2) / denom
        hkls.append(hkl)
        d_vals.append(d_sp)
        two_thetas.append(tt)
        lp_vals.append(lp)
    return (
        small,
        sg,
        hkls,
        np.asarray(d_vals, dtype=np.float64),
        np.asarray(two_thetas, dtype=np.float64),
        np.asarray(lp_vals, dtype=np.float64),
    )


def run_benchmarks(*, repeats: int = 5, warmup: int = 1) -> dict[str, Any]:
    if repeats < 1:
        raise ValueError("--repeats must be >= 1.")
    if warmup < 0:
        raise ValueError("--warmup must be >= 0.")

    active_backends = _make_benchmark_backends()
    report: dict[str, Any] = {
        "repeats": repeats,
        "warmup": warmup,
        "tolerances": {"rtol": RTOL, "atol": ATOL},
        "backends": {
            label: {
                "kind": info.kind,
                "device_name": info.device_name,
                "total_vram_mib": round(info.total_mem_bytes / (1024.0 * 1024.0), 1),
                "compute_units": info.compute_units,
            }
            for label, _req, info in active_backends
        },
        "workloads": [],
    }

    with tempfile.TemporaryDirectory(prefix="diffractscout_bench_") as tmp_dir:
        tmp = Path(tmp_dir)
        # Workload 1: E2E simulate_powder_pattern (P1 64-site, ~1,800 reflections x 23,001 pts)
        cif_e2e = _write_p1_64_site_supercell_cif(
            tmp / "p1_64site_e2e.cif", a_A=8.55, b_A=8.55, c_A=8.55
        )
        struct_e2e = load_structure(cif_e2e)
        settings_base = AnalysisSettings(
            two_theta_min_deg=5.0,
            two_theta_max_deg=120.0,
            step_deg=0.005,
            fwhm_deg=0.12,
            profile_model="pseudo_voigt",
            profile_eta=0.5,
            include_elasticity=False,
            device="cpu",
        )

        # Workload 2: Direct large-HKL compute_structure_factors_sq + compute_powder_profile
        cif_kernel = _write_p1_64_site_supercell_cif(
            tmp / "p1_64site_large.cif", a_A=13.10, b_A=13.10, c_A=13.10
        )
        struct_kernel = load_structure(cif_kernel)
        small_k, sg_k, hkls_k, d_k, tt_k, lp_k = _build_supercell_hkl_inputs(
            struct_kernel, d_min_A=0.889
        )
        grid_23k = np.linspace(5.0, 120.0, 23_001, dtype=np.float64)

        # Workload 1 execution
        w1_outputs: dict[str, Any] = {}
        w1_rows: list[dict[str, Any]] = []
        for label, req, info in active_backends:
            dev_settings = AnalysisSettings(
                two_theta_min_deg=settings_base.two_theta_min_deg,
                two_theta_max_deg=settings_base.two_theta_max_deg,
                step_deg=settings_base.step_deg,
                fwhm_deg=settings_base.fwhm_deg,
                profile_model=settings_base.profile_model,
                profile_eta=settings_base.profile_eta,
                include_elasticity=False,
                device=req,
            )

            def _run_w1(s: AnalysisSettings = dev_settings) -> Any:
                return simulate_powder_pattern(struct_e2e, s)

            out, times, vram_mib = _time_workload(
                _run_w1, backend_kind=info.kind, warmup=warmup, repeats=repeats
            )
            w1_outputs[label] = out
            w1_rows.append(
                {
                    "backend": label,
                    "resolved_backend": out.metadata["compute_backend"],
                    "device_name": info.device_name,
                    "median_s": statistics.median(times),
                    "min_s": min(times),
                    "peak_vram_mib": vram_mib,
                    "n_reflections": len(out.reflections),
                    "n_grid": int(out.two_theta_grid.size),
                }
            )
        cpu_w1 = w1_outputs["cpu"]
        cpu_w1_med = next(r["median_s"] for r in w1_rows if r["backend"] == "cpu")
        for row in w1_rows:
            out = w1_outputs[row["backend"]]
            max_abs, max_rel = _max_abs_and_rel_diff(
                out.intensity_profile, cpu_w1.intensity_profile
            )
            parity_ok = bool(
                np.allclose(out.intensity_profile, cpu_w1.intensity_profile, rtol=RTOL, atol=ATOL)
            )
            row["speedup_vs_cpu"] = cpu_w1_med / row["median_s"]
            row["max_abs_diff"] = max_abs
            row["max_rel_diff"] = max_rel
            row["parity_ok"] = parity_ok
        report["workloads"].append(
            {
                "name": "simulate_powder_pattern (P1 64-site, 2theta=5..120, step=0.005)",
                "shape": f"{len(cpu_w1.reflections)} HKLs x {cpu_w1.two_theta_grid.size} pts",
                "results": w1_rows,
            }
        )

        # Workload 2 execution
        w2_outputs: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        w2_rows: list[dict[str, Any]] = []
        for label, req, info in active_backends:
            def _run_w2(dev: str = req) -> tuple[np.ndarray, np.ndarray, str]:
                sf_sq, used_sf = compute_structure_factors_sq(
                    small_k, sg_k, hkls_k, d_k, device=dev
                )
                prof, used_prof = compute_powder_profile(
                    grid_23k,
                    tt_k,
                    sf_sq * lp_k,
                    0.12,
                    profile_model="pseudo_voigt",
                    profile_eta=0.5,
                    device=dev,
                    normalize_max=100.0,
                )
                return sf_sq, prof, f"{used_sf}/{used_prof}"

            out, times, vram_mib = _time_workload(
                _run_w2, backend_kind=info.kind, warmup=warmup, repeats=repeats
            )
            w2_outputs[label] = (out[0], out[1])
            w2_rows.append(
                {
                    "backend": label,
                    "resolved_backend": out[2],
                    "device_name": info.device_name,
                    "median_s": statistics.median(times),
                    "min_s": min(times),
                    "peak_vram_mib": vram_mib,
                    "n_reflections": len(hkls_k),
                    "n_grid": int(grid_23k.size),
                }
            )
        cpu_sf2, cpu_prof2 = w2_outputs["cpu"]
        cpu_w2_med = next(r["median_s"] for r in w2_rows if r["backend"] == "cpu")
        for row in w2_rows:
            sf_cur, prof_cur = w2_outputs[row["backend"]]
            abs_sf, rel_sf = _max_abs_and_rel_diff(sf_cur, cpu_sf2)
            abs_p, rel_p = _max_abs_and_rel_diff(prof_cur, cpu_prof2)
            parity_ok = bool(
                np.allclose(sf_cur, cpu_sf2, rtol=RTOL, atol=ATOL)
                and np.allclose(prof_cur, cpu_prof2, rtol=RTOL, atol=ATOL)
            )
            row["speedup_vs_cpu"] = cpu_w2_med / row["median_s"]
            row["max_abs_diff"] = max(abs_sf, abs_p)
            row["max_rel_diff"] = max(rel_sf, rel_p)
            row["parity_ok"] = parity_ok
        report["workloads"].append(
            {
                "name": "compute_structure_factors_sq + compute_powder_profile (P1 64-site large HKL)",
                "shape": f"{len(hkls_k)} HKLs x {grid_23k.size} pts",
                "results": w2_rows,
            }
        )

        # Workload 3: correlate_candidate_phases (16 phases x 23,001 points)
        candidate_cifs = [
            REPOSITORY_ROOT / "examples/inherited_cif2peaks/ti_beta_bcc_im3m.cif",
            REPOSITORY_ROOT / "examples/inherited_cif2peaks/ti_nb_hcp_p63mmc.cif",
            REPOSITORY_ROOT / "examples/inherited_cif2peaks/ti_nb_orthorhombic_cmcm_partial_occupancy.cif",
            REPOSITORY_ROOT / "examples/demo_cifs/synthetic_fcc_al.cif",
        ]
        base_analyses = [
            simulate_powder_pattern(
                load_structure(p),
                AnalysisSettings(
                    two_theta_min_deg=5.0,
                    two_theta_max_deg=120.0,
                    step_deg=0.005,
                    fwhm_deg=0.14,
                    include_elasticity=False,
                    device="cpu",
                ),
            )
            for p in candidate_cifs
        ]
        phases_16 = []
        for idx in range(16):
            src = base_analyses[idx % len(base_analyses)]
            shifted = np.roll(src.intensity_profile, idx * 7)
            phases_16.append(
                type(src)(
                    phase_name=f"{src.phase_name}_{idx}",
                    structure=src.structure,
                    reflections=src.reflections,
                    two_theta_grid=src.two_theta_grid,
                    intensity_profile=shifted,
                    wavelength_A=src.wavelength_A,
                    energy_keV=src.energy_keV,
                    wavelength_source=src.wavelength_source,
                    elastic_tensor=None,
                    warnings=[],
                    metadata=src.metadata,
                )
            )
        ref_y = 1.75 * phases_16[0].intensity_profile + 0.35 * phases_16[5].intensity_profile
        ref_y[100:150] = np.nan
        ref_x = phases_16[0].two_theta_grid

        w3_outputs: dict[str, dict[str, Any]] = {}
        w3_rows: list[dict[str, Any]] = []
        for label, req, info in active_backends:
            def _run_w3(dev: str = req) -> dict[str, Any]:
                return correlate_candidate_phases(phases_16, ref_x, ref_y, device=dev)

            out, times, vram_mib = _time_workload(
                _run_w3, backend_kind=info.kind, warmup=warmup, repeats=repeats
            )
            w3_outputs[label] = out
            w3_rows.append(
                {
                    "backend": label,
                    "resolved_backend": out["compute_backend"],
                    "device_name": info.device_name,
                    "median_s": statistics.median(times),
                    "min_s": min(times),
                    "peak_vram_mib": vram_mib,
                }
            )
        cpu_w3 = w3_outputs["cpu"]
        cpu_w3_med = next(r["median_s"] for r in w3_rows if r["backend"] == "cpu")
        for row in w3_rows:
            cur = w3_outputs[row["backend"]]
            abs_p, rel_p = _max_abs_and_rel_diff(
                cur["pairwise_pearson"], cpu_w3["pairwise_pearson"]
            )
            abs_c, rel_c = _max_abs_and_rel_diff(
                cur["pairwise_cosine"], cpu_w3["pairwise_cosine"]
            )
            cur_ranks = np.array([r.pearson_r for r in cur["rankings"]], dtype=np.float64)
            cpu_ranks = np.array([r.pearson_r for r in cpu_w3["rankings"]], dtype=np.float64)
            abs_r, rel_r = _max_abs_and_rel_diff(cur_ranks, cpu_ranks)
            parity_ok = bool(
                np.allclose(cur["pairwise_pearson"], cpu_w3["pairwise_pearson"], rtol=RTOL, atol=ATOL)
                and np.allclose(cur["pairwise_cosine"], cpu_w3["pairwise_cosine"], rtol=RTOL, atol=ATOL)
                and np.allclose(cur_ranks, cpu_ranks, rtol=RTOL, atol=ATOL)
            )
            row["speedup_vs_cpu"] = cpu_w3_med / row["median_s"]
            row["max_abs_diff"] = max(abs_p, abs_c, abs_r)
            row["max_rel_diff"] = max(rel_p, rel_c, rel_r)
            row["parity_ok"] = parity_ok
        report["workloads"].append(
            {
                "name": "correlate_candidate_phases (16 phases x 23,001 pts)",
                "shape": f"16 x {ref_x.size} pts",
                "results": w3_rows,
            }
        )

    return report


def _print_table(report: dict[str, Any]) -> None:
    print(f"DiffractScout GPU vs CPU E2E Benchmark (repeats={report['repeats']}, warmup={report['warmup']})")
    print("Backends:")
    for label, meta in report["backends"].items():
        print(
            f"  - {label:6s}: {meta['device_name']} "
            f"(kind={meta['kind']}, CUs={meta['compute_units']}, VRAM={meta['total_vram_mib']:.1f} MiB)"
        )
    print()
    for wl in report["workloads"]:
        print(f"Workload: {wl['name']} [{wl['shape']}]")
        header = (
            f"  {'Backend':8s} {'Resolved':13s} {'Median(s)':>10s} {'Min(s)':>10s} "
            f"{'Speedup':>9s} {'VRAM(MiB)':>10s} {'MaxAbs':>10s} {'MaxRel':>10s} {'Parity':>7s}"
        )
        print(header)
        print("  " + "-" * (len(header) - 2))
        for r in wl["results"]:
            vram_str = f"{r['peak_vram_mib']:.2f}" if r["peak_vram_mib"] > 0 else "n/a"
            print(
                f"  {r['backend']:8s} {str(r['resolved_backend']):13s} "
                f"{r['median_s']:10.4f} {r['min_s']:10.4f} {r['speedup_vs_cpu']:8.2f}x "
                f"{vram_str:>10s} {r['max_abs_diff']:10.2e} {r['max_rel_diff']:10.2e} "
                f"{'PASS' if r['parity_ok'] else 'FAIL':>7s}"
            )
        print()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="E2E GPU (RTX 5060 Ti) vs CPU benchmark for DiffractScout.")
    parser.add_argument("--repeats", type=int, default=5, help="Number of timed repetitions per backend (default: 5).")
    parser.add_argument("--warmup", type=int, default=1, help="Number of warmup iterations per backend (default: 1).")
    parser.add_argument("--json", action="store_true", help="Print full JSON report instead of summary table.")
    args = parser.parse_args(argv)

    report = run_benchmarks(repeats=args.repeats, warmup=args.warmup)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        _print_table(report)
    all_ok = all(
        row["parity_ok"]
        for wl in report["workloads"]
        for row in wl["results"]
    )
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
