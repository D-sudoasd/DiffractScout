"""Excel workbook preview and Save-Copy target safety helpers."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from typing import Callable

from ..storage.safety import reject_reparse_components
from ..utils import sha256_file


def create_preview_copy(workbook: Path) -> tuple[Path, Path, str]:
    """Copy *workbook* to a private temporary directory and return its digest."""

    preview_dir = Path(tempfile.mkdtemp(prefix="diffractscout-preview-"))
    preview_path = preview_dir / workbook.name
    try:
        shutil.copy2(workbook, preview_path)
        original_hash = sha256_file(preview_path)
    except Exception:
        shutil.rmtree(preview_dir, ignore_errors=True)
        raise
    return preview_dir, preview_path, original_hash


def cleanup_preview_entries(
    entries: list[tuple[Path, Path, str]],
) -> tuple[list[tuple[Path, Path, str]], list[Path]]:
    """Delete unchanged previews; report changed or still-locked copies."""

    remaining: list[tuple[Path, Path, str]] = []
    retained: list[Path] = []
    for preview_dir, preview_path, original_hash in entries:
        try:
            if not preview_dir.is_dir():
                continue
            if preview_path.is_file() and sha256_file(preview_path) != original_hash:
                remaining.append((preview_dir, preview_path, original_hash))
                retained.append(preview_path)
                continue
            children = list(preview_dir.iterdir())
            if not children:
                preview_dir.rmdir()
                continue
            if (
                len(children) != 1
                or children[0] != preview_path
                or not children[0].is_file()
                or children[0].is_symlink()
            ):
                remaining.append((preview_dir, preview_path, original_hash))
                retained.append(preview_dir)
                continue
            # Remove only the unchanged workbook that the app created. Any
            # lock or extra file means a user may still have it open.
            children[0].unlink()
            preview_dir.rmdir()
        except OSError:
            remaining.append((preview_dir, preview_path, original_hash))
            retained.append(preview_path if preview_path.exists() else preview_dir)
    return remaining, retained


def validate_excel_copy_target(
    selected: str | Path,
    *,
    bundle: Path,
    translate: Callable[..., str],
) -> tuple[Path, bool]:
    """Validate an Excel Save-Copy target without following symlinks/junctions."""

    raw_path = Path(selected).expanduser()
    if raw_path.is_symlink():
        raise ValueError(translate("err_excel_copy_symlink"))
    requested = Path(os.path.abspath(os.fspath(raw_path)))
    reject_reparse_components(requested, label="Excel copy target")
    target = requested.parent.resolve(strict=False) / requested.name
    try:
        target.relative_to(bundle)
    except ValueError:
        pass
    else:
        raise ValueError(translate("err_excel_copy_in_bundle"))
    if target.suffix.lower() != ".xlsx":
        raise ValueError(translate("err_excel_copy_extension"))
    exists = target.exists()
    if exists and not target.is_file():
        raise ValueError(translate("err_excel_copy_not_file"))
    return target, exists
