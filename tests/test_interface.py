"""Tray menu model and command-line parsing."""

import datetime as dt
import pathlib
import time
import unittest

import helpers  # noqa: F401
from gi.repository import GLib
from luxtide import cli, policy, tray


class Recorder:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        return lambda *args: self.calls.append((name, args))


def labels(item):
    found = []
    for child in item.children:
        if not child.visible:
            continue
        if not child.separator:
            found.append(child.label)
        found += labels(child)
    return found


def find(item, label):
    for child in item.children:
        if child.label == label:
            return child
        hit = find(child, label)
        if hit:
            return hit
    return None


STATUS = {"level": 37, "mode": "auto", "phase": "dusk", "next_change": 1_800_000_000,
          "next_level": 30, "until": 0, "pause_presets": [15, 30, 60, 120],
          "sunrise": 1_799_960_000, "sunset": 1_799_990_000, "weather_enabled": True,
          "cloud": 80.0, "factor": 0.9, "next_phase": 1_800_001_000, "outputs": []}


class TrayMenu(unittest.TestCase):
    def test_auto(self):
        actions = Recorder()
        root = tray.build_menu(STATUS, actions, {})
        texts = labels(root)
        self.assertEqual(texts[0], "Brightness 37 %")
        self.assertIn("Cloud cover 80 %, -10 %", texts)
        self.assertNotIn("Back to schedule", texts)
        find(root, "30 minutes").action()
        name, (until,) = actions.calls[-1]
        self.assertEqual(name, "pause")
        self.assertAlmostEqual(until, time.time() + 1800, delta=2)
        find(root, "50 %").action()
        self.assertEqual(actions.calls[-1], ("set_level", (50, policy.NEXT_PHASE)))
        find(root, "Until resumed").action()
        self.assertEqual(actions.calls[-1], ("pause", (policy.FOREVER,)))

    def test_paused_offers_resume_and_extension(self):
        status = dict(STATUS, mode="paused", until=2_000_000_000)
        actions = Recorder()
        root = tray.build_menu(status, actions, {"last_pause_minutes": 45})
        texts = labels(root)
        self.assertTrue(texts[0].startswith("Paused at 37 %"))
        self.assertIn("Resume now", texts)
        self.assertIn("45 minutes (last used)", texts)
        find(root, "Extend pause by 15 min").action()
        self.assertEqual(actions.calls[-1], ("pause", (2_000_000_000 + 900,)))

    def test_override_offers_back_to_schedule(self):
        root = tray.build_menu(dict(STATUS, mode="override", until=2_000_000_000),
                               Recorder(), {})
        self.assertIn("Back to schedule", labels(root))

    def test_config_error(self):
        root = tray.build_menu({"config_error": "bad"}, Recorder(), {})
        self.assertEqual(labels(root), ["Settings error", "bad", "Open settings…"])

    def test_ids_are_unique(self):
        root = tray.build_menu(STATUS, Recorder(), {})
        table = tray.number_items(root)
        self.assertEqual(sorted(table), list(range(len(table))))
        self.assertIs(table[0], root)

    def test_location_entry_only_without_a_location(self):
        self.assertNotIn("Set your location…", labels(tray.build_menu(STATUS, Recorder(), {})))
        actions = Recorder()
        root = tray.build_menu(dict(STATUS, location_source="timezone"), actions, {})
        find(root, "Set your location…").action()
        self.assertEqual(actions.calls[-1], ("open_locate", ()))

    def test_brighter_and_dimmer_stop_at_the_limits(self):
        top = tray.build_menu(dict(STATUS, level=100), Recorder(), {})
        self.assertFalse(find(top, "Brighter").enabled)
        self.assertTrue(find(top, "Dimmer").enabled)
        bottom = tray.build_menu(dict(STATUS, level=1), Recorder(), {})
        self.assertFalse(find(bottom, "Dimmer").enabled)
        actions = Recorder()
        find(tray.build_menu(STATUS, actions, {}), "Dimmer").action()
        self.assertEqual(actions.calls[-1], ("step", (-1,)))


class ExtensionClient:
    """The caching rules of GNOME's AppIndicator extension (dbusMenu.js).

    On LayoutUpdated it fetches the tree with only "type" and
    "children-display"; items it already knows keep every other property
    unless ItemsPropertiesUpdated said otherwise. New items are read in full.
    """

    def __init__(self, model):
        self.model = model
        self.props = {}
        self.children = {}
        self.fetch_layout()

    def fetch_layout(self):
        seen = set()

        def walk(item):
            seen.add(item.id)
            full = item.properties()
            if item.id in self.props:
                for name in ("type", "children-display"):
                    if name in full:
                        self.props[item.id][name] = full[name].unpack()
            else:
                self.props[item.id] = {k: v.unpack() for k, v in full.items()}
            self.children[item.id] = [child.id for child in item.children]
            for child in item.children:
                walk(child)

        walk(self.model.root)
        for gone in set(self.props) - seen:
            del self.props[gone]

    def apply(self, reshaped, updated, removed):
        if reshaped:
            self.fetch_layout()
        for item_id, changed in updated:
            if item_id in self.props:
                self.props[item_id].update({k: v.unpack() for k, v in changed.items()})
        for item_id, names in removed:
            for name in names:
                self.props.get(item_id, {}).pop(name, None)

    def shown(self, item_id=0):
        """Labels as drawn, depth first, with the id a click would send."""
        rows = []
        for child in self.children.get(item_id, []):
            p = self.props[child]
            if not p.get("visible", True) or p.get("type") == "separator":
                continue
            rows.append((p.get("label", ""), child))
            rows += self.shown(child)
        return rows


class SfwbarClient:
    """The menu of sfwbar 1.0_beta17 (src/snimenu.c, src/gui/menuitem.c).

    It reads nothing but the layout, and only a newer one. Rows it knows get
    the new label and, by mistake, sfwbar's logo; others are inserted by id.
    "visible" is ignored, what follows "%" in a label names an icon, and a
    mark is drawn once, when the row is created.
    """

    def __init__(self, model):
        self.model = model
        self.revision = 0
        self.rows = {}
        self.apply(True, [], [])

    def apply(self, reshaped, _updated, _removed):
        if reshaped and self.model.revision > self.revision:
            self.revision = self.model.revision
            tree = GLib.Variant("(ia{sv}av)", tray.layout(
                self.model.root, -1, plain=self.model.plain)).unpack()
            self.rows = self.parse(tree[2], self.rows)

    def parse(self, nodes, known):
        rows = {}
        for item_id, props, children in nodes:
            old = known.get(item_id, {"mark": props.get("toggle-state"), "rows": {}})
            label, _, icon = props.get("label", "").partition("%")
            if item_id in known:
                icon = "logo"
            rows[item_id] = {"label": label, "icon": icon, "mark": old["mark"],
                             "separator": props.get("type") == "separator",
                             "toggle": props.get("toggle-type"),
                             "rows": self.parse(children, old["rows"])}
        return dict(sorted(rows.items()))

    def walk(self, rows=None):
        for item_id, row in (self.rows if rows is None else rows).items():
            if not row["separator"]:
                yield item_id, row
            yield from self.walk(row["rows"])

    def shown(self):
        return [row["label"] for _, row in self.walk()]


class PlainMenu(unittest.TestCase):
    """What sfwbar shows is what the menu says."""

    def check(self, model, client, status, prefs=None):
        root = tray.build_menu(status, Recorder(), prefs or {})
        client.apply(*model.update(root))
        self.assertEqual(client.shown(),
                         [label.replace("%", tray.PERCENT) for label in labels(root)])
        for item_id, row in client.walk():
            self.assertEqual(row["icon"], "")
            self.assertNotEqual(row["toggle"], "radio")
            if row["toggle"]:
                self.assertEqual(row["mark"], int(model.items[item_id].checked))

    def start(self, status):
        model = tray.MenuModel(plain=True)
        model.update(tray.build_menu(status, Recorder(), {}))
        return model, SfwbarClient(model)

    def test_every_state(self):
        states = TrayMenuUpdates.STATES
        for first in states:
            model, client = self.start(first)
            for status in states + states[::-1]:
                with self.subTest(first=first, status=status):
                    self.check(model, client, status)

    def test_pause_lengths_changed_in_the_settings(self):
        model, client = self.start(STATUS)
        self.check(model, client, dict(STATUS, pause_presets=[5, 15, 45]))
        self.check(model, client, STATUS, {"last_pause_minutes": 45})

    def test_check_mark_follows_the_setting(self):
        model, client = self.start(STATUS)
        self.check(model, client, dict(STATUS, autostart=True))
        self.check(model, client, dict(STATUS, autostart=False))

    def test_quiet_when_nothing_changed(self):
        model, _ = self.start(STATUS)
        revision = model.revision
        self.assertEqual(model.update(tray.build_menu(STATUS, Recorder(), {})), (False, [], []))
        self.assertEqual(model.revision, revision)

    def test_clicks_on_an_old_menu_do_not_hit_another_entry(self):
        model, client = self.start(STATUS)
        before = {item_id: row["label"] for item_id, row in client.walk()}
        self.check(model, client, dict(STATUS, pause_presets=[5, 15, 45], autostart=True))
        for item_id, label in before.items():
            self.assertNotIn(item_id, model.items)


class TrayMenuUpdates(unittest.TestCase):
    STATES = [
        STATUS,
        dict(STATUS, mode="override", level=75, until=2_000_000_000),
        dict(STATUS, mode="override", level=50, until=2_000_000_000, weather_enabled=False),
        dict(STATUS, mode="paused", level=50, until=2_000_000_000),
        dict(STATUS, mode="paused", level=50, until=0, sunrise=0),
        dict(STATUS, outputs=[{"label": "Monitor", "state": "failed"}]),
        {"config_error": "bad"},
        dict(STATUS, level=99, next_change=0),
    ]

    def test_extension_shows_what_we_mean(self):
        model = tray.MenuModel()
        model.update(tray.build_menu(self.STATES[0], Recorder(), {}))
        client = ExtensionClient(model)
        for status in self.STATES[1:] + self.STATES[:1]:
            root = tray.build_menu(status, Recorder(), {})
            client.apply(*model.update(root))
            for label, item_id in client.shown():
                with self.subTest(status=status, label=label):
                    self.assertEqual(model.items[item_id].label.replace("_", "__"), label)
            self.assertEqual([label for label, _ in client.shown()], labels(root))

    def test_clicks_reach_the_item_shown(self):
        model = tray.MenuModel()
        actions = Recorder()
        model.update(tray.build_menu(STATUS, actions, {}))
        client = ExtensionClient(model)
        client.apply(*model.update(tray.build_menu(self.STATES[1], actions, {})))
        for label, level in (("75 %", 75), ("10 %", 10)):
            item_id = dict(client.shown())[label]
            model.items[item_id].action()
            self.assertEqual(actions.calls[-1], ("set_level", (level, policy.NEXT_PHASE)))

    def test_mode_changes_keep_the_shape(self):
        model = tray.MenuModel()
        model.update(tray.build_menu(STATUS, Recorder(), {}))
        for status in self.STATES[1:5]:
            reshaped, updated, _ = model.update(tray.build_menu(status, Recorder(), {}))
            self.assertFalse(reshaped, status)
            self.assertTrue(updated)
        reshaped, _, _ = model.update(tray.build_menu(self.STATES[4], Recorder(), {}))
        self.assertFalse(reshaped)

    def test_ids_survive_a_round_trip(self):
        model = tray.MenuModel()
        model.update(tray.build_menu(STATUS, Recorder(), {}))
        before = {item.label: i for i, item in model.items.items()}
        model.update(tray.build_menu({"config_error": "bad"}, Recorder(), {}))
        model.update(tray.build_menu(STATUS, Recorder(), {}))
        after = {item.label: i for i, item in model.items.items()}
        self.assertEqual(before, after)

    def test_durations_and_icons(self):
        self.assertEqual(tray.duration_label(45), "45 minutes")
        self.assertEqual(tray.duration_label(60), "1 hour")
        self.assertEqual(tray.duration_label(150), "2 h 30 min")
        self.assertEqual(tray.icon_name(dict(STATUS, mode="paused")),
                         "media-playback-pause-symbolic")
        self.assertEqual(tray.icon_name(dict(STATUS, phase="night")),
                         "weather-clear-night-symbolic")
        self.assertEqual(tray.icon_name(dict(STATUS, phase="day")),
                         "weather-few-clouds-symbolic")
        self.assertEqual(tray.icon_name(STATUS), "daytime-sunset-symbolic")
        self.assertEqual(tray.icon_name(dict(STATUS, phase="dawn")), "daytime-sunrise-symbolic")
        self.assertEqual(tray.icon_name(dict(STATUS, mode="override")),
                         "display-brightness-symbolic")

    def test_brightness_keys_show_in_the_tray(self):
        until = 1_800_001_000
        keys = dict(STATUS, shown=51, keys_level=51, keys_until=until, keys_all=True)
        root = tray.build_menu(keys, Recorder(), {})
        texts = labels(root)
        self.assertEqual(texts[0], f"Manual 51 % until {tray.clock(until)}")
        self.assertIn("Back to schedule", texts)
        self.assertFalse(any(t.startswith("Next:") for t in texts))
        self.assertFalse(any(t.startswith("Other displays") for t in texts))
        self.assertEqual(tray.icon_name(keys), "display-brightness-symbolic")
        self.assertEqual(tray.shown_level(keys), 51)
        # A laptop with an external monitor: only the panel is held.
        texts = labels(tray.build_menu(dict(keys, keys_all=False), Recorder(), {}))
        self.assertIn("Other displays: 37 %", texts)
        # Paused, the pause is what the menu talks about.
        texts = labels(tray.build_menu(dict(keys, mode="paused"), Recorder(), {}))
        self.assertTrue(texts[0].startswith("Paused at 37 %"))

    def test_keys_keep_the_menu_shape(self):
        plain = tray.MenuModel()
        plain.update(tray.build_menu(STATUS, Recorder(), {}))
        keys = dict(STATUS, shown=51, keys_level=51, keys_until=0, keys_all=False)
        reshaped, _, _ = plain.update(tray.build_menu(keys, Recorder(), {}))
        self.assertFalse(reshaped)


class DaemonLogging(unittest.TestCase):
    def test_log_file_without_journal(self):
        import io
        import logging
        import os
        import tempfile
        from unittest import mock
        root = logging.getLogger()
        before = list(root.handlers)
        with tempfile.TemporaryDirectory() as state, \
                mock.patch.dict(os.environ, {"XDG_STATE_HOME": state}), \
                mock.patch.object(cli.sys, "stderr", io.StringIO()):
            os.environ.pop("JOURNAL_STREAM", None)
            cli.setup_daemon_logging(False)
            added = [h for h in root.handlers if h not in before]
            try:
                files = [h for h in added if isinstance(h, logging.FileHandler)]
                self.assertEqual(len(files), 1)
                logging.getLogger("luxtide").warning("hello")
                files[0].flush()
                text = (pathlib.Path(state) / "luxtide" / "daemon.log").read_text()
                self.assertIn("hello", text)
            finally:
                for handler in added:
                    root.removeHandler(handler)
                    handler.close()


class TraceOnRequest(unittest.TestCase):
    """The key trace wakes the CPU 5 times a second: never without asking."""

    def started(self, argv, environ):
        import os
        from unittest import mock
        from luxtide import daemon, trace
        args = cli.build_parser().parse_args(["daemon", *argv])
        device = mock.Mock(path="/sys/class/backlight/x")
        with mock.patch.dict(os.environ, environ), \
                mock.patch.object(cli, "setup_daemon_logging"), \
                mock.patch.object(cli.displays, "list_backlights", return_value=[device]), \
                mock.patch.object(cli.displays, "pick_backlight", return_value=device), \
                mock.patch.object(trace, "start", return_value=True) as start, \
                mock.patch.object(daemon, "Daemon"):
            if "LUXTIDE_TRACE" not in environ:
                os.environ.pop("LUXTIDE_TRACE", None)
            args.func(args)
        return start.called

    def test_off_by_default(self):
        self.assertFalse(self.started([], {}))
        self.assertFalse(self.started([], {"LUXTIDE_TRACE": "0"}))

    def test_on_request(self):
        self.assertTrue(self.started(["--trace"], {}))
        self.assertTrue(self.started([], {"LUXTIDE_TRACE": "1"}))
        self.assertFalse(self.started(["--trace", "--dry-run"], {}))


class Durations(unittest.TestCase):
    def test_parse_when(self):
        now = dt.datetime(2026, 11, 7, 14, 0).astimezone().timestamp()
        self.assertEqual(cli.parse_when("30m", now), now + 1800)
        self.assertEqual(cli.parse_when("90", now), now + 5400)
        self.assertEqual(cli.parse_when("1h30m", now), now + 5400)
        self.assertEqual(cli.parse_when("2h", now), now + 7200)
        self.assertEqual(cli.parse_when("1h 15", now), now + 4500)
        self.assertEqual(cli.parse_when("15:30", now), now + 5400)
        self.assertEqual(cli.parse_when("13:00", now), now + 23 * 3600)    # tomorrow
        self.assertEqual(cli.parse_when("phase", now), policy.NEXT_PHASE)
        self.assertEqual(cli.parse_when("", now), policy.FOREVER)
        for bad in ("soon", "25:00", "0m", "h"):
            with self.assertRaises(ValueError, msg=bad):
                cli.parse_when(bad, now)


if __name__ == "__main__":
    unittest.main()
