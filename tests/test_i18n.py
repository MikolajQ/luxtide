"""The translations: complete, with the same placeholders as the English."""

import ast
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

import helpers  # noqa: F401  (English texts in the other tests)

ROOT = pathlib.Path(__file__).resolve().parents[1]
PO = ROOT / "po"
APPLET_POT = "plasma_applet_io.github.MikolajQ.Luxtide.pot"


def entries(path):
    """[(msgid, msgid_plural or None, [msgstr…], fuzzy)] without the header."""
    found, current, key = [], None, None

    def flush():
        if current and current.get("msgid"):
            found.append((current["msgid"], current.get("msgid_plural"),
                          [v for k, v in sorted(current.items()) if k.startswith("msgstr")],
                          "fuzzy" in current.get("flags", "")))

    for line in path.read_text(encoding="utf-8").splitlines() + [""]:
        line = line.strip()
        if not line:
            flush()
            current, key = None, None
            continue
        current = current if current is not None else {}
        if line.startswith("#,"):
            current["flags"] = line
        elif line.startswith("#"):
            continue
        elif line.startswith('"'):
            current[key] += ast.literal_eval(line)
        else:
            key, _, value = line.partition(" ")
            current[key] = ast.literal_eval(value)
    flush()
    return found


def placeholders(text, applet):
    pattern = r"%\d" if applet else r"\{\w*\}"
    return sorted(set(re.findall(pattern, text)))


class Code(unittest.TestCase):
    def test_nothing_hides_the_translation_function(self):
        """A throwaway `_` in a module that translates turns the next _("…")
        in that function into a call of a tuple or a number."""
        for path in sorted((ROOT / "luxtide").rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            if not any(isinstance(node, ast.ImportFrom) and any(a.name == "_" for a in node.names)
                       for node in ast.walk(tree)):
                continue
            bound = [node.lineno for node in ast.walk(tree)
                     if (isinstance(node, ast.Name) and node.id == "_"
                         and isinstance(node.ctx, ast.Store))
                     or (isinstance(node, ast.arg) and node.arg == "_")]
            with self.subTest(file=str(path.relative_to(ROOT))):
                self.assertEqual(bound, [])


class Catalogs(unittest.TestCase):
    def catalogs(self):
        for path in sorted(PO.glob("*.po")):
            yield path, False
        for path in sorted((PO / "plasma").glob("*.po")):
            yield path, True

    def test_there_is_polish(self):
        self.assertTrue((PO / "pl.po").exists())
        self.assertTrue((PO / "plasma" / "pl.po").exists())

    def test_complete_and_placeholders_match(self):
        for path, applet in self.catalogs():
            for msgid, plural, msgstrs, fuzzy in entries(path):
                with self.subTest(file=path.name, msgid=msgid):
                    self.assertFalse(fuzzy)
                    self.assertTrue(msgstrs and all(msgstrs))
                    if plural is None:
                        self.assertEqual(placeholders(msgstrs[0], applet),
                                         placeholders(msgid, applet))
                    else:
                        # KDE lets the singular leave out the number.
                        for form in msgstrs:
                            self.assertLessEqual(set(placeholders(form, applet)),
                                                 set(placeholders(plural, applet)))

    @unittest.skipUnless(shutil.which("xgettext"), "needs xgettext")
    def test_up_to_date_with_the_sources(self):
        """Every text in the code has its translation: run `make update-po`
        and translate what it adds when this fails."""
        with tempfile.TemporaryDirectory() as tmp:
            pot = pathlib.Path(tmp) / "luxtide.pot"
            sources = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "luxtide").rglob("*.py"))
            subprocess.run(["xgettext", "--from-code=UTF-8", "--language=Python",
                            "--keyword=_", "--keyword=N_", "--keyword=ngettext:1,2",
                            "--keyword=pgettext:1c,2", "-o", str(pot), *sources],
                           cwd=ROOT, check=True)
            applet = pathlib.Path(tmp) / APPLET_POT
            subprocess.run(["xgettext", "--from-code=UTF-8", "--language=JavaScript",
                            "--keyword=i18n:1", "--keyword=i18nc:1c,2", "--keyword=i18np:1,2",
                            "--keyword=i18ncp:1c,2,3", "-o", str(applet),
                            "plasma/contents/ui/main.qml"], cwd=ROOT, check=True)
            wanted = {pot: list(PO.glob("*.po")), applet: list((PO / "plasma").glob("*.po"))}
            for template, catalogs in wanted.items():
                texts = {msgid for msgid, *_ in entries(template)}
                for path in catalogs:
                    with self.subTest(file=str(path.relative_to(ROOT))):
                        have = {msgid for msgid, *_ in entries(path)}
                        self.assertEqual(sorted(texts - have), [])


if __name__ == "__main__":
    unittest.main()
