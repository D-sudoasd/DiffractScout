"""Default-on discrete GPU acceleration (CuPy / PyOpenCL float64) with CPU fallback.

DiffractScout enables GPU acceleration automatically (``device="auto"``) on
discrete NVIDIA GPUs while falling back 100% gracefully to vectorized multi-core
NumPy ``float64`` on CPU when no compatible GPU runtime is present or when
``device="cpu"`` / ``DIFFRACTSCOUT_DEVICE=cpu`` / ``SYNRAD_GPU=0`` is set.

Critical multi-GPU rule: workstations with hybrid graphics often expose an
integrated iGPU (e.g. AMD ``gfx1036``, 1 CU, large shared host RAM) alongside a
discrete NVIDIA RTX GPU (e.g. RTX 5060 Ti 16 GB GDDR7, 36 SMs). OpenCL device
ranking NEVER ranks solely by ``global_mem_size``; discrete NVIDIA GPUs
(``vendor_id == 0x10DE``, ``not host_unified_memory``, high compute units) are
always prioritized first.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import math
import os
import sys
import threading
from typing import Any, Literal, Sequence

import gemmi
import numpy as np

ComputeDevice = Literal["auto", "gpu", "cuda", "cupy", "opencl", "cpu"]
COMPUTE_DEVICES = frozenset({"auto", "gpu", "cuda", "cupy", "opencl", "cpu"})
_PROFILE_MODELS = frozenset({"pseudo_voigt", "gaussian", "lorentzian"})
NVIDIA_VENDOR_ID = 0x10DE
_DEFAULT_MAX_VRAM_WORKSPACE_BYTES = 4 * 1024**3  # Cap single scratch buffer at 4 GiB
_MAX_OPENCL_CACHE_ENTRIES = 8
_DOMAIN_VALIDATION_ERRORS = (ValueError, TypeError, KeyError, IndexError, FileNotFoundError)

_OPENCL_KERNEL_SOURCE = r"""
#pragma OPENCL EXTENSION cl_khr_fp64 : enable

__kernel void eval_sf_sq_fp64(
    const int n_hkl,
    const int n_species,
    const int n_sites,
    __global const double* restrict hkl_xyz,
    __global const double* restrict f_species,
    __global const double* restrict site_xyz,
    __global const double* restrict site_occ,
    __global const int* restrict site_species,
    __global double* restrict out_sf_sq
) {
    const int idx = get_global_id(0);
    if (idx >= n_hkl) return;

    const double h = hkl_xyz[idx * 3 + 0];
    const double k = hkl_xyz[idx * 3 + 1];
    const double ell = hkl_xyz[idx * 3 + 2];
    const double two_pi = 6.283185307179586476925286766559;
    const int f_row = idx * n_species;

    double re_sum = 0.0;
    double im_sum = 0.0;

    for (int m = 0; m < n_sites; ++m) {
        const int sp = site_species[m];
        const double fj = f_species[f_row + sp] * site_occ[m];

        const double x = site_xyz[m * 3 + 0];
        const double y = site_xyz[m * 3 + 1];
        const double z = site_xyz[m * 3 + 2];
        const double angle = two_pi * (h * x + k * y + ell * z);
        double s_val;
        double c_val = sincos(angle, &s_val);
        re_sum += fj * c_val;
        im_sum += fj * s_val;
    }

    out_sf_sq[idx] = re_sum * re_sum + im_sum * im_sum;
}

__kernel void eval_profile_fp64(
    const int n_grid,
    const int n_peaks,
    const int model_code,
    const double fwhm,
    const double eta,
    __global const double* restrict grid,
    __global const double* restrict centers,
    __global const double* restrict weights,
    __global double* restrict accum
) {
    const int g = get_global_id(0);
    if (g >= n_grid) return;

    const double x = grid[g];
    const double inv_sigma = (2.0 * 1.1774100225154746910115693264597) / fwhm;
    const double gamma = 0.5 * fwhm;
    const double gamma2 = gamma * gamma;

    double total = accum[g];
    for (int p = 0; p < n_peaks; ++p) {
        const double dx = x - centers[p];
        const double w = weights[p];
        double val = 0.0;
        if (model_code == 1) {
            const double u = dx * inv_sigma;
            val = exp(-0.5 * u * u);
        } else if (model_code == 2) {
            val = gamma2 / (dx * dx + gamma2);
        } else {
            const double u = dx * inv_sigma;
            const double g_part = exp(-0.5 * u * u);
            const double l_part = gamma2 / (dx * dx + gamma2);
            val = eta * l_part + (1.0 - eta) * g_part;
        }
        total += w * val;
    }
    accum[g] = total;
}

__kernel void eval_gram_fp64(
    const int n_rows_a,
    const int n_rows_b,
    const int n_cols,
    __global const double* restrict mat_a,
    __global const double* restrict mat_b,
    __global double* restrict out_gram
) {
    const int i = get_global_id(0);
    const int j = get_global_id(1);
    if (i >= n_rows_a || j >= n_rows_b) return;
    double acc = 0.0;
    const int base_a = i * n_cols;
    const int base_b = j * n_cols;
    for (int k = 0; k < n_cols; ++k) {
        acc += mat_a[base_a + k] * mat_b[base_b + k];
    }
    out_gram[i * n_rows_b + j] = acc;
}
"""


@dataclass(frozen=True)
class OpenCLDeviceCandidate:
    platform_index: int
    device_index: int
    platform_name: str
    device_name: str
    vendor_id: int
    host_unified_memory: bool
    max_compute_units: int
    global_mem_size: int
    fp64_supported: bool
    device: Any = None

    @property
    def is_nvidia_discrete(self) -> bool:
        upper_plat = self.platform_name.upper()
        upper_dev = self.device_name.upper()
        is_nvidia = (
            self.vendor_id == NVIDIA_VENDOR_ID
            or "NVIDIA" in upper_plat
            or "RTX" in upper_dev
            or "GEFORCE" in upper_dev
            or "QUADRO" in upper_dev
            or "TESLA" in upper_dev
        )
        return is_nvidia and not self.host_unified_memory

    @property
    def sort_key(self) -> tuple[int, int, int, int, int]:
        return (
            1 if self.is_nvidia_discrete else 0,
            0 if self.host_unified_memory else 1,
            1 if self.fp64_supported else 0,
            int(self.max_compute_units),
            int(self.global_mem_size),
        )


@dataclass(frozen=True)
class ComputeBackend:
    kind: Literal["cuda", "opencl", "cpu"]
    device_name: str
    free_mem_bytes: int
    total_mem_bytes: int
    compute_units: int = 0
    platform_index: int | None = None
    device_index: int | None = None


_OPENCL_LOCK = threading.RLock()
_OPENCL_RUNTIME_CACHE: OrderedDict[tuple[int, int], tuple[Any, Any, dict[str, Any]]] = OrderedDict()


def default_cpu_workers(task_count: int | None = None, *, cap: int = 16) -> int:
    """Choose a safe multi-core worker count on modern high-core CPUs."""
    logical = os.cpu_count() or 4
    workers = max(1, min(cap, max(2, logical // 2)))
    if task_count is not None and task_count > 0:
        workers = min(workers, task_count)
    return workers


def normalize_device_request(device: str | None = None) -> ComputeDevice:
    """Resolve caller device preference and environment overrides."""
    if device is not None and not isinstance(device, str):
        raise TypeError(f"device must be a string or None; got {type(device).__name__}.")
    raw = (device or "auto").strip().lower()
    if raw not in COMPUTE_DEVICES:
        choices = ", ".join(sorted(COMPUTE_DEVICES))
        raise ValueError(f"Unknown compute device {device!r}; choose one of: {choices}.")
    if raw == "cupy":
        return "cuda"
    if raw != "auto":
        return raw  # type: ignore[return-value]

    env_dev = os.environ.get("DIFFRACTSCOUT_DEVICE", "").strip().lower()
    if env_dev:
        if env_dev not in COMPUTE_DEVICES:
            choices = ", ".join(sorted(COMPUTE_DEVICES))
            raise ValueError(
                f"Invalid DIFFRACTSCOUT_DEVICE={env_dev!r}; choose one of: {choices}."
            )
        if env_dev == "cupy":
            return "cuda"
        if env_dev != "auto":
            return env_dev  # type: ignore[return-value]

    synrad_gpu = os.environ.get("SYNRAD_GPU", "").strip().lower()
    if synrad_gpu in {"0", "false", "no", "off", "cpu"}:
        return "cpu"
    return "auto"


def _is_explicit_gpu_request(requested: ComputeDevice) -> bool:
    return requested in {"cuda", "opencl", "gpu"}


def _is_oom_error(exc: BaseException) -> bool:
    if isinstance(exc, MemoryError):
        return True
    cp = sys.modules.get("cupy")
    if cp is not None:
        oom_cls = getattr(getattr(getattr(cp, "cuda", None), "memory", None), "OutOfMemoryError", None)
        if oom_cls is not None and isinstance(exc, oom_cls):
            return True
    cl = sys.modules.get("pyopencl")
    if cl is not None:
        cl_mem_err = getattr(cl, "MemoryError", None)
        if cl_mem_err is not None and isinstance(exc, cl_mem_err):
            return True
    msg = str(exc).lower()
    return "out of memory" in msg or "mem_object_allocation_failure" in msg


def rank_opencl_devices(platforms: Sequence[Any] | None = None) -> list[OpenCLDeviceCandidate]:
    """Rank OpenCL GPU devices with discrete NVIDIA prioritized over shared-RAM iGPUs."""
    if platforms is None:
        import pyopencl as cl  # type: ignore[import-not-found]

        platforms = cl.get_platforms()
        gpu_flag = int(cl.device_type.GPU)
    else:
        gpu_flag = 4  # OpenCL CL_DEVICE_TYPE_GPU bit

    candidates: list[OpenCLDeviceCandidate] = []
    for p_idx, platform in enumerate(platforms):
        plat_name = str(getattr(platform, "name", "") or "")
        try:
            devices = platform.get_devices()
        except Exception:
            continue
        for d_idx, dev in enumerate(devices):
            dev_type = int(getattr(dev, "type", gpu_flag))
            if not (dev_type & gpu_flag):
                continue
            dev_name = str(getattr(dev, "name", "") or "")
            vendor_id = int(getattr(dev, "vendor_id", 0) or 0)
            unified = bool(getattr(dev, "host_unified_memory", False))
            # Guard known AMD integrated Radeon iGPUs that sometimes omit host_unified_memory
            if "GFX1036" in dev_name.upper() and int(getattr(dev, "max_compute_units", 0) or 0) <= 4:
                unified = True
            double_cfg = int(getattr(dev, "double_fp_config", 0) or 0)
            exts = str(getattr(dev, "extensions", "") or "").lower()
            fp64 = bool(double_cfg) or ("cl_khr_fp64" in exts)
            candidates.append(
                OpenCLDeviceCandidate(
                    platform_index=p_idx,
                    device_index=d_idx,
                    platform_name=plat_name,
                    device_name=dev_name,
                    vendor_id=vendor_id,
                    host_unified_memory=unified,
                    max_compute_units=int(getattr(dev, "max_compute_units", 0) or 0),
                    global_mem_size=int(getattr(dev, "global_mem_size", 0) or 0),
                    fp64_supported=fp64,
                    device=dev,
                )
            )
    candidates.sort(key=lambda item: item.sort_key, reverse=True)
    return candidates


def _probe_cuda_backend() -> ComputeBackend | None:
    try:
        import cupy as cp  # type: ignore[import-not-found]

        count = int(cp.cuda.runtime.getDeviceCount())
        if count < 1:
            return None
        ranked: list[tuple[tuple[int, int, int], int, dict[str, Any]]] = []
        for idx in range(count):
            props = cp.cuda.runtime.getDeviceProperties(idx)
            raw_name = props.get("name", b"CUDA GPU")
            name = raw_name.decode("utf-8", errors="replace") if isinstance(raw_name, bytes) else str(raw_name)
            integrated = bool(props.get("integrated", 0))
            sms = int(props.get("multiProcessorCount", 0))
            total_mem = int(props.get("totalGlobalMem", 0))
            is_rtx = int(("NVIDIA" in name.upper() or "RTX" in name.upper()) and not integrated)
            key = (is_rtx, 0 if integrated else 1, sms * 10**12 + total_mem)
            ranked.append((key, idx, props))
        ranked.sort(key=lambda item: item[0], reverse=True)
        for _key, dev_idx, props in ranked:
            try:
                with cp.cuda.Device(dev_idx):
                    free_mem, total_mem = cp.cuda.runtime.memGetInfo()
                    probe = cp.asarray([1.0, 2.0], dtype=cp.float64)
                    if not np.isfinite(float((probe * 2.0).sum().get())):
                        continue
            except Exception:
                continue
            raw_name = props.get("name", b"CUDA GPU")
            dev_name = raw_name.decode("utf-8", errors="replace") if isinstance(raw_name, bytes) else str(raw_name)
            return ComputeBackend(
                kind="cuda",
                device_name=dev_name,
                free_mem_bytes=int(free_mem),
                total_mem_bytes=int(total_mem),
                compute_units=int(props.get("multiProcessorCount", 0)),
                device_index=dev_idx,
            )
        return None
    except Exception:
        return None


def _get_opencl_runtime(plat_idx: int, dev_idx: int) -> tuple[Any, Any, dict[str, Any]]:
    key = (int(plat_idx), int(dev_idx))
    with _OPENCL_LOCK:
        cached = _OPENCL_RUNTIME_CACHE.get(key)
        if cached is not None:
            _OPENCL_RUNTIME_CACHE.move_to_end(key)
            return cached
        import pyopencl as cl  # type: ignore[import-not-found]

        dev = cl.get_platforms()[key[0]].get_devices()[key[1]]
        ctx = cl.Context(devices=[dev])
        queue = cl.CommandQueue(ctx)
        program = cl.Program(ctx, _OPENCL_KERNEL_SOURCE).build()
        kernels = {
            "sf_sq": cl.Kernel(program, "eval_sf_sq_fp64"),
            "profile": cl.Kernel(program, "eval_profile_fp64"),
            "gram": cl.Kernel(program, "eval_gram_fp64"),
        }
        _OPENCL_RUNTIME_CACHE[key] = (ctx, queue, kernels)
        while len(_OPENCL_RUNTIME_CACHE) > _MAX_OPENCL_CACHE_ENTRIES:
            _OPENCL_RUNTIME_CACHE.popitem(last=False)
        return ctx, queue, kernels


def _probe_opencl_backend() -> ComputeBackend | None:
    try:
        # Reject shared-RAM iGPUs (e.g. AMD gfx1036, 1 CU) so discrete GPUs are selected
        # or computation falls back cleanly to multi-core CPU float64.
        candidates = [
            c for c in rank_opencl_devices() if c.fp64_supported and not c.host_unified_memory
        ]
        for best in candidates:
            try:
                _get_opencl_runtime(best.platform_index, best.device_index)
            except Exception:
                continue
            mem = max(best.global_mem_size, 256 * 1024**2)
            return ComputeBackend(
                kind="opencl",
                device_name=best.device_name,
                free_mem_bytes=int(mem * 0.7),
                total_mem_bytes=int(mem),
                compute_units=best.max_compute_units,
                platform_index=best.platform_index,
                device_index=best.device_index,
            )
        return None
    except Exception:
        return None


def resolve_compute_backend(device: str | None = "auto") -> ComputeBackend:
    """Resolve the active compute backend with graceful CPU fallback."""
    requested = normalize_device_request(device)
    if requested == "cpu":
        return ComputeBackend(
            kind="cpu",
            device_name="CPU (NumPy float64)",
            free_mem_bytes=0,
            total_mem_bytes=0,
            compute_units=os.cpu_count() or 1,
        )
    if requested in {"auto", "gpu", "cuda"}:
        cuda_backend = _probe_cuda_backend()
        if cuda_backend is not None:
            return cuda_backend
        if requested == "cuda":
            return ComputeBackend(
                kind="cpu",
                device_name="CPU (NumPy float64; CUDA unavailable)",
                free_mem_bytes=0,
                total_mem_bytes=0,
                compute_units=os.cpu_count() or 1,
            )
    if requested in {"auto", "gpu", "opencl"}:
        opencl_backend = _probe_opencl_backend()
        if opencl_backend is not None:
            return opencl_backend
        if requested == "opencl":
            return ComputeBackend(
                kind="cpu",
                device_name="CPU (NumPy float64; OpenCL unavailable)",
                free_mem_bytes=0,
                total_mem_bytes=0,
                compute_units=os.cpu_count() or 1,
            )
    return ComputeBackend(
        kind="cpu",
        device_name="CPU (NumPy float64)",
        free_mem_bytes=0,
        total_mem_bytes=0,
        compute_units=os.cpu_count() or 1,
    )


def vram_chunk_rows(
    cols: int,
    *,
    free_mem_bytes: int,
    bytes_per_elem: int = 8,
    overhead_factor: float = 4.0,
    min_rows: int = 64,
    max_rows: int = 131_072,
) -> int:
    """Compute a dynamic batch size using up to 65% of free GPU VRAM."""
    cols = max(1, int(cols))
    if free_mem_bytes <= 0:
        return min(max_rows, max(min_rows, 4096))
    budget = min(int(free_mem_bytes * 0.65), _DEFAULT_MAX_VRAM_WORKSPACE_BYTES)
    bytes_per_row = max(1, int(math.ceil(cols * bytes_per_elem * overhead_factor)))
    rows = budget // bytes_per_row
    return max(min_rows, min(max_rows, int(rows)))


def _extract_it92_symmetry_tables(
    scattering: gemmi.SmallStructure,
    space_group: gemmi.SpaceGroup,
) -> tuple[list[tuple[Any, float]], np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
    """Pack Gemmi IT92 tables and symmetry-expanded fractional sites for float64 kernels.

    Returns ``None`` if any site carries anisotropic ADPs so the caller falls
    back to ``gemmi.StructureFactorCalculatorX`` without losing precision.
    """
    sites = list(scattering.sites)
    ops = list(space_group.operations())
    if not sites or not ops:
        return None
    for site in sites:
        if site.aniso.nonzero():
            return None

    species_map: dict[tuple[int, float], int] = {}
    species_defs: list[tuple[Any, float]] = []
    xyz_rows: list[tuple[float, float, float]] = []
    occ_list: list[float] = []
    sp_idx_list: list[int] = []

    for site in sites:
        occ = float(site.occ)
        if not math.isfinite(occ) or occ <= 0.0:
            continue
        atomic_num = int(site.element.atomic_number)
        u_iso = float(site.u_iso)
        if not math.isfinite(u_iso):
            return None
        sp_key = (atomic_num, u_iso)
        sp_index = species_map.get(sp_key)
        if sp_index is None:
            sp_index = len(species_defs)
            species_map[sp_key] = sp_index
            species_defs.append((site.element.it92, u_iso))
        base_xyz = [float(site.fract.x), float(site.fract.y), float(site.fract.z)]
        for op in ops:
            tx, ty, tz = op.apply_to_xyz(base_xyz)
            xyz_rows.append((float(tx), float(ty), float(tz)))
            occ_list.append(occ)
            sp_idx_list.append(sp_index)

    if not xyz_rows:
        empty_xyz = np.zeros((3, 0), dtype=np.float64)
        empty_w = np.zeros((0, 0), dtype=np.float64)
        empty_occ = np.zeros((0,), dtype=np.float64)
        empty_idx = np.zeros((0,), dtype=np.int32)
        return [], empty_xyz, empty_w, empty_occ, empty_idx

    xyz_m_3 = np.asarray(xyz_rows, dtype=np.float64)  # (M, 3)
    xyz_3_m = np.ascontiguousarray(xyz_m_3.T)  # (3, M)
    occ_arr = np.asarray(occ_list, dtype=np.float64)  # (M,)
    sp_idx_arr = np.asarray(sp_idx_list, dtype=np.int32)  # (M,)
    w_m_s = np.zeros((len(occ_list), len(species_defs)), dtype=np.float64)
    w_m_s[np.arange(len(occ_list)), sp_idx_arr] = occ_arr
    return species_defs, xyz_3_m, w_m_s, occ_arr, sp_idx_arr


def _eval_species_form_factors(
    d_sub: np.ndarray,
    species_defs: list[tuple[Any, float]],
) -> np.ndarray:
    """Evaluate exact Gemmi IT92 atomic form factors × isotropic Debye-Waller in float64."""
    stol2 = 0.25 / (d_sub * d_sub)
    n_sub = stol2.shape[0]
    n_sp = len(species_defs)
    f_s = np.empty((n_sub, n_sp), dtype=np.float64)
    eight_pi2 = 8.0 * (math.pi**2)
    for s_idx, (it92, u_iso) in enumerate(species_defs):
        calc_sf = it92.calculate_sf
        f0_col = np.fromiter((calc_sf(float(s_val)) for s_val in stol2), dtype=np.float64, count=n_sub)
        if u_iso != 0.0:
            f0_col = f0_col * np.exp((-eight_pi2 * u_iso) * stol2)
        f_s[:, s_idx] = f0_col
    return f_s


def _sf_sq_cpu_numpy(
    hkls: np.ndarray,
    d_spacings: np.ndarray,
    species_defs: list[tuple[Any, float]],
    xyz_3_m: np.ndarray,
    w_m_s: np.ndarray,
) -> np.ndarray:
    n_hkl = hkls.shape[0]
    if n_hkl == 0 or xyz_3_m.shape[1] == 0:
        return np.zeros(n_hkl, dtype=np.float64)
    out = np.empty(n_hkl, dtype=np.float64)
    chunk = max(256, min(16_384, 2_000_000 // max(1, xyz_3_m.shape[1])))
    two_pi = 2.0 * np.pi

    for start in range(0, n_hkl, chunk):
        end = min(n_hkl, start + chunk)
        h_sub = hkls[start:end]
        d_sub = d_spacings[start:end]
        f_s = _eval_species_form_factors(d_sub, species_defs)
        angles = two_pi * (h_sub @ xyz_3_m)
        re_s = np.cos(angles) @ w_m_s
        im_s = np.sin(angles) @ w_m_s
        re_tot = np.sum(f_s * re_s, axis=1)
        im_tot = np.sum(f_s * im_s, axis=1)
        out[start:end] = re_tot * re_tot + im_tot * im_tot
    return out


def _validate_sf_inputs(
    hkls: Sequence[tuple[int, int, int]] | np.ndarray,
    d_spacings: Sequence[float] | np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    raw_hkls = np.asarray(hkls, dtype=np.float64)
    if raw_hkls.size == 0:
        if raw_hkls.ndim > 2 or (raw_hkls.ndim == 2 and raw_hkls.shape[1] != 3):
            raise ValueError(f"hkls must have shape (N, 3); got {raw_hkls.shape}.")
        hkl_arr = np.empty((0, 3), dtype=np.float64)
    else:
        if raw_hkls.ndim != 2 or raw_hkls.shape[1] != 3:
            raise ValueError(f"hkls must have shape (N, 3); got {raw_hkls.shape}.")
        hkl_arr = np.ascontiguousarray(raw_hkls, dtype=np.float64)

    raw_d = np.asarray(d_spacings, dtype=np.float64)
    if raw_d.ndim != 1:
        raise ValueError(f"d_spacings must be a 1D sequence; got shape {raw_d.shape}.")
    d_arr = np.ascontiguousarray(raw_d, dtype=np.float64)

    if hkl_arr.shape[0] != d_arr.shape[0]:
        raise ValueError(
            f"hkls length ({hkl_arr.shape[0]}) must match d_spacings length ({d_arr.shape[0]})."
        )
    if hkl_arr.size > 0 and not np.all(np.isfinite(hkl_arr)):
        raise ValueError("hkls must contain finite numeric Miller indices.")
    if d_arr.size > 0 and (not np.all(np.isfinite(d_arr)) or np.any(d_arr <= 0.0)):
        raise ValueError("d_spacings must contain finite positive values.")
    return hkl_arr, d_arr


def compute_structure_factors_sq(
    scattering: gemmi.SmallStructure,
    space_group: gemmi.SpaceGroup,
    hkls: Sequence[tuple[int, int, int]] | np.ndarray,
    d_spacings: Sequence[float] | np.ndarray,
    *,
    device: str | None = "auto",
) -> tuple[np.ndarray, str]:
    """Evaluate kinematic X-ray ``|F_hkl|^2`` in ``float64`` on GPU (default) or CPU."""
    hkl_arr, d_arr = _validate_sf_inputs(hkls, d_spacings)
    n_hkl = hkl_arr.shape[0]
    requested = normalize_device_request(device)
    backend = resolve_compute_backend(requested)
    if n_hkl == 0:
        return np.empty(0, dtype=np.float64), backend.kind

    packed = _extract_it92_symmetry_tables(scattering, space_group)
    if packed is None:
        calc = gemmi.StructureFactorCalculatorX(scattering.cell)
        values = np.array(
            [
                float(abs(calc.calculate_sf_from_small_structure(scattering, (int(h), int(k), int(ell)))) ** 2)
                for h, k, ell in hkl_arr
            ],
            dtype=np.float64,
        )
        return values, "cpu-gemmi"

    species_defs, xyz_3_m, w_m_s, occ_arr, sp_idx_arr = packed
    if xyz_3_m.shape[1] == 0:
        return np.zeros(n_hkl, dtype=np.float64), backend.kind

    if backend.kind == "cuda":
        try:
            import cupy as cp  # type: ignore[import-not-found]

            dev_idx = backend.device_index or 0
            with cp.cuda.Device(dev_idx):
                free_mem, _ = cp.cuda.runtime.memGetInfo()
                chunk = vram_chunk_rows(
                    max(xyz_3_m.shape[1], len(species_defs) * 4),
                    free_mem_bytes=int(free_mem),
                    bytes_per_elem=8,
                    overhead_factor=5.0,
                )
                xyz_gpu = cp.asarray(xyz_3_m, dtype=cp.float64)
                w_gpu = cp.asarray(w_m_s, dtype=cp.float64)
                out = np.empty(n_hkl, dtype=np.float64)
                two_pi = 2.0 * math.pi

                pos = 0
                while pos < n_hkl:
                    step = min(chunk, n_hkl - pos)
                    try:
                        f_s_host = _eval_species_form_factors(d_arr[pos : pos + step], species_defs)
                        h_gpu = cp.asarray(hkl_arr[pos : pos + step], dtype=cp.float64)
                        f_s_gpu = cp.asarray(f_s_host, dtype=cp.float64)
                        angles = two_pi * (h_gpu @ xyz_gpu)
                        re_tot = cp.sum(f_s_gpu * (cp.cos(angles) @ w_gpu), axis=1)
                        im_tot = cp.sum(f_s_gpu * (cp.sin(angles) @ w_gpu), axis=1)
                        out[pos : pos + step] = cp.asnumpy(re_tot * re_tot + im_tot * im_tot)
                        pos += step
                    except (MemoryError, cp.cuda.memory.OutOfMemoryError):
                        cp.get_default_memory_pool().free_all_blocks()
                        if chunk <= 64:
                            raise
                        chunk = max(64, chunk // 2)
                return out, "cuda"
        except _DOMAIN_VALIDATION_ERRORS:
            raise
        except Exception as exc:
            if _is_explicit_gpu_request(requested) and not _is_oom_error(exc):
                if requested == "gpu":
                    opencl_fallback = _probe_opencl_backend()
                    if opencl_fallback is not None:
                        backend = opencl_fallback
                    else:
                        raise
                else:
                    raise

    if backend.kind == "opencl":
        try:
            import pyopencl as cl  # type: ignore[import-not-found]

            ctx, queue, kernels = _get_opencl_runtime(
                int(backend.platform_index or 0), int(backend.device_index or 0)
            )
            mf = cl.mem_flags
            xyz_m_3 = np.ascontiguousarray(xyz_3_m.T, dtype=np.float64)
            chunk = vram_chunk_rows(
                xyz_m_3.shape[0],
                free_mem_bytes=backend.free_mem_bytes,
                bytes_per_elem=8,
                overhead_factor=2.0,
            )
            out = np.empty(n_hkl, dtype=np.float64)
            with _OPENCL_LOCK:
                xyz_buf = cl.Buffer(ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=xyz_m_3)
                occ_buf = cl.Buffer(ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=occ_arr)
                idx_buf = cl.Buffer(ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=sp_idx_arr)
                pos = 0
                while pos < n_hkl:
                    step = min(chunk, n_hkl - pos)
                    h_sub = np.ascontiguousarray(hkl_arr[pos : pos + step], dtype=np.float64)
                    f_sub = np.ascontiguousarray(
                        _eval_species_form_factors(d_arr[pos : pos + step], species_defs),
                        dtype=np.float64,
                    )
                    out_sub = np.empty(step, dtype=np.float64)
                    h_buf = cl.Buffer(ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=h_sub)
                    f_buf = cl.Buffer(ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=f_sub)
                    out_buf = cl.Buffer(ctx, mf.WRITE_ONLY, out_sub.nbytes)
                    kernels["sf_sq"](
                        queue,
                        (int(step),),
                        None,
                        np.int32(step),
                        np.int32(len(species_defs)),
                        np.int32(xyz_m_3.shape[0]),
                        h_buf,
                        f_buf,
                        xyz_buf,
                        occ_buf,
                        idx_buf,
                        out_buf,
                    )
                    cl.enqueue_copy(queue, out_sub, out_buf).wait()
                    out[pos : pos + step] = out_sub
                    pos += step
            return out, "opencl"
        except _DOMAIN_VALIDATION_ERRORS:
            raise
        except Exception as exc:
            if _is_explicit_gpu_request(requested) and not _is_oom_error(exc):
                raise

    return _sf_sq_cpu_numpy(hkl_arr, d_arr, species_defs, xyz_3_m, w_m_s), "cpu"


def _profile_cpu_numpy(
    grid: np.ndarray,
    centers: np.ndarray,
    weights: np.ndarray,
    fwhm_deg: float,
    profile_model: str,
    profile_eta: float,
) -> np.ndarray:
    profile = np.zeros(grid.shape[0], dtype=np.float64)
    sigma = fwhm_deg / (2.0 * math.sqrt(2.0 * math.log(2.0)))
    gamma = 0.5 * fwhm_deg
    gamma2 = gamma * gamma
    chunk = max(32, min(1024, 4_000_000 // max(1, grid.shape[0])))

    for start in range(0, centers.shape[0], chunk):
        end = min(centers.shape[0], start + chunk)
        dx = grid[:, None] - centers[None, start:end]
        w_sub = weights[start:end]
        if profile_model == "gaussian":
            basis = np.exp(-0.5 * (dx / sigma) ** 2)
        elif profile_model == "lorentzian":
            basis = gamma2 / (dx * dx + gamma2)
        else:
            basis = profile_eta * (gamma2 / (dx * dx + gamma2)) + (1.0 - profile_eta) * np.exp(
                -0.5 * (dx / sigma) ** 2
            )
        profile += basis @ w_sub
    return profile


def compute_powder_profile(
    grid: np.ndarray,
    centers: Sequence[float] | np.ndarray,
    weights: Sequence[float] | np.ndarray,
    fwhm_deg: float,
    *,
    profile_model: str = "pseudo_voigt",
    profile_eta: float = 0.5,
    device: str | None = "auto",
    normalize_max: float | None = 100.0,
) -> tuple[np.ndarray, str]:
    """Synthesize a broadened ``float64`` powder profile on GPU (default) or CPU."""
    if profile_model not in _PROFILE_MODELS:
        choices = ", ".join(sorted(_PROFILE_MODELS))
        raise ValueError(f"Unknown profile_model {profile_model!r}; choose one of: {choices}.")
    fwhm = float(fwhm_deg)
    if not math.isfinite(fwhm) or fwhm <= 0.0:
        raise ValueError(f"fwhm_deg must be a finite positive number; got {fwhm_deg!r}.")
    eta = float(profile_eta)
    if not math.isfinite(eta) or not (0.0 <= eta <= 1.0):
        raise ValueError(f"profile_eta must be finite and in [0, 1]; got {profile_eta!r}.")
    if normalize_max is not None:
        norm_target = float(normalize_max)
        if not math.isfinite(norm_target) or norm_target < 0.0:
            raise ValueError(f"normalize_max must be None or a finite non-negative number; got {normalize_max!r}.")
    else:
        norm_target = None

    grid_raw = np.asarray(grid, dtype=np.float64)
    if grid_raw.ndim != 1:
        raise ValueError(f"grid must be 1D; got shape {grid_raw.shape}.")
    grid_arr = np.ascontiguousarray(grid_raw, dtype=np.float64)

    c_raw = np.asarray(centers, dtype=np.float64)
    w_raw = np.asarray(weights, dtype=np.float64)
    if c_raw.ndim != 1 or w_raw.ndim != 1:
        raise ValueError(f"centers and weights must be 1D; got shapes {c_raw.shape} and {w_raw.shape}.")
    if c_raw.shape != w_raw.shape:
        raise ValueError(
            f"centers length ({c_raw.shape[0]}) must match weights length ({w_raw.shape[0]})."
        )

    requested = normalize_device_request(device)
    backend = resolve_compute_backend(requested)
    if grid_arr.size == 0:
        return np.empty(0, dtype=np.float64), backend.kind

    valid = np.isfinite(w_raw) & np.isfinite(c_raw)
    c_arr = np.ascontiguousarray(c_raw[valid], dtype=np.float64)
    w_arr = np.ascontiguousarray(w_raw[valid], dtype=np.float64)
    if c_arr.size == 0:
        return np.zeros_like(grid_arr, dtype=np.float64), backend.kind

    used_backend = "cpu"
    profile: np.ndarray | None = None

    if backend.kind == "cuda":
        try:
            import cupy as cp  # type: ignore[import-not-found]

            dev_idx = backend.device_index or 0
            with cp.cuda.Device(dev_idx):
                free_mem, _ = cp.cuda.runtime.memGetInfo()
                peak_chunk = vram_chunk_rows(
                    grid_arr.size,
                    free_mem_bytes=int(free_mem),
                    bytes_per_elem=8,
                    overhead_factor=3.5,
                    min_rows=16,
                    max_rows=16_384,
                )
                g_gpu = cp.asarray(grid_arr, dtype=cp.float64)
                acc_gpu = cp.zeros(grid_arr.size, dtype=cp.float64)
                sigma = fwhm / (2.0 * math.sqrt(2.0 * math.log(2.0)))
                gamma = 0.5 * fwhm
                gamma2 = gamma * gamma

                pos = 0
                while pos < c_arr.size:
                    step = min(peak_chunk, c_arr.size - pos)
                    try:
                        c_gpu = cp.asarray(c_arr[pos : pos + step], dtype=cp.float64)
                        w_gpu = cp.asarray(w_arr[pos : pos + step], dtype=cp.float64)
                        dx = g_gpu[:, None] - c_gpu[None, :]
                        if profile_model == "gaussian":
                            basis = cp.exp(-0.5 * (dx / sigma) ** 2)
                        elif profile_model == "lorentzian":
                            basis = gamma2 / (dx * dx + gamma2)
                        else:
                            basis = eta * (gamma2 / (dx * dx + gamma2)) + (1.0 - eta) * cp.exp(
                                -0.5 * (dx / sigma) ** 2
                            )
                        acc_gpu += basis @ w_gpu
                        pos += step
                    except (MemoryError, cp.cuda.memory.OutOfMemoryError):
                        cp.get_default_memory_pool().free_all_blocks()
                        if peak_chunk <= 16:
                            raise
                        peak_chunk = max(16, peak_chunk // 2)
                profile = cp.asnumpy(acc_gpu)
                used_backend = "cuda"
        except _DOMAIN_VALIDATION_ERRORS:
            raise
        except Exception as exc:
            if _is_explicit_gpu_request(requested) and not _is_oom_error(exc):
                if requested == "gpu":
                    opencl_fallback = _probe_opencl_backend()
                    if opencl_fallback is not None:
                        backend = opencl_fallback
                        profile = None
                    else:
                        raise
                else:
                    raise
            profile = None

    if profile is None and backend.kind == "opencl":
        try:
            import pyopencl as cl  # type: ignore[import-not-found]

            ctx, queue, kernels = _get_opencl_runtime(
                int(backend.platform_index or 0), int(backend.device_index or 0)
            )
            mf = cl.mem_flags
            model_code = 1 if profile_model == "gaussian" else (2 if profile_model == "lorentzian" else 0)
            acc_host = np.zeros(grid_arr.size, dtype=np.float64)
            peak_chunk = 4096
            with _OPENCL_LOCK:
                g_buf = cl.Buffer(ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=grid_arr)
                acc_buf = cl.Buffer(ctx, mf.READ_WRITE | mf.COPY_HOST_PTR, hostbuf=acc_host)
                for pos in range(0, c_arr.size, peak_chunk):
                    c_sub = np.ascontiguousarray(c_arr[pos : pos + peak_chunk], dtype=np.float64)
                    w_sub = np.ascontiguousarray(w_arr[pos : pos + peak_chunk], dtype=np.float64)
                    c_buf = cl.Buffer(ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=c_sub)
                    w_buf = cl.Buffer(ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=w_sub)
                    kernels["profile"](
                        queue,
                        (int(grid_arr.size),),
                        None,
                        np.int32(grid_arr.size),
                        np.int32(c_sub.size),
                        np.int32(model_code),
                        np.float64(fwhm),
                        np.float64(eta),
                        g_buf,
                        c_buf,
                        w_buf,
                        acc_buf,
                    )
                cl.enqueue_copy(queue, acc_host, acc_buf).wait()
            profile = acc_host
            used_backend = "opencl"
        except _DOMAIN_VALIDATION_ERRORS:
            raise
        except Exception as exc:
            if _is_explicit_gpu_request(requested) and not _is_oom_error(exc):
                raise
            profile = None

    if profile is None:
        profile = _profile_cpu_numpy(grid_arr, c_arr, w_arr, fwhm, profile_model, eta)
        used_backend = "cpu"

    if norm_target is not None and profile.size:
        peak_max = float(np.max(profile))
        if peak_max > 0.0:
            profile = profile / peak_max * norm_target
    return profile, used_backend


def _safe_row_norms_numpy(mat: np.ndarray) -> np.ndarray:
    max_abs = np.max(np.abs(mat), axis=1)
    safe_scale = np.where(max_abs > 0.0, max_abs, 1.0)
    scaled = np.where((max_abs > 0.0)[:, None], mat / safe_scale[:, None], 0.0)
    return np.linalg.norm(scaled, axis=1) * max_abs


def _unit_rows_numpy(mat: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    max_abs = np.max(np.abs(mat), axis=1)
    safe_scale = np.where(max_abs > 0.0, max_abs, 1.0)
    scaled = np.where((max_abs > 0.0)[:, None], mat / safe_scale[:, None], 0.0)
    scaled_norms = np.linalg.norm(scaled, axis=1)
    safe_sn = np.where(scaled_norms > 0.0, scaled_norms, 1.0)
    unit = np.ascontiguousarray(
        np.where((scaled_norms > 0.0)[:, None], scaled / safe_sn[:, None], 0.0),
        dtype=np.float64,
    )
    return unit, scaled_norms * max_abs


def _unit_vector_numpy(vec: np.ndarray) -> tuple[np.ndarray, float]:
    max_abs = float(np.max(np.abs(vec))) if vec.size else 0.0
    if max_abs <= 0.0:
        return np.zeros_like(vec, dtype=np.float64), 0.0
    scaled = vec / max_abs
    scaled_norm = float(np.linalg.norm(scaled))
    if scaled_norm <= 0.0:
        return np.zeros_like(vec, dtype=np.float64), 0.0
    return np.ascontiguousarray(scaled / scaled_norm, dtype=np.float64), scaled_norm * max_abs


def _reference_fit_metrics_numpy(
    clean_mat: np.ndarray,
    m_norms: np.ndarray,
    ref_vec: np.ndarray,
    r_norm: float,
    raw_cos_ref: np.ndarray,
) -> dict[str, np.ndarray]:
    safe_m_norms = np.where(m_norms > 0.0, m_norms, 1.0)
    scales = np.where(
        (m_norms > 0.0) & (r_norm > 0.0),
        np.maximum(0.0, raw_cos_ref * (r_norm / safe_m_norms)),
        0.0,
    )
    diff = scales[:, None] * clean_mat - ref_vec[None, :]
    diff_norms = _safe_row_norms_numpy(diff)
    rmse = diff_norms / math.sqrt(clean_mat.shape[1])
    ref_span = float(np.max(ref_vec) - np.min(ref_vec))
    nrmse = rmse / ref_span if ref_span > 0.0 else np.full_like(rmse, np.nan)
    r_pct = (
        100.0 * (diff_norms / r_norm)
        if r_norm > 0.0
        else np.full_like(rmse, np.nan)
    )
    return {
        "optimal_scale": scales,
        "nrmse": nrmse,
        "profile_r_pct": r_pct,
    }


def correlate_profile_matrix(
    candidate_matrix: np.ndarray,
    reference_profile: np.ndarray | None = None,
    *,
    device: str | None = "auto",
) -> dict[str, Any]:
    """Batched GPU/CPU ``float64`` Pearson & cosine correlation across candidate phases.

    Preserves finite-value masks: columns where ``reference_profile`` (or any
    candidate row) is ``NaN``/``Inf`` are excluded before correlation.
    """
    mat = np.asarray(candidate_matrix, dtype=np.float64)
    if mat.ndim != 2 or mat.shape[0] < 1 or mat.shape[1] < 2:
        raise ValueError("candidate_matrix must have shape (n_candidates >= 1, n_points >= 2).")

    finite_mask = np.all(np.isfinite(mat), axis=0)
    ref_vec: np.ndarray | None = None
    if reference_profile is not None:
        ref_raw = np.asarray(reference_profile, dtype=np.float64)
        if ref_raw.ndim != 1:
            raise ValueError(f"reference_profile must be 1D; got shape {ref_raw.shape}.")
        if ref_raw.shape[0] != mat.shape[1]:
            raise ValueError(
                f"reference_profile length ({ref_raw.shape[0]}) must match candidate_matrix columns ({mat.shape[1]})."
            )
        finite_mask &= np.isfinite(ref_raw)
        ref_vec = np.ascontiguousarray(ref_raw[finite_mask], dtype=np.float64)

    valid_points = int(np.count_nonzero(finite_mask))
    if valid_points < 2:
        raise ValueError("At least 2 finite overlapping grid points are required for phase correlation.")

    clean_mat = np.ascontiguousarray(mat[:, finite_mask], dtype=np.float64)
    requested = normalize_device_request(device)
    backend = resolve_compute_backend(requested)

    if backend.kind == "cuda":
        try:
            import cupy as cp  # type: ignore[import-not-found]

            with cp.cuda.Device(backend.device_index or 0):
                def _cp_unit_rows(arr: Any) -> tuple[Any, Any]:
                    max_abs = cp.max(cp.abs(arr), axis=1)
                    safe_scale = cp.where(max_abs > 0.0, max_abs, 1.0)
                    scaled = cp.where((max_abs > 0.0)[:, None], arr / safe_scale[:, None], 0.0)
                    sn = cp.linalg.norm(scaled, axis=1)
                    safe_sn = cp.where(sn > 0.0, sn, 1.0)
                    unit = cp.where((sn > 0.0)[:, None], scaled / safe_sn[:, None], 0.0)
                    return unit, sn * max_abs

                def _cp_unit_vec(vec: Any) -> tuple[Any, float]:
                    max_abs = float(cp.max(cp.abs(vec)).get())
                    if max_abs <= 0.0:
                        return cp.zeros_like(vec), 0.0
                    scaled = vec / max_abs
                    sn = float(cp.linalg.norm(scaled).get())
                    if sn <= 0.0:
                        return cp.zeros_like(vec), 0.0
                    return scaled / sn, sn * max_abs

                m_gpu = cp.asarray(clean_mat, dtype=cp.float64)
                unit_m, m_norms = _cp_unit_rows(m_gpu)
                safe_m_norms = cp.where(m_norms > 0.0, m_norms, 1.0)
                cosine_mat = cp.clip(unit_m @ unit_m.T, -1.0, 1.0)

                centered = m_gpu - cp.mean(m_gpu, axis=1, keepdims=True)
                unit_c, _ = _cp_unit_rows(centered)
                pearson_mat = cp.clip(unit_c @ unit_c.T, -1.0, 1.0)

                result: dict[str, Any] = {
                    "pairwise_pearson": cp.asnumpy(pearson_mat),
                    "pairwise_cosine": cp.asnumpy(cosine_mat),
                    "matched_grid_points": valid_points,
                    "compute_backend": "cuda",
                }
                if ref_vec is not None:
                    r_gpu = cp.asarray(ref_vec, dtype=cp.float64)
                    r_unit, r_norm = _cp_unit_vec(r_gpu)
                    raw_cos_ref = unit_m @ r_unit
                    cos_ref = cp.clip(raw_cos_ref, -1.0, 1.0)

                    rc_unit, _ = _cp_unit_vec(r_gpu - cp.mean(r_gpu))
                    pear_ref = cp.clip(unit_c @ rc_unit, -1.0, 1.0)

                    scales = cp.where(
                        (m_norms > 0.0) & (r_norm > 0.0),
                        cp.maximum(0.0, raw_cos_ref * (r_norm / safe_m_norms)),
                        0.0,
                    )
                    diff = scales[:, None] * m_gpu - r_gpu[None, :]
                    _, diff_norms = _cp_unit_rows(diff)
                    rmse = diff_norms / math.sqrt(valid_points)
                    ref_span = float((cp.max(r_gpu) - cp.min(r_gpu)).get())
                    nrmse = rmse / ref_span if ref_span > 0.0 else cp.full_like(rmse, np.nan)
                    r_pct = (
                        100.0 * (diff_norms / r_norm)
                        if r_norm > 0.0
                        else cp.full_like(rmse, np.nan)
                    )
                    result.update(
                        {
                            "reference_pearson": cp.asnumpy(pear_ref),
                            "reference_cosine": cp.asnumpy(cos_ref),
                            "optimal_scale": cp.asnumpy(scales),
                            "nrmse": cp.asnumpy(nrmse),
                            "profile_r_pct": cp.asnumpy(r_pct),
                        }
                    )
                return result
        except _DOMAIN_VALIDATION_ERRORS:
            raise
        except Exception as exc:
            if _is_oom_error(exc):
                cp_mod = sys.modules.get("cupy")
                if cp_mod is not None:
                    cp_mod.get_default_memory_pool().free_all_blocks()
            elif _is_explicit_gpu_request(requested):
                if requested == "gpu":
                    opencl_fallback = _probe_opencl_backend()
                    if opencl_fallback is not None:
                        backend = opencl_fallback
                    else:
                        raise
                else:
                    raise

    unit_m_np, m_norms_np = _unit_rows_numpy(clean_mat)
    centered_np = clean_mat - np.mean(clean_mat, axis=1, keepdims=True)
    unit_c_np, _ = _unit_rows_numpy(centered_np)

    if backend.kind == "opencl":
        try:
            import pyopencl as cl  # type: ignore[import-not-found]

            ctx, queue, kernels = _get_opencl_runtime(
                int(backend.platform_index or 0), int(backend.device_index or 0)
            )
            mf = cl.mem_flags

            def _cl_gram(a_arr: np.ndarray, b_arr: np.ndarray) -> np.ndarray:
                ra, cols = a_arr.shape
                rb = b_arr.shape[0]
                out_g = np.empty((ra, rb), dtype=np.float64)
                with _OPENCL_LOCK:
                    a_buf = cl.Buffer(ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=a_arr)
                    b_buf = cl.Buffer(ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=b_arr)
                    o_buf = cl.Buffer(ctx, mf.WRITE_ONLY, out_g.nbytes)
                    kernels["gram"](
                        queue,
                        (int(ra), int(rb)),
                        None,
                        np.int32(ra),
                        np.int32(rb),
                        np.int32(cols),
                        a_buf,
                        b_buf,
                        o_buf,
                    )
                    cl.enqueue_copy(queue, out_g, o_buf).wait()
                return out_g

            cosine_cl = np.clip(_cl_gram(unit_m_np, unit_m_np), -1.0, 1.0)
            pearson_cl = np.clip(_cl_gram(unit_c_np, unit_c_np), -1.0, 1.0)
            res_cl: dict[str, Any] = {
                "pairwise_pearson": pearson_cl,
                "pairwise_cosine": cosine_cl,
                "matched_grid_points": valid_points,
                "compute_backend": "opencl",
            }
            if ref_vec is not None:
                r_unit, r_norm = _unit_vector_numpy(ref_vec)
                rc_unit, _ = _unit_vector_numpy(ref_vec - np.mean(ref_vec))
                raw_cos_cl = _cl_gram(unit_m_np, np.ascontiguousarray(r_unit[None, :]))[:, 0]
                cos_ref_cl = np.clip(raw_cos_cl, -1.0, 1.0)
                pear_ref_cl = np.clip(
                    _cl_gram(unit_c_np, np.ascontiguousarray(rc_unit[None, :]))[:, 0], -1.0, 1.0
                )
                res_cl.update(
                    {
                        "reference_pearson": pear_ref_cl,
                        "reference_cosine": cos_ref_cl,
                        **_reference_fit_metrics_numpy(
                            clean_mat, m_norms_np, ref_vec, r_norm, raw_cos_cl
                        ),
                    }
                )
            return res_cl
        except _DOMAIN_VALIDATION_ERRORS:
            raise
        except Exception as exc:
            if _is_explicit_gpu_request(requested) and not _is_oom_error(exc):
                raise

    cosine_np = np.clip(unit_m_np @ unit_m_np.T, -1.0, 1.0)
    pearson_np = np.clip(unit_c_np @ unit_c_np.T, -1.0, 1.0)

    result_np: dict[str, Any] = {
        "pairwise_pearson": pearson_np,
        "pairwise_cosine": cosine_np,
        "matched_grid_points": valid_points,
        "compute_backend": "cpu",
    }
    if ref_vec is not None:
        r_unit, r_norm = _unit_vector_numpy(ref_vec)
        rc_unit, _ = _unit_vector_numpy(ref_vec - np.mean(ref_vec))
        raw_cos_np = unit_m_np @ r_unit
        result_np.update(
            {
                "reference_pearson": np.clip(unit_c_np @ rc_unit, -1.0, 1.0),
                "reference_cosine": np.clip(raw_cos_np, -1.0, 1.0),
                **_reference_fit_metrics_numpy(
                    clean_mat, m_norms_np, ref_vec, r_norm, raw_cos_np
                ),
            }
        )
    return result_np
