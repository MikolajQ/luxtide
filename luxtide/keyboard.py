"""The keyboard light: off by day, on at night, and optionally off while idle.

It comes on at the level last chosen with the keys. A change made with the
keys or the desktop's slider holds until the next sunrise or sunset, like
the screen's.

The desktop and the firmware change the light too, on their own: GNOME and
Plasma turn it off while they dim the screen and put back what they saved
when the user returns; Plasma also sets it when the power source changes
(when told to); laptops restore their own level after a suspend. Signals
rarely say who did it, so a change is judged by when it came:

    while the user is away       the desktop dimming: left alone
    just after the user returns  the desktop restoring: our level put back
    (also after a resume, a change of power source, the desktop starting)
    otherwise                    the user: held until the next change

On GNOME the settings daemon names its sources, so the user's own changes
are recognised whenever they come, and everything else is its automation.
Desktops go through UPower, so a write to the LED's file that UPower does not
report is the user's as well, whenever it comes: brightnessctl, or a helper
passing on a key that only the firmware sees.
A change that matches what we just wrote is our own echo.
"""

import dataclasses
import datetime as dt
import json
import logging
import time

from . import paths
from .backends.keyboard import GNOME_USER_SOURCES
from .i18n import _

log = logging.getLogger("luxtide")

PRESENCE = "presence"            # idle timeout names
IDLE_OFF = "idle-off"
PRESENCE_SECONDS = 5             # no input for this long: the user is away
MIN_IDLE_SECONDS = 5
SETTLE = 0.3                     # a change is judged once quiet for this long
RETURN_WINDOW = 1.5              # the desktop restores what it dimmed
RESUME_WINDOW = 6.0
POWER_WINDOW = 4.0
START_WINDOW = 30.0
DESKTOP_WINDOW = 10.0
OWN_ECHO = 2.0                   # our own write comes back within this
NO_CHANGE_FALLBACK = 12 * 3600

AUTO = -1                        # set_manual(): back to the schedule
ON = -2                          #               on, at the level remembered


class LightSchedule:
    """The light is wanted from sunset to sunrise, each moved by its offset
    in minutes. A polar day keeps it off, a polar night on.

    With `hours` = (on_at, off_at) in minutes after midnight it is wanted
    between those times of day instead; the same time twice: always.
    """

    def __init__(self, schedule, after_sunset=0, after_sunrise=0, hours=None):
        self.schedule = schedule
        self.after_sunset = after_sunset
        self.after_sunrise = after_sunrise
        self.hours = hours

    def _at(self, date, minutes):
        moment = dt.datetime.combine(date, dt.time(minutes // 60, minutes % 60),
                                     self.schedule.tz)
        return moment.timestamp()

    def _dark(self, date):
        """The stretch of `date` from when the light goes off to when it
        comes back on, or None."""
        if self.hours is not None:
            on_at, off_at = self.hours
            if on_at == off_at:
                return None
            end_date = date if on_at > off_at else date + dt.timedelta(days=1)
            return (self._at(date, off_at), self._at(end_date, on_at))
        sun = self.schedule.sun(date)
        if sun.polar == "day":
            return (self.schedule.midnight(date),
                    self.schedule.midnight(date + dt.timedelta(days=1)))
        if sun.polar or sun.rise is None or sun.set is None:
            return None
        start = sun.rise.timestamp() + self.after_sunrise * 60
        end = sun.set.timestamp() + self.after_sunset * 60
        return (start, end) if start < end else None

    def spans(self, timestamp, days=(-1, 0, 1, 2)):
        """Merged (start, end) stretches without the light around `timestamp`."""
        date = self.schedule.local_date(timestamp)
        found = sorted(span for span in (self._dark(date + dt.timedelta(days=d)) for d in days)
                       if span)
        merged = []
        for start, end in found:
            if merged and start <= merged[-1][1] + 1:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        return merged

    def lit(self, timestamp):
        return not any(start <= timestamp < end for start, end in self.spans(timestamp))

    def next_change(self, timestamp):
        for start, end in self.spans(timestamp, days=(-1, 0, 1, 2, 3)):
            for edge in (start, end):
                if edge > timestamp:
                    return edge
        return None


@dataclasses.dataclass
class Hold:
    level: int
    until: float | None


class Keyboard:
    """Drives one keyboard light (backends.keyboard.KeyboardLight).

    `idle` is an idle.IdleMonitor (or None) whose changes the daemon passes
    to on_idle(); `scheduler` has timeout(seconds, callback) and cancel();
    `publish()` is called when the status changes.
    """

    def __init__(self, light, idle, scheduler, publish, clock=time.time,
                 monotonic=time.monotonic):
        self.light = light
        self.idle = idle
        self.scheduler = scheduler
        self.publish = publish
        self.clock = clock
        self.monotonic = monotonic
        self.enabled = False
        self.lights = None
        self.idle_off = False            # in effect: from the settings or automatic
        self.idle_auto = True
        self.idle_seconds = 12
        self.firmware_off = 0            # the keyboard turns itself off after this
        self.maximum = 0
        self.method = ""
        self.level = None                # raw level as last seen
        self.target = None               # what we want now; None: hands off
        self.remembered = None           # the level for the night
        self.hold = None
        self.away = False                # no input for PRESENCE_SECONDS
        self.idle_now = False            # no input for idle_seconds
        self.touched = False             # the light changed while the user was away
        self.expect_until = 0.0          # changes before this are the desktop's
        self.settling_until = 0.0        # before this, writes to the LED's file are nobody's
        self._own = None                 # (level, deadline): our last write, echoing back
        self._evidence = set()
        self._judge_timer = None
        self.on_found = None             # called when a keyboard light turns up
        self._started = False
        self._load()

    # --- set-up --------------------------------------------------------------

    @property
    def present(self):
        return self.maximum > 0

    def start(self, cfg, schedule):
        """Find the light, start watching it and apply the settings."""
        self.probe()
        if self.remembered is None and self.level:
            self._remember(self.level)   # the level it has is the one chosen last
        self.light.watch(self.on_change)
        self.light.watch_power(self.on_power)
        self._expect(START_WINDOW)
        self.configure(cfg, schedule)
        self._started = True

    def probe(self):
        before = self.maximum
        self.maximum = self.light.probe()
        if self.maximum != before:
            if self.present:
                log.info("keyboard light found: levels 0-%d", self.maximum)
                self.level = self.light.read()
                self.method = self.light.method
                self.firmware_off = getattr(self.light, "firmware_off", 0)
                if self.firmware_off:
                    log.info("the keyboard turns its light off itself after %d s",
                             self.firmware_off)
                if self._started:        # back again: its driver is setting it up
                    self._expect(RESUME_WINDOW, settling=True)
                if not before and self.on_found is not None:
                    self.on_found()
            elif before:
                log.info("keyboard light gone")
                self.level = self.target = None
        return self.present

    def configure(self, cfg, schedule):
        was = self.enabled
        self.enabled = bool(cfg.keyboard_enabled and schedule is not None)
        hours = ((cfg.keyboard_on_at, cfg.keyboard_off_at)
                 if cfg.keyboard_schedule == "hours" else None)
        self.lights = (LightSchedule(schedule, cfg.keyboard_after_sunset,
                                     cfg.keyboard_after_sunrise, hours) if schedule else None)
        self.idle_auto = cfg.keyboard_idle_off is None
        self.idle_seconds = max(MIN_IDLE_SECONDS, cfg.keyboard_idle_seconds)
        self._resolve_idle(cfg.keyboard_idle_off)
        if self.enabled and not was and self._started and self.present and self.level:
            # Just turned on: the light shows what the user chose so far.
            self._remember(self.level)
        self._set_timeouts()
        if self.enabled != was and self.present:
            log.info("keyboard light %s", "follows the sun" if self.enabled else "left alone")
            if not self.enabled:
                self.target = None
        self.update()

    def _resolve_idle(self, setting):
        """Off when idle: as set, or by itself unless the keyboard does it."""
        self.idle_off = (not self.firmware_off) if setting is None else setting

    def _set_timeouts(self):
        active = self.enabled and self.present
        if self.idle is not None:
            self.idle.set(PRESENCE, PRESENCE_SECONDS if active else None)
            self.idle.set(IDLE_OFF, self.idle_seconds if active and self.idle_off else None)
            if active:
                self.idle.start()
        if not active:
            self.idle_now = self.away = False
        elif not self.idle_off:
            self.idle_now = False

    def desktop_changed(self):
        """GNOME or Plasma came or went: their power services may set the
        light as they start, and the way to write it may have changed."""
        if not self.present:
            return
        self.method = self.light.method
        if self.idle is not None and self.enabled:
            self.idle.refresh()
        self._expect(DESKTOP_WINDOW)

    def close(self):
        self.light.unwatch()
        if self.idle is not None:
            self.idle.close()

    # --- what we want --------------------------------------------------------

    def night_level(self):
        level = self.remembered or self.maximum
        return max(1, min(self.maximum, level)) if self.present else 0

    def scheduled(self, now):
        return self.night_level() if self.lights.lit(now) else 0

    def wanted(self, now):
        if not self.enabled or not self.present or self.lights is None:
            return None
        if self.idle_off and self.idle_now:
            return 0
        if self.hold is not None:
            if self.hold.until is not None and now >= self.hold.until:
                log.info("keyboard light: manual level ended, back to the sun")
                self.hold = None
                self._save_hold()
            else:
                return self.hold.level
        return self.scheduled(now)

    def update(self, publish=True):
        """Write the light when what we want has changed. Called on every
        tick of the daemon, so ends of holds and sunsets come within it."""
        target = self.wanted(self.clock())
        if target is not None and target != self.target:
            self.target = target
            if self.level != target:
                self._write(target, self._reason())
        elif target is None:
            self.target = None
        if target is not None and self.idle is not None and not self.idle.kind:
            self.idle.start()            # the desktop was not up yet
        if publish:
            self.publish()

    def _reason(self):
        if self.idle_off and self.idle_now:
            return "idle"
        if self.hold is not None:
            return "manual"
        return "night" if self.target else "day"

    def _write(self, level, why):
        expected = self.light.write(level)
        if expected is None:
            return False
        # Only the last write counts: an echo of an earlier one is stale, and
        # the same value set by the desktop after it would be taken for ours.
        self._own = (expected, self.monotonic() + OWN_ECHO)
        log.info("keyboard light %d of %d (%s)", expected, self.maximum, why)
        self.level = expected
        if self.away:
            self.touched = True
        return True

    # --- changes from outside ------------------------------------------------

    def on_change(self, change):
        if not self.present:
            return
        own = (self._own is not None and change.level == self._own[0]
               and self.monotonic() < self._own[1])
        if change.via != "gnome":
            if change.level is not None:
                self.level = change.level
        elif change.source not in GNOME_USER_SOURCES and change.source != "internal":
            return                       # "initial value" and the like
        if own:
            return
        if change.source == "internal":
            self._evidence.add("internal")
        elif change.via == "gnome":
            self._evidence.add("user")
        self._evidence.add(change.via)
        if self._judge_timer is not None:
            self.scheduler.cancel(self._judge_timer)
        self._judge_timer = self.scheduler.timeout(SETTLE, self._judge)

    def _judge(self):
        self._judge_timer = None
        evidence, self._evidence = self._evidence, set()
        level = self.level
        if self.target is None or level is None or level == self.target:
            return
        if self._is_user(evidence):
            self._take(level)
            return
        if self.away:
            self.touched = True
            log.debug("keyboard light %d while the user is away: the desktop's", level)
        else:
            log.info("keyboard light changed to %d by the desktop; back to %d",
                     level, self.target)
            self._write(self.target, "put back")
        self.publish()

    def _is_user(self, evidence):
        if "user" in evidence:
            return True                  # gsd-power named the keys or its slider
        if "sysfs" in evidence and "upower" not in evidence:
            return self.monotonic() >= self.settling_until
        if self.away or self.monotonic() < self.expect_until:
            return False
        if "internal" in evidence:
            return True                  # the firmware's own hotkey
        # GNOME's settings daemon reports every change by the user itself;
        # anything else there is its idle dimming.
        return self.method != "gnome"

    def _take(self, level):
        """The user set the light: remember the level, hold it if it is not
        what the schedule says anyway."""
        now = self.clock()
        if level > 0:
            self._remember(level)
        if level == self.scheduled(now):
            self.hold = None
            what = "following the sun"
        else:
            self.hold = Hold(level, self._until(now))
            what = time.strftime("until %H:%M", time.localtime(self.hold.until))
        self._save_hold()
        # While idle that is still 0: a light turned on then stays on, and
        # the first touch finds it as wanted.
        self.target = self.wanted(now)
        log.info("keyboard light set to %d of %d by the user, %s", level, self.maximum, what)
        self.publish()

    def _until(self, now):
        change = self.lights.next_change(now)
        return change if change is not None else now + NO_CHANGE_FALLBACK

    def set_manual(self, level):
        """From the command line: AUTO, ON or a raw level until the next change."""
        if not self.enabled or not self.present:
            raise RuntimeError(_("no keyboard light was found") if not self.present
                               else _("the keyboard light is turned off in the settings"))
        if level == AUTO:
            self.hold = None
            self._save_hold()
            log.info("keyboard light back to the sun")
        else:
            if level == ON:
                level = self.night_level()
            level = max(0, min(self.maximum, int(level)))
            self._take(level)
            self.target = None           # written by update() below
        self.update()

    # --- the user, the system, the desktop -----------------------------------

    def on_idle(self, name, idle):
        if name == PRESENCE:
            if idle:
                self.away, self.touched = True, False
            else:
                self.away = False
                if self.touched:
                    self._expect(RETURN_WINDOW)
                self.touched = False
        elif name == IDLE_OFF:
            self.idle_now = idle
            self.update()

    def on_resume(self):
        if self.present:
            self._expect(RESUME_WINDOW, checks=(2.0, RESUME_WINDOW), settling=True)

    def on_power(self, what):
        if what == "power":
            self._expect(POWER_WINDOW)
        elif what == "devices":
            self.probe()
            if self.idle_auto:
                self._resolve_idle(None)
            self._set_timeouts()
            self.update()

    def _expect(self, seconds, checks=None, settling=False):
        """Changes in the next `seconds` are the desktop's; afterwards make
        sure the light shows what we want. `settling`: the light itself is
        starting up, so even writes to its file are not the user's."""
        self.expect_until = max(self.expect_until, self.monotonic() + seconds)
        if settling:
            self.settling_until = max(self.settling_until, self.monotonic() + seconds)
        for delay in checks or (seconds,):
            self.scheduler.timeout(delay, self._check)

    def _check(self, again=True):
        if self.target is None or self.away or self._judge_timer is not None:
            return
        level = self.light.read()
        if level is not None and level != self.level and again:
            # Changed since the last signal: if its signal is on the way,
            # on_change() judges it; if none comes, it is put back then.
            self.scheduler.timeout(2 * SETTLE, lambda: self._check(again=False))
            return
        if level is not None:
            self.level = level
        if self.level is not None and self.level != self.target:
            log.info("keyboard light is %d, not %d; putting it back", self.level, self.target)
            self._write(self.target, "put back")

    # --- status --------------------------------------------------------------

    def status(self):
        now = self.clock()
        s = {"kbd_present": self.present, "kbd_enabled": self.enabled,
             "kbd_max": self.maximum, "kbd_level": -1 if self.level is None else self.level,
             "kbd_target": -1 if self.target is None else self.target,
             "kbd_night": self.night_level(), "kbd_method": self.method if self.present else "",
             "kbd_idle": self.idle.kind if self.idle is not None else "",
             "kbd_mode": "off", "kbd_until": 0, "kbd_next": 0, "kbd_lit": False,
             "kbd_idle_off": self.idle_off, "kbd_idle_auto": self.idle_auto,
             "kbd_firmware_off": self.firmware_off}
        if self.enabled and self.present and self.lights is not None:
            lit = self.lights.lit(now)
            change = self.lights.next_change(now)
            s.update(kbd_lit=lit, kbd_next=int(change or 0),
                     kbd_mode="night" if lit else "day")
            if self.hold is not None:
                s.update(kbd_mode="manual", kbd_until=int(self.hold.until or 0))
            if self.idle_off and self.idle_now:
                s["kbd_mode"] = "idle"
        return s

    # --- memory --------------------------------------------------------------

    def _load(self):
        try:
            data = json.loads((paths.state_dir() / "keyboard.json").read_text())
            level = data.get("level")
            self.remembered = int(level) if level else None
        except (OSError, ValueError, TypeError, AttributeError):
            self.remembered = None
        try:
            data = json.loads((paths.runtime_dir() / "keyboard.json").read_text())
            hold = data.get("hold")
            if hold:
                until = hold.get("until")
                self.hold = Hold(int(hold["level"]), None if until is None else float(until))
                if self.hold.until is not None and self.hold.until <= self.clock():
                    self.hold = None
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            self.hold = None

    def _remember(self, level):
        if level > 0 and level != self.remembered:
            self.remembered = level
            self._save_level()

    def _save_level(self):
        try:
            paths.atomic_write(paths.state_dir() / "keyboard.json",
                               json.dumps({"level": self.remembered}))
        except OSError as error:
            log.warning("could not save the keyboard level: %s", error)

    def _save_hold(self):
        data = {"hold": dataclasses.asdict(self.hold)} if self.hold else {}
        try:
            paths.atomic_write(paths.runtime_dir() / "keyboard.json", json.dumps(data))
        except OSError as error:
            log.warning("could not save the keyboard state: %s", error)
