"""The settings page's Experimental switches (server/experimental.py, 2026-11-15): the settings file's choices as the
BNE_* build switches in the server's environment (launcher.start_server, start.py), nothing for a switch that is off,
and every switch in the cache keys (revisit.switches_key / code_key, decisions.vkey_doc, the baked packs' meta, the
compute helpers' hello, the decoded elevation mirror)."""
import glob
import json
import os
import re
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
SERVER = HERE.parent
ROOT = SERVER.parent
sys.path.insert(0, str(SERVER))
sys.path.insert(0, str(ROOT))

import budget  # noqa: E402
import cliffsettings  # noqa: E402
import cpupin  # noqa: E402
import experimental  # noqa: E402
import revisit  # noqa: E402

ALL_VARS = sorted({k for _sid, env, _n in experimental.FEATURES for k in env})
BY_ID = {sid: env for sid, env, _n in experimental.FEATURES}
# the default-on switches (tq279, the user 2026-12-04): the plan-neutral three and the weather ones (not switches of
# any key, revisit.NOT_SWITCHES); New puddles (server) stays off (BNE_PUDDLES is keyed)
DEFAULT_ON = ("roadSigns", "expDropRails", "expCliffWalls", "expWinter", "expWetRoads", "expLeafCycle", "expLocalSnow",
              "expLocalRoadState")
DEFAULT_ENV = {"BNE_ROADSIGNS": "on", "BNE_DROP_RAILS": "on", "BNE_CLIFF_WALLS": "on", "BNE_WINTER": "on",
               "BNE_WET_ROADS": "on", "BNE_LEAF_CYCLE": "on", "BNE_LOCAL_WEATHER": "snowfield=om",
               "BNE_ROAD_STATE": "local"}
# the switches a shared reader reads by name (drivefeat's df_settings, revisit.switch_on): no reader line of their own
SHARED_READER = frozenset({"BNE_NODE_MARKINGS", "BNE_ROAD_ENDS", "BNE_CALMING", "BNE_3DMR_LOD"})
# read through a constant (budget.FULL_SPEED_ENV), and how the server runs, not what it builds: FullSpeedTest
FULL_SPEED = frozenset({"BNGE_FULL_SPEED"})
WEATHER = ("expWinter", "expWetRoads", "expLeafCycle", "expLocalSnow", "expLocalRoadState")
WEATHER_ENV = {k: v for sid in WEATHER for k, v in BY_ID[sid].items()}
NEEDS = {sid: needs for sid, _env, needs in experimental.FEATURES}


def env_without(sid):
    """DEFAULT_ENV with sid off: nothing of it nor of a switch that needs it."""
    drop = {k for s, env in BY_ID.items() if s == sid or NEEDS.get(s) == sid for k in env}
    return {k: v for k, v in DEFAULT_ENV.items() if k not in drop}
FIXTURES = ROOT / "mod" / "tests" / "fixtures" / "exp_defaults.json"


def write_settings(folder, d, name="beamngEarth.json"):
    os.makedirs(os.path.join(folder, "settings"), exist_ok=True)
    with open(os.path.join(folder, "settings", name), "w", encoding="utf-8") as f:
        json.dump(d, f)
    return folder


def clean_env():
    """os.environ without any of the switches (patch.dict restores it)."""
    p = mock.patch.dict(os.environ, {})
    p.start()
    for k in ALL_VARS:
        os.environ.pop(k, None)
    return p


def fresh_keys():
    """revisit's per-process keys made again (they are made once a process)."""
    with revisit._lock:
        revisit._switches.clear()
        revisit._code.clear()
    import bakepack
    bakepack._switches.clear()


class ChoiceTest(unittest.TestCase):
    def test_defaults_add_the_default_on_switches(self):
        self.assertEqual(experimental.DEFAULT_ON, frozenset(DEFAULT_ON))
        self.assertEqual(experimental.DEFAULT_ON_SINCE, {sid: 5 for sid in DEFAULT_ON})
        self.assertEqual(experimental.default_env(), DEFAULT_ENV)
        for d in ({}, {"version": 3}, {"version": 5}, {"version": 4, **{sid: False for sid in experimental.IDS}},
                  {"version": 5, **{sid: False for sid in experimental.IDS if sid not in DEFAULT_ON}}):
            self.assertEqual(experimental.env_for(d), DEFAULT_ENV, d)
            self.assertEqual(experimental.chosen(d), list(DEFAULT_ON))
        allOff = {"version": 5, **{sid: False for sid in experimental.IDS}}
        self.assertEqual(experimental.env_for(allOff), {}, "a version-5 file's false: nothing added")
        with tempfile.TemporaryDirectory() as folder:
            env = {"PATH": "x"}
            self.assertEqual(experimental.apply(env, folder), list(DEFAULT_ON), "no settings file: the defaults")
            self.assertEqual(env, {"PATH": "x", **DEFAULT_ENV})
            env = {"PATH": "x"}
            self.assertEqual(experimental.apply(env, None), list(DEFAULT_ON))
            with open(os.path.join(write_settings(folder, {}), "settings", "beamngEarth.json"), "w") as f:
                f.write("{broken")
            env = {"PATH": "x"}
            self.assertEqual(experimental.apply(env, folder), list(DEFAULT_ON), "an unreadable file: the defaults")
            self.assertEqual(env, {"PATH": "x", **DEFAULT_ENV})
            env = {"BNE_DROP_RAILS": "off"}
            experimental.apply_defaults(env)
            self.assertEqual(env, {**DEFAULT_ENV, "BNE_DROP_RAILS": "off"}, "one set by hand kept")

    def test_each_switch(self):
        for sid, want, needs in experimental.FEATURES:
            with self.subTest(sid=sid):
                d = {"version": 5, sid: True}
                if needs:
                    self.assertFalse(set(want) & set(experimental.env_for({**d, needs: False})),
                                     "without the setting it needs: nothing of it")
                    d[needs] = True
                got = experimental.env_for(d)
                for k, v in want.items():
                    self.assertEqual(got.get(k), v)
                self.assertIn(sid, experimental.chosen(d))
                if sid not in DEFAULT_ON:
                    # (the one grammar, r279-flip3 #1: "true" and 1 are a true in both readers; "yes" is no boolean)
                    self.assertIn(sid, experimental.chosen({"version": 5, sid: "true"}))
                    self.assertIn(sid, experimental.chosen({"version": 5, sid: 1}))
                    self.assertEqual(experimental.env_for({"version": 5, sid: "yes"}), DEFAULT_ENV, "not a boolean")

    def test_v5_migration(self):
        # (version 5: the three on by default; an older file's false was the old default, not a choice)
        for sid in DEFAULT_ON:
            with self.subTest(sid=sid):
                for d in ({"version": 4, sid: False}, {"version": 3, sid: False}, {"version": 2, sid: False},
                          {sid: False}, {"version": "x", sid: False}, {"version": 5}, {"version": 5, sid: True},
                          {"version": 6, sid: True}, {"version": 5, sid: "true"}, {"version": 5, sid: "maybe"},
                          {"version": 5, sid: 1}, {"version": 5, sid: None}):
                    self.assertTrue(experimental.value(d, sid), d)
                    self.assertIn(sid, experimental.chosen(d))
                for d in ({"version": 5, sid: False}, {"version": 6, sid: False}, {"version": 5, sid: "false"},
                          {"version": 5, sid: 0}, {"version": 5, sid: 0.0}):
                    self.assertFalse(experimental.value(d, sid), d)
                    self.assertNotIn(sid, experimental.chosen(d))
                    self.assertEqual(experimental.env_for(d), env_without(sid), "off: nothing for it")
        # the version as the mod reads it (tonumber): "5.0" and "5" are 5, true or "x" is 1 (Codex r277 #4)
        # (r279-flip3 #1: ONE grammar, the version a finite number only: any string is 1 in both readers)
        for ver, on in (("5.0", True), ("5", True), (5.0, False), (" 5 ", True), (4.5, True), (True, True),
                        ("x", True), (None, True), (float("nan"), True)):
            self.assertIs(experimental.value({"version": ver, "expDropRails": False}, "expDropRails"), on, ver)
        # per switch (Codex r277 #8): one made default-on later, at version 6, migrates a version-5 file's false; the
        # version-5 group's offs in that file stay
        later = {**experimental.DEFAULT_ON_SINCE, "expRailCurves": 6}
        with mock.patch.object(experimental, "DEFAULT_ON_SINCE", later), \
                mock.patch.object(experimental, "DEFAULT_ON", frozenset(later)):
            d = {"version": 5, "roadSigns": False, "expRailCurves": False}
            self.assertFalse(experimental.value(d, "roadSigns"))
            self.assertTrue(experimental.value(d, "expRailCurves"))
            self.assertFalse(experimental.value({"version": 6, "expRailCurves": False}, "expRailCurves"))
        # the weather group (tq279 commit 2): Winter off in a version-5 file takes its dependants off with it, even
        # set true; a version-4 file's false of each is the old default (on); New puddles (server) stays off
        d = {"version": 5, "expWinter": False, "expLeafCycle": True, "expLocalSnow": True, "expLocalRoadState": True}
        on = experimental.chosen(d)
        for sid in ("expWinter", "expLeafCycle", "expLocalSnow", "expLocalRoadState"):
            self.assertNotIn(sid, on)
        self.assertIn("expWetRoads", on)
        d = {"version": 4, "expWinter": False, "expWetRoads": False, "expLeafCycle": False, "expLocalSnow": False,
             "expLocalRoadState": False, "expPuddlesV2": False}
        self.assertEqual(experimental.env_for(d), DEFAULT_ENV)
        self.assertNotIn("expPuddlesV2", experimental.DEFAULT_ON)
        self.assertNotIn("BNE_PUDDLES", experimental.default_env())
        self.assertEqual(experimental.env_for({"version": 5, "expPuddlesV2": True})["BNE_PUDDLES"], "v2")
        # the other switches as before: a version-4 file's choice kept
        self.assertFalse(experimental.value({"version": 4, "expEntranceFlares": False}, "expEntranceFlares"))
        self.assertTrue(experimental.value({"version": 4, "expEntranceFlares": True}, "expEntranceFlares"))
        self.assertFalse(experimental.value({"version": 5}, "expRailCurves"), "a missing key: off")
        self.assertTrue(experimental.value({"version": 5, "expRailCrossings": "true"}, "expRailCrossings"))  # (one grammar, r279-flip3 #1)

    def test_road_signs_from_version_3(self):
        # (version 2 had the hidden Road signs switch on by default; version 5 has it on by default again)
        for d in ({"version": 2, "roadSigns": True}, {"roadSigns": True}, {"version": 3, "roadSigns": False},
                  {"version": 4, "roadSigns": False}, {"version": 5}):
            self.assertIn("BNE_ROADSIGNS", experimental.env_for(d), d)
        self.assertNotIn("BNE_ROADSIGNS", experimental.env_for({"version": 5, "roadSigns": False}))
        self.assertEqual(experimental.env_for({"version": 2, "expRoadBumps": True}), {**DEFAULT_ENV, "BNE_BUMPS": "1"},
                         "the new switches count in any version")
        self.assertIn("BNE_NL_ROADSIGNS", experimental.env_for({"version": 4, "expNlRoadSigns": True}),
                      "Dutch road signs: road signs on by default now")
        self.assertNotIn("BNE_NL_ROADSIGNS",
                         experimental.env_for({"version": 5, "roadSigns": False, "expNlRoadSigns": True}))

    def test_the_mod_agrees_on_the_shared_fixtures(self):
        # (mod/tests/fixtures/exp_defaults.json: test_settings.lua checks settings.lua M.load on the same files)
        cases = json.loads(FIXTURES.read_text(encoding="utf-8"))["cases"]
        self.assertGreaterEqual(len(cases), 10)
        import srvrestart
        for c in cases:
            with self.subTest(c=c["name"]), tempfile.TemporaryDirectory() as folder:
                if c.get("unreadable"):
                    os.makedirs(os.path.join(folder, "settings"))
                    Path(folder, "settings", "beamngEarth.json").write_text("{broken", encoding="utf-8")
                elif "file" in c:
                    write_settings(folder, c["file"])
                d = experimental.read_settings(folder)
                view = srvrestart.view(d)
                cliffs = cliffsettings.choices(d)
                for sid, want in c["expect"].items():
                    if sid in experimental.IDS:
                        self.assertIs(experimental.value(d, sid), want, sid)
                        self.assertIs(view[sid], want, "srvrestart.view: " + sid)
                        self.assertEqual(sid in experimental.chosen(d), want, sid)
                    elif sid in cliffsettings.KEYS:
                        self.assertEqual(cliffs[sid], want, "cliffsettings.choices: " + sid)
                    else:
                        self.assertEqual(view[sid], want, "srvrestart.view: " + sid)
                self.assertEqual(view["groundSource"], srvrestart.ground_source(d))
                # (the server's own reader of the same settings, cpupin.player_settings, agrees with the view)
                ps = cpupin.player_settings(None, d)
                self.assertEqual(ps.get("cores"), None if view["serverCores"] == "auto" else int(view["serverCores"]))
                self.assertEqual(ps.get("priority", "low"), view["serverPriority"])
                self.assertEqual(ps.get("core_class", "auto"), view["serverCoreClass"])
                self.assertEqual(ps.get("models3dmr", True), view["models3dmr"])
                self.assertEqual(ps.get("lend", True), view["serverBorrowCores"])
                self.assertEqual(cpupin.lends(d), view["serverBorrowCores"])
                self.assertEqual(ps.get("ground_square", "1"), view["groundGrid"])

    def test_saved_value_grammar(self):
        # (the one grammar, experimental.py's comment = settings.lua M.validate / M.fileVersion, Codex r279-flip3 #1)
        for v, want in ((True, True), ("true", True), (1, True), (1.0, True), (False, False), ("false", False),
                        (0, False), (0.0, False), ("yes", None), ("True", None), ("1", None), ("0", None), (2, None),
                        (None, None), ([], None), ({}, None), ("on", None)):
            self.assertIs(experimental.saved_bool(v), want, repr(v))
        for v, want in ((5, 5), (5.0, 5), (4.5, 4.5), (-1, -1), (10 ** 30, 1e30), (10 ** 400, 1), (float("inf"), 1),
                        (float("nan"), 1), ("5", 1), ("5.0", 1), ("0x5", 1), (True, 1), (None, 1), ([5], 1)):
            self.assertEqual(experimental.file_version({"version": v}), want, repr(v))
        self.assertEqual(experimental.file_version({}), 1)
        self.assertEqual(experimental.saved_enum("2", ("1", "2")), "2")
        self.assertIsNone(experimental.saved_enum(2, ("1", "2")))

    def test_env_on_is_each_build_reader(self):
        # (Codex r279-flip3 #2: every reader line of a FEATURES variable in server/ evaluated on probe values; on in
        # experimental.ENV_ON exactly when every reader has it on. A new or changed reader fails here)
        import ast
        import re
        server = ROOT / "server"
        variables = sorted({k for f in experimental.FEATURES for k in f[1]})
        self.assertEqual(set(experimental.env_rules()), set(variables))
        variables = [k for k in variables if k not in SHARED_READER | FULL_SPEED]  # (their own tests: no such line)
        derive = {     # (a reader line whose value is the raw text: the module's own test of it)
            ("snow.py", "_RAW"): lambda r, ns: r in ns["_YES"] or r in ns["PRESETS"],
            ("snowroad.py", "_W"): lambda r, ns: r in ("on", "1", "yes", "true", "real", "light", "heavy", "ice"),
            ("snowfield.py", "PARTS"): lambda r, ns: bool(r & {"snowfield=om", "snowfield"}),
            ("roadshape.py", "MODE"): lambda r, ns: r in ("sheet",),          # (SHEET without PROFILE: the page's value)
            ("lanegraph.py", "MODE"): lambda r, ns: r == "surface",
            ("roadsys.py", "MODE"): lambda r, ns: r == "surface",
            ("osmareas.py", "MODE"): lambda r, ns: r == "on",                 # (FIT: the page's value)
        }
        skip = set()
        readers = {k: [] for k in variables}
        for path in sorted(server.glob("*.py")):
            if path.name in skip or path.name == "experimental.py":
                continue
            lines = path.read_text(encoding="utf-8").splitlines()
            consts = {}
            for ln in lines:
                m = re.match(r"^(_YES|PRESETS) = (\(.*\))\s*$", ln)
                if m:
                    consts[m.group(1)] = ast.literal_eval(m.group(2))
            for i, ln in enumerate(lines):
                for k in variables:
                    if f'os.environ.get("{k}"' not in ln and f"os.environ.get('{k}'" not in ln:
                        continue
                    if path.name == "revisit.py" and "(k, v)" in ln:
                        continue        # (revisit's key name for a value, not a reader)
                    text = ln
                    j = i
                    while text.rstrip().endswith("\\") or text.count("(") > text.count(")"):
                        j += 1
                        text = text.rstrip().rstrip("\\") + " " + lines[j].strip()
                    m = re.match(r"^\s*(?:([A-Za-z_][A-Za-z_0-9]*) = |return |if )(.*?)(?::)?\s*(?:#.*)?$", text)
                    self.assertIsNotNone(m, f"{path.name}:{i + 1}: a reader line this test cannot read: {ln}")
                    readers[k].append((path.name, m.group(1), m.group(2), consts, i + 1))
        for k in variables:
            self.assertTrue(readers[k], f"{k}: no reader in server/")
        probes = ["", "on", "ON", " on ", "1", "true", "True", "yes", "real", "local", "off", "0", "false", "no", "v2",
                  "vanilla", "sheet", "surface", "profile", "shadow", "audit", "snowfield", "snowfield=om",
                  "snowfield=om,x", "light", "ice", "0.015", "2", "-1", "x"]
        for k in variables:
            for p in probes + [None]:
                for hrdem in (None, "0"):
                    env = {} if p is None else {k: p}
                    if hrdem is not None:
                        env["BNE_HRDEM"] = hrdem
                    fake_os = type("FakeOs", (), {"environ": env})
                    results = []
                    for name, var, expr, consts, line in readers[k]:
                        ns = {"os": fake_os, "_YES": consts.get("_YES", ()), "PRESETS": consts.get("PRESETS", ()),
                              "HRDEM": env.get("BNE_HRDEM", "1") != "0", "PROFILE_BUILT": True,
                              "roadshape": type("Rs", (), {"SURFACE_PROFILE": False})}
                        try:
                            r = eval(expr, ns)      # noqa: S307 (our own source, the test's probe environment)
                        except ValueError:
                            r = "raises"            # (float("on"): the server stops at its start)
                        if r != "raises" and (name, var) in derive:
                            r = derive[(name, var)](r, ns)
                        elif isinstance(r, float):
                            r = r != 0              # (bumps.SCALE, grading.DIRT_ROUGH / DIRT_BANK_M: on when not 0)
                        elif r != "raises" and not isinstance(r, bool):
                            self.fail(f"{name}:{line}: {var} is not a boolean (add its test to derive)")
                        results.append(r)
                    if "raises" in results:
                        continue
                    with self.subTest(k=k, p=p, hrdem=hrdem):
                        self.assertEqual(experimental.env_on(env, k), all(results),
                                         f"{k}={p!r}: readers {[(r[0], r[4]) for r in readers[k]]} say {results}")

    def test_hand_set_variable_kept(self):
        with tempfile.TemporaryDirectory() as folder:
            write_settings(folder, {"version": 3, "expRoadBumps": True, "expRailCollide": True})
            env = {"BNE_BUMPS": "2.5"}
            self.assertEqual(experimental.apply(env, folder), ["roadSigns", "expDropRails", "expRoadBumps",
                                                              "expCliffWalls", "expRailCollide", *WEATHER])
            self.assertEqual(env, {**DEFAULT_ENV, "BNE_BUMPS": "2.5", "BNE_RAIL_COLLIDE": "on"})

    def test_lower_case_file_name(self):
        # (the game writes its file names in lower case on Linux: cpupin.player_settings reads both)
        with tempfile.TemporaryDirectory() as folder:
            write_settings(folder, {"version": 3, "expCatenary": True}, name="beamngearth.json")
            if not os.path.exists(os.path.join(folder, "settings", "beamngEarth.json")):    # (a case-sensitive disk)
                self.assertEqual(experimental.env_for(experimental.read_settings(folder)), {**DEFAULT_ENV, "BNE_CATENARY": "1"})

    def test_every_variable_is_read_by_the_server(self):
        src = "".join(Path(p).read_text(encoding="utf-8", errors="replace")
                      for p in glob.glob(str(SERVER / "*.py")) if not p.endswith("experimental.py"))
        for k in sorted(set(ALL_VARS) - SHARED_READER - FULL_SPEED):     # (SharedReaderTest, FullSpeedTest)
            self.assertRegex(src, r"environ\.get\(\s*['\"]" + re.escape(k) + r"['\"]", k)

    def test_the_mod_has_each_setting_off_by_default(self):
        lua = (ROOT / "mod/beamng_earth/lua/ge/extensions/beamngEarth/settings.lua").read_text(encoding="utf-8")
        js = (ROOT / "mod/beamng_earth/ui/ui-vue/mods/beamngEarth/earthSettingsStore.js").read_text(encoding="utf-8")
        order = re.search(r"M\.ORDER = \{(.*?)\}", lua, re.S).group(1)
        for sid in experimental.IDS:
            with self.subTest(sid=sid):
                on = "true" if sid in experimental.DEFAULT_ON else "false"
                self.assertRegex(lua, r"\n  " + sid + r" = \{ kind = 'bool', default = " + on + ",")
                self.assertIn(f"'{sid}'", order)
                self.assertRegex(js, r'\{ id: "' + sid + r'", type: "bool", default: ' + on + ",")
        # (the mod's version-5 migration: the same ids as the server's DEFAULT_ON)
        ids = re.search(r"\nM\.DEFAULT_ON = \{(.*?)\}", lua, re.S).group(1)
        self.assertEqual({k: int(v) for k, v in re.findall(r"(\w+) = (\d+)", ids)}, experimental.DEFAULT_ON_SINCE)
        # (3: road signs a real switch; 4: the generated ground the default, srvrestart.GROUND_SOURCE_SINCE;
        # 5: the default-on switches, experimental.DEFAULT_ON_SINCE)
        self.assertRegex(lua, r"M\.VERSION = 5\b")
        self.assertEqual(experimental.SINCE_VERSION["roadSigns"], 3)
        import srvrestart
        self.assertEqual(srvrestart.GROUND_SOURCE_SINCE, 4)


class SharedReaderTest(unittest.TestCase):
    """The switches of SHARED_READER: the mapped road features and the models' detail levels (native since 751)."""
    WANT = {"expNodeMarkings": "BNE_NODE_MARKINGS", "expRoadEnds": "BNE_ROAD_ENDS", "expCalming": "BNE_CALMING",
            "expModelLod": "BNE_3DMR_LOD"}
    PROBES = (None, "", "on", "ON", " on ", "1", "true", "True", "yes", "off", "0", "false", "no", "2", "x")

    def test_the_rows(self):
        rows = [f for f in experimental.FEATURES if f[0] in self.WANT]
        self.assertEqual({sid: env for sid, env, _n in rows}, {s: {k: "on"} for s, k in self.WANT.items()})
        self.assertEqual(SHARED_READER, set(self.WANT.values()))
        for sid, _env, needs in rows:
            self.assertIsNone(needs)
            self.assertNotIn(sid, experimental.DEFAULT_ON)
            self.assertNotIn(sid, experimental.SINCE_VERSION)
            self.assertNotIn(sid, experimental.NEEDS.values())

    def test_off_is_as_without_them(self):
        for d in ({}, {"version": 5}, {"version": 5, "expPitches": True}):
            for off in ({}, {sid: False for sid in self.WANT}, {sid: "yes" for sid in self.WANT}):
                with self.subTest(d=d, off=off):
                    f = {**d, **off}
                    self.assertEqual(experimental.env_for(f), experimental.env_for(d))
                    self.assertEqual(experimental.chosen(f), experimental.chosen(d))
                    env, want = {"PATH": "x"}, {"PATH": "x"}
                    self.assertEqual(experimental.apply(env, None, d=f), experimental.apply(want, None, d=d))
                    self.assertEqual(env, want)
                    self.assertFalse(SHARED_READER & set(env))

    def test_on_is_the_variable_on(self):
        for sid, k in self.WANT.items():
            for saved in (True, "true", 1):
                with self.subTest(sid=sid, saved=saved):
                    env, d = {}, {"version": 5, sid: saved}
                    self.assertEqual(experimental.apply(env, None, d=d)[-1], sid)
                    self.assertEqual(env, {**DEFAULT_ENV, k: "on"})
                    self.assertEqual(experimental.env_for(d), env)
                    self.assertEqual(experimental.chosen(d)[-1], sid)
                    self.assertTrue(experimental.settings_view(d)[sid])
                    self.assertTrue(experimental.env_view(env)[sid])
                    self.assertTrue(experimental.env_effective(env, sid))
                    self.assertEqual(experimental.fixed(d, env, {}), [])

    def test_set_by_hand_wins(self):
        for sid, k in self.WANT.items():
            for hand, on in (("off", False), ("", False), ("1", True)):
                for saved in (True, False):
                    with self.subTest(sid=sid, hand=hand, saved=saved):
                        env, d = {k: hand}, {"version": 5, sid: saved}
                        ids = experimental.apply(env, None, d=d)
                        self.assertEqual(env[k], hand)
                        self.assertEqual(sid in ids, on and saved)
                        self.assertIs(experimental.env_value(env, sid), on)
                        self.assertIs(experimental.env_view(env)[sid], on)
                        self.assertIn(sid, experimental.fixed(d, env, {k: hand}))

    def test_read_as_the_build_reads_them(self):
        import drivefeat
        for k in self.WANT.values():
            for p in self.PROBES:
                with self.subTest(k=k, p=p):
                    env = {} if p is None else {k: p}
                    if k == "BNE_3DMR_LOD":
                        with mock.patch.dict(os.environ, env):
                            if p is None:
                                os.environ.pop(k, None)
                            want = revisit.switch_on(k)
                    else:
                        cx = types.ModuleType("cx")
                        cx.os, cx.SWITCHES = types.SimpleNamespace(environ=env), drivefeat.SWITCHES
                        want = drivefeat._df_native().df_settings(cx)[drivefeat.SWITCHES.index(k)]
                    self.assertIs(experimental.env_on(env, k), want)


class FullSpeedTest(unittest.TestCase):
    """expFullSpeed, Windows only: BNGE_FULL_SPEED=1 in the server's environment, off by default."""
    SID, VAR = "expFullSpeed", "BNGE_FULL_SPEED"

    def setUp(self):
        self.addCleanup(clean_env().stop)

    def test_the_row(self):
        rows = {sid: (env, needs) for sid, env, needs in experimental.FEATURES}
        self.assertEqual(rows[self.SID], ({self.VAR: "1"}, None))
        self.assertEqual(budget.FULL_SPEED_ENV, self.VAR)
        self.assertNotIn(self.SID, experimental.DEFAULT_ON)
        self.assertNotIn(self.SID, experimental.SINCE_VERSION)

    def test_off_adds_nothing(self):
        for d in ({}, {"version": 5}, {"version": 5, self.SID: False}, {"version": 5, self.SID: "yes"}):
            with self.subTest(d=d):
                env = {}
                self.assertNotIn(self.SID, experimental.apply(env, None, d=d))
                self.assertEqual(env, DEFAULT_ENV)

    def test_on_and_set_by_hand(self):
        env, d = {}, {"version": 5, self.SID: True}
        self.assertIn(self.SID, experimental.apply(env, None, d=d))
        self.assertEqual(env, {**DEFAULT_ENV, self.VAR: "1"})
        self.assertTrue(experimental.env_view(env)[self.SID])
        self.assertEqual(experimental.fixed(d, env, {}), [])
        for hand, on in (("0", False), ("off", False), ("", False), ("on", True)):
            for saved in (True, False):
                with self.subTest(hand=hand, saved=saved):
                    env, d = {self.VAR: hand}, {"version": 5, self.SID: saved}
                    self.assertEqual(self.SID in experimental.apply(env, None, d=d), on and saved)
                    self.assertEqual(env[self.VAR], hand)
                    self.assertIs(experimental.env_view(env)[self.SID], on)
                    self.assertIn(self.SID, experimental.fixed(d, env, {self.VAR: hand}))

    def test_read_as_the_server_reads_it_and_only_on_windows(self):
        for p in (None, "", "1", "on", "ON", " on ", "true", "True", "yes", "off", "0", "false", "no", "2", "x"):
            env = {} if p is None else {self.VAR: p}
            with self.subTest(p=p), mock.patch.dict(os.environ, env), \
                    mock.patch("ctypes.WinDLL", side_effect=OSError, create=True):      # (no call into Windows)
                with mock.patch.object(sys, "platform", "win32"):
                    asked = budget.full_speed() is not None
                with mock.patch.object(sys, "platform", "linux"):
                    self.assertIsNone(budget.full_speed())
                self.assertIs(experimental.env_on(env, self.VAR), asked)


class KeysTest(unittest.TestCase):
    """Every switch that changes output is in the keys of what is kept: the revisit cache's (code_key, the format
    markers' switches_key), the shared decision archives' (vkey_doc), the baked packs' (meta), the helpers' hello."""

    def setUp(self):
        self.addCleanup(fresh_keys)
        self.addCleanup(clean_env().stop)
        fresh_keys()

    def keys(self, env):
        with mock.patch.dict(os.environ, env):
            fresh_keys()
            return revisit.switches_key()

    def test_each_switch_changes_the_keys(self):
        unset = self.keys({})
        base = self.keys(experimental.env_for({}))
        self.assertEqual(base, self.keys(DEFAULT_ENV), "the default: the default-on switches' on-values")
        seen = {base, unset}
        for sid, env, needs in experimental.FEATURES:
            with self.subTest(sid=sid):
                if sid in experimental.DEFAULT_ON:
                    # (on: the old opt-in's keys; off in a version-5 file: nothing written for it, the old default's)
                    off = self.keys(experimental.env_for({"version": 5, sid: False}))
                    if set(env) <= set(revisit.NOT_SWITCHES):
                        # (the weather ones: no build switch at all, so on or off the same keys)
                        self.assertEqual(off, base, "not a key")
                        continue
                    self.assertNotEqual(off, base)
                    self.assertEqual(off, self.keys({k: v for k, v in DEFAULT_ENV.items() if k not in env}))
                    self.assertNotIn(off, seen, "each its own key")
                    seen.add(off)
                    continue
                got = self.keys(experimental.env_for({"version": 5, sid: True, **({needs: True} if needs else {})}))
                if all(k in revisit.NOT_SWITCHES or k in FULL_SPEED for k in env):
                    # (an older version shown while this one builds: what is kept is this version's either way)
                    # (winter: a live snowstate message only, snow.py; W2's snow is keyed by its specs, snowcover.key_parts)
                    self.assertIn(sid, ("expStaleRevisit", "expWinter", "expWetRoads", "expLeafCycle", "expLocalSnow",
                                          "expLocalRoadState", "expModelLod", "expFullSpeed"))
                    # (the models' detail levels: in the road tiles' own keys, threedmr.lod_cache_parts)
                    self.assertEqual(got, base, "not a key")
                else:
                    self.assertNotEqual(got, base)
                    if not needs:
                        self.assertNotIn(got, seen, "each its own key")
                    seen.add(got)
        self.assertEqual(self.keys(experimental.env_for({})), base, "back to the defaults: the default keys")

    def test_code_key_and_format_markers(self):
        with mock.patch.dict(os.environ, {}):
            fresh_keys()
            code0, mark0 = revisit.code_key(), revisit.format_marker("plans", "x")
        with mock.patch.dict(os.environ, experimental.env_for({"expTunnelLids": True})):
            fresh_keys()
            code1, mark1 = revisit.code_key(), revisit.format_marker("plans", "x")
        self.assertNotEqual(code0, code1, "the road tiles, skins, blocks (blockcache: code_key)")
        self.assertNotEqual(mark0, mark1, "the plans and cell facts (format_key)")

    def test_decision_archives_only_with_the_defaults(self):
        import decisions
        versions = {"overture": "r1"}
        with mock.patch.dict(os.environ, {}):
            fresh_keys()
            v0 = decisions.vkey(dict(versions))
        with mock.patch.dict(os.environ, experimental.env_for({"expRoadBumps": True})):
            fresh_keys()
            doc = decisions.vkey_doc(dict(versions))
            v1 = decisions.vkey(dict(versions))
            self.assertEqual(doc["switches"], revisit.plans_switches_key())
        self.assertNotEqual(v0[0], v1[0], "a player with a switch on never reads the archives built with the defaults")
        # (... unless the switch changes no plan and no fact: revisit.PLAN_NEUTRAL, tests/test_plan_neutral.py)
        with mock.patch.dict(os.environ, experimental.env_for({"expCatenary": True})):
            fresh_keys()
            self.assertIn("BNE_CATENARY", revisit.PLAN_NEUTRAL)
            self.assertEqual(decisions.vkey(dict(versions))[0], v0[0])
        # the default-on switches (tq279) are plan-neutral: the archives' key of a default player (the launcher's
        # default_env) and of the builder (build_decisions.player_env) is the unset one's, the archives' of 1.10
        # (the weather ones are no build switch at all, NOT_SWITCHES; BNE_PUDDLES is keyed, so New puddles (server)
        # is not default-on)
        for var in DEFAULT_ENV:
            self.assertTrue(var in revisit.PLAN_NEUTRAL or var in revisit.NOT_SWITCHES, var)
        self.assertNotIn("BNE_PUDDLES", revisit.PLAN_NEUTRAL)
        self.assertNotIn("BNE_PUDDLES", revisit.NOT_SWITCHES)
        with mock.patch.dict(os.environ, {}):
            fresh_keys()
            p0 = revisit.plans_switches_key()
        with mock.patch.dict(os.environ, experimental.default_env()):
            fresh_keys()
            self.assertEqual(decisions.vkey(dict(versions))[0], v0[0])
            self.assertEqual(revisit.plans_switches_key(), p0, "the plans' and facts' keys unchanged")

    def test_baked_packs_need_the_same_switches(self):
        import bakepack

        class MD:
            def versions(self):
                return {"overture": "r1"}
        with mock.patch.dict(os.environ, {}):
            fresh_keys()
            e0 = bakepack._expect_for(MD(), "w1s1")
        with mock.patch.dict(os.environ, experimental.env_for({"expGradeGuard": True})):
            fresh_keys()
            e1 = bakepack._expect_for(MD(), "w1s1")
        self.assertIn("switches", e0)
        self.assertNotEqual(e0["switches"], e1["switches"])
        pack = types.SimpleNamespace(meta=dict(e0))
        self.assertTrue(bakepack._matches(pack, e0))
        self.assertFalse(bakepack._matches(pack, e1), "a pack made with the defaults: not for a player with a switch on")
        old = types.SimpleNamespace(meta={k: v for k, v in e0.items() if k != "switches"})
        self.assertFalse(bakepack._matches(old, e0), "a pack from before the switches were in its meta: not read")
        # (the BeamMP helper and bake_area make theirs with Hong Kong's data off, the cells it changes never shared,
        # and without the bridge profile earthd writes: the same switches as a player's default server)
        with mock.patch.dict(os.environ, {"BNE_ROADZ_HK": "off", "BNE_HKDTM": "off", "BNE_BRIDGE_PROFILE": "curve"}):
            fresh_keys()
            self.assertEqual(bakepack._expect_for(MD(), "w1s1")["switches"], e0["switches"])

    def test_decoded_elevation_mirror(self):
        import dem

        def path(lidarbc=None, near=False):
            d = dem.Dem.__new__(dem.Dem)
            d.cache_dir, d.hkdtm, d.lidarbc, d.hrdem_near = "/c", None, lidarbc, near
            d.cdn_release = None
            return d._mirror_path((15, 5000, 11000))
        base = path()
        self.assertIn(os.sep + "g1" + os.sep, base, "off: the mirror's tiles as before")
        self.assertNotEqual(path(lidarbc=object()), base, "BNE_LIDARBC's tiles apart")
        self.assertNotEqual(path(near=True), base, "BNE_HRDEM_NEAR's tiles apart")
        self.assertNotEqual(path(lidarbc=object()), path(near=True))


class WiringTest(unittest.TestCase):
    """The launcher and start.py start the server with the switches in its environment."""

    def setUp(self):
        self.addCleanup(clean_env().stop)

    def test_launcher_start_server(self):
        import launcher
        for d, want in (({}, DEFAULT_ENV),
                        ({"version": 5, "roadSigns": False, "expDropRails": False, "expCliffWalls": False},
                         WEATHER_ENV),
                        ({"version": 3, "roadSigns": True, "expEuScenery": True},
                         {**DEFAULT_ENV, "BNE_EU_ROAD_DETAILS": "on", "BNE_FR_ROADS": "on", "BNE_FR_HOUSES": "on"})):
            with self.subTest(d=d), tempfile.TemporaryDirectory() as folder:
                write_settings(folder, d)
                with mock.patch.object(launcher.subprocess, "Popen", return_value=mock.Mock()) as popen, \
                        mock.patch.object(launcher.threading, "Thread"), \
                        mock.patch.object(launcher, "say"):
                    launcher.start_server(folder, [], os.path.join(folder, "server.log"))
                env = popen.call_args.kwargs["env"]
                got = {k: v for k, v in env.items() if k in ALL_VARS}
                self.assertEqual(got, want)
                self.assertEqual({k for k in env if k.startswith("BNE_")} - set(want),
                                 {k for k in os.environ if k.startswith("BNE_")}, "nothing else added")

    def test_launcher_failed_read_gives_the_defaults(self):
        import launcher
        env = {}
        with mock.patch.object(experimental, "apply", side_effect=RuntimeError("x")), \
                mock.patch.object(launcher, "say"):
            self.assertEqual(launcher.experimental_env(None, env), list(DEFAULT_ON))
        self.assertEqual(env, DEFAULT_ENV)

    def test_start_py(self):
        import start
        with tempfile.TemporaryDirectory() as folder:
            write_settings(folder, {"version": 5, "expAiTunnels": True, "roadSigns": False, "expDropRails": False,
                                    "expCliffWalls": False})
            env = {}
            self.assertEqual(start.experimental_env(folder, env), ["expAiTunnels", *WEATHER])
            self.assertEqual(env, {"BNE_AI_TUNNELS": "on", **WEATHER_ENV})
            env = {}
            self.assertEqual(start.experimental_env(os.path.join(folder, "none"), env), list(DEFAULT_ON))
            self.assertEqual(env, DEFAULT_ENV)

    def test_entry_points_without_a_settings_file_agree(self):
        # (the decision builder, the BeamMP helper and bake_area plan for default players without a settings file:
        # the same switches as a default player's launcher; tests, gates and the corpus leave them off)
        sys.path.insert(0, str(ROOT / "tools"))
        import build_decisions
        with mock.patch.dict(os.environ, {"BNE_SOMETHING": "on"}):
            build_decisions.player_env()
            got = {k: v for k, v in os.environ.items() if k in ALL_VARS}
        self.assertEqual(got, DEFAULT_ENV)
        for path in (SERVER / "sharehelper.py", ROOT / "tools" / "bake_area.py"):
            with self.subTest(path=path.name):
                # (r279-flip3 #5: at the run's start, prepare_env() the first line of run() / main(), before its
                # planning imports and the pool; importing the module changes no BNE_* variable)
                src = path.read_text(encoding="utf-8")
                body = src.split("\ndef run(a):\n" if path.name == "sharehelper.py" else "\ndef main():\n")[1]
                self.assertTrue(body.lstrip().startswith("prepare_env()"), path.name)
                import subprocess
                code = ("import os, sys; sys.path[:0] = [%r, %r]; b = {k: v for k, v in os.environ.items() if "
                        "k.startswith('BNE_')}; import %s; a = {k: v for k, v in os.environ.items() if "
                        "k.startswith('BNE_')}; sys.exit(0 if a == b else 1)") % (str(SERVER), str(ROOT / "tools"),
                                                                                path.stem)
                env = {k: v for k, v in os.environ.items() if not k.startswith("BNE_")}
                self.assertEqual(subprocess.run([sys.executable, "-c", code], env=env).returncode, 0, path.name)
                mod = __import__(path.stem)
                got = mod.prepare_env({"BNE_ROADSIGNS": "off"})
                self.assertEqual(got, {**DEFAULT_ENV, "BNE_ROADSIGNS": "off", "BNE_ROADZ_HK": "off",
                                       "BNE_HKDTM": "off", "BNE_ROADZ_TLM": "off"}, "hand-set kept")


if __name__ == "__main__":
    unittest.main()
