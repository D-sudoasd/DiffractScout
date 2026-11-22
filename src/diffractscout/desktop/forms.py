"""Form-field parsing and settings builders for the Tk desktop application."""

from __future__ import annotations

from typing import Mapping

from ..diffraction import validate_analysis_settings
from ..models import AnalysisSettings, DiscoverySettings
from ..selection import validate_discovery_settings

_PROFILE_MODELS = ("pseudo_voigt", "gaussian", "lorentzian")
_PATTERN_AXES = ("two_theta", "d_spacing", "q", "g")
_SHORTCUT_CU = "Cu Kα"
_SHORTCUT_30 = "30 keV"
_SHORTCUT_83 = "83 keV"
_SHORTCUT_CUSTOM = "Custom"
_ENERGY_SHORTCUTS = (_SHORTCUT_CU, _SHORTCUT_30, _SHORTCUT_83, _SHORTCUT_CUSTOM)
_ANALYSIS_PRESET_FIELDS = (
    "input_mode",
    "source_preset",
    "radiation_value",
    "two_theta_min",
    "two_theta_max",
    "step",
    "fwhm",
    "eta",
    "d_min_A",
    "d_max_A",
    "profile_model",
    "pattern_axis",
    "max_profile_points",
    "max_reflection_estimate",
    "include_excel",
    "include_elasticity",
    "export_lab_views",
    "include_patterns",
    "include_figures",
    "local_recursive",
)


def _required_float(value: object, field: str) -> float:
    try:
        parsed = float(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be a number.") from exc
    return parsed


def _required_int(value: object, field: str) -> int:
    text = str(value).strip()
    try:
        parsed = int(text)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be an integer.") from exc
    return parsed


def _optional_float(value: object, field: str) -> float | None:
    text = str(value or "").strip()
    return None if not text else _required_float(text, field)


def _optional_int(value: object, field: str) -> int | None:
    text = str(value or "").strip()
    return None if not text else _required_int(text, field)


def _as_bool(value: object, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off", ""}:
        return False
    return bool(value)


def analysis_settings_from_form(values: Mapping[str, object]) -> AnalysisSettings:
    mode = str(values.get("input_mode", "source")).strip().lower()
    if mode not in {"source", "wavelength", "energy"}:
        raise ValueError("Radiation mode must be source, wavelength, or energy.")
    source_preset = str(values.get("source_preset", "Cu Ka") or "Cu Ka")
    needs_radiation_value = mode in {"wavelength", "energy"} or (
        mode == "source" and source_preset == "Custom"
    )
    # A disabled entry can retain stale text from a previous Custom/energy
    # selection.  Do not parse it unless the selected mode actually consumes
    # the value.
    radiation = (
        _optional_float(values.get("radiation_value"), "Radiation value")
        if needs_radiation_value
        else None
    )
    profile_model = str(values.get("profile_model", "pseudo_voigt")).strip()
    if profile_model not in _PROFILE_MODELS:
        raise ValueError(
            f"Profile model must be one of: {', '.join(_PROFILE_MODELS)}."
        )
    pattern_axis = str(values.get("pattern_axis", "two_theta")).strip()
    if pattern_axis not in _PATTERN_AXES:
        raise ValueError(f"Pattern axis must be one of: {', '.join(_PATTERN_AXES)}.")
    settings = AnalysisSettings(
        input_mode=mode,  # type: ignore[arg-type]
        source_preset=source_preset,
        wavelength_A=radiation if mode == "wavelength" or (mode == "source" and source_preset == "Custom") else None,
        energy_keV=radiation if mode == "energy" else None,
        two_theta_min_deg=_required_float(values.get("two_theta_min", 5), "2θ minimum"),
        two_theta_max_deg=_required_float(values.get("two_theta_max", 120), "2θ maximum"),
        step_deg=_required_float(values.get("step", 0.02), "Profile step"),
        fwhm_deg=_required_float(values.get("fwhm", 0.15), "FWHM"),
        profile_eta=_required_float(values.get("eta", 0.5), "Pseudo-Voigt η"),
        include_elasticity=_as_bool(values.get("include_elasticity", True), True),
        max_profile_points=_required_int(values.get("max_profile_points", 1_000_000), "Maximum profile points"),
        max_reflection_estimate=_required_int(
            values.get("max_reflection_estimate", 2_000_000),
            "Maximum reciprocal candidates",
        ),
        d_min_A=_optional_float(values.get("d_min_A"), "d_min_A"),
        d_max_A=_optional_float(values.get("d_max_A"), "d_max_A"),
        profile_model=profile_model,  # type: ignore[arg-type]
        pattern_axis=pattern_axis,  # type: ignore[arg-type]
        include_figures=_as_bool(values.get("include_figures", False), False),
        figure_preset=str(values.get("figure_preset", "publication") or "publication"),
        export_lab_views=_as_bool(values.get("export_lab_views", True), True),
        include_patterns=_as_bool(values.get("include_patterns", True), True),
    )
    validate_analysis_settings(settings)
    return settings


def discovery_settings_from_form(values: Mapping[str, object]) -> DiscoverySettings:
    mode = str(values.get("mode", "possible_phases")).strip()
    if mode not in {"possible_phases", "near_stable", "single_chemsys", "mpids_only"}:
        raise ValueError("Unknown discovery mode.")
    settings = DiscoverySettings(
        mode=mode,  # type: ignore[arg-type]
        e_hull_max_eV_atom=_optional_float(values.get("e_hull_max"), "Maximum energy above hull"),
        max_subsystem_order=_optional_int(values.get("max_subsystem_order"), "Maximum subsystem order"),
        max_per_subsystem=_optional_int(values.get("max_per_subsystem"), "Maximum per subsystem"),
        max_total=_optional_int(values.get("max_total"), "Maximum candidates"),
        exclude_deprecated=not _as_bool(values.get("include_deprecated", False), False),
    )
    validate_discovery_settings(settings)
    return settings
