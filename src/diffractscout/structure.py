"""CIF loading and non-destructive structural validation."""

from __future__ import annotations

import math
import re
import warnings as warning_control
from collections import defaultdict
from itertools import product
from pathlib import Path
from typing import Iterable

import gemmi
import numpy as np

from .cif_input import (
    CELL_TAGS as CELL_TAGS,
    RHOMBOHEDRAL_SPACE_GROUP_NUMBERS as RHOMBOHEDRAL_SPACE_GROUP_NUMBERS,
    SPACE_GROUP_NUMBER_TAGS as SPACE_GROUP_NUMBER_TAGS,
    SPACE_GROUP_SYMBOL_TAGS as SPACE_GROUP_SYMBOL_TAGS,
    clean_value as _clean_cif_value,
    first_known as _first_known,
    resolve_structures,
    select_structure_block as select_structure_block,
)
from .models import StructureRecord
from .utils import sha256_file

# CODATA 2018 Avogadro constant; density uses Å³ → cm³ via 1e-24.
AVOGADRO_PER_MOL = 6.02214076e23

SOURCE_IDENTIFIER_TAGS = (
    "_database_code_ICSD",
    "_cod_database_code",
    "_database_code_depnum_ccdc_archive",
    "_audit_block_doi",
)


def _formula_from_expanded_sites(sites: Iterable[gemmi.SmallStructure.Site]) -> str:
    counts: dict[str, float] = defaultdict(float)
    for site in sites:
        symbol = site.element.name
        if symbol and site.occ > 0:
            counts[symbol] += float(site.occ)
    if not counts:
        return "unknown"

    values = list(counts.values())
    rounded = [round(value) for value in values]
    if all(abs(value - integer) < 1e-6 for value, integer in zip(values, rounded, strict=True)):
        integers = [int(value) for value in rounded]
        divisor = 0
        for value in integers:
            divisor = math.gcd(divisor, value)
        divisor = max(divisor, 1)
        counts = {key: value / divisor for key, value in counts.items()}

    def format_amount(value: float) -> str:
        if abs(value - 1.0) < 1e-8:
            return ""
        if abs(value - round(value)) < 1e-8:
            return str(int(round(value)))
        return f"{value:.4g}"

    return "".join(f"{symbol}{format_amount(amount)}" for symbol, amount in counts.items())


def _formula_from_block(block: gemmi.cif.Block, expanded_sites: list[gemmi.SmallStructure.Site]) -> str:
    for tag in ("_chemical_formula_sum", "_chemical_formula_structural"):
        value = _clean_cif_value(block.find_value(tag))
        if value not in {"", "?", "."}:
            return value.replace(" ", "")
    return _formula_from_expanded_sites(expanded_sites)


def _validate_raw_occupancies(block: gemmi.cif.Block) -> None:
    """Reject unknown/non-finite/out-of-range CIF occupancies before Gemmi defaults them."""

    column = block.find_loop("_atom_site_occupancy")
    if column is None:
        return
    for index in range(len(column)):
        raw = _clean_cif_value(column[index])
        if raw in {"", "?", "."}:
            raise ValueError(
                f"CIF atom-site occupancy at row {index + 1} is unknown ({raw or 'empty'}); "
                "provide a finite value in [0, 1]."
            )
        token = raw.split("(", 1)[0].strip()
        if "(" in raw and not re.fullmatch(
            r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?\(\d+\)",
            raw,
        ):
            raise ValueError(
                f"CIF atom-site occupancy at row {index + 1} is malformed: {raw!r}."
            )
        try:
            occupancy = float(token)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"CIF atom-site occupancy at row {index + 1} is not numeric: {raw!r}."
            ) from exc
        if not math.isfinite(occupancy):
            raise ValueError(
                f"CIF atom-site occupancy at row {index + 1} is non-finite: {raw!r}."
            )
        if not 0.0 <= occupancy <= 1.0:
            raise ValueError(
                f"CIF atom-site occupancy at row {index + 1} is outside [0, 1]: {raw!r}."
            )


def _validate_raw_fractional_coordinates(block: gemmi.cif.Block) -> None:
    """Reject unknown or non-finite fractional coordinates before Gemmi parses them.

    Gemmi's native structure builder is not a safe boundary for CIF values such
    as ``?`` or ``nan``.  Validate the raw loop tokens first so malformed input
    produces a normal Python exception instead of entering native code with an
    invalid coordinate.
    """

    columns = {
        axis: block.find_loop(f"_atom_site_fract_{axis}")
        for axis in ("x", "y", "z")
    }
    lengths = {axis: len(column) for axis, column in columns.items()}
    if len(set(lengths.values())) != 1:
        raise ValueError(
            "CIF atom-site fractional coordinate columns have inconsistent row counts: "
            f"{lengths}."
        )
    row_count = next(iter(lengths.values()), 0)
    if row_count == 0:
        raise ValueError("CIF contains no complete fractional coordinate rows.")

    numeric_with_uncertainty = re.compile(
        r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?(?:\(\d+\))?$"
    )
    for index in range(row_count):
        for axis, column in columns.items():
            raw = _clean_cif_value(column[index])
            if raw in {"", "?", "."}:
                raise ValueError(
                    f"CIF atom-site fractional coordinate {axis} at row {index + 1} "
                    f"is unknown ({raw or 'empty'}); provide a finite numeric value."
                )
            token = raw.split("(", 1)[0].strip()
            try:
                coordinate = float(token)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"CIF atom-site fractional coordinate {axis} at row {index + 1} "
                    f"is not numeric: {raw!r}."
                ) from exc
            if not math.isfinite(coordinate):
                raise ValueError(
                    f"CIF atom-site fractional coordinate {axis} at row {index + 1} "
                    f"is non-finite: {raw!r}."
                )
            if not numeric_with_uncertainty.fullmatch(raw):
                raise ValueError(
                    f"CIF atom-site fractional coordinate {axis} at row {index + 1} "
                    f"is malformed: {raw!r}."
                )


def _validate_parsed_elements(*structures: gemmi.SmallStructure) -> None:
    """Reject unknown/virtual Gemmi elements before mass or diffraction work."""

    for structure in structures:
        for site in structure.sites:
            element = site.element
            atomic_number = int(getattr(element, "atomic_number", 0))
            if atomic_number > 0:
                continue
            label = str(getattr(site, "label", "") or "")
            type_symbol = str(getattr(site, "type_symbol", "") or "")
            raise ValueError(
                f"CIF atom site {label or '<unlabeled>'!r} has unknown or virtual "
                f"element {type_symbol or element.name!r} (atomic_number={atomic_number}); "
                "refusing mass and diffraction output."
            )


def _dataset_value(dataset: object, name: str) -> object:
    if isinstance(dataset, dict):
        return dataset.get(name)
    return getattr(dataset, name, None)


_Position = tuple[float, float, float]
_SiteGroup = tuple[_Position, list[gemmi.SmallStructure.Site]]
_POSITION_TOL = 1e-4
_OCCUPANCY_TOL = 1e-5
# A power-of-two bin wider than the fractional tolerance needs only adjacent bins.
_BINS = 8192


def _group_expanded_sites(sites: list[gemmi.SmallStructure.Site]) -> list[_SiteGroup]:
    """Group periodic positions for diagnostics only, retaining the first matching site."""
    groups: list[_SiteGroup] = []
    bins: dict[tuple[int, ...], list[int]] = defaultdict(list)
    for site in sites:
        coords = (site.fract.x % 1.0, site.fract.y % 1.0, site.fract.z % 1.0)
        key = tuple(int(c * _BINS) % _BINS for c in coords)
        neighbours = [((i - 1) % _BINS, i, (i + 1) % _BINS) for i in key]
        # Preserve input order even if two distinct groups are both within tolerance.
        candidates = sorted(i for cell in product(*neighbours) for i in bins.get(cell, ()))
        for idx in candidates:
            existing, members = groups[idx]
            if all(
                min(abs(c - e), 1.0 - abs(c - e)) < _POSITION_TOL
                for c, e in zip(coords, existing, strict=True)
            ):
                members.append(site)
                break
        else:
            bins[key].append(len(groups))
            groups.append((coords, [site]))
    return groups


def _overoccupancy_warning(groups: list[_SiteGroup]) -> str | None:
    totals = [math.fsum(float(site.occ) for site in members) for _, members in groups]
    count = sum(total > 1.0 + _OCCUPANCY_TOL for total in totals)
    if not count:
        return None
    index = totals.index(max(totals))
    position = ", ".join(f"{v:.6g}" for v in groups[index][0])
    return (
        f"Possible over-occupancy after symmetry expansion at {count} periodic "
        f"position{'s' if count != 1 else ''} (maximum {totals[index]:.8g} at fractional "
        f"coordinates {position}). Check for duplicate symmetry-equivalent CIF sites "
        "before using intensities, unit-cell mass or density. Input occupancies were retained."
    )


def _spglib_crosscheck(
    small: gemmi.SmallStructure,
    declared_number: int,
    declared_symbol: str = "",
    *,
    groups: list[_SiteGroup] | None = None,
) -> tuple[int | None, str | None, str]:
    try:
        import spglib  # type: ignore[import-not-found]
    except ImportError:
        return None, None, "not_available"

    try:
        if groups is None:
            groups = _group_expanded_sites(list(small.get_all_unit_cell_sites()))
        if not groups:
            return None, None, "failed"
        lattice = np.asarray(small.cell.orth.mat, dtype=float).T
        positions = np.asarray([position for position, _ in groups], dtype=float)
        species_ids: dict[tuple[tuple[int, float], ...], int] = {}
        atomic_number_list: list[int] = []
        for _, members in groups:
            composition = [
                (int(site.element.atomic_number), round(float(site.occ), 5)) for site in members
            ]
            signature = tuple(sorted(composition))
            if signature not in species_ids:
                species_ids[signature] = len(species_ids) + 1
            atomic_number_list.append(species_ids[signature])
        atomic_numbers = np.asarray(atomic_number_list, dtype=int)
        with warning_control.catch_warnings():
            # spglib 2.7 warns before its 2.8 exception-mode transition. The
            # cross-check already handles failure explicitly, so suppress only
            # that upstream compatibility warning and keep all other warnings.
            warning_control.filterwarnings(
                "ignore",
                message="Set OLD_ERROR_HANDLING to false and catch the errors directly.",
                category=DeprecationWarning,
                module=r"spglib(?:\..*)?",
            )
            dataset = spglib.get_symmetry_dataset(
                (lattice, positions, atomic_numbers), symprec=1e-3
            )
    except Exception:
        return None, None, "failed"
    if dataset is None:
        return None, None, "failed"
    try:
        number_raw = _dataset_value(dataset, "number")
        symbol_raw = _dataset_value(dataset, "international")
        if number_raw is None or symbol_raw is None:
            return None, None, "failed"
        number = int(number_raw)
        symbol = str(symbol_raw)
        declared_upper = str(declared_symbol or "").strip().upper()
        declared_setting = (
            declared_upper.rsplit(":", 1)[-1]
            if ":" in declared_upper and declared_upper.rsplit(":", 1)[-1] in {"H", "R"}
            else ""
        )
        # spglib commonly reports an R-family international symbol without a
        # setting suffix; its ``choice`` field can describe the transformed
        # basis rather than Gemmi's CIF H/R declaration.  Compare settings
        # only when spglib states one explicitly, avoiding a false mismatch
        # for an otherwise authoritative R/H CIF.
        detected_setting = (
            symbol.upper().rsplit(":", 1)[-1]
            if ":" in symbol.upper() and symbol.upper().rsplit(":", 1)[-1] in {"H", "R"}
            else ""
        )
        setting_matches = not declared_setting or not detected_setting or declared_setting == detected_setting
    except (TypeError, ValueError, AttributeError):
        return None, None, "failed"
    status = "match" if number == declared_number and setting_matches else "mismatch"
    return number, symbol, status


def unit_cell_formula_weight_g_mol(small: gemmi.SmallStructure) -> float | None:
    """Sum elemental atomic weights × occupancy over expanded unit-cell sites.

    Uses ``gemmi.Element.weight`` (IUPAC conventional atomic weights). Returns
    None when no occupied sites contribute a finite mass.
    """

    total = 0.0
    counted = False
    for site in small.get_all_unit_cell_sites():
        occ = float(site.occ)
        if occ <= 0:
            continue
        try:
            mass = float(site.element.weight)
        except Exception:
            return None
        if not math.isfinite(mass) or mass <= 0:
            return None
        total += occ * mass
        counted = True
    if not counted or not math.isfinite(total) or total <= 0:
        return None
    return float(total)


def density_g_cm3(formula_weight_g_mol: float, volume_A3: float) -> float | None:
    """Crystallographic density ρ = M / (N_A · V) with V in cm³ from Å³."""

    if not math.isfinite(formula_weight_g_mol) or formula_weight_g_mol <= 0:
        return None
    if not math.isfinite(volume_A3) or volume_A3 <= 0:
        return None
    # V_cm3 = V_A3 * 1e-24; ρ = M / (N_A * V_cm3) = M * 1e24 / (N_A * V_A3)
    return float(formula_weight_g_mol * 1.0e24 / (AVOGADRO_PER_MOL * volume_A3))


def structure_mass_metadata(structure: StructureRecord) -> dict[str, float | None]:
    """Return unit-cell formula weight and density for analysis metadata."""

    small = structure.small_structure
    volume = float(small.cell.volume) if small is not None else float("nan")
    formula_weight = unit_cell_formula_weight_g_mol(small) if small is not None else None
    density = (
        density_g_cm3(formula_weight, volume)
        if formula_weight is not None and math.isfinite(volume)
        else None
    )
    return {
        "cell_volume_A3": float(volume) if math.isfinite(volume) else None,
        "formula_weight_g_mol": formula_weight,
        "density_g_cm3": density,
    }


def load_structure(cif_path: str | Path) -> StructureRecord:
    path = Path(cif_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"CIF file not found: {path}")

    try:
        document = gemmi.cif.read_file(str(path))
    except Exception as exc:
        raise ValueError(f"Gemmi could not read CIF {path.name}: {exc}") from exc
    block = select_structure_block(document)
    _validate_raw_occupancies(block)
    _validate_raw_fractional_coordinates(block)
    try:
        small = gemmi.make_small_structure_from_block(block)
    except Exception as exc:
        raise ValueError(f"Gemmi could not parse a crystal structure from {path.name}: {exc}") from exc

    cell = small.cell
    values = (cell.a, cell.b, cell.c, cell.alpha, cell.beta, cell.gamma)
    if any(not np.isfinite(value) for value in values) or min(cell.a, cell.b, cell.c) <= 0:
        raise ValueError(f"CIF has invalid unit-cell parameters: {values}")
    if any(angle <= 0 or angle >= 180 for angle in (cell.alpha, cell.beta, cell.gamma)):
        raise ValueError(f"CIF has invalid unit-cell angles: {(cell.alpha, cell.beta, cell.gamma)}")
    if not np.isfinite(float(cell.volume)) or float(cell.volume) <= 0:
        raise ValueError("CIF unit-cell volume is non-positive or non-finite.")

    small, structure_factor_small, space_group, warnings, space_group_metadata = (
        resolve_structures(block, small)
    )
    _validate_parsed_elements(small, structure_factor_small)

    asymmetric_sites = list(small.sites)
    if not asymmetric_sites:
        raise ValueError("CIF contains no atomic sites after parsing.")
    expanded_sites = list(small.get_all_unit_cell_sites())
    partial = any(abs(float(site.occ) - 1.0) > 1e-8 for site in asymmetric_sites)

    # Gemmi's small-structure structure-factor calculator expects
    # crystallographic occupancies, which account for special-position
    # multiplicity. The original CIF occupancies are retained in ``small`` for
    # validation and composition reporting.
    try:
        structure_factor_small.change_occupancies_to_crystallographic()
    except Exception as exc:
        raise ValueError(f"Could not convert CIF occupancies for structure-factor calculation: {exc}") from exc

    if partial:
        warnings.append(
            "Partial occupancies are included in the kinematic structure-factor calculation; "
            "reported intensities represent the average CIF structure."
        )

    groups = _group_expanded_sites(expanded_sites)
    if note := _overoccupancy_warning(groups):
        warnings.append(note)
    detected_number, detected_symbol, crosscheck = _spglib_crosscheck(
        small,
        int(space_group.number),
        space_group.xhm(),
        groups=groups,
    )
    if crosscheck == "mismatch":
        warnings.append(
            f"spglib detected {detected_symbol} (No. {detected_number}) while the resolved CIF/Gemmi "
            f"setting is {space_group.xhm()} (No. {space_group.number})."
        )
    elif crosscheck == "failed":
        warnings.append("spglib symmetry cross-check did not return a dataset.")
    elif crosscheck == "not_available":
        warnings.append("spglib is unavailable; independent symmetry cross-check was skipped.")

    source_metadata: dict[str, object] = {
        **space_group_metadata,
        "symmetry_crosscheck": crosscheck,
        "detected_space_group_symbol": detected_symbol,
        "detected_space_group_number": detected_number,
    }
    source_identifiers = {
        tag: value
        for tag in SOURCE_IDENTIFIER_TAGS
        if (value := _first_known(block, (tag,)))
    }
    if source_identifiers:
        source_metadata["cif_source_identifiers"] = source_identifiers

    mp_match = re.search(r"(mp-\d+)", path.name, flags=re.IGNORECASE)
    if mp_match:
        material_id = mp_match.group(1).lower()
        source_metadata.update(
            {
                "material_id": material_id,
                "material_url": f"https://materialsproject.org/materials/{material_id}",
            }
        )

    return StructureRecord(
        cif_path=path,
        cif_sha256=sha256_file(path),
        data_block=block.name,
        formula=_formula_from_block(block, expanded_sites),
        cell_parameters=tuple(float(value) for value in values),
        space_group_symbol=space_group.xhm(),
        space_group_number=int(space_group.number),
        site_count_asymmetric=len(asymmetric_sites),
        site_count_unit_cell=len(expanded_sites),
        has_partial_occupancy=partial,
        warnings=list(dict.fromkeys(warnings)),
        source_metadata=source_metadata,
        small_structure=small,
        structure_factor_structure=structure_factor_small,
        space_group_object=space_group,
    )
