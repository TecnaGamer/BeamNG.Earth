"""The two categories are independent and cannot share cached generated content."""
import os as _os, sys as _sys  # (server/ and the repo root, run from anywhere: tools/run_tests.py, unittest)
_sys.path[:0] = [p for p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),
                             _os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))))
                 if p not in _sys.path]
import unittest

from cliffsettings import CliffSettings


class CliffSettingsTests(unittest.TestCase):
    def test_default_is_off(self):
        self.assertFalse(CliffSettings.from_env({}).enabled)

    def test_independent_controls_share_one_opt_in(self):
        keys = set()
        for natural in (False, True):
            for cuts in (False, True):
                saved = dict(naturalCliffs=natural, cliffRoadCuts=cuts)
                settings = CliffSettings.from_env({"BNE_CLIFFS": "1"}, saved)
                self.assertEqual((settings.natural, settings.road_cuts), (natural, cuts))
                self.assertFalse(CliffSettings.from_env({}, saved).enabled)
                keys.add(settings.cache_key)
        self.assertEqual(len(keys), 4)

    def test_legacy_flag_cannot_enable_cliffs(self):
        self.assertFalse(CliffSettings.from_env({"BNE_CLIFF_ROAD_CUTS": "1"}).enabled)

    def test_detail_and_startup_snapshot(self):
        import json
        keys = set()
        for detail in ("low", "medium", "normal", "high", "extreme"):
            env = {"BNE_CLIFFS": "1", "BNGEARTH_START_SETTINGS": json.dumps({"values": {
                "naturalCliffs": False, "cliffRoadCuts": True, "cliffDetail": detail}})}
            settings = CliffSettings.from_env(env)
            self.assertFalse(settings.natural)
            self.assertTrue(settings.road_cuts)
            self.assertEqual(settings.detail, detail)
            keys.add(settings.cache_key)
        self.assertEqual(len(keys), 5)
        low = CliffSettings(True, True, "low").profile
        normal = CliffSettings(True, True).profile
        self.assertLess(low[0], normal[0])
        self.assertGreater(low[2], normal[2])
        self.assertEqual(CliffSettings.from_env({"BNE_CLIFFS": "1"}, {"quality": "ultra"}).detail, "high")
        self.assertEqual(CliffSettings.from_env({"BNE_CLIFFS": "1"}, {"cliffDetail": "invalid"}).detail, "normal")

    def test_restart_snapshot_and_gate(self):
        import os
        import json
        import srvrestart
        from unittest.mock import patch
        import cliffsettings
        saved = dict(naturalCliffs=False, cliffRoadCuts=True, cliffDetail="medium", cliffTextures="4k")
        env = {"BNE_CLIFFS": "1"}
        srvrestart.supervisor_env(env, saved)
        self.assertEqual(CliffSettings.from_env(env), CliffSettings(False, True, "medium", "4k"))
        self.assertNotIn("cliffDetail", srvrestart.view(saved, {}))
        self.assertNotIn("cliffTextures", srvrestart.view(saved, {}))
        self.assertEqual(srvrestart.view(saved, env)["cliffDetail"], "medium")
        self.assertEqual(srvrestart.view(saved, env)["cliffTextures"], "4k")
        with patch.dict(os.environ, env, clear=True), patch.object(cliffsettings, "SETTINGS"):
            cliffsettings.capture_startup()
            self.assertEqual(cliffsettings.SETTINGS, CliffSettings(False, True, "medium", "4k"))
            self.assertEqual(json.loads(os.environ["BNGEARTH_START_SETTINGS"])["values"]["cliffDetail"], "medium")

    def test_disabled_build_does_not_touch_inputs(self):
        import cliffrocks
        class Forbidden:
            def __getattr__(self, name):
                raise AssertionError("disabled cliffs accessed " + name)
        self.assertIsNone(cliffrocks.build(Forbidden(), None, Forbidden(), Forbidden(), settings=CliffSettings()))

    def test_explicit_opt_in(self):
        for value in ("1", "on", "TRUE", " true "):
            self.assertTrue(CliffSettings.from_env({"BNE_CLIFFS": value}).natural)
        for value in ("", "0", "off", "false", "typo"):
            self.assertFalse(CliffSettings.from_env({"BNE_CLIFFS": value}).natural)


class PlanReadsOnceTest(unittest.TestCase):
    """tq259 round 6 own pass: modtextures.plan (install.py's step, before any start) asked the cliff choice twice
    (its own check and clifftextures.source_overrides), each a read of the settings file when nothing was published:
    a save between them could keep the cliff textures of one choice and the pack choice of another. One read now."""

    def test_one_read(self):
        import types
        from unittest import mock
        import experimental
        import modtextures
        reads = []
        entries = {"art/cliff/a.dds": {"source": "cliff/a.png", "format": "BC7", "role": "color"}}
        fake = types.SimpleNamespace(TEXDDS_ID="t")
        with mock.patch.object(modtextures, "native", return_value=fake), \
                mock.patch.object(modtextures, "_sha256_file", return_value="h"), \
                mock.patch.object(experimental, "read_settings",
                                  side_effect=lambda u: reads.append(u) or {"naturalCliffs": True}):
            import cliffsettings
            env = cliffsettings.frozen_env({"BNE_CLIFFS": "1", "BNGE_USER_DIR": "/u"})   # (the start point's read)
            todo = modtextures.plan(entries=entries, env=env)
        self.assertEqual(reads, ["/u"], "the start point's one read; the plan reads nothing (round 7)")
        self.assertEqual(set(todo), {"art/cliff/a.dds"})


class Round7NoImportReadTest(unittest.TestCase):
    """tq259 round 7 (Codex r259f-ecore #2): no import and no first use reads the settings file; the only reader is
    cliffsettings.frozen_env of an explicit start point (the supervisors, earthd's own start, the installer), once."""

    def setUp(self):
        import os
        import sys
        from unittest import mock
        import experimental
        self.reads = []
        self.saved = sys.modules.get("cliffsettings")
        self.patches = [mock.patch.object(experimental, "read_settings",
                                          side_effect=lambda u: self.reads.append(u) or {"naturalCliffs": True,
                                                                                          "cliffTextures": "4k"}),
                        mock.patch.dict(os.environ, {"BNE_CLIFFS": "1", "BNGE_USER_DIR": "/inherited"})]
        for p in self.patches:
            p.start()
        for k in ("BNGEARTH_CLIFF_CHOICES", "BNGEARTH_START_SETTINGS"):
            os.environ.pop(k, None)

    def tearDown(self):
        import sys
        for p in reversed(self.patches):
            p.stop()
        if self.saved is not None:          # (the module every other import holds)
            sys.modules["cliffsettings"] = self.saved

    def cold(self):
        import importlib
        import sys
        sys.modules.pop("cliffsettings", None)
        return importlib.import_module("cliffsettings")

    def test_cold_import_reads_nothing(self):
        cs = self.cold()
        self.assertEqual(self.reads, [], "no read at import")
        self.assertEqual(cs.SETTINGS, cs.CliffSettings.from_env({"BNE_CLIFFS": "1"}, {}), "the defaults")

    def test_cold_plan_reads_nothing(self):
        import types
        from unittest import mock
        import modtextures
        self.cold()
        entries = {"art/cliff/a.dds": {"source": "cliff/a.png", "format": "BC7", "role": "color"}}
        with mock.patch.object(modtextures, "native", return_value=types.SimpleNamespace(TEXDDS_ID="t")), \
                mock.patch.object(modtextures, "_sha256_file", return_value="h"):
            todo = modtextures.plan(entries=entries, env={"BNE_CLIFFS": "1", "BNGE_USER_DIR": "/installer"})
        self.assertEqual(self.reads, [], "no folder opened: the plan takes its caller's frozen choice (r259g F2)")
        self.assertEqual(set(todo), {"art/cliff/a.dds"}, "nothing frozen: the defaults (natural cliffs on)")

    def test_cliff_preparation_reads_nothing(self):
        from unittest import mock
        import cliffstock
        import clifftextures
        import modtextures
        self.cold()
        with mock.patch.object(modtextures, "native"), mock.patch.object(clifftextures, "prepare") as prep, \
                mock.patch.object(cliffstock, "prepare", return_value=None), \
                mock.patch.object(cliffstock, "prepare_ground"), mock.patch.object(cliffstock, "prepare_models"):
            cliffstock.prepare_enabled(None, "/u", env={"BNE_CLIFFS": "1"}, diagnostic=lambda t: None)
        self.assertEqual(self.reads, [])
        self.assertTrue(prep.called, "the defaults: enabled")

    def test_first_uses_read_nothing(self):
        import clifftextures
        cs = self.cold()
        env = {"BNE_CLIFFS": "1", "BNGE_USER_DIR": "/u"}
        self.assertEqual(cs.CliffSettings.from_env(env), cs.CliffSettings.from_env(env, {}))
        cs.CliffSettings.from_env()
        clifftextures.source_overrides({"art/cliff/a.dds": {"source": "cliff/a.png"}}, env)
        cs.capture_startup()            # (earthd passes its start's read; none: the published choice or defaults)
        self.assertEqual(self.reads, [])

    def test_frozen_env_is_the_one_reader(self):
        import json
        cs = self.cold()
        env = {"BNE_CLIFFS": "1", "BNGE_USER_DIR": "/u"}
        got = cs.frozen_env(env)
        self.assertEqual(self.reads, ["/u"], "nothing published: one read of the env's folder")
        self.assertEqual(json.loads(got[cs.CHOICES_ENV])["cliffTextures"], "4k")
        self.assertEqual(cs.frozen_env(got), got, "frozen again: the same, no read")
        cs.frozen_env(env, {"naturalCliffs": False})
        cs.frozen_env(dict(env, BNGEARTH_START_SETTINGS=json.dumps({"values": {}})))
        cs.frozen_env(dict(env, BNGEARTH_CLIFF_CHOICES="not json"))
        off = {"BNGE_USER_DIR": "/u"}
        self.assertIs(cs.frozen_env(off), off, "cliffs off: unchanged")
        self.assertEqual(self.reads, ["/u"])

    def test_installer_freezes_once(self):
        import os
        import sys
        from unittest import mock
        import cliffstock
        import install
        cs = self.cold()
        seen = []

        def plan_like(user_dir, yes, dry, env=None):     # (install_mod: the env it is handed)
            seen.append((env or {}).get(cs.CHOICES_ENV))

        def prep_like(game_dir, user_dir, env=None, diagnostic=None):
            seen.append((env or {}).get(cs.CHOICES_ENV))
        with mock.patch.object(sys, "argv", ["install.py", "--no-venv"]), \
                mock.patch.object(install, "choose_user_dir", return_value="/installer"), \
                mock.patch.object(install, "install_mod", side_effect=plan_like), \
                mock.patch.object(cliffstock, "prepare_enabled", side_effect=prep_like), \
                mock.patch.object(install, "save_config"), mock.patch.object(install, "say"):
            install.main()
        self.assertEqual(self.reads, ["/installer"], "one read per installer run, of its folder")
        self.assertTrue(len(seen) == 2 and all(seen), "both steps are handed the frozen choice")
        self.assertEqual(len(set(seen)), 1)
        self.assertNotIn(cs.CHOICES_ENV, os.environ, "explicit, not this process's environment (r259g F2)")
