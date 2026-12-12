"""When the user steps away from the computer and comes back.

Named timeouts report idle and active again, as events, without polling:

    mutter   GNOME: org.gnome.Mutter.IdleMonitor on the session bus
    wayland  KDE Plasma, sway, Hyprland, niri and other compositors with the
             ext-idle-notify-v1 protocol, spoken directly over the
             compositor's socket. The daemon loads no toolkit, and the few
             messages needed do not justify a Wayland library.

Asking the bus works only on GNOME: Plasma 6 answers
org.freedesktop.ScreenSaver.GetSessionIdleTime with "not supported on this
platform".

Only input counts as activity (version 2 of the protocol, where available):
a video that keeps the screen on does not keep the keyboard light on.
"""

import logging
import os
import re
import socket
import stat
import struct

log = logging.getLogger(__name__)

MUTTER = "org.gnome.Mutter.IdleMonitor"
MUTTER_PATH = "/org/gnome/Mutter/IdleMonitor/Core"

# --- the Wayland wire protocol -------------------------------------------------
#
# Every message is the object id, then the size in bytes (header included)
# in the upper 16 bits and the opcode in the lower 16, in host byte order;
# arguments follow in 32-bit words. A string is its length including the
# terminating NUL, then the bytes, padded to a multiple of 4.

DISPLAY = 1
HEADER = struct.Struct("=II")


def pack_string(text):
    data = text.encode() + b"\0"
    return struct.pack("=I", len(data)) + data + b"\0" * (-len(data) % 4)


def message(obj, opcode, *args):
    """Encode a request. Arguments are ints (uint, int, object, new_id) or
    strings."""
    body = b"".join(pack_string(a) if isinstance(a, str) else struct.pack("=I", a)
                    for a in args)
    return HEADER.pack(obj, (HEADER.size + len(body)) << 16 | opcode) + body


def split_messages(buffer):
    """([(object, opcode, body)], rest): the complete messages in `buffer`."""
    found = []
    offset = 0
    while len(buffer) - offset >= HEADER.size:
        obj, word = HEADER.unpack_from(buffer, offset)
        size, opcode = word >> 16, word & 0xFFFF
        if size < HEADER.size:
            raise ValueError(f"bad message size {size}")
        if len(buffer) - offset < size:
            break
        found.append((obj, opcode, bytes(buffer[offset + HEADER.size:offset + size])))
        offset += size
    return found, buffer[offset:]


def read_uint(body, offset):
    return struct.unpack_from("=I", body, offset)[0], offset + 4


def read_string(body, offset):
    length, offset = read_uint(body, offset)
    text = body[offset:offset + max(0, length - 1)].decode(errors="replace")
    return text, offset + length + (-length % 4)


def wayland_socket(environ=None, systemd_environment=None):
    """The compositor's socket, or None.

    The daemon may start before the desktop, so its own environment often
    lacks WAYLAND_DISPLAY; the desktop puts it into the systemd user
    manager's environment later. As a last resort, the one socket in the
    runtime directory.
    """
    environ = os.environ if environ is None else environ
    runtime = environ.get("XDG_RUNTIME_DIR")
    names = [environ.get("WAYLAND_DISPLAY")]
    for line in systemd_environment or ():
        if line.startswith("WAYLAND_DISPLAY="):
            names.append(line.split("=", 1)[1])
    for name in names:
        if not name:
            continue
        path = name if os.path.isabs(name) else os.path.join(runtime or "", name)
        if _is_socket(path):
            return path
    if not runtime:
        return None
    try:
        candidates = sorted(entry for entry in os.listdir(runtime)
                            if re.fullmatch(r"wayland-\d+", entry))
    except OSError:
        return None
    sockets = [os.path.join(runtime, entry) for entry in candidates
               if _is_socket(os.path.join(runtime, entry))]
    return sockets[0] if len(sockets) == 1 else None


def _is_socket(path):
    try:
        return stat.S_ISSOCK(os.stat(path).st_mode)
    except OSError:
        return False


class WaylandClient:
    """Just enough of a Wayland client for ext-idle-notify-v1.

    connect() binds a seat and the idle notifier; add() creates a
    notification and returns its id; events go to on_event(id, idle) and,
    when the compositor goes away, on_lost(). Feed it with dispatch() when
    the socket is readable (WaylandIdle does this from the main loop).
    """

    NOTIFIER = "ext_idle_notifier_v1"

    def __init__(self, path, on_event, on_lost=None):
        self.path = path
        self.on_event = on_event
        self.on_lost = on_lost
        self.sock = None
        self.buffer = b""
        self.next_id = 2
        self.globals = {}               # name -> (interface, version)
        self.seat = None
        self.notifier = None
        self.notifier_version = 0
        self.notifications = set()
        self._registry = None
        self._sync = None
        self._synced = False

    def _new_id(self):
        new = self.next_id
        self.next_id += 1
        return new

    def _send(self, data):
        self.sock.sendall(data)

    def connect(self, timeout=2.0):
        """Bind what is needed. False when the compositor lacks the protocol."""
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
        sock.settimeout(timeout)
        try:
            sock.connect(self.path)
        except OSError:
            sock.close()
            raise
        self.sock = sock
        self._registry = self._new_id()
        self._sync = self._new_id()
        self._send(message(DISPLAY, 1, self._registry) + message(DISPLAY, 0, self._sync))
        while not self._synced:
            data = sock.recv(4096)
            if not data:
                raise ConnectionError("the compositor closed the connection")
            self._feed(data)
        seats = [(name, version) for name, (interface, version) in self.globals.items()
                 if interface == "wl_seat"]
        notifiers = [(name, version) for name, (interface, version) in self.globals.items()
                     if interface == self.NOTIFIER]
        if not seats or not notifiers:
            self.close()
            return False
        name, _ = seats[0]
        self.seat = self._new_id()
        self._send(message(self._registry, 0, name, "wl_seat", 1, self.seat))
        name, version = notifiers[0]
        self.notifier_version = min(version, 2)
        self.notifier = self._new_id()
        self._send(message(self._registry, 0, name, self.NOTIFIER, self.notifier_version,
                           self.notifier))
        sock.setblocking(False)
        return True

    def add(self, timeout_ms):
        """A notification for `timeout_ms` without input. Returns its id."""
        new = self._new_id()
        # 2 = get_input_idle_notification (input only), 1 = get_idle_notification
        opcode = 2 if self.notifier_version >= 2 else 1
        self._send(message(self.notifier, opcode, new, max(0, int(timeout_ms)), self.seat))
        self.notifications.add(new)
        return new

    def remove(self, notification):
        if notification in self.notifications:
            self.notifications.discard(notification)
            try:
                self._send(message(notification, 0))       # destroy
            except OSError:
                pass

    def fileno(self):
        return self.sock.fileno() if self.sock else -1

    def dispatch(self):
        """Read what the compositor sent. False once the connection is gone."""
        try:
            data = self.sock.recv(65536)
        except BlockingIOError:
            return True
        except OSError as error:
            log.debug("wayland: %s", error)
            data = b""
        if not data:
            self._lost()
            return False
        try:
            self._feed(data)
        except (ValueError, struct.error) as error:
            log.warning("wayland: unreadable message from the compositor: %s", error)
            self._lost()
            return False
        return self.sock is not None

    def _feed(self, data):
        messages, self.buffer = split_messages(self.buffer + data)
        for obj, opcode, body in messages:
            self._handle(obj, opcode, body)

    def _handle(self, obj, opcode, body):
        if obj == DISPLAY:
            if opcode == 0:                                  # error
                target, offset = read_uint(body, 0)
                code, offset = read_uint(body, offset)
                text, _ = read_string(body, offset)
                log.warning("wayland error on object %d (%d): %s", target, code, text)
            return                                           # 1 = delete_id
        if obj == self._registry:
            if opcode == 0:                                  # global
                name, offset = read_uint(body, 0)
                interface, offset = read_string(body, offset)
                version, _ = read_uint(body, offset)
                self.globals[name] = (interface, version)
            elif opcode == 1:                                # global_remove
                name, _ = read_uint(body, 0)
                self.globals.pop(name, None)
            return
        if obj == self._sync:
            self._synced = True
            return
        if obj in self.notifications and opcode in (0, 1):  # idled, resumed
            self.on_event(obj, opcode == 0)

    def _lost(self):
        self.close()
        if self.on_lost:
            self.on_lost()

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None
        self.notifications.clear()


# --- the monitors ----------------------------------------------------------------


def _fd_watch(fd, callback):
    """Call callback() in the main loop whenever fd is readable or closed."""
    from gi.repository import GLib
    condition = GLib.IOCondition.IN | GLib.IOCondition.HUP | GLib.IOCondition.ERR
    try:
        import gi
        gi.require_version("GLibUnix", "2.0")
        from gi.repository import GLibUnix
        return GLibUnix.fd_add_full(GLib.PRIORITY_DEFAULT, fd, condition, callback)
    except (ImportError, ValueError, AttributeError):
        return GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT, fd, condition, callback)


class WaylandIdle:
    kind = "wayland"

    def __init__(self, path, on_change, on_lost):
        self.on_change = on_change
        self.on_lost = on_lost
        self.client = WaylandClient(path, self._event, self._gone)
        self.names = {}                  # notification id -> name
        self.ids = {}                    # name -> notification id
        self._watch = None

    def start(self):
        if not self.client.connect():
            log.info("the compositor offers no idle notifications (ext-idle-notify-v1)")
            return False
        self._watch = _fd_watch(self.client.fileno(), lambda *_: self.client.dispatch())
        return True

    def set(self, name, seconds):
        if name in self.ids:
            self.client.remove(self.ids.pop(name))
            self.names = {i: n for i, n in self.names.items() if n != name}
        if seconds is not None and self.client.sock is not None:
            notification = self.client.add(seconds * 1000)
            self.ids[name] = notification
            self.names[notification] = name

    def _event(self, notification, idle):
        name = self.names.get(notification)
        if name is not None:
            self.on_change(name, idle)

    def _gone(self):
        self._watch = None               # the callback returned False: removed
        self.ids.clear()
        self.names.clear()
        self.on_lost()

    def close(self):
        if self._watch is not None:
            from gi.repository import GLib
            GLib.source_remove(self._watch)
            self._watch = None
        self.client.close()


class MutterIdle:
    """GNOME. An idle watch fires each time the user has been away that long;
    a user-active watch fires once, at the next input."""

    kind = "mutter"

    def __init__(self, bus, on_change, on_lost):
        self.bus = bus
        self.on_change = on_change
        self.on_lost = on_lost
        self.watches = {}                # watch id -> (name, "idle" | "active")
        self.timeouts = {}               # name -> seconds
        self._unsubscribe = None

    def start(self):
        if not self.bus.has_owner(MUTTER):
            return False
        self._unsubscribe = self.bus.subscribe(MUTTER, MUTTER, "WatchFired", MUTTER_PATH,
                                               self._fired)
        return True

    def _call(self, method, signature=None, args=(), reply=None):
        return self.bus.call(MUTTER, MUTTER_PATH, MUTTER, method, signature, args, reply)

    def set(self, name, seconds):
        for watch, (owner, _) in list(self.watches.items()):
            if owner == name:
                self._remove(watch)
        self.timeouts.pop(name, None)
        if seconds is None:
            return
        self.timeouts[name] = seconds
        watch = self._call("AddIdleWatch", "(t)", (int(seconds * 1000),), "(u)")[0]
        self.watches[watch] = (name, "idle")

    def _remove(self, watch):
        self.watches.pop(watch, None)
        try:
            self._call("RemoveWatch", "(u)", (watch,))
        except Exception as error:
            log.debug("mutter: could not remove watch %d: %s", watch, error)

    def _fired(self, args):
        watch = args[0]
        entry = self.watches.get(watch)
        if entry is None:
            return
        name, kind = entry
        if kind == "idle":
            try:
                active = self._call("AddUserActiveWatch", reply="(u)")[0]
                self.watches[active] = (name, "active")
            except Exception as error:
                log.warning("mutter: no user-active watch: %s", error)
                return
            self.on_change(name, True)
        else:
            self.watches.pop(watch, None)    # one-shot
            self.on_change(name, False)

    def close(self):
        if self._unsubscribe:
            self._unsubscribe()
            self._unsubscribe = None
        if self.bus.has_owner(MUTTER):
            for watch in list(self.watches):
                self._remove(watch)
        self.watches.clear()


def available(session_bus, environ=None):
    """Which source this session offers: "mutter", "wayland" or ""."""
    if session_bus is not None and session_bus.has_owner(MUTTER):
        return "mutter"
    path = wayland_socket(environ)
    if path:
        client = WaylandClient(path, lambda *_: None)
        try:
            found = client.connect()
        except OSError:
            found = False
        client.close()
        if found:
            return "wayland"
    return ""


class IdleMonitor:
    """Named idle timeouts over whichever source the desktop offers.

    on_change(name, idle) reports each change. A monitor that cannot start
    yet (the desktop comes up after the daemon) is retried by start(),
    which the daemon calls again when the desktop appears; the timeouts set
    meanwhile are kept and applied then.
    """

    def __init__(self, session_bus, on_change, environ=None):
        self.bus = session_bus
        self.on_change = on_change
        self.environ = environ
        self.source = None
        self.timeouts = {}
        self.idle = {}                   # name -> bool, as last reported

    @property
    def kind(self):
        return self.source.kind if self.source else ""

    def refresh(self):
        """The desktop's bus names changed: drop a GNOME Shell that went away
        (its watches went with it) and connect again if needed."""
        if self.source is not None and self.source.kind == "mutter" \
                and not self.bus.has_owner(MUTTER):
            self.source.close()
            self._lost()
        return self.start()

    def start(self):
        """Connect if not connected yet. True when connected."""
        if self.source is not None:
            return True
        if not self.timeouts:
            return False
        source = None
        if self.bus is not None:
            candidate = MutterIdle(self.bus, self._change, self._lost)
            if candidate.start():
                source = candidate
        if source is None:
            path = wayland_socket(self.environ, self._systemd_environment())
            if path:
                candidate = WaylandIdle(path, self._change, self._lost)
                try:
                    if candidate.start():
                        source = candidate
                except OSError as error:
                    log.debug("wayland socket %s: %s", path, error)
        if source is None:
            return False
        self.source = source
        log.info("idle times from %s", "GNOME (Mutter)" if source.kind == "mutter"
                 else "the Wayland compositor")
        for name, seconds in self.timeouts.items():
            self._apply(name, seconds)
        return True

    def _systemd_environment(self):
        if self.bus is None:
            return ()
        try:
            return self.bus.get("org.freedesktop.systemd1", "/org/freedesktop/systemd1",
                                "org.freedesktop.systemd1.Manager", "Environment")
        except Exception:
            return ()

    def set(self, name, seconds):
        """Report `name` idle after `seconds` without input; None removes it."""
        if seconds is None:
            if self.timeouts.pop(name, None) is None:
                return
        elif self.timeouts.get(name) == seconds:
            return
        else:
            self.timeouts[name] = seconds
        if self.source is not None:
            self._apply(name, seconds)
        if self.idle.pop(name, False):
            self.on_change(name, False)      # a new timeout starts from active

    def _apply(self, name, seconds):
        try:
            self.source.set(name, seconds)
        except Exception as error:
            log.warning("could not set an idle timeout: %s", error)

    def _change(self, name, idle):
        if self.idle.get(name, False) == idle:
            return
        self.idle[name] = idle
        self.on_change(name, idle)

    def _lost(self):
        log.info("idle times: %s went away", self.kind or "source")
        self.source = None
        for name in [n for n, idle in self.idle.items() if idle]:
            self.idle[name] = False
            self.on_change(name, False)

    def close(self):
        if self.source is not None:
            self.source.close()
            self.source = None
