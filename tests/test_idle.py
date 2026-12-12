"""Idle times: the Wayland wire protocol against a fake compositor, and Mutter."""

import os
import select
import socket
import struct
import tempfile
import threading
import time
import unittest

import helpers  # noqa: F401
from luxtide import idle


class Compositor(threading.Thread):
    """Accepts one client and plays the compositor's part of ext-idle-notify."""

    def __init__(self, path, notifier_version=2, with_notifier=True):
        super().__init__(daemon=True)
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(path)
        self.server.listen(1)
        self.notifier_version = notifier_version
        self.with_notifier = with_notifier
        self.requests = []
        self.bound = {}                  # interface -> (version, id)
        self.notifications = []          # (opcode, id, timeout, seat)
        self.conn = None
        self.ready = threading.Event()
        self.start()

    def send(self, obj, opcode, payload=b""):
        self.conn.sendall(struct.pack("=II", obj, (8 + len(payload)) << 16 | opcode) + payload)

    def run(self):
        try:
            self.conn, _ = self.server.accept()
            buffer = b""
            while True:
                data = self.conn.recv(4096)
                if not data:
                    return
                messages, buffer = idle.split_messages(buffer + data)
                for obj, opcode, body in messages:
                    self.handle(obj, opcode, body)
        except OSError:
            return                       # the client hung up, or the test closed us

    def close(self):
        for sock in (self.conn, self.server):
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                sock.close()
        self.join(2)

    def handle(self, obj, opcode, body):
        self.requests.append((obj, opcode))
        if obj == 1 and opcode == 1:                 # get_registry
            self.registry = struct.unpack("=I", body)[0]
            globals_ = [(1, "wl_seat", 7), (2, "wl_compositor", 6)]
            if self.with_notifier:
                globals_.append((3, "ext_idle_notifier_v1", self.notifier_version))
            for name, interface, version in globals_:
                self.send(self.registry, 0, struct.pack("=I", name)
                          + idle.pack_string(interface) + struct.pack("=I", version))
        elif obj == 1 and opcode == 0:               # sync
            callback = struct.unpack("=I", body)[0]
            self.send(callback, 0, struct.pack("=I", 0))
            self.send(1, 1, struct.pack("=I", callback))         # delete_id
        elif obj == getattr(self, "registry", None) and opcode == 0:    # bind
            name, offset = idle.read_uint(body, 0)
            interface, offset = idle.read_string(body, offset)
            version, offset = idle.read_uint(body, offset)
            new_id, _ = idle.read_uint(body, offset)
            self.bound[interface] = (version, new_id)
            if interface == "wl_seat":
                self.send(new_id, 0, struct.pack("=I", 3))       # capabilities
        elif obj == self.bound.get("ext_idle_notifier_v1", (0, None))[1]:
            new_id, timeout, seat = struct.unpack("=III", body)
            self.notifications.append((opcode, new_id, timeout, seat))
            self.ready.set()

    def idled(self, notification):
        self.send(notification, 0)

    def resumed(self, notification):
        self.send(notification, 1)


class Wire(unittest.TestCase):
    def test_message(self):
        data = idle.message(3, 0, 7, "wl_seat", 1, 9)
        obj, word = struct.unpack_from("=II", data)
        self.assertEqual((obj, word >> 16, word & 0xFFFF), (3, len(data), 0))
        self.assertEqual(len(data) % 4, 0)
        name, offset = idle.read_uint(data[8:], 0)
        text, offset = idle.read_string(data[8:], offset)
        self.assertEqual((name, text), (7, "wl_seat"))
        self.assertEqual(struct.unpack_from("=II", data[8:], offset), (1, 9))

    def test_partial_messages_wait(self):
        data = idle.message(5, 1) + idle.message(6, 0, 42)
        found, rest = idle.split_messages(data[:13])
        self.assertEqual(found, [(5, 1, b"")])
        self.assertEqual(rest, data[8:13])
        found, rest = idle.split_messages(rest + data[13:])
        self.assertEqual(found, [(6, 0, struct.pack("=I", 42))])
        self.assertEqual(rest, b"")

    def test_bad_size(self):
        with self.assertRaises(ValueError):
            idle.split_messages(struct.pack("=II", 1, 4 << 16))


class Client(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "wayland-0")

    def pump(self, client, until, timeout=2.0):
        end = time.monotonic() + timeout
        while not until() and time.monotonic() < end:
            select.select([client.fileno()], [], [], 0.05)
            client.dispatch()

    def test_notifications(self):
        compositor = Compositor(self.path)
        self.addCleanup(compositor.close)
        events = []
        client = idle.WaylandClient(self.path, lambda n, is_idle: events.append((n, is_idle)))
        self.assertTrue(client.connect())
        self.assertEqual(client.notifier_version, 2)
        first = client.add(5000)
        second = client.add(30000)
        self.assertTrue(compositor.ready.wait(2))
        self.pump(client, lambda: len(compositor.notifications) == 2)
        time.sleep(0.1)
        opcode, new_id, timeout, seat = compositor.notifications[0]
        self.assertEqual((opcode, new_id, timeout), (2, first, 5000))   # input only
        self.assertEqual(seat, compositor.bound["wl_seat"][1])
        self.assertEqual(compositor.bound["wl_seat"][0], 1)
        compositor.idled(second)
        compositor.idled(first)
        compositor.resumed(first)
        self.pump(client, lambda: len(events) == 3)
        self.assertEqual(events, [(second, True), (first, True), (first, False)])
        client.remove(first)
        lost = []
        client.on_lost = lambda: lost.append(1)
        compositor.conn.shutdown(socket.SHUT_RDWR)
        self.pump(client, lambda: lost)
        self.assertEqual(lost, [1])
        self.assertIsNone(client.sock)

    def test_version_one_counts_any_activity(self):
        compositor = Compositor(self.path, notifier_version=1)
        self.addCleanup(compositor.close)
        client = idle.WaylandClient(self.path, lambda *a: None)
        self.assertTrue(client.connect())
        self.addCleanup(client.close)
        client.add(1000)
        self.assertTrue(compositor.ready.wait(2))
        self.assertEqual(compositor.notifications[0][0], 1)

    def test_compositor_without_the_protocol(self):
        self.addCleanup(Compositor(self.path, with_notifier=False).close)
        client = idle.WaylandClient(self.path, lambda *a: None)
        self.assertFalse(client.connect())
        self.assertIsNone(client.sock)

    def test_monitor_over_wayland(self):
        compositor = Compositor(self.path)
        self.addCleanup(compositor.close)
        changes = []
        monitor = idle.IdleMonitor(None, lambda n, i: changes.append((n, i)),
                                   environ={"XDG_RUNTIME_DIR": self.tmp.name})
        monitor.set("presence", 5)
        self.assertTrue(monitor.start())
        self.addCleanup(monitor.close)
        self.assertEqual(monitor.kind, "wayland")
        self.assertTrue(compositor.ready.wait(2))
        notification = compositor.notifications[0][1]
        compositor.idled(notification)
        client = monitor.source.client
        self.pump(client, lambda: changes)
        self.assertEqual(changes, [("presence", True)])
        monitor.set("presence", 10)            # a new timeout starts from active
        self.assertEqual(changes, [("presence", True), ("presence", False)])


class Discovery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def sock(self, name):
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(os.path.join(self.tmp.name, name))
        self.addCleanup(server.close)

    def test_environment_first_then_systemd_then_the_only_socket(self):
        self.sock("wayland-0")
        self.sock("wayland-1")
        open(os.path.join(self.tmp.name, "wayland-1.lock"), "w").close()
        env = {"XDG_RUNTIME_DIR": self.tmp.name}
        self.assertIsNone(idle.wayland_socket(env))          # two: no guessing
        self.assertEqual(idle.wayland_socket(dict(env, WAYLAND_DISPLAY="wayland-0")),
                         os.path.join(self.tmp.name, "wayland-0"))
        self.assertEqual(idle.wayland_socket(env, ["PATH=/bin", "WAYLAND_DISPLAY=wayland-1"]),
                         os.path.join(self.tmp.name, "wayland-1"))
        os.unlink(os.path.join(self.tmp.name, "wayland-0"))
        self.assertEqual(idle.wayland_socket(env), os.path.join(self.tmp.name, "wayland-1"))
        self.assertIsNone(idle.wayland_socket({}))


class FakeBus:
    def __init__(self):
        self.owners = {idle.MUTTER}
        self.calls = []
        self.handler = None
        self.next = 10

    def has_owner(self, name):
        return name in self.owners

    def subscribe(self, sender, interface, member, path, handler):
        self.handler = handler
        return lambda: setattr(self, "handler", None)

    def call(self, name, path, interface, method, signature=None, args=(), reply=None):
        self.calls.append((method, args))
        if method in ("AddIdleWatch", "AddUserActiveWatch"):
            self.next += 1
            return (self.next,)
        return ()

    def get(self, *args):
        raise RuntimeError("no systemd here")


class Mutter(unittest.TestCase):
    def test_idle_then_active(self):
        bus = FakeBus()
        changes = []
        monitor = idle.IdleMonitor(bus, lambda n, i: changes.append((n, i)), environ={})
        monitor.set("presence", 5)
        monitor.set("idle-off", 30)
        self.assertTrue(monitor.start())
        self.assertEqual(monitor.kind, "mutter")
        self.assertEqual(bus.calls, [("AddIdleWatch", (5000,)), ("AddIdleWatch", (30000,))])
        bus.handler((12,))                                  # idle-off's watch
        self.assertEqual(changes, [("idle-off", True)])
        self.assertEqual(bus.calls[-1], ("AddUserActiveWatch", ()))
        bus.handler((13,))                                  # the user is back
        self.assertEqual(changes, [("idle-off", True), ("idle-off", False)])
        bus.handler((13,))                                  # one-shot: not again
        self.assertEqual(len(changes), 2)
        monitor.set("idle-off", None)
        self.assertEqual(bus.calls[-1], ("RemoveWatch", (12,)))

    def test_shell_restart(self):
        bus = FakeBus()
        changes = []
        monitor = idle.IdleMonitor(bus, lambda n, i: changes.append((n, i)), environ={})
        monitor.set("presence", 5)
        monitor.start()
        bus.handler((11,))
        bus.owners.clear()
        monitor.refresh()
        self.assertEqual(changes, [("presence", True), ("presence", False)])
        self.assertEqual(monitor.kind, "")
        bus.owners.add(idle.MUTTER)
        monitor.refresh()
        self.assertEqual(monitor.kind, "mutter")
        self.assertEqual(bus.calls[-1], ("AddIdleWatch", (5000,)))

    def test_nothing_to_watch_nothing_started(self):
        monitor = idle.IdleMonitor(FakeBus(), lambda *a: None, environ={})
        self.assertFalse(monitor.start())


if __name__ == "__main__":
    unittest.main()
