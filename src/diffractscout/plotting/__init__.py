"""Publication-style powder XRD figure export (SVG/PDF/EPS/PNG/TIFF).

SVG, PDF, and EPS use pure writers (no matplotlib). PNG and TIFF prefer
matplotlib when installed, otherwise a pure-Python raster fallback.
Adapted from CIF2Peaks plotting for DiffractScout PhaseAnalysis.
"""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

import numpy as np

from ..models import PhaseAnalysis
from ..utils import slugify
from ._shared import (
    COLORBLIND_SAFE_COLORS,
    FIGURE_EXPORT_PRESETS,
    FigureExportPreset,
    PUBLICATION_EXPORT_FORMATS,
    PUBLICATION_FONT_STACK,
    _preset,
)
from .raster import (
    _matplotlib_xrd_pattern,
    export_xrd_pattern_png as _export_xrd_pattern_png_impl,
    export_xrd_pattern_tiff as _export_xrd_pattern_tiff_impl,
)
from .vector import (
    export_xrd_pattern_eps,
    export_xrd_pattern_pdf,
    export_xrd_pattern_svg,
)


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
