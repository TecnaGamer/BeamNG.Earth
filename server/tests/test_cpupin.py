"""cpupin: the core split and the loading boost's CPU sets."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import cpupin  # noqa: E402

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
        self.assertIn(cpupin.pin_tree(cpus).main, ("ok", "hand"))     # (hand: this run under a taskset of its own)
        self.assertEqual(os.sched_getaffinity(0), cpus)
        cpupin._OWN.clear()

    def test_pin_tree_windows_active_children(self):
        with mock.patch.object(cpupin, "WIN", True), \
                mock.patch.object(cpupin, "_win_set", return_value=1), \
                mock.patch.object(cpupin, "_win_processes") as mock_snap:
            r = cpupin.pin_tree({0, 1})
            self.assertGreaterEqual(r.n, 1)
            mock_snap.assert_not_called()
        cpupin._OWN.clear()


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
                                 "2" if v == 2 else None)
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
        self.assertEqual(cpupin.core_capacities(cores, sys_reader(files), win=False)[0][8:12], [1.0] * 4,
                         "(the numbers alone: the E-cores fast)")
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
        # lists that overlap: not hardware classes, the next source
        bad = dict(pmu, **{"/sys/devices/cpu_atom/cpus": "15-19\n"})
        self.assertIsNone(cpupin.core_capacities(cores, sys_reader(bad), win=False)[0])

    def test_max_freq_alone_needs_corroboration(self):
        # r256a P2: cores of one width (no SMT) told apart by cpuinfo_max_freq alone: not enough to change the split
        cores = [((0, c), [c]) for c in range(12)]
        f = {c: 5700000 if c < 8 else 4400000 for c in range(12)}
        caps, src = cpupin.core_capacities(cores, sys_reader(capacity_files(f, "freq")), win=False)
        self.assertIsNone(caps)
        self.assertIn("uncorroborated", src)

    def test_max_freq_last(self):
        cores, _ = hybrid(6, 4)
        f = {c: 4400000 for c in range(12)}
        f.update({c: 3300000 for c in range(12, 16)})               # (an i5-12450H: 0.75)
        f[0] = f[1] = 4600000                                       # a favoured core ~4 % faster: still fast
        caps, src = cpupin.core_capacities(cores, sys_reader(capacity_files(f, "freq")), win=False)
        self.assertEqual(src, "cpuinfo_max_freq")
        self.assertEqual(caps[:6], [1.0] * 6)
        self.assertTrue(all(0.7 < c < 0.8 for c in caps[6:]))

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
        self.assertIn("not detected", src)

    def test_cpu_list(self):
        self.assertEqual(cpupin.cpu_list("0-3,8,10-11\n"), [0, 1, 2, 3, 8, 10, 11])
        for bad in ("", None, "a-b", "5-2", "0-99999"):
            self.assertEqual(cpupin.cpu_list(bad), [])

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
            with mock.patch.object(cpupin, "_win_groups", return_value=1):
                self.assertEqual(len(cpupin._win_cores(list(range(12)))), 6)
            with mock.patch.object(cpupin, "_win_groups", return_value=2):
                self.assertEqual(cpupin._win_cores(list(range(12))), [])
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


class HybridSplitTest(unittest.TestCase):
    """tq256 on two classes of cores (mocked: no hybrid CPU here; the PC is a Ryzen 7 5800XT)."""

    def setUp(self):
        p = mock.patch.dict(os.environ, {"BNGE_SERVER_CORES": "", cpupin.CORE_CLASS_ENV: ""})
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(cpupin.FAST.clear)

    def split(self, machine, mode="", want="", share=cpupin.SERVER_SHARE):
        cores, files = machine
        os.environ[cpupin.CORE_CLASS_ENV] = mode
        os.environ["BNGE_SERVER_CORES"] = want
        with mock.patch.object(cpupin, "_siblings", return_value=cores):
            return cpupin.split(share, read=sys_reader(files))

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
        server, game = self.split(hybrid(6, 8, lp=2))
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


class HandSetAffinityTest(unittest.TestCase):
    """tq256/tq257 (I2): a CPU set the player gave the game or the server by hand (Task Manager, Process Lasso, taskset)
    is never replaced; cpupin replaces only a set it confirmed on that very target last (or what the kernel made of it),
    or, before any write, the target's unrestricted / start set; the record (_OWN) changes only from confirmed writes;
    the callers read the result (Applied), not what they asked."""
    ME, WORKER, GAME = os.getpid(), 990001, 990002
    ALL = frozenset(range(16))
    SERVER, GAME_CPUS = {6, 7, 14, 15}, {0, 1, 2, 3, 4, 5, 8, 9, 10, 11, 12, 13}
    BOOST = frozenset(SERVER | {3, 4, 5, 11, 12, 13})       # (cpupin.boosted's half of the game's cores)

    def setUp(self):
        self.aff = {self.ME: self.ALL, self.WORKER: self.ALL, self.GAME: self.ALL}
        self.games = [self.GAME]
        self.kids = [self.WORKER]
        self.logged = []
        self.unres = self.ALL
        self.threads = {}                           # pid: its thread ids (default: one, the pid)
        self.calls = []                             # the thread ids set, in order
        self.idents = {}                            # pid: its start time (default 1)
        self.ident_calls = []                       # the pids _ident was asked for
        self.refuse = set()                           # thread ids whose sched_setaffinity fails
        self.unreadable = set()                     # thread ids whose sched_getaffinity fails (not ESRCH)

        def getaff(pid):
            if pid in self.unreadable:
                raise PermissionError("not allowed")
            if pid not in self.aff:
                raise OSError("no such process")
            return set(self.aff[pid])

        def setaff(pid, cpus):
            if pid in self.refuse:
                raise PermissionError("not allowed")
            self.calls.append(pid or self.ME)
            self.aff[pid or self.ME] = frozenset(cpus)

        def listdir(path):
            if path == "/proc":
                return []
            pid = int(path.split("/")[2])           # (/proc/<pid>/task: one thread, the pid, unless self.threads)
            return [str(t) for t in self.threads.get(pid, [pid])]

        def ident(pid=None):
            self.ident_calls.append(pid)
            return self.idents.get(pid, 1)

        def kids():
            return [type("Kid", (), {"pid": pid})() for pid in self.kids]
        import multiprocessing
        for p in (mock.patch.object(cpupin, "WIN", False),
                  mock.patch.object(cpupin.os, "sched_getaffinity", side_effect=getaff, create=True),
                  mock.patch.object(cpupin.os, "sched_setaffinity", side_effect=setaff, create=True),
                  mock.patch.object(cpupin.os, "listdir", side_effect=listdir),
                  mock.patch.object(cpupin, "game_pids", side_effect=lambda: list(self.games)),
                  mock.patch.object(cpupin, "_unrestricted", side_effect=lambda pid=None: self.unres),
                  mock.patch.object(cpupin, "_ident", side_effect=ident),
                  mock.patch.object(multiprocessing, "active_children", side_effect=kids),
                  mock.patch.object(cpupin, "LOG", side_effect=lambda *a: self.logged.append(a[0] % a[1:]))):
            p.start()
            self.addCleanup(p.stop)
        self.new_process()
        self.addCleanup(self.new_process)           # (no test leaves a record for the next module: test_catchup)

    def new_process(self, state=None):
        """The module's state as a freshly started server's (the settings page's restart button)."""
        for d in (cpupin._START, cpupin._OWN, cpupin._SAID, cpupin._SAVED):
            d.clear()
        cpupin.STATE["path"] = state
        self.aff[self.ME] = self.ALL
        self.aff[self.WORKER] = self.ALL

    def owned(self, kind, pid):
        rec = cpupin._OWN.get((kind, pid))
        return None if rec is None else {frozenset(s) for s in rec[1]}

    def test_boosts_switch_as_before(self):
        r = cpupin.pin_self(self.SERVER)
        self.assertTrue(r.on)
        self.assertEqual(self.aff[self.ME], self.SERVER)
        self.assertTrue(cpupin.pin_tree(self.BOOST).on)
        self.assertEqual((self.aff[self.ME], self.aff[self.WORKER]), (self.BOOST, self.BOOST))
        self.assertTrue(cpupin.pin_tree(self.SERVER).on, "off again")
        full = self.SERVER | self.GAME_CPUS
        self.assertTrue(cpupin.pin_tree(full).on, "full priority loading")
        self.assertTrue(cpupin.pin_tree(self.SERVER).on)
        self.assertEqual(self.aff[self.WORKER], self.SERVER)
        self.assertEqual(self.logged, [])

    def test_server_set_by_hand_is_kept(self):
        cpupin.pin_self(self.SERVER)
        cpupin.pin_tree(self.BOOST)                             # a teleport's boost on ...
        self.aff[self.ME] = frozenset({0, 1, 2, 3})             # ... and the player's Task Manager change
        r = cpupin.pin_tree(self.SERVER)
        self.assertEqual((r.main, r.on), ("hand", False), "the boost's end leaves it")
        self.assertEqual(self.aff[self.ME], {0, 1, 2, 3})
        self.assertEqual(self.aff[self.WORKER], {0, 1, 2, 3}, "the workers follow the player's choice, not the lend")
        said = [x for x in self.logged if f"server {self.ME}'s" in x]
        self.assertEqual(len(said), 1)
        self.assertIn("set by hand", said[0])
        self.aff[self.WORKER] = self.BOOST                      # (a worker moved meanwhile: not chased every time)
        self.assertEqual(cpupin.pin_tree(self.BOOST).main, "hand")
        self.assertEqual(self.aff[self.WORKER], self.BOOST)
        self.assertEqual(len([x for x in self.logged if f"server {self.ME}'s" in x]), 1, "said once")
        self.assertEqual(self.owned("server", self.ME), {self.BOOST}, "the record: what was set last, not the hand set")
        self.aff[self.ME] = frozenset(self.SERVER)              # the server's own set, but not the last one set:
        self.assertEqual(cpupin.pin_tree(self.BOOST).main, "hand")      # still the player's
        self.aff[self.ME] = self.ALL                            # every CPU again by hand: still the player's (r256a:
        self.assertEqual(cpupin.pin_tree(self.BOOST).main, "hand")      # only what this module set last is its own)
        self.assertEqual(self.aff[self.ME], self.ALL)
        self.aff[self.ME] = frozenset(self.BOOST)               # back on the very set it set last: its own again
        self.assertTrue(cpupin.pin_tree(self.SERVER).on)
        self.assertEqual(self.aff[self.ME], self.SERVER)
        self.assertEqual(self.owned("server", self.ME), {frozenset(self.SERVER)})

    def test_a_cpu_taken_away_is_not_a_hand_set(self):
        # r256a P2: a CPU going offline (or a cpuset shrinking) under the boost's set is no player's choice
        cpupin.pin_self(self.SERVER)
        cpupin.pin_tree(self.BOOST)
        self.unres = self.ALL - {13}
        self.aff[self.ME] = frozenset(self.BOOST - {13})
        self.assertTrue(cpupin.pin_tree(self.SERVER).on)
        self.assertEqual(self.aff[self.ME], self.SERVER)
        self.assertEqual(self.logged, [])

    def test_a_disjoint_cpuset_is_not_a_hand_set(self):
        # r256b P1: the cgroup's cpuset moved off every CPU of the set: the kernel gives the thread the whole new cpuset
        cpupin.pin_self(self.SERVER)
        self.unres = frozenset({0, 1, 2, 3})
        self.aff[self.ME] = self.unres
        self.calls.clear()
        self.assertEqual(cpupin.pin_tree({2, 3}).main, "ok")
        self.assertEqual(self.calls[0], self.ME)
        self.assertEqual(self.logged, [])
        # a set the player made inside the new cpuset is still the player's
        self.aff[self.ME] = frozenset({0, 1})
        self.assertEqual(cpupin.pin_tree({3}).main, "hand")

    def test_a_hand_set_server_set_goes_to_the_workers_only(self):
        # r256a P2: the server's own threads keep what the player gave them; only the managed workers get it
        self.threads[self.ME] = [self.ME, 990010]
        self.aff[990010] = self.ALL
        cpupin.pin_self(self.SERVER)
        cpupin.pin_tree(self.SERVER | {5, 13})
        self.aff[self.ME] = frozenset({0, 1, 2, 3})             # (taskset -p: the main thread only)
        self.calls.clear()
        self.assertEqual(cpupin.pin_tree(self.SERVER).main, "hand")
        self.assertEqual(self.calls, [self.WORKER])
        self.assertEqual(self.aff[990010], self.SERVER | {5, 13}, "the server's other thread left as it was")

    def test_the_main_thread_decides_whatever_its_number(self):
        # (thread ids are not ordered: the main thread is read first even when another's id is lower)
        self.threads[self.GAME] = [5, self.GAME]
        self.aff[5] = self.ALL
        self.aff[self.GAME] = frozenset({0, 1})                 # the player's
        self.calls.clear()
        r = cpupin.pin_game(self.GAME_CPUS)
        self.assertEqual((r.n, r.hand), (0, 1))
        self.assertEqual(self.calls, [])

    def test_a_game_thread_pinned_on_its_own_is_left(self):
        # r256a P2 (Linux): a game thread with a set of its own (neither ours nor every CPU) is not replaced
        self.threads[self.GAME] = [self.GAME, 990020, 990021]
        self.aff[990020], self.aff[990021] = self.ALL, frozenset({0})
        cpupin.pin_self(self.SERVER)
        self.assertEqual(cpupin.pin_game(self.GAME_CPUS).n, 2)
        self.assertEqual((self.aff[self.GAME], self.aff[990020], self.aff[990021]),
                         (self.GAME_CPUS, self.GAME_CPUS, {0}))
        self.assertEqual(cpupin.pin_game({0, 1, 8, 9}).n, 2, "the next set: the same two threads")
        self.assertEqual(self.aff[990021], {0})
        self.assertEqual(self.owned("game", self.GAME), {frozenset({0, 1, 8, 9})}, "the player's thread not recorded")

    def test_baseline_is_not_the_servers_inherited_set(self):
        # r256a P1: the server started on CPUs 0-7 of 16 (a launcher's mask); the player gave the game 0-11 by hand
        # before the first hello. 0-11 holds 0-7, but it is neither every CPU nor the inherited set: the player's
        self.aff[self.ME] = frozenset(range(8))
        self.aff[self.GAME] = frozenset(range(12))
        cpupin.pin_self({6, 7})
        r = cpupin.pin_game(set(range(6)))
        self.assertEqual((r.n, r.hand, r.on), (0, 1, False))
        self.assertEqual(self.aff[self.GAME], set(range(12)))
        self.assertIsNone(self.owned("game", self.GAME))
        # a game that inherited the same launcher mask as the server (a fresh process) is pinned
        self.games = [self.GAME + 1]
        self.aff[self.GAME + 1] = frozenset(range(8))
        self.assertEqual(cpupin.pin_game(set(range(6))).n, 1)
        self.assertEqual(self.aff[self.GAME + 1], set(range(6)))

    def test_a_rule_reapplying_the_inherited_set_is_the_players(self):
        # r256a P1: a persistent rule (Process Lasso) putting the server back on the set it started with is no leave
        # to pin again: only the set this module set last is its own
        self.aff[self.ME] = frozenset(range(8))
        cpupin.pin_self({6, 7})
        self.assertTrue(cpupin.pin_tree({4, 5, 6, 7}).on, "a boost over its own set")
        self.aff[self.ME] = frozenset(range(8))
        self.assertEqual(cpupin.pin_tree({6, 7}).main, "hand")
        self.assertEqual(self.aff[self.ME], set(range(8)))

    def test_the_main_thread_refused(self):
        # r256b P1 (partial write): the main thread's write refused, another's taken: not on; both sets stay ours
        self.threads[self.ME] = [self.ME, 990010]
        self.aff[990010] = self.ALL
        cpupin.pin_self(self.SERVER)
        self.refuse.add(self.ME)
        r = cpupin.pin_tree(self.BOOST)
        self.assertEqual((r.main, r.on), ("failed", False))
        self.assertEqual((self.aff[self.ME], self.aff[990010]), (self.SERVER, self.BOOST))
        self.assertEqual(self.owned("server", self.ME), {frozenset(self.SERVER), self.BOOST})
        self.refuse.clear()
        self.assertTrue(cpupin.pin_tree(self.SERVER).on, "both threads back on the server's set")
        self.assertEqual((self.aff[self.ME], self.aff[990010]), (self.SERVER, self.SERVER))
        self.assertEqual(self.owned("server", self.ME), {frozenset(self.SERVER)})

    def test_pin_self_refused_leaves_no_half_split(self):
        # (tq257 own pass: earthd splits nothing when pin_self is not wholly on; the threads that took the server's set
        # go back where they started, or the server would run squeezed beside a game on every core)
        self.threads[self.ME] = [self.ME, 990010]
        self.aff[990010] = self.ALL
        self.refuse.add(990010)
        r = cpupin.pin_self(self.SERVER)
        self.assertEqual((r.main, r.on), ("partial", False))
        self.assertEqual((self.aff[self.ME], self.aff[990010]), (self.ALL, self.ALL))
        self.new_process()
        self.refuse = {self.ME}
        self.aff[990010] = self.ALL
        r = cpupin.pin_self(self.SERVER)
        self.assertEqual((r.main, r.on), ("failed", False))
        self.assertEqual((self.aff[self.ME], self.aff[990010]), (self.ALL, self.ALL))

    def test_another_thread_refused_and_the_boost_rolls_back(self):
        # r256b P1: a squeeze half in force (some threads lent, one not) with nothing recorded to end it
        self.threads[self.ME] = [self.ME, 990010]
        self.aff[990010] = self.ALL
        cpupin.pin_self(self.SERVER)
        self.refuse.add(990010)
        r = cpupin.boost_tree(self.BOOST, self.SERVER)
        self.assertEqual((r.main, r.on), ("partial", False))
        self.assertEqual((self.aff[self.ME], self.aff[990010], self.aff[self.WORKER]),
                         (self.SERVER, self.SERVER, self.SERVER), "rolled back to the server's own set")
        self.assertEqual(self.logged, [])

    def test_worker_only_success_is_not_on(self):
        # r256b P1: the workers lent the game's cores while the server itself refused: never a boost in force
        cpupin.pin_self(self.SERVER)
        self.refuse.add(self.ME)
        r = cpupin.boost_tree(self.BOOST, self.SERVER)
        self.assertFalse(r.on)
        self.assertGreater(r.n, 0, "(a worker took it before the roll back)")
        self.assertEqual((self.aff[self.ME], self.aff[self.WORKER]), (self.SERVER, self.SERVER))
        self.refuse.clear()
        self.refuse.add(self.WORKER)                              # and the other way: a worker refused
        r = cpupin.boost_tree(self.BOOST, self.SERVER)
        self.assertEqual((r.main, r.on), ("partial", False))
        self.assertEqual(self.aff[self.ME], self.SERVER)

    def test_a_worker_on_the_servers_previous_set_is_ours(self):
        # (found in tq257's own pass: the workers' inherited sets were read after the server's own apply had replaced
        # its record, so a worker started on the server's set read as the player's and was never lent)
        cpupin.pin_self(self.SERVER)
        self.aff[self.WORKER] = frozenset(self.SERVER)          # (started after pin_self)
        r = cpupin.pin_tree(self.BOOST)
        self.assertEqual((r.on, r.hand), (True, 0))
        self.assertEqual(self.aff[self.WORKER], self.BOOST)

    def test_a_declined_boost_is_not_rolled_over_the_players_set(self):
        cpupin.pin_self(self.SERVER)
        self.aff[self.ME] = frozenset({0, 1, 2, 3})
        self.calls.clear()
        r = cpupin.boost_tree(self.BOOST, self.SERVER)
        self.assertEqual((r.main, r.on), ("hand", False))
        self.assertEqual(self.aff[self.ME], {0, 1, 2, 3})
        self.assertEqual(self.calls, [self.WORKER], "the worker given the player's set, once")

    def test_ownership_changes_only_from_confirmed_writes(self):
        # property: over a run of applies with writes refused at random, the record of a target always equals the
        # sets its threads hold from this module, and a set the player made (outside every recorded set) is never
        # replaced
        import random
        rng = random.Random(257)
        tids = [self.GAME, 990030, 990031]
        self.threads[self.GAME] = tids
        for t in tids:
            self.aff[t] = self.ALL
        cpupin.pin_self(self.SERVER)
        sets = [frozenset(self.GAME_CPUS), frozenset({0, 1, 8, 9}), frozenset({0, 1, 2, 3, 8, 9, 10, 11})]
        hand = {}
        for step in range(300):
            self.refuse = {t for t in tids if rng.random() < 0.3}
            if rng.random() < 0.1:
                t = rng.choice(tids[1:])
                hand[t] = self.aff[t] = frozenset({rng.randrange(16)})     # the player's set on one thread
            before = dict(self.aff)
            rec = self.owned("game", self.GAME) or set()
            target = rng.choice(sets)
            r = cpupin.pin_game(target)
            for t in tids:
                if t in hand:
                    self.assertEqual(self.aff[t], hand[t], f"step {step}: the player's set replaced")
                elif self.aff[t] != before[t]:
                    self.assertTrue(before[t] in rec or before[t] == self.ALL, f"step {step}: replaced a set not ours")
            held = {self.aff[t] for t in tids if t not in hand}
            self.assertEqual(self.owned("game", self.GAME), held, f"step {step}")
            self.assertEqual(r.failed, len([t for t in self.refuse if t not in hand and before[t] != target]))

    def test_one_identity_read_per_process_and_apply(self):
        # r256b P3: _ident read once per thread (101 calls for a game of 100 threads)
        self.threads[self.GAME] = [self.GAME] + list(range(991000, 991099))
        for t in self.threads[self.GAME]:
            self.aff[t] = self.ALL
        cpupin.pin_self(self.SERVER)
        self.ident_calls.clear()
        self.assertEqual(cpupin.pin_game(self.GAME_CPUS).n, 100)
        self.assertEqual(self.ident_calls, [self.GAME])
        self.ident_calls.clear()
        cpupin.pin_tree(self.BOOST)
        self.assertEqual(sorted(self.ident_calls), sorted([self.ME, self.WORKER]))

    def test_windows_cpu_sets_are_the_players(self):
        # r256a P1: Process Lasso's CPU Sets leave the affinity mask whole; a hard mask over them would win
        masks = {self.ME: self.ALL, 7: self.ALL, 8: self.ALL, self.WORKER: self.ALL}
        sets = []
        cpusets = {7}
        with mock.patch.object(cpupin, "WIN", True), \
                mock.patch.object(cpupin, "_win_get", side_effect=lambda pid: masks.get(pid)), \
                mock.patch.object(cpupin, "_win_cpu_sets", side_effect=lambda pid: 2 if pid in cpusets else 0), \
                mock.patch.object(cpupin, "_win_set", side_effect=lambda pid, cpus: sets.append((pid, set(cpus))) or 1):
            self.games = [7, 8]
            self.assertTrue(cpupin.pin_self(self.SERVER).on)
            r = cpupin.pin_game(self.GAME_CPUS)
            self.assertEqual((r.n, r.hand), (1, 1), "pid 7 has CPU Sets: left; pid 8 pinned")
            self.assertEqual([pid for pid, _ in sets], [self.ME, 8])
            self.assertIsNone(self.owned("game", 7))
            # CPU Sets on a worker: never written; on the server itself: no split (earthd), nothing written
            cpusets.add(self.WORKER)
            sets.clear()
            r = cpupin.pin_tree(self.BOOST)
            self.assertEqual([pid for pid, _ in sets], [self.ME])
            self.assertEqual(r.hand, 1)
            self.new_process()
            cpusets.add(self.ME)
            sets.clear()
            r = cpupin.pin_self(self.SERVER)
            self.assertEqual((r.main, r.on, sets), ("hand", False, []))

    def test_a_declined_boost_is_not_recorded_as_on(self):
        # r256a P2 / tq257: the boosts' flags, logs and the game's squeeze (BNGE_FULL_PIN_GAME) follow what was
        # applied: over a hand-set server set, and when a write was refused (rolled back to the server's own set)
        import types
        import earthd
        for case in ("hand", "refused"):
            self.new_process()
            cpupin.pin_self(self.SERVER)
            if case == "hand":
                self.aff[self.ME] = frozenset({0, 1, 2, 3})
            else:
                self.aff[self.WORKER] = frozenset(self.SERVER)  # (a worker started after pin_self: its set inherited)
                self.refuse.add(self.WORKER)
            games = []
            for full in (True, False):
                s = types.SimpleNamespace(boost_on=False, boost_full=False, split_on=False, server_cpus=self.SERVER,
                                          game_cpus=self.GAME_CPUS, boost_cpus=self.SERVER | {5, 13}, user_dir=None,
                                          catchup_cpus=None)
                with self.subTest(case=case, full=full), mock.patch.object(earthd, "FULL_PIN_GAME", True), \
                        mock.patch.object(cpupin, "pin_game", side_effect=lambda cpus: games.append(cpus) or 1), \
                        mock.patch.object(cpupin, "player_settings", return_value={"teleport_full": full}):
                    earthd.Server.load_boost(s, True, "teleport")
                    self.assertFalse(s.boost_on or s.boost_full)
                    self.assertFalse(earthd.Server.split_boost(s, True, "edge hold"))
                    self.assertFalse(s.split_on)
                    if case == "refused":
                        self.assertEqual(self.aff[self.ME], self.SERVER, "rolled back")
            self.assertEqual(games, [], "the game not squeezed")
            self.refuse.clear()
        self.aff[self.ME] = frozenset(self.SERVER)              # (back on the set pin_self set: its own again)
        self.assertTrue(cpupin.pin_tree(self.SERVER).on)

    def test_game_set_by_hand_is_kept(self):
        cpupin.pin_self(self.SERVER)
        self.assertEqual(cpupin.pin_game(self.GAME_CPUS).n, 1, "a fresh game (every CPU): pinned")
        self.assertEqual(self.aff[self.GAME], self.GAME_CPUS)
        self.assertEqual(cpupin.pin_game(self.GAME_CPUS).n, 1, "the next hello: ours, set again")
        self.assertEqual(cpupin.pin_game({0, 1, 8, 9}).n, 1, "full priority loading's game set")
        self.assertEqual(cpupin.pin_game(self.GAME_CPUS).n, 1, "and back")
        self.aff[self.GAME] = frozenset({0, 1, 2, 3, 4, 5})      # Process Lasso's rule
        r = cpupin.pin_game(self.GAME_CPUS)
        self.assertEqual((r.n, r.hand), (0, 1))
        self.assertEqual(self.aff[self.GAME], {0, 1, 2, 3, 4, 5})
        self.assertEqual(len([x for x in self.logged if "set by hand" in x]), 1)
        self.games = [self.GAME + 1]                            # the game started again: every CPU, pinned
        self.aff[self.GAME + 1] = self.ALL
        self.assertEqual(cpupin.pin_game(self.GAME_CPUS).n, 1)
        self.assertEqual(self.aff[self.GAME + 1], self.GAME_CPUS)

    def state_file(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return os.path.join(tmp.name, "cpupin.json")

    def test_server_restart_keeps_pinning_the_game(self):
        state = self.state_file()
        self.new_process(state)
        cpupin.pin_self(self.SERVER)
        cpupin.pin_game(self.GAME_CPUS)
        # the settings page's restart with 4 cores: a new server, the game still on the old server's set
        self.new_process(state)
        server2, game2 = {4, 5, 6, 7, 12, 13, 14, 15}, {0, 1, 2, 3, 8, 9, 10, 11}
        cpupin.pin_self(server2)
        self.assertEqual(cpupin.pin_game(game2).n, 1, "the old server's set is not the player's")
        self.assertEqual(self.aff[self.GAME], game2)
        # without the file it would read as the player's (and a bad file is no file)
        with open(state, "w") as f:
            f.write('{"game": {"%d": ["x"]}}' % self.GAME)
        self.new_process(state)
        cpupin.pin_self(self.SERVER)
        self.assertEqual(cpupin.pin_game(self.GAME_CPUS).n, 0)

    def test_the_file_is_read_before_the_first_write(self):
        # r256b P1: an empty first scan (the game not found yet) wrote an empty file over the old server's records
        import json
        state = self.state_file()
        self.new_process(state)
        cpupin.pin_self(self.SERVER)
        cpupin.pin_game(self.GAME_CPUS)
        self.new_process(state)
        cpupin._save_state()                                    # (never before the file was read)
        self.games = []
        cpupin.pin_self(self.SERVER)
        self.assertEqual(cpupin.pin_game({0, 1, 8, 9}).n, 0)
        with open(state) as f:
            self.assertIn(str(self.GAME), json.load(f)["game"], "a scan that missed the game keeps its record")
        self.games = [self.GAME]
        self.assertEqual(cpupin.pin_game({0, 1, 8, 9}).n, 1)
        self.idents[self.GAME] = None                           # the game ended: its record goes
        self.games = []
        cpupin.pin_game({0, 1, 8, 9})
        with open(state) as f:
            self.assertEqual(json.load(f)["game"], {})

    def test_a_reused_pid_is_not_the_old_game(self):
        # r256a P2: the restart file keyed by pid alone; a new game with the old one's pid and a hand-set mask equal to
        # the recorded one was repinned. Entries carry the process's start time now
        state = self.state_file()
        self.new_process(state)
        cpupin.pin_self(self.SERVER)
        cpupin.pin_game(self.GAME_CPUS)
        self.new_process(state)
        self.idents[self.GAME] = 2                              # (another game, the same pid)
        self.aff[self.GAME] = frozenset(self.GAME_CPUS)         # (the player's Process Lasso rule: the same CPUs)
        cpupin.pin_self(self.SERVER)
        self.assertEqual(cpupin.pin_game({0, 1, 8, 9}).n, 0)
        self.assertEqual(self.aff[self.GAME], self.GAME_CPUS)
        # and within one server's life: the record of the old process is dropped the moment its start time differs
        self.new_process()
        self.idents[self.GAME] = 1
        self.aff[self.GAME] = self.ALL
        cpupin.pin_self(self.SERVER)
        cpupin.pin_game(self.GAME_CPUS)
        self.idents[self.GAME] = 3
        self.aff[self.GAME] = frozenset(self.GAME_CPUS)
        self.assertEqual(cpupin.pin_game({0, 1, 8, 9}).n, 0)

    def test_a_failed_write_is_not_ownership(self):
        # r256a P2: pin_game recorded the set even when no thread took it
        cpupin.pin_self(self.SERVER)
        self.refuse.add(self.GAME)
        r = cpupin.pin_game(self.GAME_CPUS)
        self.assertEqual((r.n, r.failed, r.on), (0, 1, False))
        self.assertEqual(self.owned("game", self.GAME), {self.ALL}, "what it still holds, not what was asked")
        self.refuse.clear()
        self.aff[self.GAME] = frozenset(self.GAME_CPUS)         # (now set by someone else: not ours)
        self.assertEqual(cpupin.pin_game({0, 1, 8, 9}).n, 0)

    def test_the_file_is_written_only_when_it_changes(self):
        # r256a P2 / the brief: a hello rewrote temp/beamngEarth/cpupin.json every time
        state = self.state_file()
        self.new_process(state)
        cpupin.pin_self(self.SERVER)
        with mock.patch.object(cpupin.os, "replace", wraps=os.replace) as rep:
            for _ in range(3):
                cpupin.pin_game(self.GAME_CPUS)
            self.assertEqual(rep.call_count, 1)
            cpupin.pin_game({0, 1, 8, 9})
            self.assertEqual(rep.call_count, 2)
            self.new_process(state)                             # (a restart: the file as it is, not written again)
            cpupin.pin_self(self.SERVER)
            self.aff[self.GAME] = frozenset({0, 1, 8, 9})
            self.assertEqual(cpupin.pin_game({0, 1, 8, 9}).n, 1)
            self.assertEqual(rep.call_count, 2)
        import json
        with open(state) as f:
            d = json.load(f)
        self.assertEqual(d["game"][str(self.GAME)]["start"], 1)
        self.assertIn([0, 1, 8, 9], d["game"][str(self.GAME)]["sets"])

    def test_one_bad_entry_leaves_the_others(self):
        import json
        state = self.state_file()
        with open(state, "w") as f:
            json.dump({"game": {"x": [1], str(self.GAME + 5): "junk",
                                str(self.GAME): {"start": 1, "sets": [sorted(self.GAME_CPUS), ["bad"]]}}}, f)
        self.new_process(state)
        self.games = [self.GAME, self.GAME + 5]
        self.aff[self.GAME] = frozenset(self.GAME_CPUS)
        self.aff[self.GAME + 5] = self.ALL
        cpupin.pin_self(self.SERVER)
        self.assertEqual(cpupin.pin_game({0, 1, 8, 9}).n, 2)

    def test_unreadable_affinity_pins_as_before(self):
        cpupin.pin_self(self.SERVER)
        self.aff[self.GAME] = frozenset({0, 1})
        self.unreadable.add(self.GAME)
        self.assertEqual(cpupin.pin_game(self.GAME_CPUS).n, 1)
        self.assertEqual(self.aff[self.GAME], self.GAME_CPUS)

    def test_windows_rule(self):
        masks = {self.ME: self.ALL, 7: frozenset({0, 1})}
        sets = []
        with mock.patch.object(cpupin, "WIN", True), \
                mock.patch.object(cpupin, "_win_get", side_effect=lambda pid: masks.get(pid)), \
                mock.patch.object(cpupin, "_win_cpu_sets", return_value=0), \
                mock.patch.object(cpupin, "_win_set", side_effect=lambda pid, cpus: sets.append((pid, set(cpus))) or 1):
            self.games = [7, 8]
            masks[8] = self.ALL
            cpupin.pin_self(self.SERVER)
            self.assertEqual(cpupin.pin_game(self.GAME_CPUS).n, 1, "pid 7 hand-set, pid 8 pinned")
            self.assertEqual(sets[-1], (8, self.GAME_CPUS))


class GamePidsTest(unittest.TestCase):
    def test_proton_game_found_helpers_not(self):
        # r256a P3: the AppImage's native server with the Windows game under Proton: the game's process is a wine
        # preloader whose first argument names BeamNG.drive.x64.exe (its CEF helpers carry --type=)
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
                mock.patch.object(cpupin.os, "stat", return_value=mock.Mock(st_uid=os.getuid())), \
                mock.patch.object(cpupin.os, "readlink", side_effect=lambda p: procs[p.split("/")[2]][0]), \
                mock.patch("builtins.open", side_effect=fake_open):
            self.assertEqual(cpupin.game_pids(), [11, 12])


if __name__ == "__main__":         # (last: run as a script, every class above is defined by now)
    unittest.main()
