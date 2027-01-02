"""The brightness level drawn into the tray icon.

StatusNotifierItem has no text of its own. GNOME's AppIndicator extension and
the Ayatana indicator applets read the XAyatanaLabel extension and show it
next to the icon; every other host (Plasma, XFCE, Cinnamon, LXQt, Budgie,
waybar…) shows the icon alone, squeezed into a square whatever its shape.
There the icon and the number share that square, the way GNOME shows them
side by side: the symbol small in the top left corner, the number large in
the bottom right. A pixmap drawn with cairo, ARGB32 in network byte order as
the specification asks.

The symbol is Adwaita's, which is what GNOME shows: it comes with GTK 4, so
it is there wherever luxtide is, and it has every name the tray uses, which
Breeze and most other themes do not. librsvg draws it. Without either, or
when the file is missing, the number fills the square alone.

Without the number, a name would do, if the host's theme had it. Qt panels
look only in the theme that is set and show a placeholder otherwise (LXQt with
Breeze: a box with an exclamation mark), so they get the symbol drawn as well.
GTK falls back to Adwaita by itself and recolours the symbol; there the name
stays.

The colour has to match the panel, which the host never tells us. Plasma's
comes from its theme and colour scheme; anywhere else we draw white with a
dark outline, readable on light and dark panels alike.
"""

import array
import functools
import logging
import math
import os
import pathlib
import sys

log = logging.getLogger(__name__)

SIZES = (16, 22, 24, 32, 48, 64)
WHITE = (252, 252, 252)
DARK = (35, 38, 41)

# Watchers whose hosts show XAyatanaLabel, by process name (/proc/PID/comm,
# at most 15 characters).
LABEL_HOSTS = ("gnome-shell", "ayatana-indica", "indicator-appli")


def label_host(process):
    """Does the tray host owned by this process show text next to icons?"""
    return bool(process) and process.startswith(LABEL_HOSTS)


# Hosts that do not fall back to Adwaita for a name their theme lacks.
QT_HOSTS = ("kded", "plasmashell", "lxqt-panel")


def qt_host(process):
    """Does the tray host owned by this process need the symbol drawn?"""
    return bool(process) and process.startswith(QT_HOSTS)


def available():
    try:
        import cairo  # noqa: F401
    except ImportError:
        return False
    return True


# --- colour ------------------------------------------------------------------


def _config_home():
    return pathlib.Path(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"))


def read_kde_value(path, group, key):
    """One value from a KDE ini file, or None. KDE's syntax (immutable
    markers, duplicate keys) trips configparser, so read it by hand."""
    try:
        lines = pathlib.Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    current = None
    for line in lines:
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1]           # "Colors:Header][Inactive" stays apart
        elif current == group and "=" in line:
            name, value = line.split("=", 1)
            if name.split("[", 1)[0].strip() == key:
                return value.strip()
    return None


def _rgb(text):
    try:
        parts = [int(p) for p in text.split(",")[:3]]
    except (AttributeError, ValueError):
        return None
    if len(parts) != 3 or not all(0 <= p <= 255 for p in parts):
        return None
    return tuple(parts)


def plasma_colours(config_home=None):
    """(text colour, outline) for Plasma's panel. The Breeze light and dark
    themes have fixed colours; the default one follows the colour scheme,
    whose Header colours the panel uses. Other themes may differ from the
    scheme, so they get an outline as well."""
    base = pathlib.Path(config_home) if config_home else _config_home()
    theme = (read_kde_value(base / "plasmarc", "Theme", "name") or "default").lower()
    if theme == "breeze-dark":
        return WHITE, False
    if theme == "breeze-light":
        return DARK, False
    colour = None
    for group in ("Colors:Header", "Colors:Window"):
        colour = _rgb(read_kde_value(base / "kdeglobals", group, "ForegroundNormal"))
        if colour:
            break
    if colour is None:
        return WHITE, True
    return colour, theme != "default"


def colours(process, config_home=None):
    """(text colour, outline) for the tray host run by this process."""
    if process and (process.startswith("kded") or process.startswith("plasmashell")):
        return plasma_colours(config_home)
    return WHITE, True


def watched_files(process, config_home=None):
    """Files whose change may recolour the icon."""
    if process and (process.startswith("kded") or process.startswith("plasmashell")):
        base = pathlib.Path(config_home) if config_home else _config_home()
        return [base / "kdeglobals", base / "plasmarc"]
    return []


# --- drawing -----------------------------------------------------------------


def _opposite(colour):
    luma = 0.2126 * colour[0] + 0.7152 * colour[1] + 0.0722 * colour[2]
    return (0, 0, 0) if luma > 128 else (255, 255, 255)


# Shares of the square: the symbol's side, the number's height, and the
# number's width up to two digits (three take the whole width).
SYMBOL = 0.625
NUMBER_HEIGHT = 0.52
NUMBER_WIDTH = 0.8


def _data_dirs():
    home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    rest = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    return [home] + [d for d in rest.split(":") if d]


@functools.lru_cache(maxsize=16)
def symbol_file(name, data_dirs=None):
    """Adwaita's SVG for an icon name, or None. Adwaita keeps its symbolic
    icons in symbolic/<context>/ since GNOME 42, in scalable/<context>/
    before."""
    if not name:
        return None
    for base in data_dirs or _data_dirs():
        for folder in ("symbolic", "scalable"):
            found = sorted(pathlib.Path(base, "icons", "Adwaita", folder).glob(f"*/{name}.svg"))
            if found:
                return str(found[0])
    return None


@functools.lru_cache(maxsize=1)
def _rsvg():
    """librsvg through GObject introspection, or None."""
    try:
        import gi
        gi.require_version("Rsvg", "2.0")
        gi.require_foreign("cairo")
        from gi.repository import Rsvg
    except (ImportError, ValueError) as failure:
        log.info("no librsvg (%s); the tray shows the number without the symbol", failure)
        return None
    return Rsvg


def _symbol_mask(path, side):
    """The symbol as an alpha mask side × side, or None. Only its shape is
    kept: like GTK, we paint symbolic icons in the panel's colour."""
    import cairo

    rsvg = _rsvg()
    if rsvg is None or path is None:
        return None
    try:
        handle = rsvg.Handle.new_from_file(path)
        mask = cairo.ImageSurface(cairo.FORMAT_ARGB32, side, side)
        viewport = rsvg.Rectangle()
        viewport.x, viewport.y, viewport.width, viewport.height = 0, 0, side, side
        handle.render_document(cairo.Context(mask), viewport)
    except Exception as failure:       # a broken file must not cost the number
        log.warning("could not draw %s into the tray icon: %s", path, failure)
        return None
    mask.flush()
    return mask


def _paint_mask(cr, mask, x, y, colour, outline):
    """The mask in this colour; with an outline, first a dilated copy in the
    opposite colour. The symbol's lines are thin, so its outline is about
    half the number's: as wide, it swallows the rays of the sun."""
    import cairo

    if outline:
        side = mask.get_width()
        grow = math.ceil(outline)
        halo = cairo.ImageSurface(cairo.FORMAT_ARGB32, side + 2 * grow, side + 2 * grow)
        hc = cairo.Context(halo)
        hc.set_source_rgb(0, 0, 0)
        steps = 16
        for step in range(steps):
            angle = 2 * math.pi * step / steps
            hc.mask_surface(mask, grow + outline * math.cos(angle),
                            grow + outline * math.sin(angle))
        hc.mask_surface(mask, grow, grow)
        halo.flush()
        r, g, b = _opposite(colour)
        cr.set_source_rgba(r / 255, g / 255, b / 255, 0.7)
        cr.mask_surface(halo, x - grow, y - grow)
    cr.set_source_rgb(*(c / 255 for c in colour))
    cr.mask_surface(mask, x, y)


def _fit_number(cr, text, width, height):
    """Set the font size at which the text fits width × height; its digits
    are measured as zeros, so that every number of a length gets one size."""
    cr.set_font_size(100)
    _, _, w, h, _, _ = cr.text_extents("0" * len(text))
    scale = min(width / w, height / h) if w and h else 0.01
    cr.set_font_size(100 * scale)
    return cr.text_extents(text)


def render(text, size, colour, outline, symbol=None):
    """One size: (width, height, ARGB32 bytes in network byte order). The
    symbol is an SVG file, drawn in the corner; without it, the number alone.
    Without text, the symbol fills the square; None if it cannot be drawn."""
    import cairo

    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
    cr = cairo.Context(surface)
    options = cairo.FontOptions()
    options.set_antialias(cairo.ANTIALIAS_GRAY)
    options.set_hint_style(cairo.HINT_STYLE_SLIGHT)
    cr.set_font_options(options)
    cr.select_font_face("sans-serif", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
    line = max(1.0, size / 12.0) if outline else 0.0
    margin = line + max(0.5, size / 44.0)
    corner = math.ceil(line)          # room for the symbol's outline
    if not text:
        mask = _symbol_mask(symbol, size - 2 * corner)
        if mask is None:
            return None
        _paint_mask(cr, mask, corner, corner, colour, line and max(1.0, line * 0.55))
        surface.flush()
        return size, size, _network_argb(surface, size)
    mask = _symbol_mask(symbol, round(size * SYMBOL) - corner) if symbol else None
    if mask is None:
        # Two digits fill the height a panel gives its icons; three, the width.
        room = size - 2 * line - 2 * max(1.0, size / 16.0)
        x_bearing, y_bearing, width, height, _, _ = _fit_number(cr, text, room, room * 0.8)
        x = (size - width) / 2 - x_bearing
        y = (size - height) / 2 - y_bearing
    else:
        _paint_mask(cr, mask, corner, corner, colour, line and max(1.0, line * 0.55))
        wide = len(text) > 2
        x_bearing, y_bearing, width, height, _, _ = _fit_number(
            cr, text, size - 2 * margin if wide else size * NUMBER_WIDTH - margin,
            size * NUMBER_HEIGHT - margin)
        # Whole pixels keep the digits sharp; rounding down, they move
        # away from the edges, never over them.
        x = math.floor(size - margin - width - x_bearing)
        y = math.floor(size - margin - height - y_bearing)
    cr.move_to(x, y)
    cr.text_path(text)
    if mask is not None:
        # A gap between the number and the symbol it covers.
        cr.save()
        cr.set_operator(cairo.OPERATOR_CLEAR)
        cr.set_line_width(2 * max(line, size / 16.0))
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.stroke_preserve()
        cr.restore()
    if outline:
        r, g, b = _opposite(colour)
        cr.set_source_rgba(r / 255, g / 255, b / 255, 0.7)
        cr.set_line_width(2 * line)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.stroke_preserve()
    cr.set_source_rgb(*(c / 255 for c in colour))
    cr.fill()
    surface.flush()
    return size, size, _network_argb(surface, size)


def _network_argb(surface, size):
    """cairo keeps premultiplied ARGB in native-endian words; the
    specification wants plain ARGB, most significant byte first."""
    stride = surface.get_stride()
    data = bytes(surface.get_data())
    out = bytearray(size * size * 4)
    at = 0
    for row in range(size):
        words = array.array("I", data[row * stride:row * stride + size * 4])
        if sys.byteorder == "big":
            words.byteswap()
        for word in words:
            a = word >> 24
            if a:
                r, g, b = (word >> 16) & 255, (word >> 8) & 255, word & 255
                if a < 255:
                    half = a // 2
                    r = min(255, (r * 255 + half) // a)
                    g = min(255, (g * 255 + half) // a)
                    b = min(255, (b * 255 + half) // a)
                out[at:at + 4] = bytes((a, r, g, b))
            at += 4
    return bytes(out)


@functools.lru_cache(maxsize=8)
def pixmaps(text, icon, colour, outline):
    """Every size, for the a(iiay) IconPixmap property; [] without cairo.
    The icon is a symbolic icon name shown with the number, or "". The text
    may be empty: the symbol alone, [] when it cannot be drawn."""
    try:
        symbol = symbol_file(icon)
        drawn = [render(text, size, colour, outline, symbol) for size in SIZES]
        return [] if None in drawn else drawn
    except ImportError:
        return []
    except Exception as failure:     # a broken font setup must not stop the daemon
        log.warning("could not draw the tray icon: %s", failure)
        return []
