"""Publication-style powder XRD figure export (SVG/PDF/EPS/PNG/TIFF).

SVG, PDF, and EPS use pure writers (no matplotlib). PNG and TIFF prefer
matplotlib when installed, otherwise a pure-Python raster fallback.
Adapted from CIF2Peaks plotting for DiffractScout PhaseAnalysis.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

import numpy as np

from ..models import PhaseAnalysis
from ..utils import slugify
from .raster import (
    _BITMAP_FONT_5X7,  # noqa: F401
    _draw_dot,  # noqa: F401
    _draw_line,  # noqa: F401
    _draw_pixel,  # noqa: F401
    _draw_text,  # noqa: F401
    _font_scale,  # noqa: F401
    _matplotlib_font_family,  # noqa: F401
    _matplotlib_xrd_figure,  # noqa: F401
    _matplotlib_xrd_pattern,
    _png_chunk,  # noqa: F401
    _png_itxt,  # noqa: F401
    _point_color,  # noqa: F401
    _raster_xrd_pattern,  # noqa: F401
    _rotate_mask,  # noqa: F401
    _text_mask,  # noqa: F401
    _write_png,  # noqa: F401
    _write_tiff,  # noqa: F401
    export_xrd_pattern_png as _export_xrd_pattern_png_impl,
    export_xrd_pattern_tiff as _export_xrd_pattern_tiff_impl,
)
from .vector import (
    _path_chunks,  # noqa: F401
    _pdf_escape,  # noqa: F401
    _polyline,  # noqa: F401
    _ps_escape,  # noqa: F401
    _rgb01,  # noqa: F401
    export_xrd_pattern_eps,
    export_xrd_pattern_pdf,
    export_xrd_pattern_svg,
)


@dataclass(frozen=True)
class FigureExportPreset:
    width_in: float
    height_in: float
    dpi: int
    font_family: str
    label_font_pt: float
    tick_font_pt: float
    title_font_pt: float
    legend_font_pt: float
    line_width_pt: float
    marker_size_pt: float
    axis_width_pt: float
    color_cycle: tuple[str, ...]
    scientific_colormap: str
    constrained_layout: bool = True


# Prefer fonts commonly present on Windows/Linux; avoid Helvetica-only warnings.
PUBLICATION_FONT_STACK = "DejaVu Sans, Arial, Microsoft YaHei, sans-serif"
COLORBLIND_SAFE_COLORS = ("#2f5d8c", "#b24c3f", "#4f7f52", "#6f5b9a", "#8a6f3d")
PUBLICATION_EXPORT_FORMATS = ("svg", "pdf", "eps", "png", "tif")

FIGURE_EXPORT_PRESETS: dict[str, FigureExportPreset] = {
    "single_column": FigureExportPreset(
        width_in=3.35,
        height_in=2.35,
        dpi=600,
        font_family=PUBLICATION_FONT_STACK,
        label_font_pt=8.0,
        tick_font_pt=7.0,
        title_font_pt=8.5,
        legend_font_pt=7.0,
        line_width_pt=0.9,
        marker_size_pt=3.0,
        axis_width_pt=0.75,
        color_cycle=COLORBLIND_SAFE_COLORS,
        scientific_colormap="viridis",
    ),
    "double_column": FigureExportPreset(
        width_in=7.0,
        height_in=4.2,
        dpi=600,
        font_family=PUBLICATION_FONT_STACK,
        label_font_pt=9.0,
        tick_font_pt=8.0,
        title_font_pt=10.0,
        legend_font_pt=8.0,
        line_width_pt=1.0,
        marker_size_pt=3.5,
        axis_width_pt=0.8,
        color_cycle=COLORBLIND_SAFE_COLORS,
        scientific_colormap="viridis",
    ),
    "presentation": FigureExportPreset(
        width_in=10.0,
        height_in=5.6,
        dpi=300,
        font_family=PUBLICATION_FONT_STACK,
        label_font_pt=18.0,
        tick_font_pt=14.0,
        title_font_pt=20.0,
        legend_font_pt=14.0,
        line_width_pt=2.0,
        marker_size_pt=5.0,
        axis_width_pt=1.2,
        color_cycle=COLORBLIND_SAFE_COLORS,
        scientific_colormap="cividis",
    ),
    "raw_inspection": FigureExportPreset(
        width_in=6.0,
        height_in=3.5,
        dpi=300,
        font_family=PUBLICATION_FONT_STACK,
        label_font_pt=10.0,
        tick_font_pt=9.0,
        title_font_pt=11.0,
        legend_font_pt=9.0,
        line_width_pt=1.2,
        marker_size_pt=4.0,
        axis_width_pt=0.9,
        color_cycle=COLORBLIND_SAFE_COLORS,
        scientific_colormap="gray",
    ),
    "publication": FigureExportPreset(
        width_in=3.5,
        height_in=2.55,
        dpi=600,
        font_family=PUBLICATION_FONT_STACK,
        label_font_pt=8.0,
        tick_font_pt=7.0,
        title_font_pt=8.5,
        legend_font_pt=7.0,
        line_width_pt=0.9,
        marker_size_pt=3.0,
        axis_width_pt=0.75,
        color_cycle=COLORBLIND_SAFE_COLORS,
        scientific_colormap="viridis",
    ),
}


def _preset(name: str) -> FigureExportPreset:
    try:
        return FIGURE_EXPORT_PRESETS[name]
    except KeyError as exc:
        valid = ", ".join(sorted(FIGURE_EXPORT_PRESETS))
        raise ValueError(f"Unknown figure export preset: {name}. Valid presets: {valid}") from exc


def _nice_ticks(lower: float, upper: float, count: int = 5) -> list[float]:
    if not np.isfinite(lower) or not np.isfinite(upper) or upper <= lower:
        return [lower]
    raw_step = (upper - lower) / max(count - 1, 1)
    exponent = np.floor(np.log10(raw_step))
    base = raw_step / (10**exponent)
    if base <= 1.5:
        nice_base = 1.0
    elif base <= 3.0:
        nice_base = 2.0
    elif base <= 7.0:
        nice_base = 5.0
    else:
        nice_base = 10.0
    step = nice_base * (10**exponent)
    first = np.ceil(lower / step) * step
    ticks: list[float] = []
    value = first
    while value <= upper + step * 0.25:
        ticks.append(float(value))
        value += step
    return ticks or [lower, upper]


def _format_tick(value: float) -> str:
    if abs(value) >= 100 or float(value).is_integer():
        return f"{value:.0f}"
    return f"{value:.1f}".rstrip("0").rstrip(".")


def _ascii_plot_title(title: str) -> str:
    """Return a neutral ASCII title for the dependency-free raster path."""

    text = str(title)
    return text if text.isascii() else "Theoretical powder XRD"


def _require_ascii_title(title: str, backend: str) -> str:
    """Return a title supported by the legacy text backend."""

    text = str(title)
    if not text.isascii():
        raise ValueError(
            f"{backend} export cannot render Unicode/non-ASCII titles with its built-in backend; "
            "use SVG or install matplotlib for Unicode title support."
        )
    return text


def _validate_profile_arrays(
    x_values: np.ndarray, y_values: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Validate the numeric profile contract shared by every exporter."""

    if x_values.ndim != 1 or y_values.ndim != 1:
        raise ValueError("Profile x/y arrays must be one-dimensional.")
    if x_values.size == 0 or y_values.size == 0:
        raise ValueError("Profile contains no points to plot.")
    if x_values.size != y_values.size:
        raise ValueError("Profile x/y arrays have different lengths.")
    if not np.all(np.isfinite(x_values)) or not np.all(np.isfinite(y_values)):
        raise ValueError("Profile x/y arrays must contain only finite values (no NaN or Inf).")
    if x_values.size > 1 and not np.all(np.diff(x_values) > 0.0):
        raise ValueError("Profile x values must be strictly monotonic increasing.")
    return x_values, y_values


def _coerce_profile(
    analysis: PhaseAnalysis | None = None,
    *,
    two_theta_grid: np.ndarray | Sequence[float] | None = None,
    intensity_profile: np.ndarray | Sequence[float] | None = None,
    title: str | None = None,
) -> tuple[np.ndarray, np.ndarray, str]:
    if analysis is not None:
        x_values = np.asarray(analysis.two_theta_grid, dtype=float)
        y_values = np.asarray(analysis.intensity_profile, dtype=float)
        plot_title = title if title is not None else (analysis.phase_name or "Theoretical powder XRD")
    else:
        if two_theta_grid is None or intensity_profile is None:
            raise ValueError("Provide PhaseAnalysis or both two_theta_grid and intensity_profile.")
        x_values = np.asarray(two_theta_grid, dtype=float)
        y_values = np.asarray(intensity_profile, dtype=float)
        plot_title = title or "Theoretical powder XRD"
    _validate_profile_arrays(x_values, y_values)
    return x_values, y_values, plot_title


def _profile_plot_geometry(
    x_values: np.ndarray,
    y_values: np.ndarray,
    preset: FigureExportPreset,
    units_per_inch: float,
) -> dict[str, object]:
    _validate_profile_arrays(x_values, y_values)

    width = preset.width_in * units_per_inch
    height = preset.height_in * units_per_inch
    margin_left = max(0.48 * units_per_inch, preset.label_font_pt * 4.5)
    margin_right = max(0.16 * units_per_inch, preset.tick_font_pt * 1.4)
    margin_top = max(0.28 * units_per_inch, preset.title_font_pt * 2.2)
    margin_bottom = max(0.42 * units_per_inch, preset.label_font_pt * 4.0)
    plot_left = margin_left
    plot_bottom = margin_bottom
    plot_width = width - margin_left - margin_right
    plot_height = height - margin_top - margin_bottom

    x_min = float(np.nanmin(x_values))
    x_max = float(np.nanmax(x_values))
    y_max = float(np.nanmax(y_values))
    if y_max <= 0 or not np.isfinite(y_max):
        y_max = 1.0
    y_upper = max(100.0, y_max) * 1.04

    def sx(value: float) -> float:
        return plot_left + (value - x_min) / (x_max - x_min) * plot_width if x_max > x_min else plot_left

    def sy(value: float) -> float:
        return plot_bottom + (value / y_upper) * plot_height

    points = [(sx(float(x)), sy(float(y))) for x, y in zip(x_values, y_values, strict=True)]
    return {
        "width": width,
        "height": height,
        "plot_left": plot_left,
        "plot_bottom": plot_bottom,
        "plot_width": plot_width,
        "plot_height": plot_height,
        "points": points,
        "x_ticks": _nice_ticks(x_min, x_max, 6),
        "y_ticks": _nice_ticks(0.0, y_upper, 5),
        "sx": sx,
        "sy": sy,
    }


def export_xrd_pattern_png(
    output_path: str | Path,
    *,
    two_theta_grid: np.ndarray | Sequence[float],
    intensity_profile: np.ndarray | Sequence[float],
    title: str = "Theoretical XRD pattern",
    preset_name: str = "publication",
) -> Path:
    return _export_xrd_pattern_png_impl(
        output_path,
        two_theta_grid=two_theta_grid,
        intensity_profile=intensity_profile,
        title=title,
        preset_name=preset_name,
        matplotlib_renderer=_matplotlib_xrd_pattern,
    )


def export_xrd_pattern_tiff(
    output_path: str | Path,
    *,
    two_theta_grid: np.ndarray | Sequence[float],
    intensity_profile: np.ndarray | Sequence[float],
    title: str = "Theoretical XRD pattern",
    preset_name: str = "publication",
) -> Path:
    return _export_xrd_pattern_tiff_impl(
        output_path,
        two_theta_grid=two_theta_grid,
        intensity_profile=intensity_profile,
        title=title,
        preset_name=preset_name,
        matplotlib_renderer=_matplotlib_xrd_pattern,
    )


_FORMAT_WRITERS = {
    "svg": export_xrd_pattern_svg,
    "png": export_xrd_pattern_png,
    "pdf": export_xrd_pattern_pdf,
    "eps": export_xrd_pattern_eps,
    "tif": export_xrd_pattern_tiff,
    "tiff": export_xrd_pattern_tiff,
}

_FORMAT_EXTENSIONS = {
    "svg": ".svg",
    "png": ".png",
    "pdf": ".pdf",
    "eps": ".eps",
    "tif": ".tif",
    "tiff": ".tif",
}


def _figure_stem(analysis: PhaseAnalysis, *, index: int | None = None) -> str:
    base = slugify(analysis.phase_name or analysis.structure.cif_path.stem, "phase")
    if index is None:
        return base
    return f"{index:02d}_{base}"


def export_phase_figures(
    analysis: PhaseAnalysis,
    output_dir: str | Path,
    *,
    preset: str = "publication",
    formats: Sequence[str] = ("svg", "png"),
    index: int | None = None,
    title: str | None = None,
) -> list[Path]:
    """Write publication figures for one phase analysis into ``output_dir``.

    Supported formats: svg, png, pdf, eps, tif/tiff.
    SVG/PDF/EPS are pure-Python; PNG/TIFF use matplotlib when available.
    """
    _preset(preset)  # validate early
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    stem = _figure_stem(analysis, index=index)
    plot_title = title if title is not None else analysis.phase_name
    written: list[Path] = []
    seen_extensions: set[str] = set()
    for raw in formats:
        fmt = str(raw).strip().lower().lstrip(".")
        if not fmt:
            continue
        if fmt not in _FORMAT_WRITERS:
            valid = ", ".join(sorted(_FORMAT_WRITERS))
            raise ValueError(f"Unknown figure format: {raw!r}. Valid formats: {valid}")
        ext = _FORMAT_EXTENSIONS[fmt]
        if ext in seen_extensions:
            continue
        seen_extensions.add(ext)
        path = out / f"{stem}{ext}"
        _FORMAT_WRITERS[fmt](
            path,
            two_theta_grid=analysis.two_theta_grid,
            intensity_profile=analysis.intensity_profile,
            title=plot_title,
            preset_name=preset,
        )
        written.append(path)
    return written


__all__ = [
    "COLORBLIND_SAFE_COLORS",
    "FIGURE_EXPORT_PRESETS",
    "FigureExportPreset",
    "PUBLICATION_EXPORT_FORMATS",
    "PUBLICATION_FONT_STACK",
    "export_phase_figures",
    "export_xrd_pattern_eps",
    "export_xrd_pattern_pdf",
    "export_xrd_pattern_png",
    "export_xrd_pattern_svg",
    "export_xrd_pattern_tiff",
]
