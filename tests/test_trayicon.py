"""The level drawn into the tray icon for hosts without labels."""

import tempfile
import unittest
import unittest.mock
import pathlib
from unittest import mock

import helpers  # noqa: F401
from luxtide import tray, trayicon


def write(base, name, text):
    (pathlib.Path(base) / name).write_text(text)


class Hosts(unittest.TestCase):
    def test_label_hosts(self):
        for process in ("gnome-shell", "ayatana-indica", "indicator-appli"):
            self.assertTrue(trayicon.label_host(process), process)
        for process in ("kded6", "plasmashell", "xfce4-panel", "xapp-sn-watcher",
                        "waybar", "lxqt-panel", ""):
            self.assertFalse(trayicon.label_host(process), process)


class PlasmaColours(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.base = self.dir.name

    def tearDown(self):
        self.dir.cleanup()

    def test_nothing_configured(self):
        self.assertEqual(trayicon.plasma_colours(self.base), (trayicon.WHITE, True))

    def test_default_theme_follows_the_header_colours(self):
        write(self.base, "kdeglobals",
              "[Colors:Window]\nForegroundNormal=1,2,3\n\n"
              "[Colors:Header][Inactive]\nForegroundNormal=9,9,9\n\n"
              "[Colors:Header]\nBackgroundNormal=222,224,226\nForegroundNormal=35,38,41\n")
        self.assertEqual(trayicon.plasma_colours(self.base), ((35, 38, 41), False))

    def test_window_colours_without_header(self):
        write(self.base, "kdeglobals", "[Colors:Window]\nForegroundNormal[$i]=200,201,202\n")
        self.assertEqual(trayicon.plasma_colours(self.base), ((200, 201, 202), False))

    def test_fixed_breeze_themes(self):
        write(self.base, "kdeglobals", "[Colors:Header]\nForegroundNormal=35,38,41\n")
        write(self.base, "plasmarc", "[Theme]\nname=breeze-dark\n")
        self.assertEqual(trayicon.plasma_colours(self.base), (trayicon.WHITE, False))
        write(self.base, "plasmarc", "[Theme]\nname=breeze-light\n")
        self.assertEqual(trayicon.plasma_colours(self.base), (trayicon.DARK, False))

    def test_other_themes_get_an_outline(self):
        write(self.base, "kdeglobals", "[Colors:Header]\nForegroundNormal=35,38,41\n")
        write(self.base, "plasmarc", "[Theme]\nname=Sweet\n")
        self.assertEqual(trayicon.plasma_colours(self.base), ((35, 38, 41), True))

    def test_broken_colour(self):
        write(self.base, "kdeglobals", "[Colors:Header]\nForegroundNormal=red\n")
        self.assertEqual(trayicon.plasma_colours(self.base), (trayicon.WHITE, True))

    def test_only_plasma_reads_kde_files(self):
        write(self.base, "plasmarc", "[Theme]\nname=breeze-light\n")
        self.assertEqual(trayicon.colours("kded6", self.base), (trayicon.DARK, False))
        self.assertEqual(trayicon.colours("xfce4-panel", self.base), (trayicon.WHITE, True))
        self.assertEqual(trayicon.watched_files("xfce4-panel", self.base), [])
        self.assertEqual(len(trayicon.watched_files("kded6", self.base)), 2)


SQUARE = ('<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16">'
          '<rect width="16" height="16" fill="#2e3436"/></svg>')


def opaque(data, size):
    """(column, row) of every pixel with any alpha."""
    return {((i // 4) % size, (i // 4) // size) for i in range(0, len(data), 4) if data[i]}


class Symbols(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.base = pathlib.Path(self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def place(self, folder, name):
        path = self.base / "icons" / "Adwaita" / folder / "status" / f"{name}.svg"
        path.parent.mkdir(parents=True)
        path.write_text(SQUARE)
        return str(path)

    def test_adwaita_layouts(self):
        new = self.place("symbolic", "weather-clear-symbolic")
        old = self.place("scalable", "daytime-sunset-symbolic")
        dirs = (str(self.base / "nothing"), str(self.base))
        self.assertEqual(trayicon.symbol_file("weather-clear-symbolic", dirs), new)
        self.assertEqual(trayicon.symbol_file("daytime-sunset-symbolic", dirs), old)
        self.assertIsNone(trayicon.symbol_file("weather-fog-symbolic", dirs))
        self.assertIsNone(trayicon.symbol_file("", dirs))

    def test_every_name_the_tray_uses_is_in_adwaita(self):
        if trayicon.symbol_file("weather-clear-symbolic") is None:
            self.skipTest("Adwaita is not installed")
        statuses = [{"config_error": "x"}, {"mode": "paused"}, {"mode": "override"},
                    {"mode": "auto", "phase": "night"}, {"mode": "auto", "phase": "dawn"},
                    {"mode": "auto", "phase": "day"},
                    {"mode": "auto", "phase": "day", "factor": 0.5},
                    {"mode": "auto", "phase": "dusk"}]
        for status in statuses:
            name = tray.icon_name(status)
            self.assertIsNotNone(trayicon.symbol_file(name), name)


@unittest.skipUnless(trayicon.available(), "python-cairo is not installed")
class Drawing(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.square = pathlib.Path(self.dir.name, "square.svg")
        self.square.write_text(SQUARE)

    def tearDown(self):
        self.dir.cleanup()

    def test_every_size_in_network_byte_order(self):
        colour = (10, 120, 230)
        for icon in ("", "weather-clear-symbolic"):
            pixmaps = trayicon.pixmaps("54", icon, colour, False)
            self.assertEqual([p[0] for p in pixmaps], list(trayicon.SIZES))
            for width, height, data in pixmaps:
                self.assertEqual(width, height)
                self.assertEqual(len(data), width * height * 4)
                solid = [data[i + 1:i + 4] for i in range(0, len(data), 4) if data[i] == 255]
                self.assertTrue(solid, width)
                self.assertTrue(all(tuple(p) == colour for p in solid))
                edges = [data[i:i + 4] for i in range(0, len(data), 4) if 0 < data[i] < 255]
                for a, r, g, b in edges:      # anti-aliased edges keep the colour,
                    # within what 8-bit premultiplication leaves of it
                    self.assertLessEqual(max(abs(r - 10), abs(g - 120), abs(b - 230)),
                                         255 // a + 1)

    def test_three_digits_fit(self):
        _, _, data = trayicon.render("100", 22, trayicon.WHITE, True)
        pixels = opaque(data, 22)
        self.assertGreater(min(c for c, _ in pixels), 0)
        self.assertLess(max(c for c, _ in pixels), 21)
        self.assertGreater(min(r for _, r in pixels), 0)
        self.assertLess(max(r for _, r in pixels), 21)

    def test_nothing_cut_at_the_edges_with_the_symbol(self):
        for text in ("5", "54", "100"):
            for outline in (True, False):
                for size in trayicon.SIZES:
                    _, _, data = trayicon.render(text, size, trayicon.WHITE, outline,
                                                 str(self.square))
                    edge = [data[i] for i in range(0, len(data), 4)
                            if (i // 4) % size == size - 1 or (i // 4) // size == size - 1]
                    self.assertLess(max(edge), 255, (text, outline, size))

    def test_symbol_top_left_number_bottom_right(self):
        if trayicon._rsvg() is None:
            self.skipTest("librsvg is not installed")
        _, _, alone = trayicon.render("54", 22, trayicon.WHITE, False)
        _, _, both = trayicon.render("54", 22, trayicon.WHITE, False, str(self.square))
        corner = {(c, r) for c in range(4) for r in range(4)}
        self.assertFalse(corner & opaque(alone, 22))
        self.assertEqual(corner & opaque(both, 22), corner)
        # The number sits low on the right, smaller than alone, with a gap
        # cut between it and the symbol under it.
        number = {(c, r) for c, r in opaque(both, 22) if c > 14 and r > 14}
        self.assertTrue(number)
        self.assertLess(len(opaque(both, 22) - corner), 22 * 22)
        rows_alone = {r for _, r in opaque(alone, 22)}
        self.assertGreater(min(r for _, r in number), min(rows_alone))
        symbol = round(22 * trayicon.SYMBOL)
        cut = [(c, r) for c in range(symbol) for r in range(symbol)
               if both[(r * 22 + c) * 4] == 0]
        self.assertTrue(cut)

    def test_number_alone_without_librsvg(self):
        _, _, alone = trayicon.render("54", 22, trayicon.WHITE, True)
        with mock.patch.object(trayicon, "_rsvg", return_value=None):
            _, _, without = trayicon.render("54", 22, trayicon.WHITE, True, str(self.square))
        self.assertEqual(without, alone)

    def test_number_alone_with_a_broken_symbol(self):
        if trayicon._rsvg() is None:
            self.skipTest("librsvg is not installed")
        broken = pathlib.Path(self.dir.name, "broken.svg")
        broken.write_text("<svg")
        _, _, alone = trayicon.render("54", 22, trayicon.WHITE, False)
        with self.assertLogs("luxtide.trayicon", "WARNING"):
            _, _, drawn = trayicon.render("54", 22, trayicon.WHITE, False, str(broken))
        self.assertEqual(drawn, alone)

    def test_unknown_icon_draws_the_number_alone(self):
        self.assertEqual(trayicon.pixmaps("54", "no-such-icon-symbolic", trayicon.WHITE, True),
                         trayicon.pixmaps("54", "", trayicon.WHITE, True))


def bare_tray(status, host):
    item = tray.Tray.__new__(tray.Tray)
    item.status = status
    item._host = host
    return item


class LevelDisplay(unittest.TestCase):
    STATUS = {"level": 54, "mode": "auto", "phase": "day", "show_level": True}

    def test_off(self):
        for host in ("gnome-shell", "xfce4-panel", "waybar", "", None):
            item = bare_tray(dict(self.STATUS, show_level=False), host)
            self.assertEqual(item._level_display(), ("", []), host)

    @unittest.skipUnless(trayicon.available() and trayicon._rsvg(), "no cairo or librsvg")
    def test_off_draws_the_symbol_for_qt_hosts(self):
        with tempfile.NamedTemporaryFile("w", suffix=".svg") as square:
            square.write(SQUARE)
            square.flush()
            trayicon.pixmaps.cache_clear()
            self.addCleanup(trayicon.pixmaps.cache_clear)
            with unittest.mock.patch.object(trayicon, "symbol_file", return_value=square.name):
                for host in ("kded6", "plasmashell", "lxqt-panel"):
                    item = bare_tray(dict(self.STATUS, show_level=False), host)
                    label, pixmaps = item._level_display()
                    self.assertEqual(label, "", host)
                    self.assertEqual([p[0] for p in pixmaps], list(trayicon.SIZES), host)
                    for width, _, data in pixmaps:
                        self.assertTrue(opaque(data, width), host)

    def test_off_keeps_the_name_when_the_symbol_cannot_be_drawn(self):
        self.assertEqual(trayicon.pixmaps("", "no-such-icon-symbolic", trayicon.WHITE, True), [])

    def test_label_next_to_the_icon_on_gnome(self):
        item = bare_tray(self.STATUS, "gnome-shell")
        self.assertEqual(item._level_display(), ("54%", []))

    def test_label_until_the_host_is_known(self):
        self.assertEqual(bare_tray(self.STATUS, None)._level_display(), ("54%", []))

    @unittest.skipUnless(trayicon.available(), "python-cairo is not installed")
    def test_number_as_the_icon_elsewhere(self):
        for host in ("kded6", "xfce4-panel", "waybar", ""):
            label, pixmaps = bare_tray(self.STATUS, host)._level_display()
            self.assertEqual(label, "", host)
            self.assertEqual(len(pixmaps), len(trayicon.SIZES), host)

    def test_keys_level_wins(self):
        item = bare_tray(dict(self.STATUS, shown=70), "gnome-shell")
        self.assertEqual(item._level_display(), ("70%", []))

    def test_no_number_with_broken_settings(self):
        item = bare_tray(dict(self.STATUS, config_error="bad"), "gnome-shell")
        self.assertEqual(item._level_display(), ("", []))


if __name__ == "__main__":
    unittest.main()
