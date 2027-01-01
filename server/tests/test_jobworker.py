"""jobworker: a worker started over two pipes builds what a server's own block worker builds, answers wrong jobs, ends
on broken frames and with its host, and lets nothing else into the channel. Real processes, offline, synthetic data."""
import contextlib
import functools
import io
import json
import logging
import math
import multiprocessing
import os
import signal
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from unittest import mock

SERVER = Path(__file__).resolve().parents[1]
ROOT = SERVER.parent
sys.path.insert(0, str(SERVER))
sys.path.insert(0, str(SERVER / "tests"))
import npyguard  # noqa: E402,F401  (before numpy)
import numpy as np  # noqa: E402

import jobworker  # noqa: E402

LAT, LON, Q, SIZE = 46.5, 8.0, 1 / 128, 1024
HEAD = struct.Struct("<4sIQ")
VERSION = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
FULL = dict(roads=True, grading=True, road_widths=True, surface=True)
PLAIN = dict.fromkeys(FULL, False)
LAUNCHER = [sys.executable, str(ROOT / "launcher.py"), "--job-worker"]
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("BNGE_", "BNE_", "BNGEARTH_"))}
ENV.update(PYTHONDONTWRITEBYTECODE="1", BNGE_MIRROR_AUTO_PRUNE="0", BNE_TELEMETRY="off", BNGE_TELEMETRY="off",
           BNGE_DEM_CDN="off", BNE_MT_ENDPOINT="off", BNE_DEM_ZOOM="14")
_top = {}


def frame(head, body=0, raw=None):
    data = json.dumps(head).encode() if raw is None else raw
    return HEAD.pack(b"BNJ1", len(data), body) + data


def script(code, start=False):
    """A worker with code run first; start False: without the server's modules (a start of no time)."""
    stub = "" if start else "jobworker.start = lambda a: {'pid': os.getpid()}\n"
    return [sys.executable, "-c", f"import os, sys, time\nsys.path.insert(0, {str(SERVER)!r})\nimport jobworker\n"
                                  f"{stub}{code}\njobworker.main()"]


def make_cache(cache):
    """Elevation and map cells (three roads, grass and trees) round the test place, by the tree's own writers."""
    import dem
    import mapcells
    import mapdata
    import mapgeom
    import maprasters
    import netfetch
    import test_roads
    net = netfetch.Fetcher(offline=True)
    d, n0 = dem.Dem(os.path.join(cache, "dem"), fetcher=net), 4e7
    u0, v0 = (LON + 180) / 360 * n0, (1 - math.asinh(math.tan(math.radians(LAT))) / math.pi) / 2 * n0
    for z, r in ((10, 2), (11, 1), (12, 1), (13, 1), (14, 3)):
        px = np.arange(512) + .5
        cx, cy = int(u0 / n0 * 2 ** z), int(v0 / n0 * 2 ** z)
        for x in range(cx - r, cx + r + 1):
            for y in range(cy - r, cy + r + 1):
                u, v = (x + px / 512) / 2 ** z * n0 - u0, ((y + px / 512) / 2 ** z * n0 - v0)[:, None]
                h = 900 + 180 * np.sin(u / 2900) * np.cos(v / 2300) + 9 * np.sin(u / 47) * np.sin(v / 61)
                d._mirror_put((z, x, y), (np.round(h * 256) / 256).astype(np.float32))
    md = mapdata.MapData(cache, fetcher=net)
    xs = np.arange(-1500, 1501, 40.0)
    with mock.patch.multiple(test_roads, LAT=LAT, LON=LON, M_LAT=111132.0,
                             M_LON=111320.0 * math.cos(math.radians(LAT))):
        roads = test_roads.features([[(float(x), 60 * math.sin(x / 300)) for x in xs], [(200.0, float(y)) for y in xs]],
                                    ["primary", "residential"], ids=["r0", "r1"])
    c = mapcells.cell_of(LAT, LON)
    for x in range(c.x - 2, c.x + 3):
        for y in range(c.y - 2, c.y + 3):
            key = type(c)(c.z, x, y)
            for layer in mapdata.ALL_LAYERS:
                feats = None
                if layer in mapdata.VECTOR_LAYERS:
                    feats = roads if layer == "roads" else mapgeom.empty(layer)
                    feats.own = np.full(len(feats), key == c)
                elif layer == "landcover":
                    w = x / 2 ** c.z * 360 - 180
                    top = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / 2 ** c.z))))
                    grid = np.full((250, 300), 30, np.uint8)
                    grid[:, 130:] = 10
                    feats = maprasters.Raster(grid, "EPSG:4326", w - 1e-3, top + 1e-3, 1e-4, 1e-4, 0, [])
                arrays = mapdata._layer_arrays(feats)
                arrays["provenance"] = np.array("null")
                md._store(md.path(key, layer), arrays)
    md.close()


def setUpModule():
    _top["dir"] = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    unittest.addModuleCleanup(_top["dir"].cleanup)
    _top["cache"] = os.path.join(_top["dir"].name, "cache")
    with mock.patch.dict(os.environ, ENV, clear=True):
        make_cache(_top["cache"])


class Case(unittest.TestCase):
    def folders(self):
        import shutil
        top = tempfile.mkdtemp(dir=_top["dir"].name)
        self.addCleanup(shutil.rmtree, top, ignore_errors=True)     # (after the worker's end: 2.4 GB of copies else)
        cache, user = os.path.join(top, "cache"), os.path.join(top, "game")
        shutil.copytree(_top["cache"], cache)
        out = os.path.join(user, "temp", "beamngEarth", "s1")
        os.makedirs(out)
        return cache, user, out

    def worker(self, cmd=LAUNCHER, folders=None, env=None, begin=True, **over):
        return Host(self, cmd, folders or self.folders(), env, begin, over)

    def files(self, out, stem):
        return {n[len(stem):]: Path(out, n).read_bytes() for n in sorted(os.listdir(out)) if n.startswith(stem)}


class Host:
    """The other end, by the frame format alone."""

    def __init__(self, case, cmd, folders, env, begin, over):
        cache, user, self.out = folders
        self.log = open(os.path.join(user, "worker.log"), "w+b")
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log,
                                  env={**ENV, **(env or {})})
        case.addCleanup(self.close)
        self.n = 0
        self.init = {"n": 0, "kind": "init", "args": dict(
            FULL, v=1, app=VERSION, host_pid=os.getpid(), user_dir=user, cache_dir=cache, out_dir=self.out,
            offline=True, sea=False, gas_stations=False, regional_poles="off", bridge_profile="curve",
            log_level=logging.WARNING, blockcache_mb=500, run=None)}
        self.init["args"].update(over)
        if begin:
            self.raw(frame(self.init))
            self.hello = self.read()

    def close(self):
        self.p.kill()
        self.p.wait()
        for f in (self.p.stdin, self.p.stdout, self.log):
            with contextlib.suppress(OSError):
                f.close()

    def raw(self, data):
        with contextlib.suppress(BrokenPipeError):
            self.p.stdin.write(data)
            self.p.stdin.flush()

    def read(self):
        magic, size, body = HEAD.unpack(self.p.stdout.read(HEAD.size))
        if (magic, body) != (b"BNJ1", 0):
            raise ValueError(magic)
        return json.loads(self.p.stdout.read(size).decode("utf-8"), parse_constant=float.fromhex)

    def ask(self, kind, **args):
        self.n += 1
        self.raw(frame({"n": self.n, "kind": kind, "args": args}))

    def call(self, kind, **args):
        self.ask(kind, **args)
        got = self.read()
        assert got["n"] == self.n, got
        return got

    def bye(self):
        self.raw(frame({"n": self.n + 1, "kind": "bye"}))
        code = self.p.wait(20)
        return code, self.p.stdout.read()

    def text(self):
        self.log.seek(0)
        return self.log.read().decode("utf-8", "replace")


def job(serial, cx=0.0, aid=1, **over):
    stem = f"hm_{aid}_{int(cx)}_0_{serial}"
    return dict(dict(aid=aid, lat=LAT, lon=LON, hm_zoom=14, q=Q, cx=cx, cy=0.0, size=SIZE, name=stem + ".png",
                     ter_name=stem + ".ter", provisional=False, ground_at=[3.0, 4.0]), **over)


class BuildTest(Case):
    def test_the_files_and_record_of_a_servers_block_worker(self):
        jobs = [job(0, provisional=True), job(1), job(2, 256.0, ground_at=[1e6, 0.0])]
        w = self.worker()
        got = [w.call("build", **j) for j in jobs]
        survey = w.call("survey", lat=LAT, lon=LON, size=SIZE)["ok"]
        self.assertEqual(survey["hm_zoom"], 14)
        self.assertIn(survey["q"], [2.0 ** -k for k in range(4, 11)])
        coarser = w.call("build", **job(3, 512.0, q=1 / 1024))["ok"]        # (the relief does not fit this step)
        self.assertGreater(coarser["q"], 1 / 1024)
        self.assertEqual(coarser["maxHeight"], coarser["q"] * 65536)
        self.assertEqual(w.bye(), (0, b""))
        cache, user, out = self.folders()
        run = {k: v for k, v in w.hello["ok"]["run"].items() if v is not None and k != "BNGE_PAGES_SESSION"}
        env = {**ENV, **run, "BNE_BRIDGE_PROFILE": "curve", "BNE_STAGE_SHARE": "off", "BNGE_USER_DIR": user}
        import blockworker
        with mock.patch.dict(os.environ, env, clear=True):
            npyguard.apply(os.environ)
            pool = ProcessPoolExecutor(1, multiprocessing.get_context("spawn"), blockworker.init, (
                cache, True, True, True, True, True, None, logging.WARNING, False, False, 0, None, False, "off"))
            with pool:
                want = [pool.submit(blockworker.build, out_dir=out, fuel_pads=[],
                                    **{**j, "ground_at": tuple(j["ground_at"])}).result() for j in jobs]
        clock = {"stages", "started", "finished"}
        for j, a, b in zip(jobs, got, want):
            stem = j["name"][:-4]
            mine, theirs = self.files(w.out, stem), self.files(out, stem)
            self.assertEqual(set(a["ok"]), set(b))
            self.assertEqual({k: v for k, v in a["ok"].items() if k not in clock},
                             json.loads(json.dumps({k: v for k, v in b.items() if k not in clock})))
            self.assertEqual(sorted(mine), sorted(theirs))
            self.assertGreater(len(mine), 20)
            self.assertEqual([k for k in mine if mine[k] != theirs[k]], [], stem)
        # (the check sees a difference: the ground before the roads, and a worker without grading)
        graded = self.files(out, "hm_1_0_0_1")
        self.assertNotEqual(self.files(w.out, "hm_1_0_0_0")[".ter"], graded[".ter"])
        flat = self.worker(grading=False)
        self.assertIn("ok", flat.call("build", **jobs[1]))
        self.assertNotEqual(self.files(flat.out, "hm_1_0_0_1")[".ter"], graded[".ter"])

    def test_the_road_surface_rewrites_blocks_come_back_too(self):
        """BNE_ROADSYS=surface (the Revamped preset): a graded block's record holds its deck seat, bytes and arrays."""
        mode, jobs = {"BNE_ROADSYS": "surface"}, [job(0, provisional=True), job(1), job(2)]
        # (offline and with made up roads no seat is whole and _build notes none: here each block's own is noted)
        noted = script("""
begin = jobworker.start
def start(a):
    hello = begin(a)
    import blockworker
    seats, seat_for, build = [], blockworker._seat_for, blockworker.build
    def keep(*args):
        seats.append(seat_for(*args))
        return seats[-1]
    def noting(*args, **kw):
        info = build(*args, **kw)
        if seats:
            seat = seats.pop()
            seat.key, seat.cacheable = seat.key or ("deckseat",), True
            blockworker._seat_note(info, seat, b"guard", lambda: b"guard")
            print("noted:", type(info["seatKept"]["guard"]), type(info["seatKept"]["seat"]["tops"][0]))
        return info
    blockworker._seat_for, blockworker.build = keep, noting
    return hello
jobworker.start = start""", start=True)
        w = self.worker(noted, env=mode)
        got = [w.call("build", **j) for j in jobs]
        self.assertEqual(w.text().count("noted: <class 'bytes'> <class 'numpy.ndarray'>"), 2)
        cache, user, out = self.folders()
        run = {k: v for k, v in w.hello["ok"]["run"].items() if v is not None and k != "BNGE_PAGES_SESSION"}
        env = {**ENV, **run, **mode, "BNE_BRIDGE_PROFILE": "curve", "BNE_STAGE_SHARE": "off", "BNGE_USER_DIR": user}
        import blockworker
        with mock.patch.dict(os.environ, env, clear=True):
            npyguard.apply(os.environ)
            with ProcessPoolExecutor(1, multiprocessing.get_context("spawn"), blockworker.init, (
                    cache, True, True, True, True, True, None, logging.WARNING, False, False, 0, None, False,
                    "off")) as pool:
                want = [pool.submit(blockworker.build, out_dir=out, fuel_pads=[],
                                    **{**j, "ground_at": tuple(j["ground_at"])}).result() for j in jobs]
        clock = {"stages", "started", "finished"}
        for j, a, b in zip(jobs, got, want):
            self.assertIn("ok", a, a.get("fault"))
            self.assertEqual({k: v for k, v in a["ok"].items() if k not in clock},
                             json.loads(json.dumps({k: v for k, v in b.items() if k not in clock})))
            stem = j["name"][:-4]
            mine, theirs = self.files(w.out, stem), self.files(out, stem)
            self.assertGreater(len(mine), 20)
            self.assertEqual(sorted(mine), sorted(theirs))
            self.assertEqual([k for k in mine if mine[k] != theirs[k]], [], stem)
        self.assertEqual(w.bye(), (0, b""))

    def test_faults_leave_the_worker_working(self):
        w = self.worker(**PLAIN)
        ref = w.call("build", **job(0))
        self.assertIn("ok", ref)
        bad = [("exec", {}), ("build", {}), ("build", job(1, extra=1)), ("build", job(1, aid=True)),
               ("build", job(1, lat="46.5")), ("build", job(1, lon=None)), ("build", job(1, lat=10 ** 400)),
               ("build", job(1, q=.3)), ("build", job(1, size=1000)), ("build", job(1, hm_zoom=14.0)),
               ("build", job(1, provisional=1)), ("build", job(1, ground_at=[0])), ("build", job(1, name="../x.png")),
               ("build", job(1, name="hm_2_0_0_1.png", ter_name="hm_2_0_0_1.ter")),
               ("build", job(1, ter_name="hm_1_0_0_2.ter")),
               ("build", job(1, name="\ud800")), ("build", job(1, lat=47.0))]
        for kind, args in bad:
            with self.subTest(kind=kind, args=str(args)[:200]):
                self.assertEqual(w.call(kind, **args)["fault"]["kind"], "refused")
        self.assertEqual(self.files(w.out, "hm_1_0_0_1"), {})
        os.makedirs(os.path.join(w.out, "hm_1_0_0_2.ter", "x"))         # (a job that raises: no file goes there)
        fault = w.call("build", **job(2))["fault"]
        self.assertEqual((fault["kind"], fault["trace"][:9]), ("failed", "Traceback"))
        listed = Path(w.out, "abandoned_anchors.json")
        listed.write_text("[5]")
        self.assertEqual(w.call("build", **job(3, aid=5))["fault"]["kind"], "cancelled")
        self.assertEqual(self.files(w.out, "hm_5_"), {})
        listed.unlink()
        for aid in (1, 5):
            self.assertIn("ok", w.call("build", **job(4, aid=aid)))
            self.assertEqual(self.files(w.out, f"hm_{aid}_0_0_4"), self.files(w.out, "hm_1_0_0_0"))

    def test_the_next_worker_reads_what_the_first_one_kept(self):
        folders = self.folders()
        read = lambda w, n: w.call("build", **job(n, 1536.0))["ok"]["stages"]["heights"] == 0       # noqa: E731
        first = self.worker(folders=folders, **PLAIN)
        first.call("build", **job(0, -1536.0))      # (a process's first build is not kept: the elevation's file list)
        self.assertEqual([read(first, 1), read(first, 2)], [False, True])
        first.p.kill()
        run = first.hello["ok"]["run"]
        self.assertEqual(set(run), set(jobworker.RUN))
        second = self.worker(folders=folders, run=run, **PLAIN)
        self.assertEqual(second.hello["ok"]["run"], run)
        self.assertTrue(read(second, 3))
        self.assertFalse(read(self.worker(folders=folders, **PLAIN), 4))        # (decided anew: keys of its own)

    def test_each_switch_reaches_its_place(self):
        code = """
seen = {}
def watch(frame, event, arg):
    if event == 'call' and frame.f_code.co_name == 'init' and frame.f_globals['__name__'] == 'blockworker':
        seen.update(frame.f_locals)
        sys.setprofile(None)
sys.setprofile(watch)
jobworker.KINDS['seen'] = lambda a, s: seen
"""
        for on in (True, False):        # (neighbours differ, and each switch has both values)
            want = dict(roads=True, grading=on, road_widths=not on, surface=on, sea=not on, gas_stations=on,
                        regional_poles="on" if on else "off", log_level=30 if on else 40)
            w = self.worker(script(code, start=True), **want)
            self.assertEqual(w.call("seen")["ok"], dict(
                want, cache_dir=w.init["args"]["cache_dir"], offline=True, warm_q=None, airports=False, nice=0,
                roads_in_ground=None))

    def test_a_module_imported_too_early_stops_the_start(self):
        w = self.worker(script("import plancache", start=True), **PLAIN)
        self.assertIn("read at import", w.hello["fault"]["text"])
        self.assertEqual(w.p.wait(20), jobworker.NOT_STARTED)


class ChannelTest(Case):
    def test_a_frame_against_the_rules_ends_the_process(self):
        good = {"n": 1, "kind": "survey", "args": {}}
        bad = {"garbage": b"\0" * 64, "too long": HEAD.pack(b"BNJ1", (1 << 20) + 1, 0),
               "a body": frame(good, 1), "a huge body": frame(good, 2 ** 64 - 1), "not JSON": frame(0, raw=b"{"),
               "a list": frame([1]), "not UTF-8": frame(0, raw=b'"\xff"'), "NaN": frame(dict(good, args=math.nan)),
               "deep": frame(0, raw=b'{"n":' + b"[" * 500000), "n too high": frame(dict(good, n=2)),
               "n true": frame(dict(good, n=True)), "one more key": frame(dict(good, x=1)),
               "two at once": frame(good) + frame(dict(good, n=2))}
        slow = "jobworker.KINDS['survey'] = lambda a, s: time.sleep(60)"
        for name, data in bad.items():
            with self.subTest(name):
                w = self.worker(script(slow))
                self.assertIn("ok", w.hello)
                w.raw(data)
                self.assertEqual(w.p.wait(20), jobworker.BROKEN)
                self.assertEqual(w.p.stdout.read(), b"")
                self.assertIn("broken channel", w.text())
        w = self.worker(script(""), begin=False)
        w.raw(frame(good))
        self.assertEqual(w.p.wait(20), jobworker.BROKEN)
        w = self.worker(script(""))         # (the right frame passes the same way)
        w.raw(frame(good))
        self.assertEqual(w.read()["fault"]["kind"], "refused")

    def test_starts_refused(self):
        folders = self.folders()
        cache, user, out = folders
        run = dict.fromkeys(jobworker.RUN)
        for over in (dict(v=2), dict(v=True), dict(offline=False), dict(roads=False), dict(cache_dir="cache"),
                     dict(out_dir=user),
                     dict(out_dir=out + "2"), dict(nice=1), dict(run={}), dict(run={**run, "PATH": "x"}),
                     dict(run={**run, "BNGE_PLAN_RUN": "../x"}),
                     dict(run={**run, "BNGE_PAGES_SESSION": os.path.join(user, "1_2")})):
            with self.subTest(str(over)[:200]):
                w = self.worker(script(""), folders, **over)
                self.assertEqual(w.hello["fault"]["kind"], "refused")
                self.assertEqual(w.p.wait(20), jobworker.NOT_STARTED)
        self.assertIn("0.0.0", self.worker(script("", start=True), folders, app="0.0.0").hello["fault"]["text"])
        self.assertIn("ok", self.worker(script(""), folders, run=run).hello)

    NOISE = """
import atexit, ctypes, subprocess
def noise(a, s):
    print('STRAY 1'); sys.__stdout__.write('STRAY 2\\n'); sys.__stdout__.flush(); os.write(1, b'STRAY 3\\n')
    subprocess.run([sys.executable, '-c', "print('STRAY 4')"], check=True)
    if os.name != 'nt':
        c = ctypes.CDLL(None); c.printf(b'STRAY 5\\n'); c.fflush(None)
    return {'stdin': sys.stdin.read()}
jobworker.KINDS['noise'] = noise
atexit.register(lambda: print('STRAY exit'))
"""

    def test_stray_output_goes_to_the_log(self):
        w = self.worker(script(self.NOISE))
        for _ in range(2):
            self.assertEqual(w.call("noise")["ok"], {"stdin": ""})
        self.assertEqual(w.bye(), (0, b""))
        for word in ["1", "2", "3", "4", "exit"] + ([] if os.name == "nt" else ["5"]):
            self.assertIn(f"STRAY {word}", w.text())
        # (the channel left where it was: the same words break the first answer)
        w = self.worker(script(self.NOISE + "jobworker.take_channel = lambda: (open(0, 'rb', buffering=0, "
                                            "closefd=False), open(1, 'wb', buffering=0, closefd=False))"))
        with self.assertRaises(ValueError):
            w.call("noise")

    @unittest.skipIf(os.name == "nt", "a shell that closes a descriptor")
    def test_no_stderr_at_the_start(self):
        w = self.worker(["sh", "-c", 'exec "$@" 2>&-', "sh"] + script(self.NOISE))
        self.assertEqual(w.call("noise")["ok"], {"stdin": ""})
        self.assertEqual(w.bye(), (0, b""))

    def test_faults_are_frames(self):
        code = """
import errno
def f(a, s):
    k = a['k']
    if k == 'nan': return {'x': float('nan')}
    if k == 'long': return {'x': 'y' * (1 << 21)}
    if k == 'type': return {'x': b''}
    if k == 'exit': sys.exit(1)
    if k == 'memory': raise MemoryError()
    if k == 'mmap': raise OSError(errno.ENOMEM, 'no memory')
    if k in ('thread', 'panic'):
        raise type('PanicException', (BaseException,), {})(k == 'thread' and 'failed to spawn thread: Os { code: 11 }')
    if k == 'disk': raise OSError(errno.ENOSPC, 'full')
    if k == 'native': raise OSError(f"full (os error {112 if os.name == 'nt' else errno.ENOSPC})")
    if k == 'name': raise RuntimeError(chr(0xdcff) + 'z' * 9999)
    return {'x': 1}
jobworker.KINDS['f'] = f
"""
        w = self.worker(script(code))
        for k, kind in dict(nan="failed", long="failed", type="failed", exit="failed", memory="memory", mmap="memory",
                            thread="memory", panic="failed", disk="disk", native="disk", name="failed").items():
            fault = w.call("f", k=k)["fault"]
            self.assertEqual((k, fault["kind"]), (k, kind))
            self.assertLessEqual(len(fault["text"]), jobworker.TEXT_MAX)
            self.assertLessEqual(len(fault["trace"]), jobworker.TRACE_MAX)
        self.assertEqual(fault["text"], "?" + "z" * (jobworker.TEXT_MAX - 1))
        self.assertEqual(w.call("f", k="")["ok"], {"x": 1})


class QuestionTest(Case):
    """A job asks the host for files while it runs."""

    ASK = """
import threading, traceback
def ask(a, s):
    def one(i):
        try:
            jobworker._questions.files("cells", [(14, i, 2)])
            out[i] = "there"
        except Exception as e:
            out[i] = f"{type(e).__name__}: {e}"
    out, all = {}, [threading.Thread(target=one, args=(i,), daemon=not a.get("pool")) for i in range(a["n"])]
    if a.get("cancel"):
        import xproc
        end = threading.Event()
        xproc.set_cancel(end.is_set)            # (as blockworker's jobs do)
        threading.Timer(1.0, end.set).start()
    [t.start() for t in all]
    while len(jobworker._questions.open) < a.get("until", 0):
        time.sleep(0.01)
    [t.join() for t in all[:a.get("wait", len(all))]]
    s["left"] = all
    return {"out": [out.get(i) for i in range(len(all))]}
def late(a, s):
    [t.join(20) for t in s["left"]]
    return ask({"n": 1}, s) if a["again"] else {}
jobworker.KINDS.update(ask=ask, late=late)
"""

    def folders(self):          # (nothing in them is read here: no copy of the cache)
        top = Path(tempfile.mkdtemp(dir=_top["dir"].name))
        got = [top / "cache", top / "game", top / "game" / "temp" / "beamngEarth" / "s1"]
        for path in (got[0], got[2]):
            path.mkdir(parents=True)
        return [str(p) for p in got]

    def question(self, w, n, k):
        got = w.read()
        x = got["keys"][0][1]
        self.assertEqual(got, {"n": n, "ask": k, "what": "files", "archive": "cells", "keys": [[14, x, 2]]})
        return x

    def reply(self, w, k, n=None, **more):
        w.raw(frame({"n": w.n if n is None else n, "answer": k, "ok": True, **more}))

    def test_questions_and_answers_in_any_order(self):
        w = self.worker(script(self.ASK))
        w.ask("ask", n=3)
        for k in (1, 2, 3):
            self.question(w, 1, k)
        self.reply(w, 3)
        self.reply(w, 1)
        self.reply(w, 1, ok=False, why="late")                  # (nobody waits for it)
        self.reply(w, 2)
        self.assertEqual(w.read()["ok"], {"out": ["there"] * 3})
        w.ask("ask", n=1)                                       # (the number goes on in the next job)
        self.question(w, 2, 4)
        self.reply(w, 4, ok=False, why="HTTP 503")
        for n in (2, 3):                                        # (whatever the job says, and it does no other one)
            got = w.read()
            self.assertEqual((got["n"], got["fault"]["kind"], got["fault"]["text"]), (n, "supply", "HTTP 503"))
            if n == 2:
                w.ask("ask", n=1)
        self.assertEqual(w.bye()[0], 0)

    def test_sixteen_at_once(self):
        w = self.worker(script(self.ASK))
        w.ask("ask", n=17)
        for k in range(1, 17):
            self.question(w, 1, k)
        self.reply(w, 5)
        self.question(w, 1, 17)
        for k in range(1, 18):
            self.reply(w, k)
        self.assertEqual(w.read()["ok"], {"out": ["there"] * 17})

    def test_questions_that_outlive_their_job_are_asked_again_in_the_next(self):
        w = self.worker(script(self.ASK))
        w.ask("ask", n=2, wait=0, until=2)
        got = [w.read() for _ in range(3)]
        self.assertEqual(sum("ask" in g for g in got[:2]), 2)   # (both before the job's own answer)
        self.assertEqual(got[2]["ok"], {"out": [None, None]})
        self.reply(w, 1)                                        # (crosses it)
        time.sleep(1.0)
        w.ask("late", again=True)                               # (it waits for them, then asks for itself)
        self.assertEqual({self.question(w, 2, k) for k in (3, 4)}, {0, 1})
        self.reply(w, 2, n=1)
        self.reply(w, 3)
        self.reply(w, 4)
        self.question(w, 2, 5)
        self.reply(w, 5)
        self.assertEqual(w.read()["ok"], {"out": ["there"]})
        w.ask("ask", n=2, wait=0, until=2, pool=True)           # (threads that Python's own end waits for)
        [w.read() for _ in range(3)]
        self.assertEqual(w.bye()[0], 0)

    def test_a_cancelled_job_waits_no_longer(self):
        w = self.worker(script(self.ASK))
        w.ask("ask", n=1, cancel=True)
        self.question(w, 1, 1)
        self.assertEqual(w.read()["fault"]["text"], "the job was given up")

    def test_a_cancelled_job_does_not_ask_on(self):
        w = self.worker(script(self.ASK))
        w.ask("ask", n=30, cancel=True)                         # (16 ask, and nobody after them)
        for k in range(1, 17):
            self.question(w, 1, k)
        self.assertEqual(w.read()["fault"]["kind"], "supply")

    def test_a_wrong_answer_ends_the_process(self):
        right = {"n": 1, "answer": 1, "ok": True}
        for name, over in {"another job": dict(n=2), "not asked": dict(answer=2), "number 0": dict(answer=0),
                           "true": dict(answer=True), "ok 1": dict(ok=1), "no reason": dict(ok=False),
                           "a reason for ok": dict(why="x"), "a long reason": dict(ok=False, why="x" * 501),
                           "one more": dict(x=1)}.items():
            with self.subTest(name):
                w = self.worker(script(self.ASK))
                w.ask("ask", n=1)
                self.question(w, 1, 1)
                w.raw(frame({**right, **over}))
                self.assertEqual(w.p.wait(20), jobworker.BROKEN)
                self.assertIn("broken channel", w.text())
        w = self.worker(script(self.ASK))                       # (a job while one waits for files)
        w.ask("ask", n=1)
        self.question(w, 1, 1)
        w.ask("ask", n=1)
        self.assertEqual(w.p.wait(20), jobworker.BROKEN)


class CellTest(Case):
    """Blocks from map cells that the host brings when the worker asks for them (BNGEARTH_ASK_CELLS)."""

    RELEASE = "2026-10-21.0"

    @classmethod
    def setUpClass(cls):
        """The test place's map as a build's cells: the arrays that its layers' own files have."""
        import cip
        import mapcells
        import mapdata
        import netfetch
        cls.cells, layer_name = {}, mapdata.MapData.layer_name
        with mock.patch.dict(os.environ, ENV, clear=True):
            md, c = mapdata.MapData(_top["cache"], fetcher=netfetch.Fetcher(offline=True)), mapcells.cell_of(LAT, LON)
            for x in range(c.x - 2, c.x + 3):
                for y in range(c.y - 2, c.y + 3):
                    key, sections = type(c)(c.z, x, y), {}
                    for layer in filter(mapdata._cip_layer, mapdata.ALL_LAYERS):
                        with np.load(md.path(key, layer)) as f:
                            sections[f"m:{layer_name(layer)}"] = {k: f[k] for k in f.files}
                    cls.cells[14, x, y] = cip.encode_cell(key, sections)
            inputs = {"code": cip.code_inputs(cls.RELEASE), "data": {}}
        cls.build = cip.build_id(inputs)
        cls.index = {"format": "cip", "version": cip.FORMAT, "release": cls.RELEASE, "build": cls.build,
                     "archive": "cells", "inputs": inputs, "parts": [],
                     "coverage": [[c.x - 2, c.y - 2, c.x + 2, c.y + 2]]}

    def cell_worker(self, there=(), index=None):
        """A worker that finds only the build's index and these cells, and none of the layers' own files."""
        self.place(there, index)
        return self.next_worker()

    def place(self, there=(), index=None):
        import shutil
        cache, user, out = self.folders()
        shutil.rmtree(os.path.join(cache, "mapdata"))
        self.top = Path(cache, "mapdata", "raw", "cip", self.RELEASE, self.build, "cells")
        self.top.mkdir(parents=True)
        (self.top / "index.json").write_text(json.dumps(index or self.index), encoding="utf-8")
        self.bring(there)
        self.at = cache, user, out

    def next_worker(self, run=None, **over):
        return self.worker(folders=self.at, run=run, **over, env={
            "BNE_V2_CIP": "on", "BNE_V2_CIP_BUILD": self.build, "BNGE_OVERTURE_RELEASE": self.RELEASE,
            "BNGEARTH_ASK_CELLS": "1"})

    def cell_file(self, k):
        return self.top / "tiles" / str(k[0]) / str(k[1]) / f"{k[2]}.cip"

    def bringing(self, keys):
        self.bring(keys)
        return {"ok": True}

    def wanted(self):
        """The block's files as the layers' own files make them."""
        if not hasattr(type(self), "whole"):
            w = self.worker()
            self.assertTrue(w.call("build", **job(0))["ok"]["roadsComplete"])
            type(self).whole = self.files(w.out, "hm_1_0_0_0")
        return self.whole

    def same(self, w, serial):
        want, mine = self.wanted(), self.files(w.out, f"hm_1_0_0_{serial}")
        self.assertEqual(sorted(mine), sorted(want))
        self.assertEqual([k for k in want if mine[k] != want[k]], [])

    @staticmethod
    def put(path, data):
        """As the host does: in one step, for other threads read. What is there already stays, and Windows is asked
        again when it holds a file that is being read (store.rs)."""
        with contextlib.suppress(OSError):
            if path.read_bytes() == data:
                return
        new = path.with_suffix(".new")
        new.write_bytes(data)
        for wait in (0.02, 0.05, 0.1, 0.25, 0.5, None):
            try:
                return os.replace(new, path)
            except PermissionError:
                if wait is None:
                    raise
                time.sleep(wait)

    def bring(self, keys):
        for z, x, y in keys:
            path = self.cell_file((z, x, y))
            path.parent.mkdir(parents=True, exist_ok=True)
            self.put(path, self.cells[z, x, y])

    def finish(self, w, answer):
        """(the job's answer, all keys asked for). answer(keys) -> fields of the host's answer."""
        asked = []
        while True:
            got = w.read()
            if "ask" not in got:
                return got, asked
            self.assertEqual((got["what"], got["archive"]), ("files", "cells"))
            asked += map(tuple, got["keys"])
            w.raw(frame({"n": got["n"], "answer": got["ask"], **answer(asked[-len(got["keys"]):])}))

    def test_a_block_is_the_same_wherever_its_map_comes_from(self):
        for there in ((), self.cells):
            with self.subTest(there=len(there)):
                w = self.cell_worker(there)
                self.assertEqual(w.hello["ok"]["cells"], {"build": self.build})
                w.ask("build", **job(0))
                got, asked = self.finish(w, self.bringing)
                self.assertTrue(got["ok"]["roadsComplete"], got)
                self.assertEqual(len(asked), len(set(asked)))
                self.assertEqual(not asked, bool(there))
                self.assertLessEqual(set(asked), set(self.cells))
                self.same(w, 0)
                w.ask("build", **job(1, 256.0))         # (the next one finds them)
                self.assertEqual(set(self.finish(w, self.bringing)[1]) & set(asked), set())

    def test_ground_without_roads_waits_for_its_cells_too(self):
        """Nothing reads the block's cells before the paint then, which takes only those that are on disk."""
        only = dict(roads=False, grading=False, road_widths=False)
        plain = self.worker(**only)
        self.assertTrue(plain.call("build", **job(0))["ok"]["surfaceComplete"])
        self.place()
        w = self.next_worker(**only)
        w.ask("build", **job(0))
        got, asked = self.finish(w, self.bringing)
        self.assertTrue(got["ok"]["surfaceComplete"], got)
        self.assertIn(sorted(self.cells)[len(self.cells) // 2], asked)
        self.assertEqual(self.files(w.out, "hm_"), self.files(plain.out, "hm_"))
        self.place(self.cells)
        middle = sorted(self.cells)[len(self.cells) // 2]
        self.cell_file(middle).write_bytes(self.cells[middle][:9])
        w = self.next_worker(**only)
        w.ask("build", **job(0))
        got, _ = self.finish(w, None)
        self.assertEqual(got.get("fault", {}).get("text"), "a map cell is damaged", got)
        self.assertFalse(self.cell_file(middle).exists())

    def test_the_cells_beside_a_block_that_its_paint_reads(self):
        """The land cover's border wavers by up to 11 m (surface.WARP_OCTAVES)."""
        import cip
        import surface
        self.assertLessEqual(sum(size for _, size in surface.WARP_OCTAVES), 16.0)
        got = []

        class Reader:
            def archive(self):
                return self

            def open(self, _kind):
                return self

            def covers_xy(self, _sq):
                return True

            def fetch_squares(self, _arch, squares, _kind):
                got.extend(squares)

            def _cell_bytes(self, key, _kind):
                self.read.append((key.z, key.x, key.y))
        x, lat = 8555, 46.5
        for beside, both in ((5.0, True), (40.0, False)):       # (from the block's east edge to the next cell, m)
            with self.subTest(beside=beside), mock.patch.object(cip, "any_reader", Reader):
                got.clear()
                Reader.read = []
                lon = (x + 1) / 2 ** cip.ZOOM * 360 - 180 - (512 + beside) / (111_320 * math.cos(math.radians(lat)))
                jobworker._cells_under(lat, lon, 0.0, 0.0, 512.0)
                self.assertEqual({k[1] for k in got}, {x, x + 1} if both else {x})
                self.assertEqual(Reader.read, got)

    def given_up(self, w, answer, said):
        """The job ends in a fault with this reason, and the session's next worker builds the block whole."""
        got, asked = self.finish(w, answer)
        self.assertEqual((got["fault"]["kind"], got["fault"]["type"]), ("supply", "Lost"), got)
        self.assertRegex(got["fault"]["text"], said)
        w.ask("build", **job(2, 256.0))                         # (this one builds no more)
        self.assertEqual(self.finish(w, None)[0]["fault"]["kind"], "supply")
        self.assertEqual(w.bye()[0], 0)
        self.assertEqual([p.name for p in Path(self.at[0]).rglob("*.short")], [])       # (no plans made without it)
        w = self.next_worker(w.hello["ok"]["run"])
        w.ask("build", **job(1))
        got, again = self.finish(w, self.bringing)
        self.assertTrue(got["ok"]["roadsComplete"], got)
        self.same(w, 1)
        return asked, again

    def test_without_one_of_its_cells_there_is_no_block(self):
        middle = sorted(self.cells)[len(self.cells) // 2]
        for name, answer, said in (("none", lambda _: {"ok": False, "why": "HTTP 503"}, "^HTTP 503$"),
                                   ("wrong", lambda _: {"ok": True}, "^a map cell is not in the cache$")):
            with self.subTest(name):
                w = self.cell_worker([k for k in self.cells if k != middle])
                w.ask("build", **job(0))
                self.assertEqual(self.given_up(w, answer, said), ([middle], [middle]))

    def test_an_empty_cell_is_only_believed_when_the_host_has_seen_it(self):
        middle = sorted(self.cells)[len(self.cells) // 2]
        w = self.cell_worker(self.cells)
        self.cell_file(middle).write_bytes(b"")                 # (as a power cut leaves it)
        w.ask("build", **job(0))
        got, asked = self.finish(w, self.bringing)
        self.assertEqual(asked, [middle])
        self.assertTrue(got["ok"]["roadsComplete"], got)
        self.same(w, 0)
        w = self.cell_worker(self.cells)
        east = 14, middle[1] + 1, middle[2]                     # (the block does not touch it)
        self.cell_file(east).write_bytes(b"")
        w.ask("build", **job(0))
        got, asked = self.finish(w, lambda _: {"ok": True})     # (the build has no content there: asked for once)
        self.assertEqual((asked, "ok" in got), ([east], True), got.get("fault"))
        w.ask("build", **job(1))
        self.assertEqual(self.finish(w, None)[1], [])

    def test_an_empty_cell_is_not_remembered_as_one_without_content(self):
        """The reader keeps what a cell holds. The host brings those beside a block at any time."""
        middle = sorted(self.cells)[len(self.cells) // 2]
        self.place(self.cells)
        self.cell_file(middle).write_bytes(b"")
        w = self.next_worker(cmd=script("""
def has(a, _session):
    import cip, mapcells
    cip.any_reader().archive().open("demand")
    return {"has": cip.any_reader().has_section(mapcells.CellKey(*a["key"]), a["name"])}
jobworker.KINDS["has"] = has""", start=True))
        import cip
        name = next(n for n, *_ in cip.cell_sections(self.cells[middle]) if n.split(".")[0] == "m:roads")
        look = lambda: w.call("has", key=middle, name=name)["ok"]["has"]        # noqa: E731
        self.assertFalse(look())
        self.bring([middle])
        self.assertTrue(look())

    def test_a_cancelled_job_leaves_nothing_short(self):
        middle = sorted(self.cells)[len(self.cells) // 2]
        listed = lambda w: Path(w.out, "abandoned_anchors.json")        # noqa: E731
        w = self.cell_worker([k for k in self.cells if k != middle])

        def leave(_keys):
            listed(w).write_text("[1]", encoding="utf-8")
            time.sleep(1.5)
            listed(w).unlink()
            return {"ok": True}
        w.ask("build", **job(0))
        self.assertEqual(self.given_up(w, leave, "^the job was given up$"), ([middle], [middle]))

    def test_a_damaged_cell_is_asked_for_again(self):
        import cip
        import mapcells
        middle = sorted(self.cells)[len(self.cells) // 2]
        good, key = self.cells[middle], mapcells.CellKey(*middle)

        def readable(bad, section):
            try:
                return section in cip.decode_cell(key, bad, [section])
            except ValueError:
                return False
        roads, houses = (next(n for n, *_ in cip.cell_sections(good) if n.split(".")[0] == f"m:{layer}")
                         for layer in ("roads", "buildings"))
        junk = cip.encode_cell(key, {**cip.decode_cell(key, good), houses: b"junk"})
        at = junk.index(bytes([len(houses)]) + houses.encode()) + 1 + len(houses)       # (the letter of its codec)
        self.assertEqual(junk[at:at + 1], b"B")
        bad = junk[:at] + b"A" + junk[at + 1:]          # (roads are planned before anybody sees it)
        self.assertEqual((readable(bad, roads), readable(bad, houses)), (True, False))
        for name, bytes_ in (("table", good[:9]), ("body", good[:-400] + bytes(400)), ("houses", bad)):
            with self.subTest(name):
                w = self.cell_worker(self.cells)
                self.cell_file(middle).write_bytes(bytes_)
                w.ask("build", **job(0))
                self.assertEqual(self.given_up(w, None, "^a map cell is damaged$"), ([], [middle]))

    def test_a_build_of_other_code_is_refused(self):
        inputs = {**self.index["inputs"], "code": {**self.index["inputs"]["code"], "pipeline": -1}}
        w = self.cell_worker(index={**self.index, "inputs": inputs})
        self.assertIn("pipeline differ", w.hello["ok"]["cells"]["refused"])


class RestTest(CellTest):
    """What the published build leaves out, from the same host: the ground cover of every cell, and the cells without a
    road, building or place, here the block's own."""

    # A worker that need not download OpenStreetMap's road tags (here none) and the list of the elevation's files: the
    # block cache only takes a block with roads if both were read.
    TAGGED = script("""
plain = jobworker.start
def start(a):
    done = plain(a)
    from dem import Dem
    from mapdata import MapData
    Dem._coverage = lambda _self, field="index": {(33, 22): 14} if field == "index" else None
    MapData._osm_read = lambda *_: ({}, [], lambda _need: {}, "20261228T0000Z")
    MapData.osm_tags_build = lambda _self, network=True: "20261228T0000Z"
    return done
jobworker.start = start""", start=True)

    @classmethod
    def setUpClass(cls):
        import bnwt
        import cip
        import mapcells
        import mapdata
        import mapfixtures
        import maprasters
        import netfetch
        import rangeread
        super().setUpClass()
        cls.middle = sorted(cls.cells)[len(cls.cells) // 2]
        kept = [mapdata.MapData.layer_name(x) for x in mapdata.ALL_LAYERS if mapdata._cip_layer(x)]
        kept = [x for x in kept if x.split(".")[0] not in ("landcover", "canopy")]
        cls.index, every = {**cls.index, "layers": sorted(kept)}, cls.cells
        cls.cells, cls.others, cls.covers = {}, {}, {}
        with mock.patch.dict(os.environ, ENV, clear=True):
            md = mapdata.MapData(_top["cache"], fetcher=netfetch.Fetcher(offline=True))
            for k, raw in every.items():
                key = mapcells.CellKey(*k)
                cls.cells[k] = cip.encode_cell(key, {n: v for n, v in cip.decode_cell(key, raw).items()
                                                     if n.split(".")[0] not in ("m:landcover", "m:canopy")})
                for name, a in bnwt.ARCHIVES.items():
                    got = {x: (md.cell(key, (x,)).layers[x], {}) for x in a["layers"]}
                    cls.others[name, k] = bnwt.encode_tile(key, got)[0]
        cls.cells[cls.middle] = b""
        plain = functools.partial(mapfixtures.tiff_bytes, compress=False)       # (some megabytes: several requests)
        with mock.patch.object(mapfixtures, "tiff_bytes", plain):
            picture = mapfixtures.worldcover_tiff(45, 6, [mapcells.CellKey(*k) for k in every])
        cls.picture = maprasters.worldcover_tile_name(45, 6)
        step = rangeread.BLOCK
        cls.blocks = {i: picture[at:at + step] for i, at in enumerate(range(0, len(picture), step))}
        cls.size = len(picture)

    def setUp(self):
        self.sea = False

    def raw(self, *names):
        return Path(self.at[0], "mapdata", "raw", *names)

    def tile_file(self, name, k):
        return self.raw("bnwt", self.RELEASE, name, "tiles", str(k[0]), str(k[1]), f"{k[2]}.bnwt")

    def cover_file(self, name):
        import maprasters
        return self.raw("worldcover", maprasters.WORLDCOVER_RELEASE, self.picture, str(name))

    def place(self, there=(), index=None):
        import bnwt
        super().place(there, index)
        for name, a in bnwt.ARCHIVES.items():
            top = self.raw("bnwt", self.RELEASE, name)
            top.mkdir(parents=True)
            (top / "index.json").write_text(json.dumps(dict(
                format="bnwt", version=bnwt.FORMAT, content=bnwt.CONTENT[name], release=self.RELEASE, archive=name,
                source=a["source"], layers=list(a["layers"]), coverage=[[0, 0, 16383, 16383]],
                parts=[{"file": "0.pmtiles", "first": 89478485, "last": 357913940}])))

    def next_worker(self, run=None, asks="1", cmd=TAGGED, second="http://127.0.0.1:9", **over):
        return self.worker(cmd, folders=self.at, run=run, **over, env={
            "BNE_V2_CIP": "on", "BNE_V2_CIP_BUILD": self.build, "BNGE_OVERTURE_RELEASE": self.RELEASE,
            "BNGE_BNWT_URL": second, "BNGEARTH_ASK_CELLS": asks})

    def bring(self, keys, archive="cells"):
        if archive == "cells":
            return super().bring(keys)
        if archive == "worldcover":
            self.cover_file("").mkdir(parents=True, exist_ok=True)
            if self.sea:
                return self.cover_file("404").write_bytes(b"")
            # Separate block requests share this immutable size. Windows may
            # still have the first copy open when the next request arrives.
            size = self.cover_file("size")
            if size.exists():
                self.assertEqual(size.read_bytes(), str(self.size).encode())
            else:
                self.put(size, str(self.size).encode())
            for z, file, i in keys:
                self.assertEqual((z, file), (16, (90 - 48) // 3 * 120 + (6 + 180) // 3))
                if i in self.blocks:
                    self.put(self.cover_file(f"{i}.blk"), self.blocks[i])
            return None
        for z, x, y in keys:
            side = 1 << (14 - z)
            for k in ((14, x * side + i, y * side + j) for i in range(side) for j in range(side)):
                path = self.tile_file(archive, k)
                path.parent.mkdir(parents=True, exist_ok=True)
                self.put(path, self.others.get((archive, k), b""))

    def answered(self, w, but=None, how=None):
        """(the job's answer, {archive: keys}). but: the archive with another answer, how(keys)."""
        asked = {}
        while True:
            got = w.read()
            if "ask" not in got:
                return got, asked
            keys, name = list(map(tuple, got["keys"])), got["archive"]
            asked.setdefault(name, []).extend(keys)
            out = how(keys) if name == but else self.bring(keys, name)
            w.raw(frame({"n": got["n"], "answer": got["ask"], "ok": True, **(out or {})}))

    def reference(self):
        """The block with every layer's own file, the ground cover's made from the picture beforehand."""
        if "ground" not in type(self).__dict__:
            import mapcells
            import mapdata
            import netfetch
            self.at = self.folders()
            self.bring([(16, (90 - 48) // 3 * 120 + 62, i) for i in self.blocks], "worldcover")
            with mock.patch.dict(os.environ, ENV, clear=True):
                md = mapdata.MapData(self.at[0], fetcher=netfetch.Fetcher(offline=True))
                for k in self.cells:
                    key = mapcells.CellKey(*k)
                    os.unlink(md.path(key, "landcover"))
                    md.layer_arrays(key, "landcover")
                md.close()
            w = self.worker(self.TAGGED, folders=self.at)
            got = w.call("build", **job(0))["ok"]
            self.assertTrue(got["roadsComplete"] and got["surfaceComplete"], got)
            type(self).ground = self.files(w.out, "hm_1_0_0_0")
        return self.ground

    def whole(self, w, got, serial=0):
        self.assertTrue(got.get("ok", {}).get("roadsComplete") and got["ok"]["surfaceComplete"], got)
        want, mine = self.reference(), self.files(w.out, f"hm_1_0_0_{serial}")
        self.assertEqual(sorted(mine), sorted(want))
        self.assertEqual([k for k in want if mine[k] != want[k]], [])

    def kept(self):
        """The ground that the block cache has for later sessions."""
        import blockcache
        return [p for p in Path(self.at[0], blockcache.SUBDIR).rglob("*") if p.is_file()]

    def test_the_block_is_the_one_of_the_layers_own_files(self):
        import bnwt
        self.place()
        w = self.next_worker()
        w.ask("build", **job(0))
        got, asked = self.answered(w)
        at = self.at
        self.whole(w, got)
        self.at = at
        self.assertLessEqual({"cells", "worldcover", "base", "transportation"}, set(asked))
        self.assertLessEqual(set(asked), {"cells", "worldcover", *bnwt.ARCHIVES})
        for name, keys in asked.items():
            self.assertEqual(len(keys), len(set(keys)), name)
        self.assertTrue(self.kept())
        w.ask("build", **job(1))                                # (all there)
        got, asked = self.answered(w)
        self.assertEqual(asked, {})
        self.whole(w, got, 1)

    def test_ground_without_its_cover_is_not_kept_for_anybody(self):
        """The two sides of the option on one cache: a host that brings cells alone, and then the server without one."""
        import bnwt
        self.place(self.cells)
        for name in bnwt.ARCHIVES:
            self.bring({(12, x >> 2, y >> 2) for _, x, y in self.cells}, name)
        w = self.next_worker(asks="0")
        got = w.call("build", **job(0))["ok"]
        self.assertEqual((got["roadsComplete"], got["surfaceComplete"]), (True, False))
        self.assertEqual(self.kept(), [])
        self.assertEqual(w.bye()[0], 0)
        w = self.next_worker()
        w.ask("build", **job(0))
        got, _ = self.answered(w, "worldcover", lambda _: {"ok": False, "why": "HTTP 503"})
        self.assertEqual((got["fault"]["type"], got["fault"]["text"]), ("Lost", "HTTP 503"))
        self.assertEqual(self.kept(), [])
        self.assertEqual(w.bye()[0], 0)
        w = self.next_worker()
        w.ask("build", **job(0))
        self.whole(w, self.answered(w)[0])

    def test_after_a_loss_nothing_is_stored(self):
        self.place()
        w = self.next_worker(cmd=script("""
def stores(_a, _session):
    import blockcache, plancache, pools, revisit, roadlayercache
    jobworker._questions.lose("made up")
    c, said = plancache.PlanCache, []
    for f in (c.store, c.stage_store, c.portal_store, c.region_store, blockcache.Build.finish, revisit.store,
              roadlayercache.store, roadlayercache.store_later):
        try:
            f()
        except pools.Abandoned:
            said.append(f)
    os.write(2, b"%d\\n" % len(said))          # (print ends its lines with \\r\\n on Windows)
jobworker.KINDS["stores"] = stores""", start=True))
        self.assertEqual(w.call("stores")["fault"]["text"], "made up")
        self.assertIn("8\n", w.text())

    def test_every_argument_reaches_the_real_stores(self):
        """What test_store_wrappers asks of the tools' wrappers, for each store that the worker guards."""
        import blockcache
        import plancache
        import revisit
        import roadlayercache
        cache = plancache.PlanCache
        stores = [(cache, "store"), (cache, "stage_store"), (cache, "portal_store"), (cache, "region_store"),
                  (blockcache.Build, "finish"), (revisit, "store"), (roadlayercache, "store"),
                  (roadlayercache, "store_later")]
        got = []
        with contextlib.ExitStack() as all_:
            all_.enter_context(mock.patch.object(jobworker, "_questions", mock.Mock(lost=None)))
            for owner, name in stores:
                def real(*args, name=name, **kw):
                    got.append((name, args, kw))
                    return name
                all_.enter_context(mock.patch.object(owner, name, real))
            jobworker._keep_nothing_short()
            for owner, name in stores:
                with self.subTest(name):
                    args, kw = (object(), object(), object()), {"stage": object(), "a_later_keyword": object()}
                    self.assertEqual(getattr(owner, name)(*args, **kw), name)
                    self.assertEqual(got.pop(), (name, args, kw))
        self.assertEqual(got, [])

    def test_without_the_second_archives_a_gap_is_sent_and_not_kept(self):
        """Nobody can bring what the build leaves out then."""
        self.reference()            # (in folders of its own)
        self.place()
        w = self.next_worker(second="off")
        w.ask("build", **job(0))
        got, asked = self.answered(w)
        self.assertFalse(got["ok"]["roadsComplete"] and got["ok"]["surfaceComplete"], got)
        self.assertEqual(set(asked), {"cells", "worldcover"})
        self.assertEqual(self.kept(), [])
        w = self.next_worker()              # (and with them the next one makes the whole block)
        w.ask("build", **job(0))
        self.whole(w, self.answered(w)[0])
        self.assertTrue(self.kept())

    def test_an_answer_without_the_file_is_a_loss(self):
        self.place()
        w = self.next_worker()
        w.ask("build", **job(0))
        got, _ = self.answered(w, "base", lambda _keys: None)
        self.assertEqual(got.get("fault", {}).get("text"), "a map tile is not in the cache", got)
        self.assertEqual(self.kept(), [])

    def test_at_sea_there_is_no_file(self):
        self.place()
        self.sea = True
        w = self.next_worker()
        w.ask("build", **job(0))
        got, asked = self.answered(w)
        self.assertTrue(got["ok"]["roadsComplete"] and got["ok"]["surfaceComplete"], got)
        self.assertEqual(len(asked["worldcover"]), 1)
        self.assertTrue(self.kept())

    def test_what_cannot_be_read_is_brought_again(self):
        import bnwt
        for name in ("base", "transportation"):
            for bad, said in ((b"BNWTjunk", "a map tile cannot be read"), (b"", None)):
                with self.subTest(name, bad=bad):
                    self.place(self.cells)
                    for x in bnwt.ARCHIVES:
                        self.bring([(12, self.middle[1] >> 2, self.middle[2] >> 2)], x)
                    path = self.tile_file(name, self.middle)
                    path.write_bytes(bad)
                    w = self.next_worker()
                    w.ask("build", **job(0))
                    got, asked = self.answered(w)
                    if said is not None:
                        self.assertEqual(got.get("fault", {}).get("text"), said, got)
                        # (dropped, or brought again already for another cell's thread)
                        self.assertFalse(path.exists() and path.read_bytes() == bad)
                        self.assertEqual(self.kept(), [])
                        self.assertEqual(w.bye()[0], 0)
                        w = self.next_worker()
                        w.ask("build", **job(0))
                        got, later = self.answered(w)
                        asked.update(later)
                    self.assertIn(name, asked)
                    self.whole(w, got)
        with self.subTest("cover"):
            self.place()
            w = self.next_worker()
            w.ask("build", **job(0))
            got, _ = self.answered(w, "worldcover", lambda keys: self.bring(keys, "worldcover") or [
                self.cover_file(f"{k[2]}.blk").write_bytes(b"\1" * len(self.blocks[k[2]])) for k in keys] and None)
            self.assertEqual(got["fault"]["text"], "the ground cover is damaged")
            self.assertFalse(self.cover_file("0.blk").exists())
            self.assertEqual(w.bye()[0], 0)
            w = self.next_worker()
            w.ask("build", **job(0))
            self.whole(w, self.answered(w)[0])


for _name in [n for n in dir(CellTest) if n.startswith("test_")]:
    setattr(RestTest, _name, None)          # (its cells and helpers alone)


class CutTest(RestTest):
    """A build's cells from before long roads were followed to their end (pmtiles.FOLLOW): a road cut short in each,
    but not in the block's own cell, which the build leaves out. Overture's own tiles are not to be had."""

    CUT = script("""
exec(TAGGED)
plain_start = jobworker.start
def start(a):
    done = plain_start(a)
    import pmtiles
    pmtiles.follows = lambda: True
    pmtiles.unplaced = lambda cell, arrays: tuple(cell) in CUT and len(arrays["ids"]) > 0
    return done
jobworker.start = start
def again(a, s):
    import blockworker, mapcells
    maps, key = blockworker._s.surface.md, mapcells.CellKey(*sorted(CUT)[0])
    return {"roads": [len(maps.layer_arrays(key, "roads")[0]["ids"]) for _ in range(3)]}
def pinned(a, s):
    import rangeread
    return {"pin": rangeread.pinned_version(None, "u", a["folder"], "demand", 1.0, 1.0, "t")}
jobworker.KINDS.update(again=again, pinned=pinned)""", start=True)

    def cut_worker(self, cut, there=(), **over):
        self.place(there, index={**self.index, "layers": sorted(x.split(".")[0] for x in self.index["layers"])})
        tagged = self.TAGGED[2].split("import jobworker\n")[1].rsplit("\n", 1)[0]
        code = self.CUT[2].replace("exec(TAGGED)", tagged).replace("CUT", repr(set(cut)))
        return self.next_worker(cmd=[*self.CUT[:2], code], **over)

    def test_a_block_with_a_road_cut_short_says_so_and_is_not_kept(self):
        w = self.cut_worker(())
        w.ask("build", **job(0))
        got, _ = self.answered(w)
        self.assertTrue(got["ok"]["roadsComplete"], got)
        self.assertTrue(self.kept())
        w = self.cut_worker(k for k in self.cells if k != self.middle)
        w.ask("build", **job(0))
        got, _ = self.answered(w)
        self.assertIs(got["ok"]["roadsComplete"], False, got)
        self.assertEqual(self.kept(), [])

    def test_so_does_one_from_the_disk_alone(self):
        w = self.cut_worker((), self.cells)             # (what the build leaves out and the ground cover come first)
        w.ask("build", **job(0))
        self.assertTrue(self.answered(w)[0]["ok"]["roadsComplete"])
        with mock.patch.object(self, "place", lambda *_, **__: None):
            w = self.cut_worker((k for k in self.cells if k != self.middle), asks="0")
        got = w.call("build", **job(1, 256.0))
        self.assertIs(got["ok"]["roadsComplete"], False, got)

    def test_the_same_cell_again_is_no_error(self):
        w = self.cut_worker(k for k in self.cells if k != self.middle)
        w.ask("again")
        got, _ = self.answered(w)
        self.assertEqual(got.get("ok", {}).get("roads"), [2, 2, 2], got)

    def test_a_pinned_version_stays_in_use(self):
        w, folder = self.cut_worker(()), Path(self.at[0], "pin")
        folder.mkdir()
        self.assertEqual(w.call("pinned", folder=str(folder))["fault"]["type"], "Offline")
        (folder / "pinned").write_text('"v1"\n4096\n0.0\n', encoding="utf-8")
        self.assertEqual(w.call("pinned", folder=str(folder))["ok"]["pin"][:2], ['"v1"', 4096])
        self.assertEqual([p.name for p in folder.iterdir()], ["pinned"])


class TagTest(RestTest):
    """OpenStreetMap's road tags from the same host: a race track beside the block's roads, which nothing else has."""

    BUILT = "2026-12-27T22:36:48Z"
    TAGGED = script("""
from unittest import mock
plain = jobworker.start
def start(a):
    done = plain(a)
    from dem import Dem
    Dem._coverage = lambda _self, field="index": {(33, 22): 14} if field == "index" else None
    return done
jobworker.start = start
def short(a, s):
    import blockworker, mapcells, osmtagshards
    maps, key = blockworker._s.surface.md, mapcells.cell_of(a["lat"], a["lon"])
    with mock.patch.object(osmtagshards.TagShards, "tile", side_effect=MemoryError("made up")):
        try:
            maps._osm_tile(key, "demand")
        except MemoryError:                     # (as mapdata does for a neighbour cell)
            return {}
jobworker.KINDS["short"] = short""", start=True)

    @classmethod
    def setUpClass(cls):
        """A place of its own: ways of OpenStreetMap come after Overture's roads, by ids that are numbers in hex."""
        import test_roads
        cache, roads = os.path.join(_top["dir"].name, "tagged"), test_roads.features

        def features(*args, **kw):
            return roads(*args, **{**kw, "ids": ["0a", "0b"]})
        with mock.patch.dict(os.environ, ENV, clear=True), mock.patch.object(test_roads, "features", features):
            make_cache(cache)
        cls.enterClassContext(mock.patch.dict(_top, cache=cache))
        super().setUpClass()
        sys.path.insert(0, str(ROOT / "tools"))
        cls.addClassCleanup(sys.path.remove, str(ROOT / "tools"))
        import build_osm_tag_shards as shards
        lat, lon = LAT + 120 / 111132.0, LON + np.arange(-200, 201, 20) / (111320.0 * math.cos(math.radians(LAT)))
        line = np.stack([lon, np.full(len(lon), lat)], 1)
        box = dict(bx0=lon.min(), bx1=lon.max(), by0=lat - 1e-6, by1=lat + 1e-6)
        rows = {"frn": [5], "id": [77], "race": [True], "bus": [False], **{k: [v] for k, v in box.items()},
                **{c: [math.nan] for c in shards.NUMERIC}, **{c: [None] for c in shards.TEXTS}}
        rows.update(width=[12.0], osm_surface=["asphalt"])
        values = dict(highway="raceway", name="Test", surface="asphalt", width="12")
        lines = {5: (77, [values.get(c) for c in shards.LINE_COLS], line)}
        blob = shards.encode_tile({k: np.array(v) if v != [None] and k != "osm_surface" else v
                                   for k, v in rows.items()}, lines, {}, {})
        cls.tag_tiles = {(12, cls.middle[1] >> 2, cls.middle[2] >> 2): shards.deflate(blob)}
        cls.manifest = {"format": 1, "zoom": 12, "built": cls.BUILT, "schema": shards.schema(), "parts": [
            {"archive": "https://t.example/a.pmtiles", "first": 5592405, "last": 22369620}]}

    def tag_file(self, k):
        return Path(self.at[0], "pagesdata", "osmtags", "2026_12_27T22_36_48Z", "tiles", f"{k[1]}_{k[2]}.otg")

    def place(self, there=(), index=None):
        super().place(there, index)
        self.pin()

    def pin(self):
        top = Path(self.at[0], "pagesdata", "osmtags")
        top.mkdir(parents=True, exist_ok=True)
        (top / "manifest.json").write_text(json.dumps(self.manifest), encoding="utf-8")

    def bring(self, keys, archive="cells"):
        if archive != "osmtags":
            return super().bring(keys, archive)
        for k in keys:
            self.assertEqual(k[0], 12)
            self.tag_file(k).parent.mkdir(parents=True, exist_ok=True)
            self.put(self.tag_file(k), self.tag_tiles.get(tuple(k), b""))

    def next_worker(self, tags=BUILT, **over):
        with mock.patch.dict(ENV, {"BNGEARTH_ASK_TAGS": tags}):
            return super().next_worker(cmd=self.TAGGED, **over)

    def reference(self):
        """With every tile of the tags on disk, by a worker that asks for nothing."""
        if "ground" not in type(self).__dict__:
            at = self.at = self.folders()
            self.pin()
            self.bring([(12, x >> 2, y >> 2) for _, x, y in self.cells], "osmtags")
            with mock.patch.object(self, "folders", lambda: at):
                super().reference()
        return self.ground

    def test_the_block_has_the_tags_of_the_disk(self):
        self.place()
        w, at = self.next_worker(), self.at
        w.ask("build", **job(0))
        got, asked = self.answered(w)
        self.whole(w, got)
        self.at = at
        self.assertIn((12, self.middle[1] >> 2, self.middle[2] >> 2), asked["osmtags"])
        self.assertTrue(self.kept())
        w.ask("build", **job(1))                                # (all there)
        got, asked = self.answered(w)
        self.assertEqual(asked, {})
        self.whole(w, got, 1)
        self.place()                                            # (and it is another one without them)
        self.tag_tiles, tiles = {}, self.tag_tiles
        self.addCleanup(setattr, self, "tag_tiles", tiles)
        w = self.next_worker()
        w.ask("build", **job(0))
        got, _ = self.answered(w)
        self.assertTrue(got["ok"]["roadsComplete"], got)
        self.assertNotEqual(self.files(w.out, "hm_1_0_0_0"), self.reference())

    def test_what_cannot_be_read_is_brought_again(self):
        self.reference()
        for bad in (b"junk", b""):
            with self.subTest(bad=bad):
                self.place(self.cells)
                key = next(iter(self.tag_tiles))
                self.bring([key], "osmtags")
                self.tag_file(key).write_bytes(bad)
                w = self.next_worker()
                w.ask("build", **job(0))
                got, asked = self.answered(w)
                if bad:
                    self.assertEqual(got.get("fault", {}).get("text"), "the road tags are damaged", got)
                    self.assertNotIn("not asked for", w.text())     # (the job ends there, and not without tags)
                    self.assertFalse(self.tag_file(key).exists())
                    self.assertEqual(self.kept(), [])
                    self.assertEqual(w.bye()[0], 0)
                    w = self.next_worker()
                    w.ask("build", **job(0))
                    got, asked = self.answered(w)
                self.assertIn(key, asked["osmtags"])
                self.whole(w, got)

    def test_without_its_tags_there_is_no_block(self):
        self.place()
        for answer, said in (({"ok": False, "why": "HTTP 503"}, "HTTP 503"),
                             (None, "the road tags are not in the cache")):
            with self.subTest(said):
                w = self.next_worker()
                w.ask("build", **job(0))
                got, _ = self.answered(w, "osmtags", lambda _keys, a=answer: a)
                self.assertEqual(got.get("fault", {}).get("text"), said, got)
                self.assertEqual(self.kept(), [])

    def test_a_job_short_of_memory_goes_not_on_without_tags(self):
        self.place()
        w = self.next_worker()
        fault = w.call("short", lat=LAT, lon=LON)["fault"]
        self.assertEqual((fault["kind"], fault["text"]), ("memory", "made up"))
        w.ask("build", **job(0))                # (it is that job's alone)
        self.whole(w, self.answered(w)[0])

    def test_only_the_hosts_build_is_asked_for(self):
        """None, or another one than the worker has pinned: the block comes without tags, and is not kept."""
        for tags in ("", "2027-01-03T22:00:00Z"):
            with self.subTest(tags):
                self.place()
                w = self.next_worker(tags=tags)
                self.assertEqual(w.hello["ok"].get("tags", "-"), self.BUILT if tags else "-")
                w.ask("build", **job(0))
                got, asked = self.answered(w)
                self.assertIn("ok", got)
                self.assertNotIn("osmtags", asked)
                self.assertEqual(self.kept(), [])
                # Nothing tells a server that is online not to ask for them, and it is said once.
                self.assertFalse(self.raw("osmtags", "unreachable").exists())
                self.assertEqual(w.text().count("OSM road tags of"), 1, w.text())
        with self.subTest("columns that this worker does not know"), \
                mock.patch.object(self, "manifest", {**self.manifest, "schema": "other"}):
            self.place()
            w = self.next_worker()
            self.assertIsNone(w.hello["ok"]["tags"])
            w.ask("build", **job(0))
            got, asked = self.answered(w)
            self.assertIn("ok", got)
            self.assertNotIn("osmtags", asked)
            self.assertEqual(self.kept(), [])


for _name in [n for n in dir(RestTest) if n.startswith("test_")]:
    for _case in (CutTest, TagTest):
        if _name not in vars(_case):
            setattr(_case, _name, None)
del _case           # (a second name of a test class: its tests would run twice)


class ElevationTest(Case):
    """Blocks from elevation tiles that the host brings when the worker asks for them (BNGEARTH_ASK_ELEVATION)."""

    RELEASE = "0.0.13"
    LAND = {"version": RELEASE, "items": [{"name": "6-33-22", "max_zoom": 14}]}
    SEA = {"version": RELEASE, "items": [{"name": "6-1-1", "max_zoom": 14}]}
    COARSE = {"version": RELEASE, "items": [{"name": "6-2-2", "max_zoom": 14}]}
    HOLE = (14, int((LON + 180) / 360 * 2 ** 14),
            int((1 - math.asinh(math.tan(math.radians(LAT))) / math.pi) / 2 * 2 ** 14))

    def setUp(self):
        self.list, self.at = self.LAND, self.folders()
        self.top = Path(self.at[0], "dem")
        self.clean()

    def clean(self):
        import shutil
        shutil.rmtree(self.top, ignore_errors=True)

    def body(self, archive, k):
        """The tile as its source has it, None: none. At sea only AWS has some. On land HOLE's heights are zoom 13's."""
        import io

        from PIL import Image
        z, x, y = k
        sea = archive == "elevation-sea"
        if sea and x % 2 and y % 2 or not sea and (self.list is self.SEA or k == self.HOLE):
            return None
        px, n0 = (np.arange(256 if sea else 512) + .5) / (256 if sea else 512), 4e7
        u0, v0 = (LON + 180) / 360 * n0, (1 - math.asinh(math.tan(math.radians(LAT))) / math.pi) / 2 * n0
        u, v = (x + px) / 2 ** z * n0 - u0, ((y + px) / 2 ** z * n0 - v0)[:, None]
        h = (0 if sea else 900) + z + 180 * np.sin(u / 2900) * np.cos(v / 2300) + 9 * np.sin(u / 47) * np.sin(v / 61)
        v = np.round((h + 32768) * 256).astype(np.int64)
        out = io.BytesIO()
        Image.fromarray(np.stack([v >> 16, v >> 8 & 255, v & 255], -1).astype(np.uint8)).save(
            out, "PNG" if sea else "WEBP", **({} if sea else {"lossless": True}))
        return out.getvalue()

    def path(self, archive, k):
        folder = self.top / "aws-terrarium" if archive == "elevation-sea" else self.top / "mapterhorn" / self.RELEASE
        return folder / str(k[0]) / str(k[1]) / f"{k[2]}.{'png' if archive == 'elevation-sea' else 'webp'}"

    def bring(self, keys, archive):
        import missindex
        if archive == "elevation-list":
            self.assertEqual(keys, [(0, 0, 0)])
            path = self.top / "mapterhorn" / self.RELEASE / "download_urls.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(self.list), encoding="utf-8")
            return
        for k in keys:
            self.assertLessEqual(k[0], 15 if archive == "elevation-sea" else 16)
            path, body = self.path(archive, k), self.body(archive, k)
            path.parent.mkdir(parents=True, exist_ok=True)
            if body is None:
                missindex.record([str(path.with_suffix(".404"))])
            else:
                path.write_bytes(body)

    def elevation_worker(self, asks="1"):
        return self.worker(folders=self.at, env={"BNGE_DEM_CDN": self.RELEASE, "BNGEARTH_ASK_ELEVATION": asks})

    def answered(self, w, but=None, how=None):
        """(the job's answer, {archive: keys}). but: the archive with another answer, how(keys)."""
        asked = {}
        while True:
            got = w.read()
            if "ask" not in got:
                return got, asked
            keys, name = list(map(tuple, got["keys"])), got["archive"]
            asked.setdefault(name, []).extend(keys)
            out = how(keys) if name == but else self.bring(keys, name)
            w.raw(frame({"n": got["n"], "answer": got["ask"], "ok": True, **(out or {})}))

    def built(self, w, serial=0, **args):
        w.ask("build", **job(serial, **args))
        got, asked = self.answered(w)
        self.assertIn("ok", got, got)
        return self.files(w.out, f"hm_1_0_0_{serial}"), asked

    def on_disk(self, asked):
        """The block of a worker that asks for nothing and has these tiles."""
        self.clean()
        for archive, keys in asked.items():
            self.bring(keys, archive)
        return self.built(self.elevation_worker(asks=""))

    def test_the_block_is_that_of_the_disk(self):
        for self.list, zooms in ((self.LAND, {13, 14}), (self.COARSE, {12})):
            with self.subTest(zooms=zooms):
                self.clean()
                w = self.elevation_worker()
                w.ask("survey", lat=LAT, lon=LON, size=SIZE)            # (the first question of a place)
                survey, first = self.answered(w)
                block, asked = self.built(w)
                again, more = self.built(w, 1)
                self.assertEqual((again, more), (block, {}))
                asked = {name: first.get(name, []) + asked.get(name, []) for name in {**first, **asked}}
                for name, keys in asked.items():
                    self.assertEqual(len(keys), len(set(keys)), name)   # (none twice)
                self.assertEqual(set(asked), {"elevation", "elevation-list"})
                self.assertEqual({k[0] for k in asked["elevation"] if k[0] > 11}, zooms)
                self.assertEqual(self.HOLE in asked["elevation"], 14 in zooms)
                self.assertEqual(self.on_disk(asked), (block, {}))
                plain = self.elevation_worker(asks="").call("survey", lat=LAT, lon=LON, size=SIZE)
                self.assertEqual(plain["ok"], survey["ok"])

    def test_at_sea_it_is_the_other_sources(self):
        self.list = self.SEA
        block, asked = self.built(self.elevation_worker())
        self.assertEqual(set(asked), {"elevation", "elevation-list", "elevation-sea"})
        self.assertLessEqual({k[0] for k in asked["elevation"]}, set(range(13)))        # (the list has no deeper one)
        self.assertEqual(self.on_disk(asked), (block, {}))

    def test_without_its_tiles_there_is_no_block(self):
        for name, sea in (("elevation", False), ("elevation-list", False), ("elevation-sea", True)):
            for answer, said in (({"ok": False, "why": "HTTP 503"}, "HTTP 503"),
                                 (None, "the list of the elevation's files cannot be read" if name.endswith("list")
                                  else "an elevation tile is not in the cache")):
                with self.subTest(name, said=said):
                    self.list = self.SEA if sea else self.LAND
                    w = self.elevation_worker()
                    w.ask("build", **job(0))
                    got, _ = self.answered(w, name, lambda _keys, a=answer: a)
                    self.assertEqual((got["fault"]["kind"], got["fault"]["text"]), ("supply", said), got)
                    self.assertEqual(w.bye()[0], 0)
                    self.clean()

    def test_a_damaged_tile_is_brought_again(self):
        block, asked = self.built(self.elevation_worker())
        deep = [k for k in asked["elevation"] if k[0] == 14 and k != self.HOLE]
        path = self.path("elevation", deep[0])
        self.clean()
        for archive, keys in asked.items():
            self.bring(keys, archive)
        path.write_bytes(path.read_bytes()[:900])
        w = self.elevation_worker()
        got = w.call("build", **job(0))
        self.assertEqual(got["fault"]["text"], "an elevation tile is damaged", got)
        self.assertFalse(path.exists())
        self.assertEqual(w.bye()[0], 0)
        self.assertEqual(self.built(self.elevation_worker()), (block, {"elevation": [deep[0]]}))

    def test_the_poles_are_no_sea(self):
        import polardem
        names = [polardem.file_name(a, b) for a in range(84, 90) for b in range(-180, 180)]
        for listed in (False, True):        # (then the Python server was there, and its files are gone)
            with self.subTest(listed=listed):
                if listed:
                    path = self.top / "copernicus-dem-30m" / "tileList.txt"
                    path.parent.mkdir(parents=True)
                    path.write_text("\n".join(names), encoding="utf-8")
                w = self.elevation_worker()
                w.ask("build", **{**job(0), "lat": 88.0})
                got, _ = self.answered(w)
                self.assertEqual(got["fault"]["text"], "the elevation near the poles is not downloaded", got)

    def test_a_list_that_cannot_be_put_in_its_place_ends_the_job(self):
        """Windows: another program holds the file."""
        w = self.worker(script("""
real = os.replace
def held(a, b):
    if str(b).endswith("download_urls.json"):
        raise PermissionError(13, "held", str(b))
    return real(a, b)
os.replace = held""", start=True), folders=self.at, env={"BNGE_DEM_CDN": self.RELEASE, "BNGEARTH_ASK_ELEVATION": "1"})
        w.ask("build", **job(0))
        got, _ = self.answered(w)
        self.assertEqual(got["fault"]["text"], "the list of the elevation's files cannot be read", got)

    def test_a_lake_without_its_heights_is_not_kept(self):
        """seacarve.py swallows the loss and has no level for the lake."""
        code = script("""
def lake(a, _session):
    sys.path.insert(0, os.path.join(os.path.dirname(jobworker.__file__), "tests"))
    import math, mapcells, seacarve
    import test_seacarve as lakes
    class Dem(lakes.LakeDem):
        def sample(self, *args, **kw):
            if a["lost"]:
                raise jobworker._questions.lose("HTTP 503")
            return super().sample(*args, **kw)
    sea = seacarve.SeaCarver(lakes.LakeMapData(), a["folder"], dem=Dem())
    n, lat = 2 ** mapcells.ZOOM, math.radians(lakes.LAKE_LAT + lakes.D / 2)
    sea._load(int((lakes.LAKE_LON + lakes.D / 2 + 180) / 360 * n), int((1 - math.asinh(math.tan(lat)) / math.pi) / 2 * n))
    return {}
jobworker.KINDS["lake"] = lake""", start=True)
        for lost in (False, True):
            with self.subTest(lost=lost), tempfile.TemporaryDirectory() as folder:
                w = self.worker(code, folders=self.at, env={"BNGE_DEM_CDN": self.RELEASE,
                                                            "BNGEARTH_ASK_ELEVATION": "1"})
                got = w.call("lake", lost=lost, folder=folder)
                self.assertEqual((got.get("fault") or {}).get("text"), "HTTP 503" if lost else None, got)
                files = [p for p in Path(folder).rglob("*") if p.is_file()]
                self.assertEqual(len(files), 0 if lost else 1, files)


class LifeTest(Case):
    SLOW = script("jobworker.KINDS['slow'] = lambda a, s: time.sleep(60)")

    def test_the_end_of_stdin_ends_it(self):
        for busy in (False, True):
            w = self.worker(self.SLOW)
            if busy:
                w.ask("slow")
            time.sleep(1.0)
            self.assertIsNone(w.p.poll())       # (it lives while stdin is open)
            w.p.stdin.close()
            self.assertEqual(w.p.wait(10), 0)

    @unittest.skipIf(os.name == "nt", "signals")
    def test_a_killed_host_and_ctrl_c(self):
        w = self.worker(self.SLOW)
        w.p.send_signal(signal.SIGINT)
        w.ask("slow")
        time.sleep(0.5)
        self.assertIsNone(w.p.poll())
        host = ("import subprocess, time\n"
                f"p = subprocess.Popen({self.SLOW!r}, stdin=subprocess.PIPE, stdout=subprocess.PIPE)\n"
                f"p.stdin.write({frame(w.init)!r}); p.stdin.flush()\n"
                "p.stdout.read(16); print(p.pid, flush=True); time.sleep(60)")
        h = subprocess.Popen([sys.executable, "-c", host], stdout=subprocess.PIPE, env=ENV)
        self.addCleanup(h.stdout.close)
        pid = int(h.stdout.readline())
        self.assertTrue(self.alive(pid))
        h.kill()
        h.wait()
        end = time.monotonic() + 10
        while self.alive(pid):
            if time.monotonic() > end:
                os.kill(pid, signal.SIGKILL)
                self.fail("the worker outlived its host")
            time.sleep(0.05)

    def alive(self, pid):
        try:
            os.kill(pid, 0)
            stat = Path(f"/proc/{pid}/stat")        # (a container without an init never collects an ended orphan)
            return not stat.exists() or stat.read_text().rsplit(")", 1)[1].split()[0] != "Z"
        except (ProcessLookupError, FileNotFoundError):
            return False


class PlaceTest(Case):
    def test_identity(self):
        code = ("import sys, threading; sys.path.insert(0, %r); import jobworker, xproc, blockworker, multiprocessing\n"
                "if sys.argv[1] == 'worker': jobworker.identity(4242)\n"
                "xproc.set_cancel(lambda: True); seen = []\n"
                "t = threading.Thread(target=lambda: seen.append(xproc._cancelled())); t.start(); t.join()\n"
                "p = multiprocessing.parent_process(); print(seen[0], p and p.pid)" % str(SERVER))
        for mode, want in (("worker", "True 4242"), ("plain", "False None")):
            r = subprocess.run([sys.executable, "-c", code, mode], env=ENV, capture_output=True, text=True, timeout=120)
            self.assertEqual(r.stdout.split("\n")[0], want, r.stderr)

    def test_the_server_and_its_cache_keys_do_not_know_it(self):
        import revisit
        closure = revisit.source_closure(str(SERVER))
        self.assertIn("blockworker.py", closure)
        self.assertNotIn("jobworker.py", closure)
        self.assertNotIn("jobworker", (SERVER / "earthd.py").read_text(encoding="utf-8"))

    def test_names_and_order(self):
        import cliffsettings
        import earthargs
        import mtarchive
        import netfetch
        import pagesdata
        import plancache
        import revisit
        import roadsurf
        import xproc
        self.assertEqual(set(jobworker.RUN) - {"BNGE_DECISIONS", "BNGE_LIDARZ", "BNGE_DEM_CDN"}, {
            plancache.RUN_ENV, roadsurf._T0_ENV, xproc.RUN_ENV, revisit.NS_ENV, pagesdata.SESSION_ENV,
            cliffsettings.CHOICES_ENV})
        text = (SERVER / "jobworker.py").read_text(encoding="utf-8")
        for name in (earthargs.UPLOADS_ENV, netfetch.SHARED_ENV, mtarchive.START_BINDINGS_ENV,
                     mtarchive.START_LIST_ENV):
            self.assertIn(f'"{name}"', text)
        # (nothing of the server, nor numpy, before main has set the environment)
        code = (f"import sys; sys.path.insert(0, {str(SERVER)!r}); a = set(sys.modules); import jobworker; "
                "print({m.split('.')[0] for m in set(sys.modules) - a} - set(sys.stdlib_module_names))")
        r = subprocess.run([sys.executable, "-c", code], env=ENV, capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), "{'jobworker'}", r.stderr)

    def test_a_cut_frame_is_the_end(self):
        data = frame({"n": 1})
        self.assertEqual(jobworker.receive(io.BytesIO(data)), {"n": 1})
        for n in (0, 5, len(data) - 1):
            with self.assertRaises(EOFError):
                jobworker.receive(io.BytesIO(data[:n]))


if __name__ == "__main__":
    unittest.main()
