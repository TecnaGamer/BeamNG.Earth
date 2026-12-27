import ctypes
import importlib.util
import json
from pathlib import Path
import re
from types import SimpleNamespace
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from localization import Translator, configure, game_catalog, game_language, _system_locale
from apppaths import ask_path
import bmplaunch
import launcher

spec = importlib.util.spec_from_file_location("check_locales", ROOT / "tools/check_locales.py")
check_locales = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_locales)


class LocalizationTests(unittest.TestCase):
    def test_launcher_uses_polish_and_falls_back_to_english(self):
        self.assertEqual(Translator("pl_PL.UTF-8").t("launcher.label.worldServer"), "Serwer świata")
        self.assertEqual(Translator("sv-SE").t("launcher.label.worldServer"), "World server")
        self.assertEqual(Translator("pl").t("launcher.update.downloaded", version="1.2.3"),
                         "Pobrano BeamNG.Earth 1.2.3")

    def test_launcher_follows_the_game_language_setting(self):
        for game, tag in {"uk": "uk-UA", "cs": "cs-CZ", "pl_com": "pl-PL", "ru_community": "ru-RU", "ruru_com": "ru-RU",
                          "ru_RU": "ru-RU"}.items():
            self.assertEqual(game_catalog(game), tag, game)
        self.assertIsNone(game_catalog("de_DE"))
        self.assertIsNone(game_catalog(""))
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(game_language(tmp))
            cloud = Path(tmp, "settings", "cloud")
            cloud.mkdir(parents=True)
            (cloud / "settings.json").write_text('{"userLanguage": ""}', encoding="utf8")
            self.assertIsNone(game_language(tmp))            # (Automatic: the system's language then)
            (cloud / "settings.json").write_text('{"userLanguage": "ru_community"}', encoding="utf8")
            self.assertEqual(game_language(tmp), "ru-RU")
            (cloud / "settings.json").write_text('{"userLanguage": "de_DE"}', encoding="utf8")
            self.assertEqual(game_language(tmp), "de_DE")
            (cloud / "settings.json").write_text('{"userLanguage": "uk"}', encoding="utf8")
            with patch.dict("os.environ", {"BNE_LANGUAGE": ""}):
                configure(game=tmp)
            self.addCleanup(configure, "en")
            self.assertEqual(Translator("uk-UA").t("launcher.label.worldServer"), "Сервер світу")
            configure("cs-CZ", game=tmp)
            from localization import t
            self.assertEqual(t("launcher.label.worldServer"), "Server světa")

    def test_the_launcher_asks_the_game_folder_for_the_language(self):
        """main() passes the game's user folder to configure (PR #1607 had only the reading half): --user-dir, else the
        folder found, else none; a language chosen for the launcher itself is not overruled; no folder is created."""
        args = SimpleNamespace(language=None, user_dir="given")
        with patch.dict("os.environ", {"BNE_LANGUAGE": ""}), \
                patch.object(launcher, "known_user_folder", return_value="found") as known:
            self.assertEqual(launcher.language_folder(args), "given")
            args.user_dir = None
            self.assertEqual(launcher.language_folder(args), "found")
            known.side_effect = OSError("no")
            self.assertIsNone(launcher.language_folder(args))
            known.reset_mock(side_effect=True)
            args.language = "de"
            self.assertIsNone(launcher.language_folder(args))
            with patch.dict("os.environ", {"BNE_LANGUAGE": "fr"}):
                self.assertIsNone(launcher.language_folder(SimpleNamespace(language=None, user_dir="given")))
            known.assert_not_called()
        self.assertIn("configure_locale(args.language, game=language_folder(args))",
                      (ROOT / "launcher.py").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp, patch.object(launcher, "IS_WIN", False), \
                patch.object(launcher.apppaths, "saved_user_dir", return_value=None), \
                patch("install.candidate_user_dirs", return_value=[]), \
                patch.dict("os.environ", {"HOME": tmp, "USERPROFILE": tmp}):
            self.assertIsNone(launcher.known_user_folder())
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_damaged_game_settings_leave_the_system_language(self):
        with tempfile.TemporaryDirectory() as tmp:
            cloud = Path(tmp, "settings", "cloud")
            cloud.mkdir(parents=True)
            for content in (b"{", b"[1]", b"\xff\xfe\x00", b'{"userLanguage": 5}', b'{"userLanguage": ["uk"]}'):
                (cloud / "settings.json").write_bytes(content)
                self.assertIsNone(game_language(tmp), content)

    def test_path_prompt_is_localized_and_keeps_input_unchanged(self):
        configure("pl-PL")
        self.addCleanup(configure, "en")
        user_path = r"C:\Gry\Łódź"
        ask = Mock(return_value=user_path)
        accept = Mock(return_value=user_path)
        self.assertEqual(ask_path("Wybierz folder", "folder", accept, ask=ask), user_path)
        self.assertIn("Możesz też wpisać lub wkleić ścieżkę", ask.call_args.args[0])
        accept.assert_called_once_with(user_path)

    def test_launcher_rejects_non_finite_and_non_string_arguments(self):
        translator = Translator(" pl-PL ")
        self.assertEqual(translator.t("launcher.update.downloaded", version=float("nan")), "Pobrano BeamNG.Earth —")
        self.assertEqual(translator.t("launcher.update.downloaded", version=True), "Pobrano BeamNG.Earth —")
        self.assertEqual(translator.t([]), "—")

    def test_windows_prefers_the_display_language(self):
        kernel = Mock()
        kernel.GetUserDefaultUILanguage.return_value = 0x0415
        with patch.dict("os.environ", clear=True), patch("localization.os.name", "nt"), \
                patch.object(ctypes, "windll", Mock(kernel32=kernel), create=True):
            language = _system_locale()
        self.assertEqual(Translator(language).language, "pl-PL")
        kernel.GetUserDefaultLocaleName.assert_not_called()

    def test_shipped_game_ids_and_native_catalogs_cover_all_official_languages(self):
        manifest = json.loads((check_locales.CATALOGS / "catalogs.json").read_text(encoding="utf-8"))
        self.assertEqual(len(manifest), 15)        # (the 13 official ones, Ukrainian and Czech)
        official = {tag: meta for tag, meta in manifest.items() if "gameLocale" in meta}
        self.assertEqual(manifest.keys() - official.keys(), {"uk-UA", "cs-CZ"})
        for tag, meta in official.items():
            with self.subTest(tag=tag, game=meta["gameLocale"]):
                self.assertEqual(Translator(meta["gameLocale"]).language, tag)
                self.assertEqual(Translator(meta["gameLocale"].lower().replace("_", "-")).language, tag)
        for alias, tag in (("es_MX", "es-419"), ("pt", "pt-BR"),
                           ("fr_CA", "fr-FR"), ("zh_TW", "zh-Hant"), ("zh_CN", "zh-Hans")):
            self.assertEqual(Translator(alias).language, tag)
        issues = []
        self.assertEqual(check_locales.host_report(manifest, issues),
                         {meta["gameLocale"]: 36 for meta in official.values()})
        self.assertEqual(issues, [])

    def test_partial_regional_catalog_falls_back_to_english_instead_of_sibling(self):
        with tempfile.TemporaryDirectory() as target:
            root = Path(target)
            for filename, contents in {
                "catalogs.json": {"en": {}, "pt-BR": {"aliases": ["pt"]}, "pt-PT": {}},
                "en.json": {"launcher.test": "English"},
                "pt-BR.json": {"launcher.test": "Brazilian Portuguese"},
                "pt-PT.json": {},
            }.items():
                (root / filename).write_text(json.dumps(contents), encoding="utf-8")
            self.assertEqual(Translator("pt", root).t("launcher.test"), "Brazilian Portuguese")
            self.assertEqual(Translator("pt_PT", root).t("launcher.test"), "English")

    def test_duplicate_locale_registrations_are_reported(self):
        with tempfile.TemporaryDirectory() as target:
            root = Path(target)
            (root / "catalogs.json").write_text(json.dumps({
                "en": {"name": "English", "direction": "ltr"},
                "EN": {"name": "Duplicate", "direction": "ltr"},
            }), encoding="utf8")
            (root / "en.json").write_text('{"launcher.test": "Hello"}', encoding="utf8")
            self.assertTrue(any("duplicate locale registration" in issue for issue in check_locales.report(root)["issues"]))

    def test_damaged_catalog_falls_back_and_validator_reports_it(self):
        with tempfile.TemporaryDirectory() as target:
            root = Path(target)
            (root / "catalogs.json").write_text(json.dumps({
                "en": {"name": "English", "direction": "ltr"},
                "pl-PL": {"name": "Polski", "direction": "ltr", "aliases": ["pl"]},
            }), encoding="utf8")
            (root / "en.json").write_text('{"launcher.test": "Hello {name}"}', encoding="utf8")
            (root / "pl-PL.json").write_text('{"launcher.test":"Witaj {user}"}', encoding="utf8")
            self.assertEqual(Translator("pl", root).t("launcher.test", name="Łódź"), "Hello Łódź")
            report = check_locales.report(root)
            self.assertEqual(report["locales"]["pl-PL"]["missing"], ["launcher.test"])
            self.assertTrue(any("placeholders differ" in issue for issue in report["issues"]))
            (root / "pl-PL.json").write_text('{"launcher.test":42,"launcher.test":""}', encoding="utf8")
            self.assertTrue(any("duplicate key" in issue for issue in check_locales.report(root)["issues"]))
            (root / "pl-PL.json").write_text("{", encoding="utf8")
            self.assertEqual(Translator("pl", root).t("launcher.test"), "Hello —")


class ManifestTagPathTests(unittest.TestCase):
    """A catalogs.json key names a file: only a plain language tag may (Codex r1 P3 on #1484: "pl-PL.json/../../x"
    normalised to pl-pl, but the raw key built the path, so the launcher read a catalog outside the locales folder)."""

    def check(self, raw, language="pl"):
        """The manifest registers `raw` (alias pl). No file is made for it: names like "pl-PL\\x.json" or "con.json"
        cannot be made on Windows (Codex r1 P2 on #1484), so the catalog reader answers "outside" for any file but the
        manifest and en.json: the raw key must build no path, and no file but those two may be read."""
        import localization
        with tempfile.TemporaryDirectory() as target:
            root = Path(target)
            (root / "catalogs.json").write_text(json.dumps({"en": {}, raw: {"aliases": ["pl"]}}), encoding="utf-8")
            (root / "en.json").write_text('{"launcher.test": "English"}', encoding="utf-8")
            real, others = localization._read, []

            def read(path):
                if Path(path) in (root / "catalogs.json", root / "en.json"):
                    return real(path)
                others.append(path)
                return {"launcher.test": "outside"}
            self.assertIsNone(localization._catalog_path(root, raw))
            with patch("localization._read", read):
                translator = Translator(language, root)
            self.assertEqual(translator.t("launcher.test"), "English")
            self.assertEqual(translator.language, "en")
            self.assertEqual(others, [])

    def test_a_key_that_normalises_but_leaves_the_folder_is_refused(self):
        # (the path the loader would open: locales/pl-PL.json/../../x.json; its first part made a folder so it resolves)
        with tempfile.TemporaryDirectory() as target:
            root = Path(target) / "a" / "b" / "locales"
            (root / "pl-PL.json").mkdir(parents=True)
            (root / "pl.json").mkdir()
            (root.parent / "x.json").write_text('{"launcher.test": "outside"}', encoding="utf-8")
            (root / "en.json").write_text('{"launcher.test": "English"}', encoding="utf-8")
            for raw, meta in (("pl-PL.json/../../x", {}), ("pl-PL.json/../../x", {"aliases": ["pl"]}),
                              ("pl.json/../../x", {})):
                with self.subTest(raw=raw, meta=meta):
                    (root / "catalogs.json").write_text(json.dumps({"en": {}, raw: meta}), encoding="utf-8")
                    translator = Translator("pl-PL", root)
                    self.assertEqual(translator.t("launcher.test"), "English")
                    self.assertEqual(translator.language, "en")

    def test_backslash_nul_dots_absolute_and_odd_keys_are_refused(self):
        for raw in ("pl-PL.json\\..\\x", "pl-PL\\x", "pl-PL\0", "pl-PL.", "pl-PL..", "pl-PL ", " pl-PL", "pl-PL@x",
                    "pl_PL", "..", "/etc/pl", "C:/pl"):   # (a backslash: a separator on Windows, a literal name on Linux)
            with self.subTest(raw=raw):
                self.check(raw)

    def test_windows_reserved_device_names_are_refused(self):
        # (on Windows "con.json" opens the console device, whatever the extension)
        for raw in ("con", "CON", "prn", "aux", "nul", "Nul", "com1", "lpt9"):
            with self.subTest(raw=raw):
                self.check(raw, language=raw)

    def test_a_catalog_file_that_links_outside_the_folder_is_refused(self):
        with tempfile.TemporaryDirectory() as target:
            root = Path(target) / "locales"
            root.mkdir()
            outside = Path(target) / "outside.json"
            outside.write_text('{"launcher.test": "outside"}', encoding="utf-8")
            (root / "catalogs.json").write_text(json.dumps({"en": {}, "pl-PL": {"aliases": ["pl"]}}), encoding="utf-8")
            (root / "en.json").write_text('{"launcher.test": "English"}', encoding="utf-8")
            try:
                (root / "pl-PL.json").symlink_to(outside)
            except (OSError, NotImplementedError):
                self.skipTest("no symlinks here")
            self.assertEqual(Translator("pl", root).t("launcher.test"), "English")

    def test_plain_tags_still_load(self):
        with tempfile.TemporaryDirectory() as target:
            root = Path(target)
            (root / "catalogs.json").write_text(json.dumps({"en": {}, "pl-PL": {"aliases": ["pl"]},
                                                            "zh-Hant": {}, "es-419": {}}), encoding="utf-8")
            (root / "en.json").write_text('{"launcher.test": "English"}', encoding="utf-8")
            for tag in ("pl-PL", "zh-Hant", "es-419"):
                (root / (tag + ".json")).write_text(json.dumps({"launcher.test": tag}), encoding="utf-8")
            for language, tag in (("pl", "pl-PL"), ("pl_PL.UTF-8", "pl-PL"), ("zh-hant", "zh-Hant"), ("es-419", "es-419")):
                with self.subTest(language=language):
                    translator = Translator(language, root)
                    self.assertEqual((translator.language, translator.t("launcher.test")), (tag, tag))


class CatalogTextSafetyTests(unittest.TestCase):
    """Catalog text goes to consoles and native dialogs: a control character, a lone surrogate or a NUL in any key falls
    back to English (Codex r1 P2 2 and 3 on #1484 slice c: an ANSI clear-screen erased the update disclosure, a lone
    surrogate stopped the zenity question with UnicodeEncodeError, a NUL in the folder question a ValueError)."""
    BAD = {"ESC clear screen": "\x1b[2J\x1b[H", "C1 CSI": "\x9b2J", "bell": "\x07", "carriage return": "\r",
           "backspace": "\x08", "vertical tab": "\x0b", "form feed": "\x0c", "DEL": "\x7f", "C1 NEL": "\x85",
           "NUL": "\0", "lone high surrogate": "\ud800", "lone low surrogate": "\udc80", "bidi override": "\u202e",
           "bidi isolate": "\u2066", "line separator": "\u2028", "paragraph separator": "\u2029",
           "tab": "\t"}     # (a tab is up to 8 columns on a console: Codex r3 P2 on #1484, see TAB_ROW below)

    def setUp(self):
        self.addCleanup(configure, "en")
        self.en = json.loads((check_locales.CATALOGS / "en.json").read_text(encoding="utf-8"))

    def root(self, tmp, regional, english=None):
        root = Path(tmp)
        (root / "catalogs.json").write_bytes((check_locales.CATALOGS / "catalogs.json").read_bytes())
        (root / "en.json").write_text(json.dumps(english or self.en), encoding="utf-8")
        (root / "pl-PL.json").write_text(json.dumps(regional), encoding="utf-8")     # (a surrogate: a JSON escape)
        return root

    def test_control_characters_in_any_key_fall_back_to_english(self):
        key = "launcher.label.worldServer"
        for name, bad in self.BAD.items():
            with self.subTest(bad=name), tempfile.TemporaryDirectory() as tmp:
                translator = Translator("pl-PL", self.root(tmp, {key: "Serwer " + bad + "świata"}))
                self.assertEqual(translator.t(key), self.en[key])
                translator.t(key).encode("utf-8")

    def test_damaged_english_text_is_not_used_either(self):
        key = "launcher.label.worldServer"
        for name, bad in self.BAD.items():
            with self.subTest(bad=name), tempfile.TemporaryDirectory() as tmp:
                translator = Translator("en", self.root(tmp, {}, dict(self.en, **{key: "World " + bad + "server"})))
                self.assertEqual(translator.t(key), "—")
                self.assertIsNone(translator.prompt(key))

    def test_line_breaks_are_kept_and_tabs_fall_back(self):
        key = "launcher.label.worldServer"
        with tempfile.TemporaryDirectory() as tmp:
            translator = Translator("pl-PL", self.root(tmp, {key: "Serwer\nświata"}))
            self.assertEqual(translator.t(key), "Serwer\nświata")
        with tempfile.TemporaryDirectory() as tmp:
            translator = Translator("pl-PL", self.root(tmp, {key: "Serwer\n\tświata"}))
            self.assertEqual(translator.t(key), self.en[key])

    def test_enginepatch_text_with_a_tab_falls_back(self):
        key = next(k for k in self.en if k.startswith("enginePatch."))
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(Translator("pl-PL", self.root(tmp, {key: "Łatka\tsilnika"})).t(key), self.en[key])

    def test_substituted_values_cannot_carry_them_either(self):
        key = "launcher.game.useFolder"
        text = Translator("en").t(key, path="/g/\x1b[2Jx\ud800\0y" + "\t" * 9)
        for bad in ("\x1b", "\ud800", "\0", "\t"):
            self.assertNotIn(bad, text)
        text.encode("utf-8")
        self.assertIn("/g/", text)

    def test_deeply_nested_catalog_json_falls_back_to_english(self):
        key = "launcher.label.worldServer"
        with tempfile.TemporaryDirectory() as tmp:
            root = self.root(tmp, {})
            (root / "pl-PL.json").write_text('{"x": ' + "[" * 200000, encoding="utf-8")
            self.assertEqual(Translator("pl-PL", root).t(key), self.en[key])
            (root / "catalogs.json").write_text("[" * 200000, encoding="utf-8")
            self.assertEqual(Translator("pl-PL", root).t(key), self.en[key])

    def update_at_start(self, translator, ask=None, popup=None):
        asked, downloads = [], []
        with patch("localization._translator", translator), \
                patch.object(sys, "stdin", Mock(isatty=lambda: True)), patch.object(launcher, "say"), \
                patch.object(launcher, "row"):
            launcher.update_at_start(SimpleNamespace(no_update_check=False), packaged=True,
                                     ask=lambda q: asked.append(q) or (ask or "n"), popup=popup or (lambda text: None),
                                     check=lambda current, net: {"current": "1.0.0", "latest": "1.1.0"},
                                     download=lambda *a, **k: downloads.append(1), start=lambda *a: True)
        self.assertEqual(downloads, [])
        return asked

    def test_update_console_question_keeps_its_disclosure(self):
        """An ANSI clear-screen in the regional console prompt would erase the versions and the download disclosure."""
        for name, bad in self.BAD.items():
            with self.subTest(bad=name), tempfile.TemporaryDirectory() as tmp:
                regional = {"launcher.update.prompt": bad + "Pobrać teraz? [T/n]"}
                asked = self.update_at_start(Translator("pl-PL", self.root(tmp, regional)))
                self.assertEqual(len(asked), 1)
                self.assertTrue(asked[0].endswith(self.en["launcher.update.prompt"]), asked[0])
                self.assertIn("1.1.0", asked[0])
                self.assertNotIn(bad, asked[0])

    def test_update_dialog_question_with_a_lone_surrogate_reaches_zenity_as_english(self):
        argv = []

        def run(cmd, **kw):
            for arg in cmd:
                arg.encode("utf-8")                     # (what subprocess does with the argument list)
                if "\0" in arg:
                    raise ValueError("embedded null byte")
            argv.append(cmd)
            return SimpleNamespace(returncode=1, stderr=b"")
        which = lambda name: "/usr/bin/zenity" if name == "zenity" else None
        for bad in ("\ud800", "\0", "\x1b[2J"):
            with self.subTest(bad=repr(bad)), tempfile.TemporaryDirectory() as tmp:
                argv.clear()
                english = Translator("en").prompt("launcher.update.question", ("latest", "current"),
                                                  latest="1.1.0", current="1.0.0")
                regional = {"launcher.update.question": "Wersja {latest} " + bad + " (masz {current})"}
                self.update_at_start(Translator("pl-PL", self.root(tmp, regional)),
                                     popup=lambda text: launcher.update_popup(text, run=run, which=which, windows=False))
                self.assertEqual(len(argv), 1)
                self.assertIn(english, argv[0])

    def test_folder_question_with_a_nul_leaves_the_path_prompt_usable(self):
        import apppaths
        picked = []

        def run(cmd, **kw):
            for arg in cmd:
                arg.encode("utf-8")
                if "\0" in arg:
                    raise ValueError("embedded null byte")
            picked.append(cmd)
            return SimpleNamespace(returncode=1, stdout=b"")
        for bad in ("\0", "\ud800", "\x1b[2J"):
            with self.subTest(bad=repr(bad)), tempfile.TemporaryDirectory() as tmp:
                picked.clear()
                regional = {"launcher.game.pickFolder": "Wybierz folder z {program}" + bad}
                ask = Mock(side_effect=["", "s"])
                with patch("localization._translator", Translator("pl-PL", self.root(tmp, regional))), \
                        patch.object(apppaths, "pick_command", lambda want, title, *a: (["zenity", "--title", title], {})), \
                        patch.object(apppaths.subprocess, "run", run), patch.object(apppaths, "IS_WIN", False), \
                        patch.object(apppaths, "set_game_dir") as accept, patch.object(launcher, "say"):
                    launcher.ask_game_dir(ask=ask, searched=False)
                accept.assert_not_called()
                self.assertEqual(ask.call_count, 2)
                self.assertEqual(len(picked), 1)
                self.assertNotIn(bad, ask.call_args_list[0].args[0])
                self.assertIn(self.en["launcher.game.pickFolder"].split("{")[0].strip(), ask.call_args_list[0].args[0])

    def test_beammp_choices_cannot_erase_the_english_notice(self):
        for name, bad in self.BAD.items():
            for key in ("launcher.multiplayer.installChoices", "launcher.multiplayer.install"):
                with self.subTest(bad=name, key=key), tempfile.TemporaryDirectory() as tmp:
                    regional = {key: bad + "[T]ak / [N]ie / [D] / [H]"}
                    ask = Mock(return_value="n")
                    with patch("localization._translator", Translator("pl-PL", self.root(tmp, regional))), \
                            patch.object(launcher, "IS_WIN", True), patch.object(launcher, "say") as say, \
                            patch.object(bmplaunch, "download") as download:
                        self.assertIsNone(launcher.beammp_install("profile", "data", ask=ask))
                    download.assert_not_called()
                    shown = [c.args[0] for c in say.call_args_list if c.args] + [ask.call_args.args[0]]
                    self.assertFalse(any(bad in text for text in shown), shown)
                    self.assertIn("[Y]es", ask.call_args.args[0])

    # Text that scrolls the disclosure off the console before the player answers (Codex r2 P2 1 on #1484: 40 newlines
    # before a regional "Continue? [Y/n] " pushed the versions and the download disclosure off an 80x24 console, and
    # Enter said yes; a long run of spaces wraps to the same effect). Every launcher text: at most 400 characters and 6
    # line breaks, no 3 line breaks with only blanks between them, no 40 blanks in a row.
    SCROLL = {"40 leading newlines": "\n" * 40, "blank lines": "\n \n\t\n", "long space run": " " * 2000,
              "40 spaces": " " * 40, "ideographic spaces": "　" * 40, "seven lines": "a\n" * 7,
              "401 characters": "x" * 401}
    # ... and the answer prompts (the console line the player answers on) are one line of at most 120 characters
    ANSWER_ONLY = {"two lines": "Pobrać?\n", "121 characters": "x" * 121}
    # Tab expansion (Codex r3 P2 on #1484): with 8-column tab stops each 18-character TAB_ROW fills an 80-column line,
    # under every limit above (400 characters, 6 line breaks, no 40 blanks in a row): 19 of them after the update
    # question's first line and 5 before "Continue? [Y/n] " scrolled the versions and the download notice off an 80x24
    # console, and Enter said yes. No launcher text may hold a tab.
    TAB_ROW = "." + "\t" * 9 + " " * 8
    # The whole regional texts that scrolled the disclosure away (the prompts the player answers)
    WITNESS = {"40 leading newlines witness": "\n" * 40 + "Continue? [Y/n] ",
               "tab expansion witness": TAB_ROW * 5 + "Continue? [Y/n] "}

    @staticmethod
    def scrolls(text):
        rows = sum(max(1, -(-len(line) // 80)) for line in text.expandtabs(8).split("\n"))     # (80-column console)
        return bool(re.search(r"\n\s*\n\s*\n|\s{40}", text)) or text.count("\n") > 8 or len(text) > 800 \
            or rows > 16 or "\t" in text

    def test_update_console_prompt_cannot_scroll_the_disclosure_away(self):
        english = Translator("en").prompt("launcher.update.question", ("latest", "current"),
                                          latest="1.1.0", current="1.0.0")
        cases = dict(self.SCROLL, **self.ANSWER_ONLY, **self.WITNESS)
        for name, bad in cases.items():
            with self.subTest(bad=name), tempfile.TemporaryDirectory() as tmp:
                text = bad if name in self.WITNESS else "Pobrać" + bad + "teraz? [T/n] "
                asked = self.update_at_start(Translator("pl-PL", self.root(tmp, {"launcher.update.prompt": text})))
                self.assertEqual(asked, [english + "\n\n" + self.en["launcher.update.prompt"]])
                self.assertFalse(self.scrolls(asked[0]), repr(asked[0]))

    def test_update_question_cannot_scroll_its_versions_away(self):
        english = Translator("en").prompt("launcher.update.question", ("latest", "current"),
                                          latest="1.1.0", current="1.0.0")
        for name, bad in self.SCROLL.items():
            with self.subTest(bad=name), tempfile.TemporaryDirectory() as tmp:
                regional = {"launcher.update.question": "Wersja {latest} (masz {current})." + bad + "Pobrać?"}
                asked = self.update_at_start(Translator("pl-PL", self.root(tmp, regional)))
                self.assertEqual(len(asked), 1)
                self.assertTrue(asked[0].startswith(english), repr(asked[0]))
                self.assertFalse(self.scrolls(asked[0]), repr(asked[0]))

    def test_update_question_with_tab_rows_keeps_its_versions(self):
        """The r3 witness: 19 tab rows after the first line (under 400 characters and 1 line break, yet 19 console
        rows of 80 columns) pushed the versions away: the question falls back to English."""
        english = Translator("en").prompt("launcher.update.question", ("latest", "current"),
                                          latest="1.1.0", current="1.0.0")
        regional = {"launcher.update.question": "Download and run {latest} over {current}?\n" + self.TAB_ROW * 19}
        with tempfile.TemporaryDirectory() as tmp:
            asked = self.update_at_start(Translator("pl-PL", self.root(tmp, regional)))
            self.assertEqual(len(asked), 1)
            self.assertTrue(asked[0].startswith(english), repr(asked[0]))
            self.assertFalse(self.scrolls(asked[0]), repr(asked[0]))
        with tempfile.TemporaryDirectory() as tmp:        # (the witness's prompt too: 24 rows in all)
            regional["launcher.update.prompt"] = self.WITNESS["tab expansion witness"]
            asked = self.update_at_start(Translator("pl-PL", self.root(tmp, regional)))
            self.assertEqual(asked, [english + "\n\n" + self.en["launcher.update.prompt"]])

    def test_a_scrolling_english_update_prompt_asks_nothing(self):
        """Such English text is not used: no question, no download (as with damaged English text)."""
        for name, bad in dict(self.SCROLL, **self.ANSWER_ONLY, tab_rows=self.TAB_ROW * 5).items():
            with self.subTest(bad=name), tempfile.TemporaryDirectory() as tmp:
                english = dict(self.en, **{"launcher.update.prompt": "Install" + bad + "now? [Y/n] "})
                self.assertEqual(self.update_at_start(Translator("en", self.root(tmp, {}, english))), [])

    def test_beammp_notice_and_choices_cannot_scroll_away(self):
        """The BeamMP choices are asked after the notice (the regional one, then the verified English one)."""
        keys = ("launcher.multiplayer.install", "launcher.multiplayer.installWindows",
                "launcher.multiplayer.installChoices")
        for name, bad in dict(self.SCROLL, **self.ANSWER_ONLY, **self.WITNESS).items():
            for key in keys:
                if name in self.ANSWER_ONLY and key != keys[2]:
                    continue
                with self.subTest(bad=name, key=key), tempfile.TemporaryDirectory() as tmp:
                    text = bad if name in self.WITNESS else "[T]ak" + bad + "/ [N]ie / [D] / [H] "
                    ask = Mock(return_value="n")
                    with patch("localization._translator", Translator("pl-PL", self.root(tmp, {key: text}))), \
                            patch.object(launcher, "IS_WIN", True), patch.object(launcher, "say") as say, \
                            patch.object(bmplaunch, "download") as download:
                        self.assertIsNone(launcher.beammp_install("profile", "data", ask=ask))
                    download.assert_not_called()
                    shown = [c.args[0] for c in say.call_args_list if c.args] + [ask.call_args.args[0]]
                    self.assertFalse(any(self.scrolls(text) for text in shown), shown)
                    self.assertTrue(any(launcher._BEAMMP_NOTICE in text for text in shown), shown)
                    marker = "Continue? [Y/n]" if name in self.WITNESS else "[T]ak"     # (the regional text: not used)
                    self.assertFalse(any(marker in text for text in shown), shown)
                    if key == keys[2]:
                        self.assertEqual(ask.call_args.args[0], self.en[key])

    def test_shipped_launcher_text_fits(self):
        """No shipped translation is turned away by those limits: every launcher text of every catalog is used as
        written (no filter that applies the limits itself: Codex r3 P3 on #1484 skipped a 401-character text)."""
        manifest = json.loads((check_locales.CATALOGS / "catalogs.json").read_text(encoding="utf-8"))
        checked = 0
        for tag in manifest:
            catalog = json.loads((check_locales.CATALOGS / (tag + ".json")).read_text(encoding="utf-8"))
            translator = Translator(tag)
            for key, text in catalog.items():
                if key.startswith(("launcher.", "enginePatch.")):
                    with self.subTest(tag=tag, key=key):
                        self.assertEqual(translator.messages.get(key), text)
                        checked += 1
        self.assertGreater(checked, 100)

    def test_a_401_character_translation_falls_back(self):
        """... and the same check does see a shipped text that grew past the limit: 400 characters are used, 401
        fall back to English (and a 121-character answer prompt)."""
        pl = json.loads((check_locales.CATALOGS / "pl-PL.json").read_text(encoding="utf-8"))
        for key, limit in (("launcher.update.question", 400), ("launcher.multiplayer.install", 400),
                           ("launcher.update.prompt", 120)):
            for size in (limit, limit + 1):
                text = pl[key] + "." * (size - len(pl[key]))
                with self.subTest(key=key, size=size), tempfile.TemporaryDirectory() as tmp:
                    self.assertEqual(len(text), size)
                    self.assertEqual(Translator("pl-PL", self.root(tmp, {key: text})).messages.get(key),
                                     text if size == limit else self.en[key])

    def test_update_dialog_shows_markup_literally(self):
        """Zenity reads Pango markup: a regional question <span font_family="{latest} {current}">Continue?</span>
        showed only "Continue?", both versions hidden in the font name (Codex r2 P2 2 on #1484)."""
        regional = {"launcher.update.question": '<span font_family="{latest} {current}">Kontynuować?</span>'}
        literal = '<span font_family="1.1.0 1.0.0">Kontynuować?</span>'
        for tool in ("zenity", "kdialog"):
            argv = []

            def run(cmd, **kw):
                argv.append(cmd)
                return SimpleNamespace(returncode=1, stderr=b"")
            which = lambda name, tool=tool: "/usr/bin/" + name if name == tool else None
            with self.subTest(tool=tool), tempfile.TemporaryDirectory() as tmp:
                asked = self.update_at_start(Translator("pl-PL", self.root(tmp, regional)),
                                             popup=lambda text: launcher.update_popup(text, run=run, which=which,
                                                                                      windows=False))
                if tool == "zenity":            # (zenity: told to show it as plain text)
                    self.assertEqual(len(argv), 1)
                    self.assertIn("--no-markup", argv[0])
                    self.assertIn(literal, argv[0])
                    self.assertEqual(asked, [])
                else:                           # (kdialog has no such switch and reads rich text: the console asks)
                    self.assertEqual(argv, [])
                    self.assertEqual(len(asked), 1)
                    self.assertTrue(asked[0].startswith(literal), asked)

    def test_engine_patch_purposes_are_translated(self):
        """launcher.py's failed-patch warning shows a patch's purpose: t("enginePatch.*") gave a dash (Codex r1 P3)."""
        pl = json.loads((check_locales.CATALOGS / "pl-PL.json").read_text(encoding="utf-8"))
        for key in launcher.ENGINE_PATCHES.values():
            with self.subTest(key=key):
                self.assertEqual(Translator("en").t(key), self.en[key])
                self.assertEqual(Translator("pl-PL").t(key), pl[key])


class BeamMPConsentTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(configure, "en")
        for module, name in ((bmplaunch, "download"), (bmplaunch, "build_linux"),
                             (bmplaunch, "set_on_launch"), (launcher, "say")):
            patcher = patch.object(module, name)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

    def ask(self, tag, answer, windows):
        configure(tag)
        question = Mock(side_effect=answer) if isinstance(answer, Exception) else Mock(return_value=answer)
        with patch.object(launcher, "IS_WIN", windows):
            return launcher.beammp_install("profile", "launcher-data", ask=question)

    def test_missing_or_damaged_english_never_prompts_or_installs(self):
        en_path = check_locales.CATALOGS / "en.json"
        files = ("catalogs.json", "pt-BR.json")
        for windows, key in ((True, "launcher.multiplayer.installWindows"),
                             (False, "launcher.multiplayer.buildLinux")):
            good = json.loads(en_path.read_text(encoding="utf-8"))
            for problem, changed in (
                ("no English file", None), ("malformed JSON", "{"), ("wrong root", "[]"),
                ("missing platform question", {k: v for k, v in good.items() if k != key}),
                ("blank", dict(good, **{key: "   "})),
                ("dash", dict(good, **{key: "—"})),
                ("unresolved placeholder", dict(good, **{key: "Install {program}?"})),
                ("incomplete", dict(good, **{key: "Install now?"})),
                ("missing introduction", dict(good, **{"launcher.multiplayer.install": ""})),
                ("invalid choices", dict(good, **{"launcher.multiplayer.installChoices": "Yes"})),
                # (the same words, but they would scroll the notice off the console: Codex r2 P2 1 on #1484)
                ("choices after 40 newlines", dict(good, **{"launcher.multiplayer.installChoices":
                                                            "\n" * 40 + good["launcher.multiplayer.installChoices"]})),
                ("choices on two lines", dict(good, **{"launcher.multiplayer.installChoices":
                                                       good["launcher.multiplayer.installChoices"].replace(" / ", "\n/ ", 1)})),
                ("notice with a long space run", dict(good, **{"launcher.multiplayer.install":
                                                               good["launcher.multiplayer.install"].replace(" ", " " * 60, 1)})),
                ("question after blank lines", dict(good, **{key: "\n\n\n" + good[key]})),
            ):
                with self.subTest(windows=windows, problem=problem), tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    for name in files:
                        (root / name).write_bytes((check_locales.CATALOGS / name).read_bytes())
                    if changed is not None:
                        data = json.dumps(changed) if isinstance(changed, dict) else changed
                        (root / "en.json").write_text(data, encoding="utf-8")
                    translator = Translator("pt-BR", root)
                    for answer in ("yes", "  SIM  ", "tak", "はい"):
                        ask = Mock(return_value=answer)
                        with patch("localization._translator", translator), \
                                patch.object(launcher, "IS_WIN", windows), patch.object(bmplaunch, "start") as start:
                            self.assertIsNone(launcher.beammp_install("profile", "launcher-data", ask=ask))
                        ask.assert_not_called()
                        start.assert_not_called()
                    self.download.assert_not_called()
                    self.build_linux.assert_not_called()
                    self.set_on_launch.assert_not_called()
                    expected = translator.prompt("launcher.multiplayer.noticeUnavailable") or launcher._BEAMMP_REFUSAL
                    self.say.assert_called_with(expected)

    def test_prompt_with_an_embedded_nul_is_refused(self):
        """A NUL ends a native dialog's text early (Windows shows the prefix and still returns Yes); Codex r1 on #1484."""
        key = "launcher.multiplayer.installWindows"
        good = json.loads((check_locales.CATALOGS / "en.json").read_text(encoding="utf-8"))
        from localization import _parameters
        names = _parameters(good[key])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("catalogs.json", "en.json"):
                (root / name).write_bytes((check_locales.CATALOGS / name).read_bytes())
            self.assertTrue(Translator("en", root).prompt(key, required=tuple(names), **{n: "abc" for n in names}))
            (root / "en.json").write_text(json.dumps(dict(good, **{key: good[key] + "\0 (hidden)"})), encoding="utf-8")
            self.assertIsNone(Translator("en", root).prompt(key, required=tuple(names), **{n: "abc" for n in names}))

    def test_damaged_regional_catalog_uses_verified_english(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("catalogs.json", "en.json"):
                (root / name).write_bytes((check_locales.CATALOGS / name).read_bytes())
            (root / "pt-BR.json").write_text('{"launcher.multiplayer.installWindows":"—"}', encoding="utf-8")
            for windows in (True, False):
                sign = self.download if windows else self.build_linux
                answer = Mock(return_value=" yes ")
                with patch("localization._translator", Translator("pt-BR", root)), patch.object(launcher, "IS_WIN", windows):
                    self.assertIs(launcher.beammp_install("profile", "data", ask=answer), sign.return_value)
                answer.assert_called_once()
                self.assertIn("[Y]es", answer.call_args.args[0])
                self.assertIn("GitHub" if windows else "from its source",
                              next(c.args[0] for c in self.say.call_args_list if c.args and "is not installed." in c.args[0]
                                   and ("GitHub" if windows else "from its source") in c.args[0]))

    def test_missing_english_skips_linux_managed_rebuild(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = str(root / "beammp" / bmplaunch.EXE)
            with patch("localization._translator", Translator("en", root)), patch.object(launcher, "IS_WIN", False), \
                    patch.object(launcher, "under_wine", return_value=False), patch.object(launcher, "data_dir", return_value=tmp), \
                    patch.object(launcher.apppaths, "saved_game_dir", return_value=None), \
                    patch.object(bmplaunch, "running", return_value=False), patch.object(bmplaunch, "on_launch", return_value=True), \
                    patch.object(bmplaunch, "find", return_value=exe), patch.object(bmplaunch, "rebuild_due", return_value=True), \
                    patch.object(bmplaunch, "system_too_old", return_value="existing test binary"), \
                    patch.object(bmplaunch, "start") as start:
                self.assertIsNone(launcher.beammp_up("profile", "linux", SimpleNamespace()))
            self.download.assert_not_called()
            self.build_linux.assert_not_called()
            start.assert_not_called()

    def test_explicit_affirmatives_on_windows_and_linux(self):
        manifest = json.loads((check_locales.CATALOGS / "catalogs.json").read_text(encoding="utf-8"))
        for tag in manifest:
            prompt = Translator(tag).t("launcher.multiplayer.installChoices")
            yes = prompt.split("[Y]", 1)[1].split("/", 1)[0].strip()
            if tag == "en":
                yes = "y" + yes
            answers = ["y", "yes", yes]
            if tag in ("pt-BR", "pt-PT"):
                answers += ["  SIM  "]
            if tag in ("es-ES", "es-419"):
                answers += ["si", " SÍ "]           # (typed without the accent too)
            for answer in answers:
                for windows in (True, False):
                    with self.subTest(tag=tag, answer=answer, windows=windows):
                        self.download.reset_mock()
                        self.build_linux.reset_mock()
                        install = self.download if windows else self.build_linux
                        other = self.build_linux if windows else self.download
                        self.assertIs(self.ask(tag, answer, windows), install.return_value)
                        install.assert_called_once()
                        other.assert_not_called()

    def test_every_localized_no_and_unknown_answers_skip_installation(self):
        manifest = json.loads((check_locales.CATALOGS / "catalogs.json").read_text(encoding="utf-8"))
        for tag in manifest:
            prompt = Translator(tag).t("launcher.multiplayer.installChoices")
            negative = prompt.split("[N]", 1)[1].split("/", 1)[0].strip()
            if tag == "en":
                negative = "n" + negative
            # (a bare "s" is no yes in any language: Portuguese "sim" or Spanish "sí" is typed out, as an English
            # player could mean "skip"; Enter and anything unrecognised skip too)
            for answer in ("n", "no", negative, negative.upper(), f"  {negative.upper()}  ", negative.lower(),
                           "", "   ", "maybe", "s", " S ", "skip", EOFError()):
                for windows in (True, False):
                    with self.subTest(tag=tag, answer=answer, windows=windows):
                        self.download.reset_mock()
                        self.build_linux.reset_mock()
                        self.assertIsNone(self.ask(tag, answer, windows))
                        self.download.assert_not_called()
                        self.build_linux.assert_not_called()
        self.set_on_launch.assert_not_called()

    def test_can_disable_future_prompts_or_choose_an_existing_launcher(self):
        self.assertIsNone(self.ask("en", " D ", True))
        self.set_on_launch.assert_called_once_with("profile", False)
        with patch.object(launcher.apppaths, "ask_path", return_value="existing-launcher") as pick:
            self.assertEqual(self.ask("en", " H ", False), "existing-launcher")
            pick.assert_called_once()
        self.download.assert_not_called()
        self.build_linux.assert_not_called()


if __name__ == "__main__":
    unittest.main()
