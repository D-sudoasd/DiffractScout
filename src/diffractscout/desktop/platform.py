"""Platform path, dialog-filter, and drag-and-drop helpers for the desktop UI."""

from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
from pathlib import Path

from ..gui_i18n import DEFAULT_LANG, t


def canonical_input_identity(path: str | Path) -> str:
    """Return the stable identity used to bind a user override to one CIF.

    A stem is not an identity: two folders can legitimately contain
    ``sample.cif`` with different structures.  The pipeline receives the
    resolved source path, so the GUI keeps the same absolute representation.
    """

    return str(Path(path).expanduser().resolve(strict=False))


def _local_input_problem(path: Path) -> str | None:
    """Return a concise input error without walking the contents of folders."""

    try:
        mode = path.stat().st_mode
    except OSError:
        return "unavailable"
    if stat.S_ISDIR(mode):
        return None
    if stat.S_ISREG(mode):
        return None if path.suffix.lower() == ".cif" else "not_cif"
    return "unsupported"


def cif_file_dialog_types(lang: str | None = None) -> tuple[tuple[str, str], tuple[str, str]]:
    """Return Tk file-dialog types that accept mixed-case CIF suffixes."""

    code = str(lang or DEFAULT_LANG).strip().lower()
    if code not in {"zh", "en"}:
        code = DEFAULT_LANG
    return (
        (t(code, "filetype_cif"), "*.cif *.CIF"),
        (t(code, "filetype_all"), "*.*"),
    )


def open_path(path: str | Path) -> None:
    """Open a file or directory with the platform handler without a shell."""

    target = str(Path(path).expanduser().resolve())
    if sys.platform.startswith("win"):
        os.startfile(target)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", target])
    else:
        subprocess.Popen(["xdg-open", target])


def _parse_drop_paths(data: str) -> list[Path]:
    """Parse tkinterdnd2 / Windows brace-wrapped drop payloads into paths."""

    text = str(data or "").strip()
    if not text:
        return []
    # {C:/path with spaces/a.cif} C:/other.cif
    braced = re.findall(r"\{([^}]*)\}|(\S+)", text)
    parts = [a or b for a, b in braced if (a or b)]
    return [Path(item) for item in parts if str(item).strip()]
