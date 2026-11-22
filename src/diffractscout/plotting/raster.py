"""Raster and optional matplotlib figure rendering backends for XRD patterns."""

from __future__ import annotations

import struct
import zlib
from pathlib import Path
from typing import Callable, Sequence

import numpy as np

from .vector import _rgb01

_BITMAP_FONT_5X7 = {
    " ": ("00000", "00000", "00000", "00000", "00000", "00000", "00000"),
    "!": ("00100", "00100", "00100", "00100", "00100", "00000", "00100"),
    "?": ("01110", "10001", "00001", "00010", "00100", "00000", "00100"),
    ".": ("00000", "00000", "00000", "00000", "00000", "00110", "00110"),
    ",": ("00000", "00000", "00000", "00000", "00110", "00100", "01000"),
    ":": ("00000", "00110", "00110", "00000", "00110", "00110", "00000"),
    "-": ("00000", "00000", "00000", "11111", "00000", "00000", "00000"),
    "_": ("00000", "00000", "00000", "00000", "00000", "00000", "11111"),
    "/": ("00001", "00010", "00010", "00100", "01000", "01000", "10000"),
    "(": ("00010", "00100", "01000", "01000", "01000", "00100", "00010"),
    ")": ("01000", "00100", "00010", "00010", "00010", "00100", "01000"),
    "0": ("01110", "10001", "10011", "10101", "11001", "10001", "01110"),
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": ("01110", "10001", "00001", "00010", "00100", "01000", "11111"),
    "3": ("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "10000", "11110", "00001", "00001", "11110"),
    "6": ("00110", "01000", "10000", "11110", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00010", "01100"),
    "A": ("01110", "10001", "10001", "11111", "10001", "10001", "10001"),
    "B": ("11110", "10001", "10001", "11110", "10001", "10001", "11110"),
    "C": ("01111", "10000", "10000", "10000", "10000", "10000", "01111"),
    "D": ("11110", "10001", "10001", "10001", "10001", "10001", "11110"),
    "E": ("11111", "10000", "10000", "11110", "10000", "10000", "11111"),
    "F": ("11111", "10000", "10000", "11110", "10000", "10000", "10000"),
    "G": ("01111", "10000", "10000", "10011", "10001", "10001", "01111"),
    "H": ("10001", "10001", "10001", "11111", "10001", "10001", "10001"),
    "I": ("01110", "00100", "00100", "00100", "00100", "00100", "01110"),
    "J": ("00001", "00001", "00001", "00001", "10001", "10001", "01110"),
    "K": ("10001", "10010", "10100", "11000", "10100", "10010", "10001"),
    "L": ("10000", "10000", "10000", "10000", "10000", "10000", "11111"),
    "M": ("10001", "11011", "10101", "10101", "10001", "10001", "10001"),
    "N": ("10001", "11001", "10101", "10011", "10001", "10001", "10001"),
    "O": ("01110", "10001", "10001", "10001", "10001", "10001", "01110"),
    "P": ("11110", "10001", "10001", "11110", "10000", "10000", "10000"),
    "Q": ("01110", "10001", "10001", "10001", "10101", "10010", "01101"),
    "R": ("11110", "10001", "10001", "11110", "10100", "10010", "10001"),
    "S": ("01111", "10000", "10000", "01110", "00001", "00001", "11110"),
    "T": ("11111", "00100", "00100", "00100", "00100", "00100", "00100"),
    "U": ("10001", "10001", "10001", "10001", "10001", "10001", "01110"),
    "V": ("10001", "10001", "10001", "10001", "10001", "01010", "00100"),
    "W": ("10001", "10001", "10001", "10101", "10101", "10101", "01010"),
    "X": ("10001", "10001", "01010", "00100", "01010", "10001", "10001"),
    "Y": ("10001", "10001", "01010", "00100", "00100", "00100", "00100"),
    "Z": ("11111", "00001", "00010", "00100", "01000", "10000", "11111"),
}


def _matplotlib_font_family(preset) -> list[str]:
    return [font.strip() for font in preset.font_family.split(",") if font.strip()]


def _draw_pixel(buffer: bytearray, width: int, height: int, x: int, y: int, color: tuple[int, int, int]) -> None:
    if x < 0 or y < 0 or x >= width or y >= height:
        return
    offset = (y * width + x) * 3
    buffer[offset : offset + 3] = bytes(color)


def _draw_dot(buffer: bytearray, width: int, height: int, x: int, y: int, radius: int, color: tuple[int, int, int]) -> None:
    radius = max(0, radius)
    for yy in range(y - radius, y + radius + 1):
        for xx in range(x - radius, x + radius + 1):
            if (xx - x) ** 2 + (yy - y) ** 2 <= radius**2:
                _draw_pixel(buffer, width, height, xx, yy, color)


def _draw_line(
    buffer: bytearray,
    width: int,
    height: int,
    start: tuple[float, float],
    end: tuple[float, float],
    color: tuple[int, int, int],
    line_width_px: int = 1,
) -> None:
    x1, y1 = start
    x2, y2 = end
    steps = max(int(abs(x2 - x1)), int(abs(y2 - y1)), 1)
    radius = max(0, line_width_px // 2)
    for index in range(steps + 1):
        t = index / steps
        x = int(round(x1 + (x2 - x1) * t))
        y = int(round(y1 + (y2 - y1) * t))
        _draw_dot(buffer, width, height, x, y, radius, color)


def _font_scale(font_pt: float, dpi: int) -> int:
    return max(1, int(round((font_pt * dpi / 72.0) / 7.0)))


def _text_mask(text: str, scale: int) -> list[list[bool]]:
    rows = [[] for _ in range(7 * scale)]
    normalized = text.upper()
    for character in normalized:
        glyph = _BITMAP_FONT_5X7.get(character, _BITMAP_FONT_5X7["?"])
        for glyph_row, pattern in enumerate(glyph):
            for _ in range(scale):
                target = rows[glyph_row * scale + _]
                for bit in pattern:
                    target.extend([bit == "1"] * scale)
                target.extend([False] * scale)
    return rows


def _rotate_mask(mask: list[list[bool]], rotation: int) -> list[list[bool]]:
    if rotation == 0 or not mask or not mask[0]:
        return mask
    if rotation == -90:
        return [[mask[row][col] for row in range(len(mask))] for col in range(len(mask[0]) - 1, -1, -1)]
    if rotation == 90:
        return [[mask[row][col] for row in range(len(mask) - 1, -1, -1)] for col in range(len(mask[0]))]
    raise ValueError("Only 0, 90 and -90 degree bitmap text rotations are supported.")


def _draw_text(
    buffer: bytearray,
    width: int,
    height: int,
    text: str,
    x: float,
    y: float,
    scale: int,
    color: tuple[int, int, int],
    *,
    anchor: str = "mm",
    rotation: int = 0,
) -> None:
    mask = _rotate_mask(_text_mask(text, scale), rotation)
    if not mask or not mask[0]:
        return
    text_height = len(mask)
    text_width = len(mask[0])
    if anchor[0] == "m":
        top = int(round(y - text_height / 2))
    elif anchor[0] == "s":
        top = int(round(y - text_height))
    else:
        top = int(round(y))
    if anchor[1] == "m":
        left = int(round(x - text_width / 2))
    elif anchor[1] == "e":
        left = int(round(x - text_width))
    else:
        left = int(round(x))
    for row_index, row in enumerate(mask):
        for col_index, enabled in enumerate(row):
            if enabled:
                _draw_pixel(buffer, width, height, left + col_index, top + row_index, color)


def _point_color(hex_color: str) -> tuple[int, int, int]:
    red, green, blue = _rgb01(hex_color)
    return int(round(red * 255)), int(round(green * 255)), int(round(blue * 255))


def _raster_xrd_pattern(
    x_values: np.ndarray,
    y_values: np.ndarray,
    *,
    title: str,
    preset_name: str,
) -> tuple[int, int, int, bytearray, str]:
    from . import _ascii_plot_title, _format_tick, _preset, _profile_plot_geometry

    preset = _preset(preset_name)
    geometry = _profile_plot_geometry(x_values, y_values, preset, float(preset.dpi))
    width = int(round(float(geometry["width"])))
    height = int(round(float(geometry["height"])))
    plot_left = float(geometry["plot_left"])
    plot_bottom = float(geometry["plot_bottom"])
    plot_width = float(geometry["plot_width"])
    plot_height = float(geometry["plot_height"])
    points = geometry["points"]
    sx = geometry["sx"]
    sy = geometry["sy"]
    x_ticks = geometry["x_ticks"]
    y_ticks = geometry["y_ticks"]

    buffer = bytearray([255] * (width * height * 3))
    axis_color = (34, 34, 34)
    line_color = _point_color(preset.color_cycle[0])
    axis_width_px = max(1, int(round(preset.axis_width_pt * preset.dpi / 72.0)))
    line_width_px = max(1, int(round(preset.line_width_pt * preset.dpi / 72.0)))

    def to_raster(point: tuple[float, float]) -> tuple[float, float]:
        return point[0], height - point[1]

    x_axis_y = height - plot_bottom
    plot_top_y = height - (plot_bottom + plot_height)
    _draw_line(buffer, width, height, (plot_left, x_axis_y), (plot_left, plot_top_y), axis_color, axis_width_px)
    _draw_line(buffer, width, height, (plot_left, x_axis_y), (plot_left + plot_width, x_axis_y), axis_color, axis_width_px)

    tick_scale = _font_scale(preset.tick_font_pt, preset.dpi)
    label_scale = _font_scale(preset.label_font_pt, preset.dpi)
    title_scale = _font_scale(preset.title_font_pt, preset.dpi)
    for tick in x_ticks:
        x = float(sx(float(tick)))
        _draw_line(buffer, width, height, (x, x_axis_y), (x, x_axis_y + 6 * tick_scale), axis_color, axis_width_px)
        _draw_text(buffer, width, height, _format_tick(float(tick)), x, x_axis_y + 9 * tick_scale, tick_scale, axis_color, anchor="nm")
    for tick in y_ticks:
        y = height - float(sy(float(tick)))
        _draw_line(buffer, width, height, (plot_left - 6 * tick_scale, y), (plot_left, y), axis_color, axis_width_px)
        _draw_text(buffer, width, height, _format_tick(float(tick)), plot_left - 9 * tick_scale, y, tick_scale, axis_color, anchor="me")

    _draw_text(buffer, width, height, "2theta (deg)", plot_left + plot_width / 2, height - 1.4 * label_scale, label_scale, axis_color, anchor="sm")
    _draw_text(
        buffer,
        width,
        height,
        "Intensity (a.u.)",
        max(plot_left * 0.25, 6.0 * label_scale, 48),
        plot_top_y + plot_height / 2,
        label_scale,
        axis_color,
        anchor="mm",
        rotation=-90,
    )
    safe_title = _ascii_plot_title(title)
    _draw_text(buffer, width, height, safe_title, width / 2, 4.2 * title_scale, title_scale, axis_color, anchor="mm")

    raster_points = [to_raster((float(x), float(y))) for x, y in points]
    for start, end in zip(raster_points, raster_points[1:], strict=False):
        _draw_line(buffer, width, height, start, end, line_color, line_width_px)

    description = (
        f"Publication-style theoretical powder XRD profile exported by DiffractScout. "
        f"Preset: {preset_name}; dpi: {preset.dpi}; XLabel: 2theta (deg); YLabel: Intensity (a.u.)."
    )
    return width, height, preset.dpi, buffer, description


def _matplotlib_xrd_figure(
    x_values: np.ndarray,
    y_values: np.ndarray,
    *,
    title: str,
    preset_name: str,
):
    from . import _preset, _validate_profile_arrays

    try:
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure
    except Exception:
        return None

    try:
        preset = _preset(preset_name)
        _validate_profile_arrays(x_values, y_values)

        figure = Figure(figsize=(preset.width_in, preset.height_in), dpi=preset.dpi, constrained_layout=preset.constrained_layout)
        canvas = FigureCanvasAgg(figure)
        axis = figure.add_subplot(111)
        font_family = _matplotlib_font_family(preset)
        axis.plot(
            x_values,
            y_values,
            color=preset.color_cycle[0],
            linewidth=preset.line_width_pt,
            solid_joinstyle="round",
            solid_capstyle="round",
            antialiased=True,
        )
        axis.set_xlabel("2θ (°)", fontsize=preset.label_font_pt, fontfamily=font_family)
        axis.set_ylabel("Intensity (a.u.)", fontsize=preset.label_font_pt, fontfamily=font_family)
        axis.set_title(title, fontsize=preset.title_font_pt, fontfamily=font_family, pad=max(2.0, preset.title_font_pt * 0.45))
        axis.set_xlim(float(np.nanmin(x_values)), float(np.nanmax(x_values)))
        y_max = float(np.nanmax(y_values))
        if y_max <= 0 or not np.isfinite(y_max):
            y_max = 1.0
        axis.set_ylim(0.0, max(100.0, y_max) * 1.04)
        axis.tick_params(
            axis="both",
            which="major",
            labelsize=preset.tick_font_pt,
            width=preset.axis_width_pt,
            length=max(2.0, preset.axis_width_pt * 4.0),
            direction="out",
        )
        for label in [*axis.get_xticklabels(), *axis.get_yticklabels()]:
            label.set_fontfamily(font_family)
        for spine in axis.spines.values():
            spine.set_linewidth(preset.axis_width_pt)
            spine.set_color("#222222")
        axis.spines["top"].set_visible(False)
        axis.spines["right"].set_visible(False)
        axis.grid(False)
        figure.patch.set_facecolor("white")
        axis.set_facecolor("white")
        return figure, canvas, preset
    except Exception:
        return None


def _matplotlib_xrd_pattern(
    x_values: np.ndarray,
    y_values: np.ndarray,
    *,
    title: str,
    preset_name: str,
) -> tuple[int, int, int, bytearray, str] | None:
    figure_data = _matplotlib_xrd_figure(x_values, y_values, title=title, preset_name=preset_name)
    if figure_data is None:
        return None
    figure, canvas, preset = figure_data
    try:
        canvas.draw()
        width, height = canvas.get_width_height()
        rgba = np.asarray(canvas.buffer_rgba(), dtype=np.uint8)
        rgb = np.ascontiguousarray(rgba[:, :, :3])
        description = (
            f"Publication-style theoretical powder XRD profile exported by DiffractScout. "
            f"Renderer: matplotlib Agg; Preset: {preset_name}; dpi: {preset.dpi}; "
            "XLabel: 2theta (deg); YLabel: Intensity (a.u.)."
        )
        figure.clear()
        return int(width), int(height), preset.dpi, bytearray(rgb.tobytes()), description
    except Exception:
        figure.clear()
        return None


def _png_chunk(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)


def _png_itxt(keyword: str, value: str) -> bytes:
    """Encode UTF-8 PNG metadata without lossy replacement."""

    return (
        keyword.encode("latin-1", errors="strict")
        + b"\x00\x00\x00\x00\x00"
        + str(value).encode("utf-8")
    )


def _write_png(
    output_path: str | Path,
    *,
    width: int,
    height: int,
    dpi: int,
    buffer: bytearray,
    title: str,
    description: str,
) -> Path:
    scanlines = bytearray()
    row_bytes = width * 3
    for row in range(height):
        scanlines.append(0)
        start = row * row_bytes
        scanlines.extend(buffer[start : start + row_bytes])
    pixels_per_meter = int(round(dpi / 0.0254))
    content = b"".join(
        [
            b"\x89PNG\r\n\x1a\n",
            _png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)),
            _png_chunk(b"pHYs", struct.pack(">IIB", pixels_per_meter, pixels_per_meter, 1)),
            _png_chunk(b"iTXt", _png_itxt("Title", title)),
            _png_chunk(b"iTXt", _png_itxt("Description", description)),
            _png_chunk(b"tEXt", b"XLabel\x002theta (deg)"),
            _png_chunk(b"tEXt", b"YLabel\x00Intensity (a.u.)"),
            _png_chunk(b"IDAT", zlib.compress(bytes(scanlines), level=9)),
            _png_chunk(b"IEND", b""),
        ]
    )
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _write_tiff(
    output_path: str | Path,
    *,
    width: int,
    height: int,
    dpi: int,
    buffer: bytearray,
    title: str,
    description: str,
) -> Path:
    image_description = f"{description} Title: {title}\x00".encode("utf-8")
    software = b"DiffractScout\x00"
    entries: list[tuple[int, int, int, int | bytes]] = [
        (256, 4, 1, width),
        (257, 4, 1, height),
        (258, 3, 3, b"\x08\x00\x08\x00\x08\x00"),
        (259, 3, 1, 1),
        (262, 3, 1, 2),
        (270, 2, len(image_description), image_description),
        (273, 4, 1, 0),
        (277, 3, 1, 3),
        (278, 4, 1, height),
        (279, 4, 1, len(buffer)),
        (282, 5, 1, struct.pack("<II", dpi, 1)),
        (283, 5, 1, struct.pack("<II", dpi, 1)),
        (296, 3, 1, 2),
        (305, 2, len(software), software),
    ]
    entries.sort(key=lambda item: item[0])
    ifd_size = 2 + len(entries) * 12 + 4
    extra_offset = 8 + ifd_size
    extra = bytearray()
    packed_entries: list[bytes] = []
    strip_offset_entry_index = next(index for index, entry in enumerate(entries) if entry[0] == 273)
    for index, (tag, field_type, count, value) in enumerate(entries):
        if isinstance(value, bytes):
            value_offset = extra_offset + len(extra)
            extra.extend(value)
            if len(extra) % 2:
                extra.append(0)
            packed_entries.append(struct.pack("<HHI", tag, field_type, count) + struct.pack("<I", value_offset))
        elif field_type == 3 and count == 1:
            packed_entries.append(struct.pack("<HHI", tag, field_type, count) + struct.pack("<H", value) + b"\x00\x00")
        else:
            packed_entries.append(struct.pack("<HHII", tag, field_type, count, value))
        if index == strip_offset_entry_index:
            packed_entries[-1] = b""
    pixel_offset = extra_offset + len(extra)
    packed_entries[strip_offset_entry_index] = struct.pack("<HHII", 273, 4, 1, pixel_offset)
    content = bytearray(b"II*\x00")
    content.extend(struct.pack("<I", 8))
    content.extend(struct.pack("<H", len(entries)))
    content.extend(b"".join(packed_entries))
    content.extend(struct.pack("<I", 0))
    content.extend(extra)
    content.extend(buffer)
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(content))
    return path


def _render_raster(
    x_values: np.ndarray,
    y_values: np.ndarray,
    *,
    plot_title: str,
    preset_name: str,
    matplotlib_renderer: Callable[..., tuple[int, int, int, bytearray, str] | None] | None,
) -> tuple[int, int, int, bytearray, str, str]:
    from . import _ascii_plot_title

    renderer = _matplotlib_xrd_pattern if matplotlib_renderer is None else matplotlib_renderer
    matplotlib_result = renderer(
        x_values, y_values, title=plot_title, preset_name=preset_name
    )
    if matplotlib_result is None:
        width, height, dpi, buffer, description = _raster_xrd_pattern(
            x_values, y_values, title=plot_title, preset_name=preset_name
        )
        return width, height, dpi, buffer, _ascii_plot_title(plot_title), description
    width, height, dpi, buffer, description = matplotlib_result
    return width, height, dpi, buffer, plot_title, description


def export_xrd_pattern_png(
    output_path: str | Path,
    *,
    two_theta_grid: np.ndarray | Sequence[float],
    intensity_profile: np.ndarray | Sequence[float],
    title: str = "Theoretical XRD pattern",
    preset_name: str = "publication",
    matplotlib_renderer: Callable[..., tuple[int, int, int, bytearray, str] | None] | None = None,
) -> Path:
    from . import _coerce_profile

    x_values, y_values, plot_title = _coerce_profile(
        two_theta_grid=two_theta_grid,
        intensity_profile=intensity_profile,
        title=title,
    )
    width, height, dpi, buffer, output_title, description = _render_raster(
        x_values,
        y_values,
        plot_title=plot_title,
        preset_name=preset_name,
        matplotlib_renderer=matplotlib_renderer,
    )
    return _write_png(
        output_path,
        width=width,
        height=height,
        dpi=dpi,
        buffer=buffer,
        title=output_title,
        description=description,
    )


def export_xrd_pattern_tiff(
    output_path: str | Path,
    *,
    two_theta_grid: np.ndarray | Sequence[float],
    intensity_profile: np.ndarray | Sequence[float],
    title: str = "Theoretical XRD pattern",
    preset_name: str = "publication",
    matplotlib_renderer: Callable[..., tuple[int, int, int, bytearray, str] | None] | None = None,
) -> Path:
    from . import _coerce_profile

    x_values, y_values, plot_title = _coerce_profile(
        two_theta_grid=two_theta_grid,
        intensity_profile=intensity_profile,
        title=title,
    )
    width, height, dpi, buffer, output_title, description = _render_raster(
        x_values,
        y_values,
        plot_title=plot_title,
        preset_name=preset_name,
        matplotlib_renderer=matplotlib_renderer,
    )
    return _write_tiff(
        output_path,
        width=width,
        height=height,
        dpi=dpi,
        buffer=buffer,
        title=output_title,
        description=description,
    )
