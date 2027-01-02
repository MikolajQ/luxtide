# Luxtide

**English** · [Polski](README.pl.md)

Screen brightness that follows the sun, for Linux. Luxtide dims your
displays through dusk and brightens them through dawn: external monitors
over DDC/CI, laptop panels through their backlight, both at once if you have
both. It takes some light off on cloudy days, and it steps aside
whenever you set the brightness yourself.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/overview-dark.png">
  <img alt="The settings window: today's brightness curve with the sun's ramps and hourly cloud cover, and the day, twilight and night levels" src="docs/screenshots/overview-light.png" width="780">
</picture>

## At a glance

| | |
|---|---|
| **Follows the sun** | Ramps around sunrise and sunset, or brightness as a function of the sun's elevation, which adapts to the season by itself and works inside the polar circles. Sun positions are computed locally. |
| **Looks even** | Ramps are shaped for the eye, not for the hardware: a geometric curve by default, so dusk does not sit bright for an hour and then collapse. |
| **Weather** | Up to 70 % less light under full overcast (adjustable, can be turned off), from an [Open-Meteo](https://open-meteo.com) forecast. Fades out towards night. |
| **Monitors and laptops** | External monitors over DDC/CI with `ddcutil`; laptop panels through GNOME, KDE Plasma or logind, so the desktop's slider and keys keep working. No root. |
| **Keyboard light** | Off by day, on at night (or at hours you set) at the level you last chose, optionally off while you are not typing. Works alongside GNOME's and Plasma's own handling of the light. |
| **You stay in charge** | A level you set holds until the next phase. Pause for any time or until a time of day. On GNOME and Plasma the brightness keys move in Luxtide's own, finer steps. |
| **Three ways to use it** | A tray icon or a Plasma panel widget, a GTK 4 settings window with a curve you can drag, and the `luxtide` / `dim` commands, all over one D-Bus API. |
| **Location in one click** | The desktop's location service, a town search or a map. Without any, the reference city of your time zone. |
| **Starts with the session** | An XDG login entry for every desktop, with or without systemd. |
| **Built for flaky monitors** | Repeated writes, re-assertion after wake-up, back-off when a monitor stops answering. See [Why so many writes?](#why-so-many-writes) |

## Screenshots

<table>
<tr>
<td width="50%" valign="top">

**Find my location**: the desktop's location service, a search or a click on
the map (OpenStreetMap).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/location-dark.png">
  <img alt="The location window with a search box and a map" src="docs/screenshots/location-light.png">
</picture>

</td>
<td width="50%" valign="top">

**What it decided and why**, from the command line:

```text
$ luxtide status
Brightness 15 %  (automatic, night)
  next      16 % at 06:06
  sun       rise 07:02, set 15:49
  location  50.0614, 19.9366 (place search: Kraków)
  weather   cloud cover 100 %, +0 % (updated 18:06)
  display   DEL DELL P2422H (DP-1): 15 %
            [ddcutil on /dev/i2c-7]
  display   Built-in display (amdgpu_bl1): 15 %
            [amdgpu_bl1 via logind]
```

</td>
</tr>
</table>

<details>
<summary>All settings</summary>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/settings-dark.png">
  <img alt="Every section of the settings window expanded: levels, transition, weather, location, displays, DDC/CI monitors, laptop backlight, general" src="docs/screenshots/settings-light.png" width="780">
</picture>

</details>

## Quick start

```sh
yay -S luxtide-git        # Arch Linux and derivatives, from the AUR
yay -S ddcutil            # for external monitors; then restart once
luxtide autostart         # start now; later logins start it by themselves
luxtide-settings          # set your location and levels
```

Elsewhere: install the [requirements](#requirements), then
`make install-user` from a checkout. `luxtide status` shows what it decided,
`luxtide displays` what it found.

## Requirements

- Linux with a D-Bus session; systemd is optional
- Python 3.11+, PyGObject and pycairo; GTK 4 for the settings window
- `ddcutil` for external monitors. Its package usually brings the rest: a
  udev rule that gives the logged-in user access to the graphics card's
  `/dev/i2c-*` (it applies from the next start of the computer) and the
  `i2c-dev` module. Where the rule is missing, join the `i2c` group instead.
  Displays are found without `ddcutil`, so when something is missing
  `luxtide status` and the settings window say what
- Laptop panels need nothing extra: writes go through the desktop
  (GNOME 49+, Plasma 6) or through logind, so no root is needed
- A tray host for the icon: KDE Plasma, XFCE, Cinnamon, waybar and others
  have one built in. GNOME needs the *AppIndicator and KStatusNotifierItem
  Support* extension.
- Optional: GeoClue for *Use this computer's location*, libshumate for the
  map in the location window

## Install

On Arch Linux and its derivatives, from the AUR, with any AUR helper:

```sh
yay -S luxtide-git         # later updates: yay -Syu --devel
luxtide autostart          # start it now; later logins start it by themselves
```

From a checkout, linked so that edits take effect immediately:

```sh
make install-user
luxtide autostart          # start it now; later logins start it by themselves
```

For packaging, `make install PREFIX=/usr DESTDIR=…` copies everything into
place: the systemd user unit, the settings window's desktop entry and a login
entry in `/etc/xdg/autostart`.

### Coming from ddc-sun-dimmer

Luxtide was called ddc-sun-dimmer until version 2.0. On the first start it
copies the old settings and state from `~/.config/ddc-sun-dimmer` and its
siblings, leaving the originals in place. `make install-user` removes the
old commands, unit and login entry (a login entry that was turned off stays
off), and the packages conflict with the old one, so installing removes it.

### Starting at login

The login entry is an ordinary XDG autostart entry, read by GNOME, Plasma,
XFCE, Cinnamon, MATE and LXQt with or without systemd. It is on by default.
Turn it off or on with **Start at login** in the tray menu or the settings
window, in the desktop's own startup settings, or with
`luxtide autostart --off` / `--on`. Turning it off per user writes an
entry with `Hidden=true` to `~/.config/autostart`.

The entry runs `luxtide autostart`. Under a systemd user manager that
starts the `luxtide` user unit (journal logging, restart on failure);
without systemd it runs the daemon in place and logs to
`~/.local/state/luxtide/daemon.log`. A second copy notices the first
and exits before touching any display.

Under systemd the entry also enables the unit, and from the next login on it
starts with the session's early services (`graphical-session-pre.target`),
before the desktop shell rather than after it. A laptop's desktop restores
the brightness of the previous session as it comes up; starting first, the
daemon corrects it the moment the desktop's brightness interface appears,
instead of seconds later. For the first 30 seconds it also watches the panels
closely, to catch them lighting up. The desktop waits for the daemon only on a
laptop, until it is on the bus, a few tenths of a second; elsewhere the
daemon reports ready as soon as it starts, and the desktop does not wait.

sway, Hyprland and niri do not read login entries: run
`luxtide autostart` from their configuration, or
`systemctl --user enable luxtide` where the session starts
`graphical-session-pre.target`.

Run `luxtide status` to see what it decided and why, and
`luxtide displays` to see what it found.

## Using it

| | |
|---|---|
| `dim 40` | 40 % until the next phase |
| `dim +10`, `dim -10` | brighter or dimmer by 10 points |
| `dim up`, `dim down` | one step, like the brightness keys; bind keys to it on a desktop with external monitors |
| `dim pause 45m`, `dim pause 21:30`, `dim pause phase` | freeze the schedule; with no argument, until resumed |
| `dim resume` | back to the schedule |
| `dim -c 60` | DDC contrast, a one-off write (the schedule never touches contrast) |
| `luxtide profile 2026-12-21` | the curve for a day |
| `luxtide weather` | the forecast in use |
| `luxtide keyboard on`, `off`, `2` | the keyboard light until it is next due to change; `auto` returns it to the schedule |
| `luxtide-settings` | settings window |

Tray menu: preset levels, *Pause* with configurable durations plus
*Custom…* for any length or a time of day, and *Back to schedule*.
*Brighter*, *Dimmer* and scrolling over the icon move one step: 20 % of the
current level by default (`[levels] step`), at least one point, so that the
steps look even and stay fine near the bottom. A middle click toggles a
pause.

*Show the percentage* (`[tray] show_level`) puts the level on the panel.
GNOME's AppIndicator extension and Ayatana indicators show it next to the
icon. Plasma, XFCE, Cinnamon, LXQt, waybar and other hosts show only icons,
and square ones, so there the icon and the number share the square: the
symbol small in the top left corner, the number in the bottom right, in the
colour of Plasma's panel text or, elsewhere, white with a dark outline. The
symbols are GNOME's (Adwaita), drawn with librsvg; without it the number
stands alone. With the percentage off, Plasma and LXQt get the symbol drawn
the same way, since their icon themes may lack it.

**On Plasma, a panel widget** shows them the GNOME way, side by side: right
click the panel, *Add Widgets…*, *Luxtide*. A click opens the controls
(level slider, pause, settings), scrolling steps, a middle click toggles a
pause, as on the tray icon; *Hide this icon* in the tray menu then leaves the
widget alone. It is plain QML: the daemon pushes changes, so it polls
nothing and runs no timer.

The settings window applies every change as you make it. Drag the chart's
handles to set the levels and the ramp length, and use *Try* to show a level
on the screens for a few seconds.

## Configuration

`~/.config/luxtide/config.ini`. Every key is documented in
[`config/config.example`](config/config.example). The daemon reloads the
file as soon as it changes. Per-monitor sections, named by the model from
the EDID (see `luxtide displays`), can shift a monitor's level and
override any DDC setting:

```ini
[display:SAM-SMBX2231]
offset = -5
repeats = 3
wake_burst = yes
```

### Monitors without DDC/CI

Some monitors ignore DDC/CI, older ones in particular: `luxtide status` then
keeps showing the display as failed. On Wayland desktops with layer-shell
(labwc, sway, Hyprland, niri, Plasma; not GNOME) Luxtide can darken the
picture instead, with a see-through black layer over the screen:

```ini
[software]
darkest = 40

[display:GSM-L1753S]
method = software
```

The backlight stays as it is, so black gets no darker, and the layer shows in
screenshots. Level 1 leaves `darkest` percent of the picture's brightness and
not 1 %, which would be a black screen. The colours are left alone, so
gammastep or wlsunset can set their temperature at the same time; only leave
the brightness to Luxtide.

## Location

The sun needs little precision: a kilometre east or west moves sunrise by
about four seconds, so the reference city of the time zone, used until
something better is set, keeps the timing within half an hour. The weather
needs more. Cloud cover is forecast on a grid of a few kilometres, and the
reference city can be hundreds of kilometres away, under a different sky, so
the weather correction stays off until a real location is set.

**Find my location…** in the settings window (also offered in a banner and
in the tray menu while no location is set) has three ways to set it:

- **Use this computer's location** asks GeoClue, the desktop's location
  service. With Wi-Fi it is usually right within tens of metres; on a cable
  it only gets an estimate from the internet address, often a city or more
  away, and says so. GNOME asks once for permission and needs *Settings →
  Privacy → Location Services* turned on.
- **Search** for a town or village (Open-Meteo's geocoding, from the same
  provider as the forecast). It gives the centre of the place, which is
  close enough for the weather.
- **The map** (OpenStreetMap, through libshumate) shows the result; a click
  moves the dot to the exact spot.

**Keep it up to date** is for laptops: the daemon asks GeoClue at start-up,
after a resume and when the network changes, takes only fixes within 3 km,
and saves only moves of 1 km or more. Without a GUI:

```sh
luxtide locate                          # this computer's location, printed
luxtide locate --save                   # ... and saved
luxtide locate --search Kraków          # towns of that name
luxtide locate --search Kraków --pick 1 --save
luxtide locate --follow on              # keep it up to date
```

**Privacy:** each way sends something only when used. The location service
looks up the Wi-Fi networks in range in BeaconDB; the search sends the typed
name to Open-Meteo; the map loads tiles from openstreetmap.org. Following the
location repeats the location service lookup at every network change.

## Weather

With `[weather] enabled = yes` (the default), the scheduled level is
multiplied by

    1 − strength × cloud cover × daylight

where `daylight` is 0 at the night level and 1 at the day level, measured
along the curve. The correction therefore fades out through dusk, and clouds
never take the brightness below the night level. The forecast is hourly
total cloud cover, interpolated between the hours.

The forecast is fetched every hour by default. Around central Europe
Open-Meteo serves DWD's ICON-D2, which is recomputed every three hours, so
an hourly fetch picks up each new run soon after it appears. A fixed
four-hour interval would drift against that cycle and sometimes skip a run.
At night, when cloud makes no difference, nothing is fetched. A forecast is
cached on disk and used for up to `max_age_hours` while offline.

**Privacy:** Open-Meteo receives your coordinates rounded to 0.01° (about
1 km) and nothing else.

## Laptops

The daemon drives the built-in panel through the desktop's own interface
whenever there is one, so the desktop's slider, OSD and idle dimming stay
consistent:

| Desktop | Method |
|---|---|
| GNOME 49 and later | the shell's automatic brightness target, `org.gnome.Shell.Brightness` |
| KDE Plasma 6 | `org.kde.ScreenBrightness` |
| everything else (sway, Hyprland, niri, XFCE, …) | logind `Session.SetBrightness` |

On GNOME the shell owns the brightness: its keys and slider move a scale it
remembers across sessions, and once an automatic target is set (the
interface its light-sensor support uses) the panel shows the target shifted
by that scale. Luxtide sends the target that cancels the shift, so the
panel shows the scheduled level and the keys still work. Writing the
backlight past the shell would leave the keys starting from a stale level.
The shell's on-screen indicator then shows its scale, not the brightness.
If the scale is above the middle, the panel cannot go further below the
target than the scale allows; `luxtide status` and the settings window say
so, and each press of brightness down lowers that limit by 5 %. GNOME's own automatic brightness would set the same
target from the light sensor, so on laptops with one Luxtide turns it off and
the settings window says so.

At login the shell sets the panel to its saved scale before any target can
reach it, which at night could mean a second of 55 % instead of 15 %. The
daemon starts before the shell, and while no shell of the user runs it
writes the level it is about to set into the shell's saved state
(`~/.local/share/gnome-shell/brightnesses`, the internal panel's entry only),
so the panel comes up where it will stay.

GNOME and Plasma report the brightness keys as they are pressed. For a single
press Luxtide replaces the desktop's 5 % with its own step from the level on
screen and holds the result until the next phase; the desktop's step shows
for a moment first (on GNOME about 0.15 s, until the shell has finished its
own write). A held key, or several quick presses, keeps the desktop's steps. The tray and the settings window then show the held level as
manual, with *Back to schedule*. Elsewhere the kernel reports every write to
the backlight, whoever makes it, so a change with the keys is taken at once,
with the desktop's step, and while the screen is on nothing is read in
between. While it is off, the daemon still looks every few seconds, to
notice it lighting up; so it does where the kernel cannot report. A change made while the session is
idle is the desktop's own idle dimming, and the daemon leaves it alone. On a
laptop with an external monitor, both are controlled at once, each with its
own offset.

> Laptop support is tested against simulated sysfs trees and D-Bus services,
> modelled on reports from real machines, not yet on a range of them. Reports
> are welcome: `tools/collect-diagnostics.sh` gathers what is needed.

For a closer look at the brightness keys, the daemon can trace them: every
key, write and decision, and the panel's raw value, go to
`~/luxtide-trace-HOST.txt`. The trace reads the panel 5 times a second,
which costs battery, so it is off unless asked for:

```sh
systemctl --user set-environment LUXTIDE_TRACE=1    # or: luxtide daemon --trace
systemctl --user restart luxtide
```

It ends with the session, or with `systemctl --user unset-environment
LUXTIDE_TRACE` and another restart.

## Keyboard light

Luxtide can turn a laptop's keyboard light off at sunrise and back on at
sunset, either moved by up to three hours, or at set hours of your choosing
(say 16:00 to 9:00 for a dark room). When it is on, it is at the level last
set with the keyboard's keys; turning the feature on takes the level the
light has at that moment. A key press holds until the light is next due to
change; while the light is on it also sets the level for the nights after.

*Off when idle* also turns the light off after 12 s (adjustable) without
typing or touching the mouse, until the next touch. Set to *Automatically*,
it is on unless the keyboard already does this itself: Dell laptops say so
in `/sys/class/leds/*::kbd_backlight/stop_timeout`, and then Luxtide leaves
it to them. Other firmware timeouts, such as one set in a BIOS menu, are
invisible to the system; there, choose *No*.

It stays off until you turn it on. When the daemon finds a keyboard light it
asks once, with *Don't ask again*. Later: the settings window, *Keyboard
light*, or `[keyboard]` in the configuration.

Any light UPower offers (`org.freedesktop.UPower.KbdBacklight`, from a
`*::kbd_backlight` LED) works, which covers most laptops. Two kinds do not:
RGB keyboards driven by vendor tools, and lights only the firmware controls
(an Fn key that the embedded controller handles without telling the system).
For those the settings window says that no keyboard light was found.

Idle times come from Mutter on GNOME and from the Wayland protocol
`ext-idle-notify-v1` elsewhere: Plasma 6, sway, Hyprland, niri and others.
Version 2 of that protocol counts input only, so a playing video does not
keep the light on. On X11 and on compositors without the protocol, *Off when
idle* is not available; the rest works.

Desktops change the light themselves:

| Desktop | What it does | What to change |
|---|---|---|
| GNOME | gsd-power dims the light with the screen when idle and restores it later. Its keys and the slider in the quick settings go through it too. | Nothing. Luxtide writes through gsd-power (`org.gnome.SettingsDaemon.Power.Keyboard`). Written past it, through UPower, the light would come back on at gsd-power's next restore. |
| Plasma | PowerDevil turns the light off when it dims the screen and restores it later. With *Keyboard brightness* set in a power profile, it also sets the light whenever the power source changes and at login. | Turn *Keyboard brightness* off in each profile (System Settings, *Power Management*). Luxtide puts its level back a moment later, but the light flickers. The settings window warns about this and opens that page. |
| others | Some firmware turns the light off after a timeout. | Nothing. Luxtide sees Dell's timeout and does not add its own; for another firmware's, set *Off when idle* to *No*. |

With *Off when idle*, the settings window also says when the desktop dims
sooner than Luxtide would.

Whose change was it? On GNOME, gsd-power reports where each change came from,
so the keys and the slider are recognised exactly. Elsewhere Luxtide judges
by timing:

- A change while you are using the computer (input within the last 5 s) is
  yours, and holds.
- A change while you are away is the desktop's, and stays until you return.
- A change in the first seconds after login, wake-up, a power source change,
  or your return when the light changed while you were away, is the
  desktop's too. Luxtide puts its own level back.
- The firmware's own key, which the kernel reports as `brightness_hw_changed`,
  is always yours.
- So is a write to the LED's `brightness` file in sysfs past UPower, even while
  you are away: desktops do not do that, but `brightnessctl` does, and so does a
  helper that passes on a key only the firmware sees. Only in the first seconds
  after wake-up, or after the light itself appears, is it put back.

## Why so many writes?

DDC/CI writes are not acknowledged. With `--noverify` the exit code of
`ddcutil` only means "the bytes went onto the bus". The monitor this project
was written for, a Samsung SyncMaster BX2231 on DVI-D, shows every way this
can go wrong:

- **Reads do not work.** `getvcp 10` returns `current = 255, max = 100`, and
  `capabilities` fails even at `--sleep-multiplier 8`. The monitor's state
  cannot be queried, so it is tracked on our side.
- **Transactions get lost.** 40 % of writes failed with the default delays
  and 10 % with `--sleep-multiplier 2` (10 attempts each).
- **Writes vanish silently.** The same value sent twice in a row may work
  once and not the other time, with exit code 0 both times. The `repeats`
  setting is the only defence.
- **The firmware restores its own brightness** some seconds after waking up,
  overwriting the level written at wake-up. `wake_burst` re-asserts the level
  0, 3, 6, 10, 15, 22, 30, 45 and 60 s after the panel lights up, which
  covers the whole window. It does so even when the target equals
  `restore_level`: after a cold boot the monitor came up at the previous
  night's 1 %, not at its restore level, and swallowed the one write sent
  while it was still settling on the new signal.
- **A blanked panel does not answer.** The panel's power state is read from
  sysfs (`/sys/class/drm/*/dpms`) before any write, and the I2C bus comes
  from the connector's `ddc` link, so `ddcutil detect` is never needed.

Monitors without these quirks need none of it: the defaults are one write,
no bursts and no refreshes.

## D-Bus API

Bus name `io.github.MikolajQ.Luxtide`, object `/io/github/MikolajQ/Luxtide`.

| Method | |
|---|---|
| `GetStatus() → a{sv}` | level, mode, phase, next change, sun times, cloud cover, displays |
| `SetLevel(i level, x until)` | `until`: unix time, `0` = until resumed, `-1` = next phase |
| `Adjust(i delta)` | brighter or dimmer by `delta` points |
| `Step(i direction)` | one step brighter (`1`) or dimmer (`-1`) |
| `Pause(x until)` | same `until` convention; pausing again moves the end |
| `Resume()` | |
| `Preview(i level)`, `EndPreview()` | a level for ~20 s, renewed by calling again |
| `Reload()`, `RefreshWeather()` | |
| `SetKeyboard(i level)` | the keyboard light until it is next due to change: a level, `-2` = on at the remembered level, `-1` = back to the schedule |
| `OpenSettings(s page)` | the settings window; `page`: `""`, `"pause"`, `"locate"` or `"keyboard"` |
| `GetForecast() → (d fetched_at, a(xd) points)` | |

The `Changed(a{sv})` signal carries the same status as `GetStatus`.

## Development

```sh
make test                                   # unit tests, no hardware needed
make test-shell                             # the daemon against a stand-in GNOME Shell
make test-keyboard                          # the keyboard light against stand-in GNOME and Plasma
luxtide daemon --dry-run --no-tray   # log writes instead of doing them
packaging/arch/build-local.sh [--dirty]     # an Arch package of this checkout
packaging/aur/publish.sh [--push]           # update the AUR package
```

The interface follows the session's language; it speaks English and Polish.
Translations live in `po/LANG.po` (the program) and `po/plasma/LANG.po` (the
Plasma widget). After changing texts, `make update-po` brings every language
up to date and `make test` lists what is left to translate; `make mo` builds
them for a run from the checkout, such as `LANGUAGE=pl bin/luxtide-settings`.
A new language is a copy of `po/luxtide.pot` as `po/LANG.po`, and likewise
for the widget.

## License

MIT
