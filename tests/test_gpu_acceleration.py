from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import csv
from dataclasses import dataclass
from pathlib import Path
import sys
import types

import gemmi
import numpy as np
import pytest

from diffractscout import (
    AnalysisSettings,
    correlate_candidate_phases,
    rank_candidate_cifs,
    resolve_compute_backend,
)
from diffractscout.cli import _analysis_settings, build_parser
from diffractscout.diffraction import simulate_powder_pattern
from diffractscout.gpu import (
    compute_powder_profile,
    compute_structure_factors_sq,
    correlate_profile_matrix,
    rank_opencl_devices,
)
from diffractscout.structure import load_structure


@dataclass
class _MockCLDevice:
    name: str
    vendor_id: int
    host_unified_memory: bool
    max_compute_units: int
    global_mem_size: int
    double_fp_config: int = 63
    extensions: str = "cl_khr_fp64"
    type: int = 4  # CL_DEVICE_TYPE_GPU


@dataclass
class _MockCLPlatform:
    name: str
    devices: list[_MockCLDevice]

    def get_devices(self) -> list[_MockCLDevice]:
        return self.devices


def test_opencl_ranking_prefers_discrete_rtx_over_large_shared_ram_igpu() -> None:
    """Verify gfx1036 (36 GiB shared RAM, 1 CU) never outranks RTX 5060 Ti (16 GiB GDDR7, 36 CU)."""
    igpu = _MockCLDevice(
        name="gfx1036",
        vendor_id=0x1002,
        host_unified_memory=True,
        max_compute_units=1,
        global_mem_size=int(36.03 * 1024**3),
    )
    rtx = _MockCLDevice(
        name="NVIDIA GeForce RTX 5060 Ti",
        vendor_id=0x10DE,
        host_unified_memory=False,
        max_compute_units=36,
        global_mem_size=int(15.90 * 1024**3),
    )
    platforms = [
        _MockCLPlatform("AMD Accelerated Parallel Processing", [igpu]),
        _MockCLPlatform("NVIDIA CUDA", [rtx]),
    ]
    ranked = rank_opencl_devices(platforms)
    assert len(ranked) == 2
    assert ranked[0].device_name == "NVIDIA GeForce RTX 5060 Ti"
    assert ranked[0].is_nvidia_discrete is True
    assert ranked[1].device_name == "gfx1036"


def test_default_auto_selects_gpu_when_available_and_supports_cpu_overrides(monkeypatch) -> None:
    assert AnalysisSettings().device == "auto"

    cpu_backend = resolve_compute_backend("cpu")
    assert cpu_backend.kind == "cpu"

    monkeypatch.setenv("SYNRAD_GPU", "0")
    assert resolve_compute_backend("auto").kind == "cpu"
    monkeypatch.delenv("SYNRAD_GPU")

    monkeypatch.setenv("DIFFRACTSCOUT_DEVICE", "cpu")
    assert resolve_compute_backend("auto").kind == "cpu"
    monkeypatch.delenv("DIFFRACTSCOUT_DEVICE")

    parser = build_parser()
    args_default = parser.parse_args(["analyze", "sample.cif", "-o", "out"])
    assert _analysis_settings(args_default).device == "auto"

    args_no_gpu = parser.parse_args(["analyze", "sample.cif", "-o", "out", "--no-gpu"])
    assert _analysis_settings(args_no_gpu).device == "cpu"

    args_opencl = parser.parse_args(["analyze", "sample.cif", "-o", "out", "--device", "opencl"])
    assert _analysis_settings(args_opencl).device == "opencl"


def test_graceful_cpu_fallback_when_gpu_probes_fail(monkeypatch) -> None:
    import diffractscout.gpu as gpu_mod

    monkeypatch.setattr(gpu_mod, "_probe_cuda_backend", lambda: None)
    monkeypatch.setattr(gpu_mod, "_probe_opencl_backend", lambda: None)
    resolved = resolve_compute_backend("auto")
    assert resolved.kind == "cpu"


@pytest.mark.parametrize(
    "cif_relpath",
    [
        "examples/demo_cifs/synthetic_fcc_al.cif",
        "examples/inherited_cif2peaks/ti_nb_hcp_p63mmc.cif",
        "examples/inherited_cif2peaks/ti_nb_orthorhombic_cmcm_partial_occupancy.cif",
    ],
)
def test_gpu_and_cpu_diffraction_numerical_equivalence(cif_relpath: str) -> None:
    root = Path(__file__).resolve().parents[1]
    structure = load_structure(root / cif_relpath)

    cpu_res = simulate_powder_pattern(
        structure,
        AnalysisSettings(
            two_theta_min_deg=5.0,
            two_theta_max_deg=120.0,
            step_deg=0.01,
            profile_model="pseudo_voigt",
            profile_eta=0.45,
            include_elasticity=False,
            device="cpu",
        ),
    )
    auto_res = simulate_powder_pattern(
        structure,
        AnalysisSettings(
            two_theta_min_deg=5.0,
            two_theta_max_deg=120.0,
            step_deg=0.01,
            profile_model="pseudo_voigt",
            profile_eta=0.45,
            include_elasticity=False,
            device="auto",
        ),
    )
    opencl_res = simulate_powder_pattern(
        structure,
        AnalysisSettings(
            two_theta_min_deg=5.0,
            two_theta_max_deg=120.0,
            step_deg=0.01,
            profile_model="pseudo_voigt",
            profile_eta=0.45,
            include_elasticity=False,
            device="opencl",
        ),
    )

    assert len(cpu_res.reflections) == len(auto_res.reflections) == len(opencl_res.reflections)
    for r_cpu, r_auto, r_cl in zip(
        cpu_res.reflections, auto_res.reflections, opencl_res.reflections, strict=True
    ):
        assert r_cpu.hkl == r_auto.hkl == r_cl.hkl
        assert r_auto.structure_factor_sq == pytest.approx(r_cpu.structure_factor_sq, rel=1e-12, abs=1e-12)
        assert r_cl.structure_factor_sq == pytest.approx(r_cpu.structure_factor_sq, rel=1e-12, abs=1e-12)
        assert r_auto.intensity_with_lp == pytest.approx(r_cpu.intensity_with_lp, rel=1e-12, abs=1e-12)
        assert r_cl.intensity_with_lp == pytest.approx(r_cpu.intensity_with_lp, rel=1e-12, abs=1e-12)

    np.testing.assert_allclose(auto_res.intensity_profile, cpu_res.intensity_profile, rtol=1e-12, atol=1e-11)
    np.testing.assert_allclose(opencl_res.intensity_profile, cpu_res.intensity_profile, rtol=1e-12, atol=1e-11)


def test_anisotropic_adp_structure_falls_back_to_exact_gemmi() -> None:
    small = gemmi.SmallStructure()
    small.cell = gemmi.UnitCell(5.0, 6.0, 7.0, 90.0, 100.0, 90.0)
    small.spacegroup_hm = "P 21/c"
    site = gemmi.SmallStructure.Site()
    site.element = gemmi.Element("Fe")
    site.fract = gemmi.Fractional(0.12, 0.34, 0.56)
    site.occ = 1.0
    site.aniso = gemmi.SMat33d(0.01, 0.02, 0.03, 0.001, 0.002, 0.003)
    small.add_site(site)
    small.change_occupancies_to_crystallographic()
    sg = gemmi.find_spacegroup_by_name("P 21/c")

    hkls = [(1, 1, 1), (2, 0, -2), (0, 2, 1)]
    d_vals = [small.cell.calculate_d(h) for h in hkls]
    sf_sq, backend = compute_structure_factors_sq(small, sg, hkls, d_vals, device="auto")
    assert backend == "cpu-gemmi"

    calc = gemmi.StructureFactorCalculatorX(small.cell)
    expected = [abs(calc.calculate_sf_from_small_structure(small, h)) ** 2 for h in hkls]
    np.testing.assert_allclose(sf_sq, expected, rtol=1e-13)


@pytest.mark.parametrize("model", ["pseudo_voigt", "gaussian", "lorentzian"])
def test_powder_profile_models_match_across_backends(model: str) -> None:
    grid = np.linspace(10.0, 80.0, 3501, dtype=np.float64)
    centers = np.array([18.4, 31.2, 44.7, 65.1], dtype=np.float64)
    weights = np.array([120.0, 45.0, 210.0, 80.0], dtype=np.float64)

    prof_cpu, _ = compute_powder_profile(
        grid, centers, weights, 0.18, profile_model=model, profile_eta=0.35, device="cpu"
    )
    prof_auto, _ = compute_powder_profile(
        grid, centers, weights, 0.18, profile_model=model, profile_eta=0.35, device="auto"
    )
    prof_cl, _ = compute_powder_profile(
        grid, centers, weights, 0.18, profile_model=model, profile_eta=0.35, device="opencl"
    )
    np.testing.assert_allclose(prof_auto, prof_cpu, rtol=1e-12, atol=1e-12)
    np.testing.assert_allclose(prof_cl, prof_cpu, rtol=1e-12, atol=1e-12)


def test_multi_cif_candidate_correlation_and_nan_masking() -> None:
    root = Path(__file__).resolve().parents[1]
    cifs = [
        root / "examples/inherited_cif2peaks/ti_beta_bcc_im3m.cif",
        root / "examples/inherited_cif2peaks/ti_nb_hcp_p63mmc.cif",
        root / "examples/inherited_cif2peaks/ti_nb_orthorhombic_cmcm_partial_occupancy.cif",
    ]
    beta_analysis = simulate_powder_pattern(
        load_structure(cifs[0]),
        AnalysisSettings(include_elasticity=False, device="cpu"),
    )
    ref_x = beta_analysis.two_theta_grid.copy()
    ref_y = 2.5 * beta_analysis.intensity_profile.copy()
    # Inject NaNs into reference intensity to verify finite-mask handling
    ref_y[10:25] = np.nan

    report_auto = rank_candidate_cifs(
        cifs,
        ref_x,
        ref_y,
        settings=AnalysisSettings(include_elasticity=False, device="auto"),
    )
    report_cpu = rank_candidate_cifs(
        cifs,
        ref_x,
        ref_y,
        settings=AnalysisSettings(include_elasticity=False, device="cpu"),
    )
    report_cl = correlate_candidate_phases(
        report_cpu["analyses"],
        ref_x,
        ref_y,
        device="opencl",
    )

    assert report_auto["rankings"][0].phase_name == "ti_beta_bcc_im3m"
    assert report_auto["rankings"][0].pearson_r == pytest.approx(1.0, abs=1e-12)
    assert report_auto["rankings"][0].optimal_scale == pytest.approx(2.5, rel=1e-12)
    assert report_auto["matched_grid_points"] == beta_analysis.two_theta_grid.size - 15

    np.testing.assert_allclose(
        report_auto["pairwise_pearson"], report_cpu["pairwise_pearson"], rtol=1e-12, atol=1e-12
    )
    np.testing.assert_allclose(
        report_cl["pairwise_pearson"], report_cpu["pairwise_pearson"], rtol=1e-12, atol=1e-12
    )
    corr_direct = correlate_profile_matrix(
        np.vstack([a.intensity_profile for a in report_cpu["analyses"]]),
        ref_y,
        device="auto",
    )
    assert corr_direct["matched_grid_points"] == beta_analysis.two_theta_grid.size - 15


def test_opencl_probe_rejects_integrated_only_igpu(monkeypatch) -> None:
    """Even if no discrete GPU is exposed, AMD gfx1036 iGPU must be rejected in favor of CPU."""
    import diffractscout.gpu as gpu_mod

    igpu_candidate = gpu_mod.OpenCLDeviceCandidate(
        platform_index=0,
        device_index=0,
        platform_name="AMD Accelerated Parallel Processing",
        device_name="gfx1036",
        vendor_id=0x1002,
        host_unified_memory=True,
        max_compute_units=1,
        global_mem_size=int(36.03 * 1024**3),
        fp64_supported=True,
    )
    monkeypatch.setattr(gpu_mod, "rank_opencl_devices", lambda platforms=None: [igpu_candidate])
    assert gpu_mod._probe_opencl_backend() is None


@pytest.mark.parametrize("device", ["cpu", "opencl", "auto"])
def test_gpu_edge_cases_empty_single_zero_atom_and_views(device: str) -> None:
    root = Path(__file__).resolve().parents[1]
    structure = load_structure(root / "examples/demo_cifs/synthetic_fcc_al.cif")
    small = structure.structure_factor_structure or structure.small_structure
    sg = structure.space_group_object
    assert small is not None and sg is not None

    # Empty HKL list
    sf_empty, _ = compute_structure_factors_sq(small, sg, [], [], device=device)
    assert sf_empty.shape == (0,)
    assert sf_empty.dtype == np.float64

    # Single HKL with non-contiguous, read-only, integer views
    hkls_raw = np.array([[2, 0, 0], [1, 1, 1]], dtype=np.int32)[::-1][:1]
    hkls_raw.setflags(write=False)
    d_raw = np.array([small.cell.calculate_d((2, 0, 0)), small.cell.calculate_d((1, 1, 1))], dtype=np.float64)[::-1][:1]
    d_raw.setflags(write=False)
    sf_one, _ = compute_structure_factors_sq(small, sg, hkls_raw, d_raw, device=device)
    sf_one_cpu, _ = compute_structure_factors_sq(small, sg, [(1, 1, 1)], [small.cell.calculate_d((1, 1, 1))], device="cpu")
    np.testing.assert_allclose(sf_one, sf_one_cpu, rtol=1e-12, atol=1e-12)

    # Zero-atom and zero-occupancy structures
    empty_small = gemmi.SmallStructure()
    empty_small.cell = gemmi.UnitCell(4.0, 4.0, 4.0, 90.0, 90.0, 90.0)
    empty_small.spacegroup_hm = "P 1"
    sf_zero_atom, _ = compute_structure_factors_sq(
        empty_small, gemmi.find_spacegroup_by_name("P 1"), [(1, 0, 0)], [4.0], device=device
    )
    np.testing.assert_array_equal(sf_zero_atom, np.array([0.0]))

    zero_occ = gemmi.SmallStructure()
    zero_occ.cell = gemmi.UnitCell(4.0, 4.0, 4.0, 90.0, 90.0, 90.0)
    zero_occ.spacegroup_hm = "P 1"
    site = gemmi.SmallStructure.Site()
    site.element = gemmi.Element("Al")
    site.fract = gemmi.Fractional(0.0, 0.0, 0.0)
    site.occ = 0.0
    zero_occ.add_site(site)
    sf_zero_occ, _ = compute_structure_factors_sq(
        zero_occ, gemmi.find_spacegroup_by_name("P 1"), [(1, 0, 0)], [4.0], device=device
    )
    np.testing.assert_array_equal(sf_zero_occ, np.array([0.0]))

    # Empty grid, 1-element grid, empty peaks, all-NaN peaks
    prof_empty, _ = compute_powder_profile(np.array([]), [20.0], [10.0], 0.2, device=device)
    assert prof_empty.shape == (0,)

    prof_one, _ = compute_powder_profile(np.array([20.0]), [20.0], [10.0], 0.2, device=device)
    np.testing.assert_allclose(prof_one, np.array([100.0]), rtol=1e-12)

    prof_no_peaks, _ = compute_powder_profile(np.array([10.0, 20.0, 30.0]), [], [], 0.2, device=device)
    np.testing.assert_array_equal(prof_no_peaks, np.zeros(3))

    prof_nan_peaks, _ = compute_powder_profile(
        np.array([10.0, 20.0, 30.0]), [np.nan, 20.0], [10.0, np.nan], 0.2, device=device
    )
    np.testing.assert_array_equal(prof_nan_peaks, np.zeros(3))

    # Negative-stride, read-only, integer dtype grid/centers/weights
    grid_int = np.array([40, 30, 20, 10], dtype=np.uint16)[::-1]
    grid_int.setflags(write=False)
    centers_view = np.array([35.0, 20.0], dtype=np.float64)[::-1]
    centers_view.setflags(write=False)
    weights_int = np.array([50, 100], dtype=np.int32)[::-1]
    weights_int.setflags(write=False)
    prof_view, _ = compute_powder_profile(grid_int, centers_view, weights_int, 1.5, device=device)
    prof_view_cpu, _ = compute_powder_profile(grid_int, centers_view, weights_int, 1.5, device="cpu")
    np.testing.assert_allclose(prof_view, prof_view_cpu, rtol=1e-12, atol=1e-12)


@pytest.mark.parametrize("device", ["cpu", "opencl", "auto"])
def test_gpu_validation_errors_are_not_swallowed(device: str) -> None:
    root = Path(__file__).resolve().parents[1]
    structure = load_structure(root / "examples/demo_cifs/synthetic_fcc_al.cif")
    small = structure.structure_factor_structure or structure.small_structure
    sg = structure.space_group_object
    assert small is not None and sg is not None

    with pytest.raises(ValueError, match="must match"):
        compute_structure_factors_sq(small, sg, [(1, 1, 1), (2, 0, 0)], [2.3], device=device)
    with pytest.raises(ValueError, match="shape"):
        compute_structure_factors_sq(small, sg, [1, 2], [2.3], device=device)
    with pytest.raises(ValueError, match="finite positive"):
        compute_structure_factors_sq(small, sg, [(1, 1, 1)], [0.0], device=device)

    with pytest.raises(ValueError, match="fwhm_deg"):
        compute_powder_profile(np.array([10.0, 20.0]), [15.0], [1.0], 0.0, device=device)
    with pytest.raises(ValueError, match="profile_model"):
        compute_powder_profile(np.array([10.0, 20.0]), [15.0], [1.0], 0.2, profile_model="voigt_bad", device=device)
    with pytest.raises(ValueError, match="profile_eta"):
        compute_powder_profile(np.array([10.0, 20.0]), [15.0], [1.0], 0.2, profile_eta=1.5, device=device)
    with pytest.raises(ValueError, match="must match"):
        compute_powder_profile(np.array([10.0, 20.0]), [15.0, 16.0], [1.0], 0.2, device=device)

    with pytest.raises(ValueError, match="candidate_matrix"):
        correlate_profile_matrix(np.array([1.0, 2.0, 3.0]), device=device)
    with pytest.raises(ValueError, match="finite overlapping"):
        correlate_profile_matrix(np.array([[np.nan, np.nan, np.nan]]), device=device)
    with pytest.raises(ValueError, match="1D"):
        correlate_profile_matrix(np.ones((2, 4)), np.ones((2, 2)), device=device)
    with pytest.raises(ValueError, match="must match"):
        correlate_profile_matrix(np.ones((2, 4)), np.ones(3), device=device)
    with pytest.raises(ValueError, match="Unknown compute device"):
        resolve_compute_backend("tpu")


@pytest.mark.parametrize("device", ["cpu", "opencl", "auto"])
def test_correlate_extreme_magnitudes_and_degenerate_rows(device: str) -> None:
    base = np.array([0.0, 1.0, 3.0, 2.0, 0.5], dtype=np.float64)
    mat = np.vstack([
        np.zeros_like(base),
        np.full_like(base, 5.0),
        base * 1e160,
        base * 1e-160,
    ])
    ref = base * 2.0
    res = correlate_profile_matrix(mat, ref, device=device)
    res_cpu = correlate_profile_matrix(mat, ref, device="cpu")

    np.testing.assert_allclose(res["pairwise_cosine"], res_cpu["pairwise_cosine"], rtol=1e-12, atol=1e-12)
    np.testing.assert_allclose(res["pairwise_pearson"], res_cpu["pairwise_pearson"], rtol=1e-12, atol=1e-12)
    np.testing.assert_allclose(res["reference_pearson"], res_cpu["reference_pearson"], rtol=1e-12, atol=1e-12)
    np.testing.assert_allclose(res["optimal_scale"], res_cpu["optimal_scale"], rtol=1e-12, atol=1e-12)
    assert res["reference_pearson"][2] == pytest.approx(1.0, abs=1e-12)
    assert res["reference_pearson"][3] == pytest.approx(1.0, abs=1e-12)
    assert res["optimal_scale"][2] == pytest.approx(2e-160, rel=1e-12)
    assert res["optimal_scale"][3] == pytest.approx(2e160, rel=1e-12)
    assert res["profile_r_pct"][2] == pytest.approx(0.0, abs=1e-10)
    assert res["profile_r_pct"][3] == pytest.approx(0.0, abs=1e-10)

    # Constant / all-zero reference
    zero_ref = correlate_profile_matrix(np.vstack([base, base * 2.0]), np.zeros_like(base), device=device)
    assert np.all(np.isnan(zero_ref["nrmse"]))
    assert np.all(np.isnan(zero_ref["profile_r_pct"]))
    np.testing.assert_array_equal(zero_ref["optimal_scale"], np.zeros(2))


@pytest.mark.parametrize("device", ["opencl", "auto"])
def test_multithreaded_gpu_concurrency_thread_safety(device: str) -> None:
    """Stress concurrent ThreadPoolExecutor calls against OpenCL/CUDA caches and queues."""
    root = Path(__file__).resolve().parents[1]
    structure = load_structure(root / "examples/inherited_cif2peaks/ti_nb_hcp_p63mmc.cif")
    small = structure.structure_factor_structure or structure.small_structure
    sg = structure.space_group_object
    assert small is not None and sg is not None

    hkls = [(1, 0, 0), (0, 0, 2), (1, 0, 1), (1, 0, 2), (1, 1, 0), (1, 0, 3), (2, 0, 0), (1, 1, 2)]
    d_vals = [small.cell.calculate_d(h) for h in hkls]
    grid = np.linspace(20.0, 90.0, 1401, dtype=np.float64)
    centers = np.array([35.1, 38.4, 40.2, 53.0, 62.9, 70.6, 76.2], dtype=np.float64)
    weights = np.array([30.0, 25.0, 100.0, 18.0, 20.0, 15.0, 16.0], dtype=np.float64)

    expected_sf, _ = compute_structure_factors_sq(small, sg, hkls, d_vals, device="cpu")
    expected_prof, _ = compute_powder_profile(grid, centers, weights, 0.22, device="cpu")
    mat = np.vstack([expected_prof, np.roll(expected_prof, 15), 0.7 * expected_prof + 1.0])
    expected_corr = correlate_profile_matrix(mat, expected_prof * 1.5, device="cpu")

    def _worker(idx: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        sf, _ = compute_structure_factors_sq(small, sg, hkls, d_vals, device=device)
        prof, _ = compute_powder_profile(grid, centers, weights, 0.22, device=device)
        corr = correlate_profile_matrix(mat, expected_prof * 1.5, device=device)
        return sf, prof, corr["reference_pearson"]

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_worker, range(24)))

    for sf, prof, pear in results:
        np.testing.assert_allclose(sf, expected_sf, rtol=1e-12, atol=1e-12)
        np.testing.assert_allclose(prof, expected_prof, rtol=1e-12, atol=1e-12)
        np.testing.assert_allclose(pear, expected_corr["reference_pearson"], rtol=1e-12, atol=1e-12)


def test_device_precedence_and_cupy_alias(monkeypatch) -> None:
    import diffractscout.gpu as gpu_mod

    monkeypatch.delenv("DIFFRACTSCOUT_DEVICE", raising=False)
    monkeypatch.delenv("SYNRAD_GPU", raising=False)

    assert gpu_mod.normalize_device_request("cupy") == "cuda"
    assert gpu_mod.normalize_device_request("  CuPy  ") == "cuda"

    monkeypatch.setenv("SYNRAD_GPU", "0")
    assert gpu_mod.normalize_device_request("auto") == "cpu"
    monkeypatch.setenv("DIFFRACTSCOUT_DEVICE", "auto")
    assert gpu_mod.normalize_device_request("auto") == "cpu"

    # Explicit DIFFRACTSCOUT_DEVICE overrides SYNRAD_GPU=0
    monkeypatch.setenv("DIFFRACTSCOUT_DEVICE", "cupy")
    assert gpu_mod.normalize_device_request("auto") == "cuda"
    monkeypatch.setenv("DIFFRACTSCOUT_DEVICE", "opencl")
    assert gpu_mod.normalize_device_request("auto") == "opencl"

    # Explicit caller device overrides env vars
    assert gpu_mod.normalize_device_request("cpu") == "cpu"
    assert gpu_mod.normalize_device_request("cuda") == "cuda"

    with pytest.raises(TypeError, match="device must be a string or None"):
        gpu_mod.normalize_device_request(123)  # type: ignore[arg-type]


def test_explicit_device_propagates_non_oom_errors_while_auto_falls_back(monkeypatch) -> None:
    import diffractscout.gpu as gpu_mod

    root = Path(__file__).resolve().parents[1]
    structure = load_structure(root / "examples/demo_cifs/synthetic_fcc_al.cif")
    small = structure.structure_factor_structure or structure.small_structure
    sg = structure.space_group_object
    assert small is not None and sg is not None

    hkls = [(1, 1, 1), (2, 0, 0)]
    d_vals = [small.cell.calculate_d(h) for h in hkls]
    grid = np.linspace(20.0, 60.0, 201, dtype=np.float64)
    centers = np.array([38.5, 44.7], dtype=np.float64)
    weights = np.array([100.0, 50.0], dtype=np.float64)
    mat = np.array([[1.0, 2.0, 3.0, 4.0], [2.0, 4.0, 6.0, 8.0]], dtype=np.float64)

    expected_sf, _ = compute_structure_factors_sq(small, sg, hkls, d_vals, device="cpu")
    expected_prof, _ = compute_powder_profile(grid, centers, weights, 0.2, device="cpu")
    expected_corr = correlate_profile_matrix(mat, np.array([1.0, 2.0, 3.0, 4.0]), device="cpu")

    # 1. Mock OpenCL path failing with a non-OOM RuntimeError
    fake_cl_backend = gpu_mod.ComputeBackend(
        kind="opencl",
        device_name="Mock OpenCL",
        free_mem_bytes=1024**3,
        total_mem_bytes=1024**3,
        compute_units=36,
        platform_index=0,
        device_index=0,
    )
    monkeypatch.setattr(gpu_mod, "_probe_cuda_backend", lambda: None)
    monkeypatch.setattr(gpu_mod, "_probe_opencl_backend", lambda: fake_cl_backend)

    def _boom_opencl(*_args, **_kwargs):
        raise RuntimeError("opencl kernel runtime failure")

    # The injected runtime fails before any OpenCL buffer is allocated.
    monkeypatch.setitem(sys.modules, "pyopencl", types.ModuleType("pyopencl"))
    monkeypatch.setattr(gpu_mod, "_get_opencl_runtime", _boom_opencl)
    monkeypatch.delenv("DIFFRACTSCOUT_DEVICE", raising=False)
    monkeypatch.delenv("SYNRAD_GPU", raising=False)

    # "auto" preserves safe fallback to CPU
    sf_auto, sf_b = compute_structure_factors_sq(small, sg, hkls, d_vals, device="auto")
    prof_auto, prof_b = compute_powder_profile(grid, centers, weights, 0.2, device="auto")
    corr_auto = correlate_profile_matrix(mat, np.array([1.0, 2.0, 3.0, 4.0]), device="auto")
    assert sf_b == "cpu" and prof_b == "cpu" and corr_auto["compute_backend"] == "cpu"
    np.testing.assert_allclose(sf_auto, expected_sf, rtol=1e-12)
    np.testing.assert_allclose(prof_auto, expected_prof, rtol=1e-12)
    np.testing.assert_allclose(corr_auto["pairwise_pearson"], expected_corr["pairwise_pearson"], rtol=1e-12)

    # Explicit device="opencl" and DIFFRACTSCOUT_DEVICE="opencl" propagate non-OOM runtime error
    for use_env in (False, True):
        if use_env:
            monkeypatch.setenv("DIFFRACTSCOUT_DEVICE", "opencl")
            req_dev = "auto"
        else:
            monkeypatch.delenv("DIFFRACTSCOUT_DEVICE", raising=False)
            req_dev = "opencl"
        with pytest.raises(RuntimeError, match="opencl kernel runtime failure"):
            compute_structure_factors_sq(small, sg, hkls, d_vals, device=req_dev)
        with pytest.raises(RuntimeError, match="opencl kernel runtime failure"):
            compute_powder_profile(grid, centers, weights, 0.2, device=req_dev)
        with pytest.raises(RuntimeError, match="opencl kernel runtime failure"):
            correlate_profile_matrix(mat, np.array([1.0, 2.0, 3.0, 4.0]), device=req_dev)

    # 2. Mock CUDA/CuPy path failing with a non-OOM RuntimeError without loading real cupy DLLs
    monkeypatch.delenv("DIFFRACTSCOUT_DEVICE", raising=False)
    fake_cuda_backend = gpu_mod.ComputeBackend(
        kind="cuda",
        device_name="Mock CUDA",
        free_mem_bytes=1024**3,
        total_mem_bytes=1024**3,
        compute_units=36,
        device_index=0,
    )
    monkeypatch.setattr(gpu_mod, "_probe_cuda_backend", lambda: fake_cuda_backend)
    monkeypatch.setattr(gpu_mod, "_probe_opencl_backend", lambda: None)

    class _FakeOOM(Exception):
        pass

    class _FakeDevCtx:
        def __init__(self, idx: int) -> None:
            self.idx = idx

        def __enter__(self) -> "_FakeDevCtx":
            raise RuntimeError("cuda kernel launch failure")

        def __exit__(self, *args: object) -> None:
            return None

    fake_cupy = types.SimpleNamespace(
        cuda=types.SimpleNamespace(
            Device=_FakeDevCtx,
            memory=types.SimpleNamespace(OutOfMemoryError=_FakeOOM),
            runtime=types.SimpleNamespace(memGetInfo=lambda: (1024**3, 1024**3)),
        ),
        get_default_memory_pool=lambda: types.SimpleNamespace(free_all_blocks=lambda: None),
    )
    monkeypatch.setitem(sys.modules, "cupy", fake_cupy)

    # "auto" falls back cleanly to CPU
    sf_auto2, sf_b2 = compute_structure_factors_sq(small, sg, hkls, d_vals, device="auto")
    assert sf_b2 == "cpu"
    np.testing.assert_allclose(sf_auto2, expected_sf, rtol=1e-12)

    # Explicit "cuda", "cupy", and DIFFRACTSCOUT_DEVICE="cupy" propagate non-OOM runtime error
    for req_dev, env_val in (("cuda", None), ("cupy", None), ("auto", "cupy")):
        if env_val is not None:
            monkeypatch.setenv("DIFFRACTSCOUT_DEVICE", env_val)
        else:
            monkeypatch.delenv("DIFFRACTSCOUT_DEVICE", raising=False)
        with pytest.raises(RuntimeError, match="cuda kernel launch failure"):
            compute_structure_factors_sq(small, sg, hkls, d_vals, device=req_dev)
        with pytest.raises(RuntimeError, match="cuda kernel launch failure"):
            compute_powder_profile(grid, centers, weights, 0.2, device=req_dev)
        with pytest.raises(RuntimeError, match="cuda kernel launch failure"):
            correlate_profile_matrix(mat, np.array([1.0, 2.0, 3.0, 4.0]), device=req_dev)

    # OOM on explicit device still falls back safely rather than crashing
    assert gpu_mod._is_oom_error(_FakeOOM("out of memory")) is True
    assert gpu_mod._is_oom_error(MemoryError()) is True
    assert gpu_mod._is_oom_error(RuntimeError("generic bug")) is False


def test_is_oom_error_does_not_import_cupy_when_unloaded(monkeypatch) -> None:
    import diffractscout.gpu as gpu_mod

    monkeypatch.delitem(sys.modules, "cupy", raising=False)
    monkeypatch.delitem(sys.modules, "pyopencl", raising=False)
    assert gpu_mod._is_oom_error(RuntimeError("some failure")) is False
    assert "cupy" not in sys.modules
    assert "pyopencl" not in sys.modules


def test_peaktrace_cif_reference_contract_preserved(tmp_path: Path) -> None:
    from diffractscout import analyze_cifs
    from diffractscout.validation import verify_bundle

    assert "compute_profile" in AnalysisSettings.__dataclass_fields__
    root = Path(__file__).resolve().parents[1]
    cif = root / "examples/inherited_cif2peaks/ti_beta_bcc_im3m.cif"
    out_dir = tmp_path / "peaktrace_ref"
    settings = AnalysisSettings(
        input_mode="wavelength",
        wavelength_A=1.5406,
        include_elasticity=False,
        include_patterns=False,
        include_figures=False,
        export_lab_views=False,
        two_theta_min_deg=10.0,
        two_theta_max_deg=100.0,
        compute_profile=False,
        device="cpu",
    )
    result = analyze_cifs([cif], out_dir, settings=settings, include_excel=False)
    assert result.manifest_path.is_file()
    assert verify_bundle(out_dir)["ok"] is True
    with (out_dir / "peak_reference.csv").open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert rows
    for col in ("hkl", "family_label", "cif_sha256", "material_scattering_factor_R_hkl_no_lp"):
        assert col in rows[0]
    assert float(rows[0]["material_scattering_factor_R_hkl_no_lp"]) > 0.0
