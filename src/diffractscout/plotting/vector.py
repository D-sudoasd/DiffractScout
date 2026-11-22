"""Pure-Python SVG, EPS, and PDF vector writers for XRD patterns."""

from __future__ import annotations

import html
from pathlib import Path
from typing import Sequence

import numpy as np


def _polyline(points: Sequence[tuple[float, float]]) -> str:
    return " ".join(f"{x:.2f},{y:.2f}" for x, y in points)


def _rgb01(hex_color: str) -> tuple[float, float, float]:
    color = hex_color.lstrip("#")
    if len(color) != 6:
        return 0.0, 0.0, 0.0
    return tuple(int(color[index : index + 2], 16) / 255.0 for index in (0, 2, 4))


def _pdf_escape(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace("(", "\\(")
        .replace(")", "\\)")
        .replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )


def _ps_escape(text: str) -> str:
    return _pdf_escape(text)


def _comment_safe(text: str) -> str:
    """Keep single-line DSC/PDF metadata comments free of embedded line breaks."""

    return str(text).replace("\r", " ").replace("\n", " ")


def _path_chunks(points: Sequence[tuple[float, float]], move_command: str, line_command: str) -> list[str]:
    if not points:
        return []
    chunks = [f"{points[0][0]:.2f} {points[0][1]:.2f} {move_command}"]
    chunks.extend(f"{x:.2f} {y:.2f} {line_command}" for x, y in points[1:])
    return chunks


def export_xrd_pattern_svg(
    output_path: str | Path,
    *,
    two_theta_grid: np.ndarray | Sequence[float],
    intensity_profile: np.ndarray | Sequence[float],
    title: str = "Theoretical XRD pattern",
    preset_name: str = "publication",
) -> Path:
    from . import _coerce_profile, _format_tick, _preset, _profile_plot_geometry

    preset = _preset(preset_name)
    x_values, y_values, plot_title = _coerce_profile(
        two_theta_grid=two_theta_grid,
        intensity_profile=intensity_profile,
        title=title,
    )
    # SVG font sizes and stroke widths use CSS points (72 user units/inch), so
    # define viewBox on the same 72-dpi coordinate system rather than bitmap px.
    geometry = _profile_plot_geometry(x_values, y_values, preset, 72.0)
    width = float(geometry["width"])
    height = float(geometry["height"])
    plot_left = float(geometry["plot_left"])
    plot_bottom_geom = float(geometry["plot_bottom"])
    plot_width = float(geometry["plot_width"])
    plot_height = float(geometry["plot_height"])
    plot_top = height - (plot_bottom_geom + plot_height)
    plot_bottom_svg = height - plot_bottom_geom
    profile_points = [(float(x), height - float(y)) for x, y in geometry["points"]]
    sx = geometry["sx"]
    sy = geometry["sy"]
    x_ticks = geometry["x_ticks"]
    y_ticks = geometry["y_ticks"]
    axis_color = "#222222"
    line_color = preset.color_cycle[0]
    escaped_title = html.escape(plot_title)

    tick_markup: list[str] = []
    for tick in x_ticks:
        x = float(sx(float(tick)))
        tick_markup.append(
            f'<line x1="{x:.2f}" y1="{plot_bottom_svg:.2f}" x2="{x:.2f}" y2="{plot_bottom_svg + 4:.2f}" '
            f'stroke="{axis_color}" stroke-width="{preset.axis_width_pt:.2f}"/>'
        )
        tick_markup.append(
            f'<text x="{x:.2f}" y="{plot_bottom_svg + preset.tick_font_pt + 6:.2f}" text-anchor="middle" '
            f'font-size="{preset.tick_font_pt:.1f}pt">{_format_tick(float(tick))}</text>'
        )
    for tick in y_ticks:
        y = height - float(sy(float(tick)))
        tick_markup.append(
            f'<line x1="{plot_left - 4:.2f}" y1="{y:.2f}" x2="{plot_left:.2f}" y2="{y:.2f}" '
            f'stroke="{axis_color}" stroke-width="{preset.axis_width_pt:.2f}"/>'
        )
        tick_markup.append(
            f'<text x="{plot_left - 7:.2f}" y="{y + preset.tick_font_pt * 0.35:.2f}" text-anchor="end" '
            f'font-size="{preset.tick_font_pt:.1f}pt">{_format_tick(float(tick))}</text>'
        )

    svg = f'''<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="{preset.width_in:.3f}in" height="{preset.height_in:.3f}in" viewBox="0 0 {width:.2f} {height:.2f}" role="img" aria-label="{escaped_title}">
  <title>{escaped_title}</title>
  <desc>Publication-style theoretical powder XRD profile exported by DiffractScout. Preset: {html.escape(preset_name)}; dpi: {preset.dpi}.</desc>
  <rect width="100%" height="100%" fill="#ffffff"/>
  <g font-family="{html.escape(preset.font_family)}" fill="{axis_color}">
    <text x="{width / 2:.2f}" y="{preset.title_font_pt * 1.8:.2f}" text-anchor="middle" font-size="{preset.title_font_pt:.1f}pt">{escaped_title}</text>
    <line x1="{plot_left:.2f}" y1="{plot_top:.2f}" x2="{plot_left:.2f}" y2="{plot_bottom_svg:.2f}" stroke="{axis_color}" stroke-width="{preset.axis_width_pt:.2f}"/>
    <line x1="{plot_left:.2f}" y1="{plot_bottom_svg:.2f}" x2="{plot_left + plot_width:.2f}" y2="{plot_bottom_svg:.2f}" stroke="{axis_color}" stroke-width="{preset.axis_width_pt:.2f}"/>
    {"".join(tick_markup)}
    <text x="{plot_left + plot_width / 2:.2f}" y="{height - 6:.2f}" text-anchor="middle" font-size="{preset.label_font_pt:.1f}pt">2θ (°)</text>
    <text x="12" y="{plot_top + plot_height / 2:.2f}" transform="rotate(-90 12 {plot_top + plot_height / 2:.2f})" text-anchor="middle" font-size="{preset.label_font_pt:.1f}pt">Intensity (a.u.)</text>
    <polyline points="{_polyline(profile_points)}" fill="none" stroke="{line_color}" stroke-width="{preset.line_width_pt:.2f}" stroke-linecap="round" stroke-linejoin="round"/>
  </g>
</svg>
'''
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(svg, encoding="utf-8")
    return path


def export_xrd_pattern_eps(
    output_path: str | Path,
    *,
    two_theta_grid: np.ndarray | Sequence[float],
    intensity_profile: np.ndarray | Sequence[float],
    title: str = "Theoretical XRD pattern",
    preset_name: str = "publication",
) -> Path:
    from . import _coerce_profile, _format_tick, _preset, _profile_plot_geometry, _require_ascii_title

    preset = _preset(preset_name)
    x_values, y_values, plot_title = _coerce_profile(
        two_theta_grid=two_theta_grid,
        intensity_profile=intensity_profile,
        title=title,
    )
    geometry = _profile_plot_geometry(x_values, y_values, preset, 72.0)
    width = float(geometry["width"])
    height = float(geometry["height"])
    plot_left = float(geometry["plot_left"])
    plot_bottom = float(geometry["plot_bottom"])
    plot_width = float(geometry["plot_width"])
    plot_height = float(geometry["plot_height"])
    points = geometry["points"]
    sx = geometry["sx"]
    sy = geometry["sy"]
    x_ticks = geometry["x_ticks"]
    y_ticks = geometry["y_ticks"]
    red, green, blue = _rgb01(preset.color_cycle[0])
    safe_title = _require_ascii_title(plot_title, "EPS")

    lines = [
        "%!PS-Adobe-3.0 EPSF-3.0",
        f"%%BoundingBox: 0 0 {int(np.ceil(width))} {int(np.ceil(height))}",
        "%%Creator: DiffractScout",
        f"%%Title: {_ps_escape(_comment_safe(safe_title))}",
        "%%XLabel: 2theta (deg)",
        "%%YLabel: Intensity (a.u.)",
        "%%EndComments",
        "/Helvetica findfont 8 scalefont setfont",
        "1 1 1 setrgbcolor",
        f"0 0 {width:.2f} {height:.2f} rectfill",
        "0.133 0.133 0.133 setrgbcolor",
        f"/Helvetica findfont {preset.title_font_pt:.2f} scalefont setfont",
        f"{width / 2:.2f} {height - preset.title_font_pt * 1.8:.2f} moveto ({_ps_escape(safe_title)}) dup stringwidth pop 2 div neg 0 rmoveto show",
        f"{preset.axis_width_pt:.2f} setlinewidth",
        f"{plot_left:.2f} {plot_bottom:.2f} moveto {plot_left:.2f} {plot_bottom + plot_height:.2f} lineto stroke",
        f"{plot_left:.2f} {plot_bottom:.2f} moveto {plot_left + plot_width:.2f} {plot_bottom:.2f} lineto stroke",
        f"/Helvetica findfont {preset.tick_font_pt:.2f} scalefont setfont",
    ]
    for tick in x_ticks:
        x = sx(float(tick))
        label = _format_tick(float(tick))
        lines.extend(
            [
                f"{x:.2f} {plot_bottom:.2f} moveto {x:.2f} {plot_bottom - 4:.2f} lineto stroke",
                f"{x:.2f} {plot_bottom - 15:.2f} moveto ({_ps_escape(label)}) dup stringwidth pop 2 div neg 0 rmoveto show",
            ]
        )
    for tick in y_ticks:
        y = sy(float(tick))
        label = _format_tick(float(tick))
        lines.extend(
            [
                f"{plot_left:.2f} {y:.2f} moveto {plot_left - 4:.2f} {y:.2f} lineto stroke",
                f"{plot_left - 8:.2f} {y - 2:.2f} moveto ({_ps_escape(label)}) dup stringwidth pop neg 0 rmoveto show",
            ]
        )
    lines.extend(
        [
            f"/Helvetica findfont {preset.label_font_pt:.2f} scalefont setfont",
            f"{plot_left + plot_width / 2:.2f} 10 moveto (2theta \\(deg\\)) dup stringwidth pop 2 div neg 0 rmoveto show",
            "gsave",
            f"12 {plot_bottom + plot_height / 2:.2f} translate 90 rotate",
            "(Intensity \\(a.u.\\)) dup stringwidth pop 2 div neg 0 rmoveto show",
            "grestore",
            f"{red:.4f} {green:.4f} {blue:.4f} setrgbcolor",
            f"{preset.line_width_pt:.2f} setlinewidth",
            "newpath",
            *_path_chunks(points, "moveto", "lineto"),
            "stroke",
            "showpage",
            "%%EOF",
        ]
    )
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="ascii")
    return path


def export_xrd_pattern_pdf(
    output_path: str | Path,
    *,
    two_theta_grid: np.ndarray | Sequence[float],
    intensity_profile: np.ndarray | Sequence[float],
    title: str = "Theoretical XRD pattern",
    preset_name: str = "publication",
) -> Path:
    from . import _coerce_profile, _format_tick, _preset, _profile_plot_geometry, _require_ascii_title

    preset = _preset(preset_name)
    x_values, y_values, plot_title = _coerce_profile(
        two_theta_grid=two_theta_grid,
        intensity_profile=intensity_profile,
        title=title,
    )
    geometry = _profile_plot_geometry(x_values, y_values, preset, 72.0)
    width = float(geometry["width"])
    height = float(geometry["height"])
    plot_left = float(geometry["plot_left"])
    plot_bottom = float(geometry["plot_bottom"])
    plot_width = float(geometry["plot_width"])
    plot_height = float(geometry["plot_height"])
    points = geometry["points"]
    sx = geometry["sx"]
    sy = geometry["sy"]
    x_ticks = geometry["x_ticks"]
    y_ticks = geometry["y_ticks"]
    red, green, blue = _rgb01(preset.color_cycle[0])
    safe_title = _require_ascii_title(plot_title, "PDF")

    stream_lines = [
        "% XLabel: 2theta (deg)",
        "% YLabel: Intensity (a.u.)",
        f"% Title: {_pdf_escape(_comment_safe(safe_title))}",
        "1 1 1 rg",
        f"0 0 {width:.2f} {height:.2f} re f",
        "0.133 0.133 0.133 RG",
        "0.133 0.133 0.133 rg",
        f"BT /F1 {preset.title_font_pt:.2f} Tf {width / 2 - len(safe_title) * preset.title_font_pt * 0.25:.2f} {height - preset.title_font_pt * 1.8:.2f} Td ({_pdf_escape(safe_title)}) Tj ET",
        f"{preset.axis_width_pt:.2f} w",
        f"{plot_left:.2f} {plot_bottom:.2f} m {plot_left:.2f} {plot_bottom + plot_height:.2f} l S",
        f"{plot_left:.2f} {plot_bottom:.2f} m {plot_left + plot_width:.2f} {plot_bottom:.2f} l S",
        f"BT /F1 {preset.tick_font_pt:.2f} Tf",
    ]
    for tick in x_ticks:
        x = sx(float(tick))
        label = _format_tick(float(tick))
        stream_lines.append(f"ET {x:.2f} {plot_bottom:.2f} m {x:.2f} {plot_bottom - 4:.2f} l S BT /F1 {preset.tick_font_pt:.2f} Tf {x - len(label) * 2:.2f} {plot_bottom - 15:.2f} Td ({_pdf_escape(label)}) Tj")
    for tick in y_ticks:
        y = sy(float(tick))
        label = _format_tick(float(tick))
        stream_lines.append(f"ET {plot_left:.2f} {y:.2f} m {plot_left - 4:.2f} {y:.2f} l S BT /F1 {preset.tick_font_pt:.2f} Tf {plot_left - 12 - len(label) * 4:.2f} {y - 2:.2f} Td ({_pdf_escape(label)}) Tj")
    stream_lines.extend(
        [
            "ET",
            f"BT /F1 {preset.label_font_pt:.2f} Tf {plot_left + plot_width / 2 - 25:.2f} 10 Td (2theta \\(deg\\)) Tj ET",
            f"BT /F1 {preset.label_font_pt:.2f} Tf 0 1 -1 0 12 {plot_bottom + plot_height / 2 - 30:.2f} Tm (Intensity \\(a.u.\\)) Tj ET",
            f"{red:.4f} {green:.4f} {blue:.4f} RG",
            f"{preset.line_width_pt:.2f} w",
            *_path_chunks(points, "m", "l"),
            "S",
        ]
    )
    stream = "\n".join(stream_lines).encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width:.2f} {height:.2f}] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>".encode("ascii"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    content = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = []
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(content))
        content.extend(f"{index} 0 obj\n".encode("ascii"))
        content.extend(obj)
        content.extend(b"\nendobj\n")
    xref_offset = len(content)
    content.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for offset in offsets:
        content.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    content.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n".encode("ascii")
    )
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(content))
    return path
