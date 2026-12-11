"""Daemon decisions that need no bus: following the location, weather gating."""

import pathlib
import tempfile
import types
import unittest

import helpers  # noqa: F401
from helpers import make_config
from luxtide import config as config_module, locate
from luxtide.daemon import Daemon


def stub(cfg):
    calls = []
    return types.SimpleNamespace(cfg=cfg, _locator=object(), _follow_error="",
                                 publish=lambda *a, **k: calls.append("publish"),
                                 calls=calls)


class FollowingTheLocation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = pathlib.Path(self.tmp.name) / "config.ini"

    def daemon(self, lat=54.35, lon=18.65):
        cfg = make_config()
        cfg.latitude, cfg.longitude = lat, lon
        cfg.location_follow = True
        cfg.source = self.path
        return stub(cfg)

    def test_rough_fix_keeps_the_saved_location(self):
        d = self.daemon()
        Daemon._follow_done(d, locate.Fix(52.23, 21.01, 25000), None)
        self.assertEqual((d.cfg.latitude, d.cfg.longitude), (54.35, 18.65))
        self.assertFalse(self.path.exists())
        self.assertIsNone(d._locator)

    def test_good_fix_elsewhere_is_saved(self):
        d = self.daemon()
        Daemon._follow_done(d, locate.Fix(50.0614, 19.9366, 35), None)
        saved = config_module.load(self.path)
        self.assertEqual((saved.latitude, saved.longitude), (50.0614, 19.9366))
        self.assertEqual(saved.location_method, "geoclue")
        self.assertEqual(saved.location_accuracy, 35)
        self.assertTrue(saved.location_follow)

    def test_small_move_is_not_saved(self):
        d = self.daemon()
        Daemon._follow_done(d, locate.Fix(54.3520, 18.6510, 35), None)
        self.assertFalse(self.path.exists())

    def test_error_is_reported_in_the_status(self):
        d = self.daemon()
        Daemon._follow_done(d, None, "The location service refused.")
        self.assertEqual(d._follow_error, "The location service refused.")
        self.assertIn("publish", d.calls)
        Daemon._follow_done(d, locate.Fix(50.0614, 19.9366, 35), None)
        self.assertEqual(d._follow_error, "")


class WeatherNeedsALocation(unittest.TestCase):
    def test_blocked_with_the_reference_city(self):
        cfg = make_config("[weather]\nenabled = yes\n")
        d = types.SimpleNamespace(cfg=cfg, schedule=types.SimpleNamespace(
            location_source="timezone"))
        self.assertTrue(Daemon.weather_blocked(d))
        d.schedule.location_source = "config"
        self.assertFalse(Daemon.weather_blocked(d))
        cfg.weather_enabled = False
        d.schedule.location_source = "timezone"
        self.assertFalse(Daemon.weather_blocked(d))


if __name__ == "__main__":
    unittest.main()


class KernelReportsWrites(unittest.TestCase):
    """A notification from the kernel instead of reading the panel every 3 s."""

    def setUp(self):
        from unittest import mock
        from luxtide import daemon, outputs
        from luxtide.config import DisplaySettings
        from test_outputs import Clock, FakeActuator, FakeScheduler, wait
        self.actuator = FakeActuator()
        self.actuator.kind = "backlight"
        self.actuator.readable = True
        self.clock = Clock()
        self.scheduler = FakeScheduler()
        self.output = outputs.Output("internal", "Panel", self.actuator, DisplaySettings(),
                                     None, lambda: True, self.scheduler, clock=self.clock)
        self.addCleanup(self.output.close)
        self.output.ensure(60, self.clock())
        wait(self.actuator, 1)
        self.ticks = []
        d = types.SimpleNamespace(cfg=make_config(), schedule=object(),
                                  outputs={"internal": self.output}, _idle=lambda: None,
                                  tick=lambda *a: self.ticks.append(1))
        d._take_manual = lambda o: Daemon._take_manual(d, o)
        d._backlight_written = lambda o: Daemon._backlight_written(d, o)
        self.d = d
        until = mock.patch.object(daemon.policy, "resolve_until", return_value=None)
        until.start()
        self.addCleanup(until.stop)

    def test_a_key_is_taken_at_once(self):
        self.clock.now += 60
        self.actuator.value = 35
        self.d._backlight_written(self.output)
        self.assertEqual(self.output.manual_hold.level, 35)
        self.assertEqual(self.ticks, [1])

    def test_our_own_write_is_looked_at_once_it_settles(self):
        from test_outputs import wait
        self.clock.now += 60                            # long after the wake-up
        self.output.ensure(40, self.clock())
        wait(self.actuator, 2)
        self.d._backlight_written(self.output)          # ours, a moment ago
        self.assertEqual(self.ticks, [])
        [(delay, recheck)] = self.scheduler.timeouts
        self.assertAlmostEqual(delay, 5.05)
        self.actuator.value = 35                        # a key pressed meanwhile
        self.clock.now += delay
        recheck()
        self.assertEqual(self.output.manual_hold.level, 35)
        self.assertEqual(self.ticks, [1])

    def test_nothing_changed_nothing_done(self):
        self.clock.now += 60
        self.d._backlight_written(self.output)
        self.assertIsNone(self.output.manual_hold)
        self.assertEqual((self.ticks, self.scheduler.timeouts), ([], []))

    def test_slow_poll_once_the_kernel_reports(self):
        import time
        from unittest import mock
        from luxtide import daemon
        self.d.started, self.d.decision = time.monotonic() - 100, None
        self.assertEqual(Daemon._poll_interval(self.d), daemon.POLL_MANUAL)
        self.output.kernel_watch = mock.Mock()
        self.assertEqual(Daemon._poll_interval(self.d), daemon.POLL_SLOW)
        self.output.awake = False                       # waiting for it to light up
        self.assertEqual(Daemon._poll_interval(self.d), daemon.POLL_MANUAL)

    def test_closed_output_is_ignored(self):
        self.clock.now += 60
        self.actuator.value = 35
        self.d.outputs = {}
        self.d._backlight_written(self.output)
        self.assertIsNone(self.output.manual_hold)


class OpeningTheSettings(unittest.TestCase):
    """OpenSettings, which the Plasma widget calls: known pages only."""

    def call(self, page):
        opened = []
        replies = []
        daemon = types.SimpleNamespace(open_settings=lambda *args: opened.append(args))
        invocation = types.SimpleNamespace(
            return_value=lambda value: replies.append("ok"),
            return_dbus_error=lambda name, message: replies.append(name))
        from gi.repository import GLib
        Daemon._on_method(daemon, None, None, None, None, "OpenSettings",
                          GLib.Variant("(s)", (page,)), invocation)
        return opened, replies

    def test_pages(self):
        self.assertEqual(self.call(""), ([()], ["ok"]))
        self.assertEqual(self.call("pause"), ([("--pause",)], ["ok"]))
        self.assertEqual(self.call("locate"), ([("--locate",)], ["ok"]))

    def test_nothing_else_reaches_the_command_line(self):
        opened, replies = self.call("--help")
        self.assertEqual(opened, [])
        self.assertEqual(replies, ["io.github.MikolajQ.Luxtide.Error.InvalidArgs"])
