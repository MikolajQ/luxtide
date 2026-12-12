"""The settings window, plus the small "pause for…" dialog used by the tray.

Changes apply as you make them: the window rewrites the settings file a
moment after the last edit and the daemon reloads it by itself.
"""

import copy
import datetime as dt
import os
import shutil
import sys
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from .. import (SETTINGS_APP_ID, autostart, config as config_module, locate,  # noqa: E402
               paths, policy, solar, weather)
from ..backends import keyboard as keyboard_backend  # noqa: E402
from ..client import Client, DaemonError, DaemonUnavailable  # noqa: E402
from ..config import METHODS, ConfigError, DisplaySettings  # noqa: E402
from ..i18n import _  # noqa: E402
from ..prefs import load_ui_prefs, remember  # noqa: E402
from . import chart  # noqa: E402

SAVE_DELAY_MS = 600
PREVIEW_DELAY_MS = 200
PREVIEW_RENEW_S = 10
ACCENT = (0.21, 0.52, 0.89, 1.0)

CSS = """
.section-title { font-weight: bold; margin-top: 10px; }
.panel { border: 1px solid alpha(currentColor, 0.14); border-radius: 12px; padding: 14px 16px; }
.big-level { font-size: 2.4em; font-weight: 300; }
.dim { opacity: 0.65; }
.small { font-size: 0.9em; }
.error-text { color: #c01c28; }
.banner { background: alpha(#e5a50a, 0.20); border-radius: 10px; padding: 10px 14px; }
.warning-text { color: #c64600; }
"""

CHART_HINT = _("Drag the round handles to change levels and the square ones to widen or "
               "narrow the ramps.")

MODES = ("time", "elevation")
KEYBOARD_SCHEDULES = ("sun", "hours")
IDLE_CHOICES = (None, True, False)      # automatically, yes, no


def clock(timestamp):
    return time.strftime("%H:%M", time.localtime(timestamp)) if timestamp else "—"


def duration_text(minutes):
    if minutes < 60:
        return f"{minutes} min"
    hours, rest = divmod(minutes, 60)
    return f"{hours} h" + (f" {rest} min" if rest else "")


def open_command(argv):
    """Start a desktop's settings program, if it is installed."""
    if argv and shutil.which(argv[0]):
        Gio.Subprocess.new(list(argv), Gio.SubprocessFlags.NONE)
        return True
    return False


def note_widget(note, max_chars=72):
    """A note about what the desktop does with the keyboard light by itself."""
    row = Gtk.Box(spacing=12)
    text = label(note.text, ("warning-text",) if note.warning else ("dim", "small"), wrap=True,
                 max_chars=max_chars)
    text.set_hexpand(True)
    row.append(text)
    if note.command and shutil.which(note.command[0]):
        button = Gtk.Button(label=note.button, valign=Gtk.Align.CENTER)
        button.connect("clicked", lambda *_args: open_command(note.command))
        row.append(button)
    return row


def label(text="", css=(), xalign=0.0, wrap=False, max_chars=-1):
    widget = Gtk.Label(label=text, xalign=xalign, wrap=wrap, max_width_chars=max_chars)
    for name in css:
        widget.add_css_class(name)
    return widget


def start_daemon():
    """Start the daemon the way a login does (systemd unit, or in place)."""
    try:
        process = Gio.Subprocess.new([autostart.executable(), "autostart"],
                                     Gio.SubprocessFlags.STDOUT_SILENCE
                                     | Gio.SubprocessFlags.STDERR_SILENCE)
        process.wait_async(None, None, None)
        return True
    except GLib.Error:
        return False


class SettingsWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Luxtide")
        self.set_default_size(820, 960)
        self.status = {}
        self.forecast_points = []
        self.forecast_stamp = None
        self.client = None
        self.daemon_up = False
        self.cfg, self.load_error = self._load()
        self.original = copy.deepcopy(self.cfg)
        self.date = dt.date.today()
        self.perceived = True
        self.model = None
        self.model_dirty = True
        self._loading = False
        self._save_source = None
        self._preview_source = None
        self._renew_source = None
        self._trying = None
        self._drag = None
        self._hover = None
        self._backed_up = False
        self._display_keys = None
        self._hint_source = None
        self._locate_window = None
        self._keyboard_notes = None

        self._build()
        self._fill()
        self._load_forecast_cache()
        self._connect_daemon()
        self._watch_config()
        self.connect("close-request", self._on_close)
        GLib.timeout_add_seconds(30, self._refresh_now)

    # --- configuration ---------------------------------------------------------

    def _load(self):
        try:
            return config_module.load(), None
        except ConfigError as error:
            cfg = config_module.Config()
            cfg.source = paths.config_file()
            return cfg, str(error)

    def changed(self):
        """Something in the form changed: redraw, validate, save soon."""
        if self._loading:
            return
        self._update_sensitivity()
        self._update_keyboard()
        try:
            self.cfg.validate()
            self.error_label.set_text("")
            valid = True
        except ConfigError as error:
            self.error_label.set_text(str(error))
            valid = False
        self.model_dirty = True
        self.area.queue_draw()
        if valid:
            if self._save_source:
                GLib.source_remove(self._save_source)
            self._save_source = GLib.timeout_add(SAVE_DELAY_MS, self._save)

    def _save(self):
        self._save_source = None
        path = self.cfg.source or paths.config_file()
        if self.load_error and not self._backed_up and path.exists():
            backup = path.with_name(f"{path.name}.broken-{time.strftime('%Y%m%d-%H%M%S')}")
            shutil.copy2(path, backup)
            self._backed_up = True
            self.load_error = None
            self.banner_text.set_text(
                _("The unreadable file was kept as {name}.").format(name=backup.name))
        try:
            config_module.save(self.cfg, path)
            self.path_label.set_text(_("Saved to {path}").format(path=short_path(path)))
        except OSError as error:
            self.error_label.set_text(_("Could not save: {error}").format(error=error))
        return False

    def _watch_config(self):
        """Pick up changes made elsewhere: by hand, or by the daemon when it
        follows this computer's location. Without this, the next save from
        this window would put the old values back."""
        path = self.cfg.source or paths.config_file()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._config_monitor = Gio.File.new_for_path(str(path.parent)).monitor_directory(
                Gio.FileMonitorFlags.WATCH_MOVES, None)
        except (GLib.Error, OSError):
            return
        self._config_monitor.connect("changed", self._config_event)
        self._config_reload_source = None

    def _config_event(self, monitor, file, other, event):
        path = self.cfg.source or paths.config_file()
        names = {file.get_basename(), other.get_basename() if other else None}
        if path.name not in names:
            return
        if self._config_reload_source:
            GLib.source_remove(self._config_reload_source)
        self._config_reload_source = GLib.timeout_add(400, self._config_reload)

    def _config_reload(self):
        self._config_reload_source = None
        if self._save_source or self.load_error:
            return False                     # our own pending save wins
        path = self.cfg.source or paths.config_file()
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return False
        if text == config_module.render(self.cfg):
            return False                     # what we wrote ourselves
        try:
            fresh = config_module.parse(text, path)
            fresh.validate()
        except ConfigError:
            return False                     # half-edited by hand; wait for the next save
        fresh.source = path
        self.cfg = fresh
        self._fill()
        self.model_dirty = True
        self.area.queue_draw()
        self.path_label.set_text(_("Reloaded {path}: changed outside this window")
                                 .format(path=short_path(path)))
        return False

    # --- layout ----------------------------------------------------------------

    def _build(self):
        header = Gtk.HeaderBar()
        self.set_titlebar(header)
        self.resume_button = Gtk.Button(icon_name="media-playback-start-symbolic",
                                        tooltip_text=_("Back to the schedule"))
        self.resume_button.connect("clicked", lambda *_args: self._call("resume"))
        self.pause_button = Gtk.MenuButton(icon_name="media-playback-pause-symbolic",
                                           tooltip_text=_("Pause automatic brightness"))
        self.pause_button.set_popover(self._build_pause_popover())
        header.pack_end(self.pause_button)
        header.pack_end(self.resume_button)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10,
                          margin_top=16, margin_bottom=20, margin_start=20, margin_end=20)
        self.content = content
        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, child=content)
        self.set_child(scroller)

        content.append(self._build_status())
        content.append(self._build_chart())
        content.append(self._section(_("Levels"), self._build_levels()))
        content.append(self._section(_("Transition"), self._build_transition()))
        content.append(self._section(_("Weather"), self._build_weather()))
        content.append(self._section(_("Location"), self._build_location()))
        content.append(self._expander(_("Displays"), self._build_displays()))
        content.append(self._expander(_("DDC/CI monitors"), self._build_ddc()))
        content.append(self._expander(_("Laptop backlight"), self._build_backlight()))
        self.keyboard_expander = self._expander(_("Keyboard light"), self._build_keyboard())
        content.append(self.keyboard_expander)
        content.append(self._expander(_("General"), self._build_general()))
        content.append(self._build_footer())

    def _section(self, title, child):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.append(label(title, ("section-title",)))
        child.add_css_class("panel")
        box.append(child)
        return box

    def _expander(self, title, child):
        expander = Gtk.Expander(label=title, margin_top=8)
        child.add_css_class("panel")
        child.set_margin_top(6)
        expander.set_child(child)
        return expander

    def _grid(self):
        return Gtk.Grid(column_spacing=14, row_spacing=10)

    def _row(self, grid, row, text, widget, hint=None):
        """Returns the row's widgets, to show or hide them together."""
        name = label(text)
        grid.attach(name, 0, row, 1, 1)
        grid.attach(widget, 1, row, 1, 1)
        widgets = [name, widget]
        if hint:
            # A bounded natural width leaves the spare room to the controls.
            note = label(hint, ("dim", "small"), wrap=True, max_chars=34)
            grid.attach(note, 2, row, 1, 1)
            widgets.append(note)
        return widgets

    def _time_entry(self, callback):
        """A time of day as HH:MM; callback(minutes) once it is valid."""
        entry = Gtk.Entry(width_chars=6, max_width_chars=6, halign=Gtk.Align.START,
                          placeholder_text="18:00")

        def changed(widget):
            minutes = config_module.clock_minutes(widget.get_text())
            if minutes is None:
                widget.add_css_class("error")
            else:
                widget.remove_css_class("error")
                callback(minutes)
        entry.connect("changed", changed)
        return entry

    def _switch(self, callback):
        switch = Gtk.Switch(halign=Gtk.Align.START, valign=Gtk.Align.CENTER)
        switch.connect("notify::active", lambda w, _p: callback(w.get_active()))
        return switch

    def _spin(self, low, high, step, digits, callback):
        adjustment = Gtk.Adjustment(value=low, lower=low, upper=high, step_increment=step,
                                    page_increment=step * 10)
        spin = Gtk.SpinButton(adjustment=adjustment, digits=digits, numeric=True,
                              halign=Gtk.Align.START)
        adjustment.connect("value-changed", lambda a: callback(a.get_value()))
        return spin

    # --- status ----------------------------------------------------------------

    def _build_status(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.banner = Gtk.Box(spacing=12)
        self.banner.add_css_class("banner")
        self.banner_text = label("", wrap=True)
        self.banner_text.set_hexpand(True)
        self.banner_button = Gtk.Button(label=_("Start"), valign=Gtk.Align.CENTER)
        self.banner_button.connect("clicked", self._start_daemon)
        self.banner.append(self.banner_text)
        self.banner.append(self.banner_button)
        box.append(self.banner)

        self.location_banner = Gtk.Box(spacing=12, visible=False)
        self.location_banner.add_css_class("banner")
        text = label(_("Where are you? With the reference city of your time zone the sun "
                       "times are roughly right, but the weather cannot be used."), wrap=True)
        text.set_hexpand(True)
        button = Gtk.Button(label=_("Find my location…"), valign=Gtk.Align.CENTER)
        button.connect("clicked", self._open_locate)
        self.location_banner.append(text)
        self.location_banner.append(button)
        box.append(self.location_banner)

        self.ambient_banner = Gtk.Box(spacing=12, visible=False)
        self.ambient_banner.add_css_class("banner")
        text = label(_("GNOME's automatic brightness is off. Its light sensor would set the "
                       "built-in panel too, and the two would fight. To let the sensor decide "
                       "instead, turn off “Control the built-in panel” under Laptop backlight "
                       "below, then turn automatic brightness back on in GNOME's power "
                       "settings."), wrap=True)
        text.set_hexpand(True)
        buttons = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                          valign=Gtk.Align.CENTER)
        button = Gtk.Button(label=_("Power settings…"))
        button.connect("clicked", self._open_power_settings)
        buttons.append(button)
        button = Gtk.Button(label=_("Got it"))
        button.connect("clicked", self._dismiss_ambient)
        buttons.append(button)
        self.ambient_banner.append(text)
        self.ambient_banner.append(buttons)
        box.append(self.ambient_banner)

        row = Gtk.Box(spacing=16)
        self.level_label = label("—", ("big-level",))
        row.append(self.level_label)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2,
                       valign=Gtk.Align.CENTER)
        self.mode_label = label("")
        self.detail_label = label("", ("dim",), wrap=True)
        text.append(self.mode_label)
        text.append(self.detail_label)
        row.append(text)
        box.append(row)
        return box

    def _open_power_settings(self, *_args):
        open_command(keyboard_backend.GNOME_POWER)

    def _dismiss_ambient(self, *_args):
        remember("ambient_notice_seen", True)
        self.ambient_banner.set_visible(False)

    def _update_status(self):
        s = self.status
        self.ambient_banner.set_visible(
            bool(self.daemon_up and s.get("gnome_ambient_off"))
            and not load_ui_prefs().get("ambient_notice_seen"))
        if self.load_error:
            self.banner_text.set_text(
                _("The settings file could not be read: {error}\nThe defaults are shown; "
                  "the first change replaces the file (a copy is kept).")
                .format(error=self.load_error))
            self.banner_button.set_visible(False)
            self.banner.set_visible(True)
        elif not self.daemon_up:
            self.banner_text.set_text(_("The background service is not running, so "
                                        "nothing adjusts the brightness right now."))
            self.banner_button.set_visible(True)
            self.banner.set_visible(True)
        elif s.get("config_error"):
            self.banner_text.set_text(_("The service rejected the settings: {error}")
                                      .format(error=s["config_error"]))
            self.banner_button.set_visible(False)
            self.banner.set_visible(True)
        else:
            self.banner.set_visible(False)

        if not self.daemon_up or "level" not in s:
            self.level_label.set_text("—")
            self.mode_label.set_text(_("Service not running") if not self.daemon_up else "")
            self.detail_label.set_text("")
            self.resume_button.set_visible(False)
            self.pause_button.set_sensitive(self.daemon_up)
            return
        mode, until = s["mode"], s.get("until", 0)
        keys = mode == "auto" and s.get("keys_level", -1) >= 0
        self.level_label.set_text(f"{s['keys_level'] if keys else s['level']} %")
        texts = {"auto": _("Following the sun"),
                 "override": (_("Manual until {time}").format(time=clock(until)) if until
                              else _("Manual")),
                 "paused": (_("Paused until {time}").format(time=clock(until)) if until
                            else _("Paused until resumed")),
                 "preview": _("Trying a level")}
        if keys:
            until = s.get("keys_until", 0)
            what = (_("Brightness keys") if s.get("keys_all")
                    else _("Built-in display, brightness keys"))
            texts["auto"] = (_("{what} until {time}").format(what=what, time=clock(until))
                             if until else what)
        self.mode_label.set_text(texts.get(mode, mode))
        details = []
        if mode == "auto" and s.get("next_change") and not keys:
            details.append(_("Next {level} % at {time}").format(
                level=s["next_level"], time=clock(s["next_change"])))
        elif mode != "auto" or keys:
            details.append(_("Schedule says {level} %").format(level=s.get("scheduled")))
        if s.get("sunrise"):
            details.append(_("sunrise {sunrise}, sunset {sunset}").format(
                sunrise=clock(s["sunrise"]), sunset=clock(s["sunset"])))
        if s.get("weather_enabled") and s.get("cloud", -1) >= 0:
            change = round((s.get("factor", 1) - 1) * 100)
            details.append(_("cloud {cloud} %").format(cloud=f"{s['cloud']:.0f}")
                           + (f" ({change:+d} %)" if change else ""))
        self.detail_label.set_text(" · ".join(details))
        self.resume_button.set_visible(mode in ("override", "paused") or keys)
        self.pause_button.set_sensitive(True)

    # --- pause popover -----------------------------------------------------------

    def _build_pause_popover(self):
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=8,
                      margin_bottom=8, margin_start=8, margin_end=8)
        box.append(label(_("Pause automatic brightness"), ("section-title",)))
        self.preset_box = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE,
                                      max_children_per_line=4, column_spacing=6,
                                      row_spacing=6)
        box.append(self.preset_box)
        custom = Gtk.Box(spacing=6)
        self.pause_minutes = Gtk.SpinButton.new_with_range(1, 1440, 5)
        self.pause_minutes.set_value(load_ui_prefs().get("last_pause_minutes", 45))
        custom.append(label(_("For")))
        custom.append(self.pause_minutes)
        custom.append(label(_("minutes")))
        go = Gtk.Button(label=_("Pause"))
        go.add_css_class("suggested-action")
        go.connect("clicked", self._pause_custom)
        custom.append(go)
        box.append(custom)
        for text, until in ((_("Until the next phase"), policy.NEXT_PHASE),
                            (_("Until resumed"), policy.FOREVER)):
            button = Gtk.Button(label=text)
            button.connect("clicked", lambda _b, u=until: self._pause(u))
            box.append(button)
        popover.set_child(box)
        popover.connect("show", lambda *_args: self._fill_presets())
        self.pause_popover = popover
        return popover

    def _fill_presets(self):
        while child := self.preset_box.get_first_child():
            self.preset_box.remove(child)
        for minutes in self.cfg.tray_pause_presets:
            button = Gtk.Button(label=duration_text(minutes))
            button.connect("clicked", lambda _b, m=minutes: self._pause(int(time.time() + m * 60)))
            self.preset_box.append(button)

    def _pause_custom(self, *_args):
        minutes = int(self.pause_minutes.get_value())
        remember("last_pause_minutes", minutes)
        self._pause(int(time.time() + minutes * 60))

    def _pause(self, until):
        self.pause_popover.popdown()
        self._call("pause", until)

    # --- chart -------------------------------------------------------------------

    def _build_chart(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.area = Gtk.DrawingArea(content_height=270, hexpand=True)
        self.area.set_draw_func(self._draw)
        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._drag_begin)
        drag.connect("drag-update", self._drag_update)
        drag.connect("drag-end", self._drag_end)
        self.area.add_controller(drag)
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._motion)
        motion.connect("leave", self._leave)
        self.area.add_controller(motion)
        frame = Gtk.Frame(child=self.area)
        box.append(frame)

        bar = Gtk.Box(spacing=6)
        previous = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text=_("Previous day"))
        previous.connect("clicked", lambda *_args: self._shift_date(-1))
        following = Gtk.Button(icon_name="go-next-symbolic", tooltip_text=_("Next day"))
        following.connect("clicked", lambda *_args: self._shift_date(1))
        self.date_label = label("", xalign=0.5)
        self.date_label.set_size_request(130, -1)
        today = Gtk.Button(label=_("Today"))
        today.connect("clicked", lambda *_args: self._set_date(dt.date.today()))
        # Translators: the winter solstice, as a short date.
        winter = Gtk.Button(label=_("Dec 21"))
        winter.connect("clicked", lambda *_args: self._set_date(dt.date(dt.date.today().year, 12, 21)))
        # Translators: the summer solstice, as a short date.
        summer = Gtk.Button(label=_("Jun 21"))
        summer.connect("clicked", lambda *_args: self._set_date(dt.date(dt.date.today().year, 6, 21)))
        for widget in (previous, self.date_label, following, today, winter, summer):
            bar.append(widget)
        spacer = Gtk.Box(hexpand=True)
        bar.append(spacer)
        d = config_module.Config()
        reset = Gtk.Button(
            label=_("Reset curve"),
            tooltip_text=_("Back to the default curve: {day} / {twilight} / {night} %, "
                           "ramps of ±{minutes} min, geometric shape. Location, "
                           "weather and displays stay as they are.").format(
                day=d.day, twilight=d.twilight, night=d.night, minutes=d.margin_minutes))
        reset.connect("clicked", self._reset_curve)
        bar.append(reset)
        perceived = Gtk.CheckButton(label=_("Perceived scale"), active=True,
                                    tooltip_text=_("Vertical axis in CIE lightness, "
                                                   "closer to what the eye sees"))
        perceived.connect("toggled", self._toggle_perceived)
        bar.append(perceived)
        box.append(bar)
        self.chart_hint = label(CHART_HINT, ("dim", "small"), wrap=True)
        box.append(self.chart_hint)
        return box

    def _reset_curve(self, *_args):
        if not config_module.reset_curve(self.cfg):
            self._flash_hint(_("The curve already has the default values."))
            return
        self._fill()
        self.changed()
        if self._trying:
            self._schedule_preview()
        self._flash_hint(_("Curve back to the defaults. “Undo my changes” at the bottom "
                           "restores the curve you had when this window opened."))

    def _flash_hint(self, text, seconds=10):
        """Show a note under the chart for a while, then the usual hint again."""
        self.chart_hint.set_text(text)
        if self._hint_source:
            GLib.source_remove(self._hint_source)

        def restore():
            self._hint_source = None
            self.chart_hint.set_text(CHART_HINT)
            return False
        self._hint_source = GLib.timeout_add_seconds(seconds, restore)

    def _shift_date(self, days):
        self._set_date(self.date + dt.timedelta(days=days))

    def _set_date(self, date):
        self.date = date
        self.date_label.set_text(date.strftime("%a %d %b %Y"))
        self.model_dirty = True
        self.area.queue_draw()

    def _toggle_perceived(self, button):
        self.perceived = button.get_active()
        self.model_dirty = True
        self.area.queue_draw()

    def _refresh_now(self):
        self.model_dirty = True
        self.area.queue_draw()
        return True

    def _ensure_model(self):
        if self.model_dirty or self.model is None:
            try:
                self.model = chart.build_model(self.cfg, self.date, self.forecast_points,
                                               time.time(), self.perceived)
            except (ConfigError, ValueError) as error:
                self.model = None
                self.chart_error = str(error)
            self.model_dirty = False
        return self.model

    def _draw(self, area, cr, width, height):
        model = self._ensure_model()
        color = area.get_color()
        fg = (color.red, color.green, color.blue, color.alpha)
        if model is None:
            cr.set_source_rgba(*fg)
            cr.move_to(20, height / 2)
            cr.show_text(getattr(self, "chart_error", _("No location")))
            return
        model.hover = self._hover
        model.active = self._drag[0].name if self._drag else None
        chart.draw(cr, width, height, model, fg=fg, accent=ACCENT)

    def _drag_begin(self, gesture, x, y):
        model = self._ensure_model()
        if model is None:
            return
        handle = chart.hit(model, self.area.get_width(), self.area.get_height(), x, y)
        if handle is None:
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            return
        self._drag = (handle, x, y)

    def _drag_update(self, gesture, dx, dy):
        if not self._drag or self.model is None:
            return
        handle, x0, y0 = self._drag
        geometry = chart.Geometry(self.area.get_width(), self.area.get_height(), self.model)
        if handle.axis == "y":
            level = geometry.level(y0 + dy)
            self.level_adjustments[handle.name].set_value(level)
        else:
            timestamp = geometry.timestamp(x0 + dx)
            rise, set_ = self.model.sunrise, self.model.sunset
            if rise is None or set_ is None:
                return
            noon = (rise + set_) / 2
            distance = (timestamp - rise) if handle.timestamp < noon else (set_ - timestamp)
            self.margin_spin.set_value(max(5, min(240, round(distance / 60))))

    def _drag_end(self, *_args):
        self._drag = None
        self.area.queue_draw()

    def _motion(self, controller, x, y):
        model = self._ensure_model()
        if model is None:
            return
        geometry = chart.Geometry(self.area.get_width(), self.area.get_height(), model)
        timestamp = geometry.timestamp(x)
        curve = model.adjusted or model.base
        self._hover = (timestamp, chart.value_at(curve, timestamp))
        over = chart.hit(model, self.area.get_width(), self.area.get_height(), x, y)
        self.area.set_cursor_from_name(
            "grabbing" if self._drag else ("grab" if over else "default"))
        self.area.queue_draw()

    def _leave(self, *_args):
        self._hover = None
        self.area.queue_draw()

    # --- levels ------------------------------------------------------------------

    def _build_levels(self):
        grid = self._grid()
        self.level_adjustments = {}
        self.try_buttons = {}
        names = (("day", _("Day")), ("twilight", _("At sunrise and sunset")),
                 ("night", _("Night")))
        for row, (name, text) in enumerate(names):
            adjustment = Gtk.Adjustment(value=50, lower=1, upper=100, step_increment=1,
                                        page_increment=10)
            scale = Gtk.Scale(adjustment=adjustment, hexpand=True, draw_value=False)
            scale.set_size_request(260, -1)
            spin = Gtk.SpinButton(adjustment=adjustment, numeric=True)
            try_button = Gtk.ToggleButton(label=_("Try"),
                                          tooltip_text=_("Show this level on the displays "
                                                         "for a moment"))
            try_button.connect("toggled", self._try_toggled, name)
            adjustment.connect("value-changed", self._level_changed, name)
            grid.attach(label(text), 0, row, 1, 1)
            grid.attach(scale, 1, row, 1, 1)
            grid.attach(spin, 2, row, 1, 1)
            grid.attach(try_button, 3, row, 1, 1)
            self.level_adjustments[name] = adjustment
            self.try_buttons[name] = try_button
        grid.attach(label(_("Percent of the display's range. 1 % is the floor: zero can "
                            "switch some backlights off entirely."), ("dim", "small"), wrap=True),
                    0, 3, 4, 1)
        self.step_spin = self._spin(1, 50, 1, 0, lambda v: self._set("step", int(v)))
        grid.attach(label(_("Step")), 0, 4, 1, 1)
        step_box = Gtk.Box(spacing=10)
        step_box.append(self.step_spin)
        step_box.append(label(_("% of the current level, at least 1 point: Brighter and "
                                "Dimmer, the scroll wheel over the tray icon and, on GNOME and "
                                "Plasma, the brightness keys"), ("dim", "small"), wrap=True,
                              max_chars=60))
        grid.attach(step_box, 1, 4, 3, 1)
        return grid

    def _level_changed(self, adjustment, name):
        if self._loading:
            return
        setattr(self.cfg, name, int(adjustment.get_value()))
        self.changed()
        if self._trying == name:
            self._schedule_preview()

    def _try_toggled(self, button, name):
        if self._loading:
            return
        if button.get_active():
            for other, widget in self.try_buttons.items():
                if other != name and widget.get_active():
                    self._loading = True
                    widget.set_active(False)
                    self._loading = False
            self._trying = name
            if not self._preview_now():
                self._loading = True
                button.set_active(False)
                self._loading = False
                self._trying = None
                return
            if self._renew_source:
                GLib.source_remove(self._renew_source)
            self._renew_source = GLib.timeout_add_seconds(PREVIEW_RENEW_S, self._renew)
        elif self._trying == name:
            self._stop_trying()

    def _preview_now(self):
        if not self._trying:
            return False
        level = int(self.level_adjustments[self._trying].get_value())
        return self._call("preview", level)

    def _schedule_preview(self):
        if self._preview_source:
            GLib.source_remove(self._preview_source)
        self._preview_source = GLib.timeout_add(PREVIEW_DELAY_MS, self._preview_later)

    def _preview_later(self):
        self._preview_source = None
        self._preview_now()
        return False

    def _renew(self):
        if not self._trying:
            self._renew_source = None
            return False
        self._preview_now()
        return True

    def _stop_trying(self):
        self._trying = None
        if self._renew_source:
            GLib.source_remove(self._renew_source)
            self._renew_source = None
        if self.daemon_up:
            self._call("end_preview")

    # --- transition -------------------------------------------------------------

    def _build_transition(self):
        grid = self._grid()
        self.mode_dropdown = Gtk.DropDown.new_from_strings(
            [_("Around sunrise and sunset"), _("By the height of the sun")])
        self.mode_dropdown.connect("notify::selected", self._mode_changed)
        self._row(grid, 0, _("Ramps"), self.mode_dropdown)

        self.smooth_check = Gtk.CheckButton(label=_("Smooth (otherwise jump between levels)"))
        self.smooth_check.connect("toggled", lambda b: self._set("smooth", b.get_active()))
        grid.attach(self.smooth_check, 1, 1, 2, 1)

        self.margin_spin = self._spin(5, 240, 5, 0,
                                      lambda v: self._set("margin_minutes", int(v)))
        self.margin_label = label(_("Ramp length"))
        grid.attach(self.margin_label, 0, 2, 1, 1)
        grid.attach(self.margin_spin, 1, 2, 1, 1)
        self.margin_hint = label(_("minutes before and after sunrise and sunset"),
                                 ("dim", "small"))
        grid.attach(self.margin_hint, 2, 2, 1, 1)

        self.elevation_box = Gtk.Box(spacing=8)
        self.elevation_spins = {}
        for name, text in (("night_elevation", _("night below")),
                           ("twilight_elevation", _("twilight at")),
                           ("day_elevation", _("day above"))):
            spin = self._spin(-18, 30, 0.5, 1, lambda v, n=name: self._set(n, float(v)))
            self.elevation_spins[name] = spin
            self.elevation_box.append(label(text))
            self.elevation_box.append(spin)
            self.elevation_box.append(label("°"))
        self.elevation_label = label(_("Sun height"))
        grid.attach(self.elevation_label, 0, 3, 1, 1)
        grid.attach(self.elevation_box, 1, 3, 2, 1)

        self.shape_adjustment = Gtk.Adjustment(value=100, lower=0, upper=100,
                                               step_increment=1, page_increment=10)
        shape = Gtk.Scale(adjustment=self.shape_adjustment, hexpand=True, draw_value=False)
        shape.add_mark(0, Gtk.PositionType.BOTTOM, _("linear"))
        shape.add_mark(67, Gtk.PositionType.BOTTOM, "≈ CIE L*")
        shape.add_mark(100, Gtk.PositionType.BOTTOM, _("geometric"))
        self.shape_adjustment.connect(
            "value-changed", lambda a: self._set("curve_shape", round(a.get_value() / 100, 2)))
        self._row(grid, 4, _("Ramp shape"), shape)
        grid.attach(label(_("Geometric looks even to the eye on displays whose units are "
                            "linear in light; linear lingers bright and then drops."),
                          ("dim", "small"), wrap=True), 1, 5, 2, 1)
        return grid

    def _mode_changed(self, dropdown, _param):
        self._set("mode", MODES[dropdown.get_selected()])

    def _set(self, name, value):
        if self._loading:
            return
        setattr(self.cfg, name, value)
        self.changed()

    def _update_sensitivity(self):
        elevation = self.cfg.mode == "elevation"
        for widget in (self.margin_spin, self.margin_label, self.margin_hint):
            widget.set_visible(not elevation)
        for widget in (self.elevation_box, self.elevation_label):
            widget.set_visible(elevation)
        manual = not self.use_zone_check.get_active()
        self.latitude_spin.set_sensitive(manual)
        self.longitude_spin.set_sensitive(manual)
        for widget in self.weather_widgets:
            widget.set_sensitive(self.cfg.weather_enabled)

    # --- weather -----------------------------------------------------------------

    def _build_weather(self):
        grid = self._grid()
        self.weather_switch = self._switch(lambda v: self._set("weather_enabled", v))
        self._row(grid, 0, _("Dim on cloudy days"), self.weather_switch)

        self.strength_adjustment = Gtk.Adjustment(value=config_module.Config.weather_strength, lower=0, upper=90,
                                                  step_increment=1, page_increment=5)
        strength = Gtk.Scale(adjustment=self.strength_adjustment, hexpand=True,
                             draw_value=True, digits=0)
        strength.set_format_value_func(lambda _s, v: f"−{int(v)} %")
        strength.add_mark(config_module.Config.weather_strength, Gtk.PositionType.BOTTOM, None)
        self.strength_adjustment.connect(
            "value-changed", lambda a: self._set("weather_strength", int(a.get_value())))
        self._row(grid, 1, _("At full cloud cover"), strength)
        strength_hint = label(_("Thinner cloud dims proportionally less. The effect fades "
                                "out towards night and never goes below the night level."),
                              ("dim", "small"), wrap=True)
        grid.attach(strength_hint, 1, 2, 2, 1)

        self.refresh_spin = self._spin(15, 1440, 15, 0,
                                       lambda v: self._set("weather_refresh_minutes", int(v)))
        self._row(grid, 3, _("Refresh every"), self.refresh_spin,
                  _("minutes (the local model updates every 3 hours; hourly catches each "
                    "run promptly)"))

        status_row = Gtk.Box(spacing=10)
        self.weather_label = label("", ("dim",), wrap=True)
        self.weather_label.set_hexpand(True)
        refresh = Gtk.Button(label=_("Refresh now"))
        refresh.connect("clicked", lambda *_args: self._call("refresh_weather"))
        status_row.append(self.weather_label)
        status_row.append(refresh)
        grid.attach(status_row, 0, 4, 3, 1)
        grid.attach(label(_("Forecast from open-meteo.com. It receives your location "
                            "rounded to about 1 km, and nothing else."), ("dim", "small"),
                          wrap=True),
                    0, 5, 3, 1)
        self.weather_blocked_label = label(
            _("Off until your location is set (Location, below): cloud cover in the "
              "reference city of your time zone says little about your sky."),
            ("warning-text",), wrap=True)
        grid.attach(self.weather_blocked_label, 0, 6, 3, 1)
        self.weather_widgets = [strength, self.refresh_spin, refresh, strength_hint]
        return grid

    def _update_weather_label(self):
        s = self.status
        blocked = self.cfg.weather_enabled and self.cfg.latitude is None
        self.weather_blocked_label.set_visible(blocked)
        if not self.cfg.weather_enabled:
            text = _("Off.")
        elif blocked:
            text = _("Waiting for your location.")
        elif not self.daemon_up:
            text = _("The service fetches the forecast once it runs.")
        elif s.get("cloud", -1) >= 0:
            change = round((s.get("factor", 1) - 1) * 100)
            text = _("Cloud cover now {cloud} %, brightness {change} %. "
                     "Updated {time} ({provider}).").format(
                cloud=f"{s['cloud']:.0f}", change=f"{change:+d}",
                time=clock(s.get("weather_updated")), provider=weather.PROVIDER)
        elif s.get("weather_error"):
            text = _("No forecast: {error}").format(error=s["weather_error"])
        else:
            text = _("No forecast yet.")
        self.weather_label.set_text(text)

    def _load_forecast_cache(self):
        cached = weather.load_cache()
        if cached:
            self.forecast_points = list(zip(cached.times, cached.cloud))

    def _load_forecast(self):
        try:
            __, points = self.client.forecast()
            self.forecast_points = list(points)
        except (DaemonUnavailable, DaemonError):
            self._load_forecast_cache()
        self.model_dirty = True
        self.area.queue_draw()

    # --- location ----------------------------------------------------------------

    def _build_location(self):
        grid = self._grid()
        find_row = Gtk.Box(spacing=12)
        find = Gtk.Button(label=_("Find my location…"))
        find.add_css_class("suggested-action")
        find.connect("clicked", self._open_locate)
        self.location_source_label = label("", ("dim",), wrap=True)
        self.location_source_label.set_hexpand(True)
        find_row.append(find)
        find_row.append(self.location_source_label)
        grid.attach(find_row, 0, 0, 3, 1)
        self.location_warning = label("", ("warning-text",), wrap=True)
        grid.attach(self.location_warning, 0, 1, 3, 1)

        self.use_zone_check = Gtk.CheckButton(label=_("Use the reference city of my time zone"))
        self.use_zone_check.connect("toggled", self._zone_toggled)
        grid.attach(self.use_zone_check, 0, 2, 3, 1)
        self.latitude_spin = self._spin(-90, 90, 0.01, 4,
                                        lambda v: self._set_location("latitude", v))
        self.longitude_spin = self._spin(-180, 180, 0.01, 4,
                                         lambda v: self._set_location("longitude", v))
        self._row(grid, 3, _("Latitude"), self.latitude_spin, _("degrees, north positive"))
        self._row(grid, 4, _("Longitude"), self.longitude_spin, _("degrees, east positive"))
        self.timezone_entry = Gtk.Entry(hexpand=False, width_chars=24)
        self.timezone_entry.connect("changed", self._timezone_changed)
        self._row(grid, 5, _("Time zone"), self.timezone_entry, _("empty = follow the system"))
        self.follow_location_switch = self._switch(self._follow_changed)
        self._row(grid, 6, _("Keep it up to date"), self.follow_location_switch,
                  _("for laptops: asks the location service at start-up and when the "
                    "network changes, and takes only fixes within 3 km"))
        self.location_note = label("", ("dim", "small"), wrap=True)
        grid.attach(self.location_note, 0, 7, 3, 1)
        return grid

    def _open_locate(self, *_args):
        from .locate_window import LocateWindow
        if self._locate_window is not None:
            self._locate_window.present()
            return
        try:
            lat, lon, source = self.cfg.location()
        except ConfigError:
            lat, lon, source = 52.0, 19.0, "timezone"
        window = LocateWindow(self, (lat, lon, source == "config"), self._location_chosen)
        window.connect("close-request", lambda *_args: setattr(self, "_locate_window", None))
        self._locate_window = window
        window.present()

    def _location_chosen(self, latitude, longitude, method, place, accuracy):
        self.cfg.set_location(latitude, longitude, method, place=place, accuracy=accuracy)
        self._loading = True
        self.use_zone_check.set_active(False)
        self.latitude_spin.set_value(self.cfg.latitude)
        self.longitude_spin.set_value(self.cfg.longitude)
        self._loading = False
        self._fill_location_note()
        self.changed()

    def _follow_changed(self, value):
        if self._loading:
            return
        self.cfg.location_follow = value
        self._fill_location_note()
        self.changed()

    def _zone_toggled(self, check):
        if self._loading:
            return
        if check.get_active():
            self.cfg.latitude = self.cfg.longitude = None
            self.cfg.location_method = self.cfg.location_place = ""
            self.cfg.location_accuracy = 0
        else:
            self.cfg.set_location(self.latitude_spin.get_value(),
                                  self.longitude_spin.get_value(), "manual")
        self._fill_location_note()
        self.changed()

    def _set_location(self, name, value):
        if self._loading or self.use_zone_check.get_active():
            return
        self.cfg.set_location(self.latitude_spin.get_value(), self.longitude_spin.get_value(),
                              "manual")
        self._fill_location_note()
        self.changed()

    def _timezone_changed(self, entry):
        if self._loading:
            return
        text = entry.get_text().strip()
        if text:
            try:
                solar.load_timezone(text)
            except Exception:
                entry.add_css_class("error")
                return
        entry.remove_css_class("error")
        self.cfg.timezone = text
        self._fill_location_note()
        self.changed()

    def _fill_location_note(self):
        c = self.cfg
        zone = c.zone_name()
        coords = solar.zone_coordinates(zone)
        self.location_banner.set_visible(c.latitude is None)
        if c.latitude is None:
            self.location_source_label.set_text("")
            city = zone.split("/")[-1].replace("_", " ")
            if coords:
                self.location_warning.set_text(
                    _("Using {city}, the reference city of {zone}. Sunrise and sunset may "
                      "be off by up to half an hour, and the weather correction stays off: "
                      "cloud cover there says little about your sky.").format(
                        city=city, zone=zone))
            else:
                self.location_warning.set_text(
                    _("{zone} has no reference city: find your location or enter "
                      "coordinates.").format(zone=zone))
            self.location_warning.set_visible(True)
        else:
            source = locate.describe_source(c.location_method, c.location_place,
                                            c.location_accuracy, c.location_updated)
            self.location_source_label.set_text(source)
            rough = c.location_method == "geoclue" and c.location_accuracy and \
                not locate.good_for_weather(c.location_accuracy)
            self.location_warning.set_text(
                _("This position is only a rough estimate: search for your town or click "
                  "on the map for a better one.") if rough else "")
            self.location_warning.set_visible(bool(rough))
        error = self.status.get("location_error") if c.location_follow else ""
        note = (_("Coordinates stay on this computer, except for the rounded weather "
                  "request and the location service's Wi-Fi lookup.") if c.location_follow
                else _("Coordinates stay on this computer, except for the rounded weather "
                       "request."))
        if error:
            note = _("Last automatic update failed: {error}").format(error=error) + "\n" + note
        self.location_note.set_text(note)
        if hasattr(self, "weather_blocked_label"):
            self._update_weather_label()

    # --- displays ----------------------------------------------------------------

    def _build_displays(self):
        self.displays_grid = self._grid()
        self.displays_grid.attach(label(_("Start the service to list displays."), ("dim",)),
                                  0, 0, 1, 1)
        return self.displays_grid

    def _update_displays(self):
        outputs = self.status.get("outputs", []) if self.daemon_up else []
        keys = tuple((o["key"], o["label"], o["method"], o.get("note", "")) for o in outputs)
        if keys == self._display_keys:
            return
        self._display_keys = keys
        grid = self.displays_grid
        while child := grid.get_first_child():
            grid.remove(child)
        if not outputs:
            grid.attach(label(_("No controllable display found.") if self.daemon_up
                              else _("Start the service to list displays."), ("dim",)),
                        0, 0, 1, 1)
            return
        grid.attach(label(_("Enabled"), ("dim", "small")), 1, 0, 1, 1)
        grid.attach(label(_("Offset"), ("dim", "small")), 2, 0, 1, 1)
        for row, output in enumerate(outputs, start=1):
            key = output["key"]
            settings = self.cfg.display(key)
            name = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
            name.append(label(output["label"]))
            name.append(label(_("{method} · settings name {key}").format(
                method=output["method"], key=key), ("dim", "small")))
            if output.get("note"):
                name.append(label(output["note"], ("small",), wrap=True, max_chars=50))
            switch = Gtk.Switch(active=settings.enabled, valign=Gtk.Align.CENTER)
            switch.connect("notify::active",
                           lambda w, _p, k=key: self._set_display(k, enabled=w.get_active()))
            offset = Gtk.SpinButton.new_with_range(-50, 50, 1)
            offset.set_value(settings.offset)
            offset.set_tooltip_text(_("Points added to the common level, to match displays"))
            offset.connect("value-changed",
                           lambda w, k=key: self._set_display(k, offset=int(w.get_value())))
            grid.attach(name, 0, row, 1, 1)
            grid.attach(switch, 1, row, 1, 1)
            grid.attach(offset, 2, row, 1, 1)

    def _set_display(self, key, **changes):
        current = copy.deepcopy(self.cfg.display(key))
        for name, value in changes.items():
            setattr(current, name, value)
        if current.is_default():
            self.cfg.displays.pop(key, None)
        else:
            self.cfg.displays[key] = current
        self.changed()

    # --- DDC -----------------------------------------------------------------------

    def _build_ddc(self):
        grid = self._grid()
        self.ddc_widgets = {}

        def ddc_set(name, value):
            if self._loading:
                return
            setattr(self.cfg.ddc, name, value)
            self.changed()

        self.ddc_widgets["enabled"] = self._switch(lambda v: ddc_set("enabled", v))
        self._row(grid, 0, _("Control monitors over DDC/CI"), self.ddc_widgets["enabled"])
        rows = (("repeats", _("Repeat each write"), 1, 10, 1, 0,
                 _("times; against monitors that silently drop frames")),
                ("retries", _("Retries on error"), 1, 20, 1, 0, _("per write")),
                ("sleep_multiplier", _("Bus delay multiplier"), 0.1, 10, 0.1, 1,
                 "ddcutil --sleep-multiplier"),
                ("settle", _("Pause between repeats"), 0, 5, 0.1, 1, _("seconds")),
                ("refresh_minutes", _("Re-write while dimmed every"), 0, 1440, 1, 0,
                 _("minutes, 0 = never")),
                ("restore_level", _("Monitor falls back to"), 1, 100, 1, 0,
                 _("% by itself (no periodic re-writes at this level)")))
        for row, (name, text, low, high, step, digits, hint) in enumerate(rows, start=1):
            convert = int if digits == 0 else float
            spin = self._spin(low, high, step, digits,
                              lambda v, n=name, c=convert: ddc_set(n, c(v)))
            self.ddc_widgets[name] = spin
            self._row(grid, row, text, spin, hint)
        self.ddc_widgets["wake_burst"] = self._switch(lambda v: ddc_set("wake_burst", v))
        self._row(grid, 7, _("Re-assert after wake-up"), self.ddc_widgets["wake_burst"],
                  _("for monitors that restore their own brightness seconds after waking"))
        self.ddc_widgets["skip_ddc_checks"] = self._switch(
            lambda v: ddc_set("skip_ddc_checks", v))
        self._row(grid, 8, _("Skip ddcutil's checks"), self.ddc_widgets["skip_ddc_checks"],
                  _("faster writes, quieter journal"))
        mccs = Gtk.Entry(width_chars=6)
        mccs.connect("changed", lambda e: ddc_set("mccs", e.get_text().strip()))
        self.ddc_widgets["mccs"] = mccs
        self._row(grid, 9, _("MCCS version"), mccs, _("e.g. 2.0, empty = detect"))
        return grid

    # --- backlight ---------------------------------------------------------------

    def _build_backlight(self):
        grid = self._grid()
        self.backlight_switch = self._switch(lambda v: self._set("backlight_enabled", v))
        self._row(grid, 0, _("Control the built-in panel"), self.backlight_switch)
        self.method_dropdown = Gtk.DropDown.new_from_strings(
            [_("Automatic"), "GNOME Shell", "GNOME (Mutter)", "KDE Plasma", "logind", "sysfs"])
        self.method_dropdown.connect(
            "notify::selected",
            lambda d, _p: self._set("backlight_method", METHODS[d.get_selected()]))
        self._row(grid, 1, _("Through"), self.method_dropdown,
                  _("the desktop's own interface keeps its brightness slider in sync"))
        self.follow_switch = self._switch(lambda v: self._set("backlight_follow_manual", v))
        self._row(grid, 2, _("Respect brightness keys"), self.follow_switch,
                  _("a change made with the keys holds until the next phase"))
        return grid

    # --- keyboard light ------------------------------------------------------------

    def _build_keyboard(self):
        grid = self._grid()
        self.kbd_switch = self._switch(self._keyboard_toggled)
        self._row(grid, 0, _("Off by day, on at night"), self.kbd_switch,
                  _("at the level last set with the keys; a key press holds until the "
                    "light is next due to change"))
        self.kbd_when = Gtk.DropDown.new_from_strings(
            [_("From sunset to sunrise"), _("At set hours")])
        self.kbd_when.set_halign(Gtk.Align.START)
        self.kbd_when.connect("notify::selected", lambda d, _p: self._set(
            "keyboard_schedule", KEYBOARD_SCHEDULES[d.get_selected()]))
        # Translators: when the keyboard light is on; followed by a choice.
        self._row(grid, 1, _("On"), self.kbd_when)
        self.kbd_sunset = self._spin(-180, 180, 5, 0,
                                     lambda v: self._set("keyboard_after_sunset", int(v)))
        self.kbd_sun_rows = self._row(grid, 2, _("Comes on"), self.kbd_sunset,
                                      _("minutes after sunset (negative: before)"))
        self.kbd_sunrise = self._spin(-180, 180, 5, 0,
                                      lambda v: self._set("keyboard_after_sunrise", int(v)))
        self.kbd_sun_rows += self._row(grid, 3, _("Goes off"), self.kbd_sunrise,
                                       _("minutes after sunrise"))
        self.kbd_on_at = self._time_entry(lambda m: self._set("keyboard_on_at", m))
        self.kbd_hour_rows = self._row(grid, 4, _("Comes on at"), self.kbd_on_at,
                                       _("the same time for both: always on"))
        self.kbd_off_at = self._time_entry(lambda m: self._set("keyboard_off_at", m))
        self.kbd_hour_rows += self._row(grid, 5, _("Goes off at"), self.kbd_off_at)
        self.kbd_idle = Gtk.DropDown.new_from_strings([_("Automatically"), _("Yes"), _("No")])
        self.kbd_idle.connect("notify::selected", lambda d, _p: self._set(
            "keyboard_idle_off", IDLE_CHOICES[d.get_selected()]))
        self.kbd_idle_spin = self._spin(5, 3600, 1, 0,
                                        lambda v: self._set("keyboard_idle_seconds", int(v)))
        idle_box = Gtk.Box(spacing=10)
        idle_box.append(self.kbd_idle)
        idle_box.append(self.kbd_idle_spin)
        idle_box.append(label(_("seconds")))
        self._row(grid, 6, _("Off when idle"), idle_box,
                  _("without typing or touching the mouse; back on at the first touch"))
        self.kbd_status = label("", ("dim",), wrap=True)
        grid.attach(self.kbd_status, 0, 7, 3, 1)
        self.kbd_notes = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        grid.attach(self.kbd_notes, 0, 8, 3, 1)
        return grid

    def _keyboard_toggled(self, value):
        if self._loading:
            return
        self.cfg.keyboard_enabled = value
        self.cfg.keyboard_offer = False          # decided: no need to ask
        self.changed()

    def _update_keyboard(self):
        s = self.status if self.daemon_up else {}
        c = self.cfg
        present = s.get("kbd_present")
        known = "kbd_present" in s
        usable = c.keyboard_enabled and (present or not known)
        firmware_off = s.get("kbd_firmware_off", 0)
        idle_off = (not firmware_off) if c.keyboard_idle_off is None else c.keyboard_idle_off
        self.kbd_switch.set_sensitive(present or not known)
        for widget in (self.kbd_when, self.kbd_sunset, self.kbd_sunrise, self.kbd_on_at,
                       self.kbd_off_at, self.kbd_idle):
            widget.set_sensitive(usable)
        self.kbd_idle_spin.set_sensitive(usable and idle_off)
        hours = c.keyboard_schedule == "hours"
        for widget in self.kbd_sun_rows:
            widget.set_visible(not hours)
        for widget in self.kbd_hour_rows:
            widget.set_visible(hours)
        maximum = s.get("kbd_max", 0)
        level = s.get("kbd_level", -1)
        if not known:
            text = (_("Start the service to control the keyboard light.")
                    if not self.daemon_up else "")
        elif not present:
            text = _("No keyboard light found here. Only lights the system can set are "
                     "supported: UPower sees none on this computer.")
        elif not c.keyboard_enabled:
            text = _("Keyboard light found, levels 0–{maximum}.").format(maximum=maximum)
        else:
            mode = s.get("kbd_mode")
            shown = (_("{level} of {maximum}").format(level=level, maximum=maximum)
                     if level >= 0 else _("unknown"))
            following = s.get("kbd_next")
            if mode == "day":
                text = _("Off; comes on at {time}.").format(time=clock(following))
            elif mode == "night" and following:
                text = _("On at {level}; goes off at {time}.").format(
                    level=shown, time=clock(following))
            elif mode == "night":
                text = _("On at {level}.").format(level=shown)
            elif mode == "manual":
                text = _("Set with the keys to {level} until {time}.").format(
                    level=shown, time=clock(s.get("kbd_until")))
            elif mode == "idle":
                text = _("Off while nobody types.")
            else:
                text = ""
            if c.keyboard_idle_off is None and firmware_off:
                text += "\n" + _("The keyboard turns its light off by itself after "
                                 "{seconds} s without typing, so Luxtide leaves that to "
                                 "it.").format(seconds=firmware_off)
            elif idle_off and not s.get("kbd_idle"):
                text += "\n" + _("This desktop does not report idle time, so “Off when "
                                 "idle” cannot work here.")
        self.kbd_status.set_text(text)
        notes = keyboard_backend.desktop_notes(idle_off, c.keyboard_idle_seconds) \
            if usable else []
        texts = tuple(note.text for note in notes)
        if texts != self._keyboard_notes:
            self._keyboard_notes = texts
            while child := self.kbd_notes.get_first_child():
                self.kbd_notes.remove(child)
            for note in notes:
                self.kbd_notes.append(note_widget(note))
        self.kbd_notes.set_visible(bool(notes))

    def show_keyboard(self):
        self.keyboard_expander.set_expanded(True)
        GLib.idle_add(lambda: (self.kbd_switch.grab_focus(), False)[1])

    # --- general -----------------------------------------------------------------

    def _build_general(self):
        grid = self._grid()
        self.tray_switch = self._switch(lambda v: self._set("tray_enabled", v))
        self._row(grid, 0, _("Tray icon"), self.tray_switch,
                  _("on GNOME this needs the AppIndicator extension"))
        self.show_level_switch = self._switch(lambda v: self._set("tray_show_level", v))
        self._row(grid, 1, _("Show the percentage"), self.show_level_switch,
                  _("next to the icon on GNOME, inside it on other desktops"))
        self.presets_entry = Gtk.Entry(width_chars=20)
        self.presets_entry.connect("changed", self._presets_changed)
        self._row(grid, 2, _("Pause durations"), self.presets_entry,
                  _("minutes, comma separated, offered in the tray menu"))
        self.autostart_switch = Gtk.Switch(halign=Gtk.Align.START, valign=Gtk.Align.CENTER)
        self.autostart_switch.connect("notify::active", self._autostart_changed)
        self._row(grid, 3, _("Start at login"), self.autostart_switch,
                  _("also in the tray menu and in the desktop's startup settings"))
        return grid

    def _presets_changed(self, entry):
        if self._loading:
            return
        try:
            values = sorted({int(v) for v in entry.get_text().replace(";", ",").split(",")
                             if v.strip()})
            if not values or any(not 1 <= v <= 1440 for v in values):
                raise ValueError
        except ValueError:
            entry.add_css_class("error")
            return
        entry.remove_css_class("error")
        self.cfg.tray_pause_presets = values[:8]
        self.changed()

    def _autostart_changed(self, switch, _param):
        if self._loading:
            return
        try:
            autostart.set_enabled(switch.get_active())
        except OSError as error:
            self.error_label.set_text(
                _("Could not change start at login: {error}").format(error=error))

    # --- footer --------------------------------------------------------------------

    def _build_footer(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=12)
        self.error_label = label("", ("error-text",), wrap=True)
        box.append(self.error_label)
        row = Gtk.Box(spacing=8)
        self.path_label = label("", ("dim", "small"), wrap=True)
        self.path_label.set_hexpand(True)
        undo = Gtk.Button(label=_("Undo my changes"),
                          tooltip_text=_("Restore the settings as they were when this "
                                         "window opened"))
        undo.connect("clicked", self._undo)
        open_file = Gtk.Button(label=_("Open file"))
        open_file.connect("clicked", self._open_file)
        row.append(self.path_label)
        row.append(open_file)
        row.append(undo)
        box.append(row)
        return box

    def _undo(self, *_args):
        self.cfg = copy.deepcopy(self.original)
        self._fill()
        self._loading = False
        self.changed()

    def _open_file(self, *_args):
        path = self.cfg.source or paths.config_file()
        if not path.exists():
            config_module.save(self.cfg, path)
        Gtk.FileLauncher.new(Gio.File.new_for_path(str(path))).launch(self, None, None, None)

    # --- filling the form --------------------------------------------------------

    def _fill(self):
        self._loading = True
        c = self.cfg
        for name in ("day", "twilight", "night"):
            self.level_adjustments[name].set_value(getattr(c, name))
        self.step_spin.set_value(c.step)
        self.mode_dropdown.set_selected(MODES.index(c.mode))
        self.smooth_check.set_active(c.smooth)
        self.margin_spin.set_value(c.margin_minutes)
        for name, spin in self.elevation_spins.items():
            spin.set_value(getattr(c, name))
        self.shape_adjustment.set_value(round(c.curve_shape * 100))
        self.weather_switch.set_active(c.weather_enabled)
        self.strength_adjustment.set_value(c.weather_strength)
        self.refresh_spin.set_value(c.weather_refresh_minutes)
        self.use_zone_check.set_active(c.latitude is None)
        try:
            lat, lon, __ = c.location()
        except ConfigError:
            lat, lon = 0.0, 0.0
        self.latitude_spin.set_value(lat)
        self.longitude_spin.set_value(lon)
        self.timezone_entry.set_text(c.timezone)
        self.timezone_entry.set_placeholder_text(
            _("system ({zone})").format(zone=solar.system_timezone_name() or "UTC"))
        self.follow_location_switch.set_active(c.location_follow)
        self._fill_location_note()
        d = c.ddc
        self.ddc_widgets["enabled"].set_active(d.enabled)
        for name in ("repeats", "retries", "sleep_multiplier", "settle", "refresh_minutes",
                     "restore_level"):
            self.ddc_widgets[name].set_value(getattr(d, name))
        self.ddc_widgets["wake_burst"].set_active(d.wake_burst)
        self.ddc_widgets["skip_ddc_checks"].set_active(d.skip_ddc_checks)
        self.ddc_widgets["mccs"].set_text(d.mccs)
        self.backlight_switch.set_active(c.backlight_enabled)
        self.method_dropdown.set_selected(METHODS.index(c.backlight_method))
        self.follow_switch.set_active(c.backlight_follow_manual)
        self.kbd_switch.set_active(c.keyboard_enabled)
        self.kbd_when.set_selected(KEYBOARD_SCHEDULES.index(c.keyboard_schedule))
        self.kbd_sunset.set_value(c.keyboard_after_sunset)
        self.kbd_sunrise.set_value(c.keyboard_after_sunrise)
        for entry, minutes in ((self.kbd_on_at, c.keyboard_on_at),
                               (self.kbd_off_at, c.keyboard_off_at)):
            if config_module.clock_minutes(entry.get_text()) != minutes:
                entry.set_text(config_module.clock_text(minutes))
        self.kbd_idle.set_selected(IDLE_CHOICES.index(c.keyboard_idle_off))
        self.kbd_idle_spin.set_value(c.keyboard_idle_seconds)
        self.tray_switch.set_active(c.tray_enabled)
        self.show_level_switch.set_active(c.tray_show_level)
        self.presets_entry.set_text(", ".join(str(p) for p in c.tray_pause_presets))
        self.autostart_switch.set_active(autostart.is_enabled())
        self._set_date(self.date)
        self.path_label.set_text(short_path(c.source or paths.config_file()))
        self._display_keys = None
        self._loading = False
        self._update_sensitivity()
        self._update_status()
        self._update_weather_label()
        self._update_keyboard()

    # --- daemon ------------------------------------------------------------------

    def _connect_daemon(self):
        try:
            self.client = Client()
        except DaemonUnavailable:
            self.client = None
            self._update_status()
            return
        self.client.subscribe(self._on_status)
        self.client.watch(self._daemon_appeared, self._daemon_vanished)

    def _daemon_appeared(self):
        self.daemon_up = True
        try:
            self._on_status(self.client.status())
        except (DaemonUnavailable, DaemonError):
            self.daemon_up = False
        self._load_forecast()

    def _daemon_vanished(self):
        self.daemon_up = False
        self.status = {}
        self._update_status()
        self._update_displays()
        self._update_weather_label()
        self._update_keyboard()

    def _on_status(self, status):
        self.daemon_up = True
        stamp = status.get("weather_updated")
        self.status = status
        self._update_status()
        self._update_displays()
        self._update_keyboard()
        self._fill_location_note()
        if stamp != self.forecast_stamp:
            self.forecast_stamp = stamp
            self._load_forecast()

    def _call(self, method, *args):
        if self.client is None:
            self.error_label.set_text(_("No session bus."))
            return False
        try:
            getattr(self.client, method)(*args)
            return True
        except DaemonUnavailable:
            self.error_label.set_text(_("The service is not running: start it first."))
        except DaemonError as error:
            self.error_label.set_text(str(error))
        return False

    def _start_daemon(self, *_args):
        if not start_daemon():
            self.error_label.set_text(_("Could not start the service; is it installed?"))

    def _on_close(self, *_args):
        if self._trying:
            self._stop_trying()
        if self._save_source:
            GLib.source_remove(self._save_source)
            self._save()
        return False


class PauseWindow(Gtk.ApplicationWindow):
    """"Pause for…" from the tray: any length, or until a time of day."""

    def __init__(self, app):
        super().__init__(application=app, title=_("Pause brightness"), resizable=False)
        self.client = None
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=18,
                      margin_bottom=18, margin_start=18, margin_end=18)
        box.append(label(_("Pause automatic brightness"), ("section-title",)))
        prefs = load_ui_prefs()
        self.for_radio = Gtk.CheckButton(label=_("For"), active=True)
        self.minutes = Gtk.SpinButton.new_with_range(1, 1440, 5)
        self.minutes.set_value(prefs.get("last_pause_minutes", 45))
        row = Gtk.Box(spacing=8)
        row.append(self.for_radio)
        row.append(self.minutes)
        row.append(label(_("minutes")))
        box.append(row)

        self.until_radio = Gtk.CheckButton(label=_("Until"), group=self.for_radio)
        later = time.localtime(time.time() + 3600)
        self.hour = Gtk.SpinButton.new_with_range(0, 23, 1)
        self.hour.set_value(later.tm_hour)
        self.minute = Gtk.SpinButton.new_with_range(0, 59, 5)
        self.minute.set_value(later.tm_min - later.tm_min % 5)
        for spin in (self.hour, self.minute):
            spin.set_wrap(True)
            spin.set_orientation(Gtk.Orientation.VERTICAL)
        row = Gtk.Box(spacing=8)
        row.append(self.until_radio)
        row.append(self.hour)
        row.append(label(":"))
        row.append(self.minute)
        box.append(row)
        self.minutes.connect("value-changed", lambda *_args: self.for_radio.set_active(True))
        self.hour.connect("value-changed", lambda *_args: self.until_radio.set_active(True))
        self.minute.connect("value-changed", lambda *_args: self.until_radio.set_active(True))

        self.message = label("", ("error-text",), wrap=True)
        box.append(self.message)
        buttons = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        cancel = Gtk.Button(label=_("Cancel"))
        cancel.connect("clicked", lambda *_args: self.close())
        ok = Gtk.Button(label=_("Pause"))
        ok.add_css_class("suggested-action")
        ok.connect("clicked", self._pause)
        buttons.append(cancel)
        buttons.append(ok)
        box.append(buttons)
        self.set_child(box)
        self.set_default_widget(ok)

    def _pause(self, *_args):
        if self.for_radio.get_active():
            minutes = int(self.minutes.get_value())
            until = int(time.time() + minutes * 60)
            remember("last_pause_minutes", minutes)
        else:
            now = dt.datetime.now().astimezone()
            target = now.replace(hour=int(self.hour.get_value()),
                                 minute=int(self.minute.get_value()), second=0, microsecond=0)
            if target <= now:
                target += dt.timedelta(days=1)
            until = int(target.timestamp())
        try:
            Client().pause(until)
        except (DaemonUnavailable, DaemonError) as error:
            self.message.set_text(str(error))
            return
        self.close()


class KeyboardOfferWindow(Gtk.ApplicationWindow):
    """Asked once, by the daemon, when it finds a keyboard light."""

    def __init__(self, app):
        super().__init__(application=app, title=_("Keyboard light"), resizable=False)
        try:
            self.cfg, error = config_module.load(), None
        except ConfigError as failure:
            self.cfg, error = None, str(failure)
        defaults = config_module.Config()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=18,
                      margin_bottom=18, margin_start=18, margin_end=18)
        self.content = box
        box.append(label(_("Turn the keyboard light off by day?"), ("section-title",)))
        box.append(label(_("This computer has a keyboard light. Luxtide can turn it off from "
                           "sunrise to sunset, and back on at night at the level you last set "
                           "with the keys; other hours can be set in the settings. The keys "
                           "keep working: a change you make holds until the light is next due "
                           "to change."), wrap=True, max_chars=58))
        seconds = (self.cfg or defaults).keyboard_idle_seconds
        self.idle_check = Gtk.CheckButton(
            label=_("Also turn it off after {seconds} s without typing").format(
                seconds=seconds), active=True)
        from .. import idle
        from ..backends.backlight import _Bus
        try:
            source = idle.available(_Bus(system=False))
        except Exception:
            source = ""
        firmware_off = keyboard_backend.firmware_timeout(keyboard_backend.led_dir())
        self.idle_check.set_visible(bool(source) and not firmware_off)
        box.append(self.idle_check)
        if firmware_off:
            box.append(label(_("The keyboard itself turns its light off after {seconds} s "
                               "without typing.").format(seconds=firmware_off),
                             ("dim",), wrap=True, max_chars=58))
        for note in keyboard_backend.desktop_notes(False, seconds):
            if note.warning:
                box.append(note_widget(note, max_chars=44))
        self.message = label(error or "", ("error-text",), wrap=True, max_chars=58)
        self.message.set_visible(bool(error))
        box.append(self.message)
        bottom = Gtk.Box(spacing=8)
        self.never = Gtk.CheckButton(label=_("Don't ask again"), hexpand=True)
        bottom.append(self.never)
        later = Gtk.Button(label=_("Not now"))
        later.connect("clicked", lambda *_args: self.close())
        turn_on = Gtk.Button(label=_("Turn on"))
        turn_on.add_css_class("suggested-action")
        turn_on.set_sensitive(self.cfg is not None)
        turn_on.connect("clicked", self._turn_on)
        bottom.append(later)
        bottom.append(turn_on)
        box.append(bottom)
        self.set_child(box)
        self.set_default_widget(turn_on)
        self.connect("close-request", self._closing)
        self._decided = False

    def _save(self, **changes):
        try:
            cfg = config_module.load()        # fresh: the settings window may have saved
            for name, value in changes.items():
                setattr(cfg, name, value)
            config_module.save(cfg)
            return True
        except (ConfigError, OSError) as error:
            self.message.set_text(_("Could not save the settings: {error}").format(error=error))
            self.message.set_visible(True)
            return False

    def _turn_on(self, *_args):
        # Ticked, or not offered: automatic; unticked: no.
        idle_off = None if self.idle_check.get_active() or not self.idle_check.get_visible() \
            else False
        if self._save(keyboard_enabled=True, keyboard_offer=False, keyboard_idle_off=idle_off):
            self._decided = True
            self.close()

    def _closing(self, *_args):
        if not self._decided and self.never.get_active() and self.cfg is not None:
            self._save(keyboard_offer=False)
        return False


def short_path(path):
    """A path with the home directory written as ~, as people read it."""
    home = os.path.expanduser("~")
    text = str(path)
    if home not in ("", "/") and (text == home or text.startswith(home + os.sep)):
        return "~" + text[len(home):]
    return text


def save_screenshot(widget, path):
    """Render a widget to PNG (used to check and document the layout)."""
    width, height = widget.get_width(), widget.get_height()
    paintable = Gtk.WidgetPaintable.new(widget)
    snapshot = Gtk.Snapshot()
    # The widget alone has no window background; paint one matching the theme.
    color = widget.get_color()
    dark = (color.red + color.green + color.blue) / 3 > 0.5
    background = Gdk.RGBA()
    background.parse("#242424" if dark else "#fafafa")
    from gi.repository import Graphene
    snapshot.append_color(background, Graphene.Rect().init(0, 0, width, height))
    paintable.snapshot(snapshot, width, height)
    node = snapshot.to_node()
    renderer = widget.get_native().get_renderer()
    texture = renderer.render_texture(node, None)
    texture.save_to_png(path)


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=SETTINGS_APP_ID,
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.window = None

    def do_startup(self):
        Gtk.Application.do_startup(self)
        provider = Gtk.CssProvider()
        provider.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def do_command_line(self, command_line):
        args = command_line.get_arguments()[1:]
        if "--pause" in args:
            PauseWindow(self).present()
            return 0
        if "--offer-keyboard" in args:
            offer = KeyboardOfferWindow(self)
            offer.present()
            if "--screenshot" in args:
                path = args[args.index("--screenshot") + 1]
                GLib.timeout_add(1000, lambda: (save_screenshot(offer.content, path),
                                                self.quit(), False)[2])
            return 0
        if self.window is None:
            self.window = SettingsWindow(self)
        self.window.present()
        if "--locate" in args:
            self.window._open_locate()
        if "--keyboard" in args:
            self.window.show_keyboard()
        if "--screenshot" in args:
            path = args[args.index("--screenshot") + 1]
            expand = "--expand" in args

            def shoot():
                if expand:
                    for expander in self._expanders(self.window.content):
                        expander.set_expanded(True)
                    GLib.timeout_add(600, finish)
                else:
                    finish()
                return False

            def finish():
                dialog = self.window._locate_window
                save_screenshot(dialog.get_child() if dialog else self.window.content, path)
                self.quit()
                return False
            # The map needs time for its tiles to arrive.
            GLib.timeout_add(6000 if "--locate" in args else 1500, shoot)
        return 0

    def _expanders(self, widget):
        child = widget.get_first_child()
        while child is not None:
            if isinstance(child, Gtk.Expander):
                yield child
            child = child.get_next_sibling()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    paths.migrate_legacy()
    return App().run([sys.argv[0], *argv])
