"""Display/Tcl initialization error classification and GUI startup helper."""

from __future__ import annotations

import sys
from typing import Any, Callable

_GUI_DISPLAY_ERROR_MARKERS = (
    "no display name and no $display environment variable",
    "couldn't connect to display",
    "could not connect to display",
    "can't open display",
    "cannot open display",
    "unable to connect to display",
)
_GUI_TCL_RESOURCE_FILE_MARKERS = (
    "clamtheme.tcl",
    "scrlbar.tcl",
    "ttk/fonts.tcl",
    "vistatheme.tcl",
)
_GUI_TCL_RESOURCE_NAME_MARKERS = (
    "init.tcl",
    "tk.tcl",
    "tcl_library",
    "package tk",
    "package ttk",
)
_GUI_TCL_RESOURCE_FAILURE_MARKERS = (
    "can't find",
    "couldn't find",
    "cannot find",
    "unable to find",
    "can't read",
    "couldn't read",
    "cannot read",
    "no such file",
    "error reading",
    "can't open",
    "couldn't open",
    "cannot open",
)


def _is_tcl_error(exc: BaseException, *, tk_module: Any = None) -> bool:
    tcl_error = getattr(tk_module, "TclError", None) if tk_module is not None else None
    if tcl_error is None:
        return False
    return isinstance(exc, tcl_error)


def _is_gui_display_initialization_error(exc: BaseException, *, tk_module: Any = None) -> bool:
    if not _is_tcl_error(exc, tk_module=tk_module):
        return False
    message = str(exc).casefold()
    return any(marker in message for marker in _GUI_DISPLAY_ERROR_MARKERS)


def _is_tcl_resource_initialization_error(exc: BaseException, *, tk_module: Any = None) -> bool:
    if not _is_tcl_error(exc, tk_module=tk_module):
        return False
    message = str(exc).casefold().replace("\\", "/")
    has_resource_file = any(marker in message for marker in _GUI_TCL_RESOURCE_FILE_MARKERS)
    has_resource_name = any(marker in message for marker in _GUI_TCL_RESOURCE_NAME_MARKERS)
    has_resource_failure = any(marker in message for marker in _GUI_TCL_RESOURCE_FAILURE_MARKERS)
    return (has_resource_file or has_resource_name) and has_resource_failure


def _is_known_gui_startup_tcl_error(exc: BaseException, *, tk_module: Any = None) -> bool:
    return _is_gui_display_initialization_error(exc, tk_module=tk_module) or _is_tcl_resource_initialization_error(
        exc, tk_module=tk_module
    )


def _print_startup_error(exc: BaseException, *, tk_module: Any = None) -> None:
    if _is_gui_display_initialization_error(exc, tk_module=tk_module):
        guidance = "Ensure Python has Tk support and a graphical display is available."
    elif _is_tcl_resource_initialization_error(exc, tk_module=tk_module):
        guidance = "Install or repair Python's Tcl/Tk runtime and its .tcl resource files."
    else:
        guidance = "Install Python with Tk support and ensure a graphical display is available."
    print(
        "ERROR: Could not start the DiffractScout GUI: "
        f"{exc}\n" + guidance,
        file=sys.stderr,
    )


def run_gui_main(
    *,
    app_factory: Callable[[], Any],
    error_handler: Callable[[BaseException], bool] | None = None,
    printer: Callable[[BaseException], None] | None = None,
    tk_module: Any = None,
) -> int:
    is_known = error_handler or (
        lambda exc: _is_known_gui_startup_tcl_error(exc, tk_module=tk_module)
    )
    print_err = printer or (lambda exc: _print_startup_error(exc, tk_module=tk_module))
    try:
        app = app_factory()
    except RuntimeError as exc:
        if str(exc) != "Tkinter is unavailable in this Python installation.":
            raise
        print_err(exc)
        return 2
    except Exception as exc:
        if not is_known(exc):
            raise
        print_err(exc)
        return 2
    app.mainloop()
    return 0
