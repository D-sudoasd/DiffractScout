from pathlib import Path
import json
import errno
import shutil

import pytest
from openpyxl import load_workbook

from diffractscout.cli import main as cli_main
import diffractscout.quick_export as quick_export_module
from diffractscout.elasticity_input import parse_cubic_cij
from diffractscout.models import AnalysisSettings, PipelineResult
from diffractscout.pipeline import analyze_cifs
from diffractscout.quick_export import build_parser as build_quick_export_parser
from diffractscout.quick_export import main as quick_export_main
from diffractscout.quick_export import _copy_excel_atomic, quick_export
from diffractscout.validation import verify_bundle


def test_quick_export_xlsx_writes_excel_and_bundle(demo_inputs: Path, tmp_path: Path) -> None:
    excel = tmp_path / "report.xlsx"
    result = quick_export([demo_inputs], excel)
    assert excel.is_file()
    bundle = tmp_path / "report_bundle"
    assert result.output_dir == bundle.resolve()
    assert (bundle / "manifest.json").is_file()
    assert (bundle / "results.xlsx").is_file()
    assert verify_bundle(bundle)["ok"]
    workbook = load_workbook(excel, read_only=True)
    assert "Peaks" in workbook.sheetnames
    assert not list(tmp_path.glob(".report.xlsx.diffractscout-lock"))
    assert not list(tmp_path.glob(".report.xlsx.*.tmp"))


def test_quick_export_does_not_replace_existing_excel_without_authorization(
    demo_inputs: Path, tmp_path: Path
) -> None:
    excel = tmp_path / "existing.xlsx"
    excel.write_bytes(b"user workbook")

    with pytest.raises(FileExistsError, match="already exists"):
        quick_export([demo_inputs], excel)

    assert excel.read_bytes() == b"user workbook"
    assert not (tmp_path / "existing_bundle").exists()


def test_atomic_excel_copy_preserves_target_created_during_export(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "source.xlsx"
    target = tmp_path / "result.xlsx"
    source.write_bytes(b"completed-workbook")

    real_copy2 = shutil.copy2

    def racing_copy(source_path: Path, temporary_path: Path) -> Path:
        copied = real_copy2(source_path, temporary_path)
        target.write_bytes(b"external-file")
        return copied

    monkeypatch.setattr("diffractscout.quick_export.shutil.copy2", racing_copy)

    with pytest.raises(FileExistsError, match="created while exporting"):
        _copy_excel_atomic(source, target, overwrite=False)

    assert target.read_bytes() == b"external-file"
    assert not list(tmp_path.glob(".result.xlsx.*.tmp"))


def test_atomic_excel_copy_falls_back_to_exclusive_create_without_hardlink(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "source.xlsx"
    target = tmp_path / "result.xlsx"
    source.write_bytes(b"completed-workbook")

    def no_hardlink(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.EOPNOTSUPP, "hardlinks unavailable")

    monkeypatch.setattr("diffractscout.quick_export.os.link", no_hardlink)
    _copy_excel_atomic(source, target, overwrite=False)

    assert target.read_bytes() == source.read_bytes()
    assert not list(tmp_path.glob(".*.tmp"))


def test_atomic_excel_fallback_removes_owned_partial_target_on_copy_error(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "source.xlsx"
    target = tmp_path / "partial.xlsx"
    source.write_bytes(b"completed-workbook")

    monkeypatch.setattr(
        "diffractscout.quick_export.os.link",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            OSError(errno.EOPNOTSUPP, "hardlinks unavailable")
        ),
    )

    def partial_then_fail(_source: object, destination: object) -> None:
        destination.write(b"partial")  # type: ignore[union-attr]
        raise OSError("fallback copy failure")

    monkeypatch.setattr("diffractscout.quick_export.shutil.copyfileobj", partial_then_fail)
    with pytest.raises(OSError, match="fallback copy failure"):
        _copy_excel_atomic(source, target, overwrite=False)
    assert not target.exists()
    assert not list(tmp_path.glob(".*.tmp"))


def test_atomic_excel_fallback_rejects_short_write_and_cleans_target(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "source.xlsx"
    target = tmp_path / "short.xlsx"
    source.write_bytes(b"completed-workbook")

    monkeypatch.setattr(
        "diffractscout.quick_export.os.link",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            OSError(errno.EOPNOTSUPP, "hardlinks unavailable")
        ),
    )

    def short_write(_source: object, destination: object) -> None:
        destination.write(b"partial")  # type: ignore[union-attr]

    monkeypatch.setattr("diffractscout.quick_export.shutil.copyfileobj", short_write)
    with pytest.raises(OSError, match="integrity verification"):
        _copy_excel_atomic(source, target, overwrite=False)
    assert not target.exists()
    assert not list(tmp_path.glob(".*.tmp"))


def test_atomic_excel_fallback_cleanup_failure_does_not_mask_primary_error(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "source.xlsx"
    target = tmp_path / "cleanup-failure.xlsx"
    source.write_bytes(b"completed-workbook")

    monkeypatch.setattr(
        "diffractscout.quick_export.os.link",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            OSError(errno.EOPNOTSUPP, "hardlinks unavailable")
        ),
    )

    def partial_then_fail(_source: object, destination: object) -> None:
        destination.write(b"partial")  # type: ignore[union-attr]
        raise OSError("primary fallback failure")

    monkeypatch.setattr("diffractscout.quick_export.shutil.copyfileobj", partial_then_fail)
    original_unlink = Path.unlink

    def fail_target_unlink(self: Path, *args: object, **kwargs: object) -> None:
        if self == target:
            raise PermissionError("cleanup failure")
        original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_target_unlink)
    with pytest.raises(OSError, match="primary fallback failure"):
        _copy_excel_atomic(source, target, overwrite=False)


def test_quick_export_xlsx_lock_competition_fails_closed(
    demo_inputs: Path, tmp_path: Path, monkeypatch
) -> None:
    import diffractscout.quick_export as quick_export_module

    def lock_unavailable(*_args: object, **_kwargs: object) -> Path:
        raise FileExistsError("Excel output transaction lock is unavailable")

    def unexpected_analysis(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("analysis must not start while the Excel lock is held")

    monkeypatch.setattr(quick_export_module, "_acquire_transaction_lock", lock_unavailable)
    monkeypatch.setattr(quick_export_module, "analyze_cifs", unexpected_analysis)
    with pytest.raises(FileExistsError, match="transaction lock"):
        quick_export([demo_inputs], tmp_path / "locked.xlsx")


def test_quick_export_can_atomically_replace_existing_excel_when_authorized(
    demo_inputs: Path, tmp_path: Path
) -> None:
    excel = tmp_path / "existing.xlsx"
    excel.write_bytes(b"old workbook")

    result = quick_export([demo_inputs], excel, overwrite=True)

    assert result.output_dir == (tmp_path / "existing_bundle").resolve()
    assert excel.read_bytes() != b"old workbook"
    assert load_workbook(excel, read_only=True).sheetnames


def test_quick_export_directory_mode(demo_inputs: Path, tmp_path: Path) -> None:
    output = tmp_path / "lab_bundle"
    result = quick_export([demo_inputs], output)
    assert result.output_dir == output.resolve()
    assert (output / "results.xlsx").is_file()
    assert result.analyses[0].metadata.get("export_lab_views") is True


def test_quick_export_rejects_no_excel_for_xlsx_api_output(
    demo_inputs: Path, tmp_path: Path
) -> None:
    excel = tmp_path / "no-excel.xlsx"

    with pytest.raises(ValueError, match="include_excel=False.*incompatible"):
        quick_export([demo_inputs], excel, include_excel=False)

    assert not excel.exists()
    assert not (tmp_path / "no-excel_bundle").exists()


@pytest.mark.parametrize("entrypoint", ["standalone", "subcommand"])
def test_quick_export_clis_reject_no_excel_for_xlsx_output(
    demo_inputs: Path, tmp_path: Path, capsys, entrypoint: str
) -> None:
    excel = tmp_path / f"no-excel-{entrypoint}.xlsx"
    if entrypoint == "standalone":
        args = [str(demo_inputs), "-o", str(excel), "--no-excel"]
        code = quick_export_main(args)
    else:
        args = ["quick-export", str(demo_inputs), "-o", str(excel), "--no-excel"]
        code = cli_main(args)

    assert code == 2
    assert "An .xlsx output path requires Excel output" in capsys.readouterr().err
    assert not excel.exists()
    assert not (tmp_path / f"no-excel-{entrypoint}_bundle").exists()


@pytest.mark.parametrize("failure", ["permission", "runtime"])
def test_quick_export_reports_bundle_recovery_after_external_excel_failure(
    demo_inputs: Path, tmp_path: Path, monkeypatch, failure: str
) -> None:
    excel = tmp_path / f"locked-{failure}.xlsx"
    excel.write_bytes(b"existing workbook")

    def fail_publish(_source: Path, target: Path, *, overwrite: bool) -> None:
        assert overwrite is True
        if failure == "permission":
            raise PermissionError(errno.EACCES, "workbook is open", str(target))
        raise RuntimeError("simulated source integrity failure")

    monkeypatch.setattr("diffractscout.quick_export._copy_excel_atomic", fail_publish)
    error_type = PermissionError if failure == "permission" else RuntimeError
    with pytest.raises(error_type) as exc_info:
        quick_export([demo_inputs], excel, overwrite=True)

    bundle = tmp_path / f"locked-{failure}_bundle"
    recovery_error = str(exc_info.value)
    source_workbook = bundle / "results.xlsx"
    assert "bundle remains at" in recovery_error
    assert str(bundle) in recovery_error
    assert "diffractscout verify" in recovery_error
    assert str(source_workbook) in recovery_error
    assert excel.read_bytes() == b"existing workbook"
    assert source_workbook.is_file()
    assert verify_bundle(bundle)["ok"]
    if failure == "permission":
        assert exc_info.value.errno == errno.EACCES
        assert exc_info.value.filename == str(excel.resolve())


@pytest.mark.parametrize("entrypoint", ["standalone", "subcommand"])
def test_quick_export_cli_prints_bundle_recovery_after_publish_failure(
    demo_inputs: Path, tmp_path: Path, monkeypatch, capsys, entrypoint: str
) -> None:
    excel = tmp_path / f"failed-{entrypoint}.xlsx"

    def fail_publish(_source: Path, _target: Path, *, overwrite: bool) -> None:
        assert overwrite is True
        raise RuntimeError("simulated workbook verification failure")

    monkeypatch.setattr("diffractscout.quick_export._copy_excel_atomic", fail_publish)
    if entrypoint == "standalone":
        code = quick_export_main(
            [str(demo_inputs), "-o", str(excel), "--overwrite"]
        )
    else:
        code = cli_main(
            ["quick-export", str(demo_inputs), "-o", str(excel), "--overwrite"]
        )

    bundle = tmp_path / f"failed-{entrypoint}_bundle"
    error = capsys.readouterr().err
    assert code == 2
    assert "simulated workbook verification failure" in error
    assert str(bundle) in error
    assert "diffractscout verify" in error
    assert str(bundle / "results.xlsx") in error
    assert (bundle / "results.xlsx").is_file()


def test_quick_export_missing_bundle_workbook_error_gives_safe_recovery_guidance(
    tmp_path: Path, monkeypatch
) -> None:
    excel = tmp_path / "missing-source.xlsx"
    bundle = tmp_path / "missing-source_bundle"
    bundle.mkdir()
    result = PipelineResult(
        output_dir=bundle,
        discovery=None,
        downloads=[],
        analyses=[],
        manifest_path=bundle / "manifest.json",
    )
    monkeypatch.setattr(
        "diffractscout.quick_export.analyze_cifs",
        lambda *_args, **_kwargs: result,
    )

    with pytest.raises(RuntimeError, match="Expected results.xlsx") as exc_info:
        quick_export([tmp_path / "unused.cif"], excel)

    error = str(exc_info.value)
    assert str(bundle) in error
    assert str(bundle / "results.xlsx") in error
    assert "is missing" in error
    assert "recover the workbook" not in error
    assert not excel.exists()


def test_quick_export_keyword_overrides_apply_to_explicit_settings(
    demo_inputs: Path, tmp_path: Path
) -> None:
    result = quick_export(
        [demo_inputs],
        tmp_path / "overrides",
        settings=AnalysisSettings(step_deg=0.02),
        step_deg=0.05,
        include_excel=False,
    )
    assert result.analyses[0].metadata["step_deg"] == pytest.approx(0.05)


def test_quick_export_radiation_keywords_infer_physical_mode(
    demo_inputs: Path, tmp_path: Path
) -> None:
    energy_result = quick_export(
        [demo_inputs],
        tmp_path / "energy-inferred",
        energy_keV=20.0,
        include_excel=False,
    )
    energy_analysis = energy_result.analyses[0]
    energy_provenance = json.loads(
        (energy_result.output_dir / "provenance.json").read_text(encoding="utf-8")
    )
    assert energy_provenance["analysis_settings"]["input_mode"] == "energy"
    assert energy_analysis.energy_keV == pytest.approx(20.0)
    assert energy_analysis.wavelength_A == pytest.approx(12.398419843320026 / 20.0)
    assert energy_analysis.wavelength_source == "energy_keV"

    wavelength_result = quick_export(
        [demo_inputs],
        tmp_path / "wavelength-inferred",
        wavelength_A=1.2,
        include_excel=False,
    )
    wavelength_analysis = wavelength_result.analyses[0]
    wavelength_provenance = json.loads(
        (wavelength_result.output_dir / "provenance.json").read_text(encoding="utf-8")
    )
    assert wavelength_provenance["analysis_settings"]["input_mode"] == "wavelength"
    assert wavelength_analysis.wavelength_A == pytest.approx(1.2)
    assert wavelength_analysis.energy_keV == pytest.approx(12.398419843320026 / 1.2)
    assert wavelength_analysis.wavelength_source == "wavelength_A"


@pytest.mark.parametrize(
    ("case", "settings", "expected_wavelength", "expected_energy"),
    [
        (
            "energy-clears-stale-wavelength",
            AnalysisSettings(input_mode="energy", energy_keV=20.0, wavelength_A=1.2),
            None,
            pytest.approx(20.0),
        ),
        (
            "wavelength-clears-stale-energy",
            AnalysisSettings(input_mode="wavelength", wavelength_A=1.2, energy_keV=20.0),
            pytest.approx(1.2),
            None,
        ),
        (
            "builtin-source-clears-stale-radiation",
            AnalysisSettings(
                input_mode="source",
                source_preset="Cu Ka",
                wavelength_A=1.2,
                energy_keV=20.0,
            ),
            None,
            None,
        ),
        (
            "custom-source-keeps-wavelength",
            AnalysisSettings(
                input_mode="source",
                source_preset="Custom",
                wavelength_A=1.2,
                energy_keV=20.0,
            ),
            pytest.approx(1.2),
            None,
        ),
    ],
)
def test_quick_export_normalizes_direct_settings_before_validation(
    demo_inputs: Path,
    tmp_path: Path,
    case: str,
    settings: AnalysisSettings,
    expected_wavelength: object,
    expected_energy: object,
) -> None:
    """Inactive direct-settings radiation fields do not reach pipeline validation."""

    result = quick_export(
        [demo_inputs],
        tmp_path / case,
        settings=settings,
        include_excel=False,
    )

    persisted = json.loads(
        (result.output_dir / "provenance.json").read_text(encoding="utf-8")
    )["analysis_settings"]
    assert persisted["input_mode"] == settings.input_mode
    assert persisted["source_preset"] == settings.source_preset
    assert persisted["wavelength_A"] == expected_wavelength
    assert persisted["energy_keV"] == expected_energy


def test_quick_export_settings_radiation_override_is_applied(
    demo_inputs: Path, tmp_path: Path
) -> None:
    result = quick_export(
        [demo_inputs],
        tmp_path / "settings-energy-override",
        settings=AnalysisSettings(input_mode="energy", energy_keV=30.0),
        energy_keV=20.0,
        include_excel=False,
    )
    analysis = result.analyses[0]
    assert analysis.energy_keV == pytest.approx(20.0)
    assert analysis.wavelength_A == pytest.approx(12.398419843320026 / 20.0)


def test_quick_export_radiation_kw_overrides_default_settings_mode(
    demo_inputs: Path, tmp_path: Path
) -> None:
    result = quick_export(
        [demo_inputs],
        tmp_path / "default-settings-energy",
        settings=AnalysisSettings(step_deg=0.02),
        energy_keV=20.0,
        include_excel=False,
    )
    provenance = json.loads(
        (result.output_dir / "provenance.json").read_text(encoding="utf-8")
    )
    assert provenance["analysis_settings"]["input_mode"] == "energy"
    assert provenance["analysis_settings"]["wavelength_A"] is None
    assert provenance["analysis_settings"]["energy_keV"] == pytest.approx(20.0)


def test_quick_export_wavelength_kw_overrides_cross_baseline_mode(
    demo_inputs: Path, tmp_path: Path
) -> None:
    result = quick_export(
        [demo_inputs],
        tmp_path / "cross-baseline-wavelength",
        settings=AnalysisSettings(input_mode="energy", energy_keV=83.0),
        wavelength_A=1.2,
        include_excel=False,
    )
    provenance = json.loads(
        (result.output_dir / "provenance.json").read_text(encoding="utf-8")
    )
    assert provenance["analysis_settings"]["input_mode"] == "wavelength"
    assert provenance["analysis_settings"]["wavelength_A"] == pytest.approx(1.2)
    assert provenance["analysis_settings"]["energy_keV"] is None


def test_quick_export_stale_custom_source_does_not_override_energy_baseline(
    demo_inputs: Path, tmp_path: Path
) -> None:
    result = quick_export(
        [demo_inputs],
        tmp_path / "stale-custom-baseline",
        settings=AnalysisSettings(
            input_mode="energy",
            source_preset="Custom",
            energy_keV=20.0,
        ),
        wavelength_A=1.2,
        include_excel=False,
    )
    analysis = result.analyses[0]
    assert analysis.wavelength_source == "wavelength_A"
    assert analysis.wavelength_A == pytest.approx(1.2)
    assert json.loads(
        (result.output_dir / "provenance.json").read_text(encoding="utf-8")
    )["analysis_settings"]["input_mode"] == "wavelength"


def test_quick_export_operative_custom_baseline_keeps_source_mode(
    demo_inputs: Path, tmp_path: Path
) -> None:
    result = quick_export(
        [demo_inputs],
        tmp_path / "operative-custom-baseline",
        settings=AnalysisSettings(
            input_mode="source",
            source_preset="Custom",
            wavelength_A=1.0,
        ),
        wavelength_A=1.2,
        include_excel=False,
    )
    analysis = result.analyses[0]
    assert analysis.wavelength_source == "custom_source_wavelength"
    assert analysis.wavelength_A == pytest.approx(1.2)


def test_quick_export_explicit_custom_source_from_other_baseline(
    demo_inputs: Path, tmp_path: Path
) -> None:
    result = quick_export(
        [demo_inputs],
        tmp_path / "explicit-custom-source",
        settings=AnalysisSettings(input_mode="energy", energy_keV=20.0),
        source_preset="Custom",
        wavelength_A=1.2,
        include_excel=False,
    )
    analysis = result.analyses[0]
    assert analysis.wavelength_source == "custom_source_wavelength"
    assert analysis.wavelength_A == pytest.approx(1.2)


def test_quick_export_radiation_conflicts_fail_before_output(
    demo_inputs: Path, tmp_path: Path
) -> None:
    both_output = tmp_path / "both"
    with pytest.raises(ValueError, match="energy_keV.*wavelength_A"):
        quick_export(
            [demo_inputs],
            both_output,
            energy_keV=20.0,
            wavelength_A=1.2,
            include_excel=False,
        )
    assert not both_output.exists()

    cross_output = tmp_path / "explicit-mode-conflict"
    with pytest.raises(ValueError, match="input_mode.*wavelength_A"):
        quick_export(
            [demo_inputs],
            cross_output,
            settings=AnalysisSettings(input_mode="energy", energy_keV=20.0),
            wavelength_A=1.2,
            input_mode="energy",
            include_excel=False,
        )
    assert not cross_output.exists()


def test_quick_export_custom_to_builtin_source_clears_stale_fields(
    demo_inputs: Path, tmp_path: Path
) -> None:
    result = quick_export(
        [demo_inputs],
        tmp_path / "custom-to-cu",
        settings=AnalysisSettings(
            input_mode="source",
            source_preset="Custom",
            wavelength_A=1.2,
        ),
        source_preset="Cu Ka",
        include_excel=False,
    )
    provenance = json.loads(
        (result.output_dir / "provenance.json").read_text(encoding="utf-8")
    )
    merged = provenance["analysis_settings"]
    assert merged["input_mode"] == "source"
    assert merged["source_preset"] == "Cu Ka"
    assert merged["wavelength_A"] is None
    assert merged["energy_keV"] is None


def test_quick_export_builtin_source_override_keeps_explicit_wavelength(
    demo_inputs: Path, tmp_path: Path
) -> None:
    result = quick_export(
        [demo_inputs],
        tmp_path / "custom-to-cu-with-wavelength",
        settings=AnalysisSettings(
            input_mode="source",
            source_preset="Custom",
            wavelength_A=1.0,
        ),
        source_preset="Cu Ka",
        wavelength_A=1.2,
        include_excel=False,
    )
    analysis = result.analyses[0]
    provenance = json.loads(
        (result.output_dir / "provenance.json").read_text(encoding="utf-8")
    )
    assert provenance["analysis_settings"]["input_mode"] == "wavelength"
    assert provenance["analysis_settings"]["wavelength_A"] == pytest.approx(1.2)
    assert provenance["analysis_settings"]["energy_keV"] is None
    assert analysis.wavelength_source == "wavelength_A"
    assert analysis.wavelength_A == pytest.approx(1.2)


def test_quick_export_custom_source_wavelength_contract(
    demo_inputs: Path, tmp_path: Path
) -> None:
    result = quick_export(
        [demo_inputs],
        tmp_path / "custom-source",
        source_preset="Custom",
        wavelength_A=1.2,
        include_excel=False,
    )
    analysis = result.analyses[0]
    assert analysis.wavelength_source == "custom_source_wavelength"
    assert analysis.wavelength_A == pytest.approx(1.2)


def test_quick_export_cli_entry(demo_inputs: Path, tmp_path: Path) -> None:
    excel = tmp_path / "cli_out.xlsx"
    code = quick_export_main([str(demo_inputs), "-o", str(excel)])
    assert code == 0
    assert excel.is_file()
    assert (tmp_path / "cli_out_bundle" / "manifest.json").is_file()


def test_standalone_quick_export_safety_limits_are_propagated(
    demo_inputs: Path, tmp_path: Path
) -> None:
    output = tmp_path / "limited"
    code = quick_export_main(
        [
            str(demo_inputs),
            "-o",
            str(output),
            "--max-profile-points",
            "10000",
            "--max-reflection-estimate",
            "5678",
            "--no-elasticity",
            "--no-excel",
        ]
    )

    assert code == 0
    provenance = json.loads(
        (output / "provenance.json").read_text(encoding="utf-8")
    )
    settings = provenance["analysis_settings"]
    assert settings["max_profile_points"] == 10000
    assert settings["max_reflection_estimate"] == 5678


@pytest.mark.parametrize(
    ("radiation_option", "radiation_value", "expected_mode", "expected_wavelength", "expected_energy"),
    [
        ("--wavelength-A", "1.2", "wavelength", pytest.approx(1.2), None),
        ("--energy-keV", "20", "energy", None, pytest.approx(20.0)),
    ],
)
def test_standalone_quick_export_custom_radiation_modes(
    demo_inputs: Path,
    tmp_path: Path,
    radiation_option: str,
    radiation_value: str,
    expected_mode: str,
    expected_wavelength: object,
    expected_energy: object,
) -> None:
    output = tmp_path / f"custom-{expected_mode}"
    code = quick_export_main(
        [
            str(demo_inputs),
            "-o",
            str(output),
            "--source",
            "Custom",
            radiation_option,
            radiation_value,
            "--no-elasticity",
            "--no-excel",
        ]
    )

    assert code == 0
    provenance = json.loads(
        (output / "provenance.json").read_text(encoding="utf-8")
    )
    settings = provenance["analysis_settings"]
    assert settings["input_mode"] == expected_mode
    assert settings["wavelength_A"] == expected_wavelength
    assert settings["energy_keV"] == expected_energy


def test_standalone_quick_export_custom_source_requires_explicit_radiation(
    demo_inputs: Path, tmp_path: Path, capsys
) -> None:
    code = quick_export_main(
        [
            str(demo_inputs),
            "-o",
            str(tmp_path / "missing-custom"),
            "--source",
            "Custom",
            "--no-elasticity",
            "--no-excel",
        ]
    )

    assert code == 2
    assert "Custom source requires --wavelength-A or --energy-keV" in capsys.readouterr().err


def test_quick_export_cli_maps_oserror_to_error_exit_2(
    demo_inputs: Path, tmp_path: Path, monkeypatch, capsys
) -> None:
    import diffractscout.quick_export as quick_export_module

    def fail(*_args: object, **_kwargs: object) -> object:
        raise OSError("invalid Windows output path")

    monkeypatch.setattr(quick_export_module, "quick_export", fail)
    code = quick_export_main([str(demo_inputs), "-o", str(tmp_path / "out.xlsx")])
    captured = capsys.readouterr()
    assert code == 2
    assert captured.err.startswith("ERROR:")
    assert "Traceback" not in captured.err


def test_standalone_quick_export_radiation_options_are_mutually_exclusive() -> None:
    with pytest.raises(SystemExit) as exc_info:
        build_quick_export_parser().parse_args(
            [
                "sample.cif",
                "-o",
                "out",
                "--wavelength-A",
                "1.2",
                "--energy-keV",
                "20",
            ]
        )
    assert exc_info.value.code == 2


def test_standalone_quick_export_help_is_legacy_windows_console_safe() -> None:
    help_text = build_quick_export_parser().format_help()
    assert "K-alpha" in help_text
    assert "--max-profile-points" in help_text
    assert "--max-reflection-estimate" in help_text
    help_text.encode("cp936")


def test_standalone_parser_explicit_tracking_is_per_parse() -> None:
    parser = build_quick_export_parser()
    explicit = parser.parse_args(["sample.cif", "-o", "first", "--no-excel"])
    defaults = parser.parse_args(["sample.cif", "-o", "second"])

    assert explicit._diffractscout_explicit == {"no_excel"}
    assert not getattr(defaults, "_diffractscout_explicit", set())


def test_cli_and_standalone_quick_export_apply_same_preset_overrides(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    preset = tmp_path / "quick-preset.json"
    assert cli_main(
        [
            "preset",
            "save",
            "-o",
            str(preset),
            "--energy-keV",
            "31",
            "--two-theta-max",
            "70",
            "--no-patterns",
            "--no-excel",
            "--no-recursive",
        ]
    ) == 0
    capsys.readouterr()

    captured: list[dict[str, object]] = []

    def fake_quick_export(inputs, output, **kwargs):
        captured.append({"inputs": inputs, "output": output, **kwargs})
        output_dir = Path(output)
        return PipelineResult(
            output_dir=output_dir,
            discovery=None,
            downloads=[],
            analyses=[],
            manifest_path=output_dir / "manifest.json",
        )

    monkeypatch.setattr(quick_export_module, "quick_export", fake_quick_export)
    cli_args = [
        "sample.cif",
        "-o",
        str(tmp_path / "cli-bundle"),
        "--preset",
        str(preset),
        "--excel",
        "--patterns",
        "--recursive",
        "--two-theta-max",
        "75",
    ]
    assert cli_main(["quick-export", *cli_args]) == 2
    assert quick_export_main(cli_args) == 2
    capsys.readouterr()

    assert len(captured) == 2
    for call in captured:
        settings = call["settings"]
        assert settings.input_mode == "energy"
        assert settings.energy_keV == pytest.approx(31)
        assert settings.two_theta_max_deg == pytest.approx(75)
        assert settings.include_patterns is True
        assert call["include_excel"] is True
        assert call["recursive"] is True


def test_standalone_quick_export_invalid_preset_fails_before_output(
    demo_inputs: Path, tmp_path: Path, capsys
) -> None:
    preset = tmp_path / "invalid-preset.json"
    preset.write_text("{}", encoding="utf-8")
    output = tmp_path / "should-not-exist"

    assert quick_export_main(
        [str(demo_inputs), "-o", str(output), "--preset", str(preset)]
    ) == 2
    assert not output.exists()
    assert "Invalid analysis preset" in capsys.readouterr().err


def test_elastic_override_replaces_sidecar(demo_inputs: Path, tmp_path: Path) -> None:
    """Override keyed by stem must be used instead of the demo sidecar."""

    override = parse_cubic_cij(250.0, 100.0, 50.0, source="override_test")
    output = tmp_path / "override_bundle"
    result = analyze_cifs(
        [demo_inputs],
        output,
        include_excel=False,
        elastic_overrides={"synthetic_fcc_al": override},
    )
    tensor = result.analyses[0].elastic_tensor
    assert tensor is not None
    assert tensor.stiffness_GPa[0, 0] == pytest.approx(250.0)
    assert tensor.source_provider == "user_input"


def test_merge_settings_overrides_source_preset_overrides_energy_mode() -> None:
    from diffractscout.diffraction import resolve_wavelength

    baseline = AnalysisSettings(input_mode="energy", energy_keV=20.0)
    merged = quick_export_module._merge_settings_overrides(
        baseline, {"source_preset": "Co Ka"}
    )
    assert merged.input_mode == "source"
    assert merged.source_preset == "Co Ka"
    assert merged.energy_keV is None
    assert merged.wavelength_A is None
    assert resolve_wavelength(merged)[0] == pytest.approx(1.78897, abs=1e-4)


def test_copy_excel_atomic_einval_fallback_creates_missing_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno

    source = tmp_path / "source.xlsx"
    source.write_bytes(b"excel-payload")
    target = tmp_path / "nested" / "subdir" / "out.xlsx"

    def raise_einval(_src: Path, _dst: Path) -> None:
        raise OSError(errno.EINVAL, "hardlink unsupported")

    monkeypatch.setattr(quick_export_module.os, "link", raise_einval)
    _copy_excel_atomic(source, target, overwrite=False)
    assert target.read_bytes() == b"excel-payload"


def test_copy_excel_atomic_fallback_detects_target_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno

    source = tmp_path / "source.xlsx"
    source.write_bytes(b"excel-payload")
    target = tmp_path / "out.xlsx"

    def raise_einval(_src: Path, _dst: Path) -> None:
        raise OSError(errno.EINVAL, "hardlink unsupported")

    identities = iter([(100, 1), (200, 2), (200, 2)])
    monkeypatch.setattr(quick_export_module.os, "link", raise_einval)
    monkeypatch.setattr(
        "diffractscout.storage.safety.file_identity",
        lambda _stat: next(identities),
    )
    with pytest.raises(FileExistsError, match="changed during fallback publication"):
        _copy_excel_atomic(source, target, overwrite=False)
    assert target.exists()


@pytest.mark.parametrize("empty_output", ["", "   "])
def test_quick_export_rejects_empty_or_whitespace_output_path(
    demo_inputs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, empty_output: str
) -> None:
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    with pytest.raises(ValueError, match="must not be empty"):
        quick_export([demo_inputs], empty_output)
    assert list(cwd.iterdir()) == []

    code = quick_export_main([str(demo_inputs), "-o", empty_output])
    assert code == 2
    assert "must not be empty" in capsys.readouterr().err
    assert list(cwd.iterdir()) == []


@pytest.mark.parametrize(
    "invalid_output",
    [
        ".xlsx",
        "   .xlsx",
        ".XLSX",
        "dir/.xlsx",
        "dir/   .xlsx",
        "dir/   ",
        Path(".xlsx"),
        Path("   .xlsx"),
    ],
)
def test_quick_export_rejects_empty_xlsx_stem_and_whitespace_filename(
    demo_inputs: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
    invalid_output: str | Path,
) -> None:
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    with pytest.raises(ValueError):
        quick_export([demo_inputs], invalid_output)
    assert list(cwd.iterdir()) == []

    if isinstance(invalid_output, str):
        assert quick_export_main([str(demo_inputs), "-o", invalid_output]) == 2
        assert "ERROR:" in capsys.readouterr().err
        assert cli_main(["quick-export", str(demo_inputs), "-o", invalid_output]) == 2
        assert "ERROR:" in capsys.readouterr().err
        assert list(cwd.iterdir()) == []


def test_quick_export_accepts_nested_xlsx_and_directory_targets(
    demo_inputs: Path, tmp_path: Path
) -> None:
    nested_xlsx = tmp_path / "nested" / "valid.xlsx"
    nested_result = quick_export([demo_inputs], nested_xlsx)
    assert nested_xlsx.is_file()
    assert nested_result.output_dir == (tmp_path / "nested" / "valid_bundle").resolve()
    assert verify_bundle(nested_result.output_dir)["ok"]

    dir_target = tmp_path / "out_dir"
    dir_result = quick_export([demo_inputs], dir_target)
    assert dir_result.output_dir == dir_target.resolve()
    assert (dir_target / "results.xlsx").is_file()
    assert verify_bundle(dir_target)["ok"]
