"""Scrollable container and focus-tracking helpers for Tk desktop forms."""

from __future__ import annotations

from typing import Any, Callable

try:
    import tkinter as tk
    from tkinter import ttk
except ImportError:  # pragma: no cover - optional Tk
    tk = ttk = None  # type: ignore[assignment]


def create_scrollable_panel(
    owner: Any,
    parent: Any,
    *,
    bg: str,
    scroll_canvases: list[Any],
    scroll_interiors: list[Any],
    scroll_focus_bindings: dict[str, set[str]],
    scroll_wheel_bindings: dict[str, set[str]],
    scroll_bind_callbacks: list[Callable[..., None]],
) -> tuple[Any, Any]:
    """Return ``(outer_frame, interior_frame)`` with vertical scrollbar & wheel."""

    if tk is None or ttk is None:  # pragma: no cover - import guard
        raise RuntimeError("Tkinter is unavailable in this Python installation.")

    outer = ttk.Frame(parent, style="Card.TFrame")
    canvas = tk.Canvas(outer, bg=bg, highlightthickness=0, bd=0)
    scrollbar = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
    canvas.configure(yscrollcommand=scrollbar.set)
    scrollbar.pack(side="right", fill="y")
    canvas.pack(side="left", fill="both", expand=True)

    interior = ttk.Frame(canvas, style="Card.TFrame")
    window_id = canvas.create_window((0, 0), window=interior, anchor="nw")
    scroll_canvases.append(canvas)
    scroll_interiors.append(interior)
    focus_bound: set[str] = set()
    scroll_focus_bindings[str(canvas)] = focus_bound
    wheel_bound: set[str] = set()
    scroll_wheel_bindings[str(canvas)] = wheel_bound

    def _sync_scrollregion(_event: object | None = None) -> None:
        try:
            canvas.configure(scrollregion=canvas.bbox("all"))
        except tk.TclError:
            return

    def _sync_width(event: Any) -> None:
        try:
            canvas.itemconfigure(window_id, width=max(int(event.width), 1))
        except tk.TclError:
            return

    interior.bind("<Configure>", _sync_scrollregion)
    canvas.bind("<Configure>", _sync_width)

    def _on_wheel(event: Any) -> str | None:
        try:
            if not canvas.winfo_exists():
                return None
            # Only scroll if content overflows.
            if canvas.bbox("all") is None:
                return None
            top, bottom = canvas.yview()
            if top <= 0.0 and bottom >= 1.0:
                return None
            delta = int(getattr(event, "delta", 0) or 0)
            if delta:
                canvas.yview_scroll(int(-delta / 120), "units")
            elif getattr(event, "num", None) == 4:
                canvas.yview_scroll(-3, "units")
            elif getattr(event, "num", None) == 5:
                canvas.yview_scroll(3, "units")
            return "break"
        except tk.TclError:
            return None

    def _focus_into_view(event: Any) -> None:
        """Reveal a focused descendant without changing its input bindings."""

        widget = getattr(event, "widget", None)
        try:
            if widget is None or not canvas.winfo_exists() or not widget.winfo_exists():
                return
            canvas.update_idletasks()
            scrollregion = canvas.bbox("all")
            window_bbox = canvas.bbox(window_id)
            viewport_height = int(canvas.winfo_height())
            if (
                scrollregion is None
                or window_bbox is None
                or viewport_height <= 0
                or scrollregion[3] - scrollregion[1] <= viewport_height
            ):
                return
            visible_top = float(canvas.canvasy(0))
            visible_bottom = float(canvas.canvasy(viewport_height))
            widget_top = float(window_bbox[1] + widget.winfo_rooty() - interior.winfo_rooty())
            widget_bottom = widget_top + max(int(widget.winfo_height()), 1)
            margin = 4.0
            desired_top = visible_top
            if widget_top < visible_top + margin:
                desired_top = widget_top - margin
            elif widget_bottom > visible_bottom - margin:
                desired_top = widget_bottom - viewport_height + margin
            if desired_top == visible_top:
                return
            minimum_top = float(scrollregion[1])
            maximum_top = max(minimum_top, float(scrollregion[3] - viewport_height))
            desired_top = min(max(desired_top, minimum_top), maximum_top)
            # Canvas yview fractions are measured against the full scrollregion,
            # not only the scrollable remainder.
            denominator = max(1.0, float(scrollregion[3] - scrollregion[1]))
            canvas.yview_moveto((desired_top - minimum_top) / denominator)
        except tk.TclError:
            return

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

    def _bind_focus_recursive(widget: Any) -> None:
        try:
            widget_path = str(widget)
            widget_class = str(widget.winfo_class())
            if widget_class in focusable_classes and widget_path not in focus_bound:
                widget.bind("<FocusIn>", _focus_into_view, add="+")
                focus_bound.add(widget_path)
            if widget_class == "TCombobox":
                return  # Native drop-down children are Tcl-owned.
            for child in widget.winfo_children():
                _bind_focus_recursive(child)
        except tk.TclError:
            return

    def _bind_recursive(widget: Any) -> None:
        # Entry-like controls own their wheel gestures so mouse wheels keep
        # adjusting comboboxes and scrolling text areas rather than the form.
        try:
            if str(widget.winfo_class()) in {"Text", "TCombobox", "Listbox", "Spinbox"}:
                return
            widget_path = str(widget)
            for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                binding_key = f"{widget_path}|{sequence}"
                if binding_key not in wheel_bound:
                    widget.bind(sequence, _on_wheel, add="+")
                    wheel_bound.add(binding_key)
            for child in widget.winfo_children():
                _bind_recursive(child)
        except tk.TclError:
            return

    def _bind_tree(_event: object | None = None) -> None:
        try:
            if not canvas.winfo_exists() or not interior.winfo_exists():
                return
            _bind_focus_recursive(interior)
            _bind_recursive(interior)
            _bind_recursive(canvas)
        except tk.TclError:
            return

    interior.bind("<Map>", lambda _e: owner.after_idle(_bind_tree), add="+")
    scroll_bind_callbacks.append(_bind_tree)
    owner.after_idle(_bind_tree)
    return outer, interior


if tk is not None and ttk is not None:

    class _ScrollableFrame(ttk.Frame):
        """Reusable scrollable container widget backed by :func:`create_scrollable_panel`."""

        def __init__(self, master: Any, *, bg: str = "#FFFFFF") -> None:
            super().__init__(master, style="Card.TFrame")
            self._scroll_canvases: list[Any] = []
            self._scroll_interiors: list[Any] = []
            self._scroll_focus_bindings: dict[str, set[str]] = {}
            self._scroll_wheel_bindings: dict[str, set[str]] = {}
            self._scroll_bind_callbacks: list[Callable[..., None]] = []
            self.outer, self.interior = create_scrollable_panel(
                self,
                self,
                bg=bg,
                scroll_canvases=self._scroll_canvases,
                scroll_interiors=self._scroll_interiors,
                scroll_focus_bindings=self._scroll_focus_bindings,
                scroll_wheel_bindings=self._scroll_wheel_bindings,
                scroll_bind_callbacks=self._scroll_bind_callbacks,
            )
            self.outer.pack(fill="both", expand=True)

else:

    class _ScrollableFrame:  # pragma: no cover - import guard
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("Tkinter is unavailable in this Python installation.")
