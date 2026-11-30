import importlib.util
import json
from pathlib import Path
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
                patch("ctypes.windll", Mock(kernel32=kernel), create=True):
            self.assertEqual(Translator(_system_locale()).language, "pl-PL")
        kernel.GetUserDefaultLocaleName.assert_not_called()

    def test_shipped_game_ids_and_native_catalogs_cover_all_official_languages(self):
        manifest = json.loads((check_locales.CATALOGS / "catalogs.json").read_text(encoding="utf-8"))
        self.assertEqual(len(manifest), 15)        # (the 13 official ones, Ukrainian and Czech)
        for tag, meta in manifest.items():
            with self.subTest(tag=tag, game=meta["gameLocale"]):
                self.assertEqual(Translator(meta["gameLocale"]).language, tag)
                self.assertEqual(Translator(meta["gameLocale"].lower().replace("_", "-")).language, tag)
        for alias, tag in (("es_MX", "es-419"), ("pt", "pt-BR"),
                           ("fr_CA", "fr-FR"), ("zh_TW", "zh-Hant"), ("zh_CN", "zh-Hans")):
            self.assertEqual(Translator(alias).language, tag)
        issues = []
        folders = {meta["gameLocale"] for meta in manifest.values()}
        folders |= {"pl_com", "ru_community", "ruru_com"}       # (the community translation mod's ids, gameLocales)
        self.assertEqual(check_locales.host_report(manifest, issues), {folder: 34 for folder in folders})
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

    def test_explicit_affirmatives_on_windows_and_linux(self):
        manifest = json.loads((check_locales.CATALOGS / "catalogs.json").read_text(encoding="utf-8"))
        for tag in manifest:
            prompt = Translator(tag).t("launcher.multiplayer.installChoices")
            yes = prompt.split("[Y]", 1)[1].split("/", 1)[0].strip()
            if tag == "en":
                yes = "y" + yes
            answers = ["y", "yes", yes]
            if tag in ("pt-BR", "pt-PT"):
                answers += ["s", "  SIM  "]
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
            for answer in ("n", "no", negative, negative.upper(), f"  {negative.upper()}  ", negative.lower(),
                           "", "   ", "maybe", EOFError()):
                for windows in (True, False):
                    with self.subTest(tag=tag, answer=answer, windows=windows):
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
