"""Software dimming: a see-through black layer over the whole screen.

For monitors that take no DDC/CI commands. The layer is a surface of the
wlr-layer-shell protocol (labwc, sway, Hyprland, niri, Plasma; not GNOME)
that lets every click and key through. The backlight stays as it is, so
black does not get darker and no power is saved.

Dimming through the graphics card's colour table would be the other way, but
only one program at a time can hold that, and it is left to those that set
the colour temperature (gammastep, wlsunset). The layer does not touch it.

The layer is one pixel stretched by the compositor: nothing is drawn here.
It disappears with the connection, which is why that is kept open. At 100 %
there is no layer at all.
"""

import logging
import select
import socket
import struct
import threading
import time

from ..i18n import _
from ..idle import (DISPLAY, message, read_string, read_uint, split_messages,
                    wayland_socket)

log = logging.getLogger(__name__)

COMPOSITOR = "wl_compositor"
LAYER_SHELL = "zwlr_layer_shell_v1"
VIEWPORTER = "wp_viewporter"
PIXELS = "wp_single_pixel_buffer_manager_v1"
NEEDED = (COMPOSITOR, LAYER_SHELL, VIEWPORTER, PIXELS)
OVERLAY = 3                       # the topmost layer, above full-screen windows
ALL_EDGES = 1 | 2 | 4 | 8
# The daemon may start before the desktop; a write waits this long for it.
STARTUP_WAIT = 15


def brightness(level, darkest):
    """The share of the picture's brightness left at a level of 1-100 %.
    Level 1 is `darkest` percent and not 1 %: that would be a black screen."""
    return (darkest + (100 - darkest) * (level - 1) / 99) / 100


class LayerError(OSError):
    """The compositor cannot, or will not, show the layer."""


class DimLayer:
    """The layer over one output, on a connection of its own."""

    def __init__(self, path, output, timeout=3.0):
        self.buffer = b""
        self.next_id = 2
        self.globals = []                # (name, interface, version)
        self.names = {}                  # wl_output id -> connector
        self.done = set()                # answered sync callbacks
        self.size = None                 # (width, height) asked for by the compositor
        self.closed = False
        self.error = ""
        self.surface = self.layer = self.viewport = None
        self.pixel = None
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
        try:
            self.sock.settimeout(timeout)
            self.sock.connect(path)
            self._open(output)
        except BaseException:
            self.close()
            raise

    # --- protocol ----------------------------------------------------------

    def _new_id(self):
        new = self.next_id
        self.next_id += 1
        return new

    def _send(self, obj, opcode, *args):
        self.sock.sendall(message(obj, opcode, *args))

    def _bind(self, name, interface, version):
        new = self._new_id()
        self._send(self.registry, 0, name, interface, version, new)
        return new

    def _roundtrip(self):
        callback = self._new_id()
        self._send(DISPLAY, 0, callback)
        while callback not in self.done:
            self._receive()
        self.done.discard(callback)

    def _receive(self):
        data = self.sock.recv(65536)
        if not data:
            raise ConnectionError("the compositor closed the connection")
        messages, self.buffer = split_messages(self.buffer + data)
        for obj, opcode, body in messages:
            self._handle(obj, opcode, body)
        if self.error:
            raise LayerError(self.error)

    def _handle(self, obj, opcode, body):
        if obj == DISPLAY:
            if opcode == 0:                                  # error
                self.error = read_string(body, 8)[0]
        elif obj == self.registry:
            if opcode == 0:                                  # global
                name, offset = read_uint(body, 0)
                interface, offset = read_string(body, offset)
                self.globals.append((name, interface, read_uint(body, offset)[0]))
        elif obj in self.names:
            if opcode == 4:                                  # name
                self.names[obj] = read_string(body, 0)[0]
        elif obj == self.layer:
            if opcode == 0:                                  # configure
                serial, width, height = struct.unpack_from("=III", body)
                self._send(self.layer, 6, serial)            # ack_configure
                resized = self.size not in (None, (width, height))
                self.size = (width, height)
                if resized and self.pixel is not None:
                    self._stretch()
                    self._send(self.surface, 6)              # commit
            elif opcode == 1:                                # closed
                self.closed = True
        elif obj in (self.surface, self.pixel):
            pass                                             # enter, leave, release
        elif opcode == 0:                                    # a callback is done
            self.done.add(obj)

    # --- the layer ---------------------------------------------------------

    def _open(self, output):
        self.registry = self._new_id()
        self._send(DISPLAY, 1, self.registry)
        self._roundtrip()
        bound = {}
        for name, interface, version in list(self.globals):
            if interface in NEEDED:
                bound[interface] = self._bind(name, interface, 1)
            elif interface == "wl_output":
                # The connector's name came with version 4.
                self.names[self._bind(name, interface, min(version, 4))] = ""
        missing = [interface for interface in NEEDED if interface not in bound]
        if missing:
            raise LayerError(_("this desktop cannot dim in software: it lacks {names}").format(
                names=", ".join(missing)))
        self._roundtrip()
        found = [i for i, name in self.names.items() if name == output]
        if not found and len(self.names) == 1 and not any(self.names.values()):
            found = list(self.names)
        if not found:
            raise LayerError(_("the desktop does not show {output}").format(output=output))
        self.pixels = bound[PIXELS]
        self.surface = self._new_id()
        self._send(bound[COMPOSITOR], 0, self.surface)
        # An empty input region: the mouse and touch go to what is below.
        region = self._new_id()
        self._send(bound[COMPOSITOR], 1, region)
        self._send(self.surface, 5, region)
        self._send(region, 0)
        self.viewport = self._new_id()
        self._send(bound[VIEWPORTER], 1, self.viewport, self.surface)
        self.layer = self._new_id()
        self._send(bound[LAYER_SHELL], 0, self.layer, self.surface, found[0], OVERLAY,
                   "luxtide-dim")
        self._send(self.layer, 1, ALL_EDGES)
        self._send(self.layer, 2, 0xFFFFFFFF)                # -1: over the panels too
        self._send(self.surface, 6)                          # commit: ask for a size
        self._roundtrip()
        if self.size is None or self.closed:
            raise LayerError(_("the desktop did not show the dimming layer"))

    def _stretch(self):
        self._send(self.viewport, 2, max(1, self.size[0]), max(1, self.size[1]))

    def set(self, factor):
        """Leave `factor` (0-1) of the picture's brightness."""
        old, self.pixel = self.pixel, self._new_id()
        self._send(self.pixels, 1, self.pixel, 0, 0, 0, int((1 - factor) * 0xFFFFFFFF))
        self._send(self.surface, 1, self.pixel, 0, 0)        # attach
        self._stretch()
        self._send(self.surface, 2, 0, 0, 0x7FFFFFFF, 0x7FFFFFFF)    # damage
        self._send(self.surface, 6)                          # commit
        if old is not None:
            self._send(old, 0)                               # destroy
        self._roundtrip()
        if self.closed:
            raise LayerError(_("the desktop did not show the dimming layer"))

    def alive(self):
        """Read what came meanwhile, without waiting. False once the layer
        is gone."""
        try:
            while select.select([self.sock], [], [], 0)[0]:
                self._receive()
            return not self.closed
        except (OSError, ValueError, struct.error):
            return False

    def close(self):
        self.sock.close()


class SoftwareActuator:
    kind = "software"
    readable = False

    def __init__(self, output, darkest, dry_run=False, environ=None, wait=STARTUP_WAIT):
        self.output = output
        self.darkest = darkest
        self.dry_run = dry_run
        self.environ = environ
        self.wait = wait
        self.error = ""
        self._layer = None
        self._shown = None                # (level, darkest) last written
        self._lock = threading.Lock()     # written from a thread, asked from the main loop
        self._closing = threading.Event()

    @property
    def note(self):
        return self.error

    def describe(self):
        return f"software dimming of {self.output}"

    def stale(self):
        """Has the level to be written again although it is the same?"""
        if self.dry_run or not self._lock.acquire(blocking=False):
            return False                  # being written right now
        try:
            if self._shown is None:
                return False              # a failed write is retried anyway
            level, darkest = self._shown
            if darkest != self.darkest:
                return True
            return level < 100 and (self._layer is None or not self._layer.alive())
        finally:
            self._lock.release()

    def _connect(self):
        deadline = time.monotonic() + self.wait
        while True:
            path = wayland_socket(self.environ)
            if path:
                return DimLayer(path, self.output)
            if time.monotonic() >= deadline or self._closing.wait(0.5):
                raise LayerError(_("no Wayland desktop is running"))

    def _drop(self):
        if self._layer is not None:
            self._layer.close()
            self._layer = None

    def write(self, level, repeats=None):
        darkest = self.darkest
        if self.dry_run:
            log.info("[dry run] %s: %d%%", self.output, level)
            return True
        with self._lock:
            if self._closing.is_set():
                return False
            try:
                if level >= 100 or (self._layer is not None and not self._layer.alive()):
                    self._drop()
                if level < 100:
                    if self._layer is None:
                        self._layer = self._connect()
                    self._layer.set(brightness(level, darkest))
            except (OSError, ValueError, struct.error) as error:
                self._drop()
                self._shown, self.error = None, str(error)
                return False
            self._shown, self.error = (level, darkest), ""
            return True

    def read(self):
        return None

    def close(self):
        self._closing.set()
        with self._lock:
            self._drop()
