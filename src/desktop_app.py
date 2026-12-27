from __future__ import annotations

import ctypes
import json
import os
import queue
import subprocess
import sys
import threading
from collections import deque
from functools import wraps
import weakref
from typing import NamedTuple

import diagnostic_projection as diag
import time
import tkinter as tk
from tkinter import messagebox, simpledialog
import tkinter.font as tkfont
from datetime import datetime
from pathlib import Path
from tkinter import messagebox

from application_service import (
    ApplicationTurn,
    MaironApplication,
)
from continuity.chat_history import (
    group_chat_sessions,
)
from core.desktop_agent_client import (
    ping_desktop_agent,
)
from mairon_theme import (
    CORNER_RADIUS,
    FONT_PREFERENCES,
    MAIRON_THEME,
    contrast,
    resolve_palette,
)
from theme_editor import ThemeController
from control_centre import ControlCentre
from research.research_delivery import (
    is_research_delivery_turn,
)
from voice.gui_voice import (
    VoiceRuntime,
)
from windows_app_identity import (
    ensure_single_instance_or_activate,
    set_windows_app_identity,
)


PROJECT_ROOT = Path(
    __file__
).resolve().parents[1]

AGENT_SCRIPT = (
    PROJECT_ROOT
    / "src"
    / "desktop_agent.py"
)

APP_ICON_PATH = (
    PROJECT_ROOT
    / "assets"
    / "mairon.ico"
)

DESKTOP_UI_STATE_PATH = (
    PROJECT_ROOT
    / "data"
    / "desktop_ui_state.json"
)

DEFAULT_SIDEBAR_WIDTH = 220
MIN_SIDEBAR_WIDTH = 165
MAX_SIDEBAR_WIDTH = 320
SIDEBAR_SPLITTER_WIDTH = 10
DIAGNOSTICS_PANEL_WIDTH = 270
_TITLE_APPLIED = object()


class _CapturedEvents(NamedTuple):
    items: tuple[diag.Event, ...]
    dropped: bool


def _display_only(method):
    """A damaged view cannot revoke the operation which supplied an observation."""
    @wraps(method)
    def run(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except Exception:
            self._cancel_projection()
            self._clear_targets()
            if self._can_display():
                self._paint_diagnostics("Unavailable")
    return run


def _presentation(method):
    """Contain failures of observation and widget code only, never application work."""
    @wraps(method)
    def run(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except Exception:
            # Fail closed. No diagnostic data can be carried into the next visit.
            self._visit = self._window = self._ticket = self._diagnostic_owner = None
            self._selection = self._config_owner = self._config_sample = None
            self._approval_kind = "unknown"
            try:
                self._cancel_projection()
                self.timing_label.config(text="")
                self._paint_diagnostics("Unavailable" if self._can_display() else "")
            except Exception:  # Secondary failure in diagnostic cleanup only.
                pass
    return run


# The summary reads only the accepted v1 envelope. No text scraping, second
# collection or interpretation of a friendly status as ongoing service health.
_OVERVIEW_FIELDS = (
    ("application", "app_status", "Local model", ("configured",),
     (diag.DEFAULT_MODEL, "other_configured", "unknown")),
    ("application", "app_status", "Cloud client", ("object_presence",),
     ("present", "absent", "unknown")),
    ("agent", "startup_check", "Agent at startup", ("recorded_check", "unobserved"),
     ("succeeded", "unavailable", "unknown")),
    ("desktop", "ui_flags", "Approval", ("sampled_flags",), diag.PENDING),
    ("desktop", "ui_flags", "Desktop", ("sampled_flags",),
     ("idle", "busy", "recording", "speaking", "busy, recording", "busy, speaking",
      "recording, speaking", "busy, recording, speaking")),
    ("desktop", "desktop_event", "Build", ("unobserved",), ("unknown",)),
    ("desktop", "desktop_event", "Health, GPU, tokens, cost", ("unobserved",), ("no producer",)),
    ("desktop", "desktop_event", "Saved history", ("unobserved",), ("no admitted reader",)),
    ("desktop", "desktop_event", "Saved research", ("unobserved",), ("no admitted reader",)),
    ("response", "app_final_timer", "Last Response",
     ("unobserved", "measured_active", "measured_finalisation"),
     (*diag.LABELS, "No eligible answer this visit")),
)
_CLOSE_NOTE = ("Closing Mairon closes this desktop. It tries to stop an Agent it started. "
               "Work may stop or may already have taken effect. Closing does not cancel "
               "a task or confirm that you saw a result.")


def _utc_stamp(value):
    if value is None:
        return "unavailable"
    if (type(value) is not str or len(value) != 24 or not value.endswith("Z")
            or datetime.fromisoformat(value).isoformat(timespec="milliseconds") != value[:-1] + "+00:00"):
        raise ValueError("invalid stamp")
    return value


def _compact_overview(payload, cursor, projected):
    if (type(payload) is not bytes or len(payload) > diag.MAX_BYTES or
            type(cursor) is not diag.Projection or not 10 <= len(cursor.parts) <= 100 or
            len(cursor.parts) != cursor.count):
        raise ValueError("unsupported projection")
    boundary = b',"rows":['
    at = payload.find(boundary, 0, diag.HEADER_BYTES)
    if at < 0:
        raise ValueError("missing projection header")
    header = json.loads(payload[:at] + b"}")
    cov = cursor.coverage
    if (header != dict(projection_version=1, source_version=1, host="local_pc", dataset="operating",
                       revision=cursor.revision, coverage=cov, sampled_at_utc=cursor.at.iso(),
                       projected_at_utc=projected.iso()) or
            any(type(header[k]) is not int for k in ("projection_version", "source_version")) or
            cov["window"] != "active_visit" or cov["state"] not in ("available", "unavailable", "empty")
            or (cov["timing_cap"], cov["event_cap"], cov["row_cap"]) != (80, 10, 100)
            or any(type(cov[k]) is not bool for k in ("partial", "truncated", "events_truncated"))
            or any(type(cov[k]) is not int or not 0 <= cov[k] <= limit
                   for k, limit in (("sample_count", 80), ("event_count", 10)))
            or 10 + cov["sample_count"] + cov["event_count"] != cursor.count):
        raise ValueError("inconsistent coverage")
    position = at + len(boundary)
    rows = []
    for i, (domain, producer, name, bases, values) in enumerate(_OVERVIEW_FIELDS):
        part = cursor.parts[i]
        if (type(part) is not bytes or len(part) > diag.ROW_BYTES
                or not payload.startswith(part, position)):
            raise ValueError("mismatched row")
        position += len(part)
        if not payload.startswith(b"," if i + 1 < cursor.count else b"]}", position):
            raise ValueError("incomplete row")
        position += 1
        row = json.loads(part)
        age = row["age_ms"]
        if ((row["domain"], row["producer"], row["category"]) != (domain, producer, name)
                or row["scope"] != ("active_visit" if i in (3, 9) else "process")
                or row["basis"] not in bases or row["value"] not in values
                or row["availability"] not in ("available", "unavailable", "not_instrumented")
                or row["freshness"] not in ("recorded", "unknown", "current", "stale", "historical")
                or row["reason"] not in (None, *diag.REASONS)
                or age is not None and (type(age) is not int or not 0 <= age < 2**63)):
            raise ValueError("unsupported field")
        _utc_stamp(row["source_at_utc"])
        _utc_stamp(row["observed_at_utc"])
        if i == 0 and row["backend"] not in ("ollama", "unknown"):
            raise ValueError("unsupported configuration")
        if i == 9:
            if cursor.has_answer:
                if (row["status"] != "answered" or row["channel"] not in diag.CHANNELS
                        or row["value"] not in diag.LABELS
                        or row["seconds"] is not None and diag.duration(row["seconds"]) is None
                        or (row["seconds"] is None) != (row["basis"] == "unobserved")):
                    raise ValueError("unsupported response")
            elif row["availability"] != "unavailable" or "seconds" in row:
                raise ValueError("missing response")
        rows.append(row)
    model, cloud, agent, approval, activity = rows[:5]
    last = rows[9]
    stamp = lambda row: _utc_stamp(row["source_at_utc"])
    received = lambda row: _utc_stamp(row["observed_at_utc"])
    age = agent["age_ms"]
    recency = "age unknown" if age is None else f"{age // 1000}s old at sample"
    response = "Unavailable · " + (last["reason"] or "unknown").replace("_", " ")
    if cursor.has_answer:
        basis = {"measured_active": "active response-ready", "measured_finalisation": "finalisation only",
                 "unobserved": "unmeasured"}[last["basis"]]
        response = (f"Answered · {last['value']} (APP label) · {last['channel']}\n"
                    f"{diag.seconds_text(last['seconds'])} · {basis}\n"
                    f"Source {stamp(last)} · observed {received(last)}")
    coverage = f"{cov['sample_count']}/80 timings · {cov['state']}"
    if cov["sample_count"]:
        coverage += f"\n{_utc_stamp(cov['oldest'])} to {_utc_stamp(cov['newest'])}"
    if cov["truncated"]:
        coverage += " · earlier timings omitted"
    if cov["partial"]:
        coverage += " · incomplete"
    events = ("Events unavailable" if cursor.revision is None else
              f"{cov['event_count']}/10 operational events")
    if cov["events_truncated"]:
        events += " · earlier events omitted"
    text = "\n\n".join((
        f"PC local · sampled {cursor.at.iso()}\nRefreshed {projected.iso()}",
        f"Desktop only · {activity['value']}\nApproval · {approval['value']}",
        f"Configured · {model['availability']}\nLocal model · {model['value'].replace('_', ' ')}"
        f" · backend {model['backend']}\nCloud client object · {cloud['value']} (connectivity unknown)"
        f"\nConfiguration sample {stamp(model)}",
        f"Agent at startup · {agent['value']} · {agent['freshness']}\n"
        f"Source {stamp(agent)} · observed {received(agent)}\n{recency} · no continuing health check",
        "Last Response · historical\n" + response,
        "This visit only\n" + coverage + "\n" + events +
        "\nTimings exclude approval waits, display, playback and delivery.",
        "Build unavailable · no verified publication\n"
        "The footer label v0.2-dev is historical UI text. It does not identify the running build.\n"
        "Health, GPU, tokens and cost not instrumented"
        "\nSaved history and saved research diagnostics unavailable.",
        _CLOSE_NOTE,
    ))
    if len(text.encode("utf8")) > 8192:
        raise diag.LimitError("oversize")
    return text


CREATE_NO_WINDOW = getattr(
    subprocess,
    "CREATE_NO_WINDOW",
    0,
)

GWL_EXSTYLE = -20

WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36

DWMWCP_ROUND = 2

# COLORREF values are encoded as 0x00BBGGRR.
MAIRON_DWM_CAPTION_COLOR = 0x002F1B1A   # #1A1B2F
MAIRON_DWM_TEXT_COLOR = 0x006349D4      # #D44963
MAIRON_DWM_BORDER_COLOR = 0x00573134    # #343157


class _PaintBinding:
    """A style with no cached text, operation, or comparison of colour values."""

    def __init__(self, widget, roles):
        self.widget = weakref.ref(widget)
        self.roles = roles
        self.applied = None
        self.previous = self.next = None

    def paint(self, palette):
        widget = self.widget()
        if widget is None:
            return
        options = {option: palette[role] for option, role in self.roles.items()}
        if hasattr(widget, "_paint_roles"):
            widget._paint_roles(palette, options)
        elif options != self.applied:
            # Avoid invalidating unchanged text, native menus and layout.
            # A failed configure must also invalidate this cache for rollback.
            self.applied = None
            widget.configure(**options)
            self.applied = options


class _ThemePaints:
    """One Tk pass per generation with constant-time registration and removal."""

    def __init__(self, root, palette):
        self.root = root
        self.palette = palette
        self.complete = palette.copy()
        self.head = self.tail = self.cursor = None
        self.generation = self.count = 0
        self.after_id = self.done = None
        self.closed = False
        self.failed_surface = None
        self.restoring = False

    def register(self, widget, roles):
        item = widget._paint_binding = _PaintBinding(widget, roles)
        item.previous = self.tail
        if self.tail is None:
            self.head = item
        else:
            self.tail.next = item
        self.tail = item
        self.count += 1
        widget.bind("<Destroy>", lambda event: self.remove(item)
                    if event.widget is item.widget() else None, add="+")
        item.paint(self.palette)

    def remove(self, item):
        if item is self.cursor:
            self.cursor = item.next
        if item is self.head:
            self.head = item.next
        else:
            item.previous.next = item.next
        if item is self.tail:
            self.tail = item.previous
        else:
            item.next.previous = item.previous
        self.count -= 1
        item.previous = item.next = None

    def cancel(self):
        self.generation += 1
        if self.after_id is not None:
            self.root.after_cancel(self.after_id)
        self.after_id = self.done = self.cursor = None

    def start(self, roles, done):
        if self.closed:
            return
        self.cancel()
        self.restoring = False
        self.failed_surface = None
        self.done = done
        self.palette.update(roles)
        self.cursor = self.head
        self.schedule()

    def schedule(self):
        generation = self.generation
        # A title or layout callback can flush Tk idle work synchronously.
        # Use a timer so that it cannot drain an entire repaint recursively.
        self.after_id = self.root.after(1, lambda: self.step(generation))

    def step(self, generation):
        if self.closed or generation != self.generation:
            return
        self.after_id = None
        deadline = time.monotonic() + 0.004
        for _ in range(32):
            if self.cursor is None or time.monotonic() >= deadline:
                break
            current = self.cursor
            self.cursor = current.next
            try:
                current.paint(self.palette)
            except Exception:
                # This callback has no authority beyond painting one widget.
                if self.closed or generation != self.generation:
                    return
                if not self.restoring:
                    self.failed_surface = type(current.widget()).__name__
                    self.restoring = True
                    self.palette.update(self.complete)
                    self.cursor = self.head
                    break
                # Restore all remaining widgets even if one rejects both palettes.
            if self.closed or generation != self.generation:
                return
        if self.cursor is not None:
            self.schedule()
            return
        callback, self.done = self.done, None
        if not self.restoring:
            self.complete = self.palette.copy()
        callback(not self.restoring)

    def close(self):
        self.closed = True
        self.cancel()


class _DecisionButton(tk.Button):
    """Keep the same decision command and hit area through disabled transitions."""

    def _state_colours(self, palette, options, state):
        if state == "disabled":
            options.update(bg=palette["disabled_bg"], disabledforeground=palette["disabled"],
                           highlightbackground=palette["edge"], relief="sunken", cursor="arrow")
        else:
            options.update(relief="flat", cursor="hand2")
        return options

    def _paint_roles(self, palette, options):
        super().configure(**self._state_colours(palette, options, self["state"]))

    def configure(self, cnf=None, **kwargs):
        if isinstance(cnf, dict):
            kwargs = {**cnf, **kwargs}
            cnf = None
        if cnf is None and "state" in kwargs and hasattr(self, "_paint_binding"):
            palette = self.winfo_toplevel()._theme_paints.palette
            roles = self._paint_binding.roles
            options = {key: palette[role] for key, role in roles.items()}
            options.update(kwargs)
            kwargs = self._state_colours(palette, options, kwargs["state"])
        return super().configure(cnf, **kwargs)

    config = configure


def _skin(widget, **roles):
    """Resolve explicit roles now and on every subsequent palette change."""
    paints = getattr(widget.master.winfo_toplevel() if isinstance(widget, tk.Menu)
                     else widget.winfo_toplevel(), "_theme_paints", None)
    if paints is None:
        return widget
    if isinstance(widget, (tk.Entry, tk.Text)):
        roles.update(selectbackground="selection", selectforeground="selection_text",
                     insertbackground="caret", highlightcolor="focus",
                     highlightbackground=roles["bg"])
        if isinstance(widget, tk.Text):
            roles["inactiveselectbackground"] = "selection"
        widget.configure(highlightthickness=1, takefocus=True)
    elif isinstance(widget, tk.Button):
        roles.update(activebackground="surface_hover", activeforeground="on_hover",
                     disabledforeground="on_accent" if roles["bg"] == "accent" else "disabled",
                     highlightcolor="focus", highlightbackground="surface")
        widget.configure(highlightthickness=2)
    elif isinstance(widget, tk.Menu):
        roles.update(bg="surface", fg="text_primary", disabledforeground="disabled",
                     activebackground="surface_hover", activeforeground="on_hover")
    paints.register(widget, roles)
    return widget


def _foreground(widget, palette, role, **options):
    binding = getattr(widget, "_paint_binding", None)
    if isinstance(binding, _PaintBinding):
        binding.roles["fg"] = role
        binding.applied = None
    widget.config(fg=palette[role], **options)


def _keyboard_action(label, command):
    label.configure(takefocus=True, highlightthickness=2)
    binding = label._paint_binding
    binding.roles.update(highlightcolor="focus", highlightbackground=binding.roles["bg"])
    binding.paint(label.winfo_toplevel()._theme_paints.palette)

    def activate(event):
        command()
        return "break"

    label.bind("<Return>", activate)
    label.bind("<space>", activate)


def _clamp_sidebar_width(
    value,
) -> int:
    try:
        width = int(
            value
        )

    except (TypeError, ValueError):
        width = DEFAULT_SIDEBAR_WIDTH

    return max(
        MIN_SIDEBAR_WIDTH,
        min(
            MAX_SIDEBAR_WIDTH,
            width,
        ),
    )


def _load_sidebar_width(
    path: Path = DESKTOP_UI_STATE_PATH,
) -> int:
    try:
        payload = json.loads(
            path.read_text(
                encoding="utf-8"
            )
        )

    except (
        OSError,
        ValueError,
        TypeError,
    ):
        return DEFAULT_SIDEBAR_WIDTH

    if not isinstance(
        payload,
        dict,
    ):
        return DEFAULT_SIDEBAR_WIDTH

    return _clamp_sidebar_width(
        payload.get(
            "sidebar_width",
            DEFAULT_SIDEBAR_WIDTH,
        )
    )


def _save_sidebar_width(
    width: int,
    path: Path = DESKTOP_UI_STATE_PATH,
) -> None:
    payload = {}

    try:
        existing = json.loads(
            path.read_text(
                encoding="utf-8"
            )
        )

        if isinstance(
            existing,
            dict,
        ):
            payload.update(
                existing
            )

    except (
        OSError,
        ValueError,
        TypeError,
    ):
        pass

    payload[
        "sidebar_width"
    ] = _clamp_sidebar_width(
        width
    )

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    path.write_text(
        json.dumps(
            payload,
            indent=2,
            sort_keys=True,
        ) + "\n",
        encoding="utf-8",
    )


def _pick_font_family(
    root: tk.Tk,
) -> str:
    """
    Prefer the agreed Mairon typefaces when installed, with a native Windows
    fallback so the client remains usable on a clean machine.
    """

    try:
        installed = {
            name.casefold(): name
            for name in tkfont.families(
                root
            )
        }

    except Exception:
        installed = {}

    for candidate in FONT_PREFERENCES:
        value = installed.get(
            candidate.casefold()
        )

        if value:
            return value

    return "Segoe UI"


def _rounded_rectangle(
    canvas: tk.Canvas,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    *,
    radius: int,
    fill: str,
    outline: str,
    width: int = 1,
    tags=None,
):
    """
    Draw a rounded rectangle using native Canvas primitives.
    """

    radius = max(
        1,
        min(
            int(
                radius
            ),
            int(
                (x2 - x1)
                / 2
            ),
            int(
                (y2 - y1)
                / 2
            ),
        ),
    )

    diameter = (
        radius
        * 2
    )

    canvas.create_rectangle(
        x1 + radius,
        y1,
        x2 - radius,
        y2,
        fill=fill,
        outline="",
        tags=(tags, "body") if tags else None,
    )

    canvas.create_rectangle(
        x1,
        y1 + radius,
        x2,
        y2 - radius,
        fill=fill,
        outline="",
        tags=(tags, "body") if tags else None,
    )

    for left, top, start in (
        (
            x1,
            y1,
            90,
        ),
        (
            x2 - diameter,
            y1,
            0,
        ),
        (
            x2 - diameter,
            y2 - diameter,
            270,
        ),
        (
            x1,
            y2 - diameter,
            180,
        ),
    ):
        canvas.create_arc(
            left,
            top,
            left + diameter,
            top + diameter,
            start=start,
            extent=90,
            style="pieslice",
            fill=fill,
            outline="",
            tags=(tags, "body") if tags else None,
        )

    if (
        outline
        and width > 0
    ):
        canvas.create_arc(
            x1,
            y1,
            x1 + diameter,
            y1 + diameter,
            start=90,
            extent=90,
            style="arc",
            outline=outline,
            width=width,
            tags=(tags, "corners") if tags else None,
        )

        canvas.create_arc(
            x2 - diameter,
            y1,
            x2,
            y1 + diameter,
            start=0,
            extent=90,
            style="arc",
            outline=outline,
            width=width,
            tags=(tags, "corners") if tags else None,
        )

        canvas.create_arc(
            x2 - diameter,
            y2 - diameter,
            x2,
            y2,
            start=270,
            extent=90,
            style="arc",
            outline=outline,
            width=width,
            tags=(tags, "corners") if tags else None,
        )

        canvas.create_arc(
            x1,
            y2 - diameter,
            x1 + diameter,
            y2,
            start=180,
            extent=90,
            style="arc",
            outline=outline,
            width=width,
            tags=(tags, "corners") if tags else None,
        )

        canvas.create_line(
            x1 + radius,
            y1,
            x2 - radius,
            y1,
            fill=outline,
            width=width,
            tags=(tags, "edges") if tags else None,
        )

        canvas.create_line(
            x1 + radius,
            y2,
            x2 - radius,
            y2,
            fill=outline,
            width=width,
            tags=(tags, "edges") if tags else None,
        )

        canvas.create_line(
            x1,
            y1 + radius,
            x1,
            y2 - radius,
            fill=outline,
            width=width,
            tags=(tags, "edges") if tags else None,
        )

        canvas.create_line(
            x2,
            y1 + radius,
            x2,
            y2 - radius,
            fill=outline,
            width=width,
            tags=(tags, "edges") if tags else None,
        )


class RoundedPanel(
    tk.Canvas
):
    """
    Rounded visual container with a normal Tk Frame mounted inside it.
    """

    def __init__(
        self,
        parent,
        *,
        height: int,
        fill: str,
        outline: str,
        radius: int,
        padding: int = 1,
    ):
        parent_bg = str(
            parent.cget(
                "bg"
            )
        )

        super().__init__(
            parent,
            height=height,
            bg=parent_bg,
            highlightthickness=0,
            bd=0,
        )

        self._fill = fill
        self._outline = outline
        self._radius = radius
        self._padding = max(
            0,
            int(
                padding
            ),
        )

        self.inner = tk.Frame(
            self,
            bg=fill,
        )

        self._window = (
            self.create_window(
                0,
                0,
                anchor="nw",
                window=self.inner,
            )
        )

        self.bind(
            "<Configure>",
            self._redraw,
        )

    def _redraw(
        self,
        event,
    ):
        width = max(
            2,
            int(
                event.width
            ),
        )

        height = max(
            2,
            int(
                event.height
            ),
        )

        self._paint_shape(width, height)
        inset = (
            self._padding
            + 10
        )

        self.coords(
            self._window,
            inset,
            inset,
        )

        self.itemconfigure(
            self._window,
            width=max(
                1,
                width
                - (
                    inset
                    * 2
                ),
            ),
            height=max(
                1,
                height
                - (
                    inset
                    * 2
                ),
            ),
        )

    def _paint_roles(self, palette, options):
        self._fill, self._outline = options["fill"], options["outline"]
        self.configure(bg=palette["app_bg"])
        self.inner.configure(bg=self._fill)
        self._paint_shape(self.winfo_width(), self.winfo_height())

    def _paint_shape(self, width, height):
        self.delete(
            "rounded_shape"
        )

        _rounded_rectangle(
            self,
            1,
            1,
            width - 2,
            height - 2,
            radius=self._radius,
            fill=self._fill,
            outline=self._outline,
            width=1,
            tags="rounded_shape",
        )

        self.tag_lower(
            "rounded_shape"
        )


class RoundedIconButton(
    tk.Canvas
):
    """
    Small rounded composer/title action button drawn with Canvas so the
    visible hit target and the visual shape are genuinely rounded.
    """

    def __init__(
        self,
        parent,
        *,
        text: str,
        command=None,
        width: int = 44,
        height: int = 44,
        radius: int = 14,
        bg: str,
        fg: str,
        hover_bg: str,
        border: str,
        font_family: str,
        font_size: int = 13,
        enabled: bool = True,
    ):
        parent_bg = str(
            parent.cget(
                "bg"
            )
        )

        super().__init__(
            parent,
            width=width,
            height=height,
            bg=parent_bg,
            highlightthickness=0,
            bd=0,
            cursor=(
                "hand2"
                if enabled
                else "arrow"
            ),
        )

        self._button_text = str(
            text
            or ""
        )

        self._command = command
        self._width = int(
            width
        )
        self._height = int(
            height
        )
        self._radius = int(
            radius
        )

        self._normal_bg = bg
        self._hover_bg = hover_bg
        self._fg = fg
        self._border = border

        self._font = (
            font_family,
            font_size,
            "bold",
        )

        self._enabled = bool(
            enabled
        )

        self.bind(
            "<Enter>",
            self._on_enter,
        )

        self.bind(
            "<Leave>",
            self._on_leave,
        )

        self.bind(
            "<Button-1>",
            self._on_click,
        )

        self._hovering = self._focused = False
        self._palette = resolve_palette()
        self.configure(takefocus=self._enabled)
        self.bind("<FocusIn>", lambda event: self._focus_changed(True))
        self.bind("<FocusOut>", lambda event: self._focus_changed(False))
        self.bind("<space>", self._on_click)
        self.bind("<Return>", self._on_click)
        self._redraw_icon()

    def _focus_changed(self, focused):
        self._focused = focused
        self._redraw_icon()

    def _paint_roles(self, palette, options):
        self._palette = palette
        self.configure(bg=palette["surface"])
        self.set_palette(**options)

    def _redraw_icon(self):
        if not self._enabled:
            self._draw(self._palette["disabled_bg"])
        elif self._hovering:
            self._draw(self._hover_bg)
        else:
            self._draw(self._normal_bg)

    def _draw(
        self,
        fill: str,
    ) -> None:
        self.delete(
            "all"
        )

        _rounded_rectangle(
            self,
            1,
            1,
            self._width - 2,
            self._height - 2,
            radius=self._radius,
            fill=fill,
            outline=self._palette["focus"] if self._focused else self._border,
            width=2 if self._focused else 1,
        )

        glyph = (self._palette["disabled"] if not self._enabled
                 else self._palette["on_hover"] if self._hovering else self._fg)
        if self._focused:
            # The outer stroke contrasts with the parent. The inner stroke
            # remains visible even if the action fill is the focus colour.
            _rounded_rectangle(
                self, 4, 4, self._width - 5, self._height - 5,
                radius=self._radius - 3, fill="", outline=glyph, width=1,
            )

        self.create_text(
            self._width // 2,
            self._height // 2,
            text=self._button_text,
            fill=glyph,
            font=self._font,
        )
        if not self._enabled:
            self.create_line(self._width // 2 - 5, self._height - 6,
                             self._width // 2 + 5, self._height - 6,
                             fill=self._palette["disabled_marker"], width=2)

    def _on_enter(
        self,
        event,
    ) -> None:
        self._hovering = True
        self._redraw_icon()

    def _on_leave(
        self,
        event,
    ) -> None:
        self._hovering = False
        self._redraw_icon()

    def _on_click(
        self,
        event,
    ) -> None:
        if (
            self._enabled
            and callable(
                self._command
            )
        ):
            self._command()

    def set_enabled(
        self,
        enabled: bool,
    ) -> None:
        self._enabled = bool(
            enabled
        )

        self.configure(
            cursor=(
                "hand2"
                if self._enabled
                else "arrow"
            ),
        )

        self.configure(takefocus=self._enabled)
        self._redraw_icon()

    def set_palette(
        self,
        *,
        bg=None,
        fg=None,
        hover_bg=None,
        border=None,
    ) -> None:
        if bg is not None:
            self._normal_bg = str(
                bg
            )

        if fg is not None:
            self._fg = str(
                fg
            )

        if hover_bg is not None:
            self._hover_bg = str(
                hover_bg
            )

        if border is not None:
            self._border = str(
                border
            )

        self._redraw_icon()


class RoundedMessageBubble(
    tk.Canvas
):
    """
    Responsive rounded chat bubble.

    The bubble stores its natural desired width, but clamps itself to the
    currently available chat-row width so long replies cannot disappear under
    the edge of a resized/narrow window.
    """

    def __init__(
        self,
        parent,
        *,
        speaker: str,
        text: str,
        fill: str,
        outline: str,
        speaker_color: str,
        text_color: str,
        font_family: str,
        max_width: int = 650,
        min_width: int = 190,
        radius: int = 18,
    ):
        parent_bg = str(
            parent.cget(
                "bg"
            )
        )

        self._speaker = str(
            speaker
            or ""
        )

        self._message = str(
            text
            or ""
        )

        self._fill = fill
        self._outline = outline
        self._radius = radius
        self._max_width = int(
            max_width
        )
        self._min_width = int(
            min_width
        )

        self._speaker_font = tkfont.Font(
            family=font_family,
            size=9,
            weight="bold",
        )

        self._message_font = tkfont.Font(
            family=font_family,
            size=11,
            weight="normal",
        )

        longest_line = max(
            (
                self._message_font.measure(
                    line
                )
                for line in (
                    self._message.splitlines()
                    or [
                        self._message
                    ]
                )
            ),
            default=0,
        )

        speaker_width = (
            self._speaker_font.measure(
                self._speaker
            )
        )

        content_width = max(
            longest_line,
            speaker_width,
            self._min_width - 34,
        )

        self._desired_width = min(
            self._max_width,
            max(
                self._min_width,
                content_width + 38,
            ),
        )

        super().__init__(
            parent,
            width=self._desired_width,
            height=80,
            bg=parent_bg,
            highlightthickness=0,
            bd=0,
        )

        self._bubble_width = (
            self._desired_width
        )

        self.inner = tk.Frame(
            self,
            bg=fill,
        )

        self._window = (
            self.create_window(
                18,
                14,
                anchor="nw",
                window=self.inner,
                width=max(
                    1,
                    self._bubble_width - 36,
                ),
            )
        )

        self.speaker_label = tk.Label(
            self.inner,
            text=self._speaker,
            bg=fill,
            fg=speaker_color,
            anchor="w",
            justify="left",
            font=self._speaker_font,
        )

        self.speaker_label.pack(
            anchor="w",
            fill="x",
        )

        self.message_text = tk.Text(
            self.inner,
            bg=fill,
            fg=text_color,
            selectbackground=speaker_color,
            selectforeground=text_color,
            wrap="word",
            height=1,
            width=1,
            relief="flat",
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
            cursor="xterm",
            takefocus=True,
            font=self._message_font,
        )

        self.message_text.insert(
            "1.0",
            self._message,
        )

        self.message_text.configure(
            state="disabled"
        )

        # Backward-compatible attribute name for older UI fixtures/helpers.
        self.message_label = (
            self.message_text
        )

        self.message_text.pack(
            anchor="w",
            fill="x",
            pady=(
                5,
                0,
            ),
        )

        self.message_text.bind(
            "<Configure>",
            lambda event: (
                self.after_idle(
                    self._sync_text_height
                )
            ),
        )

        self.message_text.bind(
            "<Button-1>",
            lambda event: (
                self.message_text.focus_set()
            ),
            add="+",
        )

        self.message_text.bind(
            "<Control-c>",
            self._copy_message_selection,
        )

        self.message_text.bind(
            "<Control-C>",
            self._copy_message_selection,
        )

        self.message_text.bind(
            "<Control-a>",
            self._select_all_message_text,
        )

        self.message_text.bind(
            "<Control-A>",
            self._select_all_message_text,
        )

        self.message_text.bind(
            "<Button-3>",
            self._show_message_context_menu,
        )

        self._message_context_menu = tk.Menu(
            self.message_text,
            tearoff=0,
        )
        _skin(self._message_context_menu)

        self._message_context_menu.add_command(
            label="Copy",
            command=self._copy_message_selection,
        )

        self._message_context_menu.add_command(
            label="Select All",
            command=self._select_all_message_text,
        )

        self.inner.bind(
            "<Configure>",
            self._sync_height,
        )

        self.bind(
            "<Configure>",
            self._redraw,
        )

        self.after_idle(
            self._sync_height
        )

    def fit_to_width(
        self,
        available_width: int,
    ) -> None:
        """
        Clamp the bubble to the live row width and reflow its text.
        """

        available = max(
            96,
            int(
                available_width
            )
            - 16,
        )

        new_width = min(
            self._desired_width,
            available,
        )

        new_width = max(
            min(
                self._min_width,
                available,
            ),
            new_width,
        )

        if new_width == self._bubble_width:
            return

        self._bubble_width = (
            new_width
        )

        self.configure(
            width=new_width
        )

        inner_width = max(
            1,
            new_width - 36,
        )

        self.itemconfigure(
            self._window,
            width=inner_width,
        )

        self.after_idle(
            self._sync_text_height
        )

        self.after_idle(
            self._sync_height
        )

    def _message_selection_text(
        self,
    ) -> str:
        """
        Return the current selection from this message only.

        Chat bubbles are deliberately read-only, but Tk's selection tag remains
        available while the Text widget is disabled. Keeping selection lookup in
        one helper makes keyboard and context-menu copy behave identically.
        """

        try:
            return self.message_text.get(
                "sel.first",
                "sel.last",
            )

        except tk.TclError:
            return ""

    def _copy_message_selection(
        self,
        event=None,
    ):
        selected = (
            self._message_selection_text()
        )

        if not selected:
            return "break"

        try:
            self.clipboard_clear()
            self.clipboard_append(
                selected
            )

            # Ensure Windows owns the clipboard contents immediately rather
            # than waiting for another Tk event before another application
            # tries to paste them.
            self.update_idletasks()

        except Exception:
            pass

        return "break"

    def _select_all_message_text(
        self,
        event=None,
    ):
        """
        Select only the focused message body.

        Ctrl+A must never hijack the entire desktop app or select text from
        neighbouring bubbles.
        """

        try:
            self.message_text.focus_set()
            self.message_text.tag_remove(
                "sel",
                "1.0",
                "end",
            )
            self.message_text.tag_add(
                "sel",
                "1.0",
                "end-1c",
            )
        except tk.TclError:
            pass

        return "break"

    def _show_message_context_menu(
        self,
        event,
    ):
        """
        Open the message-local copy menu without making the bubble editable.
        """

        self.message_text.focus_set()

        selected = (
            self._message_selection_text()
        )

        self._message_context_menu.entryconfigure(
            "Copy",
            state=(
                "normal"
                if selected
                else "disabled"
            ),
        )

        try:
            self._message_context_menu.tk_popup(
                event.x_root,
                event.y_root,
            )

        finally:
            try:
                self._message_context_menu.grab_release()
            except tk.TclError:
                pass

        return "break"

    def _sync_text_height(
        self,
    ) -> None:
        try:
            # This already runs at idle after the text widget is resized.
            # Pumping idle work here recursively enters every other bubble.
            count = self.message_text.count(
                "1.0",
                "end-1c",
                "displaylines",
            )

            # Tk's ``Text.count(..., "displaylines")`` reports the number
            # of display-line *boundaries crossed* between the two indices,
            # not the number of occupied display lines.  A message that wraps
            # across five visual lines therefore reports four transitions.
            # Add the starting line back so the read-only widget never clips
            # its final wrapped line.
            display_lines = (
                int(
                    count[
                        0
                    ]
                )
                + 1
                if count
                else 1
            )

        except Exception:
            display_lines = max(
                1,
                self._message.count(
                    "\n"
                )
                + 1,
            )

        display_lines = max(
            1,
            display_lines,
        )

        try:
            current_height = int(
                self.message_text.cget(
                    "height"
                )
            )

        except Exception:
            current_height = 1

        if current_height != display_lines:
            self.message_text.configure(
                height=display_lines
            )

        self.after_idle(
            self._sync_height
        )

    def _sync_height(
        self,
        event=None,
    ) -> None:
        # A later geometry negotiation emits its own Configure event.
        # Read the current requested height without nesting the Tk event loop.
        requested = (
            self.inner.winfo_reqheight()
            + 28
        )

        if int(
            float(
                self.cget(
                    "height"
                )
            )
        ) != requested:
            self.configure(
                height=requested
            )

        self._redraw()

    def _paint_roles(self, palette, options):
        fill, outline = options["fill"], options["outline"]
        body = (fill, options["speaker_color"], options["text_color"],
                palette["selection"], palette["selection_text"], palette["caret"],
                palette["focus"], palette["app_bg"])
        # An outline edit should not trigger a new text layout for every row.
        if body != getattr(self, "_body_colours", None):
            self._body_colours = None
            self.configure(bg=palette["app_bg"])
            self.inner.configure(bg=fill)
            self.speaker_label.configure(bg=fill, fg=options["speaker_color"])
            self.message_text.configure(
                bg=fill, fg=options["text_color"], selectbackground=palette["selection"],
                selectforeground=palette["selection_text"], insertbackground=palette["caret"],
                inactiveselectbackground=palette["selection"], highlightbackground=fill,
                highlightcolor=palette["focus"], highlightthickness=1,
            )
            self._body_colours = body
        # Geometry owns shape construction. A palette update only changes
        # colours on the existing canvas items, preserving their z-order.
        if fill != self._fill:
            self.itemconfigure("body", fill=fill)
            self._fill = fill
        if outline != self._outline:
            previous = self._outline
            try:
                self.itemconfigure("corners", outline=outline)
                self.itemconfigure("edges", fill=outline)
            except tk.TclError:
                self.itemconfigure("corners", outline=previous)
                self.itemconfigure("edges", fill=previous)
                raise
            self._outline = outline

    def _redraw(
        self,
        event=None,
    ) -> None:
        width = max(
            2,
            int(
                self.winfo_width()
                or self._bubble_width
            ),
        )

        height = max(
            2,
            int(
                self.winfo_height()
            ),
        )

        self.delete(
            "bubble_shape"
        )

        _rounded_rectangle(
            self,
            1,
            1,
            width - 2,
            height - 2,
            radius=self._radius,
            fill=self._fill,
            outline=self._outline,
            width=1,
            tags="bubble_shape",
        )

        self.tag_lower(
            "bubble_shape"
        )


class ThemedScrollbar(
    tk.Canvas
):
    """
    Minimal Mairon vertical scrollbar.

    Tk's native Windows scrollbar ignores most dark-theme colour options, so
    this small Canvas control owns its own track/thumb rendering and forwards
    drag position to the conversation Canvas.
    """

    def __init__(
        self,
        parent,
        *,
        command,
        theme: dict,
        width: int = 12,
    ):
        super().__init__(
            parent,
            width=width,
            bg=theme[
                "app_bg"
            ],
            highlightthickness=0,
            bd=0,
            cursor="hand2",
        )

        self.command = command
        if "thumb" not in theme:
            theme = resolve_palette(theme)
        self.theme = theme
        self._first = 0.0
        self._last = 1.0
        self._drag_offset = 0.0
        self._hovering = False

        self.bind(
            "<Configure>",
            self._redraw,
        )

        self.bind(
            "<Enter>",
            self._on_enter,
        )

        self.bind(
            "<Leave>",
            self._on_leave,
        )

        self.bind(
            "<Button-1>",
            self._on_press,
        )

        self.bind(
            "<B1-Motion>",
            self._on_drag,
        )
        _skin(self, bg="app_bg")

    def _paint_roles(self, palette, options):
        self.configure(**options)
        self._redraw()

    def set(
        self,
        first,
        last,
    ) -> None:
        try:
            self._first = max(
                0.0,
                min(
                    1.0,
                    float(
                        first
                    ),
                ),
            )

            self._last = max(
                self._first,
                min(
                    1.0,
                    float(
                        last
                    ),
                ),
            )

        except Exception:
            self._first = 0.0
            self._last = 1.0

        self._redraw()

    def _geometry(
        self,
    ):
        height = max(
            1,
            int(
                self.winfo_height()
            ),
        )

        width = max(
            1,
            int(
                self.winfo_width()
            ),
        )

        pad_y = 6
        track_height = max(
            1,
            height - (
                pad_y
                * 2
            ),
        )

        visible_fraction = max(
            0.0,
            min(
                1.0,
                self._last
                - self._first,
            ),
        )

        thumb_height = max(
            34,
            int(
                track_height
                * visible_fraction
            ),
        )

        thumb_height = min(
            track_height,
            thumb_height,
        )

        movable = max(
            0,
            track_height
            - thumb_height,
        )

        denominator = max(
            1e-9,
            1.0
            - visible_fraction,
        )

        relative = (
            self._first
            / denominator
            if movable > 0
            else 0.0
        )

        top = (
            pad_y
            + int(
                movable
                * max(
                    0.0,
                    min(
                        1.0,
                        relative
                    ),
                )
            )
        )

        bottom = (
            top
            + thumb_height
        )

        return {
            "width": width,
            "height": height,
            "pad_y": pad_y,
            "track_height": track_height,
            "thumb_height": thumb_height,
            "movable": movable,
            "top": top,
            "bottom": bottom,
            "visible_fraction": visible_fraction,
        }

    def _redraw(
        self,
        event=None,
    ) -> None:
        self.delete(
            "all"
        )

        geo = (
            self._geometry()
        )

        width = geo[
            "width"
        ]

        height = geo[
            "height"
        ]

        track_x = max(
            3,
            width // 2
            - 2,
        )

        self.create_rectangle(
            track_x,
            6,
            track_x + 3,
            max(
                6,
                height - 6,
            ),
            fill=self.theme[
                "surface"
            ],
            outline="",
        )

        # Hide the thumb when the entire conversation already fits.
        if geo[
            "visible_fraction"
        ] >= 0.999:
            return

        fill = self.theme["text_primary"] if self._hovering else self.theme["thumb"]

        _rounded_rectangle(
            self,
            2,
            geo[
                "top"
            ],
            max(
                4,
                width - 2,
            ),
            geo[
                "bottom"
            ],
            radius=5,
            fill=fill,
            outline="",
            width=0,
        )

    def _on_enter(
        self,
        event,
    ) -> None:
        self._hovering = True
        self._redraw()

    def _on_leave(
        self,
        event,
    ) -> None:
        self._hovering = False
        self._redraw()

    def _on_press(
        self,
        event,
    ) -> None:
        geo = (
            self._geometry()
        )

        if geo[
            "visible_fraction"
        ] >= 0.999:
            return

        y = float(
            event.y
        )

        if (
            geo[
                "top"
            ]
            <= y
            <= geo[
                "bottom"
            ]
        ):
            self._drag_offset = (
                y
                - geo[
                    "top"
                ]
            )

        else:
            self._drag_offset = (
                geo[
                    "thumb_height"
                ]
                / 2
            )

            self._move_thumb_to(
                y
            )

    def _on_drag(
        self,
        event,
    ) -> None:
        self._move_thumb_to(
            float(
                event.y
            )
        )

    def _move_thumb_to(
        self,
        y: float,
    ) -> None:
        geo = (
            self._geometry()
        )

        movable = geo[
            "movable"
        ]

        if movable <= 0:
            return

        desired_top = (
            y
            - self._drag_offset
        )

        desired_top = max(
            geo[
                "pad_y"
            ],
            min(
                geo[
                    "pad_y"
                ]
                + movable,
                desired_top,
            ),
        )

        fraction = (
            (
                desired_top
                - geo[
                    "pad_y"
                ]
            )
            / movable
        )

        scroll_fraction = (
            fraction
            * max(
                0.0,
                1.0
                - geo[
                    "visible_fraction"
                ],
            )
        )

        try:
            self.command(
                scroll_fraction
            )

        except Exception:
            pass


class ScrollableChat(
    tk.Frame
):
    """
    Scrollable message surface built from real widgets.

    Mouse-wheel handling is filtered by pointer position rather than relying
    on the bare Canvas to receive events. This means scrolling still works
    while the pointer is over a message bubble or one of its child labels.
    """

    def __init__(
        self,
        parent,
        *,
        theme: dict,
        font_family: str,
    ):
        super().__init__(
            parent,
            bg=theme[
                "app_bg"
            ],
        )

        self.theme = theme if "thumb" in theme else resolve_palette(theme)
        _skin(self, bg="app_bg")
        self.font_family = (
            font_family
        )

        self._stick_to_bottom = True

        self.canvas = tk.Canvas(
            self,
            highlightthickness=0,
            bd=0,
            yscrollincrement=32,
        )
        _skin(self.canvas, bg="app_bg")

        self.canvas.pack(
            side="left",
            fill="both",
            expand=True,
        )

        self.scrollbar = ThemedScrollbar(
            self,
            command=(
                self.canvas.yview_moveto
            ),
            theme=theme,
            width=12,
        )

        self.scrollbar.pack(
            side="right",
            fill="y",
            padx=(
                6,
                0,
            ),
        )

        self.canvas.configure(
            yscrollcommand=(
                self.scrollbar.set
            )
        )

        self.inner = tk.Frame(
            self.canvas,
        )
        _skin(self.inner, bg="app_bg")

        self._window = (
            self.canvas.create_window(
                0,
                0,
                anchor="nw",
                window=self.inner,
            )
        )

        self.inner.bind(
            "<Configure>",
            self._on_inner_configure,
        )

        self.canvas.bind(
            "<Configure>",
            self._on_canvas_configure,
        )

        # Bind once at the application level, then filter by pointer position.
        # Message bubbles are child widgets, so Canvas-only bindings do not see
        # wheel events while the pointer is over the actual conversation.
        self.bind_all(
            "<MouseWheel>",
            self._on_mousewheel,
            add="+",
        )

    def _on_inner_configure(
        self,
        event=None,
    ) -> None:
        self.canvas.configure(
            scrollregion=(
                self.canvas.bbox(
                    "all"
                )
            ),
        )


    def _on_canvas_configure(
        self,
        event,
    ) -> None:
        self.canvas.itemconfigure(
            self._window,
            width=max(
                1,
                int(
                    event.width
                ),
            ),
        )

    def _pointer_is_over_chat(
        self,
    ) -> bool:
        try:
            x, y = (
                self.winfo_pointerxy()
            )

            widget = (
                self.winfo_containing(
                    x,
                    y,
                )
            )

            while widget is not None:
                if widget is self:
                    return True

                widget = getattr(
                    widget,
                    "master",
                    None,
                )

        except Exception:
            return False

        return False

    def _on_mousewheel(
        self,
        event,
    ) -> None:
        if not self._pointer_is_over_chat():
            return

        delta = int(
            event.delta
            or 0
        )

        if delta == 0:
            return

        steps = int(
            -1
            * (
                delta
                / 120
            )
        )

        if steps == 0:
            steps = (
                -1
                if delta > 0
                else 1
            )

        # Disable sticky follow before moving upward. Previously this flag was
        # updated only after the scroll, which let pending geometry/configure
        # work snap the conversation straight back to the bottom.
        if steps < 0:
            self._stick_to_bottom = False

        self.canvas.yview_scroll(
            steps,
            "units",
        )

        self._update_stick_to_bottom()

    def _update_stick_to_bottom(
        self,
    ) -> None:
        try:
            _, end = (
                self.canvas.yview()
            )

            self._stick_to_bottom = (
                float(
                    end
                )
                >= 0.995
            )

        except Exception:
            self._stick_to_bottom = True

    def scroll_to_bottom(
        self,
    ) -> None:
        self.canvas.update_idletasks()

        self.canvas.yview_moveto(
            1.0
        )

        self._stick_to_bottom = True

    def clear_messages(
        self,
    ) -> None:
        for child in self.inner.winfo_children():
            try:
                child.destroy()
            except Exception:
                pass

        self.canvas.configure(
            scrollregion=(0, 0, 0, 0)
        )
        self.canvas.yview_moveto(
            0.0
        )
        self._stick_to_bottom = True

    def add_message(
        self,
        *,
        role: str,
        text: str,
    ) -> None:
        role_value = str(
            role
            or ""
        ).strip().lower()

        message = str(
            text
            or ""
        )

        # A newly submitted user message should always become visible.
        # Mairon's answer also stays visible unless Oliver deliberately scrolls
        # upward while it is arriving.
        should_follow_new_message = (
            self._stick_to_bottom
            or role_value == "user"
        )

        row = tk.Frame(
            self.inner,
        )
        _skin(row, bg="app_bg")

        row.pack(
            fill="x",
            padx=8,
            pady=7,
        )

        if role_value == "system":
            label = tk.Label(
                row,
                text=message,
                justify="left",
                anchor="w",
                wraplength=700,
                font=(
                    self.font_family,
                    9,
                ),
            )
            _skin(label, bg="app_bg", fg="muted")
            row.bind("<Configure>", lambda event: label.configure(
                wraplength=max(24, min(700, event.width - 18))
            ))

            label.pack(
                anchor="w",
                padx=6,
            )

            if should_follow_new_message:
                self.after_idle(
                    self.scroll_to_bottom
                )

            return

        if role_value == "user":
            bubble = RoundedMessageBubble(
                row,
                speaker="You",
                text=message,
                fill=self.theme[
                    "surface_hover"
                ],
                outline=self.theme[
                    "border"
                ],
                speaker_color=self.theme[
                    "secondary"
                ],
                text_color=self.theme[
                    "text_primary"
                ],
                font_family=(
                    self.font_family
                ),
                max_width=610,
                min_width=180,
                radius=18,
            )
            _skin(bubble, fill="surface_hover", outline="border", speaker_color="secondary", text_color="text_primary")

            bubble.pack(
                side="right",
                anchor="e",
            )

            row.bind(
                "<Configure>",
                lambda event, item=bubble: (
                    item.fit_to_width(
                        event.width
                    )
                ),
            )

            row.after_idle(
                lambda item=bubble, container=row: (
                    item.fit_to_width(
                        container.winfo_width()
                    )
                )
            )

        else:
            bubble = RoundedMessageBubble(
                row,
                speaker="Mairon",
                text=message,
                fill=self.theme[
                    "surface"
                ],
                outline=self.theme[
                    "border"
                ],
                speaker_color=self.theme[
                    "accent_text"
                ],
                text_color=self.theme[
                    "text_primary"
                ],
                font_family=(
                    self.font_family
                ),
                max_width=690,
                min_width=210,
                radius=18,
            )
            _skin(bubble, fill="surface", outline="border", speaker_color="accent_text", text_color="text_primary")

            bubble.pack(
                side="left",
                anchor="w",
            )

            row.bind(
                "<Configure>",
                lambda event, item=bubble: (
                    item.fit_to_width(
                        event.width
                    )
                ),
            )

            row.after_idle(
                lambda item=bubble, container=row: (
                    item.fit_to_width(
                        container.winfo_width()
                    )
                )
            )

        if should_follow_new_message:
            self.after_idle(
                self.scroll_to_bottom
            )


class DesktopAgentProcessManager:
    """
    Reuse an existing Desktop Agent or quietly start one owned by this app.
    """

    def __init__(
        self,
    ):
        self.process = None
        self.started_by_app = False

    def is_available(
        self,
        timeout: float = 0.5,
    ) -> bool:
        result = ping_desktop_agent(
            timeout=timeout,
        )

        return bool(
            isinstance(
                result,
                dict,
            )
            and result.get(
                "success"
            )
            is True
        )

    def ensure_running(
        self,
    ) -> bool:
        if self.is_available():
            return True

        if not AGENT_SCRIPT.is_file():
            return False

        creationflags = (
            CREATE_NO_WINDOW
            if os.name == "nt"
            else 0
        )

        try:
            self.process = subprocess.Popen(
                [
                    sys.executable,
                    str(
                        AGENT_SCRIPT
                    ),
                ],
                cwd=str(
                    PROJECT_ROOT
                ),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )

            self.started_by_app = True

        except Exception:
            self.process = None
            self.started_by_app = False

            return False

        deadline = (
            time.monotonic()
            + 5.0
        )

        while (
            time.monotonic()
            < deadline
        ):
            if self.is_available(
                timeout=0.35
            ):
                return True

            if (
                self.process
                is not None
                and self.process.poll()
                is not None
            ):
                break

            time.sleep(
                0.15
            )

        return False

    def stop_if_owned(
        self,
    ) -> None:
        process = (
            self.process
        )

        if (
            not self.started_by_app
            or process is None
            or process.poll()
            is not None
        ):
            return

        try:
            process.terminate()

            process.wait(
                timeout=2.0
            )

        except Exception:
            try:
                process.kill()

            except Exception:
                pass


class MaironDesktopApp:

    def __init__(
        self,
        root: tk.Tk,
        *,
        initial_destination: str = "chat",
    ):
        self.root = root
        self._initial_destination = initial_destination
        self.theme_controller = ThemeController(root, self._preview_theme)
        self.theme = dict(self.theme_controller.roles)

        self.font_family = (
            _pick_font_family(
                root
            )
        )

        self.root.title(
            "MAIRON"
        )

        self.root.geometry(
            "1120x760"
        )

        self.root.minsize(
            860,
            600,
        )

        self.root.configure(
            bg=self.theme[
                "app_bg"
            ]
        )

        self.root.protocol(
            "WM_DELETE_WINDOW",
            self._on_close,
        )

        # Phase 10.4.6 deliberately keeps the real native Windows title bar.
        # Windows therefore owns dragging, snapping, minimize/restore animation,
        # taskbar interaction, Alt+Tab, and close behaviour. We only theme the
        # native non-client area to match Mairon's palette.
        self.native_windows_chrome = (
            os.name == "nt"
        )

        self.agent_manager = (
            DesktopAgentProcessManager()
        )

        self.events = queue.Queue()

        self.application = None
        self.busy = False
        self.pending_approval = False
        self.voice_recording = False
        self.speaking = False

        self.current_session_id = None

        self.voice_runtime = VoiceRuntime(
            event_sink=(
                lambda message: (
                    self.events.put(
                        (
                            "voice_status",
                            message,
                        )
                    )
                )
            )
        )

        self.thinking_visible = False
        self.thinking_step = 0
        self.thinking_after_id = None
        self._research_delivery_after_id = None

        self.sidebar_width = (
            _load_sidebar_width()
        )
        self._sidebar_width_save_after_id = None
        self._sidebar_restore_after_id = None

        self._init_diagnostics()
        self._build_ui()
        self.theme_controller.cancel_paint = self.theme_paints.cancel
        self.centre.start()

        if self.native_windows_chrome:
            self.root.bind(
                "<Map>",
                self._on_window_map,
                add="+",
            )

            self._schedule_chrome(80, self._apply_windows_titlebar_theme)

        self._append_system_message(
            "Starting Mairon..."
        )

        self._set_status(
            "Starting",
            "warning_text",
        )

        self._agent_check_pending = True
        self._fit_footer()
        threading.Thread(
            target=self._bootstrap,
            daemon=True,
        ).start()

        self.root.after(
            75,
            self._poll_events,
        )

    # --------------------------------------------------
    # UI construction
    # --------------------------------------------------

    def _build_ui(
        self,
    ) -> None:
        self.theme.update(resolve_palette(self.theme))
        self.theme_paints = self.root._theme_paints = _ThemePaints(self.root, self.theme)
        self.native_theme_results = {}
        self._chrome_after = None
        _skin(self.root, bg="app_bg")
        self.root.grid_rowconfigure(
            0,
            weight=1,
        )

        self.root.grid_columnconfigure(
            0,
            weight=1,
        )

        self._build_body()

        self._chat_inspector = self.diagnostics_visible
        self._route = None
        self._switching = False
        self._mounted_page = None
        self.centre = ControlCentre(
            self.sidebar, self.main_area, skin=_skin, scrollbar=ThemedScrollbar,
            font=self.font_family, transition=self._change_route,
            refresh=self._render_diagnostics_panel, open_editor=self._open_themes,
            approval_focus=self._focus_approval,
            initial_destination=getattr(self, "_initial_destination", "chat"),
        )
        self._change_route()
        if hasattr(self, "theme_controller"):
            self._theme_status()
        self.root.bind("<Unmap>", self._root_visibility, add="+")
        self.root.bind("<Map>", self._root_visibility, add="+")

    def _focus_approval(self):
        if self.pending_approval and self.approval_view.winfo_viewable():
            self.approval_view.focus_set()

    def _chat_active(self):
        return getattr(self, "_route", None) in (None, "chat")

    def _focus_composer(self):
        if not self._chat_active():
            return
        if hasattr(self, "centre"):
            if not self.input.winfo_viewable():
                return
            focus = self.root.focus_get()
            if focus not in (None, self.root, self.input, self.send_button, self.voice_button):
                return
        self.input.focus_set()

    def _sync_activity(self):
        if hasattr(self, "centre"):
            # The header cue is optional. It has no role in presenting or
            # resolving the actual decision in the persistent approval panel.
            try:
                self.centre.set_activity(self.voice_recording, self.pending_approval)
            except tk.TclError:
                # A damaged cue must not keep a stale action on screen.
                for cue in (self.centre.approval, self.centre.microphone):
                    try:
                        cue.grid_remove()
                    except tk.TclError:
                        pass

    def _root_visibility(self, event):
        if event.widget is self.root and not self._switching and not self._closing_diagnostics:
            visible = bool(self.root.winfo_ismapped())
            if self._unmapped == visible:
                self._panel_mapped(visible)

    def _change_route(self):
        centre = self.centre
        rail = self.history_body if centre.history_visible else centre.rail
        other = centre.rail if centre.history_visible else self.history_body
        if other.winfo_manager():
            other.pack_forget()
        if not rail.winfo_manager():
            rail.pack(side="top", fill="both", expand=True)
        if self._route != centre.destination:
            self._switching = True
            try:
                self._place_destination(centre)
            finally:
                self._switching = False
        focus = self.root.focus_get()
        if focus is not None and focus.winfo_toplevel() is self.root:
            # A hidden widget must not continue receiving Return or Space.
            part = focus
            while part is not self.root:
                if not part.winfo_manager():
                    self.root.focus_set()
                    break
                part = part.master

    def _place_destination(self, centre):
        old = self._route
        deadline = self._deadline if self._can_display() else None
        self._cancel_projection()
        self._clear_targets()
        self._route = centre.destination
        chat = self._chat_active()
        self.diagnostics_visible = self._route == "diagnostics" or (chat and self._chat_inspector)
        if self._mounted_page is not None:
            self._mounted_page.grid_remove()
        self._mounted_page = centre.page
        if old == "diagnostics" or self.diagnostics_panel.winfo_manager():
            self.diagnostics_panel.grid_remove()
        for widget in (self.chat_header, self.chat, self.composer_shell):
            if chat:
                widget.grid()
            else:
                widget.grid_remove()
        if chat:
            centre.header.grid_remove()
            if self._chat_inspector:
                self.diagnostics_panel.grid(row=1, column=1, columnspan=1, sticky="ns",
                                            padx=(0, 30), pady=(0, 8))
        else:
            centre.header.grid(row=0, column=0, columnspan=2, sticky="ew", padx=14, pady=(9, 5))
            if self._route == "diagnostics":
                self.diagnostics_panel.grid(row=1, column=0, columnspan=2, sticky="nsew",
                                            padx=14, pady=(0, 10))
            else:
                centre.page.grid(row=1, column=0, columnspan=2, sticky="nsew", padx=14, pady=(0, 10))
        self._sync_activity()
        self._indicator()
        if self._can_display():
            self._deadline = deadline
            self._render_diagnostics_panel()

    def _indicator(self):
        state = getattr(self, "diagnostics_toggle_state_label", None)
        if state is not None:
            _foreground(state, self.theme, "accent_text" if self.diagnostics_visible else "muted",
                        text="on" if self.diagnostics_visible else "off")


    def _build_body(
        self,
    ) -> None:
        body = tk.Frame(
            self.root,
        )
        _skin(body, bg="app_bg")

        body.grid(
            row=0,
            column=0,
            sticky="nsew",
        )

        self.body = body

        body.grid_rowconfigure(
            0,
            weight=1,
        )
        body.grid_columnconfigure(
            0,
            weight=1,
        )

        panes = tk.PanedWindow(
            body,
            orient=tk.HORIZONTAL,
            bd=0,
            borderwidth=0,
            relief="flat",
            sashwidth=SIDEBAR_SPLITTER_WIDTH,
            sashpad=0,
            sashrelief="flat",
            sashcursor="sb_h_double_arrow",
            showhandle=False,
            opaqueresize=False,
            proxybackground=self.theme[
                "focus"
            ],
            proxyborderwidth=0,
            proxyrelief="flat",
        )
        _skin(panes, bg="app_bg", proxybackground="focus")
        panes.grid(
            row=0,
            column=0,
            sticky="nsew",
        )

        self.sidebar_panes = panes

        self._build_sidebar(
            panes,
            manage_geometry=False,
        )
        self._build_main_area(
            panes,
            manage_geometry=False,
        )

        panes.add(
            self.sidebar,
            minsize=MIN_SIDEBAR_WIDTH,
            width=self.sidebar_width,
            sticky="nsew",
        )
        panes.add(
            self.main_area,
            minsize=360,
            sticky="nsew",
        )

        panes.bind(
            "<ButtonRelease-1>",
            self._on_sidebar_sash_release,
            add="+",
        )
        panes.bind(
            "<Double-Button-1>",
            self._on_sidebar_sash_double_click,
            add="+",
        )

        self._sidebar_restore_after_id = self.root.after_idle(
            self._restore_sidebar_sash
        )

    def _build_sidebar(
        self,
        parent,
        *,
        manage_geometry: bool = True,
    ) -> None:
        sidebar = tk.Frame(
            parent,
            width=self.sidebar_width,
        )
        _skin(sidebar, bg="surface")

        self.sidebar = sidebar

        # Large Tk fonts share the same 600 px minimum client height.
        # Reclaim vertical padding for history without reducing hit targets.
        compact = sidebar.winfo_fpixels("1i") > 110
        self._compact_sidebar = compact
        self._startup_failed = False

        if manage_geometry:
            sidebar.grid(
                row=0,
                column=0,
                sticky="nsw",
            )

        sidebar.grid_propagate(
            False
        )

        # Keep system controls permanently reachable at ordinary/small window
        # heights. The chat-history viewport is the flexible middle region;
        # when vertical space gets tight it shrinks before footer controls do.
        sidebar_footer = tk.Frame(
            sidebar,
        )
        _skin(sidebar_footer, bg="surface")
        sidebar_footer.pack(
            side="bottom",
            fill="x",
        )
        self.sidebar_footer = sidebar_footer

        self.history_body = _skin(tk.Frame(sidebar), bg="surface")
        sidebar = self.history_body
        heading = tk.Frame(
            sidebar,
        )
        _skin(heading, bg="surface")

        heading.pack(
            fill="x",
            padx=5 if compact else 10,
            pady=(2, 1) if compact else (10, 6),
        )

        _skin(tk.Label(
            heading,
            text="M",
            width=2,
            height=1,
            font=(
                self.font_family,
                13,
                "bold",
            ),
        ), bg="accent", fg="on_accent").pack(
            side="left",
        )

        brand_text = tk.Frame(
            heading,
        )
        _skin(brand_text, bg="surface")

        brand_text.pack(
            side="left",
            padx=4 if compact else 10,
        )

        _skin(tk.Label(
            brand_text,
            text="Mairon",
            font=(
                self.font_family,
                11 if compact else 13,
                "bold",
            ),
        ), bg="surface", fg="text_primary").pack(
            anchor="w"
        )

        _skin(tk.Label(
            brand_text,
            text="Personal AI",
            font=(
                self.font_family,
                8,
            ),
        ), bg="surface", fg="muted").pack(
            anchor="w"
        )

        _skin(tk.Label(
            sidebar,
            text="WORKSPACE",
            font=(
                self.font_family,
                9,
                "bold",
            ),
        ), bg="surface", fg="muted").pack(
            anchor="w",
            padx=12,
            pady=(1, 1) if compact else (6, 4),
        )

        self._sidebar_item(
            sidebar,
            "＋  New Chat",
            command=lambda: self._new_chat() if self.centre.history_visible else None,
        )

        self.sections_button = self._sidebar_item(
            sidebar,
            "‹  All sections",
            command=lambda: self.centre.show_sections(),
            selected=True,
        )

        _skin(tk.Label(
            sidebar,
            text="CHATS",
            font=(
                self.font_family,
                9,
                "bold",
            ),
        ), bg="surface", fg="muted").pack(
            anchor="w",
            padx=12,
            pady=(1, 1) if compact else (6, 4),
        )

        self._history_search_placeholder = "Search chats..."
        self._history_search_placeholder_active = True

        self.history_search_var = tk.StringVar(
            value=self._history_search_placeholder
        )

        search_shell = tk.Frame(
            sidebar,
            highlightthickness=1,
        )
        _skin(search_shell, bg="surface_hover", highlightbackground="edge")


        search_shell.pack(
            fill="x",
            padx=6,
            pady=(0, 2 if compact else 8),
        )

        _skin(tk.Label(
            search_shell,
            text="⌕",
            font=(
                self.font_family,
                11,
            ),
        ), bg="surface_hover", fg="muted").pack(
            side="left",
            padx=(
                8,
                4,
            ),
        )

        self.history_search_entry = tk.Entry(
            search_shell,
            exportselection=False,
            textvariable=self.history_search_var,
            relief="flat",
            bd=0,
            highlightthickness=0,
            font=(
                self.font_family,
                8 if compact else 9,
            ),
        )
        _skin(self.history_search_entry, bg="surface_hover", fg="muted")

        self.history_search_entry.pack(
            side="left",
            fill="x",
            expand=True,
            padx=(
                0,
                8,
            ),
            pady=3 if compact else 7,
        )

        self.history_search_entry.bind(
            "<FocusIn>",
            self._on_history_search_focus_in,
        )

        self.history_search_entry.bind(
            "<FocusOut>",
            self._on_history_search_focus_out,
        )

        history_viewport = tk.Frame(
            sidebar,
        )
        _skin(history_viewport, bg="surface")

        history_viewport.pack(
            fill="both",
            expand=True,
            pady=(0, 2 if compact else 6),
        )

        self.recent_chats_canvas = tk.Canvas(
            history_viewport,
            bd=0,
            highlightthickness=0,
            relief="flat",
        )
        _skin(self.recent_chats_canvas, bg="surface")



        self.recent_chats_scrollbar = ThemedScrollbar(
            history_viewport,
            command=(
                self.recent_chats_canvas.yview_moveto
            ),
            theme=self.theme,
            width=9,
        )

        self.recent_chats_scrollbar.pack(
            side="right",
            fill="y",
            padx=(
                0,
                4,
            ),
        )
        self.recent_chats_canvas.pack(side="left", fill="both", expand=True)

        self.recent_chats_canvas.configure(
            yscrollcommand=(
                self.recent_chats_scrollbar.set
            )
        )

        self.recent_chats_frame = tk.Frame(
            self.recent_chats_canvas,
        )
        _skin(self.recent_chats_frame, bg="surface")

        self._recent_chats_window = (
            self.recent_chats_canvas.create_window(
                0,
                0,
                anchor="nw",
                window=self.recent_chats_frame,
            )
        )

        self.recent_chats_frame.bind(
            "<Configure>",
            self._on_recent_chats_frame_configure,
        )

        self.recent_chats_canvas.bind(
            "<Configure>",
            self._on_recent_chats_canvas_configure,
        )

        self.root.bind_all(
            "<MouseWheel>",
            self._on_recent_chats_mousewheel,
            add="+",
        )

        self._history_search_after_id = None

        self.history_search_var.trace_add(
            "write",
            self._on_history_search_changed,
        )

        self._sidebar_item(
            sidebar_footer,
            "▣  Files",
            suffix="soon",
        )

        _skin(tk.Label(
            sidebar_footer,
            text="SYSTEM",
            font=(
                self.font_family,
                9,
                "bold",
            ),
        ), bg="surface", fg="muted").pack(
            anchor="w",
            padx=20,
            pady=(0, 2 if compact else 6),
        )

        self.agent_label = tk.Label(
            sidebar_footer,
            text="●  Agent startup: unknown",
            font=(
                self.font_family,
                8 if compact else 9,
            ),
            anchor="w",
        )
        _skin(self.agent_label, bg="surface", fg="muted")

        self.agent_label.pack(
            fill="x",
            padx=10,
            pady=1 if compact else 4,
        )

        self.model_label = tk.Label(
            sidebar_footer,
            text="Local model: starting",
            font=(
                self.font_family,
                8 if compact else 9,
            ),
            anchor="w",
            justify="left",
            wraplength=180,
        )
        _skin(self.model_label, bg="surface", fg="muted")

        self.model_label.pack(
            fill="x",
            padx=10,
            pady=(1, 1) if compact else (2, 5),
        )

        def fit_status(event):
            width = max(64, event.width - 22)
            self.agent_label.configure(wraplength=width)
            self.model_label.configure(wraplength=width)
            self._fit_footer()

        self.sidebar.bind("<Configure>", fit_status, add="+")

        self._build_diagnostics_toggle(
            sidebar_footer
        )

        self.themes_button = self._sidebar_item(
            sidebar_footer,
            "⚙  Themes",
            command=self._open_themes,
        )

        self.theme_notice = _skin(tk.Label(
            sidebar_footer, anchor="w", font=(self.font_family, 8),
        ), bg="surface", fg="warning_text")

        _skin(tk.Label(
            sidebar_footer,
            text="v0.2-dev",
            font=(
                self.font_family,
                7,
            ),
        ), bg="surface", fg="muted").pack(
            anchor="w",
            padx=14,
            pady=(1, 1) if compact else (3, 5),
        )
        if hasattr(self, "theme_controller"):
            self.theme_controller.on_status = self._theme_status
            self._theme_status()

    def _fit_footer(self):
        # Keep the complete published observations in Overview at every width.
        # On a narrow rail reserve space for one full history entry and its heading.
        if not hasattr(self, "sidebar"):
            return
        narrow = self.sidebar.winfo_width() < (255 if self._compact_sidebar else 190)
        agent_result = self._agent_sample[0] if self._agent_sample else None
        config = self._config_sample if self.application is self._config_owner else None
        if agent_result is None:
            role = "muted"
            if self._agent_check_pending and self.application is None and not self._startup_failed:
                agent = "Checking Agent" if narrow else "●  Desktop Agent: checking"
            else:
                agent = "Agent unknown" if narrow else "●  Agent startup: unknown"
        else:
            role = "success_text" if agent_result else "danger_text"
            if narrow:
                agent = "Boot ping · yes" if agent_result else "Boot ping · no"
            else:
                agent = "●  Agent startup: reached" if agent_result else "●  Agent startup: unavailable"
        if self._startup_failed:
            model = "Startup failed"
        elif config is None:
            model = "Model unknown" if self.application else ("Model starting" if narrow else "Local model: starting")
        else:
            _, local, client, _ = config
            if narrow:
                name = local if local == diag.DEFAULT_MODEL else ("Other model" if local == "other_configured" else "Unknown model")
                model = name + "\nClient " + ("unknown" if client is None else "present" if client else "absent")
            else:
                cloud = "unknown" if client is None else "present" if client else "absent"
                model = "Configured: " + local + "\nCloud client " + cloud
        _foreground(self.agent_label, self.theme, role, text=agent)
        self.model_label.configure(text=model)


    def _theme_status(self):
        controller = self.theme_controller
        notice = controller.summary
        editor = controller.editor
        preview = editor is not None and editor.dirty
        if hasattr(self, "centre"):
            self.centre.set_theme_notice(("Temporary preview · " if preview else "") + notice)
        if notice or preview:
            # Share the version line so a warning cannot push history off screen.
            self.theme_notice.configure(text=notice or "Preview")
            self.theme_notice.place(relx=1, rely=1, x=-5, y=-1, anchor="se")
        else:
            self.theme_notice.place_forget()

    def _open_themes(self):
        if not hasattr(self, "theme_controller"):
            self.theme_controller = ThemeController(self.root, self._preview_theme)
            self.theme_controller.on_status = self._theme_status
            self.theme_controller.cancel_paint = self.theme_paints.cancel
        self.theme_controller.open()
        self._theme_status()
        editor = self.theme_controller.window
        if editor is not None and not getattr(editor, "_chrome_bound", False):
            editor.bind("<Map>", self._on_window_map, add="+")
            editor._chrome_bound = True
        self._schedule_chrome(20, self._apply_windows_titlebar_theme)

    def _preview_theme(self, roles, done):
        def presented(success):
            self._apply_windows_titlebar_theme()
            done(success)
            if hasattr(self, "theme_controller") and not self.theme_controller.closed:
                self._theme_status()

        self.theme_paints.start(roles, presented)

    def _build_diagnostics_toggle(
        self,
        parent,
    ) -> None:
        row = tk.Frame(
            parent,
            height=36,
            cursor="hand2",
        )
        _skin(row, bg="surface")

        row.pack(
            fill="x",
            padx=6,
            pady=(
                0,
                2,
            ),
        )
        row.pack_propagate(
            False
        )

        label = tk.Label(
            row,
            text="⌁  Diagnostics",
            font=(
                self.font_family,
                8 if self._compact_sidebar else 9,
            ),
            anchor="w",
            cursor="hand2",
        )
        _skin(label, bg="surface", fg="secondary")
        label.pack(
            side="left",
            fill="x",
            expand=True,
            padx=(
                4,
                1,
            ),
        )

        state_label = tk.Label(
            row,
            text="off",
            font=(
                self.font_family,
                8,
            ),
            cursor="hand2",
        )
        _skin(state_label, bg="surface", fg="muted")
        state_label.pack(
            side="right",
            padx=3,
        )

        self.diagnostics_toggle_row = row
        self.diagnostics_toggle_label = label
        self.diagnostics_toggle_state_label = state_label
        _keyboard_action(label, self._toggle_diagnostics)

        for widget in (
            row,
            label,
            state_label,
        ):
            widget.bind(
                "<Button-1>",
                lambda _event: self._toggle_diagnostics(),
            )

    def _toggle_diagnostics(
        self,
    ) -> None:
        self._set_diagnostics_visible(
            not self.diagnostics_visible
        )

    def _set_diagnostics_visible(
        self,
        visible: bool,
    ) -> None:
        if not self._chat_active():
            self.centre.select("diagnostics" if visible else "overview")
            return
        self._chat_inspector = bool(visible)
        self.diagnostics_visible = bool(
            visible
        )

        panel = getattr(
            self,
            "diagnostics_panel",
            None,
        )

        if panel is not None:
            if self.diagnostics_visible:
                if hasattr(self, "centre"):
                    panel.grid(row=1, column=1, columnspan=1, sticky="ns", padx=(0, 30), pady=(0, 8))
                else:
                    panel.grid()
            else:
                panel.grid_remove()
        if self.diagnostics_visible:
            if not hasattr(self, "centre"):
                self._panel_mapped(True)
            else:
                self._render_diagnostics_panel()
        else:
            self._cancel_projection()
            self._paint_diagnostics("")
        self._indicator()

    def _restore_sidebar_sash(
        self,
    ) -> None:
        self._sidebar_restore_after_id = None

        try:
            self.root.update_idletasks()
            self.sidebar_panes.sash_place(
                0,
                _clamp_sidebar_width(
                    self.sidebar_width
                ),
                0,
            )
        except tk.TclError:
            pass

    def _current_sidebar_sash_width(
        self,
    ) -> int:
        try:
            sash_x, _ = self.sidebar_panes.sash_coord(
                0
            )
        except tk.TclError:
            return _clamp_sidebar_width(
                self.sidebar_width
            )

        return _clamp_sidebar_width(
            sash_x
        )

    def _apply_sidebar_width(
        self,
        width,
        *,
        persist: bool = False,
    ) -> None:
        resolved = _clamp_sidebar_width(
            width
        )
        self.sidebar_width = resolved

        try:
            self.sidebar_panes.sash_place(
                0,
                resolved,
                0,
            )
        except tk.TclError:
            self.sidebar.config(
                width=resolved
            )

        if persist:
            self._schedule_sidebar_width_save()

    def _schedule_sidebar_width_save(
        self,
    ) -> None:
        pending = getattr(
            self,
            "_sidebar_width_save_after_id",
            None,
        )

        if pending is not None:
            try:
                self.root.after_cancel(
                    pending
                )
            except Exception:
                pass

        self._sidebar_width_save_after_id = self.root.after(
            250,
            self._persist_sidebar_width,
        )

    def _persist_sidebar_width(
        self,
    ) -> None:
        self._sidebar_width_save_after_id = None

        try:
            _save_sidebar_width(
                self.sidebar_width
            )
        except OSError:
            # UI preference persistence must never stop the desktop client.
            pass

    def _on_sidebar_sash_release(
        self,
        _event,
    ) -> None:
        resolved = self._current_sidebar_sash_width()
        self.sidebar_width = resolved

        # Let Tk own the drag gesture. With opaqueresize=False, only Tk's
        # native proxy sash moves until release, so the expensive chat layout
        # is not reflowed for every mouse-motion event.
        try:
            sash_x, _ = self.sidebar_panes.sash_coord(
                0
            )
        except tk.TclError:
            sash_x = resolved

        if int(sash_x) != resolved:
            try:
                self.sidebar_panes.sash_place(
                    0,
                    resolved,
                    0,
                )
            except tk.TclError:
                pass

        self._schedule_sidebar_width_save()

    def _on_sidebar_sash_double_click(
        self,
        event,
    ) -> None:
        try:
            sash_x, _ = self.sidebar_panes.sash_coord(
                0
            )
        except tk.TclError:
            return

        # Do not make ordinary double-clicks inside either pane reset the
        # sidebar. Only clicks landing on/very near the native sash count.
        if abs(
            int(event.x) - int(sash_x)
        ) > (SIDEBAR_SPLITTER_WIDTH + 4):
            return

        self._apply_sidebar_width(
            DEFAULT_SIDEBAR_WIDTH,
            persist=True,
        )

    def _sidebar_item(
        self,
        parent,
        text: str,
        *,
        selected: bool = False,
        suffix: str = "",
        command=None,
    ) -> tk.Label:
        bg_role = "surface_hover" if selected else "surface"
        fg_role = "accent_text" if selected else "secondary"

        row = tk.Frame(
            parent,
            height=40,
            cursor=(
                "hand2"
                if callable(
                    command
                )
                else "arrow"
            ),
        )
        _skin(row, bg=bg_role)

        row.pack(
            fill="x",
            padx=6,
            pady=1,
        )

        row.pack_propagate(
            False
        )

        label = tk.Label(
            row,
            text=text,
            font=(
                self.font_family,
                10,
                "bold"
                if selected
                else "normal",
            ),
            anchor="w",
            cursor=(
                "hand2"
                if callable(
                    command
                )
                else "arrow"
            ),
        )
        _skin(label, bg=bg_role, fg=fg_role)

        label.pack(
            side="left",
            fill="x",
            expand=True,
            padx=4,
        )

        if callable(
            command
        ):
            _keyboard_action(label, command)
            row.bind(
                "<Button-1>",
                lambda event: command(),
            )

            label.bind(
                "<Button-1>",
                lambda event: command(),
            )

        if suffix:
            _skin(tk.Label(
                row,
                text=suffix,
                font=(
                    self.font_family,
                    8,
                ),
            ), bg=bg_role, fg="muted").pack(
                side="right",
                padx=4,
            )
        return label

    def _build_main_area(
        self,
        parent,
        *,
        manage_geometry: bool = True,
    ) -> None:
        main = tk.Frame(
            parent,
        )
        _skin(main, bg="app_bg")
        self.main_area = main

        if manage_geometry:
            main.grid(
                row=0,
                column=2,
                sticky="nsew",
            )

        main.grid_rowconfigure(
            1,
            weight=1,
        )

        main.grid_columnconfigure(
            0,
            weight=1,
        )
        main.grid_columnconfigure(
            1,
            weight=0,
        )

        header = tk.Frame(
            main,
        )
        _skin(header, bg="app_bg")

        self.chat_header = header
        header.grid(
            row=0,
            column=0,
            sticky="ew",
            padx=32,
            pady=(
                18,
                8,
            ),
        )

        self.chat_title_label = tk.Label(
            header,
            text="New Chat",
            font=(
                self.font_family,
                12,
                "bold",
            ),
        )
        _skin(self.chat_title_label, bg="app_bg", fg="text_primary")

        self.status_dot = tk.Label(
            header,
            text="●",
            font=(
                self.font_family,
                8,
            ),
        )
        _skin(self.status_dot, bg="app_bg", fg="warning_text")

        self.status_dot.pack(
            side="right",
        )

        self.status_label = tk.Label(
            header,
            text="Starting",
            font=(
                self.font_family,
                8,
            ),
        )
        _skin(self.status_label, bg="app_bg", fg="muted")

        self.status_label.pack(
            side="right",
            padx=(
                0,
                7,
            ),
        )

        self.chat_title_label.pack(side="left", fill="x", expand=True, anchor="w")
        self.chat_title_label.configure(anchor="w")

        self.chat = ScrollableChat(
            main,
            theme=self.theme,
            font_family=(
                self.font_family
            ),
        )

        self.chat.grid(
            row=1,
            column=0,
            sticky="nsew",
            padx=30,
            pady=(
                0,
                8,
            ),
        )

        self._build_diagnostics_panel(
            main
        )

        self.thinking_panel = RoundedPanel(
            main,
            height=48,
            fill=self.theme[
                "surface"
            ],
            outline=self.theme[
                "border"
            ],
            radius=CORNER_RADIUS[
                "chip"
            ],
        )
        _skin(self.thinking_panel, fill="surface", outline="border")

        self.thinking_label = tk.Label(
            self.thinking_panel.inner,
            text="...",
            font=(
                self.font_family,
                9,
            ),
        )
        _skin(self.thinking_label, bg="surface", fg="secondary")

        self.thinking_label.pack(
            side="left",
            padx=4,
        )

        self.approval_panel = RoundedPanel(
            main,
            height=116,
            fill=self.theme[
                "surface"
            ],
            outline=self.theme[
                "focus"
            ],
            radius=CORNER_RADIUS[
                "panel"
            ],
        )
        _skin(self.approval_panel, fill="surface", outline="focus")

        approval_inner = self.approval_panel.inner
        approval_inner.grid_columnconfigure(0, weight=1)
        approval_inner.grid_rowconfigure(0, weight=1)
        viewport = _skin(tk.Frame(approval_inner), bg="surface")
        viewport.grid(row=0, column=0, sticky="nsew")
        view = self.approval_view = _skin(tk.Canvas(
            viewport, width=1, height=1, bd=0, highlightthickness=1, takefocus=True,
            yscrollincrement=1,
        ), bg="surface", highlightbackground="surface", highlightcolor="focus")
        rail = ThemedScrollbar(
            viewport, command=view.yview_moveto, theme=self.theme, width=10,
        )
        rail.pack(side="right", fill="y")
        view.configure(yscrollcommand=rail.set)
        view.pack(side="left", fill="both", expand=True)
        sheet = _skin(tk.Frame(view), bg="surface")
        sheet.grid_columnconfigure(0, weight=1)
        item = view.create_window(0, 0, window=sheet, anchor="nw", width=1)
        self.approval_title = _skin(tk.Label(
            sheet, text="Approval required", font=(self.font_family, 9, "bold"),
            anchor="w", justify="left",
        ), bg="surface", fg="text_primary")
        self.approval_title.grid(row=0, column=0, sticky="ew", pady=(0, 3))
        self.approval_detail = _skin(tk.Label(
            sheet, text="", font=(self.font_family, 8), justify="left", anchor="w",
        ), bg="surface", fg="secondary")
        self.approval_detail.grid(row=1, column=0, sticky="ew")

        def fit(event):
            width = max(1, event.width - 2)
            view.itemconfigure(item, width=width)
            self.approval_title.configure(wraplength=max(1, width - 6))
            self.approval_detail.configure(wraplength=max(1, width - 6))

        def wheel(event):
            view.yview_scroll(-32 if event.delta > 0 else 32, "units")
            return "break"

        view.bind("<Configure>", fit)
        sheet.bind("<Configure>", lambda event: view.configure(scrollregion=view.bbox(item)))
        for part in (sheet, view, self.approval_title, self.approval_detail):
            part.bind("<MouseWheel>", wheel)
        for key, direction in (("<Up>", -1), ("<Down>", 1)):
            view.bind(key, lambda event, d=direction: view.yview_scroll(18 * d, "units"))
        for key, direction in (("<Prior>", -1), ("<Next>", 1)):
            view.bind(key, lambda event, d=direction: view.yview_scroll(d, "pages"))

        approval_buttons = _skin(tk.Frame(approval_inner), bg="surface")

        def arrange_decisions(event):
            if event.width < 420:
                approval_buttons.grid(row=1, column=0, padx=0, pady=(6, 0))
            else:
                approval_buttons.grid(row=0, column=1, padx=(12, 0), pady=0)

        approval_buttons.grid(row=0, column=1, padx=(12, 0))
        approval_inner.bind("<Configure>", arrange_decisions)

        self.decline_button = _DecisionButton(
            approval_buttons,
            text="Decline",
            command=lambda: self._resolve_approval(
                False
            ),
            relief="flat",
            bd=1,
            padx=8,
            pady=5,
            cursor="hand2",
            font=(
                self.font_family,
                8,
            ),
        )
        _skin(self.decline_button, bg="surface_hover", fg="text_primary")

        self.decline_button.pack(
            side="left",
            padx=4,
        )

        self.approve_button = _DecisionButton(
            approval_buttons,
            text="Approve",
            command=lambda: self._resolve_approval(
                True
            ),
            relief="flat",
            bd=1,
            padx=8,
            pady=5,
            cursor="hand2",
            font=(
                self.font_family,
                8,
                "bold",
            ),
        )
        _skin(self.approve_button, bg="accent", fg="on_accent")

        self.approve_button.pack(
            side="left",
            padx=4,
        )

        composer_shell = tk.Frame(
            main,
        )
        _skin(composer_shell, bg="app_bg")

        self.composer_shell = composer_shell
        composer_shell.grid(
            row=4,
            column=0,
            sticky="ew",
            padx=30,
            pady=(
                6,
                18,
            ),
        )

        composer_shell.grid_columnconfigure(
            0,
            weight=1,
        )

        self.composer = RoundedPanel(
            composer_shell,
            height=92,
            fill=self.theme[
                "surface"
            ],
            outline=self.theme[
                "border"
            ],
            radius=CORNER_RADIUS[
                "composer"
            ],
        )
        _skin(self.composer, fill="surface", outline="border")

        self.composer.grid(
            row=0,
            column=0,
            sticky="ew",
        )

        composer = (
            self.composer.inner
        )

        composer.grid_columnconfigure(
            2,
            weight=1,
        )

        self.attach_button = RoundedIconButton(
            composer,
            text="+",
            command=None,
            width=40,
            height=40,
            radius=13,
            bg=self.theme[
                "surface"
            ],
            fg=self.theme[
                "muted"
            ],
            hover_bg=self.theme[
                "surface_hover"
            ],
            border=self.theme[
                "edge"
            ],
            font_family=(
                self.font_family
            ),
            font_size=13,
            enabled=False,
        )
        _skin(self.attach_button, bg="surface", fg="muted", hover_bg="surface_hover", border="edge")

        self.attach_button.grid(
            row=0,
            column=0,
            rowspan=2,
            padx=(
                0,
                7,
            ),
        )

        self.voice_button = RoundedIconButton(
            composer,
            text="🎙",
            command=self._toggle_voice,
            width=40,
            height=40,
            radius=13,
            bg=self.theme[
                "surface"
            ],
            fg=self.theme[
                "secondary"
            ],
            hover_bg=self.theme[
                "surface_hover"
            ],
            border=self.theme[
                "edge"
            ],
            font_family=(
                self.font_family
            ),
            font_size=11,
            enabled=False,
        )
        _skin(self.voice_button, bg="surface", fg="secondary", hover_bg="surface_hover", border="edge")

        self.voice_button.grid(
            row=0,
            column=1,
            rowspan=2,
            padx=(
                0,
                9,
            ),
        )

        self.input = tk.Text(
            composer,
            height=2,
            relief="flat",
            bd=0,
            wrap="word",
            exportselection=False,
            undo=True,
            font=(
                self.font_family,
                11,
            ),
        )
        _skin(self.input, bg="surface", fg="text_primary")

        self.input.grid(
            row=0,
            column=2,
            sticky="ew",
            pady=(
                4,
                0,
            ),
        )

        self.input.bind(
            "<Return>",
            self._on_enter,
        )

        self.input.bind(
            "<Shift-Return>",
            self._on_shift_enter,
        )

        self.composer_hint = tk.Label(
            composer_shell,
            text=(
                "Enter to send • Shift+Enter for a new line "
                "• click mic to talk"
            ),
            font=(
                self.font_family,
                7,
            ),
        )
        _skin(self.composer_hint, bg="surface", fg="muted")

        self.composer_hint.grid(
            in_=composer,
            row=1,
            column=2,
            sticky="w",
            pady=(
                0,
                2,
            ),
        )

        self.send_button = RoundedIconButton(
            composer,
            text="↑",
            command=self._send,
            width=48,
            height=48,
            radius=16,
            bg=self.theme[
                "accent"
            ],
            fg=self.theme[
                "on_accent"
            ],
            hover_bg=self.theme[
                "surface_hover"
            ],
            border=self.theme[
                "edge"
            ],
            font_family=(
                self.font_family
            ),
            font_size=16,
            enabled=True,
        )
        _skin(self.send_button, bg="accent", fg="on_accent", hover_bg="surface_hover", border="edge")

        self.send_button.grid(
            row=0,
            column=3,
            rowspan=2,
            padx=(
                10,
                2,
            ),
        )

        footer = tk.Frame(
            composer_shell,
        )
        _skin(footer, bg="app_bg")

        footer.grid(
            row=2,
            column=0,
            sticky="ew",
            pady=(
                6,
                0,
            ),
        )

        self.timing_label = tk.Label(
            footer,
            text="",
            font=(
                self.font_family,
                7,
            ),
        )
        _skin(self.timing_label, bg="app_bg", fg="muted")

        self.timing_label.pack(
            side="right",
        )

        def wrap_main(event):
            if not self._chat_active():
                return
            # The diagnostics column shares the available width. Keep the
            # existing panel sizes and let the central text use the margins.
            width = main.grid_bbox(0, 1)[2]
            compact = width < 455
            margin = 3 if compact else 30
            composer_shell.grid_configure(padx=margin)
            self.chat.grid_configure(padx=margin)
            header.grid_configure(padx=margin if compact else 32)
            self._approval_margin = margin
            if self.approval_panel.winfo_manager() == "grid":
                self.approval_panel.grid_configure(padx=margin)
            # Wrap the hint under its input at small widths, clear of every
            # button. It keeps its text, identity and the same colour binding.
            below = width < 585
            hint = self.composer_hint
            hint.grid_configure(in_=composer_shell if below else composer,
                                column=0 if below else 2, row=1)
            hint._paint_binding.roles["bg"] = "app_bg" if below else "surface"
            hint._paint_binding.paint(self.theme)
            hint.configure(wraplength=max(90, width - 2 * margin - (10 if below else 195)))
            self.attach_button.grid_configure(padx=(0, 3 if compact else 7))
            self.voice_button.grid_configure(padx=(0, 3 if compact else 9))
            self.send_button.grid_configure(padx=(4 if compact else 10, 2))

        self._approval_margin = 30
        self.chat.bind("<Configure>", wrap_main, add="+")

    def _build_diagnostics_panel(
        self,
        parent,
    ) -> None:
        panel = tk.Frame(
            parent,
            width=DIAGNOSTICS_PANEL_WIDTH,
            highlightthickness=1,
        )
        _skin(panel, bg="surface", highlightbackground="edge")
        panel.grid(
            row=1,
            column=1,
            sticky="ns",
            padx=(
                0,
                30,
            ),
            pady=(
                0,
                8,
            ),
        )
        panel.grid_propagate(
            False
        )
        panel.grid_remove()

        self.diagnostics_panel = panel

        # Reserve a readable scrolling viewport when Windows scales the fonts.
        # Shrink only spacing. The complete notice and both controls stay mapped.
        compact = panel.winfo_fpixels("1i") > 110
        header = tk.Frame(
            panel,
        )
        _skin(header, bg="surface")
        header.pack(
            fill="x",
            padx=14,
            pady=(2, 1) if compact else (12, 8),
        )

        _skin(tk.Label(
            header,
            text="Developer diagnostics",
            wraplength=190,
            font=(
                self.font_family,
                9,
                "bold",
            ),
        ), bg="surface", fg="text_primary").pack(
            side="left"
        )

        _skin(tk.Button(
            header,
            text="×", pady=0 if compact else "1m", padx=2 if compact else "3m",
            command=lambda: self._set_diagnostics_visible(
                False
            ),
            relief="flat",
            bd=0,
            cursor="hand2",
            font=(
                self.font_family,
                11,
            ),
        ), bg="surface", fg="muted").pack(
            side="right"
        )

        _skin(tk.Label(
            panel,
            text=(
                "Operational metadata only — no prompts, private payloads "
                "or hidden model reasoning."
            ),
            justify="left",
            anchor="w",
            wraplength=(
                DIAGNOSTICS_PANEL_WIDTH
                - 28
            ),
            font=(
                self.font_family,
                7,
            ),
        ), bg="surface", fg="muted").pack(
            fill="x",
            padx=14,
            pady=(0, 2 if compact else 10),
        )

        _skin(tk.Button(
            panel, text="Refresh", pady=1 if compact else "1m", command=self._render_diagnostics_panel,
            font=(self.font_family, 9), relief="flat", cursor="hand2",
        ), bg="surface_hover", fg="text_primary").pack(fill="x", padx=14, pady=(0, 2 if compact else 8))
        def visibility(event):
            if not hasattr(self, "centre") and self.diagnostics_visible:
                self._panel_mapped(bool(panel.winfo_ismapped()))

        panel.bind("<Unmap>", visibility)
        panel.bind("<Map>", visibility)
        event_text = tk.Text(
            panel,
            height=9, width=1,
            padx=8, pady=2 if compact else 6, exportselection=False, undo=False,
            relief="flat",
            bd=0,
            wrap="word",
            state="disabled",
            cursor="arrow",
            font=(
                self.font_family,
                9,
            ),
        )
        _skin(event_text, bg="surface_hover", fg="secondary")
        scroll = ThemedScrollbar(panel, command=event_text.yview_moveto, theme=self.theme, width=9)
        scroll.pack(side="right", fill="y", pady=(0, 3 if compact else 14))
        event_text.configure(yscrollcommand=scroll.set)
        event_text.pack(
            fill="both",
            expand=True,
            padx=14,
            pady=(0, 3 if compact else 14),
        )
        self.diagnostics_event_text = event_text

    def _init_diagnostics(self):
        self.diagnostics_visible = False
        self._closing_diagnostics = False
        self._unmapped = False
        self._agent_check_pending = False
        self._agent_sample = None
        self._config_owner = self._config_sample = None
        self._approval_kind = "unknown"
        self._diagnostic_owner = self._selection = self._visit = None
        self._ticket = self._window = None
        self._request_events = threading.local()
        self._scheduled = self._after_id = self._cursor = self._deadline = None
        self._generation = 0

    def _can_display(self):
        consumer = self.diagnostics_visible or getattr(self, "_route", None) == "overview"
        return consumer and not self._closing_diagnostics and not self._unmapped

    def _eligible(self):
        sid = self.current_session_id
        return (not self._closing_diagnostics and self._visit is not None
                and self.application is not None and self.application is self._diagnostic_owner
                and type(sid) is str and 0 < len(sid) <= 128 and self._selection == sid
                and type(self.application.session_id) is str and self.application.session_id == sid)

    def _cancel_projection(self):
        self._generation += 1
        handle = self._after_id
        self._scheduled = self._after_id = self._cursor = self._deadline = None
        if handle is not None:
            try:
                self.root.after_cancel(handle)
            except tk.TclError:
                pass

    def _clear_targets(self):
        self._write_diagnostic_text(self.diagnostics_event_text, "")
        if hasattr(self, "centre"):
            self._write_diagnostic_text(self.centre.overview_text, "")

    def _paint_diagnostics(self, text):
        if getattr(self, "_route", None) == "overview":
            self._write_diagnostic_text(self.centre.overview_text, text)
        else:
            self._write_diagnostic_text(self.diagnostics_event_text, text)

    @staticmethod
    def _write_diagnostic_text(widget, text):
        try:
            MaironDesktopApp._replace_diagnostic_text(widget, text)
        except tk.TclError:
            # Do not leave previously painted, potentially ineligible data mapped.
            try:
                # Deleting from a disabled Tk Text silently does nothing.
                # The failed write may have disabled it again in finally.
                widget.configure(state="normal")
                widget.delete("1.0", "end")
                if widget.index("end-1c") != "1.0":
                    raise tk.TclError("Unable to clear retired observation")
                if text:
                    widget.insert("1.0", "Unavailable")
                widget.configure(state="disabled")
            except tk.TclError:
                if widget.winfo_exists():
                    widget.destroy()

    @staticmethod
    def _replace_diagnostic_text(widget, text):
        widget.config(state="normal")
        try:
            widget.delete("1.0", "end")
            if text:
                widget.insert("1.0", text)
        finally:
            widget.config(state="disabled")

    def _ownership_changed(self):
        return ((self._config_owner is not None and self.application is not self._config_owner)
                or (self._visit is not None and not self._eligible()))

    def _drop_visit(self):
        # APP configuration outlives individual visits, including the revoke/bind gap.
        if self._closing_diagnostics or self.application is not self._config_owner:
            self._config_owner = self._config_sample = None
            if not self._closing_diagnostics:
                self._fit_footer()
        self._visit = self._selection = self._diagnostic_owner = None
        self._window = self._ticket = None
        self._approval_kind = "unknown"
        self._cancel_projection()
        self.timing_label.config(text="")
        self._paint_diagnostics("")

    @_presentation
    def _bind_diagnostics(self, status=None):
        self._drop_visit()
        sid = self.current_session_id
        if (not self._closing_diagnostics and self.application is not None
                and type(sid) is str and 0 < len(sid) <= 128
                and type(self.application.session_id) is str and self.application.session_id == sid):
            self._selection = sid
            self._diagnostic_owner = self.application
            self._visit = object()
            self._window = diag.Window()
            self._approval_kind = "none"
            if status is not None:
                self._config_owner = self.application
                cloud = status.get("cloud_available")
                self._config_sample = (diag.now(), diag.model_category(status.get("local_model")),
                                       cloud if type(cloud) is bool else None,
                                       diag.known(status.get("local_backend"), ("ollama",), "unknown"))
                self._approval_kind = diag.known(status.get("pending_approval"), ("cloud", "action"),
                                                 "none" if status.get("pending_approval", "unknown") is None else "unknown")
        self._render_diagnostics_panel()

    @_presentation
    def _revoke_diagnostics(self):
        self._drop_visit()

    @_presentation
    def _new_ticket(self, *, resolving=False):
        if not self._eligible():
            self._drop_visit()
            return None
        ticket = self._ticket = object()
        if resolving:
            self._approval_kind = "resolving"
        self._render_diagnostics_panel()
        return ticket

    def _begin_capture(self):
        try:
            self._request_events.dropped = False
            self._request_events.buffer = deque(maxlen=diag.EVENTS)
        except Exception:
            return False
        return True

    def _end_capture(self, active):
        if active:
            try:
                buffer = self._request_events.buffer
                dropped = self._request_events.dropped
                del self._request_events.buffer, self._request_events.dropped
                if type(buffer) is deque and buffer.maxlen == diag.EVENTS:
                    return _CapturedEvents(tuple(buffer), dropped)
            except Exception:
                pass
        return ()

    def _capture_event(self, value):
        # This sink only collects within the originating worker's request.
        target = getattr(self._request_events, "buffer", None)
        if target is None:
            return
        if type(value) is str:
            if len(value) > 64:
                return
            code = {
                "[Context] Conversation journal write failed.": "journal_write_failed",
                "[Session] Chat persistence failed.": "chat_write_failed",
            }.get(value)
            if code is None:
                return
            value = diag.Event(code, diag.now())
        if type(value) is diag.Event and value.valid():
            if len(target) == diag.EVENTS:
                self._request_events.dropped = True
            target.append(value)

    @_presentation
    def _record_diagnostic_event(self, event, visit):
        if self._visit is not None and not self._eligible():
            self._drop_visit()
            return
        if visit is not None and visit is self._visit and self._window.event(event, diag.now()):
            self._render_diagnostics_panel()

    @_presentation
    def _update_turn_diagnostics(self, result, ticket, events, delivery_visit):
        if not self._eligible():
            self._drop_visit()
            return
        if result.status == "research_delivery" or result.channel == "research":
            if delivery_visit is self._visit:
                self.timing_label.config(text="Delivery · not measured")
                self._record_diagnostic_event(diag.Event("delivery_unmeasured", diag.now()), self._visit)
            return
        if ticket is None or ticket is not self._ticket:
            return
        self._ticket = None
        observed = diag.now()
        # Only the system report has already passed APP's pending check here.
        # Worker errors and unrecognized outcomes do not establish absence.
        self._approval_kind = "none" if result.status == "system" else "unknown"
        if type(events) is _CapturedEvents:
            if events.dropped is True:
                self._window.events_dropped = True
            events = events.items
        if type(events) is tuple and len(events) <= diag.EVENTS:
            for event in events:
                self._window.event(event, observed)
        if result.status in ("cloud_approval_required", "action_approval_required"):
            self._approval_kind = "cloud" if result.status == "cloud_approval_required" else "action"
            self._window.event(diag.Event("approval_requested", observed), observed)
        elif result.status == "pending_approval_exists":
            self._approval_kind = diag.known(result.approval_kind, ("cloud", "action"), "unknown")
        elif result.status == "answered" and result.answer:
            answer = result._observation
            if (type(answer) is not diag.Answer or not answer.valid()
                    or answer.channel != result.channel
                    or answer.seconds != diag.duration(result.response_seconds)):
                answer = None
            self.timing_label.config(text="")
            if self._window.admit(answer, observed):
                # Ordinary answers follow the pending check or a completed resolution.
                # Critical direct answers can precede the pending check.
                if not answer.finalisation_only:
                    self._approval_kind = "none"
                self._window.event(diag.Event("response_admitted", observed), observed)
                basis = "Finalisation" if answer.finalisation_only else "Active"
                self.timing_label.config(text=basis + " " + diag.seconds_text(answer.seconds))
        self._render_diagnostics_panel()

    @_presentation
    def _observe_agent(self, ready, stamp):
        self._agent_check_pending = False
        self._agent_sample = None
        if type(ready) is bool and type(stamp) is diag.Instant:
            try:
                receipt = diag.now()
            except (OSError, ValueError, OverflowError, RuntimeError):
                receipt = None
            if type(receipt) is diag.Instant and diag.age_ms(stamp, receipt) is not None:
                self._agent_sample = ready, stamp, receipt
        self._render_diagnostics_panel()

    @_display_only
    def _panel_mapped(self, visible):
        self._unmapped = not visible
        if visible:
            self._render_diagnostics_panel()
        else:
            self._cancel_projection()
            self._paint_diagnostics("")

    def _schedule_slice(self):
        if self._scheduled is None:
            marker = self._scheduled = object()
            self._after_id = self.root.after(1, lambda: self._project_slice(marker))

    @_display_only
    def _render_diagnostics_panel(self):
        if not self._can_display():
            return
        if self._ownership_changed():
            self._drop_visit()
        if self._deadline is None:
            self._deadline = time.monotonic_ns() + diag.QUERY_NS
        # Replace the snapshot, never extend the first request's deadline.
        self._generation += 1
        self._cursor = None
        self._schedule_slice()

    def _snapshot(self):
        sample = self._config_sample if self.application is self._config_owner else None
        config, model, cloud, backend = sample or (None, "unknown", None, "unknown")
        info = diag.Overview(config, model, cloud, self._agent_sample, self._approval_kind,
                             (self.busy, self.voice_recording, self.speaking), backend)
        return diag.Projection(info, self._window, diag.now())

    def _checkpoint(self, generation):
        if generation != self._generation or not self._can_display():
            return False
        if self._ownership_changed():
            self._drop_visit()
            return False
        if time.monotonic_ns() >= self._deadline:
            self._cancel_projection()
            self._paint_diagnostics("Unavailable · refresh timed out")
            return False
        if self._cursor is not None and (
                self._cursor.activity != (self.busy, self.voice_recording, self.speaking)
                or (self._window is not None and self._cursor.revision != self._window.revision)):
            self._cancel_projection()
            self._paint_diagnostics("Unavailable · observations changed")
            return False
        return True

    @_display_only
    def _project_slice(self, marker):
        if marker is not self._scheduled:
            return
        self._scheduled = self._after_id = None
        generation = self._generation
        if not self._checkpoint(generation):
            return
        until = time.monotonic_ns() + diag.SLICE_NS
        if self._cursor is None:
            self._cursor = self._snapshot()
        cursor = self._cursor
        for _ in range(diag.SLICE_ROWS):
            if not self._checkpoint(generation):
                return
            if time.monotonic_ns() >= until:
                break
            done = cursor.advance()
            if not self._checkpoint(generation):
                return
            if done:
                projected = diag.now()
                payload, text = cursor.finish(projected)
                if not self._checkpoint(generation):
                    return
                if getattr(self, "_route", None) == "overview":
                    text = _compact_overview(payload, cursor, projected)
                if self._checkpoint(generation):
                    self._cursor = self._deadline = None
                    self._paint_diagnostics(text)
                return
        if self._checkpoint(generation):
            self._schedule_slice()

    # --------------------------------------------------
    # Bootstrap
    # --------------------------------------------------

    def _bootstrap(
        self,
    ) -> None:
        agent_ready = (
            self.agent_manager.ensure_running()
        )
        try:
            stamp = diag.now()
        except Exception:
            stamp = None
        self.events.put(
            (
                "agent_status",
                agent_ready,
                stamp,
            )
        )

        title_owner = object()
        try:
            application = (
                MaironApplication(
                    event_sink=self._capture_event,
                    title_applied=lambda: self.events.put(("debug", _TITLE_APPLIED, title_owner)),
                )
            )

        except Exception as exc:
            self.events.put(
                (
                    "bootstrap_error",
                    str(
                        exc
                    ),
                )
            )

            return

        self.events.put(
            (
                "application_ready",
                application,
                title_owner,
            )
        )

    # --------------------------------------------------
    # Chat sessions
    # --------------------------------------------------

    def _refresh_current_chat_title(
        self,
    ) -> None:
        if (
            self.application is None
            or not self.current_session_id
        ):
            return

        try:
            sessions = self.application.recent_chats(
                limit=12
            )
        except Exception:
            return

        for session in sessions:
            if str(
                session.get(
                    "session_id",
                    "",
                )
                or ""
            ) != str(
                self.current_session_id
            ):
                continue

            self.chat_title_label.config(
                text=str(
                    session.get(
                        "title",
                        "New Chat",
                    )
                    or "New Chat"
                )
            )
            return

    def _on_recent_chats_frame_configure(
        self,
        event=None,
    ) -> None:
        if not hasattr(
            self,
            "recent_chats_canvas",
        ):
            return

        bbox = self.recent_chats_canvas.bbox(
            "all"
        )

        self.recent_chats_canvas.configure(
            scrollregion=(
                bbox
                or (
                    0,
                    0,
                    0,
                    0,
                )
            )
        )

    def _on_recent_chats_canvas_configure(
        self,
        event,
    ) -> None:
        if not hasattr(
            self,
            "_recent_chats_window",
        ):
            return

        self.recent_chats_canvas.itemconfigure(
            self._recent_chats_window,
            width=max(
                1,
                int(
                    event.width
                ),
            ),
        )

    def _pointer_is_over_recent_chats(
        self,
    ) -> bool:
        if not hasattr(
            self,
            "recent_chats_canvas",
        ):
            return False

        try:
            x, y = self.root.winfo_pointerxy()
            widget = self.root.winfo_containing(
                x,
                y,
            )

            while widget is not None:
                if widget is self.recent_chats_canvas:
                    return True

                widget = getattr(
                    widget,
                    "master",
                    None,
                )

        except Exception:
            return False

        return False

    def _on_recent_chats_mousewheel(
        self,
        event,
    ):
        if not self._pointer_is_over_recent_chats():
            return None

        delta = int(
            event.delta
            or 0
        )

        if delta == 0:
            return None

        steps = int(
            -1
            * (
                delta
                / 120
            )
        )

        if steps == 0:
            steps = (
                -1
                if delta > 0
                else 1
            )

        self.recent_chats_canvas.yview_scroll(
            steps,
            "units",
        )

        return "break"

    def _history_search_query(
        self,
    ) -> str:
        if (
            not hasattr(
                self,
                "history_search_var",
            )
            or getattr(
                self,
                "_history_search_placeholder_active",
                False,
            )
        ):
            return ""

        return str(
            self.history_search_var.get()
            or ""
        ).strip()

    def _on_history_search_focus_in(
        self,
        event=None,
    ) -> None:
        if not getattr(
            self,
            "_history_search_placeholder_active",
            False,
        ):
            return

        # Keep the placeholder flag through the synchronous write trace.
        # Focus changes must not replace an already queued real search.
        self.history_search_var.set("")
        self._history_search_placeholder_active = False
        _foreground(self.history_search_entry, self.theme, "text_primary")

    def _on_history_search_focus_out(
        self,
        event=None,
    ) -> None:
        if self._history_search_query():
            return

        self._history_search_placeholder_active = True

        self.history_search_var.set(
            self._history_search_placeholder
        )

        _foreground(self.history_search_entry, self.theme, "muted")

    def _on_history_search_changed(
        self,
        *args,
    ) -> None:
        if not hasattr(
            self,
            "history_search_var",
        ):
            return

        if getattr(
            self,
            "_history_search_placeholder_active",
            False,
        ):
            return

        previous = getattr(
            self,
            "_history_search_after_id",
            None,
        )

        if previous is not None:
            try:
                self.root.after_cancel(
                    previous
                )
            except Exception:
                pass

        self._history_search_after_id = (
            self.root.after(
                120,
                lambda: self._refresh_recent_chats(
                    reset_scroll=True
                ),
            )
        )

    def _refresh_recent_chats(
        self,
        *,
        reset_scroll: bool = False,
    ) -> None:
        if (
            self.application is None
            or not hasattr(
                self,
                "recent_chats_frame",
            )
        ):
            return

        query = self._history_search_query()

        previous_scroll = 0.0

        if (
            not reset_scroll
            and hasattr(
                self,
                "recent_chats_canvas",
            )
        ):
            try:
                previous_scroll = float(
                    self.recent_chats_canvas.yview()[0]
                )
            except Exception:
                previous_scroll = 0.0

        for child in self.recent_chats_frame.winfo_children():
            try:
                child.destroy()
            except Exception:
                pass

        try:
            sessions = self.application.recent_chats(
                limit=100,
                query=(
                    query
                    or None
                ),
            )
        except Exception as exc:
            self._append_system_message(
                "Could not load chat history: "
                + str(exc)
            )
            return

        if not sessions:
            empty_text = (
                "No chats match your search"
                if query
                else "No saved chats yet"
            )

            _skin(tk.Label(
                self.recent_chats_frame,
                text=empty_text,
                font=(
                    self.font_family,
                    8,
                ),
                anchor="w",
                wraplength=170,
                justify="left",
            ), bg="surface", fg="muted").pack(
                fill="x",
                padx=20,
                pady=8,
            )

            self._on_recent_chats_frame_configure()

            if hasattr(
                self,
                "recent_chats_canvas",
            ):
                self.recent_chats_canvas.yview_moveto(
                    0.0
                )

            return

        grouped_sessions = group_chat_sessions(
            sessions
        )

        for group_name, group_sessions in grouped_sessions:
            if not group_sessions:
                continue

            _skin(tk.Label(
                self.recent_chats_frame,
                text=group_name,
                font=(
                    self.font_family,
                    7,
                    "bold",
                ),
                anchor="w",
            ), bg="surface", fg="muted").pack(
                fill="x",
                padx=20,
                pady=(
                    2,
                    1,
                ),
            )

            for session in group_sessions:
                session_id = str(
                    session.get(
                        "session_id",
                        "",
                    )
                    or ""
                )

                title = str(
                    session.get(
                        "title",
                        "New Chat",
                    )
                    or "New Chat"
                )

                selected = (
                    session_id
                    == self.current_session_id
                )

                bg_role = "surface_hover" if selected else "surface"
                fg_role = "accent_text" if selected else "secondary"

                row = tk.Frame(
                    self.recent_chats_frame,
                    height=34,
                    cursor="hand2",
                )
                _skin(row, bg=bg_role)

                row.pack(
                    fill="x",
                    padx=2,
                    pady=1,
                )

                row.pack_propagate(
                    False
                )

                display_title = title

                if len(
                    display_title
                ) > 24:
                    display_title = (
                        display_title[
                            :23
                        ].rstrip()
                        + "…"
                    )

                menu_button = tk.Label(
                    row,
                    text="⋯",
                    font=(
                        self.font_family,
                        9 if self._compact_sidebar else 12,
                        "bold",
                    ),
                    cursor="hand2",
                )
                _skin(menu_button, bg=bg_role, fg="muted")
                row.session_id = session_id
                _keyboard_action(menu_button, lambda button=menu_button, sid=session_id, name=title:
                                 self._history_menu(button, sid, name))

                menu_button.pack(
                    side="right",
                    padx=2,
                )

                label = tk.Label(
                    row,
                    text=display_title,
                    anchor="w",
                    font=(
                        self.font_family,
                        8 if self._compact_sidebar else 9,
                        "bold"
                        if selected
                        else "normal",
                    ),
                    cursor="hand2",
                )
                _skin(label, bg=bg_role, fg=fg_role)

                label.pack(
                    side="left",
                    fill="both",
                    expand=True,
                    padx=(2, 0),
                )

                # Inspection changes focus only. Open is a separate labelled action.
                for part in (row, label, menu_button):
                    part.bind("<Button-3>", lambda event, sid=session_id, name=title:
                              self._show_chat_menu(event, sid, name))
                for part in (row, label):
                    part.bind("<Button-1>", lambda event, button=menu_button: button.focus_set())
                menu_button.bind("<Button-1>", lambda event, sid=session_id, name=title:
                                 self._show_chat_menu(event, sid, name))

        self._on_recent_chats_frame_configure()

        if hasattr(
            self,
            "recent_chats_canvas",
        ):
            self.root.update_idletasks()

            self.recent_chats_canvas.yview_moveto(
                0.0
                if reset_scroll
                else previous_scroll
            )

    def _history_menu(self, button, sid, name):
        event = tk.Event()
        event.widget = button
        event.x_root = button.winfo_rootx()
        event.y_root = button.winfo_rooty() + button.winfo_height()
        self._show_chat_menu(event, sid, name)

    def _show_chat_menu(
        self,
        event,
        session_id: str,
        title: str,
    ) -> None:
        source = event.widget
        row = source if source.master is self.recent_chats_frame else source.master
        owner, epoch = self.application, self.centre.epoch

        def current():
            return (self.centre.history_visible and self.centre.epoch == epoch
                    and self.application is owner and row.winfo_exists() and row.winfo_viewable()
                    and row.master is self.recent_chats_frame and row.session_id == session_id)

        if not current():
            return
        previous = getattr(self, "_history_popup", None)
        if previous is not None:
            previous.destroy()
        menu = tk.Menu(
            self.root,
            tearoff=0,
        )
        _skin(menu)
        self._history_popup = menu
        menu.add_command(label="Open chat", command=lambda: current() and self._open_chat(session_id))

        menu.add_command(
            label="Rename",
            command=lambda: current() and (
                self._rename_chat(
                    session_id,
                    title,
                )
            ),
        )

        menu.add_command(
            label="Delete",
            command=lambda: current() and (
                self._delete_chat(
                    session_id,
                    title,
                )
            ),
        )

        try:
            menu.tk_popup(
                event.x_root,
                event.y_root,
            )

        finally:
            menu.grab_release()

    def _rename_chat(
        self,
        session_id: str,
        current_title: str,
    ) -> None:
        if (
            self.application is None
            or self.busy
            or self.pending_approval
        ):
            return

        new_title = simpledialog.askstring(
            "Rename chat",
            "Chat name:",
            initialvalue=current_title,
            parent=self.root,
        )

        if new_title is None:
            return

        new_title = str(
            new_title
        ).strip()

        if not new_title:
            return

        try:
            session = self.application.rename_chat(
                session_id,
                new_title,
            )

        except Exception as exc:
            messagebox.showerror(
                "Rename failed",
                str(
                    exc
                ),
                parent=self.root,
            )
            return

        if str(
            session.get(
                "session_id",
                "",
            )
            or ""
        ) == str(
            self.current_session_id
            or ""
        ):
            self.chat_title_label.config(
                text=str(
                    session.get(
                        "title",
                        new_title,
                    )
                    or new_title
                )
            )

        self._refresh_recent_chats()

    def _delete_chat(
        self,
        session_id: str,
        title: str,
    ) -> None:
        if (
            self.application is None
            or self.busy
            or self.pending_approval
        ):
            return

        confirmed = messagebox.askyesno(
            "Delete chat",
            (
                f'Delete "{title}"?\\n\\n'
                "This removes the local chat transcript and "
                "its short-term session state."
            ),
            parent=self.root,
        )

        if not confirmed:
            return

        if session_id == self.current_session_id:
            self._revoke_diagnostics()
        try:
            result = self.application.delete_chat(
                session_id
            )

        except Exception as exc:
            messagebox.showerror(
                "Delete failed",
                str(
                    exc
                ),
                parent=self.root,
            )
            return

        if str(
            session_id
        ) == str(
            self.current_session_id
            or ""
        ):
            replacement = (
                result.get(
                    "replacement",
                    {},
                )
                or {}
            )

            self.current_session_id = str(
                replacement.get(
                    "session_id",
                    "",
                )
                or ""
            )

            self._bind_diagnostics()
            self.chat.clear_messages()

            self.chat_title_label.config(
                text="New Chat"
            )

        self._refresh_recent_chats()
        self._focus_composer()

    def _new_chat(
        self,
    ) -> None:
        if (
            self.application is None
            or self.busy
            or self.pending_approval
            or self.voice_recording
            or self.speaking
        ):
            return

        self._revoke_diagnostics()
        try:
            session = self.application.new_chat()
        except Exception as exc:
            self._append_system_message(
                "Could not start a new chat: "
                + str(exc)
            )
            return

        self.current_session_id = str(
            session.get(
                "session_id",
                "",
            )
            or ""
        )

        self._bind_diagnostics()
        self.chat.clear_messages()

        self.chat_title_label.config(
            text="New Chat"
        )

        self._set_status(
            "Ready",
            "success_text",
        )

        self._refresh_recent_chats()
        self._focus_composer()

    def _open_chat(
        self,
        session_id: str,
    ) -> None:
        if (
            self.application is None
            or self.busy
            or self.pending_approval
            or self.voice_recording
            or self.speaking
        ):
            return

        self._revoke_diagnostics()
        try:
            session = self.application.open_chat(
                session_id
            )
        except Exception as exc:
            self._append_system_message(
                "Could not open that chat: "
                + str(exc)
            )
            return

        self.current_session_id = str(
            session.get(
                "session_id",
                "",
            )
            or ""
        )

        self._bind_diagnostics()
        self.chat.clear_messages()

        for turn in session.get(
            "turns",
            [],
        ):
            if not is_research_delivery_turn(
                turn
            ):
                self._append_user_message(
                    str(
                        turn.get(
                            "user_text",
                            "",
                        )
                        or ""
                    )
                )

            self._append_mairon_message(
                str(
                    turn.get(
                        "assistant_text",
                        "",
                    )
                    or ""
                )
            )

        self.chat_title_label.config(
            text=str(
                session.get(
                    "title",
                    "New Chat",
                )
                or "New Chat"
            )
        )

        self._set_status(
            "Ready",
            "success_text",
        )

        self._refresh_recent_chats()
        self._focus_composer()

    # --------------------------------------------------
    # Sending / approvals
    # --------------------------------------------------

    def _on_enter(
        self,
        event,
    ):
        if (
            event.state
            & 0x0001
        ):
            return None

        self._send()

        return "break"

    def _on_shift_enter(
        self,
        event,
    ):
        return None

    def _send(
        self,
    ) -> None:
        if (
            not self._chat_active()
            or self.busy
            or self.pending_approval
            or self.application
            is None
        ):
            return

        text = self.input.get(
            "1.0",
            "end-1c",
        ).strip()

        if not text:
            return

        self.input.delete(
            "1.0",
            "end",
        )

        self._append_user_message(
            text
        )

        self._set_busy(
            True
        )

        self._show_thinking()

        threading.Thread(
            target=self._submit_worker,
            args=(
                text,
                "text",
                self._new_ticket(),
            ),
            daemon=True,
        ).start()

    def _submit_worker(
        self,
        text: str,
        channel: str = "text",
        ticket=None,
    ) -> None:
        capturing = self._begin_capture()
        try:
            result = (
                self.application.submit_text(
                    text,
                    channel=channel,
                )
            )

        except Exception as exc:
            result = ApplicationTurn(
                status="error",
                user_text=text,
                answer=str(
                    exc
                ),
            )
        finally:
            notices = self._end_capture(capturing)
        self.events.put(
            (
                "turn_result",
                result,
                ticket, notices,
            )
        )

    def _toggle_voice(
        self,
    ) -> None:
        if (
            not self._chat_active()
            or self.application is None
            or self.pending_approval
            or self.speaking
        ):
            return

        if self.voice_recording:
            self._stop_voice_recording()
            return

        if self.busy:
            return

        try:
            self.voice_runtime.start_recording()

        except Exception as exc:
            self._append_system_message(
                "Voice input failed: "
                + str(
                    exc
                )
            )

            self._set_status(
                "Voice error",
                "danger_text",
            )

            return

        self.voice_recording = True
        self.busy = True

        self.send_button.set_enabled(
            False
        )

        self.voice_button.set_enabled(
            True
        )

        self._voice_palette(listening=True)

        self.composer_hint.config(
            text="Listening • click mic again to stop"
        )

        self._set_status(
            "Listening",
            "accent_text",
        )

    def _stop_voice_recording(
        self,
    ) -> None:
        try:
            audio = (
                self.voice_runtime
                .stop_recording()
            )

        except Exception as exc:
            self.voice_recording = False
            self.busy = False

            self._restore_voice_button()

            self.send_button.set_enabled(
                True
            )

            self._append_system_message(
                "Voice input failed: "
                + str(
                    exc
                )
            )

            self._set_status(
                "Voice error",
                "danger_text",
            )

            return

        self.voice_recording = False

        self._restore_voice_button()

        self.voice_button.set_enabled(
            False
        )

        self.composer_hint.config(
            text="Transcribing local microphone audio..."
        )

        self._set_status(
            "Transcribing",
            "accent_text",
        )

        threading.Thread(
            target=self._voice_transcribe_worker,
            args=(
                audio,
            ),
            daemon=True,
        ).start()

    def _voice_palette(self, *, listening):
        binding = self.voice_button._paint_binding
        binding.roles.update(bg="accent" if listening else "surface",
                             fg="on_accent" if listening else "secondary")
        binding.paint(self.theme)

    def _restore_voice_button(
        self,
    ) -> None:
        self._voice_palette(listening=False)

    def _voice_transcribe_worker(
        self,
        audio,
    ) -> None:
        try:
            transcript = (
                self.voice_runtime
                .transcribe(
                    audio
                )
            )

            self.events.put(
                (
                    "voice_transcript",
                    transcript,
                )
            )

        except Exception as exc:
            self.events.put(
                (
                    "voice_error",
                    str(
                        exc
                    ),
                )
            )

    def _start_speaking(
        self,
        text: str,
    ) -> None:
        self.speaking = True
        self.busy = True

        self.send_button.set_enabled(
            False
        )

        self.voice_button.set_enabled(
            False
        )

        self.composer_hint.config(
            text="Mairon is speaking"
        )

        self._set_status(
            "Speaking",
            "accent_text",
        )

        threading.Thread(
            target=self._speech_worker,
            args=(
                text,
            ),
            daemon=True,
        ).start()

    def _speech_worker(
        self,
        text: str,
    ) -> None:
        error = None

        try:
            self.voice_runtime.speak_response(
                text
            )

        except Exception as exc:
            error = str(
                exc
            )

        self.events.put(
            (
                "speech_done",
                error,
            )
        )

    def _resolve_approval(
        self,
        approved: bool,
    ) -> None:
        if (
            self.busy
            or not self.pending_approval
            or self.application
            is None
        ):
            return

        self.pending_approval = False
        self._sync_activity()

        self._hide_approval()

        self._set_busy(
            True
        )

        self._show_thinking()

        threading.Thread(
            target=self._approval_worker,
            args=(
                approved,
                self._new_ticket(resolving=True),
            ),
            daemon=True,
        ).start()

    def _approval_worker(
        self,
        approved: bool,
        ticket=None,
    ) -> None:
        capturing = self._begin_capture()
        try:
            result = (
                self.application
                .resolve_pending_approval(
                    approved
                )
            )

        except Exception as exc:
            result = ApplicationTurn(
                status="error",
                answer=str(
                    exc
                ),
            )
        finally:
            notices = self._end_capture(capturing)
        self.events.put(
            (
                "turn_result",
                result,
                ticket, notices,
            )
        )

    # --------------------------------------------------
    # Thinking indicator
    # --------------------------------------------------

    def _show_thinking(
        self,
        text: str = "",
    ) -> None:
        """
        Show a deliberately minimal activity indicator.

        The chat already establishes that Mairon is replying; animated dots
        communicate liveness without repeatedly spelling out "Mairon is
        thinking".
        """

        self.thinking_visible = True
        self.thinking_step = 0

        self.thinking_panel.grid(
            row=2,
            column=0,
            sticky="w",
            padx=30,
            pady=(
                0,
                4,
            ),
        )

        self._animate_thinking()

    def _animate_thinking(
        self,
    ) -> None:
        if not self.thinking_visible:
            return

        frames = (
            ".",
            "..",
            "...",
        )

        self.thinking_label.config(
            text=frames[
                self.thinking_step
                % len(
                    frames
                )
            ]
        )

        self.thinking_step += 1

        self.thinking_after_id = (
            self.root.after(
                360,
                self._animate_thinking,
            )
        )

    def _hide_thinking(
        self,
    ) -> None:
        self.thinking_visible = False

        if self.thinking_after_id:
            try:
                self.root.after_cancel(
                    self.thinking_after_id
                )

            except Exception:
                pass

        self.thinking_after_id = None
        self.thinking_panel.grid_forget()

    # --------------------------------------------------
    # Event processing
    # --------------------------------------------------

    def _poll_events(
        self,
    ) -> None:
        try:
            while True:
                event = (
                    self.events.get_nowait()
                )

                self._handle_event(
                    event
                )

        except queue.Empty:
            pass

        self.root.after(
            75,
            self._poll_events,
        )

    def _poll_research_deliveries(
        self,
    ) -> None:
        self._research_delivery_after_id = None

        delivery_visit = self._visit
        try:
            can_deliver = bool(
                self.application is not None
                and not self.busy
                and not self.pending_approval
                and not self.voice_recording
                and not self.speaking
            )

            if can_deliver:
                result = (
                    self.application
                    .poll_research_delivery()
                )

                if result is not None:
                    self._handle_turn_result(
                        result, delivery_visit=delivery_visit,
                    )

        except Exception:
            self._delivery_failed(delivery_visit)

        finally:
            try:
                self._research_delivery_after_id = (
                    self.root.after(
                        1000,
                        self._poll_research_deliveries,
                    )
                )

            except tk.TclError:
                self._research_delivery_after_id = None

    @_presentation
    def _delivery_failed(self, visit):
        self._record_diagnostic_event(diag.Event("delivery_failed", diag.now()), visit)

    def _handle_event(
        self,
        event,
    ) -> None:
        kind = event[
            0
        ]

        payload = (
            event[
                1
            ]
            if len(
                event
            ) > 1
            else None
        )

        if kind == "agent_status":
            self._observe_agent(payload, event[2] if len(event) > 2 else None)

            self._fit_footer()

        elif kind == "application_ready":
            self._agent_check_pending = False
            self._revoke_diagnostics()
            self._config_owner = self._config_sample = None
            self.application = payload
            self._title_owner = event[2] if len(event) > 2 else None

            status = (
                self.application.session_status()
            )

            self._startup_failed = False

            self._append_system_message(
                self._greeting(
                    status[
                        "user_name"
                    ]
                )
            )

            self._append_system_message(
                "Mairon desktop client is ready."
            )

            self._set_status(
                "Ready",
                "success_text",
            )

            self.voice_button.set_enabled(
                True
            )

            self.current_session_id = str(
                status.get(
                    "session_id",
                    "",
                )
                or ""
            )

            self._bind_diagnostics(status)
            self._fit_footer()
            self._refresh_recent_chats()
            self._focus_composer()

            if self._research_delivery_after_id is None:
                self._research_delivery_after_id = (
                    self.root.after(
                        350,
                        self._poll_research_deliveries,
                    )
                )

        elif kind == "bootstrap_error":
            self._agent_check_pending = False
            self._hide_thinking()
            self._startup_failed = True
            self._fit_footer()

            self._set_status(
                "Startup failed",
                "danger_text",
            )

            self._append_system_message(
                "Startup failed: "
                + str(
                    payload
                )
            )

            messagebox.showerror(
                "Mairon startup failed",
                str(
                    payload
                ),
            )

        elif kind == "turn_result":
            self._hide_thinking()

            self._set_busy(
                False
            )

            self._handle_turn_result(
                payload, ticket=event[2] if len(event) > 2 else None,
                notices=event[3] if len(event) > 3 else (),
            )

        elif kind == "voice_transcript":
            transcript = str(
                payload
                or ""
            ).strip()

            if not transcript:
                self.busy = False

                self.send_button.set_enabled(
                    True
                )

                self.voice_button.set_enabled(
                    True
                )

                self.composer_hint.config(
                    text=(
                        "Enter to send • Shift+Enter for a new line "
                        "• click mic to talk"
                    )
                )

                self._set_status(
                    "Ready",
                    "success_text",
                )

                self._append_system_message(
                    "No speech recognised."
                )

                return

            self._append_user_message(
                transcript
            )

            self.composer_hint.config(
                text="Voice request sent"
            )

            self._set_status(
                "Thinking",
                "accent_text",
            )

            self._show_thinking()

            threading.Thread(
                target=self._submit_worker,
                args=(
                    transcript,
                    "voice",
                    self._new_ticket(),
                ),
                daemon=True,
            ).start()

        elif kind == "voice_error":
            self.voice_recording = False
            self.busy = False

            self._restore_voice_button()

            self.send_button.set_enabled(
                True
            )

            self.voice_button.set_enabled(
                True
            )

            self.composer_hint.config(
                text=(
                    "Enter to send • Shift+Enter for a new line "
                    "• click mic to talk"
                )
            )

            self._set_status(
                "Voice error",
                "danger_text",
            )

            self._append_system_message(
                "Voice input failed: "
                + str(
                    payload
                    or ""
                )
            )

        elif kind == "voice_status":
            status_text = str(
                payload
                or ""
            ).strip()

            if status_text:
                self._set_status(
                    status_text,
                    "accent_text",
                )

        elif kind == "speech_done":
            self.speaking = False
            self.busy = False

            self.send_button.set_enabled(
                not self.pending_approval
            )

            self.voice_button.set_enabled(
                not self.pending_approval
            )

            self.composer_hint.config(
                text=(
                    "Enter to send • Shift+Enter for a new line "
                    "• click mic to talk"
                )
            )

            if payload:
                self._append_system_message(
                    "TTS failed: "
                    + str(
                        payload
                    )
                )

                self._set_status(
                    "Voice error",
                    "danger_text",
                )

            else:
                self._set_status(
                    "Ready",
                    "success_text",
                )

            self._focus_composer()

        elif kind == "debug":
            # A private completion signal, never a message parser.
            if (payload is _TITLE_APPLIED and len(event) == 3 and event[2] is not None
                    and event[2] is getattr(self, "_title_owner", None)):
                try:
                    print("[Session] Semantic title: applied.")
                except (OSError, ValueError, AttributeError):
                    pass
                self._refresh_current_chat_title()
                self._refresh_recent_chats()

    # --------------------------------------------------
    # Result rendering
    # --------------------------------------------------

    def _handle_turn_result(
        self,
        result: ApplicationTurn,
        *, ticket=None, notices=(), delivery_visit=None,
    ) -> None:

        if result.status in {
            "cloud_approval_required",
            "action_approval_required",
        }:
            self.pending_approval = True
            self._sync_activity()

            self.send_button.set_enabled(
                False
            )

            self.voice_button.set_enabled(
                False
            )

            self._show_approval(
                title=(
                    result.approval_title
                    or "Approval required"
                ),
                detail=(
                    result.approval_detail
                    or result.reason
                    or ""
                ),
            )

            self._set_status(
                "Waiting for approval",
                "warning_text",
            )

            self._update_turn_diagnostics(result, ticket, notices, delivery_visit)
            return

        if result.answer:
            try:
                if result.status == "system":
                    self._append_system_message(result.answer)
                else:
                    self._append_mairon_message(result.answer)
            except Exception:
                if ticket is not None and ticket is self._ticket:
                    self._ticket = None
                raise

        self._update_turn_diagnostics(result, ticket, notices, delivery_visit)
        try:
            self._refresh_current_chat_title()
            self._refresh_recent_chats()

            # Semantic title generation runs on an isolated background thread.
            # Refresh a couple of times after the answer so the nicer title
            # appears without blocking Mairon's response.
            self.root.after(
                1200,
                self._refresh_current_chat_title,
            )

            self.root.after(
                1200,
                self._refresh_recent_chats,
            )

            self.root.after(
                3500,
                self._refresh_current_chat_title,
            )

            self.root.after(
                3500,
                self._refresh_recent_chats,
            )
        except Exception:
            pass

        if (
            result.channel == "voice"
            and result.answer
            and result.status == "answered"
        ):
            self._start_speaking(
                result.answer
            )

            return

        if result.status == "error":
            self._set_status(
                "Error",
                "danger_text",
            )

        else:
            self._set_status(
                "Ready",
                "success_text",
            )

        self.send_button.set_enabled(
            not self.pending_approval
        )

        self.voice_button.set_enabled(
            not self.pending_approval
        )

        self.composer_hint.config(
            text=(
                "Enter to send • Shift+Enter for a new line "
                "• click mic to talk"
            )
        )

        self._focus_composer()

    # --------------------------------------------------
    # Approval UI
    # --------------------------------------------------

    def _show_approval(
        self,
        *,
        title: str,
        detail: str,
    ) -> None:
        self.approval_title.config(
            text=title
        )

        self.approval_detail.config(
            text=detail
        )
        self.approval_view.yview_moveto(0)
        self.approval_panel.grid(
            row=3,
            column=0,
            sticky="ew",
            padx=self._approval_margin,
            pady=(
                4,
                4,
            ),
        )

    def _hide_approval(
        self,
    ) -> None:
        self.approval_panel.grid_forget()

    # --------------------------------------------------
    # Chat helpers
    # --------------------------------------------------

    def _append_user_message(
        self,
        text: str,
    ) -> None:
        self.chat.add_message(
            role="user",
            text=text,
        )

    def _append_mairon_message(
        self,
        text: str,
    ) -> None:
        self.chat.add_message(
            role="mairon",
            text=text,
        )

    def _append_system_message(
        self,
        text: str,
    ) -> None:
        self.chat.add_message(
            role="system",
            text=text,
        )

    # --------------------------------------------------
    # State / title bar
    # --------------------------------------------------

    def _set_busy(
        self,
        busy: bool,
    ) -> None:
        self.busy = bool(
            busy
        )

        self.send_button.set_enabled(
            not self.busy
            and not self.pending_approval
        )

        self.voice_button.set_enabled(
            (
                self.voice_recording
            )
            or (
                not self.busy
                and not self.pending_approval
                and self.application
                is not None
            )
        )

        if self.busy:
            self._set_status(
                "Thinking",
                "accent_text",
            )

    def _set_status(
        self,
        text: str,
        role: str,
    ) -> None:
        self._sync_activity()
        self.status_label.config(
            text=text
        )

        _foreground(self.status_dot, self.theme, role)

    def _windows_top_level_hwnd(self, window=None):
        if os.name != "nt":
            return None
        try:
            child = int((window or self.root).winfo_id())
            return int(ctypes.windll.user32.GetParent(child) or child)
        except (tk.TclError, OSError, AttributeError, ValueError):
            return None

    def _apply_windows_titlebar_theme(self):
        """Request the current colours. Keep failed or unsupported reads explicit."""
        if not getattr(self, "native_windows_chrome", False) or os.name != "nt":
            return
        palette = self.theme_paints.complete

        def colorref(key, default):
            colour = palette.get(key)
            if not colour:
                return default
            red, green, blue = bytes.fromhex(colour[1:])
            return red + (green << 8) + (blue << 16)

        black = "#000000"
        white = "#FFFFFF"
        dark = contrast(white, palette["app_bg"]) > contrast(black, palette["app_bg"])
        attrs = {
            DWMWA_USE_IMMERSIVE_DARK_MODE: int(dark),
            DWMWA_WINDOW_CORNER_PREFERENCE: DWMWCP_ROUND,
            DWMWA_CAPTION_COLOR: colorref("app_bg", MAIRON_DWM_CAPTION_COLOR),
            DWMWA_TEXT_COLOR: colorref("caption_text", MAIRON_DWM_TEXT_COLOR),
            DWMWA_BORDER_COLOR: colorref("border", MAIRON_DWM_BORDER_COLOR),
        }
        self.native_theme_results = {}
        controller = getattr(self, "theme_controller", None)
        for name, window in (("root", self.root), ("editor", getattr(controller, "window", None))):
            if window is None:
                continue
            hwnd = self._windows_top_level_hwnd(window)
            readings = self.native_theme_results[name] = {}
            for attribute, requested in attrs.items():
                sent = received = observed = None
                if hwnd:
                    value = ctypes.c_uint(requested)
                    try:
                        sent = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                            hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value)
                        )
                        value = ctypes.c_uint()
                        received = ctypes.windll.dwmapi.DwmGetWindowAttribute(
                            hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value)
                        )
                        if received == 0:
                            observed = value.value
                    except (AttributeError, OSError, ctypes.ArgumentError):
                        # Missing APIs or Windows refusing one optional decoration.
                        pass
                readings[attribute] = (requested, sent, received, observed)

    def _schedule_chrome(self, delay, paint):
        if not getattr(self, "native_windows_chrome", False) or self.theme_paints.closed:
            return
        if self._chrome_after is not None:
            self.root.after_cancel(self._chrome_after)

        def apply_latest():
            self._chrome_after = None
            paint()

        self._chrome_after = self.root.after(delay, apply_latest)

    def _on_window_map(self, event):
        if event.widget is self.root or event.widget is self.theme_controller.window:
            self._schedule_chrome(20, self._apply_windows_titlebar_theme)

    # --------------------------------------------------
    # Shutdown
    # --------------------------------------------------

    def _on_close(
        self,
    ) -> None:
        self._closing_diagnostics = True
        self._revoke_diagnostics()
        if hasattr(self, "centre"):
            self.centre.close()
        self._hide_thinking()
        self.theme_paints.close()
        if self._chrome_after is not None:
            self.root.after_cancel(self._chrome_after)
            self._chrome_after = None
        self.theme_controller.close()

        # The synchronous width save below supersedes the delayed write.
        # Retire its Tcl command before destroying this particular root.
        if self._sidebar_width_save_after_id is not None:
            self.root.after_cancel(self._sidebar_width_save_after_id)
            self._sidebar_width_save_after_id = None

        if self._research_delivery_after_id is not None:
            try:
                self.root.after_cancel(
                    self._research_delivery_after_id
                )

            except Exception:
                pass

            self._research_delivery_after_id = None

        try:
            _save_sidebar_width(
                self.sidebar_width
            )

        except OSError:
            pass

        try:
            self.voice_runtime.cancel_recording()

        except Exception:
            pass

        self.agent_manager.stop_if_owned()

        self.root.destroy()

    @staticmethod
    def _greeting(
        user_name: str,
    ) -> str:
        hour = (
            datetime.now().hour
        )

        if hour < 12:
            period = "morning"

        elif hour < 18:
            period = "afternoon"

        else:
            period = "evening"

        return (
            f"Good {period}, {user_name}."
        )


def main():
    set_windows_app_identity()

    if not ensure_single_instance_or_activate():
        return

    root = tk.Tk()

    root.iconname(
        "Mairon"
    )

    if APP_ICON_PATH.is_file():
        try:
            root.iconbitmap(
                default=str(
                    APP_ICON_PATH
                )
            )

        except Exception:
            pass

    MaironDesktopApp(
        root, initial_destination="overview"
    )

    root.mainloop()


if __name__ == "__main__":
    main()
