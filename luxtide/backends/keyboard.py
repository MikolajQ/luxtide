"""The keyboard light: UPower, and the desktops that keep their own copy of it.

UPower owns the keyboard backlight (org.freedesktop.UPower.KbdBacklight on
the system bus, no root needed) and reports every change with its source:
"internal" for the firmware's own hotkey, "external" for anyone calling
SetBrightness. A program that writes the LED's file in sysfs itself goes
unreported: UPower notes the level and sends no signal. So the file is
watched as well.

GNOME's settings daemon keeps its own idea of the level and ignores
"external" changes, taking them for its own. Written past it, the level
goes stale there, and its idle dimming then lights the keyboard up again
(it dims to 30 % of a level it thinks is on, and restores it after). So on
GNOME the level is written through gsd-power's Keyboard interface, which
also says who changed what: StepUp, StepDown and Toggle for the keys,
"set property" for the quick settings slider (and for us), "internal" for
the firmware. Plasma's PowerDevil follows every UPower signal, so writing
UPower directly keeps it in step.

desktop_notes() lists what the desktop does with the keyboard light on its
own, for the settings window: what Luxtide works around, and what is
better turned off.
"""

import dataclasses
import logging
import os
import pathlib
import re

from ..i18n import N_, _

log = logging.getLogger(__name__)

UPOWER = "org.freedesktop.UPower"
UPOWER_PATH = "/org/freedesktop/UPower"
KBD_PATH = "/org/freedesktop/UPower/KbdBacklight"
KBD = "org.freedesktop.UPower.KbdBacklight"
GSD = "org.gnome.SettingsDaemon.Power"
GSD_PATH = "/org/gnome/SettingsDaemon/Power"
GSD_KEYBOARD = "org.gnome.SettingsDaemon.Power.Keyboard"
POWERDEVIL = "org.kde.Solid.PowerManagement"
# gsd-power reports these sources for changes made by the user.
GNOME_USER_SOURCES = ("StepUp", "StepDown", "Toggle", "set property")
LEDS = "/sys/class/leds"
UNITS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}


def led_dir(native_path="", root=None):
    """The keyboard light's directory in sysfs: the one UPower names, else
    the first one, as UPower itself picks it."""
    root = root or LEDS
    if native_path:
        path = native_path if os.path.isabs(native_path) else os.path.join(root, native_path)
        if os.path.isdir(path):
            return path
    try:
        names = sorted(name for name in os.listdir(root) if name.endswith("kbd_backlight"))
    except OSError:
        return None
    return os.path.join(root, names[0]) if names else None


def firmware_timeout(path):
    """Seconds after which the keyboard turns its light off by itself, 0
    when it is not known to. Only Dell's driver tells (stop_timeout); other
    firmware may have a timeout of its own that the system never sees."""
    if not path:
        return 0
    try:
        text = pathlib.Path(path, "stop_timeout").read_text().strip()
    except OSError:
        return 0
    match = re.fullmatch(r"(\d+)\s*([smhd]?)", text)
    return int(match[1]) * UNITS[match[2]] if match else 0


def gnome_percent(raw, maximum):
    """gsd_power_backlight_abs_to_percentage, rounding as it does."""
    return (raw * 100 + maximum // 2) // maximum if maximum > 0 else 0


def gnome_raw(percent, maximum):
    """gsd_power_backlight_percentage_to_abs."""
    return (percent * maximum + 50) // 100


@dataclasses.dataclass
class Change:
    """The keyboard light changed."""
    level: int | None          # raw level now, when the signal says
    source: str                # "internal", "external", "file", or gsd-power's source
    via: str                   # "upower", "gnome" or "sysfs"


class KeyboardLight:
    """Reading, writing and watching the keyboard light.

    Buses are luxtide.backends.backlight._Bus objects (or fakes in tests).
    """

    def __init__(self, system_bus, session_bus, dry_run=False):
        self.system = system_bus
        self.session = session_bus
        self.dry_run = dry_run
        self.maximum = 0
        self.firmware_off = 0            # seconds; see firmware_timeout()
        self._dry_level = None
        self._unsubscribe = []
        self._handler = None
        self._monitor = None

    def probe(self):
        """The highest level, 0 when there is no keyboard light."""
        try:
            self.maximum = int(self.system.call(UPOWER, KBD_PATH, KBD, "GetMaxBrightness",
                                                reply="(i)")[0])
        except Exception as error:
            log.debug("no keyboard light from UPower: %s", error)
            self.maximum = 0
        path = led_dir(self._native_path()) if self.maximum > 0 else None
        self.firmware_off = firmware_timeout(path)
        if self._handler is not None:
            self._watch_file(path)       # the light may be a new one
        return max(0, self.maximum)

    def _native_path(self):
        try:
            return str(self.system.get(UPOWER, KBD_PATH, KBD, "NativePath"))
        except Exception:
            return ""                    # older UPower

    @property
    def method(self):
        return "gnome" if self._gnome() else "upower"

    def _gnome(self):
        return self.session is not None and self.session.has_owner(GSD)

    def read(self):
        if self.dry_run and self._dry_level is not None:
            return self._dry_level
        try:
            return int(self.system.call(UPOWER, KBD_PATH, KBD, "GetBrightness",
                                        reply="(i)")[0])
        except Exception as error:
            log.debug("keyboard light unreadable: %s", error)
            return None

    def write(self, level):
        """Set the raw level. Returns the level that should land, or None."""
        level = max(0, min(self.maximum, int(level)))
        if self.dry_run:
            log.info("[dry run] keyboard light -> %d of %d", level, self.maximum)
            self._dry_level = level
            return level
        if self._gnome():
            percent = gnome_percent(level, self.maximum)
            try:
                self.session.call(GSD, GSD_PATH, "org.freedesktop.DBus.Properties", "Set",
                                  "(ssv)", (GSD_KEYBOARD, "Brightness",
                                            _variant("i", percent)))
                return gnome_raw(percent, self.maximum)
            except Exception as error:
                log.debug("keyboard light through GNOME failed (%s); through UPower", error)
        try:
            self.system.call(UPOWER, KBD_PATH, KBD, "SetBrightness", "(i)", (level,))
            return level
        except Exception as error:
            log.warning("could not set the keyboard light: %s", error)
            return None

    def watch(self, handler):
        """handler(Change) for every change, from both UPower and GNOME."""
        self.unwatch()
        self._handler = handler
        if self.maximum > 0:
            self._watch_file(led_dir(self._native_path()))

        def upower(args):
            value, source = args
            handler(Change(int(value), source, "upower"))

        def gnome(args):
            percent, source = args
            level = gnome_raw(percent, self.maximum) if percent >= 0 and self.maximum else None
            handler(Change(level, source, "gnome"))

        self._unsubscribe.append(self.system.subscribe(
            UPOWER, KBD, "BrightnessChangedWithSource", KBD_PATH, upower))
        if self.session is not None:
            self._unsubscribe.append(self.session.subscribe(
                GSD, GSD_KEYBOARD, "BrightnessChanged", GSD_PATH, gnome))

    def _watch_file(self, path):
        """Report writes to the LED's own file; None stops. Those that go
        through UPower show up here too, just before UPower's signal."""
        if self._monitor is not None:
            self._monitor.cancel()
            self._monitor = None
        if path is None:
            return
        from gi.repository import Gio
        file = pathlib.Path(path, "brightness")

        def changed(monitor, _file, _other, event):
            if event != Gio.FileMonitorEvent.CHANGES_DONE_HINT or monitor.is_cancelled():
                return
            try:
                level = int(file.read_text())
            except (OSError, ValueError):
                return                   # the light is going away
            self._handler(Change(level, "file", "sysfs"))

        try:
            self._monitor = Gio.File.new_for_path(str(file)).monitor_file(
                Gio.FileMonitorFlags.NONE, None)
            self._monitor.connect("changed", changed)
        except Exception as error:
            log.debug("cannot watch %s: %s", file, error)

    def watch_power(self, handler):
        """handler() when the computer goes on or off mains power, and
        handler(None) when a keyboard light comes or goes."""
        def properties(args):
            interface, changed, __ = args
            if interface == UPOWER and "OnBattery" in changed:
                handler("power")

        def devices(args):
            if str(args[0]).startswith(KBD_PATH):
                handler("devices")

        self._unsubscribe.append(self.system.subscribe(
            UPOWER, "org.freedesktop.DBus.Properties", "PropertiesChanged", UPOWER_PATH,
            properties))
        for signal in ("DeviceAdded", "DeviceRemoved"):
            self._unsubscribe.append(self.system.subscribe(
                UPOWER, UPOWER, signal, UPOWER_PATH, devices))

    def unwatch(self):
        for unsubscribe in self._unsubscribe:
            try:
                unsubscribe()
            except Exception:
                pass
        self._unsubscribe = []
        self._handler = None
        self._watch_file(None)


def _variant(signature, value):
    from gi.repository import GLib
    return GLib.Variant(signature, value)


# --- what the desktop does by itself ------------------------------------------


@dataclasses.dataclass
class Note:
    text: str
    warning: bool = False            # True: better turned off; False: for information
    command: tuple = ()              # opens the desktop's settings for it
    button: str = ""


KDE_POWER = ("systemsettings", "kcm_powerdevilprofilesconfig")
GNOME_POWER = ("gnome-control-center", "power")
PROFILES = (("AC", N_("on AC power")), ("Battery", N_("on battery")),
            ("LowBattery", N_("on low battery")))
# PowerDevil's defaults on a laptop (powerdevilsettingsdefaults.cpp).
KDE_DIM_DEFAULTS = {"AC": 300, "Battery": 120, "LowBattery": 60}


def read_kconfig(paths_):
    """{group: {key: value}} from KDE config files; later files win. Groups
    keep KConfig's nesting as written: "AC][Keyboard"."""
    groups = {}
    for path in paths_:
        try:
            lines = pathlib.Path(path).read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        group = ""
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("[") and line.endswith("]"):
                group = line[1:-1]
                continue
            if "=" in line:
                key, value = line.split("=", 1)
                key = key.split("[", 1)[0].strip()       # drop [$i] and locale markers
                groups.setdefault(group, {})[key] = value.strip()
    return groups


def powerdevil_config(environ=None):
    environ = os.environ if environ is None else environ
    home = environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    dirs = [d for d in (environ.get("XDG_CONFIG_DIRS") or "/etc/xdg").split(":") if d]
    return read_kconfig([os.path.join(d, "powerdevilrc") for d in reversed(dirs)]
                        + [os.path.join(home, "powerdevilrc")])


def _true(value):
    return str(value).strip().lower() in ("true", "1", "yes")


def duration(seconds):
    if seconds < 60:
        return _("{seconds} s").format(seconds=seconds)
    minutes, rest = divmod(int(seconds), 60)
    return (_("{minutes} min {seconds} s").format(minutes=minutes, seconds=rest) if rest
            else _("{minutes} min").format(minutes=minutes))


def kde_notes(groups, idle_off, idle_seconds):
    notes = []
    profiles = [_(text) for name, text in PROFILES
                if _true(groups.get(f"{name}][Keyboard", {})
                         .get("UseProfileSpecificKeyboardBrightness", "false"))]
    if profiles:
        notes.append(Note(
            _("Plasma sets the keyboard light itself when the power source changes "
              "(“Keyboard brightness” in its power settings, {profiles}). Luxtide puts its "
              "own level back a moment later; turn that setting off to avoid the "
              "flicker.").format(profiles=", ".join(profiles)),
            True, KDE_POWER, _("Power Management…")))
    if idle_off:
        sooner = []
        for name, text in PROFILES[:2]:
            display = groups.get(f"{name}][Display", {})
            if not _true(display.get("DimDisplayWhenIdle", "true")):
                continue
            try:
                seconds = int(display.get("DimDisplayIdleTimeoutSec",
                                          KDE_DIM_DEFAULTS[name]))
            except ValueError:
                continue
            if 0 < seconds < idle_seconds:
                sooner.append(_("after {duration} {profile}").format(
                    duration=duration(seconds), profile=_(text)))
        if sooner:
            notes.append(Note(
                _("Plasma turns the keyboard light off sooner, when it dims the screen: "
                  "{when}.").format(when=", ".join(sooner)),
                False, KDE_POWER, _("Power Management…")))
    return notes


def gnome_notes(idle_off, idle_seconds, settings=None):
    """settings(schema, key) -> value, or None when unavailable."""
    if not idle_off:
        return []
    settings = settings or _gsettings
    if not settings("org.gnome.settings-daemon.plugins.power", "idle-dim"):
        return []
    delay = settings("org.gnome.desktop.session", "idle-delay")
    if delay is None:
        return []
    dim = 60 if delay == 0 else delay // 2           # gsd-power-manager.c, idle_configure
    if dim < 10 or dim >= idle_seconds:
        return []
    return [Note(_("GNOME dims the keyboard light with the screen after {duration}, "
                   "before Luxtide turns it off.").format(duration=duration(dim)),
                 False, GNOME_POWER, _("Power settings…"))]


def _gsettings(schema, key):
    try:
        from gi.repository import Gio
        source = Gio.SettingsSchemaSource.get_default()
        if source is None or source.lookup(schema, True) is None:
            return None
        return Gio.Settings.new(schema).get_value(key).unpack()
    except Exception:
        return None


def desktop_notes(idle_off, idle_seconds, environ=None):
    environ = os.environ if environ is None else environ
    desktop = environ.get("XDG_CURRENT_DESKTOP", "").lower().split(":")
    if "kde" in desktop:
        return kde_notes(powerdevil_config(environ), idle_off, idle_seconds)
    if "gnome" in desktop:
        return gnome_notes(idle_off, idle_seconds)
    return []
