from pathlib import Path

import hashlib
import json

import pytest

import diffractscout.gui as gui_module
from diffractscout.gui import (
    analysis_settings_from_form,
    canonical_input_identity,
    cif_file_dialog_types,
    create_app,
    discovery_settings_from_form,
)
from diffractscout.gui_i18n import REQUIRED_KEYS, STRINGS, assert_language_parity, t
from diffractscout.models import AnalysisSettings, DiagnosticRecord, PipelineResult
from diffractscout.diffraction import ENERGY_WAVELENGTH_KEV_A, resolve_wavelength
from diffractscout.validation import verify_bundle


def test_analysis_form_builds_energy_settings() -> None:
    settings = analysis_settings_from_form(
        {
            "input_mode": "energy",
            "source_preset": "Cu Ka",
            "radiation_value": "83",
            "two_theta_min": "3",
            "two_theta_max": "100",
            "step": "0.02",
            "fwhm": "0.1",
            "eta": "0.4",
            "include_elasticity": False,
            "max_profile_points": "200000",
            "max_reflection_estimate": "300000",
        }
    )
    assert settings.energy_keV == 83
    assert settings.wavelength_A is None
    assert not settings.include_elasticity


def test_analysis_form_includes_d_min_and_profile_model() -> None:
    settings = analysis_settings_from_form(
        {
            "input_mode": "source",
            "source_preset": "Cu Ka",
            "radiation_value": "",
            "two_theta_min": "5",
            "two_theta_max": "120",
            "step": "0.02",
            "fwhm": "0.15",
            "eta": "0.5",
            "max_profile_points": "1000000",
            "max_reflection_estimate": "2000000",
            "d_min_A": "0.8",
            "d_max_A": "4.0",
            "profile_model": "gaussian",
            "pattern_axis": "q",
            "include_figures": True,
            "export_lab_views": False,
            "include_patterns": False,
        }
    )
    assert settings.d_min_A == pytest.approx(0.8)
    assert settings.d_max_A == pytest.approx(4.0)
    assert settings.profile_model == "gaussian"
    assert settings.pattern_axis == "q"
    assert settings.include_figures is True
    assert settings.export_lab_views is False
    assert settings.include_patterns is False


def test_analysis_form_ignores_stale_non_numeric_source_radiation() -> None:
    """A built-in source does not consume the disabled custom-value field."""

    settings = analysis_settings_from_form(
        {
            "input_mode": "source",
            "source_preset": "Cu Ka",
            "radiation_value": "not-a-number",
            "two_theta_min": "5",
            "two_theta_max": "120",
            "step": "0.02",
            "fwhm": "0.15",
            "eta": "0.5",
            "max_profile_points": "1000000",
            "max_reflection_estimate": "2000000",
        }
    )

    assert settings.input_mode == "source"
    assert settings.source_preset == "Cu Ka"
    assert settings.wavelength_A is None
    assert settings.energy_keV is None


def test_gui_radiation_transitions_keep_units_and_resolved_physics() -> None:
    app = _create_test_app()
    try:
        app.input_mode.set("energy")
        app.update_idletasks()
        energy_value = float(app.radiation_value.get())
        energy_settings = app._form_analysis_settings()
        wavelength, energy, _source = resolve_wavelength(energy_settings)
        assert energy_settings.input_mode == "energy"
        assert energy == pytest.approx(ENERGY_WAVELENGTH_KEV_A / 1.5406)
        assert wavelength == pytest.approx(1.5406)
        assert "keV" in app._radiation_value_labels[0].cget("text")
        assert energy_value == pytest.approx(ENERGY_WAVELENGTH_KEV_A / 1.5406)

        app.radiation_value.set("20")
        app.input_mode.set("wavelength")
        app.update_idletasks()
        assert float(app.radiation_value.get()) == pytest.approx(ENERGY_WAVELENGTH_KEV_A / 20.0)
        assert "Å" in app._radiation_value_labels[0].cget("text")

        app.energy_shortcut.set("83 keV")
        app.update_idletasks()
        assert app.input_mode.get() == "energy"
        assert app.radiation_value.get() == "83"
        assert "keV" in app._radiation_value_labels[0].cget("text")

        app.energy_shortcut.set("Custom")
        app.update_idletasks()
        assert app.input_mode.get() == "source"
        assert app.source_preset.get() == "Custom"
        assert app.radiation_value.get() == ""
        assert "Å" in app._radiation_value_labels[0].cget("text")
        with pytest.raises(ValueError, match="finite positive wavelength_A"):
            app._form_analysis_settings()
    finally:
        app.destroy()


def test_gui_output_dependencies_preserve_lab_and_cij_state() -> None:
    app = _create_test_app()
    try:
        app.export_lab_views.set(True)
        app.include_excel.set(False)
        app.update_idletasks()
        assert not app.export_lab_views.get()
        assert str(app.chk_lab_views.cget("state")) == "disabled"
        assert str(app.chk_lab_views_mp.cget("state")) == "disabled"
        assert app._form_analysis_settings().export_lab_views is False

        app.include_excel.set(True)
        app.update_idletasks()
        assert app.export_lab_views.get()
        assert str(app.chk_lab_views.cget("state")) == "normal"
        assert str(app.chk_lab_views_mp.cget("state")) == "normal"

        marker = object()
        app.elastic_overrides["sample"] = marker
        app.include_elasticity.set(False)
        app.update_idletasks()
        assert all(str(widget.cget("state")) == "disabled" for widget in app._cij_widgets)
        assert app.elastic_overrides["sample"] is marker
        app.include_elasticity.set(True)
        app.update_idletasks()
        assert all(str(widget.cget("state")) == "normal" for widget in app._cij_widgets)
        assert app.elastic_overrides["sample"] is marker
    finally:
        app.destroy()


def test_gui_open_result_survives_failed_retry_only_when_bundle_exists(tmp_path) -> None:
    class Widget:
        def __init__(self):
            self.states = []

        def configure(self, **kwargs):
            self.states.append(kwargs)

    class Progress:
        def stop(self):
            return None

    good = tmp_path / "good"
    good.mkdir()
    payload = good / "payload.txt"
    payload.write_text("valid committed bundle target\n", encoding="utf-8")
    (good / "manifest.json").write_text(
        json.dumps(
            {
                "schema": "diffractscout_bundle_manifest_v1",
                "files": [
                    {
                        "path": "payload.txt",
                        "size_bytes": payload.stat().st_size,
                        "sha256": hashlib.sha256(payload.read_bytes()).hexdigest(),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert verify_bundle(good)["ok"]
    controller = type("Controller", (), {})()
    controller.last_output = good
    controller.running = True
    controller.preview_button = Widget()
    controller.save_excel_button = Widget()
    controller.open_folder_button = Widget()
    controller.progress = Progress()
    controller._run_buttons = []
    controller._preset_buttons = []
    controller._finish_task = gui_module.DiffractScoutApp._finish_task.__get__(controller)
    gui_module.DiffractScoutApp._update_open_button_state(controller)
    assert controller.open_folder_button.states[-1]["state"] == "disabled"
    assert controller.preview_button.states[-1]["state"] == "disabled"
    assert controller.save_excel_button.states[-1]["state"] == "disabled"

    controller.running = False
    gui_module.DiffractScoutApp._finish_task(controller)
    assert controller.open_folder_button.states[-1]["state"] == "normal"
    assert controller.preview_button.states[-1]["state"] == "disabled"
    assert controller.save_excel_button.states[-1]["state"] == "disabled"

    workbook = good / "results.xlsx"
    workbook.write_bytes(b"workbook")
    gui_module.DiffractScoutApp._update_open_button_state(controller)
    assert controller.preview_button.states[-1]["state"] == "normal"
    assert controller.save_excel_button.states[-1]["state"] == "normal"

    (good / "manifest.json").unlink()
    workbook.unlink()
    payload.unlink()
    good.rmdir()
    gui_module.DiffractScoutApp._update_open_button_state(controller)
    assert controller.open_folder_button.states[-1]["state"] == "disabled"
    assert controller.preview_button.states[-1]["state"] == "disabled"
    assert controller.save_excel_button.states[-1]["state"] == "disabled"


def test_analysis_form_rejects_unknown_profile_model() -> None:
    with pytest.raises(ValueError, match="Profile model"):
        analysis_settings_from_form(
            {
                "input_mode": "source",
                "source_preset": "Cu Ka",
                "two_theta_min": "5",
                "two_theta_max": "120",
                "step": "0.02",
                "fwhm": "0.15",
                "eta": "0.5",
                "max_profile_points": "1000000",
                "max_reflection_estimate": "2000000",
                "profile_model": "not_a_model",
            }
        )


def _is_expected_gui_unavailable(exc: BaseException) -> bool:
    if isinstance(exc, RuntimeError):
        return str(exc) == "Tkinter is unavailable in this Python installation."
    tcl_error = getattr(gui_module.tk, "TclError", None)
    if tcl_error is None or not isinstance(exc, tcl_error):
        return False
    message = str(exc).lower()
    return any(
        marker in message
        for marker in (
            "no display name and no $display environment variable",
            "couldn't connect to display",
            "can't open display",
            "unable to connect to display",
        )
    )


_TCL_STARTUP_MARKERS = (
    "can't find a usable tk.tcl",
    "couldn't read file",
    "tcl_findlibrary",
    "no display name and no $display environment variable",
    "couldn't connect to display",
    "can't open display",
    "unable to connect to display",
)


def _is_tcl_startup_failure(exc: BaseException) -> bool:
    message = str(exc).lower()
    return any(marker in message for marker in _TCL_STARTUP_MARKERS)


def _create_test_app():
    last_exc: BaseException | None = None
    for _attempt in range(2):
        try:
            return create_app()
        except RuntimeError as exc:
            if _is_expected_gui_unavailable(exc):
                pytest.skip("Tkinter unavailable")
            raise
        except Exception as exc:
            if _is_expected_gui_unavailable(exc) or _is_tcl_startup_failure(exc):
                last_exc = exc
                continue
            raise
    assert last_exc is not None
    pytest.skip(f"Tk/Tcl startup unavailable: {last_exc}")


def test_embedded_desktop_reads_visible_inputs_from_its_own_tk_root(tmp_path) -> None:
    from diffractscout.gui_cifs import InitialCifDialog

    first = _create_test_app()
    try:
        app = _create_test_app()
        try:
            app.input_mode.set("wavelength")
            app.update_idletasks()
            radiation = app._radiation_value_widgets[0]
            radiation.delete(0, "end")
            radiation.insert(0, "0.123984198433")
            assert app._form_analysis_settings().wavelength_A == 0.123984198433

            workspace = tmp_path / "jobs"
            app.tasks_view.workspace_entry.delete(0, "end")
            app.tasks_view.workspace_entry.insert(0, str(workspace))
            assert app.tasks_view.workspace_path() == workspace

            dialog = InitialCifDialog(app, language="en")
            dialog.output_entry.delete(0, "end")
            dialog.output_entry.insert(0, str(tmp_path / "selected-output"))
            dialog.composition_entry.delete(0, "end")
            dialog.composition_entry.insert(0, "Ti-Nb")
            request = dialog._form_values()
            assert request["composition"] == "Ti-Nb"
            assert request["output_dir"] == str(tmp_path / "selected-output")
        finally:
            app.destroy()
    finally:
        first.destroy()


def test_file_buttons_work_when_native_drop_extension_cannot_load(monkeypatch, tmp_path) -> None:
    class UnavailableDnD:
        @staticmethod
        def require(root):
            assert root.winfo_exists()
            raise RuntimeError("Unable to load tkdnd library.")

    monkeypatch.setattr(gui_module, "TkinterDnD", UnavailableDnD)
    app = _create_test_app()
    try:
        assert app._drop_type is None
        cif = tmp_path / "example.cif"
        cif.write_text("data_example\n", encoding="utf-8")
        monkeypatch.setattr(gui_module.filedialog, "askopenfilenames", lambda **kw: (str(cif),))
        app._add_cif_files()
        assert app.local_inputs == [cif]
    finally:
        app.destroy()


def test_gui_main_converts_constructor_failure_to_actionable_exit(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    def fail() -> object:
        if gui_module.tk is not None:
            raise gui_module.tk.TclError(
                "no display name and no $DISPLAY environment variable"
            )
        raise RuntimeError("Tkinter is unavailable in this Python installation.")

    monkeypatch.setattr(gui_module, "create_app", fail)
    assert gui_module.main() == 2
    error = capsys.readouterr().err
    assert error.startswith("ERROR: Could not start the DiffractScout GUI:")
    assert "Tk support" in error
    assert "graphical display" in error
    assert "Traceback" not in error


@pytest.mark.parametrize(
    "message",
    (
        "can't find a usable tk.tcl in the following directories",
        'can\'t read "clamTheme.tcl": no such file or directory',
        'couldn\'t read "scrlbar.tcl": no such file or directory',
        'can\'t find "ttk/fonts.tcl"',
        'couldn\'t read "ttk/vistaTheme.tcl": no such file or directory',
    ),
)
def test_gui_main_converts_known_tcl_resource_failure_to_actionable_exit(
    monkeypatch: pytest.MonkeyPatch,
    capsys,
    message: str,
) -> None:
    if gui_module.tk is None:
        pytest.skip("Tkinter unavailable")

    def fail() -> object:
        raise gui_module.tk.TclError(message)

    monkeypatch.setattr(gui_module, "create_app", fail)
    assert gui_module.main() == 2
    error = capsys.readouterr().err
    assert "Tcl/Tk" in error
    assert ".tcl resource files" in error
    assert "Traceback" not in error


def test_gui_main_does_not_swallow_mainloop_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class BrokenApp:
        def mainloop(self) -> None:
            raise RuntimeError("worker failure")

    monkeypatch.setattr(gui_module, "create_app", lambda: BrokenApp())
    with pytest.raises(RuntimeError, match="worker failure"):
        gui_module.main()


def test_gui_main_reraises_unexpected_tcl_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if gui_module.tk is None:
        pytest.skip("Tkinter unavailable")

    def fail() -> object:
        raise gui_module.tk.TclError("widget setup failed")

    monkeypatch.setattr(gui_module, "create_app", fail)
    with pytest.raises(gui_module.tk.TclError, match="widget setup failed"):
        gui_module.main()


def test_gui_setup_does_not_skip_unexpected_tcl_or_resource_errors() -> None:
    if gui_module.tk is None:
        pytest.skip("Tkinter unavailable")
    for message in ("widget setup failed", "can't find a usable tk.tcl", "ttk/cursors.tcl"):
        error = gui_module.tk.TclError(message)
        assert not _is_expected_gui_unavailable(error)


def test_gui_main_reraises_unexpected_constructor_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail() -> object:
        raise RuntimeError("unexpected GUI construction failure")

    monkeypatch.setattr(gui_module, "create_app", fail)
    with pytest.raises(RuntimeError, match="unexpected GUI construction failure"):
        gui_module.main()


def test_discovery_form_rejects_zero_limit() -> None:
    with pytest.raises(ValueError, match="max_total"):
        discovery_settings_from_form(
            {"mode": "possible_phases", "max_total": "0"}
        )


def test_discovery_form_parses_string_booleans_for_deprecated_flag() -> None:
    """Form helpers must not treat a non-empty 'false' string as True."""

    excluded = discovery_settings_from_form(
        {"mode": "possible_phases", "include_deprecated": "false"}
    )
    assert excluded.exclude_deprecated is True

    included = discovery_settings_from_form(
        {"mode": "possible_phases", "include_deprecated": "true"}
    )
    assert included.exclude_deprecated is False

    included_off = discovery_settings_from_form(
        {"mode": "possible_phases", "include_deprecated": "0"}
    )
    assert included_off.exclude_deprecated is True

    included_on = discovery_settings_from_form(
        {"mode": "possible_phases", "include_deprecated": True}
    )
    assert included_on.exclude_deprecated is False


def test_cif_file_dialog_accepts_mixed_case_suffixes() -> None:
    zh_types, all_types = cif_file_dialog_types("zh")
    en_types, _all_en = cif_file_dialog_types("en")
    assert zh_types[1] == "*.cif *.CIF"
    assert en_types[1] == "*.cif *.CIF"
    assert all_types[1] == "*.*"
    assert zh_types[0] == t("zh", "filetype_cif")
    assert en_types[0] == t("en", "filetype_cif")


def test_local_input_add_rejects_bad_paths_without_scanning_folders(tmp_path, monkeypatch) -> None:
    valid = tmp_path / "valid.cif"
    valid.write_text("data_valid\n", encoding="utf-8")
    folder = tmp_path / "empty-folder"
    folder.mkdir()
    non_cif = tmp_path / "notes.txt"
    non_cif.write_text("not a CIF\n", encoding="utf-8")
    missing = tmp_path / "missing.cif"

    class InputList:
        def __init__(self):
            self.items = []

        def delete(self, *_args):
            self.items.clear()

        def insert(self, _index, item):
            self.items.append(item)

    class Variable:
        def __init__(self):
            self.value = ""

        def set(self, value):
            self.value = value

    controller = type("Controller", (), {})()
    controller.local_inputs = []
    controller.input_list = InputList()
    controller.input_count_text = Variable()
    controller.lang = "en"
    controller._t = lambda key, **fmt: t(controller.lang, key, **fmt)
    controller._refresh_inputs = gui_module.DiffractScoutApp._refresh_inputs.__get__(controller)
    controller._format_input_problems = (
        gui_module.DiffractScoutApp._format_input_problems.__get__(controller)
    )
    warnings = []
    errors = []
    monkeypatch.setattr(gui_module.messagebox, "showwarning", lambda *args: warnings.append(args))
    monkeypatch.setattr(gui_module.messagebox, "showerror", lambda *args: errors.append(args))

    def unexpected_walk(_path, *_args, **_kwargs):
        raise AssertionError("the Tk thread must not walk folder contents")

    monkeypatch.setattr(Path, "iterdir", unexpected_walk)
    monkeypatch.setattr(Path, "rglob", unexpected_walk)
    gui_module.DiffractScoutApp._add_input_paths(
        controller, [valid, folder, non_cif, missing]
    )

    assert controller.local_inputs == [valid.resolve(), folder.resolve()]
    assert len(warnings) == 1
    assert "not a CIF file" in warnings[0][1]
    assert str(missing) in warnings[0][1]
    assert errors == []
    assert len(controller.input_list.items) == 2


def test_local_run_blocks_stale_input_and_does_not_walk_folder_on_tk_thread(
    tmp_path, monkeypatch
) -> None:
    valid = tmp_path / "valid.cif"
    valid.write_text("data_valid\n", encoding="utf-8")
    folder = tmp_path / "empty-folder"
    folder.mkdir()
    missing = tmp_path / "missing.cif"

    class Variable:
        def __init__(self, value):
            self.value = value

        def get(self):
            return self.value

        def set(self, value):
            self.value = value

    controller = type("Controller", (), {})()
    controller.running = False
    controller.local_inputs = [valid, missing]
    controller.local_output = Variable(str(tmp_path / "bundle"))
    controller.elastic_overrides = {}
    controller.local_recursive = Variable(True)
    controller.include_excel = Variable(False)
    controller.overwrite = Variable(False)
    controller.lang = "en"
    controller._t = lambda key, **fmt: t(controller.lang, key, **fmt)
    controller._form_analysis_settings = lambda: AnalysisSettings()
    scheduled = []
    errors = []
    warnings = []
    controller._submit_workflow = lambda request: scheduled.append(request)
    controller._format_input_problems = (
        gui_module.DiffractScoutApp._format_input_problems.__get__(controller)
    )
    monkeypatch.setattr(gui_module.messagebox, "showerror", lambda *args: errors.append(args))
    monkeypatch.setattr(gui_module.messagebox, "showwarning", lambda *args: warnings.append(args))
    gui_module.DiffractScoutApp._run_local(controller)
    assert scheduled == []
    assert errors and "does not exist" in errors[0][1]

    controller.local_inputs = [valid, folder]

    def unexpected_walk(_path, *_args, **_kwargs):
        raise AssertionError("the Tk thread must not walk folder contents")

    monkeypatch.setattr(Path, "iterdir", unexpected_walk)
    monkeypatch.setattr(Path, "rglob", unexpected_walk)
    gui_module.DiffractScoutApp._run_local(controller)
    assert len(scheduled) == 1
    assert warnings == []


def test_status_text_rerenders_in_the_selected_language() -> None:
    """Language switches must retranslate busy/completed/failed status, not only Ready."""

    if not hasattr(gui_module.DiffractScoutApp, "_refresh_status_text"):
        pytest.skip("Tkinter unavailable")

    class Variable:
        def __init__(self, value: str = "") -> None:
            self.value = value

        def get(self) -> str:
            return self.value

        def set(self, value: str) -> None:
            self.value = value

    controller = type("Controller", (), {})()
    controller.lang = "zh"
    controller._t = lambda key, **fmt: t(controller.lang, key, **fmt)
    controller.status_text = Variable()
    controller._status_state = ("status_ready", {})
    controller._set_status = gui_module.DiffractScoutApp._set_status.__get__(controller)
    controller._refresh_status_text = gui_module.DiffractScoutApp._refresh_status_text.__get__(
        controller
    )

    controller._set_status(
        "status_summary",
        completion_key="status_completed",
        phases=2,
        diagnostics=1,
    )
    zh_status = controller.status_text.get()
    assert "已完成" in zh_status
    assert "2" in zh_status
    assert "1" in zh_status

    controller.lang = "en"
    controller._refresh_status_text()
    en_status = controller.status_text.get()
    assert "Completed" in en_status
    assert "2 phase" in en_status
    assert "已完成" not in en_status

    controller._set_status("status_failed")
    controller.lang = "zh"
    controller._refresh_status_text()
    assert controller.status_text.get() == t("zh", "status_failed")


def test_completion_reports_phase_peak_warning_and_error_counts_without_modal(
    tmp_path, monkeypatch
) -> None:
    class Widget:
        def configure(self, **_kwargs):
            return None

    class Progress:
        def stop(self):
            return None

    result = PipelineResult(
        output_dir=tmp_path / "bundle",
        discovery=None,
        downloads=[],
        analyses=[
            type("Analysis", (), {"reflections": [1, 2]})(),
            type("Analysis", (), {"reflections": [1]})(),
        ],
        manifest_path=tmp_path / "bundle" / "manifest.json",
        diagnostics=[
            DiagnosticRecord("analysis", "phase-a", "warning", "warning text"),
            DiagnosticRecord("analysis", "phase-b", "error", "error text"),
        ],
    )
    controller = type("Controller", (), {})()
    controller.running = True
    controller.events = gui_module.queue.Queue()
    controller.events.put(("done", result))
    controller.progress = Progress()
    controller._run_buttons = []
    controller._preset_buttons = []
    controller._finish_task = gui_module.DiffractScoutApp._finish_task.__get__(controller)
    controller._poll = gui_module.DiffractScoutApp._poll.__get__(controller)
    controller.preview_button = Widget()
    controller.save_excel_button = Widget()
    controller.open_folder_button = Widget()
    controller.lang = "en"
    controller._t = lambda key, **fmt: t(controller.lang, key, **fmt)
    controller._set_status = lambda *_args, **_kwargs: None
    messages = []
    controller._log = lambda message, *_args: messages.append(message)
    controller.after = lambda *_args: "poll-id"
    dialogs = []
    monkeypatch.setattr(
        gui_module.messagebox,
        "showwarning",
        lambda title, message: dialogs.append((title, message)),
    )

    gui_module.DiffractScoutApp._poll(controller)

    assert dialogs == []
    assert "Phases: 2" in messages[-1]
    assert "indexed peaks: 3" in messages[-1]
    assert "warnings: 1" in messages[-1]
    assert "errors: 1" in messages[-1]


def test_create_app_language_switch_rerenders_completion_status() -> None:
    app = _create_test_app()
    try:
        app._set_status(
            "status_summary",
            completion_key="status_completed",
            phases=1,
            diagnostics=0,
        )
        app.update_idletasks()
        assert "已完成" in app.status_text.get()
        app._set_language("en")
        app.update_idletasks()
        assert "Completed" in app.status_text.get()
        assert "1 phase" in app.status_text.get()
        assert "已完成" not in app.status_text.get()
        app._set_language("zh")
        app.update_idletasks()
        assert "已完成" in app.status_text.get()
        assert "Completed" not in app.status_text.get()
    finally:
        app.destroy()


@pytest.mark.parametrize(
    ("energy", "shortcut"),
    [(30.0, "30 keV"), (83.0, "83 keV")],
)
def test_analysis_preset_roundtrip_preserves_shortcuts_and_lab_preference(
    tmp_path, monkeypatch, energy, shortcut
) -> None:
    app = _create_test_app()
    try:
        preset = tmp_path / "analysis.json"
        app.input_mode.set("energy")
        app.radiation_value.set(str(int(energy)))
        app.energy_shortcut.set(shortcut)
        app.two_theta_min.set("7")
        app.local_recursive.set(False)
        app.include_excel.set(False)
        app.update_idletasks()
        assert app._lab_views_preference is True

        monkeypatch.setattr(
            gui_module.filedialog,
            "asksaveasfilename",
            lambda **_kwargs: str(preset),
        )
        app._save_analysis_preset()
        serialized = json.loads(preset.read_text(encoding="utf-8"))
        assert "api_key" not in serialized["values"]
        assert "mp_key" not in serialized["values"]
        assert "local_output" not in serialized["values"]
        assert serialized["values"]["export_lab_views"] is True

        app.input_mode.set("source")
        app.radiation_value.set("1.5406")
        app.two_theta_min.set("5")
        app.local_recursive.set(True)
        monkeypatch.setattr(
            gui_module.filedialog,
            "askopenfilename",
            lambda **_kwargs: str(preset),
        )
        app._load_analysis_preset()
        app.update_idletasks()

        assert app.input_mode.get() == "energy"
        assert float(app.radiation_value.get()) == energy
        assert app.energy_shortcut.get() == shortcut
        assert app.two_theta_min.get() == "7.0"
        assert app.local_recursive.get() is False
        assert app.include_excel.get() is False
        assert app.export_lab_views.get() is False
        assert app._lab_views_preference is True
        app.include_excel.set(True)
        app.update_idletasks()
        assert app.export_lab_views.get() is True
    finally:
        app.destroy()


def test_invalid_preset_is_rejected_before_changing_form(tmp_path, monkeypatch) -> None:
    app = _create_test_app()
    try:
        app.input_mode.set("energy")
        app.radiation_value.set("40")
        before = (app.input_mode.get(), app.radiation_value.get(), app.two_theta_min.get())
        errors = []
        monkeypatch.setattr(
            gui_module.filedialog,
            "askopenfilename",
            lambda **_kwargs: str(tmp_path / "invalid.json"),
        )
        monkeypatch.setattr(
            gui_module.messagebox, "showerror", lambda *args: errors.append(args)
        )
        app._load_analysis_preset()
        after = (app.input_mode.get(), app.radiation_value.get(), app.two_theta_min.get())
        assert after == before
        assert errors
    finally:
        app.destroy()


def test_analysis_form_rejects_non_numeric_value() -> None:
    with pytest.raises(ValueError, match="Profile step"):
        analysis_settings_from_form(
            {
                "input_mode": "source",
                "source_preset": "Cu Ka",
                "radiation_value": "",
                "two_theta_min": "5",
                "two_theta_max": "120",
                "step": "many",
                "fwhm": "0.15",
                "eta": "0.5",
                "max_profile_points": "1000000",
                "max_reflection_estimate": "2000000",
            }
        )


def test_canonical_input_identity_distinguishes_same_named_files(tmp_path) -> None:
    first = tmp_path / "first" / "sample.cif"
    second = tmp_path / "second" / "sample.cif"
    first.parent.mkdir()
    second.parent.mkdir()
    first.write_text("data_first\n", encoding="utf-8")
    second.write_text("data_second\n", encoding="utf-8")

    first_key = canonical_input_identity(first)
    second_key = canonical_input_identity(second)
    assert first_key == str(first.resolve())
    assert second_key == str(second.resolve())
    assert first_key != second_key


def test_clear_cij_does_not_wipe_overrides_for_selected_folder(tmp_path, monkeypatch) -> None:
    folder = tmp_path / "cifs"
    folder.mkdir()
    other_identity = str((tmp_path / "other.cif").resolve())

    class InputList:
        selection = (0,)

        def curselection(self):
            return self.selection

    controller = type("Controller", (), {})()
    controller.input_list = InputList()
    controller.local_inputs = [folder]
    controller.elastic_overrides = {other_identity: object()}
    controller._selected_input_paths = gui_module.DiffractScoutApp._selected_input_paths.__get__(controller)
    controller._t = lambda key: key
    controller._refresh_cij_status = lambda: None
    warnings: list[tuple[object, ...]] = []
    monkeypatch.setattr(gui_module.messagebox, "showwarning", lambda *args: warnings.append(args))

    gui_module.DiffractScoutApp._clear_cij_override(controller)

    assert controller.elastic_overrides == {other_identity: controller.elastic_overrides[other_identity]}
    assert warnings == [("err_cij_apply", "err_cij_select")]

    controller.input_list.selection = ()
    gui_module.DiffractScoutApp._clear_cij_override(controller)
    assert controller.elastic_overrides == {}


def test_preview_workbook_is_copied_outside_bundle(tmp_path, monkeypatch) -> None:
    """Opening a workbook must not make Excel lock files part of the bundle."""

    bundle = tmp_path / "bundle"
    bundle.mkdir()
    workbook = bundle / "results.xlsx"
    workbook.write_bytes(b"xlsx placeholder")
    controller = type("Controller", (), {"_preview_dirs": []})()

    opened: list[str] = []
    monkeypatch.setattr(gui_module, "open_path", lambda path: opened.append(str(path)))
    preview = gui_module.DiffractScoutApp._preview_workbook(controller, workbook)

    assert preview.is_file()
    assert preview.parent != workbook.parent
    assert preview.read_bytes() == workbook.read_bytes()
    assert not list(bundle.glob("~$*"))
    assert gui_module.DiffractScoutApp._cleanup_preview_dirs(controller) == []
    assert not preview.parent.exists()


def test_preview_cleanup_preserves_saved_edits_and_extra_files(tmp_path) -> None:
    source = tmp_path / "results.xlsx"
    source.write_bytes(b"original workbook")
    controller = type("Controller", (), {"_preview_dirs": []})()
    preview = gui_module.DiffractScoutApp._preview_workbook(controller, source)
    preview.write_bytes(b"edited workbook")

    assert gui_module.DiffractScoutApp._cleanup_preview_dirs(controller) == [preview]
    assert preview.read_bytes() == b"edited workbook"
    assert preview.parent.is_dir()

    unchanged = gui_module.DiffractScoutApp._preview_workbook(controller, source)
    extra_file = unchanged.parent / "saved-copy.xlsx"
    extra_file.write_bytes(b"user saved copy")
    assert gui_module.DiffractScoutApp._cleanup_preview_dirs(controller) == [
        preview,
        unchanged.parent,
    ]
    assert unchanged.read_bytes() == b"original workbook"
    assert extra_file.read_bytes() == b"user saved copy"


def test_preview_cleanup_retains_busy_directory_for_retry(tmp_path, monkeypatch) -> None:
    preview_dir = tmp_path / "preview"
    preview_dir.mkdir()
    preview = preview_dir / "results.xlsx"
    preview.write_bytes(b"unchanged workbook")
    from diffractscout.utils import sha256_file

    original_hash = sha256_file(preview)
    controller = type(
        "Controller", (), {"_preview_dirs": [(preview_dir, preview, original_hash)]}
    )()
    real_unlink = Path.unlink
    calls: list[Path] = []

    def fail_once(path, *args, **kwargs):
        calls.append(Path(path))
        if len(calls) == 1:
            raise OSError("preview is still open")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_once)
    assert gui_module.DiffractScoutApp._cleanup_preview_dirs(controller) == [preview]
    assert controller._preview_dirs == [(preview_dir, preview, original_hash)]
    assert preview_dir.is_dir()

    assert gui_module.DiffractScoutApp._cleanup_preview_dirs(controller) == []
    assert controller._preview_dirs == []
    assert not preview_dir.exists()


def test_preview_and_folder_actions_open_distinct_targets(tmp_path, monkeypatch) -> None:
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    workbook = bundle / "results.xlsx"
    workbook.write_bytes(b"workbook bytes")
    controller = type("Controller", (), {})()
    controller.running = False
    controller.last_output = bundle
    controller._preview_dirs = []
    controller._t = lambda key, **fmt: t("en", key, **fmt)
    controller._log = lambda *_args: None
    controller._update_open_button_state = lambda: None
    controller._preview_workbook = gui_module.DiffractScoutApp._preview_workbook.__get__(controller)
    opened = []
    monkeypatch.setattr(gui_module, "open_path", lambda path: opened.append(Path(path)))

    gui_module.DiffractScoutApp._preview_last_workbook(controller)
    assert opened[0] != workbook
    assert opened[0].parent != bundle
    assert opened[0].read_bytes() == workbook.read_bytes()

    gui_module.DiffractScoutApp._open_last_output_folder(controller)
    assert opened[1] == bundle
    gui_module.DiffractScoutApp._cleanup_preview_dirs(controller)


def test_save_excel_copy_uses_explicit_overwrite_and_rejects_bundle_targets(
    tmp_path, monkeypatch
) -> None:
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    workbook = bundle / "results.xlsx"
    workbook.write_bytes(b"source workbook")
    destination = tmp_path / "saved.xlsx"
    selected = [str(destination)]
    dialog_options = {}
    monkeypatch.setattr(
        gui_module.filedialog,
        "asksaveasfilename",
        lambda **kwargs: (dialog_options.update(kwargs), selected[-1])[1],
    )
    confirmations = []
    answers = [False, True]

    def confirm(*args):
        confirmations.append(args)
        return answers.pop(0)

    monkeypatch.setattr(gui_module.messagebox, "askyesno", confirm)
    errors = []
    monkeypatch.setattr(gui_module.messagebox, "showerror", lambda *args: errors.append(args))
    controller = type("Controller", (), {})()
    controller.running = False
    controller.last_output = bundle
    controller.lang = "en"
    controller._t = lambda key, **fmt: t("en", key, **fmt)
    controller._set_status = lambda *_args, **_kwargs: None
    controller._log = lambda *_args: None
    controller._update_open_button_state = lambda: None

    gui_module.DiffractScoutApp._save_excel_copy(controller)
    assert destination.read_bytes() == workbook.read_bytes()
    assert dialog_options["confirmoverwrite"] is False
    assert dialog_options["defaultextension"] == ".xlsx"
    assert confirmations == []

    destination.write_bytes(b"prior file")
    gui_module.DiffractScoutApp._save_excel_copy(controller)
    assert destination.read_bytes() == b"prior file"
    assert len(confirmations) == 1

    gui_module.DiffractScoutApp._save_excel_copy(controller)
    assert destination.read_bytes() == workbook.read_bytes()
    assert len(confirmations) == 2

    selected.append(str(bundle / "inside.xlsx"))
    gui_module.DiffractScoutApp._save_excel_copy(controller)
    assert errors[-1][1] == t("en", "err_excel_copy_in_bundle")
    assert not (bundle / "inside.xlsx").exists()

    selected.append(str(tmp_path / "wrong.csv"))
    gui_module.DiffractScoutApp._save_excel_copy(controller)
    assert errors[-1][1] == t("en", "err_excel_copy_extension")
    assert not (tmp_path / "wrong.csv").exists()


def test_i18n_required_keys_zh_en_parity() -> None:
    assert_language_parity()
    for key in REQUIRED_KEYS:
        assert key in STRINGS["zh"]
        assert key in STRINGS["en"]
        assert t("zh", key)
        assert t("en", key)
        assert t("zh", key) != key
        assert t("en", key) != key
    assert "CSV/Excel" in t("zh", "pattern_axis")
    assert "CSV/Excel" in t("en", "pattern_axis")
    assert "2θ" in t("zh", "include_figures")
    assert "2theta" in t("en", "include_figures")
    assert t("zh", "radiation_value_A") == "辐射值 (Å)"
    assert t("en", "radiation_value_A") == "Radiation value (Å)"
    assert t("zh", "radiation_value_keV") == "辐射值 (keV)"
    assert t("en", "radiation_value_keV") == "Radiation value (keV)"
    assert "eV/atom" in t("zh", "help_e_hull") and "0.05" in t("en", "help_e_hull")
    assert "GPa" in t("zh", "help_cij") and "GPa" in t("en", "help_cij")
    assert "q=2π/d" in t("zh", "help_choice_q") and "g=1/d" in t("en", "help_choice_g")


def _validation_controller(lang: str):
    controller = type("ValidationController", (), {})()
    controller.lang = lang
    controller._t = lambda key, **fmt: t(controller.lang, key, **fmt)
    return controller


def test_validation_message_localizes_known_range_in_zh_and_en() -> None:
    error = ValueError("2theta range must satisfy 0 <= minimum < maximum <= 180 degrees.")
    zh = gui_module.DiffractScoutApp._validation_message(_validation_controller("zh"), error)
    en = gui_module.DiffractScoutApp._validation_message(_validation_controller("en"), error)

    assert "2theta range" not in zh.lower()
    assert "范围" in zh
    assert "2θ range" in en
    assert "minimum" in en and "maximum" in en


def test_local_input_pipeline_errors_are_localized() -> None:
    for lang in ("zh", "en"):
        controller = _validation_controller(lang)
        no_cif = gui_module.DiffractScoutApp._validation_message(
            controller, FileNotFoundError("No CIF files were found in the supplied inputs.")
        )
        assert no_cif == t(lang, "err_no_cif_found")
        disappeared = gui_module.DiffractScoutApp._validation_message(
            controller, FileNotFoundError("Input path does not exist: C:/data/a.cif")
        )
        assert "C:/data/a.cif" in disappeared


def test_validation_message_keeps_unknown_detail_with_localized_fallback() -> None:
    detail = "new backend invariant 42"
    for lang in ("zh", "en"):
        message = gui_module.DiffractScoutApp._validation_message(
            _validation_controller(lang), ValueError(detail)
        )
        assert detail in message
        assert message == t(lang, "validation_generic", error=detail)


def test_gui_layout_has_scrollable_regions_and_run_buttons() -> None:
    """Smoke: app builds with scroll helpers and always-visible run buttons."""

    app = _create_test_app()
    try:
        app.geometry("960x640")
        app.update_idletasks()
        assert hasattr(app, "_main_paned")
        assert getattr(app, "_scroll_canvases", None)
        assert len(app._scroll_canvases) >= 2
        assert len(app._run_buttons) >= 2
        for button in app._run_buttons:
            assert str(button.winfo_manager()) in {"pack", "grid", "place"}
            # Footer-pinned buttons should report a positive height after layout.
            assert int(button.winfo_reqheight()) > 0
    finally:
        app.destroy()


def test_scrollable_focus_survives_early_drag_drop_idle_processing(monkeypatch) -> None:
    """Native drag/drop setup can process idle callbacks before the form is built."""
    original = gui_module.DiffractScoutApp._enable_dnd

    def eager_drop_setup(self, widget):
        original(self, widget)
        self.update_idletasks()
        self.update()

    monkeypatch.setattr(gui_module.DiffractScoutApp, "_enable_dnd", eager_drop_setup)
    app = _create_test_app()
    try:
        app.update_idletasks()
        app.update()
        canvas = app._local_left_scroll_canvas
        assert str(app.local_output_entry) in app._scroll_focus_bindings[str(canvas)]
        assert app.local_output_entry.bind("<FocusIn>").count("_focus_into_view") == 1
    finally:
        app.destroy()


def test_scrollable_focus_reveals_focused_descendant() -> None:
    app = _create_test_app()
    try:
        app.geometry("900x640")
        app.update_idletasks()
        app.update()
        canvas = app._local_left_scroll_canvas
        canvas.yview_moveto(0.0)
        app.update_idletasks()
        before = canvas.yview()
        app.local_output_entry.focus_force()
        app.update_idletasks()
        app.update()
        after = canvas.yview()
        assert after[0] > before[0]
        canvas_top = canvas.winfo_rooty()
        canvas_bottom = canvas_top + canvas.winfo_height()
        entry_top = app.local_output_entry.winfo_rooty()
        entry_bottom = entry_top + app.local_output_entry.winfo_height()
        assert canvas_top <= entry_top
        assert entry_bottom <= canvas_bottom
    finally:
        app.destroy()


def test_default_sash_waits_for_configure_when_geometry_is_invalid(monkeypatch) -> None:
    app = _create_test_app()
    try:
        app._cancel_after_id("_sash_after_id")
        app._sash_initialized = False
        monkeypatch.setattr(app._main_paned, "winfo_height", lambda: 0)
        app._set_default_sash()
        assert app._sash_after_id is None
        assert not app._sash_initialized

        monkeypatch.undo()
        app._schedule_default_sash()
        assert app._sash_after_id is not None
        app.update()
        assert app._sash_initialized
        assert app._sash_after_id is None
    finally:
        app.destroy()


def test_default_sash_is_initialized_once_and_not_reset(monkeypatch) -> None:
    app = _create_test_app()
    try:
        app.geometry("900x640")
        app.update_idletasks()
        app.update()
        assert app._sash_initialized
        calls = []
        sashpos = app._main_paned.sashpos

        def track_sashpos(index, position=None):
            if position is not None:
                calls.append((index, position))
            return sashpos(index, position) if position is not None else sashpos(index)

        monkeypatch.setattr(app._main_paned, "sashpos", track_sashpos)
        app._schedule_default_sash()
        app.update()
        assert app._sash_after_id is None
        assert calls == []
    finally:
        app.destroy()


def test_default_sash_callback_is_cancelled_on_destroy() -> None:
    app = _create_test_app()
    try:
        assert app._sash_after_id is not None
    finally:
        app.destroy()
    assert app._sash_after_id is None


@pytest.mark.parametrize("geometry", ["900x640", "1200x820"])
def test_scrollable_focus_bindings_are_idempotent_and_cover_all_tabs(geometry: str) -> None:
    focusable_classes = {
        "Button",
        "Checkbutton",
        "Entry",
        "Listbox",
        "Scale",
        "Scrollbar",
        "Spinbox",
        "TButton",
        "TCheckbutton",
        "TCombobox",
        "TEntry",
        "TScale",
        "TScrollbar",
        "Text",
    }

    def descendants(widget):
        yield widget
        for child in widget.winfo_children():
            yield from descendants(child)

    def inside(widget, canvas) -> bool:
        top = canvas.winfo_rooty()
        bottom = top + canvas.winfo_height()
        widget_top = widget.winfo_rooty()
        return top <= widget_top and widget_top + max(widget.winfo_height(), 1) <= bottom

    app = _create_test_app()
    try:
        app.geometry(geometry)
        app.update_idletasks()
        app.update()
        for tab, first_canvas in ((0, 0), (1, 2)):
            app.notebook.select(tab)
            app.update_idletasks()
            app.update()
            for index in range(first_canvas, first_canvas + 2):
                canvas = app._scroll_canvases[index]
                interior = app._scroll_interiors[index]
                targets = [
                    widget
                    for widget in descendants(interior)
                    if widget is not interior
                    and widget.winfo_class() in focusable_classes
                    and widget.winfo_height() > 0
                ]
                bindings = app._scroll_focus_bindings[str(canvas)]
                assert len(bindings) == len(targets)
                for _ in range(3):
                    interior.event_generate("<Map>")
                    app.update_idletasks()
                    app.update()
                assert len(bindings) == len(targets)
                for widget in targets:
                    assert widget.bind("<FocusIn>").count("_focus_into_view") == 1
                    if widget.winfo_class() not in {"Text", "TCombobox", "Listbox", "Spinbox"}:
                        assert widget.bind("<MouseWheel>").count("_on_wheel") == 1
                        assert widget.bind("<Button-4>").count("_on_wheel") == 1
                        assert widget.bind("<Button-5>").count("_on_wheel") == 1
                    if not widget.winfo_ismapped():
                        continue  # Collapsed settings keep bindings ready for expansion.
                    widget.focus_force()
                    app.update_idletasks()
                    app.update()
                    assert inside(widget, canvas), (str(widget), index, canvas.yview())

        # The outer form must not steal native wheel ownership from these
        # editing controls while focus bindings are installed.
        assert "_on_wheel" not in app.cij_paste.bind("<MouseWheel>")
        combobox = next(
            widget
            for widget in descendants(app._scroll_interiors[1])
            if widget.winfo_class() == "TCombobox"
        )
        assert "_on_wheel" not in combobox.bind("<MouseWheel>")
    finally:
        app.destroy()


@pytest.mark.parametrize("lang", ["zh", "en"])
@pytest.mark.parametrize("geometry", ["900x640", "1200x820"])
def test_action_button_geometry_has_no_clipped_glyph_area(geometry: str, lang: str) -> None:
    app = _create_test_app()
    try:
        app.geometry(geometry)
        app.update_idletasks()
        app.update()
        app._set_language(lang)
        app._toggle_disclosure(next(section for section in app._disclosures
                                    if section["key"] == "details_cij"))
        app.update_idletasks()
        app.update()
        buttons = [
            app.preview_button,
            app.save_excel_button,
            app.open_folder_button,
            app.btn_apply_cubic,
        ]
        buttons.extend(button for button in app._run_buttons if button.winfo_ismapped())
        buttons.extend(button for button in app._preset_buttons if button.winfo_ismapped())
        assert app.status_label.winfo_width() > 0
        for button in buttons:
            assert button.winfo_width() >= button.winfo_reqwidth(), str(button)
            assert button.winfo_height() >= button.winfo_reqheight(), str(button)
    finally:
        app.destroy()


def test_sequential_create_destroy_has_no_stale_tk_callbacks(capsys) -> None:
    first = _create_test_app()
    first.geometry("900x640")
    first.update_idletasks()
    first.update()
    first.destroy()

    second = _create_test_app()
    try:
        second.geometry("1200x820")
        second.update_idletasks()
        second.update()
    finally:
        second.destroy()

    captured = capsys.readouterr()
    assert "invalid command name" not in captured.err


@pytest.mark.parametrize("geometry", ["1352x1008", "900x640"])
def test_local_left_form_controls_are_reachable_after_scroll(geometry: str) -> None:
    """The local input list must not push output/CTA controls off the form."""

    app = _create_test_app()
    try:
        app.geometry(geometry)
        app.update_idletasks()
        app.update()
        canvas = app._local_left_scroll_canvas
        assert canvas.winfo_height() > 0
        assert canvas.bbox("all") is not None
        before = canvas.yview()
        canvas_top = canvas.winfo_rooty()
        canvas_bottom = canvas_top + canvas.winfo_height()
        before_overwrite = app.chk_overwrite_local.winfo_rooty()
        canvas.yview_moveto(1.0)
        app.update_idletasks()
        after = canvas.yview()
        if before[1] < 1.0:
            assert after[0] > before[0]
            assert before_overwrite >= canvas_bottom
            assert canvas_top <= app.chk_overwrite_local.winfo_rooty() < canvas_bottom
        for widget in (app.local_output_entry, app.chk_recursive, app.chk_overwrite_local):
            assert widget.winfo_height() > 0
            assert widget.winfo_ismapped()
    finally:
        app.destroy()


def test_local_worker_uses_ui_state_snapshot(tmp_path) -> None:
    """Worker options are frozen without needing a live Tk display."""

    if not hasattr(gui_module.DiffractScoutApp, "_run_local"):
        pytest.skip("Tkinter unavailable")

    class Variable:
        def __init__(self, value):
            self.value = value

        def get(self):
            return self.value

        def set(self, value):
            self.value = value

    class Controller:
        pass

    controller = Controller()
    scheduled: dict[str, object] = {}
    controller.running = False
    input_cif = tmp_path / "input.cif"
    input_cif.write_text("data_input\n", encoding="utf-8")
    controller.local_inputs = [input_cif]
    controller.local_output = Variable(str(tmp_path / "bundle"))
    controller.elastic_overrides = {
        str(input_cif.resolve()): gui_module.parse_cubic_cij(160, 90, 45, source="manual")
    }
    controller.local_recursive = Variable(True)
    controller.include_excel = Variable(False)
    controller.overwrite = Variable(False)
    controller._form_analysis_settings = lambda: AnalysisSettings()
    controller._submit_workflow = lambda request: scheduled.update(request)

    gui_module.DiffractScoutApp._run_local(controller)
    controller.local_recursive.set(False)
    controller.include_excel.set(True)
    controller.overwrite.set(True)

    assert scheduled["workflow"] == "analyze"
    assert scheduled["inputs"] == [str(input_cif)]
    assert scheduled["execution"]["recursive"] is True
    assert scheduled["exports"]["include_excel"] is False
    assert scheduled["execution"]["overwrite"] is False
    tensor = scheduled["elastic_overrides"][str(input_cif.resolve())]
    assert tensor["stiffness_GPa"][0][0] == 160
    assert tensor["source_record_id"] == "manual"


def test_readiness_tracks_required_inputs_and_busy_state(tmp_path) -> None:
    app = _create_test_app()
    try:
        assert app._run_buttons[0].instate(("disabled",))
        assert app._ready_vars[0].get() == t("zh", "ready_local_inputs")
        cif = tmp_path / "sample.cif"
        cif.write_text("data_sample\n", encoding="utf-8")
        app._add_input_paths([cif])
        assert app._ready_vars[0].get() == t("zh", "ready_output")
        app.local_output.set(str(tmp_path / "results"))
        assert app._run_buttons[0].instate(("!disabled",))
        app.mp_key.set("fake-offline-test-key")
        app.mp_output.set(str(tmp_path / "mp-results"))
        assert app._run_buttons[1].instate(("!disabled",))
        app.running = True
        app._refresh_readiness()
        assert all(button.instate(("disabled",)) for button in app._run_buttons)
        assert all(variable.get() == t("zh", "ready_running") for variable in app._ready_vars)
        app.running = False
        app._clear_inputs()
        assert app._run_buttons[0].instate(("disabled",))
        assert app.input_empty.winfo_manager() == "place"
    finally:
        app.destroy()


def test_manual_matrix_reports_averaging_without_modifying_source(tmp_path) -> None:
    import numpy as np
    app = _create_test_app()
    try:
        source = tmp_path / "sample.cif"
        original = b"data_sample\n"
        source.write_bytes(original)
        app._add_input_paths([source])
        app.input_list.selection_set(0)
        matrix = np.eye(6) * 160.0
        matrix[0, 1], matrix[1, 0] = 8.0, 12.0
        app.cij_paste.insert("1.0", "\n".join(" ".join(map(str, row)) for row in matrix))

        app._apply_matrix_cij()

        tensor = app.elastic_overrides[gui_module.canonical_input_identity(source)]
        assert tensor.status == "valid_with_warnings"
        assert tensor.stiffness_GPa[0, 1] == tensor.stiffness_GPa[1, 0] == 10.0
        warning = t("zh", "cij_warning_symmetry")
        assert warning in app.cij_status.get()
        assert warning in app.log.get("1.0", "end")
        app._set_language("en")
        assert t("en", "cij_warning_symmetry") in app.cij_status.get()
        assert source.read_bytes() == original
    finally:
        app.destroy()


def test_translated_choices_preserve_canonical_scientific_settings() -> None:
    app = _create_test_app()
    try:
        app.input_mode.set("energy")
        app.radiation_value.set("83")
        app.profile_model.set("gaussian")
        app.pattern_axis.set("q")
        settings = app._form_analysis_settings()
        for lang in ("en", "zh", "en"):
            app._set_language(lang)
            assert app._form_analysis_settings() == settings
            for combo in app._translated_combos:
                value = combo.canonical_variable.get()
                assert combo.get() == t(lang, combo.value_keys[value])
        combo = next(combo for combo in app._translated_combos
                     if combo.canonical_variable is app.profile_model)
        combo.set(t("en", "choice_lorentzian"))
        combo.event_generate("<<ComboboxSelected>>")
        assert app.profile_model.get() == "lorentzian"
        assert app._form_analysis_settings().profile_model == "lorentzian"
        assert app._form_analysis_settings().energy_keV == 83
    finally:
        app.destroy()


def test_language_selector_switches_language_through_native_event() -> None:
    app = _create_test_app()
    try:
        combo = next(combo for combo in app._translated_combos
                     if combo.canonical_variable is app.lang_var)
        combo.set("English")
        combo.event_generate("<<ComboboxSelected>>")
        assert app.lang == "en"
        assert app.lang_var.get() == "en"
        assert app._run_buttons[0].cget("text") == t("en", "analyze_local")
        combo.set("中文")
        combo.event_generate("<<ComboboxSelected>>")
        assert app.lang == "zh"
        assert app.lang_var.get() == "zh"
    finally:
        app.destroy()


def test_input_selection_and_identity_survive_language_switch(tmp_path) -> None:
    app = _create_test_app()
    try:
        files = []
        for name in ("one", "two"):
            folder = tmp_path / name
            folder.mkdir()
            cif = folder / "same-name.cif"
            cif.write_text("data_sample\n", encoding="utf-8")
            files.append(cif.resolve())
        app._add_input_paths(files)
        app.input_list.selection_set(1)
        app._show_input_path()
        assert app._selected_input_paths() == [files[1]]
        assert app.input_list.get(1).startswith("same-name.cif")
        app._set_language("en")
        assert app._selected_input_paths() == [files[1]]
        assert app.input_path_text.get() == str(files[1])
        app._remove_inputs()
        assert app.local_inputs == [files[0]]
        assert app.input_list.curselection() == ()
        app._remove_inputs()  # A repeated Delete must not remove the following input.
        assert app.local_inputs == [files[0]]
    finally:
        app.destroy()


def test_collapsed_settings_keep_values_and_reveal_keyboard_focus() -> None:
    app = _create_test_app()
    try:
        app.geometry("900x640")
        app.update()
        app.fwhm.set("0.25")
        section = next(section for section in app._disclosures if section["key"] == "details_profile")
        assert not section["content"].winfo_ismapped()
        section["button"].invoke()
        app.update()
        assert section["content"].winfo_ismapped()
        field = next(child for child in section["content"].winfo_children()
                     if child.winfo_class() == "TEntry"
                     and str(child.cget("textvariable")) == str(app.fwhm))
        field.focus_force()
        app.update()
        canvas = app._scroll_canvases[1]
        assert canvas.winfo_rooty() <= field.winfo_rooty()
        assert field.winfo_rooty() + field.winfo_height() <= canvas.winfo_rooty() + canvas.winfo_height()
        section["button"].invoke()
        assert app._form_analysis_settings().fwhm_deg == 0.25
        assert not section["content"].winfo_manager()
    finally:
        app.destroy()


def test_workflow_switch_remembers_user_adjusted_activity_height() -> None:
    app = _create_test_app()
    try:
        app.geometry("900x640")
        app.update()
        height = app._main_paned.winfo_height()
        local_position = height - 145
        app._main_paned.sashpos(0, local_position)
        app.notebook.select(2)
        app.update()
        assert app._main_paned.sashpos(0) > local_position
        result_position = height - 75
        app._main_paned.sashpos(0, result_position)
        app.notebook.select(0)
        app.update()
        assert abs(app._main_paned.sashpos(0) - local_position) <= 1
        app.notebook.select(2)
        app.update()
        assert abs(app._main_paned.sashpos(0) - result_position) <= 1
    finally:
        app.destroy()


def test_shrinking_result_window_keeps_activity_log_visible() -> None:
    app = _create_test_app()
    try:
        app.update()
        app.notebook.select(2)
        app.update()
        app._update_wraplengths()
        app.geometry("900x640")
        app.update()
        app._update_wraplengths()
        app.update_idletasks()
        assert app._main_paned.winfo_height() - app._main_paned.sashpos(0) >= 90
        assert app.log.winfo_height() >= 25
    finally:
        app.destroy()


def test_launch_compat_configures_subprocess_env(monkeypatch: pytest.MonkeyPatch) -> None:
    import os
    import sys

    if gui_module.tk is None:
        pytest.skip("Tkinter is unavailable in this Python installation.")

    launches: list[tuple[list[str], dict[str, str]]] = []

    def fake_popen(command, *, env=None, **_kwargs):
        launches.append((list(command), dict(env or {})))
        return object()

    monkeypatch.setattr(gui_module.subprocess, "Popen", fake_popen)
    dummy = type("DummyApp", (), {})()
    source_root = str(Path(gui_module.__file__).resolve().parents[1])

    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setenv("PYTHONPATH", "/existing/path")
    gui_module.DiffractScoutApp._launch_compat(dummy, "phasescout")
    cmd_nonfrozen, env_nonfrozen = launches[-1]
    assert cmd_nonfrozen == [sys.executable, "-m", "diffractscout", "compat", "phasescout"]
    assert env_nonfrozen["PYTHONUTF8"] == "1"
    assert env_nonfrozen["PYTHONPATH"].split(os.pathsep)[0] == source_root
    assert "PYINSTALLER_RESET_ENVIRONMENT" not in env_nonfrozen

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    gui_module.DiffractScoutApp._launch_compat(dummy, "cif2peaks")
    cmd_frozen, env_frozen = launches[-1]
    assert cmd_frozen == [sys.executable, "compat", "cif2peaks"]
    assert env_frozen["PYTHONUTF8"] == "1"
    assert env_frozen["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
