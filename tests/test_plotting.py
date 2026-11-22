"""Publication figure export tests."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np
import pytest

from diffractscout.models import AnalysisSettings
from diffractscout.pipeline import analyze_cifs
from diffractscout.plotting import (
    FIGURE_EXPORT_PRESETS,
    export_phase_figures,
    export_xrd_pattern_pdf,
    export_xrd_pattern_png,
    export_xrd_pattern_svg,
)
import diffractscout.plotting as plotting


def test_export_svg_from_synthetic_arrays(tmp_path: Path) -> None:
    two_theta = np.linspace(10.0, 90.0, 401)
    intensity = np.exp(-0.5 * ((two_theta - 38.5) / 0.4) ** 2) * 100.0
    path = tmp_path / "pattern.svg"
    written = export_xrd_pattern_svg(
        path,
        two_theta_grid=two_theta,
        intensity_profile=intensity,
        title="Synthetic FCC Al",
        preset_name="publication",
    )
    assert written == path
    text = path.read_text(encoding="utf-8")
    assert text.startswith("<?xml")
    assert "polyline" in text
    assert "Synthetic FCC Al" in text


def test_export_phase_figures_from_analysis(demo_inputs: Path, tmp_path: Path) -> None:
    result = analyze_cifs(
        [demo_inputs],
        tmp_path / "bundle",
        settings=AnalysisSettings(include_elasticity=False, include_figures=False),
        include_excel=False,
    )
    analysis = result.analyses[0]
    out = tmp_path / "figs"
    paths = export_phase_figures(
        analysis,
        out,
        preset="publication",
        formats=("svg", "png"),
    )
    assert len(paths) == 2
    assert all(path.is_file() for path in paths)
    assert any(path.suffix == ".svg" for path in paths)
    assert any(path.suffix == ".png" for path in paths)
    svg_text = next(path for path in paths if path.suffix == ".svg").read_text(encoding="utf-8")
    assert "polyline" in svg_text
    assert analysis.phase_name in svg_text or "svg" in svg_text.lower()


def test_include_figures_writes_bundle_figures_and_manifest(
    demo_inputs: Path, tmp_path: Path
) -> None:
    output = tmp_path / "with-figures"
    result = analyze_cifs(
        [demo_inputs],
        output,
        settings=AnalysisSettings(include_elasticity=False, include_figures=True),
        include_excel=False,
    )
    assert len(result.analyses) == 1
    figures = list((output / "figures").glob("*.svg"))
    assert figures, "expected figures/*.svg in the result bundle"
    assert all(path.is_file() for path in figures)
    assert list((output / "figures").glob("*.png")), "expected figures/*.png alongside SVG"

    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    figure_entries = [row for row in manifest["files"] if row["path"].startswith("figures/")]
    assert figure_entries
    assert all(row["role"] == "figure" for row in figure_entries)


def test_unknown_preset_and_format_raise(demo_inputs: Path, tmp_path: Path) -> None:
    result = analyze_cifs(
        [demo_inputs],
        tmp_path / "bundle",
        settings=AnalysisSettings(include_elasticity=False),
        include_excel=False,
    )
    analysis = result.analyses[0]
    with pytest.raises(ValueError, match="Unknown figure export preset"):
        export_phase_figures(analysis, tmp_path / "bad-preset", preset="not-a-preset")
    with pytest.raises(ValueError, match="Unknown figure format"):
        export_phase_figures(analysis, tmp_path / "bad-fmt", formats=("webp",))


def test_all_named_presets_are_registered() -> None:
    expected = {"publication", "single_column", "double_column", "presentation", "raw_inspection"}
    assert expected.issubset(FIGURE_EXPORT_PRESETS)


@pytest.mark.parametrize(
    ("x_values", "y_values", "message"),
    [
        ([0.0, 1.0, float("nan")], [1.0, 2.0, 3.0], "finite"),
        ([0.0, 1.0, 2.0], [1.0, float("inf"), 3.0], "finite"),
        ([0.0, 2.0, 1.0], [1.0, 2.0, 3.0], "monotonic"),
    ],
)
def test_export_rejects_invalid_profile_arrays(
    tmp_path: Path, x_values: list[float], y_values: list[float], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        export_xrd_pattern_svg(
            tmp_path / "invalid.svg",
            two_theta_grid=x_values,
            intensity_profile=y_values,
        )


def test_unicode_title_is_preserved_or_rejected_explicitly(tmp_path: Path) -> None:
    x_values = np.linspace(10.0, 20.0, 5)
    y_values = np.linspace(1.0, 5.0, 5)
    title = "铝合金 α 相"
    svg = export_xrd_pattern_svg(
        tmp_path / "unicode.svg",
        two_theta_grid=x_values,
        intensity_profile=y_values,
        title=title,
    )
    assert title in svg.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="Unicode"):
        export_xrd_pattern_pdf(
            tmp_path / "unicode.pdf",
            two_theta_grid=x_values,
            intensity_profile=y_values,
            title=title,
        )


def test_unicode_phase_bundle_uses_ascii_raster_fallback(
    demo_inputs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The base install still emits both figure formats for a Unicode phase."""

    monkeypatch.setattr(plotting, "_matplotlib_xrd_pattern", lambda *_args, **_kwargs: None)
    unicode_inputs = tmp_path / "unicode-inputs"
    unicode_inputs.mkdir()
    cif = unicode_inputs / "铝合金_α.cif"
    shutil.copy2(demo_inputs / "synthetic_fcc_al.cif", cif)
    shutil.copy2(demo_inputs / "synthetic_fcc_al_elasticity.json", unicode_inputs / "铝合金_α_elasticity.json")

    output = tmp_path / "unicode-bundle"
    result = analyze_cifs(
        [unicode_inputs],
        output,
        settings=AnalysisSettings(include_elasticity=False, include_figures=True),
        include_excel=False,
    )

    assert len(result.analyses) == 1
    assert result.analyses[0].phase_name == "铝合金_α"
    assert list((output / "figures").glob("*.svg"))
    pngs = list((output / "figures").glob("*.png"))
    assert pngs
    assert "铝合金_α" in (output / "phase_summary.csv").read_text(encoding="utf-8-sig")
    provenance = json.loads((output / "provenance.json").read_text(encoding="utf-8"))
    assert provenance["phase_metadata"][0]["phase_name"] == "铝合金_α"
    assert b"Theoretical powder XRD" in pngs[0].read_bytes()


def test_unicode_png_title_is_ascii_safe_when_matplotlib_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(plotting, "_matplotlib_xrd_pattern", lambda *_args, **_kwargs: None)
    path = export_xrd_pattern_png(
        tmp_path / "unicode-fallback.png",
        two_theta_grid=np.linspace(10.0, 20.0, 5),
        intensity_profile=np.linspace(1.0, 5.0, 5),
        title="铝合金 α 相",
    )

    payload = path.read_bytes()
    assert path.is_file()
    assert b"Theoretical powder XRD" in payload
    assert "铝合金".encode("utf-8") not in payload


def test_svg_viewbox_matches_72dpi_points_and_tif_tiff_deduplicates(
    demo_inputs: Path, tmp_path: Path
) -> None:
    svg_path = tmp_path / "scaled.svg"
    export_xrd_pattern_svg(
        svg_path,
        two_theta_grid=np.linspace(10.0, 40.0, 50),
        intensity_profile=np.linspace(1.0, 100.0, 50),
        title="ViewBox Test",
        preset_name="publication",
    )
    svg_text = svg_path.read_text(encoding="utf-8")
    # 3.500in * 72 = 252.00, 2.550in * 72 = 183.60
    assert 'viewBox="0 0 252.00 183.60"' in svg_text

    result = analyze_cifs(
        [demo_inputs],
        tmp_path / "bundle",
        settings=AnalysisSettings(include_elasticity=False, include_figures=False),
        include_excel=False,
    )
    written = export_phase_figures(
        result.analyses[0],
        tmp_path / "dedup-figs",
        formats=("tif", "tiff"),
    )
    assert len(written) == 1
    assert written[0].suffix == ".tif"


def test_pdf_rotates_ylabel_and_escapes_newlines_in_title(tmp_path: Path) -> None:
    pdf_path = tmp_path / "rotated.pdf"
    export_xrd_pattern_pdf(
        pdf_path,
        two_theta_grid=np.linspace(10.0, 40.0, 20),
        intensity_profile=np.linspace(1.0, 50.0, 20),
        title="Line1\nLine2",
    )
    raw = pdf_path.read_bytes().decode("latin-1")
    assert "0 1 -1 0 12" in raw
    assert "Tm (Intensity \\(a.u.\\)) Tj" in raw
    assert "% Title: Line1 Line2" in raw
    assert "(Line1\\nLine2)" in raw
