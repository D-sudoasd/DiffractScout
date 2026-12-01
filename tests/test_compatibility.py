from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest

from diffractscout.cli import main
from diffractscout.compat import launcher
from diffractscout.compat.paths import user_data_dir


@pytest.mark.parametrize("module", [
    "diffractscout.compat.cif2peaks.batch",
    "diffractscout.compat.cif2peaks.quick_export",
])
def test_redirected_exports_are_utf8_under_western_windows_encoding(module, tmp_path):
    pytest.importorskip("pymatgen.core")
    root = Path(__file__).resolve().parents[1]
    cif = root / "src/diffractscout/benchmark_data/fcc_al.cif"
    output = tmp_path / "结果.xlsx"
    env = {**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONPATH": str(root / "src")}
    result = subprocess.run(
        [sys.executable, "-m", module, str(cif), "-o", str(output)],
        env=env, cwd=tmp_path, capture_output=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8")
    assert "结果.xlsx" in result.stdout.decode("utf-8")
    assert output.is_file()


def test_compat_help_does_not_require_optional_engines(capsys):
    assert main(["compat", "--help"]) == 0
    assert "phasescout" in capsys.readouterr().out


def test_dispatch_preserves_upstream_options(monkeypatch):
    calls = []

    class FakeModule:
        @staticmethod
        def main(argv):
            calls.append(argv)
            return 3

    monkeypatch.setattr(launcher.importlib, "import_module", lambda name: FakeModule)
    assert main(["compat", "phasescout", "Ti-Al", "--dry-run"]) == 3
    assert calls == [["Ti-Al", "--dry-run"]]


def test_missing_engine_reports_install_command(monkeypatch, capsys):
    def missing(name):
        raise ModuleNotFoundError("pymatgen")

    monkeypatch.setattr(launcher.importlib, "import_module", missing)
    assert launcher.dispatch("cif2peaks", []) == 2
    assert "diffractscout[complete]" in capsys.readouterr().err


def test_data_directory_is_user_writable_not_package_relative(tmp_path, monkeypatch):
    monkeypatch.setenv("DIFFRACTSCOUT_DATA_DIR", str(tmp_path / "user-data"))
    assert user_data_dir() == tmp_path / "user-data"
    assert not user_data_dir().exists()  # Reading settings has no side effects.


def test_runtime_sources_are_included_and_have_license():
    root = Path(__file__).resolve().parents[1]
    inventory = json.loads((root / "docs/COMPAT_SOURCE_INVENTORY.json").read_text())
    for name, project in inventory.items():
        assert len(project["commit"]) == 40
        for record in project["files"]:
            filename = Path(record["source"]).name
            if filename == "fetch_possible_phases.py":
                filename = "cli.py"
            assert (root / "src/diffractscout/compat" / name / filename).is_file()
            assert len(record["sha256"]) == 64


def test_portable_rejects_incomplete_runtime_and_preserves_folder(tmp_path):
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("portable_builder", root / "scripts/build_windows_portable.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    folder = tmp_path / "DiffractScout"
    folder.mkdir()
    for name in ("DiffractScout.exe", "LICENSE", "NOTICE.md", "README.md", "self_test.bat", "examples/demo.cif", "_internal/tcl/init.tcl"):
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture")
    output = tmp_path / "portable.zip"
    with pytest.raises(FileNotFoundError, match="tk.tcl"):
        module.package_portable_app(folder, output)
    assert not output.exists()
    (folder / "_internal/tcl/tk.tcl").write_text("fixture")
    module.package_portable_app(folder, output)
    with ZipFile(output) as archive:
        assert "DiffractScout/_internal/tcl/init.tcl" in archive.namelist()
        assert "DiffractScout/DiffractScout.exe" in archive.namelist()


def test_inherited_gui_can_construct_without_starting_event_loop(monkeypatch, tmp_path):
    pytest.importorskip("pymatgen.core")
    import tkinter as tk
    from diffractscout.compat.cif2peaks import gui as peaks
    from diffractscout.compat.phasescout import app as phases

    try:
        probe = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"Tk display unavailable: {exc}")
    probe.destroy()
    monkeypatch.setattr(phases, "CONFIG_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(phases, "DEFAULT_DOWNLOAD_DIR", tmp_path)
    root = tk.Tk()
    try:
        phases.PhaseScoutApp(root)
        root.update_idletasks()
        assert root.winfo_children()
    finally:
        root.destroy()
    captured = []

    def close_after_construction(root, *args, **kwargs):
        root.update_idletasks()
        captured.append(bool(root.winfo_children()))
        root.destroy()

    monkeypatch.setattr(tk.Tk, "mainloop", close_after_construction)
    assert peaks.main([]) == 0
    assert captured == [True]


def test_dispatch_redacts_mp_api_key_on_error(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    class FailingModule:
        @staticmethod
        def main(_argv):
            raise RuntimeError("request failed with secret-mp-key-999")

    monkeypatch.setenv("MP_API_KEY", "secret-mp-key-999")
    monkeypatch.setattr(launcher.importlib, "import_module", lambda _name: FailingModule)
    assert launcher.dispatch("phasescout", ["Ti"]) == 2
    err = capsys.readouterr().err
    assert "[redacted]" in err
    assert "secret-mp-key-999" not in err


@pytest.mark.parametrize("exc_type", [RuntimeError, ValueError, OSError, TypeError])
def test_dispatch_redacts_secrets_across_handled_exceptions(
    monkeypatch: pytest.MonkeyPatch, capsys, exc_type: type[Exception]
) -> None:
    secret_a = "secret-mp-key-alpha"
    secret_b = "secret-mp-key-beta"
    inline = "inline-secret-gamma"

    def fail_import(_name: str) -> object:
        raise exc_type(f"failed for {secret_a}, {secret_b}, api_key={inline}")

    monkeypatch.setenv("MP_API_KEY", secret_a)
    monkeypatch.setenv("MATERIALS_PROJECT_API_KEY", secret_b)
    monkeypatch.setattr(launcher.importlib, "import_module", fail_import)
    assert launcher.dispatch("phasescout", ["Ti"]) == 2
    err = capsys.readouterr().err
    assert "[redacted]" in err
    assert secret_a not in err
    assert secret_b not in err
    assert inline not in err
