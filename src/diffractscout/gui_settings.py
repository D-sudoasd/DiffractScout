"""Compatibility re-export facade for GUI/CLI analysis presets."""

from __future__ import annotations

from .presets import (  # noqa: F401
    _BOOL_FIELDS,
    _FLOAT_FIELDS,
    _INTEGER_FIELDS,
    _MAX_PRESET_BYTES,
    _PRESET_FIELDS,
    _PRESET_SCHEMA,
    _PRESET_VERSION,
    _error,
    _finite_number,
    _normalize_values,
    _optional_number,
    _positive_integer,
    _require_string,
    _serialized_values,
    _target_path,
    load_analysis_preset,
    save_analysis_preset,
    validate_preset_target,
)

__all__ = [
    "load_analysis_preset",
    "save_analysis_preset",
    "validate_preset_target",
]
