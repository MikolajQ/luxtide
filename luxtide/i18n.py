"""Translations, through gettext (domain "luxtide").

Installed, the catalogs live in /usr/share/locale; in a source checkout,
`make mo` builds them into build/locale. The language follows LANGUAGE,
LC_ALL, LC_MESSAGES and LANG, as usual. Log messages stay in English.
"""
import gettext
import pathlib

DOMAIN = "luxtide"
_checkout = pathlib.Path(__file__).resolve().parent.parent / "build" / "locale"
_translation = gettext.translation(
    DOMAIN, str(_checkout) if _checkout.is_dir() else None, fallback=True)

_ = _translation.gettext
ngettext = _translation.ngettext
pgettext = _translation.pgettext


def N_(text):
    """Marks text for translation where it is defined; translate it with _()
    where it is shown."""
    return text
