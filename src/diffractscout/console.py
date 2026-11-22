"""Stable Unicode output and CLI result summary helpers."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from .utils import to_jsonable


def configure_cli_output() -> None:
    """Use UTF-8 for CLI text without changing input or exported file encodings."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="backslashreplace")


def _diagnostic_lines(result: Any) -> list[tuple[str, str]]:
    """Render diagnostics with their recorded severity, retaining legacy warnings."""

    lines: list[tuple[str, str]] = []
    represented_messages: set[str] = set()
    seen: set[tuple[str, str, str]] = set()
    for item in result.diagnostics:
        level = item.level.lower()
        if level not in {"warning", "error"}:
            continue
        name = item.item or ""
        message = item.message
        key = (level, name, message)
        if key not in seen:
            seen.add(key)
            lines.append((level.upper(), f"{name}: {message}" if name else message))
        represented_messages.add(f"{name}: {message}" if name else message)

    for warning in result.warnings:
        message = str(warning)
        if message not in represented_messages:
            key = ("warning", "", message)
            if key not in seen:
                seen.add(key)
                lines.append(("WARNING", message))
            represented_messages.add(message)
    return lines


def _result_artifact_paths(
    result: Any, *, excel_path: str | Path | None = None
) -> dict[str, str]:
    output_dir = result.output_dir
    artifacts: dict[str, str] = {}
    artifacts["manifest"] = str(result.manifest_path)
    diagnostics_path = output_dir / "diagnostics.csv"
    if diagnostics_path.is_file():
        artifacts["diagnostics"] = str(diagnostics_path)
    workbook = Path(excel_path).expanduser() if excel_path is not None else output_dir / "results.xlsx"
    if workbook.is_file():
        artifacts["excel"] = str(workbook.resolve())
    return artifacts


def _print_result(
    result: Any,
    *,
    as_json: bool = False,
    excel_path: str | Path | None = None,
) -> None:
    if as_json:
        print(json.dumps(to_jsonable(result), indent=2, ensure_ascii=False))
        return
    artifact_paths = _result_artifact_paths(result, excel_path=excel_path)
    diagnostic_lines = _diagnostic_lines(result)
    warning_count = sum(1 for level, _ in diagnostic_lines if level == "WARNING")
    error_count = sum(1 for level, _ in diagnostic_lines if level == "ERROR")
    reflection_count = sum(len(item.reflections) for item in result.analyses)
    print(f"Output: {result.output_dir}")
    print(f"Manifest: {result.manifest_path}")
    if "excel" in artifact_paths:
        print(f"Excel: {artifact_paths['excel']}")
    if "diagnostics" in artifact_paths:
        print(f"Diagnostics: {artifact_paths['diagnostics']}")
    print(f"Analyzed phases: {len(result.analyses)}")
    print(f"Reflections: {reflection_count}")
    print(f"Warnings: {warning_count}")
    print(f"Errors: {error_count}")
    if result.discovery is not None:
        print(f"Discovered candidates: {len(result.discovery.candidates)}")
    if result.downloads:
        successful = sum(1 for item in result.downloads if item.status == "ok")
        print(f"Downloads: {successful}/{len(result.downloads)} successful")
    for level, message in diagnostic_lines:
        print(f"{level}: {message}", file=sys.stderr)


def _pipeline_exit_code(result: object) -> int:
    """Return a machine-actionable status for batch workflows.

    0 means at least one phase succeeded and no error diagnostics were emitted;
    3 means a usable partial bundle was produced with one or more failed items;
    2 means no phase analysis succeeded.
    """

    analyses = list(getattr(result, "analyses", []) or [])
    if not analyses:
        return 2
    diagnostics = list(getattr(result, "diagnostics", []) or [])
    return 3 if any(item.level == "error" for item in diagnostics) else 0
