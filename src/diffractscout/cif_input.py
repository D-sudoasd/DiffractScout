"""CIF block selection and crystallographic symmetry declarations."""

from __future__ import annotations

import math
import re
from typing import Iterable

import gemmi

CELL_TAGS = (
    "_cell_length_a",
    "_cell_length_b",
    "_cell_length_c",
    "_cell_angle_alpha",
    "_cell_angle_beta",
    "_cell_angle_gamma",
)
SPACE_GROUP_SYMBOL_TAGS = (
    "_space_group_name_H-M_alt",
    "_symmetry_space_group_name_H-M",
)
SPACE_GROUP_NUMBER_TAGS = (
    "_space_group_IT_number",
    "_symmetry_Int_Tables_number",
)
RHOMBOHEDRAL_SPACE_GROUP_NUMBERS = frozenset(
    {146, 148, 155, 160, 161, 166, 167}
)


def clean_value(value: object | None) -> str:
    if value is None:
        return ""
    return str(value).strip().strip("'\"")


def has_value(block: gemmi.cif.Block, tag: str) -> bool:
    value = clean_value(block.find_value(tag))
    return value not in {"", "?", "."}


def first_known(block: gemmi.cif.Block, tags: Iterable[str]) -> str:
    for tag in tags:
        value = clean_value(block.find_value(tag))
        if value not in {"", "?", "."}:
            return value
    return ""


def _parse_cif_int(value: str) -> int | None:
    text = value.strip()
    if not text:
        return None
    try:
        return int(float(text.split("(", 1)[0]))
    except ValueError:
        return None


def _is_structure_block(block: gemmi.cif.Block) -> bool:
    if not all(has_value(block, tag) for tag in CELL_TAGS):
        return False
    x = block.find_loop("_atom_site_fract_x")
    y = block.find_loop("_atom_site_fract_y")
    z = block.find_loop("_atom_site_fract_z")
    return min(len(x), len(y), len(z)) > 0


def select_structure_block(document: gemmi.cif.Document) -> gemmi.cif.Block:
    candidates = [block for block in document if _is_structure_block(block)]
    if not candidates:
        raise ValueError("CIF contains no block with complete cell parameters and fractional atom coordinates.")
    for preferred in ("standardized_unitcell", "conventional", "published_cell"):
        for block in candidates:
            if preferred in block.name.lower():
                return block
    return candidates[0]


def _find_space_group_by_name(symbol: str) -> gemmi.SpaceGroup | None:
    if not symbol:
        return None
    try:
        return gemmi.find_spacegroup_by_name(symbol)
    except (RuntimeError, ValueError):
        return None


def _space_group_setting(symbol: str) -> str | None:
    match = re.search(r":\s*([HR])\s*$", str(symbol).upper())
    return match.group(1) if match else None


def _is_rhombohedral_family_symbol(symbol: str) -> bool:
    return bool(re.match(r"^R(?:\s|-|\d)", str(symbol).strip(), flags=re.IGNORECASE))


def _close_metric(left: float, right: float, *, tolerance: float = 1e-5) -> bool:
    scale = max(abs(float(left)), abs(float(right)), 1.0)
    return abs(float(left) - float(right)) <= tolerance * scale


def _rhombohedral_setting_from_cell(cell: gemmi.UnitCell) -> str | None:
    """Infer an R-group setting only from an unambiguous cell metric."""

    lengths = (float(cell.a), float(cell.b), float(cell.c))
    angles = (float(cell.alpha), float(cell.beta), float(cell.gamma))
    if not all(math.isfinite(value) for value in (*lengths, *angles)):
        return None
    hexagonal = (
        _close_metric(lengths[0], lengths[1])
        and _close_metric(angles[0], 90.0)
        and _close_metric(angles[1], 90.0)
        and _close_metric(angles[2], 120.0)
    )
    if hexagonal:
        return "H"
    rhombohedral = (
        _close_metric(lengths[0], lengths[1])
        and _close_metric(lengths[1], lengths[2])
        and _close_metric(angles[0], angles[1])
        and _close_metric(angles[1], angles[2])
        and not _close_metric(angles[0], 90.0)
    )
    return "R" if rhombohedral else None


def _find_number_space_group(number: int, cell: gemmi.UnitCell) -> tuple[gemmi.SpaceGroup, str]:
    default = gemmi.find_spacegroup_by_number(number)
    if default is None:
        raise ValueError(f"Invalid International Tables space-group number: {number}.")
    default_symbol = default.xhm()
    if number not in RHOMBOHEDRAL_SPACE_GROUP_NUMBERS and not default_symbol.upper().startswith("R "):
        return default, "cif_number"
    setting = _rhombohedral_setting_from_cell(cell)
    if setting is None:
        raise ValueError(
            "Number-only rhombohedral space-group declaration cannot be resolved: "
            f"cell metric does not distinguish hexagonal (H) from rhombohedral (R) setting "
            f"for No. {number}. Provide an explicit space-group symbol with setting."
        )
    base_symbol = default_symbol.split(":", 1)[0]
    resolved = _find_space_group_by_name(f"{base_symbol}:{setting}")
    if resolved is None:
        raise ValueError(
            f"Could not resolve space-group No. {number} in explicit {setting} setting."
        )
    return resolved, f"cif_number_metric_{setting}"


def _resolve_space_group(
    small: gemmi.SmallStructure,
    block: gemmi.cif.Block,
) -> tuple[gemmi.SpaceGroup, list[str], dict[str, object]]:
    """Resolve the CIF space group without silently treating unknown declarations as P1."""

    warnings: list[str] = []
    small_symbol = str(small.spacegroup_hm or "").strip()
    declared_symbol = first_known(block, SPACE_GROUP_SYMBOL_TAGS)
    declared_number_text = first_known(block, SPACE_GROUP_NUMBER_TAGS)
    declared_number = _parse_cif_int(declared_number_text)
    # Hall symbols and explicit operators specify a setting even when H-M
    # and IT tags are absent. Gemmi resolves them on the native structure.
    native_group = small.spacegroup
    native_source = "cif_symmetry_operations" if small.symops else "cif_hall_symbol"
    has_native_declaration = bool(small.symops or small.spacegroup_hall)

    resolved: gemmi.SpaceGroup | None = None
    source = ""
    # Explicit CIF declarations take precedence over parser defaults. This is
    # important for files that provide only an International Tables number,
    # where a parser may otherwise expose a placeholder P1 symbol.
    if declared_symbol:
        declared_setting = _space_group_setting(declared_symbol)
        if _is_rhombohedral_family_symbol(declared_symbol) and declared_setting is None:
            # Gemmi resolves an unqualified R symbol to its H setting by
            # default.  That default is not safe for a CIF whose cell is in R
            # axes, so derive the setting from the metric only when it is
            # unambiguous; otherwise fail closed.
            unqualified = _find_space_group_by_name(declared_symbol)
            if unqualified is not None:
                if (
                    declared_number is not None
                    and int(unqualified.number) != declared_number
                ):
                    raise ValueError(
                        f"CIF symbol {declared_symbol!r} resolves to No. "
                        f"{unqualified.number}, but the declared number is "
                        f"{declared_number}."
                    )
                number = int(unqualified.number)
                if has_native_declaration and native_group is not None and native_group.number == number:
                    resolved, source = native_group, native_source
                else:
                    resolved, metric_source = _find_number_space_group(number, small.cell)
                    source = f"cif_symbol_metric_{metric_source.rsplit('_', 1)[-1]}"
            else:
                warnings.append(
                    f"Unrecognized space-group symbol {declared_symbol!r} from cif_symbol."
                )
        else:
            resolved = _find_space_group_by_name(declared_symbol)
            if resolved is not None:
                source = "cif_symbol"
            else:
                warnings.append(f"Unrecognized space-group symbol {declared_symbol!r} from cif_symbol.")

    if resolved is None and has_native_declaration and native_group is not None:
        if declared_number is None or native_group.number == declared_number:
            resolved, source = native_group, native_source

    if resolved is None and declared_number is not None:
        try:
            resolved, source = _find_number_space_group(declared_number, small.cell)
        except RuntimeError:
            # A declared number is an explicit crystallographic contract.  An
            # unresolved R/H setting must fail closed rather than silently
            # becoming P1 or Gemmi's default H setting.
            raise ValueError(
                f"Could not resolve declared International Tables space-group number "
                f"{declared_number} from the CIF cell metric."
            ) from None

    if resolved is None and small_symbol:
        resolved = _find_space_group_by_name(small_symbol)
        if resolved is not None:
            source = "gemmi_small_structure"
        else:
            warnings.append(
                f"Unrecognized space-group symbol {small_symbol!r} from gemmi_small_structure."
            )

    if resolved is None:
        if has_native_declaration:
            raise ValueError("Could not resolve the CIF symmetry operations or Hall symbol.")
        resolved = gemmi.find_spacegroup_by_number(1)
        source = "explicit_P1_fallback"
        warnings.append(
            "No recognized space-group declaration was available; the CIF is interpreted in P1. "
            "Systematic absences and multiplicities require independent verification."
        )

    if has_native_declaration and native_group is not None and native_group.operations() != resolved.operations():
        # An unqualified H-M name can describe both origin choices (e.g.
        # Fd-3m:1 and :2). An explicit Hall symbol or operator list selects
        # the actual origin for the supplied fractional coordinates.
        symbol_names_group = declared_symbol.replace(" ", "").casefold() == resolved.hm.replace(" ", "").casefold()
        if symbol_names_group and resolved.hm == native_group.hm:
            resolved, source = native_group, native_source
        else:
            raise ValueError(
                f"The symmetry used by Gemmi for site expansion ({native_group.xhm()}) "
                f"differs from the resolved CIF setting ({resolved.xhm()}). "
                "Check the supplied symmetry operators and space-group declarations."
            )
    if declared_number is not None and int(resolved.number) != declared_number:
        warnings.append(
            f"CIF space-group number {declared_number} conflicts with the resolved symbol "
            f"{resolved.xhm()} (No. {resolved.number})."
        )
    declared_group = _find_space_group_by_name(declared_symbol)
    if declared_group is not None and int(declared_group.number) != int(resolved.number):
        warnings.append(
            f"CIF symbol {declared_symbol!r} and the resolved group {resolved.xhm()} refer to different numbers."
        )

    metadata: dict[str, object] = {
        "space_group_resolution_source": source,
        "space_group_symbol_from_small_structure": small_symbol or None,
        "space_group_symbol_from_cif": declared_symbol or None,
        "space_group_hall_from_cif": small.spacegroup_hall or None,
        "space_group_number_from_cif": declared_number,
        "space_group_setting": (
            _space_group_setting(resolved.xhm())
        ),
    }
    return resolved, list(dict.fromkeys(warnings)), metadata


def _resolved_space_group_reparse_needed(
    block: gemmi.cif.Block,
) -> bool:
    """Return whether Gemmi must reparse after resolving the CIF declaration.

    Gemmi's parser can retain an IT number without attaching the corresponding
    operations to ``SmallStructure``.  It also defaults an unqualified R
    symbol to its H setting.  Both cases require an explicit canonical symbol
    before site expansion or crystallographic occupancy conversion.
    """

    declared_symbol = first_known(block, SPACE_GROUP_SYMBOL_TAGS)
    if not declared_symbol:
        return True
    if _is_rhombohedral_family_symbol(declared_symbol) and _space_group_setting(
        declared_symbol
    ) is None:
        return True
    # An unrecognised symbol can leave Gemmi's parser with no operations even
    # when a valid IT number is also present; rebuild from the resolved number.
    return _find_space_group_by_name(declared_symbol) is None


def _reparse_with_resolved_space_group(
    block: gemmi.cif.Block,
    space_group: gemmi.SpaceGroup,
) -> tuple[gemmi.SmallStructure, gemmi.SmallStructure]:
    """Rebuild both Gemmi structures with the authoritative H-M setting."""

    try:
        # ``Block.as_string`` gives us an isolated copy, so provenance tags in
        # the original block remain the exact values supplied by the CIF.
        resolved_block = gemmi.cif.read_string(block.as_string()).sole_block()
        canonical_symbol = space_group.xhm()
        for tag in SPACE_GROUP_SYMBOL_TAGS:
            resolved_block.set_pair(tag, canonical_symbol)
        for tag in SPACE_GROUP_NUMBER_TAGS:
            resolved_block.set_pair(tag, str(int(space_group.number)))
        small = gemmi.make_small_structure_from_block(resolved_block)
        structure_factor_small = gemmi.make_small_structure_from_block(resolved_block)
    except Exception as exc:
        raise ValueError(
            "Gemmi could not reparse the CIF with resolved space-group "
            f"symbol {space_group.xhm()!r}: {exc}"
        ) from exc
    return small, structure_factor_small


def resolve_structures(
    block: gemmi.cif.Block, small: gemmi.SmallStructure,
) -> tuple[gemmi.SmallStructure, gemmi.SmallStructure, gemmi.SpaceGroup, list[str], dict[str, object]]:
    """Use one setting for site expansion, structure factors and reflection families."""
    group, warnings, metadata = _resolve_space_group(small, block)
    reparse = _resolved_space_group_reparse_needed(block)
    if reparse:
        small, scattering = _reparse_with_resolved_space_group(block, group)
    else:
        scattering = gemmi.make_small_structure_from_block(block)
    small.spacegroup_hm = group.xhm()
    scattering.spacegroup_hm = group.xhm()
    metadata["space_group_reparsed_with_resolved_symbol"] = reparse
    return small, scattering, group, warnings, metadata
