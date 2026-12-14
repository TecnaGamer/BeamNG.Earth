import ctypes
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from localization import Translator, configure, _system_locale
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
        self.assertEqual(len(manifest), 13)
        for tag, meta in manifest.items():
            with self.subTest(tag=tag, game=meta["gameLocale"]):
                self.assertEqual(Translator(meta["gameLocale"]).language, tag)
                self.assertEqual(Translator(meta["gameLocale"].lower().replace("_", "-")).language, tag)
        for alias, tag in (("es_MX", "es-419"), ("pt", "pt-BR"),
                           ("fr_CA", "fr-FR"), ("zh_TW", "zh-Hant"), ("zh_CN", "zh-Hans")):
            self.assertEqual(Translator(alias).language, tag)
        issues = []
        self.assertEqual(check_locales.host_report(manifest, issues),
                         {meta["gameLocale"]: 34 for meta in manifest.values()})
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
