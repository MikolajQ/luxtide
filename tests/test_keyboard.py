"""The keyboard light: when it is wanted, and telling the user from the desktop."""

import datetime as dt
import os
import pathlib
import tempfile
import time
import types
import unittest
from unittest import mock

import helpers  # noqa: F401
from helpers import make_config
from luxtide import cli, keyboard
from luxtide.backends import keyboard as backend
from luxtide.backends.keyboard import Change
from luxtide.curve import Schedule
from luxtide.keyboard import IDLE_OFF, PRESENCE, Keyboard, LightSchedule

WARSAW = dt.timezone(dt.timedelta(hours=1))


def moment(text, zone=WARSAW):
    return dt.datetime.fromisoformat(text).replace(tzinfo=zone).timestamp()


class Lights(unittest.TestCase):
    def setUp(self):
        self.schedule = Schedule(make_config())

    def sun(self, date):
        return self.schedule.sun(dt.date.fromisoformat(date))

    def test_off_from_sunrise_to_sunset(self):
        lights = LightSchedule(self.schedule)
        sun = self.sun("2026-12-12")
        rise, set_ = sun.rise.timestamp(), sun.set.timestamp()
        self.assertTrue(lights.lit(rise - 60))
        self.assertFalse(lights.lit(rise + 60))
        self.assertFalse(lights.lit((rise + set_) / 2))
        self.assertFalse(lights.lit(set_ - 60))
        self.assertTrue(lights.lit(set_ + 60))
        self.assertEqual(lights.next_change(rise - 60), rise)
        self.assertEqual(lights.next_change(rise + 60), set_)
        following = self.sun("2026-12-13").rise.timestamp()
        self.assertEqual(lights.next_change(set_ + 60), following)

    def test_offsets(self):
        lights = LightSchedule(self.schedule, after_sunset=60, after_sunrise=-30)
        sun = self.sun("2026-12-12")
        rise, set_ = sun.rise.timestamp(), sun.set.timestamp()
        self.assertTrue(lights.lit(rise - 31 * 60))
        self.assertFalse(lights.lit(rise - 29 * 60))
        self.assertFalse(lights.lit(set_ + 59 * 60))
        self.assertTrue(lights.lit(set_ + 61 * 60))
        self.assertEqual(lights.next_change(set_), set_ + 3600)

    def test_short_day_swallowed_by_offsets(self):
        oulu = Schedule(make_config(base="[location]\nlatitude = 65.01\nlongitude = 25.47\n"
                                         "timezone = Europe/Helsinki\n"))
        helsinki = dt.timezone(dt.timedelta(hours=2))
        noon = moment("2026-12-21T12:00:00", helsinki)   # under 4 hours of daylight
        self.assertFalse(LightSchedule(oulu).lit(noon))
        self.assertTrue(LightSchedule(oulu, after_sunset=-120, after_sunrise=120).lit(noon))

    def test_set_hours(self):
        lights = LightSchedule(self.schedule, hours=(18 * 60, 7 * 60 + 30))
        self.assertTrue(lights.lit(moment("2026-12-12T06:00:00")))
        self.assertFalse(lights.lit(moment("2026-12-12T07:30:00")))
        self.assertFalse(lights.lit(moment("2026-12-12T17:59:00")))
        self.assertTrue(lights.lit(moment("2026-12-12T18:00:00")))
        self.assertEqual(lights.next_change(moment("2026-12-12T12:00:00")),
                         moment("2026-12-12T18:00:00"))
        self.assertEqual(lights.next_change(moment("2026-12-12T23:00:00")),
                         moment("2026-12-13T07:30:00"))

    def test_set_hours_by_day_and_always(self):
        lights = LightSchedule(self.schedule, hours=(8 * 60, 16 * 60))
        self.assertTrue(lights.lit(moment("2026-12-12T12:00:00")))
        self.assertFalse(lights.lit(moment("2026-12-12T20:00:00")))
        self.assertEqual(lights.next_change(moment("2026-12-12T20:00:00")),
                         moment("2026-12-13T08:00:00"))
        always = LightSchedule(self.schedule, hours=(20 * 60, 20 * 60))
        self.assertTrue(always.lit(moment("2026-12-12T12:00:00")))
        self.assertIsNone(always.next_change(moment("2026-12-12T12:00:00")))

    def test_set_hours_across_a_clock_change(self):
        lights = LightSchedule(self.schedule, hours=(18 * 60, 7 * 60))
        summer = dt.timezone(dt.timedelta(hours=2))
        # Europe/Warsaw goes to summer time on 2027-03-28 at 02:00.
        self.assertEqual(lights.next_change(moment("2027-03-28T01:00:00")),
                         moment("2027-03-28T07:00:00", summer))

    def test_polar_day_and_night(self):
        tromso = Schedule(make_config(base="[location]\nlatitude = 69.65\nlongitude = 18.96\n"
                                           "timezone = Europe/Oslo\n"))
        lights = LightSchedule(tromso)
        oslo = dt.timezone(dt.timedelta(hours=2))
        self.assertFalse(lights.lit(moment("2026-06-21T00:30:00", oslo)))
        self.assertFalse(lights.lit(moment("2026-06-21T12:00:00", oslo)))
        winter = dt.timezone(dt.timedelta(hours=1))
        self.assertTrue(lights.lit(moment("2026-12-21T12:00:00", winter)))


class FakeLight:
    def __init__(self, maximum=3, level=3, method="upower"):
        self.maximum = maximum
        self.hw = level
        self.method = method
        self.writes = []
        self.handler = None
        self.power = None

    def probe(self):
        return self.maximum

    def read(self):
        return self.hw

    def write(self, level):
        self.writes.append(level)
        self.hw = level
        return level

    def watch(self, handler):
        self.handler = handler

    def watch_power(self, handler):
        self.power = handler

    def unwatch(self):
        pass

    def change(self, level, source="external", via="upower"):
        """Somebody else set the light."""
        if via != "gnome":
            self.hw = level
        self.handler(Change(level, source, via))


class FakeIdle:
    kind = "wayland"

    def __init__(self):
        self.timeouts = {}

    def set(self, name, seconds):
        if seconds is None:
            self.timeouts.pop(name, None)
        else:
            self.timeouts[name] = seconds

    def start(self):
        return True

    def refresh(self):
        return True

    def close(self):
        pass


class FakeScheduler:
    """Timers run when the clock passes them."""

    def __init__(self, clock):
        self.clock = clock
        self.pending = {}
        self.next = 0

    def timeout(self, seconds, callback):
        self.next += 1
        self.pending[self.next] = (self.clock.mono + seconds, callback)
        return self.next

    def cancel(self, handle):
        self.pending.pop(handle, None)

    def advance(self, seconds):
        end = self.clock.mono + seconds
        while True:
            due = [(when, handle) for handle, (when, _) in self.pending.items() if when <= end]
            if not due:
                break
            when, handle = min(due)
            self.clock.forward(when - self.clock.mono)
            _, callback = self.pending.pop(handle)
            callback()
        self.clock.forward(end - self.clock.mono)


class Clock:
    def __init__(self, wall):
        self.wall = wall
        self.mono = 1000.0

    def forward(self, seconds):
        self.wall += seconds
        self.mono += seconds


class Controller(unittest.TestCase):
    """Keyboard against a fake light, a fake idle monitor and a fake clock."""

    NOON = "2026-12-12T12:00:00"
    EVENING = "2026-12-12T21:00:00"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {"XDG_STATE_HOME": tmp.name + "/state",
                                               "XDG_RUNTIME_DIR": tmp.name + "/run"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def make(self, when=NOON, extra="", level=3, method="upower", start_window=True,
             enabled=True):
        self.clock = Clock(moment(when))
        self.scheduler = FakeScheduler(self.clock)
        self.light = FakeLight(level=level, method=method)
        self.light.firmware_off = getattr(self, "firmware_off", 0)
        self.idle = FakeIdle()
        self.published = []
        cfg = make_config(f"[keyboard]\nenabled = {'yes' if enabled else 'no'}\n" + extra)
        k = Keyboard(self.light, self.idle, self.scheduler,
                     lambda: self.published.append(1),
                     clock=lambda: self.clock.wall, monotonic=lambda: self.clock.mono)
        k.start(cfg, Schedule(cfg))
        if not start_window:
            self.scheduler.advance(keyboard.START_WINDOW + 1)
        self.k = k
        return k

    def test_off_by_day_at_start(self):
        self.make()
        self.assertEqual(self.light.writes, [0])
        self.assertEqual(self.k.status()["kbd_mode"], "day")
        # Off when idle: automatic, and nothing says the keyboard does it itself.
        self.assertEqual(self.idle.timeouts, {PRESENCE: keyboard.PRESENCE_SECONDS,
                                              IDLE_OFF: 12})

    def test_on_at_night_at_the_highest_level_first(self):
        self.make(self.EVENING, level=0)
        self.assertEqual(self.light.writes, [3])
        self.assertEqual(self.k.status()["kbd_mode"], "night")

    def test_comes_on_at_sunset(self):
        k = self.make()
        sunset = k.lights.next_change(self.clock.wall)
        self.scheduler.advance(sunset - self.clock.wall - 10)
        k.update()
        self.assertEqual(self.light.writes, [0])
        self.scheduler.advance(20)
        k.update()
        self.assertEqual(self.light.writes, [0, 3])

    def test_disabled_leaves_it_alone(self):
        self.make(enabled=False)
        self.assertEqual(self.light.writes, [])
        self.assertEqual(self.k.status()["kbd_mode"], "off")
        self.assertEqual(self.idle.timeouts, {})

    def test_our_own_echo_is_ignored(self):
        self.make(start_window=False)
        self.light.change(0)
        self.scheduler.advance(1)
        self.assertIsNone(self.k.hold)

    def test_keys_by_day_hold_until_sunset_and_set_the_night_level(self):
        k = self.make(start_window=False)
        self.light.change(1)
        self.scheduler.advance(1)
        self.assertEqual(self.light.writes, [0])            # not put back
        self.assertEqual(k.hold.level, 1)
        self.assertEqual(k.hold.until, k.lights.next_change(self.clock.wall))
        self.assertEqual(k.status()["kbd_mode"], "manual")
        self.assertEqual(k.night_level(), 1)
        # Remembered across restarts.
        again = self.make(start_window=False)
        self.assertEqual(again.night_level(), 1)
        self.assertEqual(again.hold.level, 1)

    def test_hold_ends_at_sunset_with_the_new_level(self):
        k = self.make(start_window=False)
        self.light.change(1)
        self.scheduler.advance(1)
        self.scheduler.advance(k.hold.until - self.clock.wall + 1)
        k.update()
        self.assertIsNone(k.hold)
        self.assertEqual(k.status()["kbd_mode"], "night")
        self.assertEqual(self.light.hw, 1)

    def test_keys_at_night_change_the_level_without_a_hold(self):
        k = self.make(self.EVENING, start_window=False)
        self.light.change(2)
        self.scheduler.advance(1)
        self.assertIsNone(k.hold)
        self.assertEqual(k.night_level(), 2)

    def test_off_at_night_holds_until_morning(self):
        k = self.make(self.EVENING, start_window=False)
        self.light.change(0)
        self.scheduler.advance(1)
        self.assertEqual(k.hold.level, 0)
        self.assertEqual(k.night_level(), 3)

    def test_held_key_is_judged_once_it_settles(self):
        k = self.make(self.EVENING, start_window=False)
        self.light.change(2)
        self.scheduler.advance(0.1)
        self.light.change(1)
        self.scheduler.advance(1)
        self.assertEqual(k.night_level(), 1)

    def test_desktop_dims_while_away_and_restores(self):
        k = self.make(self.EVENING, start_window=False)
        k.on_idle(PRESENCE, True)
        self.light.change(0)                                 # dims with the screen
        self.scheduler.advance(1)
        self.assertIsNone(k.hold)
        self.assertEqual(self.light.writes, [])              # left dimmed
        k.on_idle(PRESENCE, False)
        self.light.change(3)                                 # puts back what it saved
        self.scheduler.advance(3)
        self.assertIsNone(k.hold)
        self.assertEqual(self.light.writes, [])

    def test_stale_restore_after_sunrise_is_undone(self):
        """Dimmed at night, the user back after sunrise: the desktop restores
        the night level, which has to go."""
        k = self.make("2026-12-12T07:00:00", start_window=False)
        self.assertTrue(k.lights.lit(self.clock.wall))
        self.assertEqual(self.light.writes, [])
        k.on_idle(PRESENCE, True)
        self.light.change(0)
        self.scheduler.advance(1)
        sunrise = k.lights.next_change(self.clock.wall)
        self.scheduler.advance(sunrise - self.clock.wall + 60)
        k.update()                                           # day: target 0, already 0
        k.on_idle(PRESENCE, False)
        self.light.change(3)
        self.scheduler.advance(0.5)
        self.assertEqual(self.light.hw, 0)
        self.assertIsNone(k.hold)

    def test_restore_window_only_after_something_changed(self):
        """Away without anything dimmed: the first touch may well be the
        keyboard light key."""
        k = self.make(self.EVENING, start_window=False)
        k.on_idle(PRESENCE, True)
        self.scheduler.advance(30)
        k.on_idle(PRESENCE, False)
        self.light.change(0)
        self.scheduler.advance(1)
        self.assertEqual(k.hold.level, 0)

    def test_change_at_start_is_the_desktops(self):
        k = self.make(start_window=True)
        self.light.change(2)                                 # Plasma loads its profile
        self.scheduler.advance(1)
        self.assertIsNone(k.hold)
        self.assertEqual(self.light.hw, 0)

    def test_resume_puts_the_level_back(self):
        k = self.make(start_window=False)
        self.light.hw = 3                                    # the firmware, unannounced
        k.on_resume()
        self.scheduler.advance(keyboard.RESUME_WINDOW + 1)
        self.assertEqual(self.light.hw, 0)

    def test_check_waits_for_a_change_in_flight(self):
        """The firmware's key just as a check reads the light: its signal
        comes after the read, and decides."""
        k = self.make(self.EVENING, start_window=False)
        k.on_idle(PRESENCE, True)
        self.light.change(0)                                 # dimmed while away
        self.scheduler.advance(1)
        k.on_idle(PRESENCE, False)                           # left dimmed on return
        self.scheduler.advance(keyboard.RETURN_WINDOW - 0.01)
        self.light.hw = 1                                    # pressed; signal not yet in
        self.scheduler.advance(0.02)                         # the check runs
        self.assertEqual(self.light.writes, [])
        self.light.change(1, source="internal")
        self.scheduler.advance(2)
        self.assertEqual(self.light.hw, 1)
        self.assertEqual(k.night_level(), 1)

    def test_check_puts_back_a_silent_change(self):
        k = self.make(self.EVENING, start_window=False)
        k.on_resume()
        self.light.hw = 0                                    # the firmware, unannounced
        self.scheduler.advance(keyboard.RESUME_WINDOW + 1)
        self.assertEqual(self.light.hw, 3)

    def test_power_source_change_is_the_desktops(self):
        k = self.make(start_window=False)
        k.on_power("power")
        self.light.change(2)
        self.scheduler.advance(1)
        self.assertIsNone(k.hold)
        self.assertEqual(self.light.hw, 0)

    def test_firmware_key_counts_firmware_timeout_does_not(self):
        k = self.make(self.EVENING, start_window=False)
        k.on_idle(PRESENCE, True)
        self.light.change(0, source="internal")              # the firmware's own timeout
        self.scheduler.advance(1)
        self.assertIsNone(k.hold)
        k.on_idle(PRESENCE, False)
        self.light.change(3, source="internal")
        self.scheduler.advance(3)
        self.assertIsNone(k.hold)
        self.light.change(1, source="internal")              # the hotkey
        self.scheduler.advance(1)
        self.assertEqual(k.night_level(), 1)

    def helper_key(self, level):
        """A write to the LED's file; UPower does not report it."""
        self.light.change(level, source="file", via="sysfs")
        self.scheduler.advance(1)

    def test_helper_key_counts_while_away(self):
        for away in (False, True):
            with self.subTest(away=away):
                k = self.make(self.EVENING, extra="idle_off = yes\n", start_window=False)
                k.set_manual(keyboard.AUTO)
                k.on_idle(PRESENCE, away)
                self.helper_key(0)
                self.assertEqual(k.hold.level, 0)
                k.on_idle(IDLE_OFF, True)
                k.on_idle(IDLE_OFF, False)
                k.on_idle(PRESENCE, False)
                self.scheduler.advance(3)
                self.assertEqual(self.light.hw, 0)

    def test_helper_key_right_after_a_return(self):
        k = self.make(self.EVENING, extra="idle_off = yes\n", start_window=False)
        k.on_idle(PRESENCE, True)
        k.on_idle(IDLE_OFF, True)
        k.on_idle(IDLE_OFF, False)
        k.on_idle(PRESENCE, False)
        self.helper_key(0)
        self.scheduler.advance(3)
        self.assertEqual((k.hold.level, self.light.hw), (0, 0))

    def test_helper_key_lights_the_keyboard_while_idle(self):
        k = self.make(self.EVENING, extra="idle_off = yes\n", start_window=False)
        self.helper_key(0)                                   # off for the night
        k.on_idle(PRESENCE, True)
        k.on_idle(IDLE_OFF, True)
        self.helper_key(3)                                   # and on again, in the dark
        k.update()
        self.assertEqual(self.light.hw, 3)
        k.on_idle(IDLE_OFF, False)
        k.on_idle(PRESENCE, False)
        self.scheduler.advance(3)
        self.assertEqual(self.light.hw, 3)
        self.assertIsNone(k.hold)

    def test_desktops_write_reaches_the_file_too(self):
        k = self.make(self.EVENING, start_window=False)
        k.on_idle(PRESENCE, True)
        self.light.change(0, source="file", via="sysfs")     # UPower's own write
        self.light.change(0)                                 # and its signal
        self.scheduler.advance(1)
        self.assertIsNone(k.hold)

    def test_light_that_comes_back_is_not_the_user(self):
        k = self.make(start_window=False)
        self.light.maximum = 0
        k.on_power("devices")
        self.light.maximum = 3
        k.on_power("devices")
        self.helper_key(3)                                   # its driver starts up
        self.assertIsNone(k.hold)
        self.assertEqual(self.light.hw, 0)

    def test_gnome_names_the_users_changes(self):
        k = self.make(start_window=False, method="gnome")
        self.light.change(2)                                 # its idle dimming: not the user
        self.scheduler.advance(1)
        self.assertEqual(self.light.hw, 0)
        self.assertIsNone(k.hold)
        self.light.change(2)
        self.light.change(2, source="Toggle", via="gnome")
        self.scheduler.advance(1)
        self.assertEqual(k.hold.level, 2)
        self.assertEqual(self.light.hw, 2)

    def test_gnome_keys_count_even_right_after_a_return(self):
        k = self.make(self.EVENING, start_window=False, method="gnome")
        k.on_idle(PRESENCE, True)
        self.light.change(1)
        self.scheduler.advance(1)
        k.on_idle(PRESENCE, False)
        self.light.change(0)
        self.light.change(0, source="Toggle", via="gnome")
        self.scheduler.advance(1)
        self.assertEqual(k.hold.level, 0)

    def test_gnome_echo_of_our_own_write(self):
        k = self.make(start_window=False, method="gnome")
        self.light.change(0, source="set property", via="gnome")
        self.scheduler.advance(1)
        self.assertIsNone(k.hold)

    def test_off_when_idle(self):
        k = self.make(self.EVENING, extra="idle_off = yes\nidle_seconds = 20\n",
                      start_window=False)
        self.assertEqual(self.idle.timeouts, {PRESENCE: 5, IDLE_OFF: 20})
        k.on_idle(PRESENCE, True)
        k.on_idle(IDLE_OFF, True)
        self.assertEqual(self.light.writes, [0])
        self.assertEqual(k.status()["kbd_mode"], "idle")
        k.on_idle(IDLE_OFF, False)
        k.on_idle(PRESENCE, False)
        self.assertEqual(self.light.writes, [0, 3])
        self.light.change(0)                                 # a desktop's late restore
        self.scheduler.advance(1)
        self.assertEqual(self.light.hw, 3)
        self.assertIsNone(k.hold)

    def test_idle_by_day_writes_nothing(self):
        k = self.make(extra="idle_off = yes\n", start_window=False)
        k.on_idle(PRESENCE, True)
        k.on_idle(IDLE_OFF, True)
        k.on_idle(IDLE_OFF, False)
        self.assertEqual(self.light.writes, [0])

    def test_command_line(self):
        k = self.make(start_window=False)
        k.set_manual(keyboard.ON)
        self.assertEqual(self.light.hw, 3)
        self.assertEqual(k.hold.level, 3)
        k.set_manual(keyboard.AUTO)
        self.assertEqual(self.light.hw, 0)
        self.assertIsNone(k.hold)
        k.set_manual(7)
        self.assertEqual(self.light.hw, 3)                   # clamped
        k.set_manual(0)
        self.assertIsNone(k.hold)                            # what the sun says anyway
        self.assertEqual(self.light.hw, 0)

    def test_keyboard_that_turns_itself_off(self):
        self.firmware_off = 10
        k = self.make(self.EVENING)
        self.assertEqual(k.firmware_off, 10)
        self.assertFalse(k.idle_off)
        self.assertEqual(self.idle.timeouts, {PRESENCE: 5})
        self.assertEqual(k.status()["kbd_firmware_off"], 10)
        k = self.make(self.EVENING, extra="idle_off = yes\n")
        self.assertTrue(k.idle_off)                          # asked for: both then
        self.assertEqual(self.idle.timeouts, {PRESENCE: 5, IDLE_OFF: 12})

    def test_set_hours(self):
        k = self.make(extra="schedule = hours\non_at = 11:00\noff_at = 13:00\n", level=0)
        self.assertEqual(self.light.writes, [3])             # noon: on, by these hours
        self.assertEqual(k.status()["kbd_next"], int(moment("2026-12-12T13:00:00")))

    def test_first_start_keeps_the_level_on_show(self):
        k = self.make(self.EVENING, level=1)
        self.assertEqual(self.light.writes, [])
        self.assertEqual(k.night_level(), 1)

    def test_turned_on_later_takes_the_level_on_show(self):
        k = self.make(self.EVENING, level=3, enabled=False)
        self.assertEqual(k.night_level(), 3)                 # seen at the start
        self.light.change(1, source="internal")              # the user, while we are off
        self.scheduler.advance(1)
        cfg = make_config("[keyboard]\nenabled = yes\n")
        k.configure(cfg, Schedule(cfg))
        self.assertEqual(k.night_level(), 1)
        self.assertEqual(self.light.writes, [])

    def test_command_line_without_the_feature(self):
        k = self.make(enabled=False)
        with self.assertRaises(RuntimeError):
            k.set_manual(keyboard.ON)

    def test_found_later(self):
        k = self.make()
        found = []
        k.on_found = lambda: found.append(1)
        self.light.maximum = 0
        k.on_power("devices")
        self.assertFalse(k.present)
        self.assertEqual(self.idle.timeouts, {})
        self.light.maximum = 2
        k.on_power("devices")
        self.assertEqual(found, [1])
        self.assertIn(PRESENCE, self.idle.timeouts)


class LightBackend(unittest.TestCase):
    class Bus:
        def __init__(self, owners=(), fail=()):
            self.owners = set(owners)
            self.fail = set(fail)
            self.calls = []

        def has_owner(self, name):
            return name in self.owners

        def call(self, name, path, interface, method, signature=None, args=(), reply=None):
            if method in self.fail:
                raise RuntimeError(f"{method} refused")
            self.calls.append((method, args))
            return {"GetMaxBrightness": (3,), "GetBrightness": (2,)}.get(method, ())

        def subscribe(self, *args):
            return lambda: None

    def test_upower(self):
        system, session = self.Bus(), self.Bus()
        light = backend.KeyboardLight(system, session)
        self.assertEqual(light.probe(), 3)
        self.assertEqual(light.read(), 2)
        self.assertEqual(light.method, "upower")
        self.assertEqual(light.write(9), 3)
        self.assertEqual(system.calls[-1], ("SetBrightness", (3,)))

    def test_gnome_through_its_settings_daemon(self):
        system, session = self.Bus(), self.Bus(owners={backend.GSD})
        light = backend.KeyboardLight(system, session)
        light.probe()
        self.assertEqual(light.method, "gnome")
        self.assertEqual(light.write(1), 1)
        method, (interface, name, value) = session.calls[-1]
        self.assertEqual((method, interface, name, value.unpack()),
                         ("Set", backend.GSD_KEYBOARD, "Brightness", 33))
        self.assertFalse(any(m == "SetBrightness" for m, _ in system.calls))

    def test_gnome_refuses_then_upower(self):
        system, session = self.Bus(), self.Bus(owners={backend.GSD}, fail={"Set"})
        light = backend.KeyboardLight(system, session)
        light.probe()
        self.assertEqual(light.write(2), 2)
        self.assertEqual(system.calls[-1], ("SetBrightness", (2,)))

    def test_file_watch(self):
        from gi.repository import GLib
        with tempfile.TemporaryDirectory() as root, mock.patch.object(backend, "LEDS", root):
            led = pathlib.Path(root, "test::kbd_backlight", "brightness")
            led.parent.mkdir()
            led.write_text("0\n")
            light = backend.KeyboardLight(self.Bus(), None)
            light.probe()
            seen = []
            light.watch(seen.append)
            context = GLib.MainContext.default()

            def write(level, wanted):
                led.write_text(f"{level}\n")
                end = time.monotonic() + 3
                while len(seen) < wanted and time.monotonic() < end:
                    context.iteration(False)
                    time.sleep(0.005)
            write(2, 1)
            self.assertEqual(seen, [backend.Change(2, "file", "sysfs")])
            light.probe()                                    # still watched, once
            write(1, 2)
            self.assertEqual([c.level for c in seen], [2, 1])
            light.unwatch()
            write(3, 2)
            context.iteration(False)
            self.assertEqual(len(seen), 2)

    def test_no_upower(self):
        light = backend.KeyboardLight(self.Bus(fail={"GetMaxBrightness"}), None)
        self.assertEqual(light.probe(), 0)

    def test_firmware_timeout(self):
        with tempfile.TemporaryDirectory() as root:
            for name in ("input3::capslock", "dell::kbd_backlight", "zz::kbd_backlight"):
                os.mkdir(os.path.join(root, name))
            dell = os.path.join(root, "dell::kbd_backlight")
            self.assertEqual(backend.led_dir("", root), dell)
            self.assertEqual(backend.led_dir("zz::kbd_backlight", root),
                             os.path.join(root, "zz::kbd_backlight"))
            self.assertEqual(backend.led_dir("gone::kbd_backlight", root), dell)
            self.assertEqual(backend.firmware_timeout(dell), 0)          # no such file
            for text, seconds in (("10s", 10), ("5m", 300), ("1h", 3600), ("0", 0),
                                  ("0s", 0), ("never", 0)):
                pathlib.Path(dell, "stop_timeout").write_text(text + "\n")
                self.assertEqual(backend.firmware_timeout(dell), seconds, text)
            self.assertEqual(backend.firmware_timeout(None), 0)
            self.assertIsNone(backend.led_dir("", os.path.join(root, "input3::capslock")))

    def test_gnome_percent_round_trip(self):
        for maximum in (1, 2, 3, 100, 255):
            for raw in range(maximum + 1):
                back = backend.gnome_raw(backend.gnome_percent(raw, maximum), maximum)
                self.assertLessEqual(abs(back - raw), 1 if maximum > 100 else 0)


class DesktopNotes(unittest.TestCase):
    def test_kconfig(self):
        with tempfile.NamedTemporaryFile("w", suffix="rc", delete=False) as handle:
            handle.write("[AC][Keyboard]\nUseProfileSpecificKeyboardBrightness=true\n"
                         "KeyboardBrightness=50\n\n[Battery][Display]\n"
                         "DimDisplayIdleTimeoutSec=20\n")
        self.addCleanup(os.unlink, handle.name)
        groups = backend.read_kconfig([handle.name])
        self.assertEqual(groups["AC][Keyboard"]["KeyboardBrightness"], "50")
        notes = backend.kde_notes(groups, idle_off=True, idle_seconds=30)
        self.assertEqual(len(notes), 2)
        self.assertTrue(notes[0].warning)
        self.assertIn("on AC power", notes[0].text)
        self.assertEqual(notes[0].command, backend.KDE_POWER)
        self.assertFalse(notes[1].warning)
        self.assertIn("after 20 s on battery", notes[1].text)
        self.assertNotIn("AC power", notes[1].text)          # 5 min there: later than ours

    def test_kde_defaults_say_nothing(self):
        self.assertEqual(backend.kde_notes({}, idle_off=True, idle_seconds=30), [])
        self.assertEqual(len(backend.kde_notes({}, idle_off=True, idle_seconds=600)), 1)
        groups = {"AC][Display": {"DimDisplayWhenIdle": "false"},
                  "Battery][Display": {"DimDisplayWhenIdle": "false"}}
        self.assertEqual(backend.kde_notes(groups, idle_off=True, idle_seconds=600), [])

    def test_gnome(self):
        values = {("org.gnome.settings-daemon.plugins.power", "idle-dim"): True,
                  ("org.gnome.desktop.session", "idle-delay"): 300}
        settings = lambda schema, key: values.get((schema, key))  # noqa: E731
        self.assertEqual(backend.gnome_notes(True, 60, settings), [])
        notes = backend.gnome_notes(True, 600, settings)
        self.assertIn("after 2 min 30 s", notes[0].text)
        self.assertEqual(backend.gnome_notes(False, 600, settings), [])
        values[("org.gnome.settings-daemon.plugins.power", "idle-dim")] = False
        self.assertEqual(backend.gnome_notes(True, 600, settings), [])

    def test_by_desktop(self):
        with tempfile.TemporaryDirectory() as home:
            pathlib.Path(home, "powerdevilrc").write_text(
                "[Battery][Keyboard]\nUseProfileSpecificKeyboardBrightness=true\n")
            notes = backend.desktop_notes(False, 30, {"XDG_CURRENT_DESKTOP": "KDE",
                                                      "XDG_CONFIG_HOME": home,
                                                      "XDG_CONFIG_DIRS": home + "/none"})
            self.assertEqual(len(notes), 1)
            self.assertEqual(backend.desktop_notes(False, 30, {"XDG_CURRENT_DESKTOP": "XFCE"}),
                             [])


class Settings(unittest.TestCase):
    def test_round_trip(self):
        from luxtide import config
        cfg = make_config("[keyboard]\nenabled = yes\nafter_sunset = 45\nafter_sunrise = -15\n"
                          "idle_off = yes\nidle_seconds = 90\noffer = no\n")
        self.assertEqual((cfg.keyboard_enabled, cfg.keyboard_after_sunset,
                          cfg.keyboard_after_sunrise, cfg.keyboard_idle_off,
                          cfg.keyboard_idle_seconds, cfg.keyboard_offer),
                         (True, 45, -15, True, 90, False))
        self.assertEqual(config.parse(config.render(cfg)), cfg)

    def test_hours_and_auto(self):
        from luxtide import config
        cfg = make_config("[keyboard]\nschedule = hours\non_at = 19:30\noff_at = 6:05\n"
                          "idle_off = auto\n")
        self.assertEqual((cfg.keyboard_schedule, cfg.keyboard_on_at, cfg.keyboard_off_at,
                          cfg.keyboard_idle_off), ("hours", 1170, 365, None))
        self.assertIn("off_at = 06:05", config.render(cfg))
        self.assertIn("idle_off = auto", config.render(cfg))
        self.assertEqual(config.parse(config.render(cfg)), cfg)
        self.assertIs(make_config("[keyboard]\nidle_off = no\n").keyboard_idle_off, False)
        for bad in ("on_at = 24:00", "on_at = 7", "off_at = 7:5", "schedule = moon",
                    "idle_off = maybe"):
            with self.assertRaises(config.ConfigError, msg=bad):
                make_config("[keyboard]\n" + bad + "\n")

    def test_limits(self):
        from luxtide import config
        with self.assertRaises(config.ConfigError):
            make_config("[keyboard]\nidle_seconds = 2\n")
        with self.assertRaises(config.ConfigError):
            make_config("[keyboard]\nafter_sunset = 500\n")


class CommandLine(unittest.TestCase):
    def test_status_line(self):
        s = {"kbd_present": True, "kbd_enabled": True, "kbd_level": 0, "kbd_max": 3,
             "kbd_mode": "day", "kbd_next": int(time.time()) + 3600, "kbd_method": "upower",
             "kbd_idle": "wayland"}
        line = cli.keyboard_line(s)
        self.assertTrue(line.startswith("off, comes on at "))
        self.assertTrue(line.endswith("[UPower, idle times: Wayland]"))
        self.assertTrue(cli.keyboard_line(dict(s, kbd_level=2, kbd_mode="night"))
                        .startswith("2 of 3, goes off at"))
        self.assertEqual(cli.keyboard_line(dict(s, kbd_enabled=False)), "")

    def test_daemon_method(self):
        from gi.repository import GLib
        from luxtide.daemon import Daemon
        calls, replies = [], []
        d = types.SimpleNamespace(keyboard=types.SimpleNamespace(set_manual=calls.append))
        invocation = types.SimpleNamespace(
            return_value=lambda value: replies.append("ok"),
            return_dbus_error=lambda name, message: replies.append(name))
        Daemon._on_method(d, None, None, None, None, "SetKeyboard",
                          GLib.Variant("(i)", (-2,)), invocation)
        self.assertEqual((calls, replies), ([-2], ["ok"]))


if __name__ == "__main__":
    unittest.main()
