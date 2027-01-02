"""Software dimming: the layer's protocol against a fake compositor."""

import os
import struct
import tempfile
import time
import unittest

import helpers
from luxtide import config, idle
from luxtide.backends import software
from test_idle import Compositor

GLOBALS = [(1, "wl_compositor", 6), (2, "zwlr_layer_shell_v1", 4), (3, "wp_viewporter", 1),
           (4, "wp_single_pixel_buffer_manager_v1", 1), (5, "wl_output", 4),
           (6, "wl_output", 4)]
OUTPUTS = {5: "DP-1", 6: "VGA-1"}


class Desktop(Compositor):
    """Plays the compositor's part of layer-shell, for one client."""

    def __init__(self, path, globals_=GLOBALS):
        self.offered = globals_
        self.objects = {}                # id -> interface
        self.outputs = {}                # id -> connector
        self.pixels = []                 # alpha of each buffer, 0-1
        self.calls = []                  # (interface, opcode, body)
        self.layer = None
        super().__init__(path)

    def handle(self, obj, opcode, body):
        words = struct.unpack(f"={len(body) // 4}I", body)
        kind = self.objects.get(obj)
        self.calls.append((kind, opcode, body))
        if obj == 1 and opcode == 1:
            self.objects[words[0]] = "registry"
            for name, interface, version in self.offered:
                self.send(words[0], 0, struct.pack("=I", name) + idle.pack_string(interface)
                          + struct.pack("=I", version))
        elif obj == 1:
            self.send(words[0], 0, struct.pack("=I", 0))
            self.send(1, 1, struct.pack("=I", words[0]))
        elif kind == "registry":
            interface, offset = idle.read_string(body, 4)
            new = idle.read_uint(body, offset + 4)[0]
            self.objects[new] = interface
            if interface == "wl_output":
                self.outputs[new] = OUTPUTS[words[0]]
                self.send(new, 4, idle.pack_string(OUTPUTS[words[0]]))
        elif kind == "wl_compositor":
            self.objects[words[0]] = "region" if opcode else "surface"
        elif kind == "wp_viewporter":
            self.objects[words[0]] = "viewport"
        elif kind == "zwlr_layer_shell_v1":
            self.layer, self.shown_on = words[0], self.outputs[words[2]]
            self.objects[words[0]] = "layer"
        elif kind == "wp_single_pixel_buffer_manager_v1":
            self.objects[words[0]] = "pixel"
            self.pixels.append(words[4] / 0xFFFFFFFF)
        elif kind == "surface" and opcode == 6 and not self.pixels:
            self.configure(1280, 1024)

    def configure(self, width, height):
        self.send(self.layer, 0, struct.pack("=III", 7, width, height))

    def count(self, kind, opcode):
        return sum(call[:2] == (kind, opcode) for call in self.calls)


class Dimming(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.environ = {"XDG_RUNTIME_DIR": self.tmp.name, "WAYLAND_DISPLAY": "wayland-0"}

    def desktop(self, **kwargs):
        desktop = Desktop(os.path.join(self.tmp.name, "wayland-0"), **kwargs)
        self.addCleanup(desktop.close)
        return desktop

    def actuator(self, output="VGA-1"):
        actuator = software.SoftwareActuator(output, 40, environ=self.environ, wait=0)
        self.addCleanup(actuator.close)
        return actuator

    def until(self, condition):
        end = time.monotonic() + 2
        while not condition() and time.monotonic() < end:
            time.sleep(0.01)
        self.assertTrue(condition())

    def test_scale(self):
        self.assertAlmostEqual(software.brightness(100, 40), 1)
        self.assertAlmostEqual(software.brightness(1, 40), 0.4)

    def test_layer_over_the_right_output_lets_clicks_through(self):
        desktop, actuator = self.desktop(), self.actuator()
        self.assertTrue(actuator.write(1), actuator.error)
        self.assertEqual(desktop.shown_on, "VGA-1")
        self.assertAlmostEqual(desktop.pixels[-1], 0.6, places=6)
        # The input region is a fresh region nothing was added to.
        self.assertEqual(desktop.count("surface", 5), 1)
        self.assertEqual(desktop.count("region", 1), 0)
        # No keyboard either: interactivity stays at its default, none.
        self.assertEqual(desktop.count("layer", 4), 0)
        self.assertFalse(actuator.stale())
        self.assertTrue(actuator.write(100))
        self.assertIsNone(actuator._layer)
        self.assertFalse(actuator.stale())

    def test_full_brightness_needs_no_desktop(self):
        self.assertTrue(self.actuator().write(100))

    def test_lost_layer_is_noticed(self):
        desktop, actuator = self.desktop(), self.actuator()
        self.assertTrue(actuator.write(50))
        desktop.send(desktop.layer, 1)                       # closed
        self.until(actuator.stale)

    def test_new_darkest_is_written(self):
        self.desktop()
        actuator = self.actuator()
        self.assertTrue(actuator.write(50))
        actuator.darkest = 60
        self.assertTrue(actuator.stale())

    def test_resize_is_followed(self):
        desktop, actuator = self.desktop(), self.actuator()
        self.assertTrue(actuator.write(50))
        desktop.configure(1920, 1080)
        self.until(lambda: not actuator.stale()
                   and ("viewport", 2, struct.pack("=II", 1920, 1080)) in desktop.calls)

    def test_reasons_for_failure(self):
        self.assertFalse(self.actuator().write(50))
        self.desktop(globals_=[g for g in GLOBALS if g[0] != 2])
        actuator = self.actuator()
        self.assertFalse(actuator.write(50))
        self.assertIn("zwlr_layer_shell_v1", actuator.error)

    def test_unknown_output(self):
        self.desktop()
        actuator = self.actuator("HDMI-A-1")
        self.assertFalse(actuator.write(50))
        self.assertIn("HDMI-A-1", actuator.error)


class Settings(unittest.TestCase):
    def test_round_trip(self):
        cfg = helpers.make_config("[software]\ndarkest = 55\n"
                                  "[display:GSM-L1753S]\nmethod = software\n")
        again = config.parse(config.render(cfg))
        self.assertEqual(again.software_darkest, 55)
        self.assertEqual(again.display("GSM-L1753S").method, "software")
        self.assertEqual(again.display("other").method, "ddc")

    def test_unknown_method(self):
        with self.assertRaises(config.ConfigError):
            helpers.make_config("[display:X]\nmethod = magic\n")


if __name__ == "__main__":
    unittest.main()
