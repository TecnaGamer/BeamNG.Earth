"""cpupin: the core split and the loading boost's CPU sets."""
import io
import os
import tempfile
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import cpupin  # noqa: E402
_REAL_READ_SYS = cpupin._read_sys       # (setUpModule replaces it; the round 4 tests read through it, open faked)
_REAL_WIN_CORE_CLASSES = cpupin._win_core_classes   # (likewise; the round 5 tests call it with kernel32 faked)

CORES = [((0, c), [c, c + 8]) for c in range(8)]     # 8 cores, 16 CPUs, siblings c and c + 8
_PATCHES = []


def setUpModule():
    # no test reads this machine's /sys or kernel32 for the core classes: one class unless a test gives its own reader
    for p in (mock.patch.object(cpupin, "_read_sys", return_value=None),
              mock.patch.object(cpupin, "_win_core_classes", return_value=[])):
        p.start()
        _PATCHES.append(p)


def tearDownModule():
    while _PATCHES:
        _PATCHES.pop().stop()


def fake_siblings(usable=None):
    return [(k, c) for k, c in CORES if usable is None or set(c) <= set(usable)]


class BoostTest(unittest.TestCase):
    def test_split_and_boost(self):
        with mock.patch.object(cpupin, "_siblings", side_effect=fake_siblings):
            server, game = cpupin.split()
            self.assertEqual(server, {6, 7, 14, 15})
            b = cpupin.boosted(server, game)
        self.assertTrue(server < b)
        self.assertEqual(b - server, {3, 4, 5, 11, 12, 13})     # the game's last three of six cores, both siblings
        self.assertLessEqual(len(b & game), len(game) // 2)

    def test_boost_from_a_pinned_process(self):
        # the server calls boosted() after pinning itself to its own CPUs: the game's are still found
        with mock.patch.object(cpupin, "_siblings", side_effect=fake_siblings), \
                mock.patch.object(cpupin.os, "sched_getaffinity", return_value={6, 7, 14, 15}, create=True):
            self.assertEqual(cpupin.boosted({6, 7, 14, 15}, {0, 1, 2, 3, 4, 5, 8, 9, 10, 11, 12, 13}),
                             {3, 4, 5, 6, 7, 11, 12, 13, 14, 15})

    def test_full_split_after_a_teleport(self):
        # the settings page's teleportPriority: the server on every CPU, the game on its first two cores alone
        with mock.patch.object(cpupin, "_siblings", side_effect=fake_siblings):
            server, game = cpupin.split()
            full = cpupin.full_split(server, game)
        self.assertEqual(full[0], server | game)
        self.assertEqual(full[1], {0, 1, 8, 9})
        with mock.patch.object(cpupin, "_siblings", side_effect=fake_siblings):
            self.assertIsNone(cpupin.full_split({6, 14}, {0, 1, 8, 9}), "no cores to take from a two-core game")
        self.assertIsNone(cpupin.full_split(None, {1, 2}))

    def test_teleport_priority_setting_read(self):
        import json
        import tempfile
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "settings"))
        with open(os.path.join(d, "settings", "beamngEarth.json"), "w") as f:
            json.dump({"teleportPriority": True}, f)
        self.assertTrue(cpupin.player_settings(d).get("teleport_full"))
        with open(os.path.join(d, "settings", "beamngEarth.json"), "w") as f:
            json.dump({"teleportPriority": False}, f)
        self.assertFalse(cpupin.player_settings(d).get("teleport_full"))

    def test_native_threads(self):
        # the native kernels' cap: none of its own on 8 cores (the CPU set caps them), one per physical server core on 4
        with mock.patch.object(cpupin, "_siblings", side_effect=fake_siblings):
            server, _game = cpupin.split()
            self.assertIsNone(cpupin.native_threads(server))
        deck = [((0, c), [c, c + 4]) for c in range(4)]

        def deck_siblings(usable=None):
            return [(k, c) for k, c in deck if usable is None or set(c) <= set(usable)]
        with mock.patch.object(cpupin, "_siblings", side_effect=deck_siblings):
            server, _game = cpupin.split(0.5)
            self.assertEqual(server, {2, 3, 6, 7})
            self.assertEqual(cpupin.native_threads(server), 2)
            self.assertIsNone(cpupin.native_threads(None), "not split: no cap of its own")

    def test_nothing_to_lend(self):
        self.assertIsNone(cpupin.boosted(None, {1, 2}))
        self.assertIsNone(cpupin.boosted({1}, set()))

    @unittest.skipUnless(hasattr(os, "sched_getaffinity"), "Linux")
    def test_pin_tree_keeps_this_process(self):
        cpus = os.sched_getaffinity(0)
        self.assertGreaterEqual(cpupin.pin_tree(cpus), 1)
        self.assertEqual(os.sched_getaffinity(0), cpus)

    def test_pin_tree_windows_active_children(self):
        with mock.patch.object(cpupin, "WIN", True), \
                mock.patch.object(cpupin, "_win_set", return_value=1), \
                mock.patch.object(cpupin, "_win_processes") as mock_snap:
            n = cpupin.pin_tree({0, 1})
            self.assertGreaterEqual(n, 1)
            mock_snap.assert_not_called()


class WindowsSplitTest(unittest.TestCase):
    """KyzoFox 1.5.56: the split on Windows, from the cores' processor masks (an i5-11400H: 6 cores, 12 threads)."""

    def setUp(self):
        self.masks = [0b11 << (2 * i) for i in range(6)]
        self.old = cpupin._siblings
        cores = cpupin.cores_from_masks(self.masks, list(range(12)))
        cpupin._siblings = lambda usable=None: (cores if usable is None else
                                                cpupin.cores_from_masks(self.masks, usable))

    def tearDown(self):
        cpupin._siblings = self.old
        os.environ.pop("BNGE_SERVER_CORES", None)

    def test_cores_from_masks(self):
        cores = cpupin.cores_from_masks(self.masks, list(range(12)))
        self.assertEqual([c for _k, c in cores], [[0, 1], [2, 3], [4, 5], [6, 7], [8, 9], [10, 11]])
        # a process limited to some CPUs sees only those
        self.assertEqual([c for _k, c in cpupin.cores_from_masks(self.masks, [0, 1, 2])], [[0, 1], [2]])

    def test_two_cores_for_the_server_four_for_the_game(self):
        server, game = cpupin.split()
        self.assertEqual(server, {8, 9, 10, 11})
        self.assertEqual(game, set(range(8)))

    def test_server_cores_setting(self):
        os.environ["BNGE_SERVER_CORES"] = "1"
        self.assertEqual(cpupin.split()[0], {10, 11})
        os.environ["BNGE_SERVER_CORES"] = "5"           # never more than half
        self.assertEqual(len(cpupin.split()[0]), 6)
        os.environ["BNGE_SERVER_CORES"] = "x"
        self.assertEqual(cpupin.split()[0], {8, 9, 10, 11})

    def test_mask(self):
        self.assertEqual(cpupin._mask({8, 9, 10, 11}), 0xF00)
        self.assertEqual(cpupin._bits(0xF00), [8, 9, 10, 11])


class PlayerSettingsTest(unittest.TestCase):
    """The settings page's Performance section (GitHub #529): the server's cores and priority from the mod's settings
    file in the game's user folder, where nothing was set by hand."""

    def write(self, d, name="beamngEarth.json"):
        import json
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        os.makedirs(os.path.join(tmp.name, "settings"))
        with open(os.path.join(tmp.name, "settings", name), "w", encoding="utf-8") as f:
            json.dump(d, f)
        return tmp.name

    def test_choices_read(self):
        self.assertEqual(cpupin.player_settings(self.write({"serverCores": "2", "serverPriority": "normal"})),
                         {"cores": 2, "priority": "normal"})
        # (Linux: the game writes its file names in lower case)
        self.assertEqual(cpupin.player_settings(self.write({"serverCores": "3"}, "beamngearth.json")), {"cores": 3})
        for d in ({}, {"serverCores": "auto", "serverPriority": "low"}, {"serverCores": "99", "serverPriority": 1},
                  {"serverCores": None}, ["not", "a", "dict"]):
            with self.subTest(d=d):
                self.assertEqual(cpupin.player_settings(self.write(d)), {}, "the defaults")
        self.assertEqual(cpupin.player_settings(None), {})
        self.assertEqual(cpupin.player_settings("/nonexistent/user/dir"), {}, "no settings file: the defaults")

    def test_ground_grid(self):
        # the Low / Medium presets' lighter 2 m ground (GitHub #943): the launcher sets BNGE_GROUND_SQUARE from it
        self.assertEqual(cpupin.player_settings(self.write({"groundGrid": "2"})), {"ground_square": "2"})
        for v in ("1", None, 2, "4"):
            with self.subTest(v=v):
                self.assertEqual(cpupin.player_settings(self.write({"groundGrid": v})).get("ground_square"),
                                 None)      # (the number 2 is not the choice "2": one grammar, r279-flip3 #1)
        # a file from before the setting: its quality preset's value (settings.lua PRESETS: Low and Medium 2 m)
        for q, want in (("low", "2"), ("medium", "2"), ("high", None), ("custom", None), ("auto", None)):
            with self.subTest(q=q):
                self.assertEqual(cpupin.player_settings(self.write({"quality": q})).get("ground_square"), want)
        self.assertIsNone(cpupin.player_settings(self.write({"quality": "medium", "groundGrid": "1"})).get("ground_square"),
                          "the page's own choice wins over its preset")

    def test_applied_where_nothing_was_set_by_hand(self):
        user = self.write({"serverCores": "2", "serverPriority": "normal"})
        env = {}
        nice, notes = cpupin.apply_player_settings(user, 10, 10, env)
        self.assertEqual((nice, env.get("BNGE_SERVER_CORES")), (0, "2"))
        self.assertEqual(notes, ["2 cores", "normal priority"])
        env = {"BNGE_SERVER_CORES": "1"}                    # run_server.bat's own line, a --nice given: they win
        nice, notes = cpupin.apply_player_settings(user, 5, 10, env)
        self.assertEqual((nice, env["BNGE_SERVER_CORES"], notes), (5, "1", []))
        env = {}
        self.assertEqual(cpupin.apply_player_settings(self.write({}), 10, 10, env), (10, []))
        self.assertEqual(env, {}, "the defaults: nothing changed")

    def test_two_of_four_cores(self):
        # the reporter's i5-3470 (4 cores, no hyperthreads): the default split gives the server one core, the setting 2
        four = [((0, c), [c]) for c in range(4)]
        env = {}
        cpupin.apply_player_settings(self.write({"serverCores": "2"}), 10, 10, env)
        with mock.patch.object(cpupin, "_siblings", return_value=four), \
                mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("BNGE_SERVER_CORES", None)
            self.assertEqual(cpupin.split(), ({3}, {0, 1, 2}), "(the default: one core)")
            os.environ["BNGE_SERVER_CORES"] = env["BNGE_SERVER_CORES"]
            self.assertEqual(cpupin.split(), ({2, 3}, {0, 1}), "the setting: two")
            os.environ["BNGE_SERVER_CORES"] = "4"
            self.assertEqual(len(cpupin.split()[0]), 2, "never more than half")

    def test_the_page_offers_what_the_server_reads(self):
        import re
        mod = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "mod",
                           "beamng_earth")
        with open(os.path.join(mod, "lua", "ge", "extensions", "beamngEarth", "settings.lua"), encoding="utf-8") as f:
            lua = f.read()
        with open(os.path.join(mod, "ui", "ui-vue", "mods", "beamngEarth", "earthSettingsStore.js"),
                  encoding="utf-8") as f:
            page = f.read()
        for key, want in (("serverCores", ("auto",) + cpupin.CORE_CHOICES), ("serverPriority", cpupin.PRIORITIES),
                          ("serverCoreClass", cpupin.CORE_CLASSES)):
            with self.subTest(key=key):
                m = re.search(key + r" = \{ kind = 'enum', default = '(\w+)', values = \{ ([^}]*) \}", lua)
                self.assertIsNotNone(m, "the mod's setting")
                self.assertEqual(tuple(re.findall(r"'(\w+)'", m.group(2))), want)
                self.assertEqual(m.group(1), want[0], "the default first")
                row = re.search(r'\{ id: "' + key + r'".*?options: \[([^\]]*)\]', page, re.S)
                self.assertIsNotNone(row, "the page's row")
                self.assertEqual(tuple(re.findall(r'value: "(\w+)"', row.group(1))), want)

    def test_core_class_setting(self):
        # tq256: the page's "World server CPU core type" reaches split as BNGE_SERVER_CORE_CLASS, unless set by hand
        self.assertEqual(cpupin.player_settings(self.write({"serverCoreClass": "performance"})),
                         {"core_class": "performance"})
        for v in ("auto", "turbo", None, 3):
            with self.subTest(v=v):
                self.assertEqual(cpupin.player_settings(self.write({"serverCoreClass": v})), {}, "auto: the default")
        env = {}
        self.assertEqual(cpupin.apply_player_settings(self.write({"serverCoreClass": "efficiency"}), 10, 10, env),
                         (10, ["efficiency cores first"]))
        self.assertEqual(env, {cpupin.CORE_CLASS_ENV: "efficiency"})
        env = {cpupin.CORE_CLASS_ENV: "auto"}
        cpupin.apply_player_settings(self.write({"serverCoreClass": "efficiency"}), 10, 10, env)
        self.assertEqual(env, {cpupin.CORE_CLASS_ENV: "auto"}, "set by hand: it wins")
        import srvrestart
        self.assertIn("serverCoreClass", srvrestart.SERVER_KEYS)
        self.assertEqual(srvrestart.view({"serverCoreClass": "performance"})["serverCoreClass"], "performance")
        self.assertEqual(srvrestart.view({"serverCoreClass": "x"})["serverCoreClass"], "auto")
        import blockcache
        self.assertIn(cpupin.CORE_CLASS_ENV, blockcache._ENV_IGNORED, "scheduling only: in no block's key")

    def test_3dmr_models_switch(self):
        # the page's "3D models from 3dmr.eu" (settings.lua models3dmr, on by default): off reaches the worker
        # processes as BNE_3DMR=off (threedmr.enabled; a BNE_ variable, so in revisit's code key)
        self.assertEqual(cpupin.player_settings(self.write({"models3dmr": False})), {"models3dmr": False})
        self.assertEqual(cpupin.player_settings(self.write({"models3dmr": True})), {}, "on: the default")
        env = {}
        self.assertEqual(cpupin.apply_player_settings(self.write({"models3dmr": False}), 10, 10, env),
                         (10, ["no 3dmr.eu models"]))
        self.assertEqual(env, {"BNE_3DMR": "off"})
        env = {"BNE_3DMR": "on"}                            # set by hand: it wins
        cpupin.apply_player_settings(self.write({"models3dmr": False}), 10, 10, env)
        self.assertEqual(env, {"BNE_3DMR": "on"})
        import re
        mod = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "mod",
                           "beamng_earth")
        with open(os.path.join(mod, "lua", "ge", "extensions", "beamngEarth", "settings.lua"), encoding="utf-8") as f:
            self.assertRegex(f.read(), r"models3dmr = \{ kind = 'bool', default = true,")
        with open(os.path.join(mod, "ui", "ui-vue", "mods", "beamngEarth", "earthSettingsStore.js"),
                  encoding="utf-8") as f:
            self.assertTrue(re.search(r'\{ id: "models3dmr", type: "bool", default: true,', f.read()), "the page's row")

    def test_borrow_cores_switch(self):
        # GitHub #1643 (tq498): the page's "Borrow game cores when behind" (settings.lua serverBorrowCores, on by
        # default: as before). Off: the catch-up lend off as BNGE_CATCHUP_LEND=0 unless that was set by hand (earthd
        # start_cores also turns --load-boost off: test_catchup.BorrowSettingTest). By the one grammar of saved values
        key = cpupin.LEND_KEY
        self.assertEqual((key, cpupin.LEND_ENV), ("serverBorrowCores", "BNGE_CATCHUP_LEND"))
        for v in (False, "false", 0):
            with self.subTest(v=v):
                self.assertEqual(cpupin.player_settings(self.write({key: v})), {"lend": False})
                self.assertFalse(cpupin.lends({key: v}))
        for v in (True, "true", 1, "no", "yes", "False", "0", "off", 2, None, [], {}):
            with self.subTest(v=v):     # (anything but a boolean of the grammar: the default, on)
                self.assertEqual(cpupin.player_settings(self.write({key: v})), {})
                self.assertTrue(cpupin.lends({key: v}))
        for d in ({}, None, ["not", "a", "dict"], {"version": 1}):
            with self.subTest(d=d):     # (an old file without the key, none at all: on, as before)
                self.assertTrue(cpupin.lends(d))
        env = {}
        self.assertEqual(cpupin.apply_player_settings(self.write({key: False}), 10, 10, env),
                         (10, ["no game cores borrowed"]))
        self.assertEqual(env, {"BNGE_CATCHUP_LEND": "0"})
        for d in ({}, {key: True}, {key: "maybe"}, {"serverCores": "auto"}):
            with self.subTest(d=d):
                env = {}
                self.assertEqual(cpupin.apply_player_settings(self.write(d), 10, 10, env), (10, []))
                self.assertEqual(env, {}, "on or absent: nothing set")
        for env, flag in (({"BNGE_CATCHUP_LEND": "0.5"}, None), ({"BNGE_CATCHUP_LEND": "0"}, None),
                          ({"BNGE_CATCHUP_LEND": ""}, None), ({}, "on"), ({}, "off")):
            with self.subTest(env=env, flag=flag):      # set by hand (any value, or --load-boost given): it wins
                before = dict(env)
                self.assertTrue(cpupin.lend_by_hand(env, flag))
                self.assertEqual(cpupin.apply_player_settings(self.write({key: False}), 10, 10, env, load_boost=flag),
                                 (10, []), "the page changes nothing")
                self.assertEqual(env, before)
        self.assertFalse(cpupin.lend_by_hand({}, None))
        import srvrestart
        self.assertIn(key, srvrestart.SERVER_KEYS)
        self.assertIs(srvrestart.view({key: False})[key], False)
        for d in ({}, {key: True}, {key: "no"}, {key: 2}):
            with self.subTest(d=d):
                self.assertIs(srvrestart.view(d)[key], True)
        out, fixed = srvrestart.start_view(None, environ={}, settings={key: False}, hand=[key])
        self.assertEqual((out[key], key in fixed), (False, True), "set by hand: the page cannot change it")
        out, fixed = srvrestart.start_view(None, environ={}, settings={})
        self.assertEqual((out[key], key in fixed), (True, False))
        import blockcache
        self.assertIn(cpupin.LEND_ENV, blockcache._ENV_IGNORED, "scheduling only: in no block's key")
        import re
        mod = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "mod",
                           "beamng_earth")
        with open(os.path.join(mod, "lua", "ge", "extensions", "beamngEarth", "settings.lua"), encoding="utf-8") as f:
            self.assertRegex(f.read(), key + r" = \{ kind = 'bool', default = true,")
        with open(os.path.join(mod, "ui", "ui-vue", "mods", "beamngEarth", "earthSettingsStore.js"),
                  encoding="utf-8") as f:
            self.assertTrue(re.search(r'\{ id: "' + key + r'", type: "bool", default: true,[^\n]*\n\s*note: RESTART_NOTE',
                                      f.read()), "the page's row, a restart setting")


class HybridCoresTest(unittest.TestCase):
    """A machine whose cores do not all have the same number of threads (Intel 12th generation and later: performance
    cores with two, efficiency cores with one, the efficiency cores numbered last)."""
    # an i7-12700K: 8 performance cores (CPUs 0-15 in pairs) and 4 efficiency cores (CPUs 16-19)
    I7_12700K = [((0, c), [2 * c, 2 * c + 1]) for c in range(8)] + [((0, 8 + e), [16 + e]) for e in range(4)]
    # 8 performance and 12 efficiency cores, none with a second thread
    NO_SECOND_THREADS = [((0, c), [c]) for c in range(20)]

    def setUp(self):
        self.old = os.environ.pop("BNGE_SERVER_CORES", None)

    def tearDown(self):
        os.environ.pop("BNGE_SERVER_CORES", None)
        if self.old is not None:
            os.environ["BNGE_SERVER_CORES"] = self.old

    def split(self, cores, share=cpupin.SERVER_SHARE):
        with mock.patch.object(cpupin, "_siblings", return_value=cores):
            return cpupin.split(share)

    def test_single_thread_cores_count_for_less(self):
        # a quarter of 12 cores is 3; three whole cores are 6 CPUs, not the 3 CPUs of the last three efficiency cores
        server, game = self.split(self.I7_12700K)
        self.assertEqual(server, {14, 15, 16, 17, 18, 19}, "the four efficiency cores and one performance core")
        self.assertEqual(game, set(range(14)))

    def test_the_setting_counts_whole_cores_too(self):
        os.environ["BNGE_SERVER_CORES"] = "2"
        self.assertEqual(self.split(self.I7_12700K)[0], {16, 17, 18, 19})
        os.environ["BNGE_SERVER_CORES"] = "8"            # never more than half of the cores
        self.assertEqual(self.split(self.I7_12700K)[0], set(range(12, 20)))

    def test_cores_of_one_width_split_as_before(self):
        server, game = self.split(self.NO_SECOND_THREADS)
        self.assertEqual(server, {15, 16, 17, 18, 19})
        self.assertEqual(game, set(range(15)))


def old_split(cores, share=cpupin.SERVER_SHARE, environ=None):
    """cpupin.split as it was before tq256 (dev 6de4fa08e), verbatim but for _siblings() and os.environ given."""
    environ = os.environ if environ is None else environ
    if len(cores) < 4:
        return None, None
    k = max(1, min(len(cores) // 2, int(round(len(cores) * share))))
    try:
        want = int(environ.get("BNGE_SERVER_CORES", "") or 0)
        if want > 0:
            k = max(1, min(len(cores) // 2, want))
    except ValueError:
        pass
    need = k * max(len(cpus) for _, cpus in cores)
    n = have = 0
    while n < len(cores) // 2 and have < need:
        n += 1
        have += len(cores[-n][1])
    server = {c for _, cpus in cores[-n:] for c in cpus}
    game = {c for _, cpus in cores[:-n] for c in cpus}
    return server, game


def sys_reader(files):
    """A /sys reader of {path: text}: what a test machine's files say (missing: None, as an absent file)."""
    return lambda path: files.get(path)


def capacity_files(caps, name="cpu_capacity"):
    sub = "cpufreq/cpuinfo_max_freq" if name == "freq" else name
    return {f"/sys/devices/system/cpu/cpu{c}/{sub}": f"{v}\n" for c, v in caps.items()}


def hybrid(p, e, smt=True, lp=0):
    """(cores, /sys files): p performance cores (two threads each when smt), then e efficiency cores and lp low-power
    efficiency cores of one thread, numbered in that order as Intel does; cpu_capacity 1024 / 640 / 400."""
    cores, caps, c = [], {}, 0
    for i in range(p):
        cpus = [c, c + 1] if smt else [c]
        cores.append(((0, i), cpus))
        caps.update({x: 1024 for x in cpus})
        c += len(cpus)
    for i in range(e + lp):
        cores.append(((0, p + i), [c]))
        caps[c] = 640 if i < e else 400
        c += 1
    return cores, capacity_files(caps)


HOMOGENEOUS = {
    "single-CCD AMD 8c16t (5800XT)": [((0, c), [c, c + 8]) for c in range(8)],
    "dual-CCD X3D 16c32t (7950X3D)": [((0, c), [c, c + 16]) for c in range(16)],
    "dual-CCD 12c24t (7900X3D)": [((0, c), [c, c + 12]) for c in range(12)],
    "Steam Deck 4c8t": [((0, c), [c, c + 4]) for c in range(4)],
    "8-core SMT, adjacent siblings": [((0, c), [2 * c, 2 * c + 1]) for c in range(8)],
    "6-core no SMT": [((0, c), [c]) for c in range(6)],
    "two packages 2x8c": [((p, c), [p * 16 + c, p * 16 + c + 8]) for p in range(2) for c in range(8)],
    "mixed widths, one class (Intel hybrid with no detection)": hybrid(8, 4)[0],
    "3 cores (too few)": [((0, c), [c]) for c in range(3)],
}


class OneClassSameSplitTest(unittest.TestCase):
    """tq256: where every core is of one class the split is today's, byte for byte, whatever the class setting."""

    def test_same_as_before_on_every_homogeneous_machine(self):
        readers = {"no /sys": sys_reader({}),
                   "cpu_capacity alike": None,      # (filled per machine below)
                   "max freq within 4 %": None}
        for name, cores in HOMOGENEOUS.items():
            cpus = [c for _, cs in cores for c in cs]
            readers["cpu_capacity alike"] = sys_reader(capacity_files({c: 1024 for c in cpus}))
            readers["max freq within 4 %"] = sys_reader(capacity_files(
                {c: 4850000 if c % 3 else 4650000 for c in cpus}, "freq"))
            for rname, read in readers.items():
                for share in (cpupin.SERVER_SHARE, 0.5):
                    for want in ("", "1", "2", "3", "4", "6", "8", "x", "-1"):
                        for mode in ("", "auto", "performance", "efficiency", "junk"):
                            env = {"BNGE_SERVER_CORES": want, cpupin.CORE_CLASS_ENV: mode}
                            with self.subTest(machine=name, read=rname, share=share, want=want, mode=mode), \
                                    mock.patch.object(cpupin, "_siblings", return_value=cores), \
                                    mock.patch.dict(os.environ, env):
                                new = cpupin.split(share, read=read)
                                old = old_split(cores, share, env)
                                self.assertEqual(repr([sorted(x) if x is not None else x for x in new]),
                                                 repr([sorted(x) if x is not None else x for x in old]))
                                if len(cores) >= 4:
                                    self.assertTrue(cpupin.describe().startswith("core classes: one"))


class CoreClassDetectionTest(unittest.TestCase):
    def test_cpu_capacity_first(self):
        cores, files = hybrid(8, 4)
        caps, src = cpupin.core_capacities(cores, sys_reader(files), win=False)
        self.assertEqual(src, "cpu_capacity")
        self.assertEqual(caps, [1.0] * 8 + [0.625] * 4)

    def test_pmu_lists_when_capacity_is_alike(self):
        cores, _ = hybrid(8, 4)
        files = capacity_files({c: 1024 for c in range(20)})       # (an older kernel: no asymmetric capacity)
        files.update({"/sys/devices/cpu_core/cpus": "0-15\n", "/sys/devices/cpu_atom/cpus": "16-19\n"})
        caps, src = cpupin.core_capacities(cores, sys_reader(files), win=False)
        self.assertEqual(src, "cpu_core/cpu_atom")
        self.assertEqual(caps, [1.0] * 8 + [cpupin.SLOW_WORTH] * 4)

    def test_pmu_classes_before_capacity_numbers(self):
        # r256a P2: capacities 1024 / 880 / 450 put the 880 E-cores among the fast ones by ratio; the PMU lists (with
        # cpu_lowpower) say which cores are which, the numbers only weigh them
        cores, _ = hybrid(8, 4, lp=2)
        caps = {c: 1024 for c in range(16)}
        caps.update({16: 880, 17: 880, 18: 880, 19: 880, 20: 450, 21: 450})
        files = capacity_files(caps)
        caps0, src0 = cpupin.core_capacities(cores, sys_reader(files), win=False)
        self.assertIsNone(caps0, "(the numbers alone: three tiers, unclear: the split of one class)")
        self.assertIn("unclear", src0)
        files.update({"/sys/devices/cpu_core/cpus": "0-15\n", "/sys/devices/cpu_atom/cpus": "16-19\n",
                      "/sys/devices/cpu_lowpower/cpus": "20-21\n"})
        got, src = cpupin.core_capacities(cores, sys_reader(files), win=False)
        self.assertEqual(src, "cpu_core/cpu_atom/cpu_lowpower")
        self.assertEqual(got[:8], [1.0] * 8)
        self.assertTrue(all(c < cpupin.SLOW_RATIO for c in got[8:]), got)
        self.assertLess(got[12], got[8], "the LP-E cores weigh less than the E-cores")
        # three complete lists and no capacity files (an older kernel): still the classes
        pmu = {k: v for k, v in files.items() if "/sys/devices/cpu_" in k and "/cpus" in k}
        got, src = cpupin.core_capacities(cores, sys_reader(pmu), win=False)
        self.assertEqual(got, [1.0] * 8 + [cpupin.SLOW_WORTH] * 4 + [cpupin.LOWPOWER_WORTH] * 2)
        # lists that overlap: not hardware classes, and no fallback to the numbers (tq259): unclear
        bad = dict(files, **{"/sys/devices/cpu_atom/cpus": "15-19\n"})
        got, src = cpupin.core_capacities(cores, sys_reader(bad), win=False)
        self.assertIsNone(got)
        self.assertIn("unclear", src)

    def test_max_freq_is_no_source(self):
        # tq259: maximum frequencies are not a class (a binning or a firmware cap looks like one): one class, whatever
        # the widths (r256a P2's one-width case and an i5-12450H's 0.75)
        for cores, f in (([((0, c), [c]) for c in range(12)], {c: 5700000 if c < 8 else 4400000 for c in range(12)}),
                         (hybrid(6, 4)[0], {c: 4400000 if c < 12 else 3300000 for c in range(16)})):
            caps, src = cpupin.core_capacities(cores, sys_reader(capacity_files(f, "freq")), win=False)
            self.assertIsNone(caps)
            self.assertEqual(src, "one class")

    def test_one_class_or_unreadable(self):
        cores, files = hybrid(8, 4)
        for name, fs in (("nothing", {}),
                         ("one CPU missing", {k: v for k, v in files.items() if "cpu19/" not in k}),
                         ("garbage", {k: "fast\n" for k in files}),
                         ("zero", {k: "0\n" for k in files}),
                         ("lists that miss CPUs", {"/sys/devices/cpu_core/cpus": "0-15",
                                                   "/sys/devices/cpu_atom/cpus": "16-18"}),
                         ("bad lists", {"/sys/devices/cpu_core/cpus": "15-0", "/sys/devices/cpu_atom/cpus": "x"})):
            with self.subTest(name):
                self.assertIsNone(cpupin.core_capacities(cores, sys_reader(fs), win=False)[0])

        def boom(path):
            raise RuntimeError("no /sys")
        caps, src = cpupin.core_capacities(cores, boom, win=False)
        self.assertIsNone(caps)
        self.assertIn("unreadable", src)
        det = cpupin.detect_classes([0, 1], boom, win=False)
        self.assertFalse(det.ok, "a reader failure is unreadable, never one class (round 4)")

    def test_cpu_list(self):
        self.assertEqual(cpupin.cpu_list("0-3,8,10-11\n"), [0, 1, 2, 3, 8, 10, 11])
        self.assertEqual(cpupin.cpu_list("\n"), [], "the empty list (the kernel's \"\\n\"; \"\" is short: round 16)")
        for bad in (None, "a-b", "5-2", "0-99999"):
            self.assertIsNone(cpupin.cpu_list(bad), "malformed (round 7: None, distinct from the empty list)")

    @staticmethod
    def slpi_ex(cores, ptr=8):
        """A GetLogicalProcessorInformationEx(RelationProcessorCore) buffer: [(mask, EfficiencyClass)] in group 0."""
        import struct
        out = b""
        for mask, eff in cores:
            rec = struct.pack("<BB20sH", 0, eff, b"\0" * 20, 1) + mask.to_bytes(ptr, "little") + struct.pack("<H6x", 0)
            out += struct.pack("<II", 0, 8 + len(rec)) + rec
        return out

    def test_windows_efficiency_class(self):
        # an i7-12700K as Windows reports it: 8 cores of class 1 with two threads, 4 of class 0 with one
        recs = [(0b11 << (2 * i), 1) for i in range(8)] + [(1 << (16 + e), 0) for e in range(4)]
        buf = self.slpi_ex(recs)
        parsed = cpupin.parse_core_classes(buf)
        self.assertEqual(parsed, [(0, m, e) for m, e in recs])
        cores = cpupin.cores_from_masks([m for m, _ in recs], list(range(20)))
        caps, src = cpupin.core_capacities(cores, win=True, win_records=parsed)
        self.assertEqual(src, "EfficiencyClass")
        self.assertEqual(caps, [1.0] * 8 + [cpupin.SLOW_WORTH] * 4)
        # 32-bit Python: a 4-byte KAFFINITY
        self.assertEqual(cpupin.parse_core_classes(self.slpi_ex(recs, 4), 4), parsed)
        # every class alike (every non-hybrid CPU): one class
        alike = cpupin.parse_core_classes(self.slpi_ex([(m, 0) for m, _ in recs]))
        self.assertIsNone(cpupin.core_capacities(cores, win=True, win_records=alike)[0])

    def test_windows_one_processor_group_only(self):
        # r256a P2: a machine of several processor groups (over 64 CPUs): the classes' masks and the affinity masks
        # may be of different groups, so no classes ... and no split at all (the masks reach group 0 only)
        recs = [(0, 0b11 << (2 * i), 1) for i in range(8)] + [(1, 1 << e, 0) for e in range(4)]
        self.assertEqual(cpupin.win_cpu_capacities(recs), ({}, "several processor groups"))
        masks = [0b11 << (2 * i) for i in range(6)]
        with mock.patch.object(cpupin, "_win_core_masks", return_value=masks), \
                mock.patch.object(cpupin.os, "cpu_count", return_value=12):
            # (the split of one class: dev's _win_cores, group 0's masks as always; tq259 dropped the branch's guard)
            self.assertEqual(len(cpupin._win_cores(list(range(12)))), 6)
        # 32-bit Python (WOW64 folds the masks to 32 bits): only where every CPU fits in one
        self.assertTrue(cpupin._masks_whole(8, 64))
        self.assertTrue(cpupin._masks_whole(4, 32))
        self.assertFalse(cpupin._masks_whole(4, 48))

    def test_windows_bad_buffers(self):
        buf = self.slpi_ex([(0b11, 1), (0b1100, 0)])
        # cut short, a record's size under its header, too short for a header: nothing (one class)
        for bad in (buf[:-1], buf[:20], buf[:4] + b"\x03\0\0\0" + buf[8:], b"\0" * 7):
            with self.subTest(n=len(bad)):
                self.assertEqual(cpupin.parse_core_classes(bad), [])
        with mock.patch.object(cpupin, "_win_core_classes", side_effect=OSError("no kernel32")):
            self.assertIsNone(cpupin.core_capacities([((0, 0), [0])], win=True)[0])


class SnapshotPolicyTest(unittest.TestCase):
    def test_pmu_overlap_outside_a_restricted_mask_stops_before_capacity_reads(self):
        files = {"/sys/devices/cpu_core/cpus": "0,8\n",
                 "/sys/devices/cpu_atom/cpus": "2,8\n"}
        paths = []
        labels = {}
        result = cpupin.linux_cpu_capacities([2, 0, 2], lambda path: paths.append(path) or files.get(path), labels)
        self.assertEqual(result, ({}, "hybrid PMU lists unclear"))
        self.assertEqual(labels, {})
        self.assertEqual(paths, [f"/sys/devices/{name}/cpus" for name, _ in cpupin.PMU_CLASSES])

    def test_capacity_denied_after_bad_number_takes_precedence(self):
        seen = []
        def read(path):
            seen.append(path)
            if path == "/1":
                raise cpupin.Unreadable("denied")
            return "01\n"
        with self.assertRaisesRegex(cpupin.Unreadable, "denied"):
            cpupin._numbers([0, 1, 2], read, "/{}")
        self.assertEqual(seen, ["/0", "/1", "/2"])

    def test_high_mask_bit_and_out_of_order_windows_records(self):
        records = [(1 << 63, 0), (0b11, 1)]
        buf = CoreClassDetectionTest.slpi_ex(records)
        parsed = cpupin.parse_core_classes(bytearray(buf))
        self.assertEqual(parsed, [(0, 1 << 63, 0), (0, 3, 1)])
        cores = cpupin.cores_from_masks([m for m, _ in records], {0, 1, 63})
        self.assertEqual(cores, [((0, 0), [0, 1]), ((0, 1), [63])])
        self.assertEqual(cpupin.core_capacities(cores, win=True, win_records=parsed),
                         ([1.0, cpupin.SLOW_WORTH], "EfficiencyClass"))


class HybridSplitTest(unittest.TestCase):
    """tq256 on two classes of cores (mocked: no hybrid CPU here; the PC is a Ryzen 7 5800XT)."""

    def setUp(self):
        p = mock.patch.dict(os.environ, {"BNGE_SERVER_CORES": "", cpupin.CORE_CLASS_ENV: ""})
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(cpupin.FAST.clear)
        w = mock.patch.object(cpupin, "WIN", False)     # (these machines are /sys files: the Linux detection, on Windows too)
        w.start()
        self.addCleanup(w.stop)

    def split(self, machine, mode="", want="", share=cpupin.SERVER_SHARE):
        cores, files = machine
        os.environ[cpupin.CORE_CLASS_ENV] = mode
        os.environ["BNGE_SERVER_CORES"] = want
        cpupin.FAST.clear()         # (a previous call's hand publication below)
        with mock.patch.object(cpupin, "_siblings", return_value=cores):
            server, game = cpupin.split(share, read=sys_reader(files))
            fast = cpupin.plan(share, read=sys_reader(files)).fast
        self.assertFalse(cpupin.FAST, "planning publishes no FAST (start_split does, after the write read back)")
        if fast:                    # (as start_split publishes it once its write read back: the boosts' choice)
            cpupin.FAST["cpus"] = fast
        return server, game

    def check_game_fast(self, machine, game, n=cpupin.GAME_MIN_FAST):
        cores, files = machine
        fast = [cpus for _, cpus in cores if files[f"/sys/devices/system/cpu/cpu{cpus[0]}/cpu_capacity"] == "1024\n"]
        self.assertGreaterEqual(sum(1 for cpus in fast if set(cpus) <= game), n)

    def test_auto_12700k_unchanged(self):
        server, game = self.split(hybrid(8, 4))
        self.assertEqual(server, {14, 15, 16, 17, 18, 19}, "4 E + 1 P, as before")
        self.assertIn("auto: 4 slow + 1 fast", cpupin.describe())

    def test_auto_takes_every_e_core_and_one_p_core(self):
        for name, machine, want_server in (
                ("12600K 6P+4E", hybrid(6, 4), {10, 11, 12, 13, 14, 15}),
                ("13600K 6P+8E", hybrid(6, 8), {10, 11} | set(range(12, 20))),
                ("14900K 8P+16E: half of 32 CPUs", hybrid(8, 16), {14, 15} | set(range(18, 32))),
                ("285K 8P+16E no SMT", hybrid(8, 16, smt=False), {7} | set(range(13, 24)))):
            with self.subTest(name):
                server, game = self.split(machine)
                self.assertEqual(server, want_server)
                self.assertEqual(server | game, {c for _, cs in machine[0] for c in cs})
                self.assertFalse(server & game)
                self.assertLessEqual(len(server), len(server | game) // 2, "half of the CPUs at most")
                self.check_game_fast(machine, game)

    def test_auto_lp_e_cores(self):
        # a Core Ultra 7 155H: 6 P (two threads), 8 E, 2 LP-E (numbered last): 22 CPUs, at most 11 for the server
        # (three capacities and no PMU lists are unclear, tq259: the kernel's hybrid PMU lists tell the classes)
        cores, files = hybrid(6, 8, lp=2)
        files = dict(files, **{"/sys/devices/cpu_core/cpus": "0-11\n", "/sys/devices/cpu_atom/cpus": "12-19\n",
                               "/sys/devices/cpu_lowpower/cpus": "20-21\n"})
        self.assertEqual(self.split(hybrid(6, 8, lp=2)), old_split(cores), "without the lists: the split of one class")
        server, game = self.split((cores, files))
        self.assertEqual(len(server), 11)
        self.assertTrue({10, 11, 20, 21} <= server, "the last P-core and both LP-E cores")
        self.assertIn(12, game, "the E-core that did not fit under half of the CPUs")

    def test_auto_more_fast_cores_for_a_bigger_share(self):
        # a 12600K at half of its cores (k = 5): 4 E = 2.5 P-cores' worth + 1 P < 5: one more P-core, the game keeping 4
        server, game = self.split(hybrid(6, 4), share=0.5)
        self.assertEqual(server, {8, 9, 10, 11, 12, 13, 14, 15})
        self.check_game_fast(hybrid(6, 4), game)
        # an explicit count is physical cores of either kind (tq257, r256b: "4 cores" gave 6 of them): 1 P + 3 E
        server, game = self.split(hybrid(6, 4), want="4")
        self.assertEqual(server, {10, 11, 13, 14, 15})
        self.assertIn("auto: 3 slow + 1 fast cores (BNGE_SERVER_CORES=4)", cpupin.describe())

    def test_auto_too_few_p_cores_takes_slow_cores_only(self):
        # an i5-12450H, 4P+4E: the game keeps its 4 P-cores, the server the E-cores (as before) ...
        server, game = self.split(hybrid(4, 4))
        self.assertEqual(server, {8, 9, 10, 11})
        self.assertIn("only 4 fast cores", cpupin.describe())
        # ... and a 4P+2E at the default count too (r256a P2: by position it took a P-core as well)
        server, game = self.split(hybrid(4, 2))
        self.assertEqual(server, {8, 9})
        self.check_game_fast(hybrid(4, 2), game)
        # the user (2026-12-02): an explicit count overrides the floor. "8 cores" (at most half of the 8 cores: 4) is
        # one P-core and three E-cores, the game keeping 3 P-cores, and the startup line says so
        self.assertEqual(old_split(hybrid(4, 4)[0], environ={"BNGE_SERVER_CORES": "8"})[0], {8, 9, 10, 11})
        self.assertEqual(self.split(hybrid(4, 4), want="8")[0], {6, 7, 9, 10, 11})
        self.assertIn("BNGE_SERVER_CORES=8 leaves the game 3 fast cores", cpupin.describe())

    def test_an_explicit_count_overrides_the_floor(self):
        # 4P+2E (10 CPUs, 6 cores): the default count leaves the game its 4 P-cores (the E-cores only); "3 cores" is
        # given: 1 P + 2 E, the game keeping 3 P-cores
        self.assertEqual(self.split(hybrid(4, 2))[0], {8, 9}, "the default count: the floor kept")
        server, game = self.split(hybrid(4, 2), want="3")
        self.assertEqual(server, {6, 7, 8, 9})
        self.assertIn("leaves the game 3 fast cores", cpupin.describe())
        # performance at 6 on a 13600K: 5 P-cores (half of the 20 CPUs), the game 1 P-core and the E-cores
        server, game = self.split(hybrid(6, 8), "performance", want="6")
        self.assertEqual(server, set(range(2, 12)))
        self.assertIn("leaves the game 1 fast core", cpupin.describe())
        # the lower bound: the game keeps half of the CPUs and of the cores and at least one fast core
        for machine in (hybrid(4, 4), hybrid(5, 2), hybrid(6, 8), hybrid(2, 8), hybrid(8, 16, smt=False)):
            for mode in ("auto", "performance", "efficiency"):
                for want in ("1", "2", "3", "4", "6", "8"):
                    with self.subTest(n=len(machine[0]), mode=mode, want=want):
                        server, game = self.split(machine, mode, want)
                        self.assertLessEqual(len(server), len(server | game) // 2)
                        self.check_game_fast(machine, game, 1)

    def test_boosts_keep_the_games_fast_cores(self):
        # r256a P2: a 13600K at auto leaves the game 5 P-cores; the teleport boost lent 2 of them (3 left) and the
        # catch-up's larger lend the same. The lends now take slow cores first and leave the game 4 fast cores
        machine = hybrid(6, 8)
        server, game = self.split(machine)
        self.assertEqual(game, set(range(10)))
        with mock.patch.object(cpupin, "_siblings", side_effect=lambda usable=None: [
                (k, c) for k, c in machine[0] if usable is None or set(c) <= set(usable)]):
            self.assertEqual(cpupin.boosted(server, game) - server, {8, 9})
            self.assertEqual(cpupin.boosted(server, game, 0.25) - server, {8, 9})
            self.check_game_fast(machine, game - (cpupin.boosted(server, game) - server))
            # one class (no FAST): the lend as before
            cpupin.FAST.clear()
            self.assertEqual(cpupin.boosted(server, game) - server, {6, 7, 8, 9})

    def test_boost_lends_slow_cores_first_and_full_split_keeps_fast_ones(self):
        # an interleaved topology (slow cores first): the game holds E-cores and P-cores
        cores = [((0, i), [i]) for i in range(4)] + [((0, 4 + i), [4 + 2 * i, 5 + 2 * i]) for i in range(8)]
        caps = {c: (640 if c < 4 else 1024) for c in range(20)}
        machine = (cores, capacity_files(caps))
        sib = lambda usable=None: [(k, c) for k, c in cores if usable is None or set(c) <= set(usable)]  # noqa: E731
        server, game = self.split(machine, "performance", "1")
        self.assertEqual(server, {18, 19})
        with mock.patch.object(cpupin, "_siblings", side_effect=sib):
            lent = cpupin.boosted(server, game) - server        # int(11 * 0.5) = 5 cores: the 4 E-cores first
            self.assertTrue({0, 1, 2, 3} <= lent)
            self.check_game_fast(machine, game - lent)
            with mock.patch.object(cpupin, "FULL_GAME_CORES", 2):
                full = cpupin.full_split(server, game)
            self.assertEqual(full[1], {4, 5, 6, 7}, "BNGE_FULL_PIN_GAME's two cores: fast ones")

    def test_efficiency_is_by_position(self):
        # the last cores as before, the cap now half of the CPUs: the same split, or more E-cores where the old cap of
        # half of the cores stopped short of k cores' worth (a 13600K: 7 E-cores of 14 cores, now all 8)
        for machine in (hybrid(8, 4), hybrid(8, 16), hybrid(8, 16, smt=False)):
            with self.subTest(n=len(machine[0])):
                self.assertEqual(self.split(machine, "efficiency"), old_split(machine[0]))
        self.assertIn("efficiency", cpupin.describe())
        server, game = self.split(hybrid(6, 8), "efficiency")
        self.assertEqual(server, set(range(12, 20)))
        self.assertEqual(old_split(hybrid(6, 8)[0])[0], set(range(13, 20)))

    def test_performance_avoids_e_cores(self):
        server, game = self.split(hybrid(8, 16), "performance")      # k = 6 of 24 cores, the game keeps 4 P-cores
        self.assertEqual(server, set(range(8, 16)))
        self.assertTrue(set(range(16, 32)) <= game)
        server, game = self.split(hybrid(6, 8), "performance", want="1")
        self.assertEqual(server, {10, 11})
        # 4 P-cores: none to spare, so auto, and auto by position
        self.assertEqual(self.split(hybrid(4, 4), "performance"), old_split(hybrid(4, 4)[0]))

    def test_unknown_class_setting_is_auto(self):
        self.assertEqual(self.split(hybrid(6, 8), "turbo"), self.split(hybrid(6, 8), "auto"))
        self.assertEqual(cpupin.core_class({cpupin.CORE_CLASS_ENV: " Performance "}), "performance")


def topology(p, e, smt=True, lp=0, layout="intel", packages=1, offline=()):
    """(cores, caps) of a synthetic two-class machine: p fast cores (two threads each when smt), e slow cores (0.625)
    and lp low-power ones (0.39) of one thread; layout "intel" (fast first), "slow-first", "interleave" or "fast-last"
    (one fast core numbered after every slow one); packages copies of it; offline: CPU ids missing (a sibling or a
    whole core offline, or outside the process's affinity)."""
    kinds = ["f"] * p + ["e"] * e + ["l"] * lp
    if layout == "slow-first":
        kinds = ["e"] * e + ["l"] * lp + ["f"] * p
    elif layout == "interleave":
        kinds = [x for pair in zip(["f"] * p, ["e"] * p) for x in pair][:2 * min(p, e)]
        kinds += ["f"] * (p - min(p, e)) + ["e"] * (e - min(p, e)) + ["l"] * lp
    elif layout == "fast-last":
        kinds = ["f"] * (p - 1) + ["e"] * e + ["l"] * lp + ["f"] * min(p, 1)
    cores, caps, c = [], [], 0
    for pkg in range(packages):
        for i, kind in enumerate(kinds):
            cpus = [c, c + 1] if kind == "f" and smt else [c]
            c += len(cpus)
            cpus = [x for x in cpus if x not in offline]
            if cpus:
                cores.append(((pkg, i), cpus))
                caps.append({"f": 1.0, "e": 0.625, "l": 0.39}[kind])
    return cores, caps


def plan_grid():
    """Every (name, cores, caps) of the grid PlanInvariantTest walks."""
    for p in (1, 2, 4, 5, 6, 8):
        for e in (1, 2, 4, 8, 16):
            for smt in (True, False):
                for lp in (0, 2):
                    for layout in ("intel", "slow-first", "interleave", "fast-last"):
                        for packages, offline in ((1, ()), (2, ()), (1, (1,)), (1, (0, 1))):
                            cores, caps = topology(p, e, smt, lp, layout, packages, offline)
                            yield f"{p}P+{e}E+{lp}LP smt={smt} {layout} x{packages} off={offline}", cores, caps


class PlanInvariantTest(unittest.TestCase):
    """tq257: plan_split's invariants (its docstring) over every topology of plan_grid and every request; one class
    replays the old split (OneClassSameSplitTest). Codex r256b P2: a fast core numbered last went to the server and left
    the game none; an explicit count gave more physical cores than asked; the sweep never looked at physical cores."""

    def test_invariants_on_two_classes(self):
        checked = 0
        for name, cores, caps in plan_grid():
            if len(set(caps)) < 2:
                continue
            allc = {c for _, cpus in cores for c in cpus}
            caps = [c / max(caps) for c in caps]    # (plan_split's own: the fastest present is the fast class)
            fast = [set(cpus) for (_, cpus), cap in zip(cores, caps) if cap >= 1.0]
            slow = [set(cpus) for (_, cpus), cap in zip(cores, caps) if cap < 1.0]
            for mode in ("auto", "performance", "efficiency"):
                for want in (0, 1, 2, 3, 4, 6, 8):
                    for share in (cpupin.SERVER_SHARE, 0.5):
                        server, game, how = cpupin.plan_split(cores, caps, share, want, mode)
                        if len(cores) < 4:
                            self.assertIsNone(server)
                            continue
                        msg = f"{name} mode={mode} want={want} share={share}: {how} -> {server}"
                        self.assertIsNotNone(server, msg)
                        self.assertTrue(server and game, msg)
                        self.assertFalse(server & game, msg)
                        self.assertEqual(server | game, allc, msg)
                        self.assertLessEqual(len(server), len(allc) // 2, msg)
                        for cpus in fast + slow:            # whole cores only
                            self.assertTrue(cpus <= server or cpus <= game, msg)
                        game_fast = sum(1 for cpus in fast if cpus <= game)
                        self.assertGreaterEqual(game_fast, 1 if want else min(cpupin.GAME_MIN_FAST, len(fast)), msg)
                        n_server = sum(1 for cpus in fast + slow if cpus <= server)
                        if want:
                            self.assertLessEqual(n_server, min(want, len(cores) // 2), msg)
                        if mode == "auto" and not want:
                            if len(fast) > cpupin.GAME_MIN_FAST:
                                self.assertTrue(any(cpus <= server for cpus in fast), msg)
                            for cpus in slow:               # every slow core that fits
                                self.assertTrue(cpus <= server or len(server) + len(cpus) > len(allc) // 2, msg)
                        if mode == "performance" and "auto" not in how:
                            self.assertFalse(any(cpus <= server for cpus in slow), msg)
                        self.assertEqual((server, game, how), cpupin.plan_split(cores, caps, share, want, mode))
                        checked += 1
        self.assertGreater(checked, 10000)

    def test_an_explicit_count_grows_the_server_only(self):
        # a bigger count never takes a core back (one order per mode, the same caps)
        for name, cores, caps in plan_grid():
            if len(set(caps)) < 2 or len(cores) < 4:
                continue
            for mode in ("auto", "performance", "efficiency"):
                prev = set()
                for want in range(1, len(cores) // 2 + 2):
                    server = cpupin.plan_split(cores, caps, cpupin.SERVER_SHARE, want, mode)[0]
                    with self.subTest(name, mode=mode, want=want):
                        self.assertTrue(prev <= server)
                    prev = server

    def test_boosts_keep_the_games_fast_floor(self):
        # the boosts over every plan of the grid: the lend takes whole game cores and leaves the game min(4, its fast
        # cores) unshared; full priority keeps the game on its fast cores first
        checked = 0
        for name, cores, caps in plan_grid():
            if len(set(caps)) < 2 or len(cores) < 4:
                continue
            ncaps = [c / max(caps) for c in caps]
            fast = frozenset(c for (_, cpus), cap in zip(cores, ncaps) if cap >= 1.0 for c in cpus)

            def sib(usable=None, cores=cores):
                return [(k, c) for k, c in cores if usable is None or set(c) <= set(usable)]
            for want in (0, 2):
                server, game, how = cpupin.plan_split(cores, caps, want=want)
                game_fast = [set(cpus) for _, cpus in cores if set(cpus) <= game and set(cpus) <= fast]
                game_cores = [set(cpus) for _, cpus in cores if set(cpus) <= game]
                msg = f"{name} want={want}: {server}"
                with mock.patch.object(cpupin, "_siblings", side_effect=sib), \
                        mock.patch.dict(cpupin.FAST, {"cpus": fast}):
                    for share in (cpupin.LEND_SHARE, 0.25, 1.0):
                        boost = cpupin.boosted(server, game, share)
                        if boost is None:
                            continue
                        lent = boost - server
                        self.assertTrue(server <= boost and lent and lent <= game, msg)
                        for cpus in game_cores:
                            self.assertTrue(cpus <= lent or not cpus & lent, msg)
                        kept = sum(1 for cpus in game_fast if not cpus & lent)
                        self.assertGreaterEqual(kept, min(cpupin.GAME_MIN_FAST, len(game_fast)), msg)
                        self.assertLessEqual(sum(1 for cpus in game_cores if cpus <= lent),
                                             int(len(game_cores) * share), msg)
                    full = cpupin.full_split(server, game)
                    if full is None:
                        self.assertLessEqual(len(game_cores), cpupin.FULL_GAME_CORES, msg)
                        continue
                    self.assertEqual(full[0], server | game, msg)
                    kept = [cpus for cpus in game_cores if cpus <= full[1]]
                    self.assertEqual(len(kept), cpupin.FULL_GAME_CORES, msg)
                    self.assertEqual(sum(1 for cpus in kept if cpus <= fast),
                                     min(cpupin.FULL_GAME_CORES, len(game_fast)), msg)
                checked += 1
        self.assertGreater(checked, 1000)

    def test_examples(self):
        # 13600K 6P+8E, auto: every E-core and one P-core (9 of 14 physical cores, 10 of 20 CPUs: the user's choice)
        server, game, how = cpupin.plan_split(*topology(6, 8))
        self.assertEqual(server, {10, 11} | set(range(12, 20)))
        # 4P+4E at "8 cores": at most 4 physical cores (r256b: 5 of 8), one P-core and three E-cores
        server, game, how = cpupin.plan_split(*topology(4, 4), want=8)
        self.assertEqual(server, {6, 7, 9, 10, 11})
        self.assertIn("leaves the game 3 fast cores", how)
        # one fast core numbered last (r256b): never the server's, at any count or mode
        cores, caps = topology(1, 8, layout="fast-last")
        for mode in ("auto", "performance", "efficiency"):
            for want in (0, 1, 4, 8):
                server, game, how = cpupin.plan_split(cores, caps, want=want, mode=mode)
                self.assertTrue(set(cores[-1][1]) <= game, (mode, want, how))
        # 4P+4E auto: the E-cores only, the game keeps its 4 P-cores
        self.assertEqual(cpupin.plan_split(*topology(4, 4))[0], {8, 9, 10, 11})

    def test_auto_more_p_cores_only_while_short_of_the_share(self):
        """tq259 round 4 (Codex r259c #4; decided: the policy is "every E-core + at least one P-core", the capacity
        top-up to the share k is intended): auto without a count takes a P-core past the first only while the worth
        held (fast 1.0, slow its capacity) is under k. Pinned: 10P+2E at the usual share -> 2P+2E; 8P+4E at the small
        machine's share -> 3P+4E (half of the CPU threads stops the fourth)."""
        server, game, how = cpupin.plan_split(*topology(10, 2))
        self.assertEqual(server, {16, 17, 18, 19, 20, 21}, how)
        self.assertIn("auto: 2 slow + 2 fast", how)
        import budget
        server, game, how = cpupin.plan_split(*topology(8, 4), share=budget.SMALL_SERVER_SHARE)
        self.assertEqual(server, set(range(10, 20)), how)
        self.assertIn("auto: 4 slow + 3 fast", how)
        checked = 0
        for name, cores, caps in plan_grid():
            if len(set(caps)) < 2 or len(cores) < 4:
                continue
            ncaps = [c / max(caps) for c in caps]
            for share in (cpupin.SERVER_SHARE, 0.5):
                server = cpupin.plan_split(cores, caps, share, 0, "auto")[0]
                k = cpupin._k(cores, share, 0)
                held = [cap for (_, cpus), cap in zip(cores, ncaps) if set(cpus) <= server]
                nfast = sum(1 for cap in held if cap >= 1.0)
                worth = sum(min(1.0, cap) for cap in held)
                with self.subTest(name, share=share):
                    if nfast >= 2:          # (the last P-core was taken while the worth before it was short of k)
                        self.assertLess(worth - 1.0, k, server)
                checked += 1
        self.assertGreater(checked, 1000)


class GamePidsTest(unittest.TestCase):
    def test_native_game_only(self):
        # tq259: dev's scan, the native game only (its CEF helpers carry --type=); the Windows game under Wine / Proton
        # beside a native server is not pinned (out of scope, as on dev: r256a P3's scan was taken out with the rest)
        import io
        procs = {"11": ("/usr/bin/BeamNG.drive.x64", b"BeamNG.drive.x64\0"),
                 "12": ("/proton/bin/wine64-preloader", b"Z:\\games\\BeamNG.drive\\Bin64\\BeamNG.drive.x64.exe\0"),
                 "13": ("/proton/bin/wine64-preloader", b"C:\\x\\BeamNG.drive.x64.exe\0--type=gpu-process\0"),
                 "14": ("/proton/bin/wine64-preloader", b"C:\\windows\\system32\\services.exe\0"),
                 "15": ("/usr/bin/bash", b"bash\0BeamNG.drive.x64.exe\0")}
        real_open = open

        def fake_open(path, *a, **k):
            parts = str(path).split("/")
            if len(parts) == 4 and parts[1] == "proc" and parts[3] == "cmdline":
                return io.BytesIO(procs[parts[2]][1])
            return real_open(path, *a, **k)
        with mock.patch.object(cpupin, "WIN", False), \
                mock.patch.object(cpupin.os, "listdir", return_value=list(procs) + ["self"]), \
                mock.patch.object(cpupin.os, "stat", return_value=mock.Mock(st_uid=getattr(os, "getuid", int)())), \
                mock.patch.object(cpupin.os, "readlink", side_effect=lambda p: procs[p.split("/")[2]][0]), \
                mock.patch("builtins.open", side_effect=fake_open):
            self.assertEqual(cpupin.game_pids(), [11])


def pmu_files(cores, fast_ids, lp_ids=()):
    """The hybrid PMU lists of a machine: fast_ids' CPUs cpu_core, lp_ids' cpu_lowpower, the rest cpu_atom."""
    allc = sorted(c for _, cs in cores for c in cs)
    lists = {"cpu_core": [c for c in allc if c in fast_ids], "cpu_lowpower": [c for c in allc if c in lp_ids]}
    lists["cpu_atom"] = [c for c in allc if c not in fast_ids and c not in lp_ids]
    return {f"/sys/devices/{k}/cpus": kernel_list(v) for k, v in lists.items() if v}


def kernel_list(ids):
    """The kernel's own text of a cpu list (bitmap_list_string, "%*pbl\n"): every maximal run of consecutive ids as
    one item, "lo-hi" when it holds two or more."""
    items, ids = [], sorted(ids)
    for c in ids:
        if items and items[-1][1] == c - 1:
            items[-1][1] = c
        else:
            items.append([c, c])
    return ",".join(f"{a}-{b}" if b > a else f"{a}" for a, b in items) + "\n"


class FakeProcess:
    """This process's CPU set and threads (Linux sched_*affinity / Windows mask calls): what start_split sees."""

    def __init__(self, cores, tasks=1, readback=None, fail=False, start=None, sticky=False, later=None):
        # readback: what reads back after the first write (sticky: after every write); fail: every write refused,
        # "first": the first only; later: what the CPU set reads as after the first read (a cpuset changed meanwhile)
        self.cores, self.tasks, self.readback, self.fail, self.sticky = cores, tasks, readback, fail, sticky
        self.cur = frozenset(start if start is not None else (c for _, cs in cores for c in cs))
        self.calls, self.reads, self.later, self.topology = [], 0, later, True

    def get(self, pid=0):
        self.reads += 1
        if self.readback is not None and (len(self.calls) == 1 or self.sticky and self.calls):
            return set(self.readback)
        if self.later is not None and self.reads > 1 and not self.calls:
            return set(self.later)
        return set(self.cur)

    def set(self, pid, cpus):
        self.calls.append(frozenset(cpus))
        if self.fail is True or self.fail == "first" and len(self.calls) == 1:
            raise OSError(22, "Invalid argument")
        self.cur = frozenset(cpus)

    def win_set(self, pid, cpus):
        try:
            self.set(pid, cpus)
        except OSError:
            return 0
        return 1

    def siblings(self, usable=None):
        use = self.cur if usable is None else set(usable)
        return [(k, [c for c in cs if c in use]) for k, cs in self.cores if any(c in use for c in cs)]

    def topo(self, cpus):
        """cpupin._topology: each CPU's core key (topology False: every CPU unreadable)."""
        key = {c: k for k, cs in self.cores for c in cs}
        return {c: (key[c] if self.topology else None) for c in cpus}

    def masks(self, verdict=None):
        return [sum(1 << c for c in cs) for _, cs in self.cores]

    def patches(self, read, win=False, cpu_sets=True, win_records=None):
        ps = [mock.patch.object(cpupin, "WIN", win),
              mock.patch.object(cpupin, "_siblings", side_effect=self.siblings),
              mock.patch.object(cpupin, "_read_sys", side_effect=read),
              mock.patch.object(cpupin, "_tasks", return_value=self.tasks),
              mock.patch.object(cpupin, "_topology", side_effect=self.topo)]
        if win:
            ps += [mock.patch.object(cpupin, "_win_own_mask", side_effect=lambda: frozenset(self.get())),
                   mock.patch.object(cpupin, "_win_cpu_sets_clear", return_value=cpu_sets),
                   mock.patch.object(cpupin, "_win_set", side_effect=self.win_set),
                   mock.patch.object(cpupin, "_win_core_masks", side_effect=self.masks),
                   mock.patch.object(cpupin, "_win_core_classes", return_value=win_records or [])]
        else:
            ps += [mock.patch.object(cpupin.os, "sched_getaffinity", side_effect=self.get, create=True),
                   mock.patch.object(cpupin.os, "sched_setaffinity", side_effect=self.set, create=True)]
        return ps


class StartSplitTest(unittest.TestCase):
    """tq259: one plan, put on the whole server process once at its start (cpupin.start_split)."""

    def setUp(self):
        p = mock.patch.dict(os.environ, {"BNGE_SERVER_CORES": "", cpupin.CORE_CLASS_ENV: ""})
        p.start()
        self.addCleanup(p.stop)
        for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
            d.clear()
            self.addCleanup(d.clear)

    def run_start(self, proc, files, **kw):
        ps = proc.patches(sys_reader(files), **kw)
        for p in ps:
            p.start()
        try:
            return cpupin.start_split()
        finally:
            for p in reversed(ps):
                p.stop()

    def hybrid_pmu(self, p=6, e=8):
        cores, files = hybrid(p, e)
        return cores, dict(files, **pmu_files(cores, set(range(2 * p))))

    def test_one_thread_two_classes_whole_process(self):
        cores, files = self.hybrid_pmu()
        proc = FakeProcess(cores)
        s = self.run_start(proc, files)
        self.assertEqual(s.server, {10, 11} | set(range(12, 20)), "13600K auto: every E-core and one P-core")
        self.assertEqual(proc.calls, [frozenset(s.server)], "one write, the whole process (its one thread)")
        self.assertIsNone(s.error)
        self.assertEqual(cpupin.FAST["cpus"], frozenset(range(12)))
        self.assertIn("6 fast + 8 slow", cpupin.describe())
        # a second call: the first result, nothing written again
        self.assertIs(self.run_start(proc, files), s)
        self.assertEqual(len(proc.calls), 1)

    def test_more_threads_or_unreadable_is_the_split_of_one_class(self):
        for tasks, why in ((2, "2 threads: one class"), (40, "40 threads: one class"),
                           (None, "threads unreadable: one class"), (0, "threads unreadable: one class")):
            with self.subTest(tasks=tasks):
                for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
                    d.clear()
                cores, files = self.hybrid_pmu()
                proc = FakeProcess(cores, tasks=tasks)
                s = self.run_start(proc, files)
                old = old_split(cores)
                self.assertEqual((s.server, s.game), old, "dev's positional split")
                self.assertEqual(proc.calls, [frozenset(old[0])], "dev's pin_self")
                self.assertFalse(cpupin.FAST)
                self.assertIn(why, cpupin.describe())

    def test_read_back_mismatch_puts_the_start_set_back(self):
        cores, files = self.hybrid_pmu()
        start = frozenset(c for _, cs in cores for c in cs)
        for name, proc in (("read back other", FakeProcess(cores, readback={0, 1})),
                           ("write refused", FakeProcess(cores, fail="first"))):
            with self.subTest(name):
                for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
                    d.clear()
                s = self.run_start(proc, files)
                self.assertEqual(s, cpupin.NO_SPLIT, "no split: the game left, idle scheduling (earthd)")
                self.assertEqual(proc.calls[-1], start, "the start set put back")
                self.assertEqual(proc.cur, start, "and it read back")
                self.assertFalse(cpupin.FAST)
                self.assertIn("not applied", cpupin.describe())
        # r259 #2: a put-back that does not read back (every write refused, or the set stuck elsewhere) is said apart
        for name, proc in (("every write refused", FakeProcess(cores, fail=True)),
                           ("stuck", FakeProcess(cores, readback={0, 1}, sticky=True))):
            with self.subTest(name):
                for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
                    d.clear()
                s = self.run_start(proc, files)
                self.assertEqual((s.server, s.game, s.cap), (None, None, None))
                self.assertIsInstance(s.error, OSError, "earthd warns: the server may be left narrowed")
                self.assertIn("not confirmed back", str(s.error))
                self.assertFalse(cpupin.FAST)
                self.assertIn("not confirmed back", cpupin.describe())

    def test_one_class_pin_error_keeps_the_plan_as_dev(self):
        cores = [((0, c), [c, c + 8]) for c in range(8)]
        proc = FakeProcess(cores, fail=True)
        s = self.run_start(proc, {})
        self.assertEqual((s.server, s.game), old_split(cores))
        self.assertIsInstance(s.error, OSError, "earthd: 'could not split the cores', the game not pinned (as dev)")

    def test_native_threads_from_the_starting_topology(self):
        # 8 cores: no cap of its own; counted after the pin it would see the server's 2 cores and say 2
        cores = [((0, c), [c, c + 8]) for c in range(8)]
        proc = FakeProcess(cores)
        s = self.run_start(proc, {})
        self.assertEqual(s.server, {6, 7, 14, 15})
        self.assertIsNone(s.cap)
        deck = [((0, c), [c, c + 4]) for c in range(4)]
        for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
            d.clear()
        with mock.patch.object(cpupin, "SERVER_SHARE", 0.5):
            proc = FakeProcess(deck)
            ps = proc.patches(sys_reader({}))
            for p in ps:
                p.start()
            try:
                s = cpupin.start_split(0.5)
            finally:
                for p in reversed(ps):
                    p.stop()
        self.assertEqual((s.server, s.cap), ({2, 3, 6, 7}, 2))

    def test_infeasible_two_classes_is_no_split(self):
        cores = [((0, 0), [0]), ((0, 1), [1]), ((0, 2), [2]), ((0, 3), [3, 4, 5, 6])]
        caps = [1.0, 1.0, 1.0, 0.6]
        self.assertEqual(cpupin.plan_split(cores, caps)[:2], (None, None))
        files = capacity_files({0: 1024, 1: 1024, 2: 1024, 3: 600, 4: 600, 5: 600, 6: 600})
        proc = FakeProcess(cores)
        s = self.run_start(proc, files)
        self.assertEqual(s, cpupin.NO_SPLIT)
        self.assertEqual(proc.calls, [], "nothing written")
        self.assertIn("no core fits", cpupin.describe())

    def test_taskset_start_set_is_the_plan_input(self):
        # started inside a taskset of the P-cores only: one class there, the split inside it, said on the line
        cores, files = self.hybrid_pmu()
        proc = FakeProcess(cores, start=range(12))
        s = self.run_start(proc, files)
        inside = [(k, cs) for k, cs in cores if set(cs) <= set(range(12))]
        self.assertEqual((s.server, s.game), old_split(inside))
        self.assertIn("unclear", cpupin.describe(), "the lists name one class inside the set: unclear")

    def windows_records(self, cores, fast_cores):
        return [(0, sum(1 << c for c in cs), 1 if i in fast_cores else 0) for i, (_, cs) in enumerate(cores)]

    def test_windows_process_mask(self):
        cores, files = hybrid(6, 8)
        recs = self.windows_records(cores, set(range(6)))
        for clear in (True, False, None):
            with self.subTest(clear=clear):
                for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
                    d.clear()
                proc = FakeProcess(cores, tasks=None)       # (Windows: the thread count is not asked)
                s = self.run_start(proc, {}, win=True, cpu_sets=clear, win_records=recs)
                if clear:
                    self.assertEqual(s.server, {10, 11} | set(range(12, 20)))
                    self.assertTrue(cpupin.FAST)
                    self.assertEqual(proc.calls, [frozenset(s.server)])
                elif clear is None:
                    self.assertEqual((s.server, s.game), old_split(cores), "CPU Sets unknown: dev's split and write")
                    self.assertFalse(cpupin.FAST)
                    self.assertIn("CPU Sets unreadable", cpupin.describe())
                    self.assertEqual(proc.calls, [frozenset(s.server)])
                else:       # (r259 P1: a CPU Set on the server: no hard mask at all, not dev's either)
                    self.assertEqual(s, cpupin.NO_SPLIT)
                    self.assertFalse(cpupin.FAST)
                    self.assertEqual(proc.calls, [], "nothing written over the CPU Sets")
                    self.assertIn("CPU Sets on the server", cpupin.describe())
        # the mask unreadable (several groups, a failing call): one class
        for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
            d.clear()
        proc = FakeProcess(cores)
        with mock.patch.object(cpupin, "_affinity", return_value=None):
            s = self.run_start(proc, {}, win=True, win_records=recs)
        self.assertEqual((s.server, s.game), old_split(cores))
        self.assertIn("CPU set unreadable", cpupin.describe())

    def test_windows_read_back_mismatch(self):
        cores, _ = hybrid(6, 8)
        proc = FakeProcess(cores, readback={0, 1, 2})
        s = self.run_start(proc, {}, win=True, win_records=self.windows_records(cores, set(range(6))))
        self.assertEqual(s, cpupin.NO_SPLIT)
        self.assertEqual(proc.calls[-1], frozenset(c for _, cs in cores for c in cs))


class DetectionTableTest(unittest.TestCase):
    """tq259: the planner over synthetic machines through the /sys detection: two classes only where they are clear,
    every unclear detection the split of one class (old_split), byte for byte."""

    def setUp(self):
        p = mock.patch.dict(os.environ, {"BNGE_SERVER_CORES": "", cpupin.CORE_CLASS_ENV: ""})
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(cpupin.FAST.clear)
        w = mock.patch.object(cpupin, "WIN", False)     # (these machines are /sys files: the Linux detection, on Windows too)
        w.start()
        self.addCleanup(w.stop)

    def split(self, cores, files, want=""):
        os.environ["BNGE_SERVER_CORES"] = want
        with mock.patch.object(cpupin, "_siblings", return_value=cores):
            server, game = cpupin.split(read=sys_reader(files))
            self.fast = cpupin.plan(read=sys_reader(files)).fast
        self.assertFalse(cpupin.FAST, "planning publishes no FAST")
        return server, game

    def test_table(self):
        def with_pmu(machine, p, lp=()):
            cores, files = machine
            fast = {c for _, cs in cores[:p] for c in cs}
            return cores, dict(files, **pmu_files(cores, fast, lp))
        c12700 = hybrid(8, 4)
        ml = hybrid(6, 8, lp=2)
        inter_cores = [((0, i), [i]) for i in range(12)]           # (P and E numbered alternately, one thread each)
        inter_fast = set(range(0, 12, 2))
        inter_files = capacity_files({c: 1024 if c in inter_fast else 640 for c in range(12)})
        rows = [
            # name, cores, files, expected server set (None: old_split)
            ("12700K 8P+4E capacity", *c12700, {14, 15, 16, 17, 18, 19}),
            ("12700K 8P+4E PMU", *with_pmu(c12700, 8), {14, 15, 16, 17, 18, 19}),
            ("13600K 6P+8E", *hybrid(6, 8), {10, 11} | set(range(12, 20))),
            ("14900K 8P+16E", *hybrid(8, 16), {14, 15} | set(range(18, 32))),
            ("12450H 4P+4E: the game keeps its 4 P", *hybrid(4, 4), {8, 9, 10, 11}),
            ("285K 8P+16E no SMT", *hybrid(8, 16, smt=False), {7} | set(range(13, 24))),
            ("Meteor Lake 6P+8E+2LP PMU", *with_pmu(ml, 6, {20, 21}), "11 CPUs"),
            ("interleaved ids", inter_cores, inter_files, "fast and slow"),
            ("Meteor Lake no PMU: three capacities", *ml, None),
            ("1024/880/450 no PMU", *hybrid(8, 4, lp=2)[:1],
             capacity_files({**{c: 1024 for c in range(16)}, 16: 880, 17: 880, 18: 880, 19: 880, 20: 450, 21: 450}),
             None),
            ("tiers too close (1024/900)", c12700[0], capacity_files({c: 1024 if c < 16 else 900 for c in range(20)}),
             None),
            ("PMU lists incomplete, clean capacities", c12700[0],
             dict(c12700[1], **{"/sys/devices/cpu_core/cpus": "0-15\n", "/sys/devices/cpu_atom/cpus": "16-18\n"}),
             None),
            ("PMU lists overlap, clean capacities", c12700[0],
             dict(c12700[1], **{"/sys/devices/cpu_core/cpus": "0-16\n", "/sys/devices/cpu_atom/cpus": "16-19\n"}),
             None),
            ("PMU one kind only", c12700[0], dict(c12700[1], **{"/sys/devices/cpu_core/cpus": "0-19\n"}), None),
            ("siblings differ (a P-core thread at an E-core value)", c12700[0],
             dict(c12700[1], **capacity_files({1: 640})), None),
            ("capacity inf", c12700[0], dict(c12700[1], **capacity_files({19: "inf"})), None),
            ("capacity nan", c12700[0], dict(c12700[1], **capacity_files({19: "nan"})), None),
            ("max freq only", c12700[0], capacity_files({c: 5000000 if c < 16 else 3800000 for c in range(20)}, "freq"),
             None),
        ]
        for name, cores, files, want in rows:
            with self.subTest(name):
                cpupin.FAST.clear()
                server, game = self.split(cores, files)
                allc = {c for _, cs in cores for c in cs}
                if want is None:
                    self.assertEqual((server, game), old_split(cores))
                    self.assertIsNone(self.fast, "unclear: no class choice anywhere")
                    continue
                self.assertEqual(server | game, allc)
                self.assertFalse(server & game)
                self.assertLessEqual(len(server), len(allc) // 2)
                fast = self.fast
                self.assertGreaterEqual(sum(1 for _, cs in cores if set(cs) <= fast and set(cs) <= game),
                                        min(cpupin.GAME_MIN_FAST, sum(1 for _, cs in cores if set(cs) <= fast)))
                if want == "11 CPUs":
                    self.assertEqual(len(server), 11)
                elif want == "fast and slow":
                    self.assertTrue(server & inter_fast and server - inter_fast, server)
                else:
                    self.assertEqual(server, want)

    def test_explicit_count_overrides_the_floor(self):
        # 12450H 4P+4E, the page's 6 cores: 4 physical cores at most (half), the game down to fewer than 4 P-cores
        # (the user, 2026-12-02: the count overrides the four-P-core floor), never none
        cores, files = hybrid(4, 4)
        server, game = self.split(cores, files, want="6")
        fast_game = [cs for _, cs in cores[:4] if set(cs) <= game]
        self.assertLess(len(fast_game), cpupin.GAME_MIN_FAST)
        self.assertGreaterEqual(len(fast_game), 1)
        self.assertLessEqual(sum(1 for _, cs in cores if set(cs) <= server), 4)
        self.assertIn("BNGE_SERVER_CORES=6", cpupin.describe())
        auto, _ = self.split(cores, files)
        self.assertEqual(auto, {8, 9, 10, 11}, "without the count the game keeps its 4 P-cores")

    def test_one_class_start_split_identical_to_dev(self):
        # every homogeneous machine through start_split (one thread, the whole pin): dev's plan, dev's single write
        for name, cores in HOMOGENEOUS.items():
            for want in ("", "1", "3", "x"):
                with self.subTest(machine=name, want=want), mock.patch.dict(os.environ, {"BNGE_SERVER_CORES": want}):
                    for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
                        d.clear()
                    cpus = [c for _, cs in cores for c in cs]
                    proc = FakeProcess(cores)
                    ps = proc.patches(sys_reader(capacity_files({c: 1024 for c in cpus})))
                    for p in ps:
                        p.start()
                    try:
                        s = cpupin.start_split()
                    finally:
                        for p in reversed(ps):
                            p.stop()
                    old = old_split(cores)
                    self.assertEqual((s.server, s.game), old)
                    self.assertEqual(proc.calls, [frozenset(old[0])] if old[0] and old[1] else [])


class StartInvariantTest(unittest.TestCase):
    """tq259 round 2 (Codex r259-ecore): the whole start invariant, every path. One CPU set snapshot feeds the plan, the
    cap, the rollback and the read-backs; FAST is never published before the class-aware write read back; on Windows
    no hard mask goes over a CPU Set (server at start, game under the class-aware split); a homogeneous machine is
    dev's split, write and cap."""

    def setUp(self):
        p = mock.patch.dict(os.environ, {"BNGE_SERVER_CORES": "", cpupin.CORE_CLASS_ENV: ""})
        p.start()
        self.addCleanup(p.stop)
        for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
            d.clear()
            self.addCleanup(d.clear)

    def start(self, proc, files, **kw):
        for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
            d.clear()
        seen = {"sib": [], "topo": [], "masks": 0, "fast_at_write": [], "fast_after_plan": []}
        real_plan, real_sib, real_topo, real_masks = cpupin.plan, proc.siblings, proc.topo, proc.masks

        def sib(usable=None):
            seen["sib"].append(None if usable is None else frozenset(usable))
            return real_sib(usable)

        def topo(cpus):
            seen["topo"].append(frozenset(cpus))
            return real_topo(cpus)

        def masks(verdict=None):
            seen["masks"] += 1
            return real_masks()
        proc.topo, proc.masks = topo, masks

        def plan(*a, **k):
            out = real_plan(*a, **k)
            seen["fast_after_plan"].append(bool(cpupin.FAST))
            return out

        def watch(fn):
            def w(*a):
                seen["fast_at_write"].append(bool(cpupin.FAST))
                return fn(*a)
            return w
        proc.set, proc.win_set = watch(proc.set), watch(proc.win_set)
        ps = proc.patches(sys_reader(files), **kw) + [mock.patch.object(cpupin, "plan", side_effect=plan)]
        ps[1] = mock.patch.object(cpupin, "_siblings", side_effect=sib)
        for p in ps:
            p.start()
        try:
            return cpupin.start_split(), seen
        finally:
            for p in reversed(ps):
                p.stop()

    def machines(self):
        cores, files = hybrid(6, 8)
        pmu = dict(files, **pmu_files(cores, set(range(12))))
        recs = [(0, sum(1 << c for c in cs), 1 if i < 6 else 0) for i, (_, cs) in enumerate(cores)]
        allc = frozenset(c for _, cs in cores for c in cs)
        e_only = frozenset(range(12, 20))
        inf_cores = [((0, 0), [0]), ((0, 1), [1]), ((0, 2), [2]), ((0, 3), [3, 4, 5, 6])]
        inf_files = capacity_files({0: 1024, 1: 1024, 2: 1024, 3: 600, 4: 600, 5: 600, 6: 600})
        homo = HOMOGENEOUS[next(iter(HOMOGENEOUS))]
        # name, FakeProcess kwargs, files, start kwargs, expected: "classes" / "dev" / "none" / "error"
        return [
            ("linux two classes", dict(cores=cores), pmu, {}, "classes"),
            ("linux refused once", dict(cores=cores, fail="first"), pmu, {}, "none"),
            ("linux read back other", dict(cores=cores, readback={0, 1}), pmu, {}, "none"),
            ("linux stuck", dict(cores=cores, readback={0, 1}, sticky=True), pmu, {}, "error"),
            ("linux every write refused", dict(cores=cores, fail=True), pmu, {}, "error"),
            ("linux 2 threads", dict(cores=cores, tasks=2), pmu, {}, "dev"),
            ("linux E-cores only (taskset)", dict(cores=cores, start=e_only), pmu, {}, "dev"),
            ("linux infeasible", dict(cores=inf_cores), inf_files, {}, "none"),
            ("linux homogeneous", dict(cores=homo), {}, {}, "dev"),
            ("windows two classes", dict(cores=cores, tasks=None), {}, dict(win=True, win_records=recs), "classes"),
            ("windows CPU Sets unknown", dict(cores=cores, tasks=None), {},
             dict(win=True, win_records=recs, cpu_sets=None), "dev"),
            ("windows CPU Sets present", dict(cores=cores, tasks=None), {},
             dict(win=True, win_records=recs, cpu_sets=False), "none"),
            ("windows E-cores only mask", dict(cores=cores, tasks=None, start=e_only), {},
             dict(win=True, win_records=recs), "dev"),
            ("windows E-cores only mask, refused", dict(cores=cores, tasks=None, start=e_only, fail=True), {},
             dict(win=True, win_records=recs), "dev"),
            ("windows read back other", dict(cores=cores, tasks=None, readback={0, 1}), {},
             dict(win=True, win_records=recs), "none"),
        ], allc

    def test_fast_never_published_before_the_write_reads_back(self):
        rows, _ = self.machines()
        for name, pk, files, kw, want in rows:
            with self.subTest(name):
                proc = FakeProcess(**pk)
                s, seen = self.start(proc, files, **kw)
                self.assertNotIn(True, seen["fast_after_plan"], "planning publishes nothing")
                self.assertNotIn(True, seen["fast_at_write"], "no write ever sees FAST published")
                self.assertEqual(bool(cpupin.FAST), want == "classes")
                if want == "classes":
                    self.assertEqual(proc.cur, frozenset(s.server), "FAST only with the server's set in force")
                    self.assertEqual(len(proc.calls), 1)
                elif want == "dev":
                    start = frozenset(pk.get("start") or (c for _, cs in pk["cores"] for c in cs))
                    inside = [(k, [c for c in cs if c in start]) for k, cs in pk["cores"] if set(cs) & start]
                    self.assertEqual((s.server, s.game), old_split(inside), "dev's positional split")
                    self.assertEqual(proc.calls, [frozenset(s.server)] if s.server else [], "dev's one write")
                elif want == "none":
                    self.assertEqual(s, cpupin.NO_SPLIT)
                    start = frozenset(pk.get("start") or (c for _, cs in pk["cores"] for c in cs))
                    self.assertEqual(proc.cur, start, "nothing in force but the start set (put back and read back)")
                else:
                    self.assertIsNone(s.server)
                    self.assertIn("not confirmed back", str(s.error))

    def test_topology_unreadable_is_the_split_of_one_class(self):
        # (own adversarial pass, Codex r259 #7: _siblings' guessed key can merge CPUs of different cores)
        cores, files = hybrid(6, 8)
        proc = FakeProcess(cores)
        proc.topology = False
        s, _ = self.start(proc, dict(files, **pmu_files(cores, set(range(12)))))
        guessed = [((0, c), [c]) for _, cs in cores for c in cs]       # (dev's _siblings: a core per unreadable CPU)
        self.assertEqual((s.server, s.game), old_split(guessed))
        self.assertEqual(proc.calls, [frozenset(s.server)])
        self.assertFalse(cpupin.FAST)
        self.assertIn("core topology unreadable", cpupin.describe())
        self.assertTrue(isinstance(cpupin._topology([0]), dict))      # (the real reader runs)

    def test_one_snapshot_feeds_plan_cap_rollback_and_read_back(self):
        # the CPU set reads differently after the first read (a cpuset changed during the start): every use is the
        # first read's set (r259 #2: three reads could disagree)
        cores, files = hybrid(6, 8)
        pmu = dict(files, **pmu_files(cores, set(range(12))))
        allc = frozenset(c for _, cs in cores for c in cs)
        for name, extra, kw in (("linux", {}, {}), ("linux mismatch", dict(readback={0, 1}), {}),
                                ("windows", dict(tasks=None), dict(win=True, win_records=[
                                    (0, sum(1 << c for c in cs), 1 if i < 6 else 0)
                                    for i, (_, cs) in enumerate(cores)])),
                                ("windows mismatch", dict(tasks=None, readback={0, 1}), dict(win=True, win_records=[
                                    (0, sum(1 << c for c in cs), 1 if i < 6 else 0)
                                    for i, (_, cs) in enumerate(cores)]))):
            with self.subTest(name):
                proc = FakeProcess(cores, later=set(range(8)), **extra)
                s, seen = self.start(proc, pmu if not kw else {}, **kw)
                self.assertEqual(cpupin._START["cpus"], allc, "the snapshot: the first read")
                self.assertEqual(seen["sib"], [], "no second topology read (round 3: _snapshot's one read)")
                if kw:
                    self.assertEqual(seen["masks"], 1, "the cores' masks read once")
                else:
                    self.assertEqual(seen["topo"], [allc], "the topology read once, of the snapshot's CPUs")
                if "mismatch" in name:
                    self.assertEqual(proc.calls[-1], allc, "the rollback writes the snapshot")
                    self.assertEqual(s, cpupin.NO_SPLIT)
                else:
                    self.assertEqual(s.server, {10, 11} | set(range(12, 20)), "planned from the snapshot")
                    self.assertIsNone(s.cap, "14 cores: no cap, counted from the snapshot's cores")

    def test_homogeneous_is_dev_split_write_and_cap(self):
        for name, cores in HOMOGENEOUS.items():
            for share in (cpupin.SERVER_SHARE, 0.5):
                for win in (False, True):
                    with self.subTest(machine=name, share=share, win=win):
                        for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
                            d.clear()
                        proc = FakeProcess(cores, tasks=None if win else 1)
                        kw = dict(win=True, win_records=[(0, sum(1 << c for c in cs), 0) for _, cs in cores]) \
                            if win else {}
                        ps = proc.patches(sys_reader({}), **kw)
                        for p in ps:
                            p.start()
                        try:
                            old = old_split(cores, share)
                            dev_cap = cpupin.native_threads(old[0] if old[1] else None)    # (dev: before its pin)
                            s = cpupin.start_split(share)
                        finally:
                            for p in reversed(ps):
                                p.stop()
                        self.assertEqual((s.server, s.game), old)
                        self.assertEqual(s.cap, dev_cap)
                        self.assertIsNone(s.error)
                        self.assertEqual(proc.calls, [frozenset(old[0])] if old[0] else [])
                        self.assertFalse(cpupin.FAST)

    def test_windows_game_mask_only_over_clear_cpu_sets(self):
        writes = []
        clear = {10: True, 11: False, 12: None}
        with mock.patch.object(cpupin, "WIN", True), \
                mock.patch.object(cpupin, "game_pids", return_value=[10, 11, 12]), \
                mock.patch.object(cpupin, "_win_cpu_sets_clear", side_effect=lambda pid: clear[pid]), \
                mock.patch.object(cpupin, "_win_set", side_effect=lambda pid, cpus: writes.append(pid) or 1):
            cpupin.FAST["cpus"] = frozenset(range(12))     # (the class-aware split in force)
            cpupin._START["split"] = cpupin.Split({4, 5}, {0, 1, 2, 3}, None, None)
            self.assertEqual(cpupin.pin_game({0, 1, 2, 3}), 1)
            self.assertEqual(writes, [10], "CPU Sets present (11) or unknown (12): the game process left alone")
            writes.clear()
            self.assertEqual(cpupin.pin_game({0, 1}), 0)
            self.assertEqual(writes, [], "no squeeze (a set not the start's game set) under the class-aware split")
            cpupin.FAST.clear()                             # (dev's split of one class: dev's writes)
            self.assertEqual(cpupin.pin_game({0, 1, 2, 3}), 3)
            self.assertEqual(writes, [10, 11, 12])

    def test_win_cpu_sets_clear_reads_process_and_every_thread(self):
        import ctypes

        class Fn:
            def __init__(self, fn):
                self.fn = fn

            def __call__(self, *a):
                return self.fn(*a)

        def k32(proc_sets, thread_sets, open_thread=True, open_proc=True):
            err = {"e": 0}

            def query(n):
                def f(h, buf, size, need):
                    v = n(h) if callable(n) else n
                    if v is None:
                        err["e"] = 5
                        return 0
                    if v == 0:
                        return 1
                    need._obj.value = v
                    err["e"] = 122
                    return 0
                return f
            k = mock.Mock()
            k.GetCurrentProcess = Fn(lambda: -1)
            k.OpenProcess = Fn(lambda acc, inh, pid: 7 if open_proc else 0)
            k.OpenThread = Fn(lambda acc, inh, tid: tid if open_thread else 0)
            k.CloseHandle = Fn(lambda h: 1)
            k.GetProcessDefaultCpuSets = Fn(query(proc_sets))
            k.GetThreadSelectedCpuSets = Fn(query(lambda h: thread_sets.get(h, 0)))
            return k, err
        cases = [("clear", dict(proc_sets=0, thread_sets={}), [100, 101], True),
                 ("process default sets", dict(proc_sets=2, thread_sets={}), [100], False),
                 ("process query fails", dict(proc_sets=None, thread_sets={}), [100], None),
                 ("a thread selected one", dict(proc_sets=0, thread_sets={101: 1}), [100, 101], False),
                 ("a thread query fails", dict(proc_sets=0, thread_sets={101: None}), [100, 101], None),
                 ("a thread cannot be opened", dict(proc_sets=0, thread_sets={}, open_thread=False), [100], None),
                 ("no thread listed", dict(proc_sets=0, thread_sets={}), [], None),
                 ("the process cannot be opened", dict(proc_sets=0, thread_sets={}, open_proc=False), [100], None)]
        for name, kk, tids, want in cases:
            for pid in (None, 4242):
                if name == "the process cannot be opened" and pid is None:
                    continue        # (this process: its pseudo handle, never opened)
                with self.subTest(name, pid=pid):
                    k, err = k32(**kk)
                    with mock.patch.object(cpupin, "_k32", return_value=k), \
                            mock.patch.object(cpupin, "_win_threads", return_value=(tids, True)), \
                            mock.patch.object(ctypes, "get_last_error", side_effect=lambda: err["e"], create=True):
                        self.assertIs(cpupin._win_cpu_sets_clear(pid), want)

    def test_settings_read_once_for_split_and_start_view(self):
        # r259 #5: the restart page's start-time view is the read the split used, not a second read after the
        # network setup (a choice changed meanwhile is a pending restart)
        import json
        import tempfile
        import srvrestart
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "settings"))
            path = os.path.join(d, "settings", "beamngEarth.json")
            with open(path, "w") as f:
                json.dump({"serverCoreClass": "efficiency"}, f)
            first = cpupin.settings_file(d)
            env = {}
            cpupin.apply_player_settings(d, 5, 5, env, d=first)
            with open(path, "w") as f:
                json.dump({"serverCoreClass": "performance"}, f)
            out, _ = srvrestart.start_view(d, environ=env, settings=first)
            self.assertEqual((env[cpupin.CORE_CLASS_ENV], out["serverCoreClass"]), ("efficiency", "efficiency"))
            self.assertEqual(srvrestart.start_view(d, environ=env)[0]["serverCoreClass"], "performance",
                             "(no snapshot given: read now, as before)")


class Round3FailFirstTest(unittest.TestCase):
    """tq259 round 3 (Codex r259b-ecore): the reproductions, fail-first."""

    def setUp(self):
        p = mock.patch.dict(os.environ, {"BNGE_SERVER_CORES": "", cpupin.CORE_CLASS_ENV: ""})
        p.start()
        self.addCleanup(p.stop)
        for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
            d.clear()
            self.addCleanup(d.clear)

    def test_windows_cpu_sets_checked_when_the_mask_is_unreadable(self):
        # P1: GetProcessAffinityMask unreadable skipped the CPU Sets query; a legacy mask went over a CPU Set
        cores, _ = hybrid(6, 8)
        masks = [sum(1 << c for c in cs) for _, cs in cores]
        writes, queried = [], []
        with mock.patch.object(cpupin, "WIN", True), \
                mock.patch.object(cpupin, "_win_own_mask", return_value=None), \
                mock.patch.object(cpupin, "_win_core_masks", return_value=masks), \
                mock.patch.object(cpupin, "_win_cores", side_effect=lambda usable=None: cpupin.cores_from_masks(
                    masks, usable)), \
                mock.patch.object(cpupin, "_win_cpu_sets_clear",
                                  side_effect=lambda pid: queried.append(pid) or False), \
                mock.patch.object(cpupin, "_win_set", side_effect=lambda pid, cpus: writes.append(cpus) or 1):
            s = cpupin.start_split()
        self.assertEqual(queried, [None], "the server's CPU Sets read whatever its mask read")
        self.assertEqual(writes, [], "a CPU Set on the server: nothing written")
        self.assertIsNone(s.server)

    def win_k32(self, proc_sets, thread_sets, entries=(), end_error=18, first_error=18, sizes=None, open_proc=True):
        """A kernel32 of a process whose default CPU Sets count is proc_sets and whose threads' are thread_sets
        ({tid: count, None: the query fails, "closed": OpenThread fails}); entries: the Toolhelp list
        [(tid, owner pid)], ended by end_error (18: ERROR_NO_MORE_FILES)."""
        import ctypes
        err = {"e": 0}
        it = {"i": 0}

        class Fn:
            def __init__(self, fn):
                self.fn = fn

            def __call__(self, *a):
                return self.fn(*a)

        def query(get):
            def f(h, buf, size, need):
                v = get(h)
                if v is None:
                    err["e"] = 5
                    return 0
                if v == 0:
                    return 1
                need._obj.value = v
                err["e"] = 122
                return 0
            return f

        def entry(ref):
            if it["i"] >= len(entries):
                err["e"] = end_error if it["i"] else first_error
                return 0
            tid, owner = entries[it["i"]]
            ref._obj.th32ThreadID, ref._obj.th32OwnerProcessID = tid, owner
            if sizes is not None:
                ref._obj.dwSize = sizes[it["i"]]
            it["i"] += 1
            return 1
        k = mock.Mock()
        k.GetCurrentProcess = Fn(lambda: -1)
        k.OpenProcess = Fn(lambda acc, inh, pid: 7 if open_proc else 0)
        k.OpenThread = Fn(lambda acc, inh, tid: 0 if thread_sets.get(tid) == "closed" else tid)
        k.CloseHandle = Fn(lambda h: 1)
        k.CreateToolhelp32Snapshot = Fn(lambda flags, pid: 99)
        k.Thread32First = Fn(lambda snap, ref: entry(ref))
        k.Thread32Next = Fn(lambda snap, ref: entry(ref))
        k.GetProcessDefaultCpuSets = Fn(query(lambda h: proc_sets))
        k.GetThreadSelectedCpuSets = Fn(query(lambda h: thread_sets.get(h, 0)))
        return k, err

    def cpu_sets(self, pid, **kw):
        import ctypes
        k, err = self.win_k32(**kw)
        with mock.patch.object(cpupin, "_k32", return_value=k), \
                mock.patch.object(ctypes, "get_last_error", side_effect=lambda: err["e"], create=True):
            return cpupin._win_cpu_sets_clear(pid)

    def test_round4_a_missing_query_never_hides_the_others_positive(self):
        """Codex r259c P3: a missing thread-query entry point kept the readable positive process query from running
        (and the reverse); each query is set up apart."""
        import ctypes
        me = os.getpid()
        for missing, kw, want in (
                ("GetThreadSelectedCpuSets", {"proc_sets": 2, "thread_sets": {}}, False),
                ("GetThreadSelectedCpuSets", {"proc_sets": 0, "thread_sets": {}}, None),
                ("GetProcessDefaultCpuSets", {"proc_sets": 0, "thread_sets": {5: 1}}, False),
                ("GetProcessDefaultCpuSets", {"proc_sets": 0, "thread_sets": {5: 0}}, None)):
            with self.subTest(missing=missing, kw=kw):
                k, err = self.win_k32(entries=[(5, me)], **kw)
                delattr(k, missing)
                with mock.patch.object(cpupin, "_k32", return_value=k), \
                        mock.patch.object(ctypes, "get_last_error", side_effect=lambda: err["e"], create=True):
                    self.assertIs(cpupin._win_cpu_sets_clear(None), want)

    def test_round4_a_walk_exception_keeps_the_ids_collected(self):
        """Codex r259c P3: an exception in the Toolhelp walk after a valid TID dropped it before its query."""
        import ctypes
        me = os.getpid()
        k, err = self.win_k32(proc_sets=0, thread_sets={5: 3}, entries=[(5, me)])

        def boom(snap, ref):
            raise OSError("walk")
        k.Thread32Next = boom
        with mock.patch.object(cpupin, "_k32", return_value=k), \
                mock.patch.object(ctypes, "get_last_error", side_effect=lambda: err["e"], create=True):
            self.assertEqual(cpupin._win_threads(me), ([5], False))
        k, err = self.win_k32(proc_sets=0, thread_sets={5: 3}, entries=[(5, me)])
        k.Thread32Next = boom
        with mock.patch.object(cpupin, "_k32", return_value=k), \
                mock.patch.object(ctypes, "get_last_error", side_effect=lambda: err["e"], create=True):
            self.assertIs(cpupin._win_cpu_sets_clear(None), False, "the listed thread's CPU Set is seen")
        k, err = self.win_k32(proc_sets=0, thread_sets={5: 0}, entries=[(5, me)])
        k.Thread32Next = boom
        with mock.patch.object(cpupin, "_k32", return_value=k), \
                mock.patch.object(ctypes, "get_last_error", side_effect=lambda: err["e"], create=True):
            self.assertIsNone(cpupin._win_cpu_sets_clear(None), "a list cut short is never clear")

    def test_a_cpu_set_after_an_unreadable_thread_is_found(self):
        # P1: the first unreadable thread returned None before a later thread's CPU Set was seen
        for bad in (None, "closed"):
            with self.subTest(bad=bad):
                self.assertIs(self.cpu_sets(4242, proc_sets=0, thread_sets={100: bad, 101: 1},
                                            entries=[(100, 4242), (101, 4242)]), False)
        self.assertIs(self.cpu_sets(4242, proc_sets=None, thread_sets={101: 2},
                                    entries=[(100, 4242), (101, 4242)]), False, "after an unreadable process query")

    def test_thread_list_complete_only_on_no_more_files(self):
        # P1: any Thread32Next failure ended the list; a partial list could read clear
        self.assertIs(self.cpu_sets(4242, proc_sets=0, thread_sets={}, entries=[(100, 4242)], end_error=18), True)
        self.assertIsNone(self.cpu_sets(4242, proc_sets=0, thread_sets={}, entries=[(100, 4242)], end_error=31))
        self.assertIsNone(self.cpu_sets(4242, proc_sets=0, thread_sets={}, entries=[], first_error=6),
                          "Thread32First failing: nothing listed")
        self.assertIsNone(self.cpu_sets(4242, proc_sets=0, thread_sets={}, entries=[(100, 4242), (101, 4242)],
                                        sizes=[28, 12]), "an entry too short for its owner pid: incomplete")

    @unittest.skipUnless(hasattr(os, "sched_getaffinity"), "Linux")
    def test_topology_read_once(self):
        # P2: _topology_known and _siblings read the topology apart; CPU 11 readable then not split siblings 10/11
        import io
        counts = {}

        def sim_open(path, *a, **k):
            bits = path.split("/")
            if bits[-2] != "topology":
                raise AssertionError(path)
            cpu = int(bits[-3][3:])
            if bits[-1] == "core_id":
                counts[cpu] = counts.get(cpu, 0) + 1
                if cpu == 11 and counts[cpu] == 2:
                    raise OSError("core_id gone between two reads")
                return io.StringIO(str(cpu // 2 if cpu < 12 else cpu + 20))
            return io.StringIO("0")
        files = {"/sys/devices/cpu_core/cpus": "0-11", "/sys/devices/cpu_atom/cpus": "12-19"}
        masks = [frozenset(range(20))]
        with mock.patch.object(cpupin, "WIN", False), mock.patch.object(cpupin, "_tasks", return_value=1), \
                mock.patch.object(cpupin, "_read_sys", side_effect=files.get), \
                mock.patch.object(os, "sched_getaffinity", side_effect=lambda _: masks[-1]), \
                mock.patch.object(os, "sched_setaffinity", side_effect=lambda _, c: masks.append(frozenset(c))), \
                mock.patch.object(cpupin, "open", create=True, side_effect=sim_open):
            s = cpupin.start_split()
        self.assertEqual(max(counts.values()), 1, "each CPU's topology read once")
        self.assertEqual(10 in s.server, 11 in s.server, "siblings on one side")

    def test_windows_cores_must_cover_the_start_set(self):
        # P2: core masks not covering the process mask: the class plan dropped CPUs 0 and 1 from both sets
        cores, _ = hybrid(6, 8)
        part = cores[1:]
        masks = [sum(1 << c for c in cs) for _, cs in part]
        recs = [(0, m, 1 if i < 5 else 0) for i, m in enumerate(masks)]
        proc = FakeProcess(cores, tasks=None)
        ps = proc.patches(sys_reader({}), win=True, win_records=recs)
        del ps[1]                   # (the real _siblings: the cores from the masks, as Windows reads them)
        ps += [mock.patch.object(cpupin, "_win_core_masks", return_value=masks),
               mock.patch.object(cpupin, "_win_cores", side_effect=lambda usable=None: cpupin.cores_from_masks(
                   masks, usable))]
        for p in ps:
            p.start()
        try:
            s = cpupin.start_split()
        finally:
            for p in reversed(ps):
                p.stop()
        self.assertFalse(cpupin.FAST, "no class-aware split over a partial topology")
        self.assertEqual((s.server, s.game), old_split(cpupin.cores_from_masks(masks, range(20))), "dev's split")


def fs_open(files, denied=()):
    """cpupin.open for the /sys reader: {path: text}; a path in denied raises PermissionError, any other path missing
    FileNotFoundError (an absent file: the kernel has no such PMU)."""
    import io

    def f(path, *a, **k):
        if path in denied:
            raise PermissionError(13, "Permission denied", path)
        if path not in files:
            raise FileNotFoundError(2, "No such file or directory", path)
        return io.StringIO(files[path])
    return f


class Round4FailFirstTest(unittest.TestCase):
    """tq259 round 4 (Codex r259c-ecore #1, #5 and the Ex parser notes): the reproductions, fail-first."""

    def setUp(self):
        p = mock.patch.dict(os.environ, {"BNGE_SERVER_CORES": "", cpupin.CORE_CLASS_ENV: ""})
        p.start()
        self.addCleanup(p.stop)
        for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
            d.clear()
            self.addCleanup(d.clear)

    def start(self, proc, ps):
        for p in ps:
            p.start()
        try:
            return cpupin.start_split()
        finally:
            for p in reversed(ps):
                p.stop()

    def test_an_unreadable_pmu_list_is_not_an_absent_one(self):
        # #1: cpu_core/cpus denied, the other PMU lists absent, valid cpu_capacity tiers: the numeric fallback ran
        # and the class-aware set was written
        cores, files = hybrid(6, 8)
        proc = FakeProcess(cores)
        ps = proc.patches(sys_reader({})) + [mock.patch.object(cpupin, "_read_sys", side_effect=_REAL_READ_SYS)]
        ps.append(mock.patch.object(cpupin, "open", create=True,
                                    side_effect=fs_open(files, denied={"/sys/devices/cpu_core/cpus"})))
        s = self.start(proc, ps)
        self.assertFalse(cpupin.FAST, "an unreadable detection input: no class-aware write")
        self.assertEqual((s.server, s.game), old_split(cores), "dev's split")
        self.assertIn("unreadable", cpupin.INFO.get("source", ""))

    def test_an_unreadable_capacity_file_is_no_class_plan(self):
        cores, files = hybrid(6, 8)
        proc = FakeProcess(cores)
        ps = proc.patches(sys_reader({})) + [mock.patch.object(cpupin, "_read_sys", side_effect=_REAL_READ_SYS)]
        ps.append(mock.patch.object(cpupin, "open", create=True, side_effect=fs_open(
            files, denied={"/sys/devices/system/cpu/cpu13/cpu_capacity"})))
        s = self.start(proc, ps)
        self.assertFalse(cpupin.FAST)
        self.assertEqual((s.server, s.game), old_split(cores))

    def test_package_minus_one_is_no_class_plan(self):
        # #1: physical_package_id -1 (the kernel's "unknown") on CPU 11: CPUs 10 and 11 went to different sides
        cores, files = hybrid(6, 8)
        proc = FakeProcess(cores)
        key = {c: k for k, cs in cores for c in cs}
        topo = {c: ((-1, key[c][1]) if c == 11 else key[c]) for c in key}
        ps = proc.patches(sys_reader(dict(files, **pmu_files(cores, set(range(12)))))) + [
            mock.patch.object(cpupin, "_topology", side_effect=lambda cpus: {c: topo[c] for c in cpus})]
        s = self.start(proc, ps)
        self.assertFalse(cpupin.FAST, "a sentinel topology: no class-aware write")
        dev_cores = cpupin._group(topo)
        self.assertEqual((s.server, s.game), old_split(dev_cores), "dev's split over dev's grouping of the same read")

    def test_ex_buffer_trailing_bytes_rejected(self):
        buf = CoreClassDetectionTest.slpi_ex([(0b11, 1), (0b100, 0)])
        self.assertEqual(cpupin.parse_core_classes(buf), [(0, 0b11, 1), (0, 0b100, 0)])
        self.assertEqual(cpupin.parse_core_classes(buf + b"\0" * 4), [], "a short trailing record header")

    def test_ex_overlapping_masks_rejected(self):
        self.assertEqual(cpupin.win_cpu_capacities([(0, 0b11, 1), (0, 0b10, 0), (0, 0b100, 0)])[0], {},
                         "a CPU in two cores' records: unclear")


class Round5CapacityReadTest(unittest.TestCase):
    """tq259 round 5 (Codex r259d #1): each CPU's cpu_capacity is read once and judged as a whole: absent on every CPU
    = no numbers (the PMU lists' default worths); malformed, partial or unreadable on ANY CPU = unreadable (dev's
    split), never a stop at the first bad file that hid a later denied one."""

    def setUp(self):
        p = mock.patch.dict(os.environ, {"BNGE_SERVER_CORES": "", cpupin.CORE_CLASS_ENV: ""})
        p.start()
        self.addCleanup(p.stop)
        for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
            d.clear()
            self.addCleanup(d.clear)

    def start(self, cores, files, denied=()):
        proc = FakeProcess(cores)
        ps = proc.patches(sys_reader({})) + [mock.patch.object(cpupin, "_read_sys", side_effect=_REAL_READ_SYS),
                                             mock.patch.object(cpupin, "open", create=True,
                                                               side_effect=fs_open(files, denied=denied))]
        for p in ps:
            p.start()
        try:
            return cpupin.start_split(), proc
        finally:
            for p in reversed(ps):
                p.stop()

    def pmu(self):
        cores, files = hybrid(6, 8)
        return cores, dict(files, **pmu_files(cores, set(range(12))))

    def test_bad_cpu0_and_denied_cpu13_is_dev(self):
        # the reproduction: CPU 0's capacity malformed (or missing), CPU 13's denied, the PMU lists clean: the read
        # stopped at CPU 0, took the numbers as absent, used the default worths and wrote the class-aware set
        for cpu0 in ("bad\n", None, "0\n", "nan\n", "-5\n"):
            with self.subTest(cpu0=cpu0):
                for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
                    d.clear()
                cores, files = self.pmu()
                path0 = "/sys/devices/system/cpu/cpu0/cpu_capacity"
                if cpu0 is None:
                    del files[path0]
                else:
                    files[path0] = cpu0
                s, proc = self.start(cores, files, denied={"/sys/devices/system/cpu/cpu13/cpu_capacity"})
                self.assertFalse(cpupin.FAST, "no class-aware write")
                self.assertEqual((s.server, s.game), old_split(cores), "dev's split")
                self.assertIn("unreadable", cpupin.INFO.get("source", ""))

    def test_any_single_bad_capacity_is_dev(self):
        # every CPU in turn malformed, missing alone, or denied (with the PMU lists and without): never a class plan
        for with_pmu in (True, False):
            for cpu in range(20):
                for kind in ("malformed", "missing", "denied"):
                    with self.subTest(pmu=with_pmu, cpu=cpu, kind=kind):
                        for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
                            d.clear()
                        cores, files = self.pmu() if with_pmu else hybrid(6, 8)
                        path = f"/sys/devices/system/cpu/cpu{cpu}/cpu_capacity"
                        denied = set()
                        if kind == "malformed":
                            files[path] = "1024x\n"
                        elif kind == "missing":
                            del files[path]
                        else:
                            denied = {path}
                        s, _ = self.start(cores, files, denied)
                        self.assertFalse(cpupin.FAST)
                        self.assertEqual((s.server, s.game), old_split(cores))

    def test_wholly_absent_capacities_use_the_default_worths(self):
        cores, files = self.pmu()
        files = {k: v for k, v in files.items() if not k.endswith("/cpu_capacity")}
        s, _ = self.start(cores, files)
        self.assertEqual(cpupin.FAST["cpus"], frozenset(range(12)), "the PMU lists decide, default worths")
        self.assertEqual(s.server, {10, 11} | set(range(12, 20)))
        # and without the PMU lists: no source at all, one class (dev's split)
        cores, files = hybrid(6, 8)
        for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
            d.clear()
        s, _ = self.start(cores, {})
        self.assertFalse(cpupin.FAST)
        self.assertEqual((s.server, s.game), old_split(cores))

    def test_each_capacity_file_read_once(self):
        cores, files = self.pmu()
        seen = []

        def read(path):
            seen.append(path)
            return files.get(path)
        det = cpupin.detect_classes(list(range(20)), read, win=False)
        self.assertTrue(det.ok)
        caps = [p for p in seen if p.endswith("/cpu_capacity")]
        self.assertEqual(sorted(caps), sorted(set(caps)), "no file read twice")
        self.assertEqual(len(caps), 20, "every CPU's file read")
        # a denied file first: the later ones are still read (one view), the result unreadable
        seen.clear()

        def read_denied(path):
            seen.append(path)
            if path.endswith("cpu0/cpu_capacity"):
                raise cpupin.Unreadable(path)
            return files.get(path)
        det = cpupin.detect_classes(list(range(20)), read_denied, win=False)
        self.assertFalse(det.ok)
        self.assertEqual(len([p for p in seen if p.endswith("/cpu_capacity")]), 20)


class Round5WindowsExTest(unittest.TestCase):
    """tq259 round 5 (Codex r259d P3): the GetLogicalProcessorInformationEx query and its records validated whole, and
    caps_for wants a fast core in the CPU set."""

    def ex(self, size_ret=0, err=122, fill=None, ok=1, buf=None):
        import ctypes
        buf = CoreClassDetectionTest.slpi_ex([(0b11, 1), (0b1100, 1), (0b10000, 0), (0b100000, 0)]) \
            if buf is None else buf

        class Fn:
            def __call__(self, rel, out, n):
                if out is None:
                    n._obj.value = len(buf)
                    return size_ret
                ctypes.memmove(out, buf, len(buf))
                n._obj.value = len(buf) if fill is None else fill
                return ok
        k = mock.Mock()
        k.GetLogicalProcessorInformationEx = Fn()
        with mock.patch.object(ctypes, "WinDLL", create=True, return_value=k), \
                mock.patch.object(ctypes, "get_last_error", create=True, return_value=err), \
                mock.patch.object(cpupin.os, "cpu_count", return_value=6):
            return _REAL_WIN_CORE_CLASSES()

    def test_query_statuses(self):
        self.assertEqual(self.ex(), [(0, 0b11, 1), (0, 0b1100, 1), (0, 0b10000, 0), (0, 0b100000, 0)])
        self.assertIsNone(self.ex(size_ret=1), "the sizing call succeeded: not the documented status")
        self.assertIsNone(self.ex(err=5), "the sizing call failed for another reason")
        self.assertIsNone(self.ex(ok=0), "the fill failed")
        rec = len(CoreClassDetectionTest.slpi_ex([(1, 1)]))
        self.assertIsNone(self.ex(fill=3 * rec), "a shorter fill ending on a record boundary (a core dropped)")

    def test_records(self):
        import struct
        good = CoreClassDetectionTest.slpi_ex([(0b11, 1)])
        no_group = bytearray(good)
        struct.pack_into("<H", no_group, 30, 0)
        self.assertEqual(cpupin.parse_core_classes(bytes(no_group)), [], "GroupCount 0")
        self.assertEqual(cpupin.parse_core_classes(CoreClassDetectionTest.slpi_ex([(0b11, 1), (0, 0)])), [],
                         "a core of no CPU")

    def test_caps_for_wants_a_fast_core(self):
        cores = [((0, i), [i]) for i in range(6)]
        det = cpupin.Detected({c: (cpupin.SLOW_WORTH if c < 4 else cpupin.LOWPOWER_WORTH) for c in range(6)},
                              "cpu_core/cpu_atom/cpu_lowpower", True)
        caps, src = cpupin.caps_for(cores, det)
        self.assertIsNone(caps, "E + LP-E only: the E-cores are no fast class")
        self.assertIn("no fast core", src)


class Round6ClassEvidenceTest(unittest.TestCase):
    """tq259 round 6 (Codex r259e #5, #6, #7): class data that is malformed or ambiguous is no class plan (Linux: a
    cpu list the kernel would not write, a numeric-only fast tier without the machine's top capacity; Windows: the two
    queries grouping the CPUs differently, a core record of two groups, a legacy query of an undocumented status), and
    auto's worth reaches its share exactly (math.fsum)."""

    def setUp(self):
        w = mock.patch.object(cpupin, "WIN", False)     # (the /sys detection of these Linux files, on Windows too)
        w.start()
        self.addCleanup(w.stop)

    def test_malformed_pmu_list_is_no_class_plan(self):
        cores, files = hybrid(6, 8)
        pmu = dict(files, **pmu_files(cores, set(range(12))))
        self.assertIsNotNone(cpupin.core_capacities(cores, sys_reader(pmu))[0], "the well-formed lists: two classes")
        for bad in ("0-11,", "0-11,,", ",0-11", "0-11 ", "0--11", "0-11,x", "0-11, 12"):
            with self.subTest(bad=bad):
                files2 = dict(pmu, **{"/sys/devices/cpu_core/cpus": bad + "\n"})
                if bad.strip() == "0-11":
                    continue        # (surrounding blanks are the file's newline: still the kernel's list)
                self.assertIsNone(cpupin.cpu_list(bad))
                self.assertIsNone(cpupin.core_capacities(cores, sys_reader(files2))[0])
        self.assertEqual(cpupin.cpu_list("0-3,8\n"), [0, 1, 2, 3, 8])
        self.assertEqual(cpupin.cpu_list("\n"), [])

    def test_numeric_tiers_need_the_top_capacity(self):
        self.assertEqual(cpupin.capacity_tiers({0: 640, 1: 640, 2: 400, 3: 400})[0], {},
                         "E + LP-E only: no CPU of the machine's top tier, so no fast class")
        cores = [((0, i), [i]) for i in range(8)]
        files = capacity_files({c: (640 if c < 4 else 400) for c in range(8)})
        caps, src = cpupin.core_capacities(cores, sys_reader(files))
        self.assertIsNone(caps)
        self.assertIn("no top-tier", src)
        got, src = cpupin.capacity_tiers({0: 1024, 1: 1024, 2: 400})
        self.assertEqual((got[0], got[2], src), (1.0, 400 / 1024, "cpu_capacity"), "with 1024: two classes")

    def test_windows_groupings_must_agree(self):
        # legacy: CPUs 10 and 11 two cores; Ex: one core of two threads (the same class)
        recs = [(0, 0b11 << (2 * i), 1) for i in range(5)] + [(0, 0b11 << 10, 0)] + [(0, 1 << c, 0) for c in (12, 13)]
        legacy = [0b11 << (2 * i) for i in range(5)] + [1 << 10, 1 << 11, 1 << 12, 1 << 13]
        cpus = frozenset(range(14))
        det = cpupin.detect_classes(sorted(cpus), win=True, win_records=recs)
        d = cpupin.decide(cpupin.Snap(True, cpus, None, None, legacy, True, det))
        self.assertEqual(d.action, "dev")
        self.assertIn("differ", d.why)
        same = [0b11 << (2 * i) for i in range(5)] + [0b11 << 10, 1 << 12, 1 << 13]
        self.assertEqual(cpupin.decide(cpupin.Snap(True, cpus, None, None, same, True, det)).action, "classes",
                         "the same grouping: a class plan")
        clipped = frozenset(range(12))          # (a start mask without 12, 13: both clipped to it alike)
        det2 = cpupin.detect_classes(sorted(clipped), win=True, win_records=recs)
        d2 = cpupin.decide(cpupin.Snap(True, clipped, None, None, same, True, det2))
        self.assertNotIn("differ", d2.why)
        d3 = cpupin.decide(cpupin.Snap(True, cpus, None, None, same, True, det, False))
        self.assertEqual((d3.action, d3.why), ("dev", "core topology query malformed: one class"))
        self.assertTrue(d3.cores, "the legacy masks kept for dev's positional split")

    def test_core_record_of_two_groups_is_malformed(self):
        import struct
        ptr = 8
        aff = lambda m, g: m.to_bytes(ptr, "little") + struct.pack("<H6x", g)
        rec = struct.pack("<BB20sH", 0, 1, b"\0" * 20, 2) + aff(0b11, 0) + aff(0b11, 1)
        buf = struct.pack("<II", 0, 8 + len(rec)) + rec
        self.assertEqual(cpupin.parse_core_classes(buf), [])

    def legacy(self, size_ret=0, err=122, fill=None, ok=1, size=None):
        import ctypes
        recs = [(0b11, 0), (0b1100, 0), (0, 2)]           # two cores and a cache record

        class SLPI(ctypes.Structure):
            _fields_ = [("ProcessorMask", ctypes.c_size_t), ("Relationship", ctypes.c_int),
                        ("Reserved", ctypes.c_ulonglong * 2)]
        rs = ctypes.sizeof(SLPI)
        full = rs * len(recs)

        def fn(out, n):
            if out is None:
                n._obj.value = full if size is None else size
                return size_ret
            for i, (m, r) in enumerate(recs):
                out[i].ProcessorMask, out[i].Relationship = m, r
            n._obj.value = full if fill is None else fill
            return ok
        k = mock.Mock()
        k.GetLogicalProcessorInformation = fn
        verdict = {}
        with mock.patch.object(cpupin, "_k32", return_value=k), \
                mock.patch.object(ctypes, "get_last_error", create=True, return_value=err):
            masks = cpupin._win_core_masks(verdict=verdict)
        return masks, verdict["ok"], rs

    def test_legacy_query_status(self):
        masks, ok, rs = self.legacy()
        self.assertEqual((masks, ok), ([0b11, 0b1100], True))
        for kw, why in ((dict(err=5), "a sizing error other than ERROR_INSUFFICIENT_BUFFER"),
                        (dict(size_ret=1), "the sizing call succeeded"),
                        (dict(fill=2 * rs), "a fill shorter than sized"),
                        (dict(size=3 * rs + 1), "a size that is no whole number of records")):
            with self.subTest(why):
                masks, ok, _ = self.legacy(**kw)
                self.assertFalse(ok, why)
                self.assertTrue(masks, "the masks still read, for dev's positional split")
        self.assertEqual(self.legacy(ok=0)[:2], ([], False), "the fill failed: as dev, no masks")

    def test_auto_worth_reaches_its_share_exactly(self):
        cores, _files = hybrid(7, 0, lp=5)
        caps = [1.0] * 7 + [cpupin.LOWPOWER_WORTH] * 5
        self.assertEqual(cpupin._k(cores, cpupin.SERVER_SHARE, 0), 3)
        with mock.patch.object(cpupin, "GAME_MIN_FAST", 4):
            server, game, how = cpupin.plan_split(cores, caps, cpupin.SERVER_SHARE, 0, "auto")
        fast_taken = sum(1 for _, cs in cores[:7] if set(cs) <= server)
        self.assertEqual(fast_taken, 1, f"one P-core and the five LP-E cores reach k=3 ({how})")
        self.assertTrue(set(range(14, 19)) <= server)


class Round5BoostGroupsTest(unittest.TestCase):
    """tq259 round 5 (Codex r259d P3): boosted() and full_split() lend whole cores of the grouping the start's split
    was planned over (_START["cores"]), never a regroup of the topology read again (read otherwise later, five
    two-thread P-cores were ten cores: the lending floor and the game's kept cores miscounted)."""

    def setUp(self):
        p = mock.patch.dict(os.environ, {"BNGE_SERVER_CORES": "", cpupin.CORE_CLASS_ENV: ""})
        p.start()
        self.addCleanup(p.stop)
        for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
            d.clear()
            self.addCleanup(d.clear)

    def test_boosts_keep_the_start_grouping(self):
        for name, (cores, files) in (("5P(SMT2)+8E two classes", (lambda c: (c[0], dict(c[1], **pmu_files(
                c[0], set(range(10))))))(hybrid(5, 8))), ("5P(SMT2)+8E one class", (hybrid(5, 8)[0], {}))):
            with self.subTest(name):
                for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
                    d.clear()
                proc = FakeProcess(cores)
                ps = proc.patches(sys_reader(files))
                for p in ps:
                    p.start()
                try:
                    s = cpupin.start_split()
                    self.assertTrue(s.server and s.game)
                    self.assertEqual(cpupin._START["cores"], cores, "the accepted grouping saved")
                    want_b, want_f = cpupin.boosted(s.server, s.game), cpupin.full_split(s.server, s.game)
                finally:
                    for p in reversed(ps):
                        p.stop()
                # later the topology reads otherwise: every CPU a core of its own
                single = lambda usable=None: [((0, c), [c]) for c in sorted(usable or ())]   # noqa: E731
                with mock.patch.object(cpupin, "_siblings", side_effect=single):
                    self.assertEqual(cpupin.boosted(s.server, s.game), want_b)
                    self.assertEqual(cpupin.full_split(s.server, s.game), want_f)
                    p_cores = [cs for _, cs in cores if len(cs) == 2]
                    kept = want_f[1]
                    self.assertTrue(all(set(cs) <= kept or not set(cs) & kept for cs in p_cores),
                                    "the game keeps whole P-cores (both threads)")
                    # with no saved grouping, the regroup (the old behaviour) differs: the test sees the bug
                    del cpupin._START["cores"]
                    self.assertNotEqual((cpupin.boosted(s.server, s.game), cpupin.full_split(s.server, s.game)),
                                        (want_b, want_f))

    def test_groups_cover_or_fall_back(self):
        cpupin._START["cores"] = [((0, 0), [0, 1]), ((0, 1), [2, 3])]
        self.assertEqual(cpupin._groups_of({1, 2, 3}), [[1], [2, 3]], "cut to the CPUs asked")
        with mock.patch.object(cpupin, "_siblings", return_value=[((0, 9), [9])]) as sib:
            self.assertEqual(cpupin._groups_of({2, 9}), [[9]], "a CPU outside the saved grouping: a fresh one")
            sib.assert_called_once_with([2, 9])


class StartMatrixTest(unittest.TestCase):
    """tq259 round 3: the whole start invariant over every read result (ok / unknown / error) at every read site of
    _snapshot() and every write outcome. The oracle, written apart from decide(): Windows, a CPU Set on the server ->
    nothing written; a class-aware write (FAST) only when every read succeeded and is clear and the detection saw two
    classes; anything else writes what dev wrote (dev's split of one class over dev's cores: Linux the grouping of the
    same topology read, an unreadable CPU a core of its own keyed (0, cpu); Windows the cores' masks within the CPU set;
    the CPU set unreadable: dev's own _siblings())."""

    def setUp(self):
        p = mock.patch.dict(os.environ, {"BNGE_SERVER_CORES": "", cpupin.CORE_CLASS_ENV: ""})
        p.start()
        self.addCleanup(p.stop)
        for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
            d.clear()
            self.addCleanup(d.clear)
        self.cores, files = hybrid(6, 8)
        self.allc = frozenset(c for _, cs in self.cores for c in cs)
        self.detect = {"two": dict(files, **pmu_files(self.cores, set(range(12)))),
                       "unclear": dict(files, **{"/sys/devices/cpu_core/cpus": "0-10\n",      # (CPU 11 in no list)
                                                 "/sys/devices/cpu_atom/cpus": "12-19\n"}),
                       "none": {}}
        self.readers = {k: sys_reader(v) for k, v in self.detect.items()}

        def denied(path, deny, files):
            if path in deny:
                raise cpupin.Unreadable(path)
            return files.get(path)
        # (round 4: an input that exists but cannot be read; were it taken for an absent one, the cpu_capacity tiers
        # in files would decide "two")
        self.readers["pmu denied"] = lambda path: denied(path, {"/sys/devices/cpu_core/cpus"}, files)
        self.readers["capacity denied"] = lambda path: denied(
            path, {"/sys/devices/system/cpu/cpu15/cpu_capacity"}, self.detect["two"])
        two = [(0, sum(1 << c for c in cs), 1 if i < 6 else 0) for i, (_, cs) in enumerate(self.cores)]
        self.records = {"two": two, "none": [], "failed": None,
                        "overlap": two + [(0, 1 << 12, 1)]}        # (CPU 12 in two cores' records)
        self.writes = {"ok": {}, "refused": dict(fail="first"), "other": dict(readback={0, 1})}

    def run_case(self, proc, ps):
        for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
            d.clear()
        for p in ps:
            p.start()
        try:
            return cpupin.start_split()
        finally:
            for p in reversed(ps):
                p.stop()

    def check(self, s, proc, every_read_ok, dev_cores, write, win=False):
        """The oracle's common part: classes (every read ok) or dev's writes."""
        if every_read_ok:
            self.assertTrue(s.server and s.game and not s.server & s.game or write != "ok")
            if write == "ok":
                self.assertEqual(proc.calls, [frozenset(s.server)])
                self.assertEqual(proc.cur, frozenset(s.server))
                self.assertEqual(frozenset(s.server) | frozenset(s.game), self.allc, "a partition of the start set")
                self.assertTrue(cpupin.FAST)
                self.assertIsNone(s.error)
            else:
                self.assertEqual(s, cpupin.NO_SPLIT)
                self.assertEqual(proc.calls[-1], self.allc, "put back")
                self.assertEqual(proc.cur, self.allc)
                self.assertFalse(cpupin.FAST)
            return
        self.assertFalse(cpupin.FAST, "no class-aware split unless every read was ok and clear")
        server, game = old_split(dev_cores)
        self.assertEqual((s.server, s.game), (server, game), "dev's split")
        self.assertEqual(proc.calls, [frozenset(server)] if server else [], "dev's one write (pin_self)")
        self.assertEqual(isinstance(s.error, OSError), bool(server) and write == "refused" and not win,
                         "dev: a refused pin_self is the error earthd logs (Windows: _win_set answers 0)")

    @unittest.skipUnless(hasattr(os, "sched_getaffinity"), "Linux")
    def test_linux_every_read_result(self):
        bad_cpu = 3                 # (its guessed key (0, 3) is the real core (0, 3)'s: dev merged it with CPUs 6, 7)
        key = {c: k for k, cs in self.cores for c in cs}

        def tk(topo, c):            # (CPU 11's package -1: its sibling 10 keeps (0, 5), round 4)
            if topo == "one unreadable" and c == bad_cpu:
                return None
            if topo == "minus one" and c == 11:
                return (-1, key[c][1])
            return key[c]
        n = 0
        for aff in ("ok", "raise"):
            for tasks in (1, 2, None):
                for topo in ("ok", "one unreadable", "minus one"):
                    for det in ("two", "unclear", "none", "pmu denied", "capacity denied"):
                        for write in ("ok", "refused", "other"):
                            with self.subTest(aff=aff, tasks=tasks, topo=topo, det=det, write=write):
                                proc = FakeProcess(self.cores, tasks=tasks, **self.writes[write])
                                topo_reads = []

                                def read_topo(cpus, topo=topo):
                                    topo_reads.append(tuple(cpus))
                                    return {c: tk(topo, c) for c in cpus}
                                get = proc.get if aff == "ok" else mock.Mock(side_effect=OSError(22, "x"))
                                ps = proc.patches(self.readers[det]) + [
                                    mock.patch.object(cpupin, "_topology", side_effect=read_topo),
                                    mock.patch.object(cpupin.os, "sched_getaffinity", side_effect=get, create=True)]
                                own = proc.siblings()           # (dev's own read, of the start set)
                                s = self.run_case(proc, ps)
                                self.assertLessEqual(len(topo_reads), 1, "the topology read once")
                                if aff == "ok":
                                    groups = {}
                                    for c in sorted(self.allc):
                                        groups.setdefault(tk(topo, c) or (0, c), []).append(c)
                                    dev_cores = sorted(groups.items())
                                else:
                                    dev_cores = own
                                ok = aff == "ok" and tasks == 1 and topo == "ok" and det == "two"
                                self.check(s, proc, ok, dev_cores, write)
                                self.assertEqual(cpupin._START["cpus"], self.allc if aff == "ok" else None)
                                n += 1
        self.assertEqual(n, 270)

    def test_windows_every_read_result(self):
        part = [sum(1 << c for c in cs) for _, cs in self.cores[1:]]
        whole = [sum(1 << c for c in cs) for _, cs in self.cores]
        n = 0
        for aff in ("ok", None):
            for sets in (True, False, None):
                for masks in ("ok", "partial", "empty", "raise"):
                    for recs in ("two", "none", "failed", "overlap"):
                        for write in ("ok", "refused", "other"):
                            with self.subTest(aff=aff, sets=sets, masks=masks, recs=recs, write=write):
                                proc = FakeProcess(self.cores, tasks=None, **self.writes[write])
                                got = {"ok": whole, "partial": part, "empty": []}.get(masks)
                                counts = {"masks": 0, "sets": 0, "recs": 0}

                                def read_masks(got=got, verdict=None):
                                    counts["masks"] += 1
                                    if got is None:
                                        raise OSError("GetLogicalProcessorInformation")
                                    return got

                                def read_sets(pid, sets=sets):
                                    counts["sets"] += 1
                                    self.assertIsNone(pid)
                                    return sets
                                ps = proc.patches(sys_reader({}), win=True) + [
                                    mock.patch.object(cpupin, "_win_core_classes", side_effect=lambda r=recs: (
                                        counts.__setitem__("recs", counts["recs"] + 1) or self.records[r])),
                                    mock.patch.object(cpupin, "_win_core_masks", side_effect=read_masks),
                                    mock.patch.object(cpupin, "_win_cpu_sets_clear", side_effect=read_sets)]
                                if aff is None:
                                    ps.append(mock.patch.object(cpupin, "_win_own_mask", return_value=None))
                                own = proc.siblings()           # (dev's own read, of the start set)
                                s = self.run_case(proc, ps)
                                self.assertEqual(counts, {"masks": 1, "sets": 1, "recs": 1},
                                                 "each read once, whatever else")
                                if sets is False:
                                    self.assertEqual(proc.calls, [], "a CPU Set on the server: nothing written")
                                    self.assertEqual(s, cpupin.NO_SPLIT)
                                    self.assertFalse(cpupin.FAST)
                                    n += 1
                                    continue
                                dev_cores = cpupin.cores_from_masks(got or [], self.allc) if aff else own
                                ok = aff and sets is True and masks == "ok" and recs == "two"
                                self.check(s, proc, ok, dev_cores, write, win=True)
                                n += 1
        self.assertEqual(n, 288)

    def test_decide_table(self):
        cpus = frozenset(range(8))
        topo = {c: (0, c // 2) for c in cpus}
        masks = [0b11 << (2 * i) for i in range(4)]
        W, L = True, False
        two = cpupin.Detected({c: 1.0 if c < 4 else 0.6 for c in cpus}, "cpu_capacity", True)
        one = cpupin.Detected({}, "one class", True)
        unclear = cpupin.Detected({}, "cpu_capacity unclear", True)
        unread = cpupin.Detected({}, "core classes unreadable (x)", False)
        partial = cpupin.Detected({c: 1.0 if c < 4 else 0.6 for c in range(7)}, "cpu_capacity", True)
        sib = cpupin.Detected({c: 1.0 if c < 3 else 0.6 for c in cpus}, "cpu_capacity", True)   # (core 1 split)
        rows = [
            # Snap(win, cpus, tasks, topo, masks, cpu_sets) -> action, cores given
            (cpupin.Snap(W, cpus, None, None, masks, False), "leave", False),
            (cpupin.Snap(W, None, None, None, masks, False), "leave", False),
            (cpupin.Snap(W, None, None, None, None, False), "leave", False),
            (cpupin.Snap(W, None, None, None, masks, True), "dev", False),
            (cpupin.Snap(W, cpus, None, None, masks, None), "dev", True),
            (cpupin.Snap(W, cpus, None, None, masks[1:], True), "dev", True),
            (cpupin.Snap(W, cpus, None, None, [], True), "dev", True),
            (cpupin.Snap(W, cpus, None, None, None, True), "dev", True),
            (cpupin.Snap(W, cpus, None, None, masks + [0b11], True), "dev", True),     # (a CPU in two cores)
            (cpupin.Snap(W, cpus, None, None, masks, True, two), "classes", True),
            (cpupin.Snap(W, cpus, None, None, masks, True), "dev", True),          # (classes not read)
            (cpupin.Snap(W, cpus, None, None, masks, True, unread), "dev", True),
            (cpupin.Snap(W, cpus, None, None, masks, True, one), "dev", True),
            (cpupin.Snap(W, cpus, None, None, masks, True, unclear), "dev", True),
            (cpupin.Snap(W, cpus, None, None, masks, True, partial), "dev", True),
            (cpupin.Snap(W, cpus, None, None, masks, True, sib), "dev", True),
            (cpupin.Snap(W, cpus, None, None, masks, None, two), "dev", True),
            (cpupin.Snap(W, cpus, None, None, masks, False, two), "leave", False),
            (cpupin.Snap(L, None, 1, None, None, None), "dev", False),
            (cpupin.Snap(L, frozenset(), 1, None, None, None), "dev", False),     # (an empty read: own pass)
            (cpupin.Snap(W, frozenset(), None, None, masks, True), "dev", False),
            (cpupin.Snap(L, cpus, 2, topo, None, None), "dev", True),
            (cpupin.Snap(L, cpus, None, topo, None, None), "dev", True),
            (cpupin.Snap(L, cpus, 0, topo, None, None), "dev", True),
            (cpupin.Snap(L, cpus, 1, {**topo, 3: None}, None, None), "dev", True),
            (cpupin.Snap(L, cpus, 1, None, None, None), "dev", True),
            (cpupin.Snap(L, cpus, 1, topo, None, None, two), "classes", True),
            (cpupin.Snap(L, cpus, 1, topo, None, False, two), "classes", True),     # (cpu_sets: Windows only)
            (cpupin.Snap(L, cpus, 1, topo, None, None), "dev", True),               # (classes not read)
            (cpupin.Snap(L, cpus, 1, topo, None, None, unread), "dev", True),
            (cpupin.Snap(L, cpus, 1, topo, None, None, one), "dev", True),
            (cpupin.Snap(L, cpus, 1, topo, None, None, unclear), "dev", True),
            (cpupin.Snap(L, cpus, 1, topo, None, None, partial), "dev", True),
            (cpupin.Snap(L, cpus, 1, topo, None, None, sib), "dev", True),
            (cpupin.Snap(L, cpus, 1, {**topo, 7: (-1, 3)}, None, None, two), "dev", True),   # (the kernel's -1)
            (cpupin.Snap(L, cpus, 1, {**topo, 7: (0, -1)}, None, None, two), "dev", True),
            (cpupin.Snap(L, cpus, 2, topo, None, None, two), "dev", True),
            (cpupin.Snap(L, cpus, 1, {**topo, 3: None}, None, None, two), "dev", True),
        ]
        for snap, want, has_cores in rows:
            with self.subTest(snap=snap):
                action, why, cores, caps = cpupin.decide(snap)
                self.assertEqual(action, want)
                self.assertEqual(bool(why), want != "classes")
                self.assertEqual(caps is not None, want == "classes", "caps only for a class plan")
                self.assertEqual(cores is not None, has_cores)
                if want == "classes":
                    self.assertTrue(cpupin._partitions(cores, snap.cpus))
                    self.assertEqual(sorted(c for _, cs in cores for c in cs), sorted(cpus))
        self.assertEqual(cpupin.decide(cpupin.Snap(L, cpus, 1, {**topo, 3: None}, None, None, two))[2],
                         sorted({(0, 0): [0, 1], (0, 1): [2], (0, 3): [3, 6, 7], (0, 2): [4, 5]}.items()),
                         "dev's guessed key for the unreadable CPU, of the same read")

    def test_win_cpu_sets_clear_matrix(self):
        import itertools
        r3 = Round3FailFirstTest()
        tids = (100, 101, 102)
        n = 0
        for proc_state in (0, 3, None, "closed"):
            for states in itertools.product((0, 2, None, "closed"), repeat=len(tids)):
                for listing in ("complete", "cut", "empty"):
                    for pid in (4242, None):
                        if pid is None and proc_state == "closed":
                            continue        # (this process: its pseudo handle, never opened)
                        own = os.getpid() if pid is None else pid
                        entries = [] if listing == "empty" else [(t, own) for t in tids] + [(999, own + 1)]
                        kw = dict(proc_sets=0 if proc_state == "closed" else proc_state,
                                  thread_sets=dict(zip(tids, states)), entries=entries,
                                  end_error=31 if listing == "cut" else 18, first_error=18,
                                  open_proc=proc_state != "closed")
                        seen = states if entries else ()
                        if proc_state not in (0, None, "closed") or any(v not in (0, None, "closed") for v in seen):
                            want = False
                        elif proc_state is not None and proc_state != "closed" and listing == "complete" and \
                                all(v == 0 for v in seen):
                            want = True
                        else:
                            want = None
                        with self.subTest(proc=proc_state, threads=states, listing=listing, pid=pid):
                            self.assertIs(r3.cpu_sets(pid, **kw), want)
                        n += 1
        self.assertGreater(n, 1000)


class EntryOrderTest(unittest.TestCase):
    """tq259 adversarial pass: earthd.main splits before its first thread, then the guard, then the log listener;
    a split not at one thread never uses the classes (round 4: the snapshot reads them with every other input, once;
    decide() leaves them unused)."""

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux")
    def test_main_splits_first(self):
        import earthd
        seen = []

        def fake_start(share=cpupin.SERVER_SHARE, read=None):
            seen.append(("split", cpupin._tasks()))
            return cpupin.NO_SPLIT

        def stop(*a, **k):
            seen.append(("log", None))
            raise SystemExit(0)
        with mock.patch.object(sys, "argv", ["earthd", "--pin", "on"]), mock.patch.dict(os.environ), \
                mock.patch.object(cpupin, "start_split", side_effect=fake_start), \
                mock.patch.object(earthd, "START_GUARD", side_effect=lambda: seen.append(("guard", None))), \
                mock.patch.object(earthd.serverlog, "configure", side_effect=stop), \
                mock.patch.object(earthd.serverlog, "shutdown"):
            with self.assertRaises(SystemExit):
                earthd.main()
        self.assertEqual([k for k, _ in seen], ["split", "guard", "log"])

    def test_not_whole_uses_no_classes(self):
        cores, files = hybrid(6, 8)
        reads = []
        proc = FakeProcess(cores, tasks=3)
        ps = proc.patches(lambda path: reads.append(path) or files.get(path))
        for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
            d.clear()
        for p in ps:
            p.start()
        try:
            with mock.patch.dict(os.environ, {"BNGE_SERVER_CORES": "", cpupin.CORE_CLASS_ENV: "performance"}):
                s = cpupin.start_split()
                info = dict(cpupin.INFO)
        finally:
            for p in reversed(ps):
                p.stop()
            for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
                d.clear()
        self.assertLessEqual(len(reads), len(set(reads)), "each detection file read once")
        self.assertIn("3 threads", info.get("source", ""), "the class setting cannot matter")
        self.assertEqual((s.server, s.game), old_split(cores))


class Round7FormatTest(unittest.TestCase):
    """tq259 round 7, design review r259g F6: the CPU readers take the kernel's (and Windows') exact formats; any
    anomaly anywhere (partial, malformed, unreadable, padded) is the split of one class (decide: "dev"), never a
    class-aware write. Threshold fixtures of capacity_tiers just below, exactly at and just above."""

    CORES, FILES = hybrid(6, 8)         # 6 P-cores of two threads (CPUs 0-11), 8 E-cores (CPUs 12-19)
    CPUS = frozenset(range(20))

    def decide(self, files, topo=None, read=None):
        det = cpupin.detect_classes(sorted(self.CPUS), read or sys_reader(files), win=False)
        topo = topo or {c: key for key, cs in self.CORES for c in cs}
        return cpupin.decide(cpupin.Snap(False, self.CPUS, 1, topo, None, None, det))

    def test_cpu_list_grammar(self):
        for good, want in (("0-3,5\n", [0, 1, 2, 3, 5]), ("0-2\n", [0, 1, 2]), ("7\n", [7]), ("\n", []),
                           ("0-1,3-4\n", [0, 1, 3, 4])):
            with self.subTest(good=good):
                self.assertEqual(cpupin.cpu_list(good), want)
        for bad in ("0-5,2-3", "5-3", "3-3", "0,0", "2,1", "007", "01-3", "0-03", " 0-3", "0-3 ", "0-3\n\n",
                    "0-3\r\n", "\n0-3", "6e2", "0-3\t", "-1", "0-", "99999", None,
                    "0,1,2", "7", ""):     # (round 16, Codex r259t P3-4: without the kernel's final LF)
            with self.subTest(bad=bad):
                self.assertIsNone(cpupin.cpu_list(bad))

    def test_pmu_lists_disjoint_before_the_clip(self):
        pmu = dict(self.FILES, **pmu_files(self.CORES, set(range(12))))
        self.assertEqual(self.decide(pmu).action, "classes", "the well-formed lists")
        # (CPU 20 is outside this process's CPU set, named by both lists: the lists contradict each other)
        lists = dict(pmu, **{"/sys/devices/cpu_core/cpus": "0-11,20\n", "/sys/devices/cpu_atom/cpus": "12-20\n"})
        d = self.decide(lists)
        self.assertEqual(d.action, "dev")
        self.assertIn("unclear", d.why)
        for bad in ("0-5,2-11\n", "11-0\n", "00-11\n"):
            with self.subTest(bad=bad):
                self.assertEqual(self.decide(dict(pmu, **{"/sys/devices/cpu_core/cpus": bad})).action, "dev")

    def test_capacity_formats(self):
        self.assertEqual(self.decide(self.FILES).action, "classes", "the numbers alone: 1024 / 640")
        path = "/sys/devices/system/cpu/cpu{}/cpu_capacity"
        for bad in ("6e2\n", " 1024\n", "1025\n", "1024.0\n", "0\n", "+640\n", "0640\n", "inf\n", "1024\n\n",
                    "1_024\n", "", "\n", "640 \n"):
            with self.subTest(bad=bad):
                for pmu in ({}, pmu_files(self.CORES, set(range(12)))):
                    files = dict(self.FILES, **pmu, **{path.format(0): bad})
                    self.assertEqual(self.decide(files).action, "dev")
        self.assertEqual(self.decide(dict(self.FILES, **{path.format(5): "1024"})).action, "dev",
                         "no trailing newline: a short record (round 16, Codex r259t P3-4)")

    def test_bad_file_on_cpu0_and_denied_on_cpu13(self):
        path = "/sys/devices/system/cpu/cpu{}/cpu_capacity"
        for pmu in ({}, pmu_files(self.CORES, set(range(12)))):
            files = dict(self.FILES, **pmu, **{path.format(0): "6e2\n"})
            seen = []

            def read(p, files=files):
                seen.append(p)
                if p == path.format(13):
                    raise cpupin.Unreadable(p + ": PermissionError")
                return files.get(p)
            with self.subTest(pmu=bool(pmu)):
                d = self.decide(files, read=read)
                self.assertEqual(d.action, "dev")
                self.assertIn(path.format(13), seen, "every CPU's file read: the later denied one seen too")
                del files[path.format(13)]          # (partial: absent on 13 while the others are present)
                self.assertEqual(self.decide(files).action, "dev")

    def test_topology_id_formats(self):
        def topo_files(core0):
            files = {}
            for key, cs in self.CORES:
                for c in cs:
                    base = f"/sys/devices/system/cpu/cpu{c}/topology/"
                    files[base + "core_id"] = f"{key[1]}\n"
                    files[base + "physical_package_id"] = "0\n"
            files["/sys/devices/system/cpu/cpu0/topology/core_id"] = core0
            return files

        def fake_open(files):
            def opener(path, *a, **k):
                if path not in files:
                    raise FileNotFoundError(path)
                return io.StringIO(files[path])
            return opener
        for text, want in (("0\n", (0, 0)), ("-1\n", (0, -1))):
            with self.subTest(good=text), mock.patch.object(cpupin, "open", fake_open(topo_files(text)), create=True):
                self.assertEqual(cpupin._core_of(0), want)
        for bad in ("0_1\n", "+0\n", " 0\n", "00\n", "0 \n", "0\n\n", "-0\n", "-2\n", "1e0\n", "", "0"):
            with self.subTest(bad=bad), mock.patch.object(cpupin, "open", fake_open(topo_files(bad)), create=True):
                self.assertIsNone(cpupin._core_of(0))
                topo = cpupin._topology(sorted(self.CPUS))
            d = self.decide(self.FILES, topo=topo)
            self.assertEqual(d.action, "dev")
            self.assertIn("unreadable", d.why)

    @staticmethod
    def record(mask, eff, ptr=8, rel=0, pad=0, groups=1):
        import struct
        rec = struct.pack("<BB20sH", 0, eff, b"\0" * 20, groups) + mask.to_bytes(ptr, "little") \
            + struct.pack("<H6x", 0) + b"\0" * pad
        return struct.pack("<II", rel, 8 + len(rec)) + rec

    def test_windows_records_exact(self):
        good = [(0b11, 1), (0b1100, 1), (1 << 4, 0)]
        for ptr in (8, 4):
            with self.subTest(ptr=ptr):
                buf = b"".join(self.record(m, e, ptr) for m, e in good)
                self.assertEqual(len(self.record(1, 0, ptr)), 32 + ptr + 8)
                self.assertEqual(cpupin.parse_core_classes(buf, ptr), [(0, m, e) for m, e in good])
                padded = self.record(0b11, 1, ptr, pad=8) + buf
                self.assertEqual(cpupin.parse_core_classes(padded, ptr), [], "a padded record")
                other = self.record(0b11, 1, ptr, rel=1) + buf
                self.assertEqual(cpupin.parse_core_classes(other, ptr), [], "a non-core record first")
                last = buf + self.record(0b11, 1, ptr, rel=2)
                self.assertEqual(cpupin.parse_core_classes(last, ptr), [], "a non-core record last")

    def test_capacity_tier_thresholds(self):
        from fractions import Fraction
        tiers = cpupin.capacity_tiers
        self.assertEqual(tiers({0: 1024, 1: 931}), ({}, "one class"), "just inside the spread: 931 x 1.1 = 1024.1")
        self.assertEqual(tiers({0: 1024, 1: Fraction(10240, 11)}), ({}, "one class"), "exactly at the spread")
        self.assertEqual(tiers({0: 1024, 1: 930})[1], "cpu_capacity unclear", "just outside, and no gap")
        two = {0: 1024, 1: 1000}
        self.assertEqual(tiers({**two, 2: 799})[1], "cpu_capacity", "the gap more than met")
        self.assertEqual(tiers({**two, 2: 800})[1], "cpu_capacity", "exactly at the gap: 1000 = 1.25 x 800")
        self.assertEqual(tiers({**two, 2: 801})[1], "cpu_capacity unclear", "just short of the gap")
        self.assertEqual(tiers({0: 1024, 1: 931, 2: 400})[1], "cpu_capacity", "931 x 1.1 >= 1024: fast tier")
        self.assertEqual(tiers({0: 1024, 1: 930, 2: 400})[1], "cpu_capacity unclear", "930 in neither tier")


class Round8ClassEvidenceTest(unittest.TestCase):
    """tq259 round 8, Codex r259j #9: siblings of one core must share their PMU class (a cpu_atom and a cpu_lowpower
    sibling of equal worth are no one class); topology ids are the kernel's int; /sys texts are read as written (a CRLF
    is not the kernel's format)."""

    def test_atom_and_lowpower_siblings_of_equal_worth(self):
        files = dict(capacity_files({0: 1024, 1: 1024, 2: 1024, 3: 1024, 4: 400, 5: 400}),
                     **{"/sys/devices/cpu_core/cpus": "0-3\n", "/sys/devices/cpu_atom/cpus": "4\n",
                        "/sys/devices/cpu_lowpower/cpus": "5\n"})
        det = cpupin.detect_classes(list(range(6)), sys_reader(files), win=False)
        self.assertEqual(det.per_cpu[4], det.per_cpu[5], "equal worths: the numbers alone cannot tell them apart")
        caps, why = cpupin.caps_for([(0, [0, 1]), (1, [2, 3]), (2, [4, 5])], det)
        self.assertIsNone(caps)
        self.assertIn("siblings differ", why)
        caps, _ = cpupin.caps_for([(0, [0, 1]), (1, [2, 3]), (2, [4]), (3, [5])], det)
        self.assertIsNotNone(caps, "one class per core: still a plan")
        self.assertEqual(cpupin.detect_classes(list(range(6)), sys_reader(capacity_files({0: 1024, 1: 400})),
                                               win=False).labels, None, "no PMU lists: no labels")

    def test_topology_id_range_and_crlf(self):
        with tempfile.TemporaryDirectory() as t:
            path = os.path.join(t, "id")
            for text, want in (("2147483647\n", 2147483647), ("2147483648\n", None), ("9999999999\n", None),
                               ("1\r\n", None), ("-1\n", -1), ("3", None)):   # ("3": short, round 16)
                with self.subTest(text=text):
                    with open(path, "w", newline="") as f:
                        f.write(text)
                    self.assertEqual(cpupin._topology_id(path), want)

    def test_read_sys_keeps_crlf(self):
        with tempfile.TemporaryDirectory() as t:
            path = os.path.join(t, "cpus")
            with open(path, "w", newline="") as f:
                f.write("0-3\r\n")
            self.assertEqual(_REAL_READ_SYS(path), "0-3\r\n")     # (setUpModule fakes cpupin._read_sys)
            self.assertIsNone(cpupin.cpu_list(_REAL_READ_SYS(path)))


def dev_siblings(usable, opener):
    """dev 6de4fa08e's Linux _siblings, verbatim but for open given (the promised one-class fallback grouping)."""
    groups = {}
    for cpu in usable:
        base = f"/sys/devices/system/cpu/cpu{cpu}/topology/"
        try:
            core = int(opener(base + "core_id").read())
            pkg = int(opener(base + "physical_package_id").read())
        except (OSError, ValueError):
            core, pkg = cpu, 0
        groups.setdefault((pkg, core), []).append(cpu)
    return sorted(groups.items())


class Round9DevFallbackTest(unittest.TestCase):
    """tq259 round 9, Codex r259n P3 #7: the split of one class groups the CPUs exactly as dev did (int() of each
    topology file) whatever the file's text, while the class plan stays on the strict read; both from one read per
    file. And native_threads' cap is from the plan's own cores: never a second topology read."""
    CPUS = list(range(8))        # 4 cores with SMT: core c is CPUs c and c + 4

    def files(self, text4):
        files = {}
        for c in self.CPUS:
            base = f"/sys/devices/system/cpu/cpu{c}/topology/"
            files[base + "core_id"] = f"{c % 4}\n"
            files[base + "physical_package_id"] = "0\n"
        files["/sys/devices/system/cpu/cpu4/topology/core_id"] = text4
        return files

    @staticmethod
    def opener(files, seen=None):
        def op(path, *a, **k):
            if seen is not None:
                seen.append(path)
            if path not in files:
                raise FileNotFoundError(path)
            return io.StringIO(files[path])
        return op

    def start(self, files, seen=None):
        for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
            d.clear()
        ps = [mock.patch.object(cpupin, "WIN", False),
              mock.patch.object(cpupin, "open", self.opener(files, seen), create=True),
              mock.patch.object(cpupin, "_read_sys", side_effect=sys_reader({})),
              mock.patch.object(cpupin, "_tasks", return_value=1),
              mock.patch.object(cpupin.os, "sched_getaffinity", return_value=set(self.CPUS), create=True),
              mock.patch.object(cpupin.os, "sched_setaffinity", create=True)]
        for p in ps:
            p.start()
        try:
            s = cpupin.start_split()
            n = len(seen) if seen is not None else 0
            return s, cpupin._siblings(), n
        finally:
            for p in reversed(ps):
                p.stop()
            for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
                d.clear()

    def test_one_class_grouping_is_devs_for_every_text(self):
        texts = ("0\n", "00\n", "0_0\n", "+0\n", " 0\n", "0 \n", "0\n\n", "-0\n", "0\r\n", "", "x\n", "-1\n",
                 "2147483648\n", "٠\n", "4\n", "3\n")
        for text in texts:
            with self.subTest(text=text):
                files = self.files(text)
                seen = []
                s, sib, n = self.start(files, seen)
                dev = dev_siblings(self.CPUS, self.opener(files))
                self.assertEqual(sib, dev, "_siblings: dev's grouping")
                self.assertEqual((s.server, s.game), old_split(dev), "the start's split: dev's of dev's grouping")
                self.assertEqual(len(seen[:n]), len(set(seen[:n])), "each topology file read once by the start")
        s, _, _ = self.start(self.files("00\n"))
        self.assertEqual(s.server, {3, 7}, "Codex's case: CPU 4 with CPU 0, the server on the last core")
        with mock.patch.object(cpupin, "open", self.opener(self.files("00\n")), create=True):
            topo = cpupin._topology(self.CPUS)
            self.assertIsNone(cpupin._core_of(4))
        self.assertIsNone(topo[4], "the class plan's check still sees CPU 4 unreadable (strict)")
        self.assertEqual(cpupin.decide(cpupin.Snap(False, frozenset(self.CPUS), 1, topo, None, None, None)).why,
                         "core topology unreadable: one class")

    def test_native_threads_from_the_plans_cores(self):
        deck = [((0, c), [c, c + 4]) for c in range(4)]
        wide = [((0, c), [c, c + 8]) for c in range(8)]
        reads = [deck, wide, wide]
        calls = []

        def sib(usable=None):
            calls.append(usable)
            return reads[min(len(calls) - 1, len(reads) - 1)]
        for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
            d.clear()
        ps = [mock.patch.object(cpupin, "WIN", False), mock.patch.object(cpupin, "SERVER_SHARE", 0.5),
              mock.patch.object(cpupin, "_affinity", return_value=None),
              mock.patch.object(cpupin, "_siblings", side_effect=sib),
              mock.patch.object(cpupin, "_read_sys", side_effect=sys_reader({})),
              mock.patch.object(cpupin, "pin_self")]
        for p in ps:
            p.start()
        try:
            s = cpupin.start_split(0.5)
        finally:
            for p in reversed(ps):
                p.stop()
            for d in (cpupin._START, cpupin.FAST, cpupin.INFO):
                d.clear()
        self.assertEqual(s.server, {2, 3, 6, 7}, "planned on the one read (the CPU set unreadable: plan reads it)")
        self.assertEqual(s.cap, 2, "the Deck's rule over the plan's cores: one per physical core of the server's")
        self.assertEqual(len(calls), 1, "one topology read per start")


class Round16LineFeedTest(unittest.TestCase):
    """tq259 round 16 (Codex r259t P3-4): every strict /sys reader (topology id, cpu_capacity, PMU cpu list) takes the
    kernel's text only WITH its final line feed (its writers emit "%d\\n", "%lu\\n", "<list>\\n"; an empty list "\\n"):
    a short record without it never authorizes a class plan. dev's int() key of a topology file stays as dev read it
    (the one-class split's grouping)."""

    CORES, FILES = Round7FormatTest.CORES, Round7FormatTest.FILES
    CPUS = Round7FormatTest.CPUS

    def decide(self, files, topo=None):
        return Round7FormatTest.decide(self, files, topo=topo)

    def topo_files(self, cpu, name, text=None):
        files = {}
        for key, cs in self.CORES:
            for c in cs:
                base = f"/sys/devices/system/cpu/cpu{c}/topology/"
                files[base + "core_id"] = f"{key[1]}\n"
                files[base + "physical_package_id"] = "0\n"
        path = f"/sys/devices/system/cpu/cpu{cpu}/topology/{name}"
        files[path] = files[path][:-1] if text is None else text
        return files

    def topology(self, files):
        def opener(path, *a, **k):
            if path not in files:
                raise FileNotFoundError(path)
            return io.StringIO(files[path])
        with mock.patch.object(cpupin, "open", opener, create=True):
            return cpupin._topology(sorted(self.CPUS))

    def test_whole_records_make_the_class_plan(self):
        topo = self.topology(self.topo_files(3, "core_id", text=None) | {
            "/sys/devices/system/cpu/cpu3/topology/core_id": f"{dict((c, k) for k, cs in self.CORES for c in cs)[3][1]}\n"})
        self.assertEqual(self.decide(self.FILES, topo=topo).action, "classes")

    def test_topology_id_without_line_feed(self):
        for name in ("core_id", "physical_package_id"):
            with self.subTest(name=name):
                files = self.topo_files(3, name)
                topo = self.topology(files)
                self.assertIsNone(topo[3], "the strict key")
                self.assertIsNotNone(topo.legacy[3], "dev's int() key, as dev read it")
                d = self.decide(self.FILES, topo=topo)
                self.assertEqual(d.action, "dev", d)
        # (Codex's case: core_id bare "2" on CPU 3, the id of CPUs 2's core, grouped them: never a class plan now)
        files = self.topo_files(3, "core_id", text="2")
        topo = self.topology(files)
        self.assertEqual(self.decide(self.FILES, topo=topo).action, "dev")
        for text, want in (("3\n", (3, 3)), ("3", (None, 3)), ("-1", (None, -1)), ("0", (None, 0))):
            with self.subTest(text=text):
                with mock.patch.object(cpupin, "open", lambda *a, **k: io.StringIO(text), create=True):
                    self.assertEqual(cpupin._read_id("x"), want)

    def test_capacity_without_line_feed(self):
        caps = {c: (1024 if c < 12 else 400) for c in range(20)}
        good = capacity_files(caps)
        self.assertIsNotNone(cpupin._numbers(range(20), sys_reader(good), "/sys/devices/system/cpu/cpu{}/cpu_capacity"))
        short = dict(good, **{"/sys/devices/system/cpu/cpu19/cpu_capacity": "400"})
        with self.assertRaises(cpupin.Unreadable):
            cpupin._numbers(range(20), sys_reader(short), "/sys/devices/system/cpu/cpu{}/cpu_capacity")
        self.assertNotEqual(self.decide(short).action, "classes")

    def test_pmu_list_without_line_feed(self):
        for text in ("0-11", "0,1,2", "7", ""):
            with self.subTest(text=text):
                self.assertIsNone(cpupin.cpu_list(text))
        self.assertEqual(cpupin.cpu_list("0-11\n"), list(range(12)))
        self.assertEqual(cpupin.cpu_list("\n"), [], "the kernel's empty list")
        pmu = dict(self.FILES, **pmu_files(self.CORES, set(range(12))))
        self.assertEqual(self.decide(pmu).action, "classes", "the whole lists")
        for name in ("cpu_core", "cpu_atom"):
            with self.subTest(name=name):
                path = f"/sys/devices/{name}/cpus"
                short = dict(pmu, **{path: pmu[path][:-1]})
                self.assertNotEqual(self.decide(short).action, "classes")


class Round17PmuRunsTest(unittest.TestCase):
    """tq259 round 17 (Codex r259w P3-5). Invariant: a PMU cpu list counts only as the text the kernel writes
    (bitmap_list_string): ascending maximal runs, so an item that starts right after the one before ends ("0,1",
    "0-1,2", "0,1-3", "2-3,4-5") is no kernel list and never authorizes a class plan; disjoint runs with a gap stay."""

    def test_adjacent_items_refused(self):
        for bad in ("0,1\n", "2,3\n", "0-1,2\n", "0,1-3\n", "2-3,4-5\n", "0,2,3\n", "0-3,4\n", "0,1,2\n"):
            with self.subTest(bad=bad):
                self.assertIsNone(cpupin.cpu_list(bad))
        for good, want in (("0,2\n", [0, 2]), ("0-1,3\n", [0, 1, 3]), ("0,2-3,5-7\n", [0, 2, 3, 5, 6, 7])):
            with self.subTest(good=good):
                self.assertEqual(cpupin.cpu_list(good), want)

    def test_kernel_text_round_trips(self):
        """Every set of ids, written as the kernel writes it, reads back as itself (the grammar refuses none of the
        kernel's lists); any other comma split of the same set is refused."""
        import itertools
        for n in range(1, 7):
            for ids in itertools.combinations(range(7), n):
                text = kernel_list(ids)
                with self.subTest(text=text):
                    self.assertEqual(cpupin.cpu_list(text), list(ids))
                    singles = ",".join(map(str, ids)) + "\n"
                    if singles != text:
                        self.assertIsNone(cpupin.cpu_list(singles), singles)

    def test_codex_case_no_class_plan(self):
        """Four singleton cores, cpu_core "0,1" and cpu_atom "2,3" (the kernel writes "0-1" and "2-3"): no class
        plan. The kernel's own text of the same split still makes one."""
        cores = [((0, c), [c]) for c in range(4)]
        cpus = frozenset(range(4))

        def decide(files):
            det = cpupin.detect_classes(sorted(cpus), sys_reader(files), win=False)
            topo = {c: key for key, cs in cores for c in cs}
            return cpupin.decide(cpupin.Snap(False, cpus, 1, topo, None, None, det))
        good = {"/sys/devices/cpu_core/cpus": "0-1\n", "/sys/devices/cpu_atom/cpus": "2-3\n"}
        self.assertEqual(decide(good).action, "classes")
        bad = {"/sys/devices/cpu_core/cpus": "0,1\n", "/sys/devices/cpu_atom/cpus": "2,3\n"}
        self.assertNotEqual(decide(bad).action, "classes")
        self.assertEqual(decide(bad).action, "dev")


if __name__ == "__main__":         # (last: run as a script, every class above is defined by now)
    unittest.main()
