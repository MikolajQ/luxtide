"""Stand-ins for UPower's keyboard light, and on GNOME for gsd-power and
Mutter's idle monitor, on one bus (the test points the system bus at the
session bus).

    python3 fake_desktop.py gnome|kde MAXIMUM LEVEL BRIGHTNESS_FILE

Like the real one, UPower writes the LED's file before it sends its signals,
and says nothing when somebody else writes it.

gsd-power is modelled on gsd-power-manager.c: it keeps its own copy of the
level, ignores UPower's "external" changes (taking them for its own), and
reports its Keyboard changes with their source. A control interface plays
the user, the firmware and the desktop's automation:

    Key(s)        GNOME: StepUp, StepDown or Toggle; Plasma: a key handled
                  by PowerDevil, which goes through UPower like anything else
    Hardware(i)   the firmware's own hotkey ("internal")
    Desktop(i)    the desktop's automation (idle dimming and restoring)
    FireIdle(t)   Mutter: the user has been idle that many milliseconds
    FireActive()  Mutter: the user is back
"""
import sys

from gi.repository import Gio, GLib

mode, maximum, level = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
led = sys.argv[4]
state = {"level": level, "gsd_now": level, "gsd_old": -1, "watches": {}, "next": 0,
         "writes": [], "on_battery": False}

XML = """
<node>
  <interface name="org.freedesktop.UPower.KbdBacklight">
    <method name="GetBrightness"><arg type="i" direction="out"/></method>
    <method name="GetMaxBrightness"><arg type="i" direction="out"/></method>
    <method name="SetBrightness"><arg type="i" direction="in"/></method>
    <signal name="BrightnessChanged"><arg type="i"/></signal>
    <signal name="BrightnessChangedWithSource"><arg type="i"/><arg type="s"/></signal>
  </interface>
  <interface name="org.freedesktop.UPower">
    <property name="OnBattery" type="b" access="read"/>
    <signal name="DeviceAdded"><arg type="o"/></signal>
    <signal name="DeviceRemoved"><arg type="o"/></signal>
  </interface>
  <interface name="org.gnome.SettingsDaemon.Power.Keyboard">
    <property name="Brightness" type="i" access="readwrite"/>
    <property name="Steps" type="i" access="read"/>
    <method name="StepUp"><arg type="i" direction="out"/></method>
    <method name="StepDown"><arg type="i" direction="out"/></method>
    <method name="Toggle"><arg type="i" direction="out"/></method>
    <signal name="BrightnessChanged"><arg type="i"/><arg type="s"/></signal>
  </interface>
  <interface name="org.gnome.Mutter.IdleMonitor">
    <method name="AddIdleWatch"><arg type="t" direction="in"/><arg type="u" direction="out"/></method>
    <method name="AddUserActiveWatch"><arg type="u" direction="out"/></method>
    <method name="RemoveWatch"><arg type="u" direction="in"/></method>
    <method name="GetIdletime"><arg type="t" direction="out"/></method>
    <signal name="WatchFired"><arg type="u"/></signal>
  </interface>
  <interface name="test.Control">
    <method name="Key"><arg type="s" direction="in"/></method>
    <method name="Hardware"><arg type="i" direction="in"/></method>
    <method name="Desktop"><arg type="i" direction="in"/></method>
    <method name="FireIdle"><arg type="t" direction="in"/></method>
    <method name="FireActive"/>
    <method name="Level"><arg type="i" direction="out"/></method>
    <method name="Writes"><arg type="a(is)" direction="out"/></method>
    <method name="Watches"><arg type="at" direction="out"/></method>
    <method name="SetOnBattery"><arg type="b" direction="in"/></method>
  </interface>
</node>"""
node = Gio.DBusNodeInfo.new_for_xml(XML)
bus = Gio.bus_get_sync(Gio.BusType.SESSION)
KBD = "/org/freedesktop/UPower/KbdBacklight"
GSD = "/org/gnome/SettingsDaemon/Power"
MUTTER = "/org/gnome/Mutter/IdleMonitor/Core"


def emit(path, interface, name, signature=None, args=()):
    bus.emit_signal(None, path, interface, name,
                    GLib.Variant(signature, args) if signature else None)


def percent(raw):
    return (raw * 100 + maximum // 2) // maximum


def absolute(pct):
    return (pct * maximum + 50) // 100


def upower_set(value, source, who):
    value = max(0, min(maximum, value))
    state["level"] = value
    state["writes"].append((value, who))
    with open(led, "w") as file:
        file.write(str(value))
    emit(KBD, "org.freedesktop.UPower.KbdBacklight", "BrightnessChanged", "(i)", (value,))
    emit(KBD, "org.freedesktop.UPower.KbdBacklight", "BrightnessChangedWithSource", "(is)",
         (value, source))
    if mode == "gnome" and source != "external":
        # gsd-power follows UPower's "internal" changes and reports them.
        state["gsd_now"] = value
        emit(GSD, "org.gnome.SettingsDaemon.Power.Keyboard", "BrightnessChanged", "(is)",
             (percent(value), source))


def gsd_set(value):
    """upower_kbd_set_brightness: skipped when its own copy already says so."""
    if state["gsd_now"] == value:
        return
    upower_set(value, "external", "gsd")
    state["gsd_now"] = value


def gsd_key(name):
    step = 1 if maximum < 20 else maximum // 20
    if name == "StepUp":
        gsd_set(min(state["gsd_now"] + step, maximum))
    elif name == "StepDown":
        gsd_set(max(state["gsd_now"] - step, 0))
    else:                                       # upower_kbd_toggle
        if state["gsd_old"] >= 0:
            gsd_set(state["gsd_old"])
            state["gsd_old"] = -1
        else:
            state["gsd_old"] = state["gsd_now"]
            gsd_set(0)
    emit(GSD, "org.gnome.SettingsDaemon.Power.Keyboard", "BrightnessChanged", "(is)",
         (percent(state["gsd_now"]), name))
    return percent(state["gsd_now"])


def method_call(connection, sender, path, interface, method, params, invocation):
    args = params.unpack()
    reply = None
    with open(led) as file:
        state["level"] = int(file.read())
    if method == "GetBrightness":
        reply = GLib.Variant("(i)", (state["level"],))
    elif method == "GetMaxBrightness":
        reply = GLib.Variant("(i)", (maximum,))
    elif method == "SetBrightness":
        upower_set(args[0], "external", "upower")
    elif method in ("StepUp", "StepDown", "Toggle"):
        reply = GLib.Variant("(i)", (gsd_key(method),))
    elif method == "AddIdleWatch":
        state["next"] += 1
        state["watches"][state["next"]] = (sender, args[0])
        reply = GLib.Variant("(u)", (state["next"],))
    elif method == "AddUserActiveWatch":
        state["next"] += 1
        state["watches"][state["next"]] = (sender, 0)
        reply = GLib.Variant("(u)", (state["next"],))
    elif method == "RemoveWatch":
        state["watches"].pop(args[0], None)
    elif method == "GetIdletime":
        reply = GLib.Variant("(t)", (0,))
    elif method == "Key":
        if mode == "gnome":
            gsd_key(args[0])
        else:                                   # PowerDevil: through UPower
            step = {"StepUp": 1, "StepDown": -1}.get(args[0])
            value = (state["level"] + step if step else
                     (0 if state["level"] else maximum))
            upower_set(value, "external", "powerdevil")
    elif method == "Hardware":
        upower_set(args[0], "internal", "firmware")
    elif method == "Desktop":
        if mode == "gnome":
            gsd_set(args[0])                    # idle dim or restore: no gsd signal
        else:
            upower_set(args[0], "external", "powerdevil")
    elif method == "FireIdle":
        for watch, (owner, interval) in list(state["watches"].items()):
            if interval and interval <= args[0]:
                connection.emit_signal(owner, MUTTER, "org.gnome.Mutter.IdleMonitor",
                                       "WatchFired", GLib.Variant("(u)", (watch,)))
    elif method == "FireActive":
        for watch, (owner, interval) in list(state["watches"].items()):
            if interval == 0:
                del state["watches"][watch]     # one-shot
                connection.emit_signal(owner, MUTTER, "org.gnome.Mutter.IdleMonitor",
                                       "WatchFired", GLib.Variant("(u)", (watch,)))
    elif method == "Level":
        reply = GLib.Variant("(i)", (state["level"],))
    elif method == "Writes":
        reply = GLib.Variant("(a(is))", (state["writes"],))
    elif method == "Watches":
        reply = GLib.Variant("(at)", ([i for _, i in state["watches"].values()],))
    elif method == "SetOnBattery":
        state["on_battery"] = args[0]
        emit("/org/freedesktop/UPower", "org.freedesktop.DBus.Properties",
             "PropertiesChanged", "(sa{sv}as)",
             ("org.freedesktop.UPower", {"OnBattery": GLib.Variant("b", args[0])}, []))
    invocation.return_value(reply)


def get_property(connection, sender, path, interface, name):
    if name == "Brightness":
        return GLib.Variant("i", percent(state["gsd_now"]))
    if name == "Steps":
        return GLib.Variant("i", maximum + 1)
    if name == "OnBattery":
        return GLib.Variant("b", state["on_battery"])
    return None


def set_property(connection, sender, path, interface, name, value):
    gsd_set(absolute(value.unpack()))
    emit(GSD, "org.gnome.SettingsDaemon.Power.Keyboard", "BrightnessChanged", "(is)",
         (percent(state["gsd_now"]), "set property"))
    return True


interfaces = {interface.name: interface for interface in node.interfaces}
bus.register_object(KBD, interfaces["org.freedesktop.UPower.KbdBacklight"], method_call,
                    None, None)
bus.register_object("/org/freedesktop/UPower", interfaces["org.freedesktop.UPower"],
                    method_call, get_property, None)
bus.register_object("/test", interfaces["test.Control"], method_call, None, None)
names = ["org.freedesktop.UPower", "test.Desktop"]
if mode == "gnome":
    bus.register_object(GSD, interfaces["org.gnome.SettingsDaemon.Power.Keyboard"],
                        method_call, get_property, set_property)
    bus.register_object(MUTTER, interfaces["org.gnome.Mutter.IdleMonitor"], method_call,
                        None, None)
    names += ["org.gnome.SettingsDaemon.Power", "org.gnome.Mutter.IdleMonitor"]
for name in names:
    Gio.bus_own_name_on_connection(bus, name, Gio.BusNameOwnerFlags.NONE, None, None)
GLib.MainLoop().run()
