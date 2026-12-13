from pathlib import Path
import subprocess
import sys
import warnings

import gemmi
import pytest

from diffractscout.structure import load_structure, structure_mass_metadata
from diffractscout.diffraction import simulate_powder_pattern
from diffractscout.models import AnalysisSettings


@pytest.mark.parametrize("declaration", ["cif_hall_symbol", "cif_symmetry_operations"])
def test_beta_ti_hall_and_operator_declarations_preserve_bcc_reflections(tmp_path, declaration):
    source = Path(__file__).resolve().parents[1] / "src/diffractscout/prototype_data/cod_9008554_beta_ti.cif"
    document = gemmi.cif.read_file(str(source))
    block = document.sole_block()
    block.find_pair_item("_symmetry_space_group_name_H-M").erase()
    block.find_pair_item("_space_group_IT_number").erase()
    if declaration == "cif_hall_symbol":
        block.find_loop("_space_group_symop_operation_xyz").erase()
    else:
        block.find_pair_item("_symmetry_space_group_name_Hall").erase()
    variant = tmp_path / "beta.cif"
    document.write_file(str(variant))

    structure = load_structure(variant)
    assert structure.space_group_number == 229
    assert structure.site_count_unit_cell == 2
    assert structure.source_metadata["space_group_resolution_source"] == declaration
    settings = AnalysisSettings(two_theta_max_deg=95)
    expected = simulate_powder_pattern(load_structure(source), settings)
    actual = simulate_powder_pattern(structure, settings)
    assert actual.reflections == expected.reflections
    assert all(sum(row.hkl) % 2 == 0 for row in actual.reflections)


def test_conflicting_site_and_reflection_symmetries_are_reported(tmp_path):
    source = Path(__file__).resolve().parents[1] / "src/diffractscout/prototype_data/cod_9008554_beta_ti.cif"
    document = gemmi.cif.read_file(str(source))
    document.sole_block().set_pair("_symmetry_space_group_name_H-M", "'P 1'")
    variant = tmp_path / "conflicting.cif"
    document.write_file(str(variant))
    with pytest.raises(ValueError, match="site expansion.*differs from the resolved CIF setting"):
        load_structure(variant)


def test_hall_symbol_selects_origin_of_unqualified_hm(demo_inputs, tmp_path):
    group = gemmi.find_spacegroup_by_name("F d -3 m:2")
    results = []
    for label in ("F d -3 m", "F d -3 m:2"):
        document = gemmi.cif.read_file(str(demo_inputs / "synthetic_fcc_al.cif"))
        block = document.sole_block()
        for tag in ("_space_group_IT_number", "_symmetry_Int_Tables_number",
                    "_space_group_name_H-M_alt", "_symmetry_space_group_name_H-M"):
            item = block.find_pair_item(tag)
            if item:
                item.erase()
        block.set_pair("_space_group_name_H-M_alt", gemmi.cif.quote(label))
        block.set_pair("_symmetry_space_group_name_Hall", gemmi.cif.quote(group.hall))
        path = tmp_path / f"origin{len(results)}.cif"
        document.write_file(str(path))
        structure = load_structure(path)
        assert structure.space_group_symbol == group.xhm()
        results.append(simulate_powder_pattern(structure, AnalysisSettings()).reflections)
    assert results[0] == results[1]


def test_load_synthetic_fcc(demo_inputs: Path) -> None:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        structure = load_structure(demo_inputs / "synthetic_fcc_al.cif")
    assert not any("OLD_ERROR_HANDLING" in str(item.message) for item in caught)
    assert structure.formula == "Al"
    assert structure.space_group_number == 225
    assert structure.space_group_symbol.replace(" ", "") == "Fm-3m"
    assert structure.site_count_asymmetric == 1
    assert structure.site_count_unit_cell == 4
    assert not structure.has_partial_occupancy
    assert structure.small_structure.sites[0].occ == 1.0
    assert structure.structure_factor_structure.sites[0].occ == 1.0 / 48.0
    assert len(structure.cif_sha256) == 64


def test_space_group_number_is_used_when_symbol_is_absent(tmp_path: Path) -> None:
    cif = tmp_path / "number_only.cif"
    cif.write_text(
        """data_number_only
_cell_length_a 4
_cell_length_b 4
_cell_length_c 4
_cell_angle_alpha 90
_cell_angle_beta 90
_cell_angle_gamma 90
_space_group_IT_number 225
loop_
_atom_site_label
_atom_site_type_symbol
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
_atom_site_occupancy
Al1 Al 0 0 0 1
""",
        encoding="utf-8",
    )
    structure = load_structure(cif)
    assert structure.space_group_number == 225
    assert structure.source_metadata["space_group_resolution_source"] == "cif_number"


def _write_space_group_variant(
    path: Path,
    *,
    number: int,
    symbol: str | None,
    cell: tuple[float, float, float, float, float, float],
    element: str = "Al",
    fractional: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> None:
    symbol_line = (
        f"_space_group_name_H-M_alt '{symbol}'\n" if symbol is not None else ""
    )
    path.write_text(
        f"""data_space_group_variant
_cell_length_a {cell[0]}
_cell_length_b {cell[1]}
_cell_length_c {cell[2]}
_cell_angle_alpha {cell[3]}
_cell_angle_beta {cell[4]}
_cell_angle_gamma {cell[5]}
{symbol_line}_space_group_IT_number {number}
loop_
_atom_site_label
_atom_site_type_symbol
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
_atom_site_occupancy
{element}1 {element} {fractional[0]} {fractional[1]} {fractional[2]} 1
""",
        encoding="utf-8",
    )


@pytest.mark.parametrize(
    ("name", "number", "symbol", "cell", "hkl", "element", "fractional"),
    [
        ("fcc", 225, "F m -3 m", (4, 4, 4, 90, 90, 90), (1, 1, 1), "Al", (0.0, 0.0, 0.0)),
        ("bcc", 229, "I m -3 m", (3, 3, 3, 90, 90, 90), (1, 1, 0), "Fe", (0.0, 0.0, 0.0)),
        ("r_hex", 166, "R -3 m:H", (4, 4, 6, 90, 90, 120), (0, 0, 3), "Al", (0.0, 0.0, 0.0)),
        ("r_rhom", 166, "R -3 m:R", (5, 5, 5, 75, 75, 75), (1, 1, 1), "Al", (0.0, 0.0, 0.0)),
    ],
)
def test_number_only_space_group_reparse_matches_explicit_symbol(
    tmp_path: Path,
    name: str,
    number: int,
    symbol: str,
    cell: tuple[float, float, float, float, float, float],
    hkl: tuple[int, int, int],
    element: str,
    fractional: tuple[float, float, float],
) -> None:
    number_only_path = tmp_path / f"{name}_number_only.cif"
    explicit_path = tmp_path / f"{name}_explicit.cif"
    _write_space_group_variant(
        number_only_path,
        number=number,
        symbol=None,
        cell=cell,
        element=element,
        fractional=fractional,
    )
    _write_space_group_variant(
        explicit_path,
        number=number,
        symbol=symbol,
        cell=cell,
        element=element,
        fractional=fractional,
    )

    number_only = load_structure(number_only_path)
    explicit = load_structure(explicit_path)

    assert number_only.space_group_symbol == explicit.space_group_symbol
    assert number_only.site_count_unit_cell == explicit.site_count_unit_cell
    assert number_only.formula == explicit.formula
    assert number_only.source_metadata["space_group_reparsed_with_resolved_symbol"] is True
    assert explicit.source_metadata["space_group_reparsed_with_resolved_symbol"] is False
    for key in ("formula_weight_g_mol", "density_g_cm3"):
        assert structure_mass_metadata(number_only)[key] == pytest.approx(
            structure_mass_metadata(explicit)[key], rel=1e-12
        )

    number_only_factor = gemmi.StructureFactorCalculatorX(number_only.small_structure.cell)
    explicit_factor = gemmi.StructureFactorCalculatorX(explicit.small_structure.cell)
    number_only_sf = number_only_factor.calculate_sf_from_small_structure(
        number_only.structure_factor_structure, hkl
    )
    explicit_sf = explicit_factor.calculate_sf_from_small_structure(
        explicit.structure_factor_structure, hkl
    )
    assert abs(number_only_sf) ** 2 == pytest.approx(abs(explicit_sf) ** 2, rel=1e-12)

    # If spglib is installed, a complete authoritative symmetry declaration
    # must not be reported as a mismatch merely because the CIF used a number.
    assert number_only.source_metadata["symmetry_crosscheck"] != "mismatch"
    assert explicit.source_metadata["symmetry_crosscheck"] != "mismatch"


def _write_number_only_r_cif(path: Path, *, rhombohedral: bool) -> None:
    if rhombohedral:
        cell = """_cell_length_a 5
_cell_length_b 5
_cell_length_c 5
_cell_angle_alpha 75
_cell_angle_beta 75
_cell_angle_gamma 75"""
    else:
        cell = """_cell_length_a 4
_cell_length_b 4
_cell_length_c 6
_cell_angle_alpha 90
_cell_angle_beta 90
_cell_angle_gamma 120"""
    path.write_text(
        f"""data_number_only_r
{cell}
_space_group_IT_number 146
loop_
_atom_site_label
_atom_site_type_symbol
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
_atom_site_occupancy
Al1 Al 0 0 0 1
""",
        encoding="utf-8",
    )


def test_number_only_r_group_uses_cell_metric_to_select_setting(tmp_path: Path) -> None:
    rhombohedral = tmp_path / "rhombohedral.cif"
    hexagonal = tmp_path / "hexagonal.cif"
    _write_number_only_r_cif(rhombohedral, rhombohedral=True)
    _write_number_only_r_cif(hexagonal, rhombohedral=False)
    r_structure = load_structure(rhombohedral)
    h_structure = load_structure(hexagonal)
    assert r_structure.space_group_symbol.endswith(":R")
    assert h_structure.space_group_symbol.endswith(":H")
    assert r_structure.source_metadata["space_group_setting"] == "R"
    assert h_structure.source_metadata["space_group_setting"] == "H"


@pytest.mark.parametrize(
    ("symbol", "rhombohedral", "expected", "expected_source"),
    [
        ("R -3:H", False, "H", "cif_symbol"),
        ("R -3:R", True, "R", "cif_symbol"),
        ("R -3", False, "H", "cif_symbol_metric_H"),
        ("R -3", True, "R", "cif_symbol_metric_R"),
    ],
)
def test_explicit_r_family_symbol_preserves_or_resolves_setting(
    tmp_path: Path,
    symbol: str,
    rhombohedral: bool,
    expected: str,
    expected_source: str,
) -> None:
    if rhombohedral:
        cell = """_cell_length_a 5
_cell_length_b 5
_cell_length_c 5
_cell_angle_alpha 75
_cell_angle_beta 75
_cell_angle_gamma 75"""
    else:
        cell = """_cell_length_a 4
_cell_length_b 4
_cell_length_c 6
_cell_angle_alpha 90
_cell_angle_beta 90
_cell_angle_gamma 120"""
    cif = tmp_path / f"explicit_{expected}_{symbol.replace(':', '_').replace(' ', '_')}.cif"
    cif.write_text(
        f"""data_explicit_r
{cell}
_space_group_name_H-M_alt '{symbol}'
loop_
_atom_site_label
_atom_site_type_symbol
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
_atom_site_occupancy
Al1 Al 0 0 0 1
""",
        encoding="utf-8",
    )
    structure = load_structure(cif)
    assert structure.space_group_symbol.endswith(f":{expected}")
    assert structure.source_metadata["space_group_setting"] == expected
    assert structure.source_metadata["space_group_resolution_source"] == expected_source


def test_unqualified_explicit_r_symbol_fails_on_ambiguous_metric(tmp_path: Path) -> None:
    cif = tmp_path / "ambiguous_r.cif"
    cif.write_text(
        """data_ambiguous_r
_cell_length_a 5
_cell_length_b 5
_cell_length_c 5
_cell_angle_alpha 90
_cell_angle_beta 90
_cell_angle_gamma 90
_space_group_name_H-M_alt 'R -3'
loop_
_atom_site_label
_atom_site_type_symbol
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
_atom_site_occupancy
Al1 Al 0 0 0 1
""",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="does not distinguish"):
        load_structure(cif)


@pytest.mark.parametrize("occupancy", ["?", ".", "nan", "inf", "-0.1", "1.1"])
def test_unknown_nonfinite_or_out_of_range_occupancy_fails_closed(
    tmp_path: Path, occupancy: str
) -> None:
    cif = tmp_path / "invalid_occupancy.cif"
    cif.write_text(
        f"""data_invalid_occupancy
_cell_length_a 4
_cell_length_b 4
_cell_length_c 4
_cell_angle_alpha 90
_cell_angle_beta 90
_cell_angle_gamma 90
_space_group_IT_number 225
loop_
_atom_site_label
_atom_site_type_symbol
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
_atom_site_occupancy
Al1 Al 0 0 0 {occupancy}
""",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="occupancy"):
        load_structure(cif)


@pytest.mark.parametrize("coordinate", ["?", ".", "nan", "inf", "-inf"])
def test_unknown_or_nonfinite_fractional_coordinate_fails_before_gemmi(
    tmp_path: Path, coordinate: str
) -> None:
    cif = tmp_path / "invalid_fractional_coordinate.cif"
    cif.write_text(
        f"""data_invalid_fractional_coordinate
_cell_length_a 4
_cell_length_b 4
_cell_length_c 4
_cell_angle_alpha 90
_cell_angle_beta 90
_cell_angle_gamma 90
_space_group_IT_number 225
loop_
_atom_site_label
_atom_site_type_symbol
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
_atom_site_occupancy
Al1 Al {coordinate} 0 0 1
""",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="fractional coordinate"):
        load_structure(cif)


def test_unknown_or_virtual_cif_element_fails_before_mass_and_diffraction(
    tmp_path: Path,
) -> None:
    cif = tmp_path / "unknown_element.cif"
    cif.write_text(
        """data_unknown_element
_cell_length_a 4
_cell_length_b 4
_cell_length_c 4
_cell_angle_alpha 90
_cell_angle_beta 90
_cell_angle_gamma 90
_space_group_IT_number 225
loop_
_atom_site_label
_atom_site_type_symbol
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
_atom_site_occupancy
Xx1 Xx 0 0 0 1
""",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match=r"unknown or virtual.*atomic_number=0"):
        load_structure(cif)


def test_deuterium_cif_element_remains_valid(tmp_path: Path) -> None:
    cif = tmp_path / "deuterium.cif"
    cif.write_text(
        """data_deuterium
_cell_length_a 4
_cell_length_b 4
_cell_length_c 4
_cell_angle_alpha 90
_cell_angle_beta 90
_cell_angle_gamma 90
_space_group_IT_number 1
loop_
_atom_site_label
_atom_site_type_symbol
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
_atom_site_occupancy
D1 D 0 0 0 1
""",
        encoding="utf-8",
    )

    structure = load_structure(cif)

    assert structure.small_structure.sites[0].element.name == "D"
    assert structure.small_structure.sites[0].element.atomic_number == 1


def test_invalid_fractional_coordinate_subprocess_exits_without_native_crash(
    tmp_path: Path,
) -> None:
    cif = tmp_path / "invalid_fractional_coordinate_subprocess.cif"
    cif.write_text(
        """data_invalid_fractional_coordinate_subprocess
_cell_length_a 4
_cell_length_b 4
_cell_length_c 4
_cell_angle_alpha 90
_cell_angle_beta 90
_cell_angle_gamma 90
_space_group_IT_number 225
loop_
_atom_site_label
_atom_site_type_symbol
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
_atom_site_occupancy
Al1 Al ? 0 0 1
""",
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from diffractscout.structure import load_structure; "
                f"load_structure({str(cif)!r})"
            ),
        ],
        capture_output=True,
        text=True,
        cwd=Path(__file__).parents[1],
    )
    assert result.returncode == 1
    assert "ValueError" in result.stderr
    assert "fractional coordinate" in result.stderr


def test_spglib_dict_and_attribute_datasets_are_supported(
    demo_inputs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import diffractscout.structure as structure_module

    structure = load_structure(demo_inputs / "synthetic_fcc_al.cif")

    class DictSpglib:
        @staticmethod
        def get_symmetry_dataset(_cell: object, **_kwargs: object) -> dict[str, object]:
            return {"number": 225, "international": "Fm-3m", "choice": ""}

    monkeypatch.setitem(sys.modules, "spglib", DictSpglib())
    assert structure_module._spglib_crosscheck(
        structure.small_structure,
        225,
        "F m -3 m",
    )[2] == "match"

    class Dataset:
        number = 225
        international = "Fm-3m"
        choice = ""

    class AttributeSpglib:
        @staticmethod
        def get_symmetry_dataset(_cell: object, **_kwargs: object) -> Dataset:
            return Dataset()

    monkeypatch.setitem(sys.modules, "spglib", AttributeSpglib())
    assert structure_module._spglib_crosscheck(
        structure.small_structure,
        225,
        "F m -3 m",
    )[2] == "match"


@pytest.mark.parametrize(
    ("symbol", "rhombohedral", "expected_symbol"),
    [
        ("R -3 m R", True, "R -3 m:R"),
        ("R -3 m H", False, "R -3 m:H"),
    ],
)
def test_space_delimited_rhombohedral_setting_resolves_via_cif_symbol(
    tmp_path: Path, symbol: str, rhombohedral: bool, expected_symbol: str
) -> None:
    cell = (
        "_cell_length_a 5\n_cell_length_b 5\n_cell_length_c 5\n"
        "_cell_angle_alpha 75\n_cell_angle_beta 75\n_cell_angle_gamma 75"
        if rhombohedral
        else "_cell_length_a 4\n_cell_length_b 4\n_cell_length_c 6\n"
        "_cell_angle_alpha 90\n_cell_angle_beta 90\n_cell_angle_gamma 120"
    )
    cif = tmp_path / f"{symbol.replace(' ', '_')}.cif"
    cif.write_text(
        f"""data_space_delimited_r
{cell}
_space_group_name_H-M_alt '{symbol}'
loop_
_atom_site_label
_atom_site_type_symbol
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
_atom_site_occupancy
Al1 Al 0 0 0 1
""",
        encoding="utf-8",
    )
    structure = load_structure(cif)
    assert structure.space_group_symbol == expected_symbol
    assert structure.source_metadata["space_group_resolution_source"] == "cif_symbol"
    assert structure.source_metadata["space_group_setting"] == expected_symbol.rsplit(":", 1)[-1]


def test_space_delimited_r_setting_with_hexagonal_cell_fails_compatibility(
    tmp_path: Path,
) -> None:
    cif = tmp_path / "r_setting_on_hex_cell.cif"
    cif.write_text(
        """data_r_setting_on_hex_cell
_cell_length_a 4
_cell_length_b 4
_cell_length_c 6
_cell_angle_alpha 90
_cell_angle_beta 90
_cell_angle_gamma 120
_symmetry_space_group_name_H-M 'R -3 m R'
loop_
_atom_site_label
_atom_site_type_symbol
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
_atom_site_occupancy
Al1 Al 0 0 0 1
""",
        encoding="utf-8",
    )
    structure = load_structure(cif)
    assert structure.space_group_symbol == "R -3 m:R"
    assert structure.source_metadata["space_group_resolution_source"] == "cif_symbol"
    with pytest.raises(ValueError, match="unit-cell metric is incompatible"):
        simulate_powder_pattern(structure, AnalysisSettings())


def _write_occupancy_example(path: Path, group: str, rows: str) -> bytes:
    raw = f"""data_positions
_cell_length_a 4
_cell_length_b 4
_cell_length_c 4
_cell_angle_alpha 90
_cell_angle_beta 90
_cell_angle_gamma 90
_symmetry_space_group_name_H-M '{group}'
loop_
_atom_site_label
_atom_site_type_symbol
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
_atom_site_occupancy
{rows}
""".encode()
    path.write_bytes(raw)
    return raw


def test_overoccupancy_after_symmetry_expansion_preserves_declared_sites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The three face centres already belong to a single orbit of P 2 3.
    path = tmp_path / "faces.cif"
    raw = _write_occupancy_example(
        path, "P 2 3",
        "Al1 Al 0 0 0 1\nAl2 Al 0.5 0.5 0 1\nAl3 Al 0 0.5 0.5 1\nAl4 Al 0.5 0 0.5 1",
    )
    monkeypatch.setitem(sys.modules, "spglib", None)
    loaded = load_structure(path)
    assert path.read_bytes() == raw
    assert loaded.site_count_asymmetric == 4 and loaded.site_count_unit_cell == 10
    assert not loaded.has_partial_occupancy
    assert all(site.occ == 1.0 for site in loaded.small_structure.sites)
    alerts = [note for note in loaded.warnings if "over-occupancy" in note]
    assert len(alerts) == 1
    assert "3 periodic positions" in alerts[0] and "maximum 3 " in alerts[0]
    assert "intensities" in alerts[0] and "density" in alerts[0]


@pytest.mark.parametrize(
    ("fraction", "x", "expected"),
    [(0.5, 1.0, False), (0.500005, 0.0, False), (0.25, 0.0, False),
     (0.6, -0.00005, True), (0.6, 0.0001, False)],
)
def test_overoccupancy_respects_periodic_mixtures_and_tolerances(
    tmp_path: Path, fraction: float, x: float, expected: bool
) -> None:
    path = tmp_path / "mixed.cif"
    _write_occupancy_example(path, "P 1", f"Fe1 Fe 0 0 0 0.5\nCr1 Cr {x} 0 0 {fraction}")
    record = load_structure(path)
    assert record.has_partial_occupancy
    assert any("Partial occupancies" in note for note in record.warnings)
    assert any("over-occupancy" in note for note in record.warnings) is expected


def test_position_grouping_wraps_all_axes_and_keeps_the_first_match() -> None:
    from diffractscout.structure import _group_expanded_sites

    # A point can lie in two neighbourhoods. Take the first matching representative,
    # including across the origin, without chaining near neighbours.
    sites = []
    for x in (0.00015, 0.0, 0.000075, 0.99995, 0.99989):
        site = gemmi.SmallStructure.Site()
        site.fract = gemmi.Fractional(x, x, x)
        sites.append(site)
    groups = _group_expanded_sites(sites)
    assert [members for _, members in groups] == [
        [sites[0], sites[2]], [sites[1], sites[3]], [sites[4]]
    ]
