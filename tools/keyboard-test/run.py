"""The real daemon driving a keyboard light on a private bus.

    make test-keyboard
    dbus-run-session -- python3 tools/keyboard-test/run.py . gnome|kde

fake_desktop.py stands in for UPower and, on GNOME, for gsd-power and
Mutter's idle monitor; the system bus is pointed at the private session
bus so the daemon finds the fake UPower there. On Plasma, idle times come
from a fake Wayland compositor (the one the unit tests use) on a real
socket. The location is chosen so that it is midday there now: the light
belongs off. The start window is shortened from 30 s to 3 s.
"""
import datetime as dt
import logging
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time

repo = pathlib.Path(sys.argv[1]).resolve()
mode = sys.argv[2] if len(sys.argv) > 2 else "gnome"
here = pathlib.Path(__file__).parent
os.environ["DBUS_SYSTEM_BUS_ADDRESS"] = os.environ["DBUS_SESSION_BUS_ADDRESS"]
os.environ.pop("WAYLAND_DISPLAY", None)
os.environ["XDG_CURRENT_DESKTOP"] = "GNOME" if mode == "gnome" else "KDE"
tmp = pathlib.Path(tempfile.mkdtemp())
for name in ("config", "state", "cache", "run", "data"):
    (tmp / name).mkdir()
os.environ.update(XDG_CONFIG_HOME=str(tmp / "config"), XDG_STATE_HOME=str(tmp / "state"),
                  XDG_CACHE_HOME=str(tmp / "cache"), XDG_RUNTIME_DIR=str(tmp / "run"),
                  XDG_DATA_HOME=str(tmp / "data"))
# Local solar noon is now at this longitude, on the equator.
utc = dt.datetime.now(dt.timezone.utc)
longitude = (12 - utc.hour - utc.minute / 60) * 15
longitude = (longitude + 180) % 360 - 180
(tmp / "config" / "luxtide").mkdir()
(tmp / "config" / "luxtide" / "config.ini").write_text(
    f"[location]\nlatitude = 0.5\nlongitude = {longitude:.4f}\ntimezone = UTC\n"
    "[ddc]\nenabled = no\n[tray]\nenabled = no\n"
    "[keyboard]\nenabled = yes\nidle_off = yes\nidle_seconds = 30\n")

sys.path.insert(0, str(repo))
sys.path.insert(0, str(repo / "tests"))
from gi.repository import Gio, GLib  # noqa: E402
from luxtide import displays, keyboard  # noqa: E402
from luxtide.backends import keyboard as keyboard_backend  # noqa: E402
from luxtide.daemon import Daemon  # noqa: E402

keyboard.START_WINDOW = 3.0
displays.list_connectors = lambda root=None: []
displays.list_backlights = lambda root=None, connectors=None: []
logging.basicConfig(level=logging.INFO, format="%(relativeCreated)6.0f %(name)s: %(message)s")

compositor = None
if mode == "kde":
    from test_idle import Compositor
    compositor = Compositor(str(tmp / "run" / "wayland-0"))

led = tmp / "leds" / "test::kbd_backlight" / "brightness"
led.parent.mkdir(parents=True)
led.write_text("2")
keyboard_backend.LEDS = str(tmp / "leds")

fake = subprocess.Popen([sys.executable, str(here / "fake_desktop.py"), mode, "3", "2",
                         str(led)])
bus = Gio.bus_get_sync(Gio.BusType.SESSION)
deadline = time.monotonic() + 5
while time.monotonic() < deadline:
    owner = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus",
                          "org.freedesktop.DBus", "NameHasOwner",
                          GLib.Variant("(s)", ("test.Desktop",)), None,
                          Gio.DBusCallFlags.NONE, 1000, None).unpack()[0]
    if owner:
        break
    time.sleep(0.05)

daemon = Daemon(dry_run=False, tray=False)
failures = []
started = []


def control(method, *args, signature=None, reply=None):
    result = bus.call_sync("test.Desktop", "/test", "test.Control", method,
                           GLib.Variant(signature, args) if signature else None,
                           GLib.VariantType(reply) if reply else None,
                           Gio.DBusCallFlags.NONE, 2000, None)
    return result.unpack()[0] if reply else None


def level():
    return control("Level", reply="(i)")


def writes():
    return control("Writes", reply="(a(is))")


def key(name):
    control("Key", name, signature="(s)")


def hardware(value):
    control("Hardware", value, signature="(i)")


def desktop(value):
    control("Desktop", value, signature="(i)")


def helper(value):
    """A key only the firmware sees, passed on by writing the LED's file."""
    led.write_text(str(value))


def expect(what, value, wanted):
    ok = value == wanted
    print(f"CHECK {'ok  ' if ok else 'FAIL'} {what}: {value!r} (wanted {wanted!r})", flush=True)
    if not ok:
        failures.append(what)


def gsd_brightness():
    return bus.call_sync("org.gnome.SettingsDaemon.Power", "/org/gnome/SettingsDaemon/Power",
                         "org.freedesktop.DBus.Properties", "Get",
                         GLib.Variant("(ss)", ("org.gnome.SettingsDaemon.Power.Keyboard",
                                               "Brightness")),
                         GLib.VariantType("(v)"), Gio.DBusCallFlags.NONE, 2000,
                         None).unpack()[0]


def status(name):
    return daemon.status().get(name)


def notification(timeout_ms):
    """The compositor's id for the client's last notification of that timeout."""
    return [n for _, n, timeout, _ in compositor.notifications if timeout == timeout_ms][-1]


def away(seconds):
    if mode == "gnome":
        control("FireIdle", seconds * 1000, signature="(t)")
    else:
        for timeout in (5000, 30000):
            if timeout <= seconds * 1000:
                compositor.idled(notification(timeout))


def back(seconds):
    if mode == "gnome":
        control("FireActive")
    else:
        for timeout in (5000, 30000):
            if timeout <= seconds * 1000:
                compositor.resumed(notification(timeout))


def command(*args):
    """The command line, in its own process: a call from here would block
    the loop that has to answer it."""
    started.append(subprocess.Popen([sys.executable, str(repo / "bin" / "luxtide"), *args],
                                    stdout=subprocess.DEVNULL))


written_by = "gsd" if mode == "gnome" else "upower"
steps = [
    (1.5, lambda: expect("off by day at start", level(), 0)),
    (1.5, lambda: expect("written once, by the right service", writes(), [(0, written_by)])),
    (1.5, lambda: expect("idle times from", status("kbd_idle"),
                         "mutter" if mode == "gnome" else "wayland")),
    (1.5, lambda: expect("written through", status("kbd_method"),
                         "gnome" if mode == "gnome" else "upower")),
    # The desktop sets the light as it starts (Plasma's profile, gsd-power's
    # restore): put back.
    (2.0, lambda: desktop(2)),
    (2.8, lambda: expect("the desktop's change at start is put back", level(), 0)),
    (2.8, lambda: expect("and it is no manual level", status("kbd_mode"), "day")),
    # The keyboard's key, after the start window.
    (4.0, lambda: key("StepUp")),
    (5.0, lambda: expect("a key press by day holds", level(), 1)),
    (5.0, lambda: expect("held until sunset", status("kbd_mode"), "manual")),
    (5.0, lambda: expect("and is the new night level", status("kbd_night"), 1)),
    # The user leaves: the desktop dims the light and restores it later.
    (5.5, lambda: away(5)),
    (5.6, lambda: desktop(0)),
    (6.5, lambda: expect("dimmed by the desktop while away", level(), 0)),
    (6.5, lambda: expect("the hold stays", status("kbd_mode"), "manual")),
    (7.0, lambda: back(5)),
    (7.1, lambda: desktop(1)),
    (8.0, lambda: expect("restored by the desktop", level(), 1)),
    # The firmware's own key.
    (9.0, lambda: hardware(3)),
    (10.0, lambda: expect("the firmware's key", level(), 3)),
    (10.0, lambda: expect("sets the night level", status("kbd_night"), 3)),
    # Nobody typing for idle_seconds.
    (10.5, lambda: away(30)),
    (11.5, lambda: expect("off when idle", level(), 0)),
    (11.5, lambda: expect("idle", status("kbd_mode"), "idle")),
    (12.0, lambda: back(30)),
    (13.0, lambda: expect("back at the first touch", level(), 3)),
    (13.0, lambda: expect("still held", status("kbd_mode"), "manual")),
    # Back to the sun from the command line.
    (13.5, lambda: command("keyboard", "auto")),
    (15.5, lambda: expect("luxtide keyboard auto", level(), 0)),
    (15.5, lambda: expect("follows the sun", status("kbd_mode"), "day")),
    (15.5, lambda: expect("the command line succeeded", started[-1].poll(), 0)),
    # A helper's key, with nobody typing: no signal from UPower.
    (16.0, lambda: away(5)),
    (16.2, lambda: helper(2)),
    (17.0, lambda: expect("a helper's key while away", status("kbd_mode"), "manual")),
    (17.2, lambda: back(5)),
    (19.2, lambda: expect("holds after the return", level(), 2)),
    (19.5, daemon.quit),
]
if mode == "gnome":
    # gsd-power keeps its own copy of the level and restores that after idle
    # dimming: had the light been written past it, through UPower, a restore
    # would light the keyboard by day.
    steps[-1:] = [
        (15.5, lambda: expect("gsd-power's own copy followed", gsd_brightness(), 0)),
        (19.5, daemon.quit),
    ]
for at, step in steps:
    GLib.timeout_add(int(at * 1000), lambda s=step: (s(), False)[1])
code = daemon.run()
print("writes:", writes())
fake.terminate()
if compositor is not None:
    compositor.close()
print("RESULT", "FAILED " + ", ".join(failures) if failures else "all ok")
shutil.rmtree(tmp, ignore_errors=True)
sys.exit(1 if failures or code else 0)
