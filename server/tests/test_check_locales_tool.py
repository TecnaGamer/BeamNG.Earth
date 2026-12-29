"""tools/check_locales.py offline, on in-memory copies of the shipped catalogs: an English key the code still uses but
that is gone from every catalog fails the check whatever form the code uses it in (a direct t() call, a wrapper such
as i18n.critical or the welcome page's translated(), a settings field name:/desc:, a lookup table's value), an English
key nothing uses still fails, and a translation's placeholders must match English exactly (a stray %s next to the right
named placeholder included). The scanner itself: comments, route names, file names and Vue's static attributes are no
message keys. (Codex r1 finding 7 and P3 on #1484.)

Run: python3 -B server/tests/test_check_locales_tool.py (the quality gate runs it: tools/quality_gate.py MODULES)."""
import copy
import json
import tempfile
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import check_locales as cl  # noqa: E402

WITNESSES = (
    "settings.item.telemetry.name",       # a settings field (name: "...") read through settingText
    "welcome.beamNGEarthCanSendSmall",    # the welcome page's translated("...") wrapper
    "report.upload.privacy",              # Lua i18n.critical('...', nil, fallback)
    "map.cacheMode.imagery",              # a lookup table's value, read through t(table[mode])
)


def shipped():
    manifest = json.loads((cl.CATALOGS / "catalogs.json").read_text(encoding="utf-8"))
    return {tag: json.loads((cl.CATALOGS / (tag + ".json")).read_text(encoding="utf-8")) for tag in manifest}


class MissingEnglishReferences(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalogs = shipped()

    def issues(self, catalogs):
        return cl.report(required="all", catalogs=catalogs)["issues"]

    @staticmethod
    def partial(*tags):
        """catalogs.json with these catalogs marked partial (none of the shipped ones is)."""
        real = cl.read_object

        def read(path, issues):
            got = real(path, issues)
            if Path(path).name == "catalogs.json":
                got = {tag: dict(meta, partial=True) if tag in tags else meta for tag, meta in got.items()}
            return got
        return mock.patch.object(cl, "read_object", read)

    def test_a_partial_catalog_may_lack_messages_and_no_other(self):
        """"partial": true (catalogs.json) is what lets a catalog fall back to English; its other checks stay."""
        with self.partial("uk-UA"):
            self.partial_uk()

    def partial_uk(self):
        catalogs = copy.deepcopy(self.catalogs)
        key = next(k for k in catalogs["uk-UA"] if k in catalogs["de-DE"])
        del catalogs["uk-UA"][key]
        self.assertEqual(self.issues(catalogs), [])
        report = cl.report(required="all", catalogs=catalogs)["locales"]
        self.assertIn(key, report["uk-UA"]["missing"])
        self.assertTrue(report["uk-UA"]["partial"] and not report["de-DE"]["partial"])
        catalogs["uk-UA"][key] = "{nope}"
        self.assertTrue([i for i in self.issues(catalogs) if i.startswith("uk-UA/" + key)])
        del catalogs["de-DE"][key]
        self.assertIn("de-DE: 1 required messages missing", self.issues(catalogs))

    def test_a_complete_catalog_marked_partial_is_named(self):
        catalogs = copy.deepcopy(self.catalogs)
        with self.partial("cs-CZ"):
            issues = self.issues(catalogs)
        self.assertEqual(issues, ["cs-CZ: marked partial in catalogs.json, but complete"])

    def test_two_catalogs_cannot_claim_one_game_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, content in {"en": {"test.a": "A"}, "ru-RU": {"test.a": "A"}, "uk-UA": {"test.a": "A"}, "catalogs": {
                    "en": {"name": "English", "direction": "ltr"},
                    "ru-RU": {"name": "R", "direction": "ltr", "gameLocales": ["ru_community", "../x"]},
                    "uk-UA": {"name": "U", "direction": "ltr", "gameLocales": ["RU_community"]}}}.items():
                (root / (name + ".json")).write_text(json.dumps(content), encoding="utf-8")
            issues = cl.report(root)["issues"]
        self.assertEqual(issues, ["ru-RU: invalid or duplicate gameLocales entry: '../x'",
                                  "uk-UA: invalid or duplicate gameLocales entry: 'RU_community'"])

    def test_the_shipped_catalogs_pass(self):
        self.assertEqual(self.issues(copy.deepcopy(self.catalogs)), [])

    def test_a_used_key_gone_from_every_catalog_fails(self):
        for key in WITNESSES:
            with self.subTest(key=key):
                catalogs = copy.deepcopy(self.catalogs)
                self.assertIn(key, catalogs["en"])
                for entries in catalogs.values():
                    entries.pop(key, None)
                self.assertIn(f"missing English key: {key}", self.issues(catalogs))

    def test_a_whole_namespace_gone_from_every_catalog_fails(self):
        # (Codex r2 finding 7 on #1484 slice a: the namespaces came from English itself, so deleting all four enginePatch.*
        # keys while enginepatches.lua still names them in PURPOSE_KEYS passed; the coverage is computed after deletion)
        for namespace in sorted({key.split(".")[0] for key in self.catalogs["en"]}):
            with self.subTest(namespace=namespace):
                catalogs = copy.deepcopy(self.catalogs)
                deleted = sorted(key for key in catalogs["en"] if key.split(".")[0] == namespace)
                for entries in catalogs.values():
                    for key in deleted:
                        entries.pop(key, None)
                issues = set(self.issues(catalogs))
                self.assertEqual([key for key in deleted if f"missing English key: {key}" not in issues], [])

    def test_an_english_namespace_must_be_listed(self):
        catalogs = copy.deepcopy(self.catalogs)
        for entries in catalogs.values():
            entries["newArea.title"] = "New area"
        self.assertIn("English namespace not in tools/check_locales.py NAMESPACES: newArea", self.issues(catalogs))

    def test_an_unused_key_still_fails(self):
        catalogs = copy.deepcopy(self.catalogs)
        for entries in catalogs.values():
            entries["map.noCodeUsesThis"] = "Nothing shows this"
        self.assertIn("unused English key: map.noCodeUsesThis", self.issues(catalogs))


class KeyLiterals(unittest.TestCase):
    NAMESPACES = {"map", "menu", "report", "restart", "settings"}

    def keys(self, text, suffix):
        return {key for key, _ in cl.key_literals(text, suffix, self.NAMESPACES)}

    def test_lua_forms(self):
        text = "\n".join([
            "local KEYS = { asked = 'restart.phase.asked', ['x'] = \"map.cacheMode.x\" }",
            "wrapped(i18n.critical('report.upload.privacy', nil, M.PRIVACY))",
            "local key = preset and 'map.a.b' or 'map.c.d'",
            "-- a comment naming 'map.inComment' is no use",
            "--[[ nor 'map.inLongComment' ]]",
            "local path = 'report.json'",
            "x = \"a -- b\"; y = 'map.afterAString'",
        ])
        self.assertEqual(self.keys(text, ".lua"), {"restart.phase.asked", "map.cacheMode.x", "report.upload.privacy",
                                                    "map.a.b", "map.c.d", "map.afterAString"})

    def test_js_forms(self):
        text = "\n".join([
            "const cacheModeKeys = { \"imagery\": \"map.cacheMode.imagery\" }",
            "{ id: 'telemetry', name: \"settings.item.telemetry.name\", desc: 'settings.item.telemetry.desc' },",
            "const pairs = [[\"Already on the route\", \"map.stops.duplicate\"]]",
            "export const MENU_ROUTES = new Set([\"menu\", \"menu.others\", \"menu.discover\"])",
            "const SERVERS_ROUTE = \"menu.beammp.servers\"",
            "// t('map.inComment')",
            "/* 'map.inBlockComment' */",
            "t(`map.cacheMode.${mode}`)",
            "stored(\"beamngEarth.map.cacheMode\", \"summary\")",
            "bngApi.engineLua('local l = { title = i18n.t(\"hud.altitude.title\") }')",
            # (Codex r2 finding 7: a translation call inside a template literal's ${...} is still a use)
            "const label = `${t('map.missing')}: ${n > 1 ? t(\"map.many\", { n }) : '}'}`",
        ])
        self.assertEqual(self.keys(text, ".js"), {"map.cacheMode.imagery", "settings.item.telemetry.name",
                                                   "settings.item.telemetry.desc", "map.stops.duplicate",
                                                   "hud.altitude.title", "map.missing", "map.many"})

    def test_a_wrapped_route_list_is_no_key(self):
        # (Codex r2 P3 on #1484 slice a) a *_ROUTES value wrapped onto the following lines
        text = "\n".join([
            "const BROWSER_ROUTES = new Set([",
            "  \"menu.beammp.servers\",",
            "  \"menu.beammp.direct\",",
            "])",
            "const label = t('menu.afterTheList')",
            "const other = \"menu.notARoute\"",
        ])
        self.assertEqual(self.keys(text, ".js"), {"menu.afterTheList", "menu.notARoute"})

    def test_a_key_outside_the_known_namespaces_counts_in_a_translation_call(self):
        text = "t('mapp.typo'); translatedNotice(\"hudd.x\"); other('mapp.notACall')"
        self.assertEqual(self.keys(text, ".js"), {"mapp.typo", "hudd.x"})

    def test_i18n_label_is_a_translation_call(self):
        # (Codex r4 P3) the ImGui label form: its first argument is a key whatever its namespace, so a key under an
        # unknown namespace (a typo) is scanned and then reported missing; other calls named label are no use
        text = "im.Button(i18n.label('buttonz.go', nil, 'Go') .. '###go'); other('buttonz.notACall')"
        self.assertEqual(self.keys(text, ".lua"), {"buttonz.go"})

    def test_vue_template_expressions_only(self):
        text = "\n".join([
            "<template>",
            "  <!-- {{ t('map.inHtmlComment') }} -->",
            "  <div v-if=\"restart.show\" class=\"map.notAKey\" :title=\"t('map.tooltip')\">{{ restart.note }}</div>",
            "  <template v-if=\"x\"><span>{{ criticalText(\"settings.restartWorldServer\", \"Restart\") }}</span></template>",
            "  <p>plain map.text here</p>",
            "</template>",
            "<script setup>",
            "const summary = translated(\"welcome.x\") || 'x'",
            "const label = t('map.fromScript')",
            "</script>",
        ])
        self.assertEqual(self.keys(text, ".vue"), {"map.tooltip", "settings.restartWorldServer", "welcome.x",
                                                    "map.fromScript"})


class Placeholders(unittest.TestCase):
    def test_a_stray_printf_placeholder_next_to_the_named_one_fails(self):
        self.assertNotEqual(cl.validate("Jadę do {destination} %s", "pl-PL"), cl.validate("Going to {destination}", "en"))
        self.assertNotEqual(cl.validate("Jadę do %s", "pl-PL"), cl.validate("Going to {destination}", "en"))
        self.assertNotEqual(cl.validate("{destination}, {destination}", "pl-PL"),
                            cl.validate("Going to {destination}", "en"))
        self.assertEqual(cl.validate("Jadę do {destination}", "pl-PL"), cl.validate("Going to {destination}", "en"))
        self.assertEqual(cl.validate("Unter 15 % Kraftstoff, 20% weniger", "de-DE"), cl.validate("Below 15 %", "en"))
        # (Codex r2 P3: positional and length-modified conversions are placeholders too)
        for stray in ("%ld", "%1$s", "%2$.1f", "%lld", "%zu", "%hhd"):
            self.assertNotEqual(cl.validate("Jadę do {destination} " + stray, "pl-PL"),
                                cl.validate("Going to {destination}", "en"), stray)

    def test_the_report_names_it(self):
        catalogs = shipped()
        self.assertEqual(catalogs["en"]["map.goingTo"], "Going to {destination}")
        catalogs["pl-PL"]["map.goingTo"] = catalogs["pl-PL"]["map.goingTo"] + " %s"
        issues = cl.report(required="all", catalogs=catalogs)["issues"]
        self.assertIn("pl-PL/map.goingTo: type or placeholders differ from English", issues)


if __name__ == "__main__":
    unittest.main()
