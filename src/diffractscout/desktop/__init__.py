"""Shared desktop helpers supporting the Tk GUI entrypoint."""

from .excel_preview import (
    cleanup_preview_entries,
    create_preview_copy,
    validate_excel_copy_target,
)
from .forms import analysis_settings_from_form, discovery_settings_from_form
from .platform import canonical_input_identity, cif_file_dialog_types, open_path
from .scrollable import create_scrollable_panel
from .startup import run_gui_main

__all__ = [
    "analysis_settings_from_form",
    "canonical_input_identity",
    "cif_file_dialog_types",
    "cleanup_preview_entries",
    "create_preview_copy",
    "create_scrollable_panel",
    "discovery_settings_from_form",
    "open_path",
    "run_gui_main",
    "validate_excel_copy_target",
]
