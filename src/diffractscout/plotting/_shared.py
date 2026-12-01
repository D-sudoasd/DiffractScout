"""Shared figure presets, array validation, and coordinate geometry for XRD plots."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np

from ..models import PhaseAnalysis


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
