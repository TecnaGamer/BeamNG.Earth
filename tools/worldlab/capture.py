"""Record what the real world server sends the game for one place, with no game running.

Starts server/earthd.py as start.py does for a player with the default settings (settings.lua's, read from it: the options,
the switches that are on by default, the graphics), --setting to change one, plays the mod's side of the protocol (the hello of the
mod beside the server, a teleport, commits, poses with a chase camera, optionally a straight drive with terrain follow
and origin rebases) and keeps everything in one folder, a "capture":

  meta.json        the place, the options, the settings and switches in force, the server's code (git), how the run ended
  messages.jsonl   {"t": s since the teleport was asked for, "d": "in" | "out", "m": message, "f": {path: blob}}: "f"
                   names the bytes every file path in the message had when it came (the pooled shape files are rewritten
                   later), a JSON file's own paths followed; a null blob: the message named a file that was not there
  blobs/           those files by content (<sha256><ext>)
  usage.jsonl      the server's CPU seconds and memory, all its processes, once a second (Linux)
  jobtrace/        the server's job trace (BNGE_JOBTRACE; tools/jobtrace_report.py reads it too)
  server.log
"""
import hashlib
import importlib.util
import json
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SERVER = os.path.join(ROOT, "server")
VFS = "/temp/beamngEarth/"
FORMAT = 1
POSE_S = 0.25
QUICK_VIEW_KM = 8       # --quick: the far field's radius
OWN_OPTIONS = ("--cache-dir", "--user-dir", "--port")   # earthd options --extra may not give (argparse takes a prefix too)
# follow.lua's numbers for a block of 2048 m and up, and for a smaller one: the block centres' grid, how far from the
# centre the next block is asked for and shown, how far it may be from the car, the look-ahead (s, and m at least)
FOLLOW = {True: (256, 300, 450, 420, 4.0, 0.0), False: (128, 128, 192, 260, 5.0, 256.0)}
PLAYER_CACHE = "~/.cache/beamng-earth"
DEFAULT_CACHE = "~/.cache/beamng-earth-worldlab"


def session_tool():
    """tools/portcheck/session.py (its hello and the launcher's options, kept in step by test_portcheck)."""
    name = "worldlab_portcheck_session"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, "tools", "portcheck", "session.py"))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


# --- the player's settings ------------------------------------------------------------------------------------------------
def _lua(server_dir, name):
    path = os.path.join(os.path.dirname(server_dir), "mod", "beamng_earth", "lua", "ge", "extensions", "beamngEarth", name)
    with open(path, encoding="utf-8") as f:
        return f.read()


def _lua_value(s):
    s = s.strip()
    if s[:1] in "'\"":
        return s[1:-1]
    return s == "true" if s in ("true", "false") else float(s) if "." in s else int(s)


def _lua_numbers(text, table):
    """{name: number} of a flat Lua table `M.<table> = { a = 1, ... }`."""
    m = re.search(rf"^M\.{table}\s*=\s*\{{([^}}]*)\}}", text, re.M)
    if m is None:
        raise SystemExit(f"capture: M.{table} not found in the mod's Lua: update capture.py")
    return {k: float(v) for k, v in re.findall(r"(\w+)\s*=\s*(-?[\d.]+)", m.group(1))}


class Settings:
    """The mod's settings as a new player has them (settings.lua SCHEMA beside server_dir), with given = {name: value}
    changed. A name or a value the mod would not take is refused: it would silently do nothing."""

    def __init__(self, server_dir, given=None):
        text = _lua(server_dir, "settings.lua")
        self.version = int(re.search(r"^M\.VERSION\s*=\s*(\d+)", text, re.M).group(1))
        self.kinds, self.values, choices = {}, {}, {}
        for name, kind, value, rest in re.findall(
                r"^  (\w+)\s*=\s*\{\s*kind\s*=\s*'(\w+)',\s*default\s*=\s*('[^']*'|[\w.\-]+)(.*)", text, re.M):
            if value == "rebase.DEFAULT_DISTANCE":
                value = re.search(r"^M\.DEFAULT_DISTANCE\s*=\s*([\d.]+)", _lua(server_dir, "rebase.lua"), re.M).group(1)
            self.kinds[name], self.values[name] = kind, _lua_value(value)
            m = re.search(r"values\s*=\s*\{([^}]*)\}", rest)
            choices[name] = re.findall(r"'([^']*)'", m.group(1)) if m else None
        self.given = {}
        for k, v in (given or {}).items():
            if k not in self.kinds:
                raise SystemExit(f"--setting {k}: the mod has no such setting (settings.lua SCHEMA)")
            kind = self.kinds[k]
            try:
                v = v if kind in ("enum", "string") else json.loads(str(v).lower())
            except ValueError:
                v = None
            if kind == "bool" and not isinstance(v, bool) or kind == "number" and (isinstance(v, bool) or not isinstance(v, (int, float))) \
                    or choices[k] and v not in choices[k]:
                raise SystemExit(f"--setting {k}: " + (f"one of {', '.join(choices[k])}" if choices[k] else f"a {kind}"))
            self.values[k] = self.given[k] = v
        self.tables = {t: _lua_numbers(text, t) for t in ("TERRAIN_DETAIL", "BUILDING_DISTANCE")}
        self.tables["trees"] = _lua_numbers(_lua(server_dir, "trees.lua"), "DISTANCES")

    def after_hello(self):
        """What core.lua sends once the server has answered its hello, in its order."""
        v = self.values
        return [{"type": "gas_stations", "on": True}, {"type": "highway_signs", "on": v["highwaySigns"]},
                {"type": "direction_signs", "on": v["directionSigns"]}, {"type": "road_signs", "on": v["roadSigns"]},
                {"type": "german_junctions", "on": v["germanJunctionSigns"]}, {"type": "town_signs", "on": v["townSigns"]},
                {"type": "road_wear", "value": v["roadDetail"]},
                {"type": "graphics", "lodScale": self.tables["TERRAIN_DETAIL"][v["terrainDetail"]],
                 "treeScale": self.tables["trees"][v["treeDistance"]],
                 "buildingScale": self.tables["BUILDING_DISTANCE"][v["buildingDistance"]], "photoPx": int(v["groundPhoto"]),
                 "viewM": v["viewDistanceKm"] * 1000 if v["viewDistanceMode"] == "fixed" else 0, "lodPx": v["lodPx"]}]

    def write(self, user):
        """The game's settings file in the user folder `user`: what the mod would have saved."""
        os.makedirs(os.path.join(user, "settings"), exist_ok=True)
        with open(os.path.join(user, "settings", "beamngEarth.json"), "w", encoding="utf-8") as f:
            json.dump({"version": self.version, **self.given}, f)


START_ENV = """
import json, os, sys
sys.path.insert(0, sys.argv[1])
import start
env, ids = start.server_env(sys.argv[2], dict(os.environ))
print("\\n" + json.dumps([env, ids]))
"""


def server_env(server_dir, user, env):
    """(the environment start.py gives the server for the settings file in `user`, the experimental switches it turned
    on): that checkout's own code, in a process of its own. Every BNE_ switch is read at import, so it must be there
    before the server starts; a variable already in env is kept."""
    p = subprocess.run([sys.executable, "-c", START_ENV, os.path.dirname(server_dir), user], env=env, capture_output=True,
                       text=True, encoding="utf-8", timeout=120)
    if p.returncode:
        raise SystemExit(f"start.py's settings could not be applied:\n{p.stderr[-2000:]}")
    out, ids = json.loads(p.stdout.splitlines()[-1])
    for k in ("BNGEARTH_RESTARTABLE", "BNGEARTH_START_SETTINGS", "BNGEARTH_RESTART_TIMES"):
        out.pop(k, None)                # (nothing here would start it again)
    return out, ids


def switches_of(env):
    """The server's BNE_ and BNGE_ variables, for meta.json; one that may hold a secret by its name only."""
    return {k: "(set)" if re.search(r"KEY|TOKEN|SECRET|PASS", k) else v for k, v in sorted(env.items())
            if k.startswith(("BNE_", "BNGE_")) and k != "BNGE_JOBTRACE"}


def snap_anchor(lat, lon):
    """The origin a teleport to (lat, lon) gets: the grid of geodesy.lua snapAnchor (what the server keeps is per
    origin, so an origin of our own would find nothing kept and share nothing with a player's)."""
    if abs(lat) > 85.0:
        return lat, lon
    la = math.floor(lat / 0.01 + 0.5) * 0.01
    k = 1
    while math.cos(math.radians(la)) * k * 2 <= 1.0 + 1e-12 and k < 128:
        k *= 2
    lo = math.floor(lon / (0.01 * k) + 0.5) * (0.01 * k)
    lo = lo - 360 if lo >= 180 else lo + 360 if lo < -180 else lo
    return float(f"{la:.6f}"), float(f"{lo:.6f}")


def follow_target(x, y, vx=0.0, vy=0.0, big=False):
    """The next block's centre for a car at (x, y) (follow.lua target; its fast mode, over 540 km/h, left out)."""
    grid, _ask, _show, reach, ahead, least = FOLLOW[big]
    v = math.hypot(vx, vy)
    lead = max(v * ahead, least) if v > 2 else v * ahead
    k = lead / v if v else 0.0

    def axis(p, d):
        c = math.floor((p + d * k) / grid + 0.5) * grid
        if c > p + reach:
            c = math.floor((p + reach) / grid) * grid
        elif c < p - reach:
            c = math.ceil((p - reach) / grid) * grid
        return float(c)
    return axis(x, vx), axis(y, vy)


# --- the recording ----------------------------------------------------------------------------------------------------------
def paths_in(v):
    """Every session file path (a string under /temp/beamngEarth/) in a JSON value, in order."""
    if isinstance(v, str):
        if v.startswith(VFS):
            yield v
    elif isinstance(v, dict):
        for x in v.values():
            yield from paths_in(x)
    elif isinstance(v, (list, tuple)):
        for x in v:
            yield from paths_in(x)


class Recorder:
    """Writes messages.jsonl and blobs/ (see the module doc)."""

    def __init__(self, out, user):
        self.user, self.blobs = user, os.path.join(out, "blobs")
        os.makedirs(self.blobs, exist_ok=True)
        self.f = open(os.path.join(out, "messages.jsonl"), "w", encoding="utf-8")
        self.t0 = self.last_file = time.monotonic()
        self.have, self.n, self.missing = set(), 0, 0

    def start(self):
        """The clock's zero: the teleport's request."""
        self.t0 = time.monotonic()

    def keep(self, vpath, files, depth=0):
        if vpath in files:
            return
        path = os.path.realpath(os.path.join(self.user, vpath.lstrip("/")))
        root = os.path.realpath(os.path.join(self.user, VFS.strip("/")))
        data = None
        if os.path.commonpath([path, root]) == root:
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except OSError:
                pass
        if data is None:
            files[vpath] = None
            self.missing += 1
            return
        ext = os.path.splitext(vpath)[1].lower()
        name = hashlib.sha256(data).hexdigest() + ext
        files[vpath] = name
        if name not in self.have:
            self.have.add(name)
            with open(os.path.join(self.blobs, name), "wb") as f:
                f.write(data)
        if ext == ".json" and depth < 3:
            try:
                inner = json.loads(data)
            except ValueError:
                return
            for p in paths_in(inner):
                self.keep(p, files, depth + 1)

    def add(self, m, way="in"):
        t = time.monotonic()
        files = {}
        if way == "in":
            for p in paths_in(m):
                self.keep(p, files)
            if files:
                self.last_file = time.monotonic()
        rec = {"t": round(t - self.t0, 3), "d": way, "m": m}
        if files:
            rec["f"] = files
        self.f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
        self.n += 1

    def close(self):
        self.f.close()


class Usage(threading.Thread):
    """The server's CPU seconds and memory, its worker processes included, once a second (Linux only). A process that has
    ended keeps what it had used at its last sample. rss_mb counts memory the processes share once for each of them;
    pss_mb, every PSS_EVERY samples (the kernel walks every page for it), counts it once."""
    PSS_EVERY = 5

    def __init__(self, pid, path, clock):
        super().__init__(daemon=True)
        self.pid, self.path, self.clock, self.stop = pid, path, clock, threading.Event()
        self.ours = {}              # (pid, start time) -> CPU s at its last sample
        self.samples = 0

    def sample(self):
        """One line of usage.jsonl. The tree is made from every process's parent: a worker is started by any thread of
        the server, and /proc's list of children is one thread's."""
        tick, page = os.sysconf("SC_CLK_TCK"), os.sysconf("SC_PAGE_SIZE")
        procs, kids = {}, {}
        for p in os.listdir("/proc"):
            if not p.isdigit():
                continue
            try:
                with open(f"/proc/{p}/stat") as f:
                    s = f.read().rsplit(")", 1)[1].split()
                p, parent = int(p), int(s[1])
                procs[p] = (p, int(s[19])), (int(s[11]) + int(s[12])) / tick, int(s[21]) * page
            except (OSError, IndexError, ValueError):       # (it ended meanwhile)
                continue
            kids.setdefault(parent, []).append(p)
        rss, n, seen = 0, 0, set()
        todo = [self.pid] + [p for p, (ident, _, _) in procs.items() if ident in self.ours]     # (one whose parent ended)
        while todo:
            p = todo.pop()
            if p in seen or p not in procs:
                continue
            seen.add(p)
            todo += kids.get(p, [])
            ident, cpu, mem = procs[p]
            self.ours[ident] = cpu
            rss, n = rss + mem, n + 1
        out = {"t": round(self.clock(), 2), "cpu_s": round(sum(self.ours.values()), 2), "rss_mb": round(rss / 2 ** 20, 1),
               "procs": n}
        if self.samples % self.PSS_EVERY == 0:
            out["pss_mb"] = round(sum(self.pss(p) for p in seen) / 1024, 1)
        self.samples += 1
        return out

    @staticmethod
    def pss(pid):
        """A process's memory in kB, each shared page divided among the processes that have it."""
        try:
            with open(f"/proc/{pid}/smaps_rollup") as f:
                return next((int(ln.split()[1]) for ln in f if ln.startswith("Pss:")), 0)
        except (OSError, ValueError):
            return 0

    def run(self):
        if not os.path.isfile(f"/proc/{self.pid}/stat"):
            return
        with open(self.path, "w") as f:
            while not self.stop.wait(1.0):
                f.write(json.dumps(self.sample()) + "\n")
                f.flush()


def git_state(root):
    def git(*a):
        try:
            return subprocess.run(["git", "-C", root, *a], capture_output=True, text=True, timeout=20).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            return ""
    return {"commit": git("rev-parse", "HEAD"), "dirty": bool(git("status", "--porcelain", "--", "server", "native"))}


def check_folders(cache, out, force=False):
    """The player's cache is never used (a dev run's eviction would delete the user's files), and only a folder that
    is empty or an earlier capture is written over."""
    real = os.path.realpath(os.path.expanduser(PLAYER_CACHE))
    for what, p in (("--cache", cache), ("--out", out)):
        rp = os.path.realpath(p)
        if rp == real or rp.startswith(real + os.sep):
            raise SystemExit(f"{what}: refusing the player's own cache {real}: use another folder")
    if os.path.isdir(out) and os.listdir(out):
        if not os.path.isfile(os.path.join(out, "meta.json")):
            raise SystemExit(f"--out: {out} is not empty and not a capture: refusing to write into it")
        if not force:
            raise SystemExit(f"--out: {out} already holds a capture (--force to replace it)")
        for name in ("meta.json", "messages.jsonl", "usage.jsonl", "server.log"):
            if os.path.isfile(os.path.join(out, name)):
                os.remove(os.path.join(out, name))
        for name in ("blobs", "jobtrace"):
            shutil.rmtree(os.path.join(out, name), ignore_errors=True)


def check_extra(extra):
    """The options --extra may not give the server: its cache (the player's could be named past check_folders), its
    user folder and its port are this tool's."""
    for t in extra:
        name = t.split("=", 1)[0]
        if len(name) > 2 and any(o.startswith(name) for o in OWN_OPTIONS):
            raise SystemExit(f"--extra {t}: {', '.join(OWN_OPTIONS)} are worldlab's own (--cache names the cache)")


class Player:
    """The mod's side of one session."""

    def __init__(self, client, rec, a, settings):
        self.c, self.rec, self.a, self.settings = client, rec, a, settings
        self.next = None                            # the block that is ready and not yet shown
        self.aid, self.anchor, self.req = None, None, 0
        self.x = self.y = self.z = 0.0
        self.block, self.asked = None, None         # the committed block (cx, cy, span); the terrain request out
        self.rebasing, self.slots, self.gone = None, {}, []
        self.held = {}                              # previous anchors kept until their tiles go: aid -> expiry
        self.progress, self.graded, self.far_done = None, None, None

    def send(self, m):
        self.rec.add(m, "out")
        self.c.send(m)

    def recv(self, timeout):
        m = self.c.recv(timeout)
        self.rec.add(m)
        return m

    def wait(self, types, timeout, what):
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise TimeoutError(f"{what}: nothing within {timeout:.0f} s")
            m = self.recv(left)
            if m.get("type") in types:
                return m

    def now(self):
        return time.monotonic() - self.rec.t0

    def begin(self, hello):
        self.send(hello)
        said = self.wait(("hello",), 60, "the server's hello")
        big = float(said.get("blockSize") or 1024) * float(said.get("squareSize") or 2) >= 2048
        for m in self.settings.after_hello():
            self.send(m)
        self.rec.start()
        import geodesy
        # (core.lua teleportTo: the origin on its grid, the car at its real place in that frame, the block round it)
        lat, lon = snap_anchor(self.a.lat, self.a.lon)
        at = {}
        if (lat, lon) != (self.a.lat, self.a.lon):
            e, n, _ = geodesy.EnuFrame(lat, lon).geodetic_to_enu(self.a.lat, self.a.lon, 0.0)
            at = {"px": float(e), "py": float(n)}
        cx, cy = follow_target(at["px"], at["py"], big=big) if at else (0.0, 0.0)
        self.req += 1
        self.send({"type": "prepare_anchor", "requestId": self.req, "lat": lat, "lon": lon, "cx": cx, "cy": cy, **at,
                   "purpose": "teleport"})
        m = self.wait(("anchor_ready", "anchor_error"), self.a.timeout, "the anchor")
        if m["type"] == "anchor_error":
            raise RuntimeError(f"anchor error: {m.get('error')}")
        self.commit(m)
        frame = geodesy.EnuFrame(m["lat"], m["lon"])
        e, n, _ = frame.geodetic_to_enu(self.a.lat, self.a.lon, 0.0)
        self.x, self.y = float(e), float(n)

    def commit(self, m):
        import geodesy
        self.aid = m["anchorId"]
        self.anchor = geodesy.EnuFrame(m["lat"], m["lon"])
        self.z = float(m.get("groundZ") or self.z)
        self.send({"type": "commit_anchor", "anchorId": self.aid})
        t = m.get("terrain")
        if t:
            self.commit_block(t)

    def commit_block(self, t):
        self.send({"type": "commit_terrain", "anchorId": self.aid, "cx": t["cx"], "cy": t["cy"]})
        self.block, self.next = (t["cx"], t["cy"], float(t.get("size") or 1024) * float(t.get("squareSize") or 2)), None

    def on(self, m):
        typ = m.get("type")
        if typ in ("anchor_ready", "anchor_error") and m.get("requestId") == self.rebasing:
            self.rebasing = None
            if typ == "anchor_ready":
                lat, lon, _ = self.anchor.enu_to_geodetic(self.x, self.y, 0.0)
                self.held[self.aid] = time.monotonic() + 30.0
                self.commit(m)
                e, n, _ = self.anchor.geodetic_to_enu(float(lat), float(lon), 0.0)
                self.x, self.y = float(e), float(n)
            return
        if typ == "swap_end":       # (the mod's commit barrier: everything staged is shown in one frame, and said so)
            self.send({"type": "swap_done", "gen": m["gen"], "ok": True})
            return
        if m.get("anchorId") != self.aid:
            return
        if typ == "load_progress":
            self.progress = m
        elif typ == "terrain_ready" and self.asked and m.get("requestId") == self.asked:
            self.asked, self.next = None, m
        elif typ == "terrain_error":
            self.asked = None
        elif typ == "terrain_refresh" and self.graded is None:
            self.graded = self.now()
        elif typ == "far_done" and self.far_done is None:
            self.far_done = self.now()
        elif typ == "far_tile" and m.get("slotSerial") is not None and m.get("material"):
            self.slots[m["key"]] = [int(m["material"].rsplit("_", 1)[1]), m["slotSerial"]]
        elif typ in ("far_swap", "far_remove"):
            for k in (m.get("remove", []) if typ == "far_swap" else [m["key"]]):
                if k in self.slots:
                    self.gone.append(self.slots.pop(k))

    def follow(self, vx=0.0, vy=0.0):
        """Terrain follow and origin rebases by the mod's distances (follow.lua, core.lua _rebaseRequest)."""
        if self.rebasing is None and math.hypot(self.x, self.y) >= self.settings.values["rebaseDistance"]:
            import geodesy
            lat, lon, _ = self.anchor.enu_to_geodetic(self.x, self.y, 0.0)
            la, lo = snap_anchor(float(lat), float(lon))
            e, n, _ = geodesy.EnuFrame(la, lo).geodetic_to_enu(float(lat), float(lon), 0.0)
            cx, cy = follow_target(float(e), float(n), vx, vy, self._big())
            self.req += 1
            self.rebasing, self.asked, self.next = self.req, None, None
            self.send({"type": "prepare_anchor", "requestId": self.req, "lat": la, "lon": lo, "cx": cx, "cy": cy,
                       "purpose": "rebase"})
            return
        if self.rebasing or self.asked or not self.block:
            return
        cx, cy, _span = self.block
        away = max(abs(self.x - cx), abs(self.y - cy))
        _grid, ask, show = FOLLOW[self._big()][:3]
        if self.next is not None:
            if away >= show:
                self.commit_block(self.next)
        elif away >= ask:
            tx, ty = follow_target(self.x, self.y, vx, vy, self._big())
            if (tx, ty) != (cx, cy):
                self.req += 1
                self.asked = self.req
                self.send({"type": "prepare_terrain", "requestId": self.req, "anchorId": self.aid, "cx": tx, "cy": ty})

    def _big(self):
        return bool(self.block) and self.block[2] >= 2048

    def pose(self, vx, vy):
        lat, lon, _ = self.anchor.enu_to_geodetic(self.x, self.y, 0.0)
        v = math.hypot(vx, vy)
        fx, fy = (vx / v, vy / v) if v > 0.1 else (0.0, 1.0)
        now = time.monotonic()
        self.held = {k: e for k, e in self.held.items() if e > now}
        self.send({"type": "pose", "anchorId": self.aid, "x": self.x, "y": self.y, "z": self.z + 1.0, "vx": vx,
                   "vy": vy, "lat": float(lat), "lon": float(lon), "speed": v, "follow": True,
                   "held": sorted(self.held), "sessions": [], "slotsGone": self.gone or None,
                   "cam": {"x": self.x - 6 * fx, "y": self.y - 6 * fy, "z": self.z + 3.0, "fx": 0.995 * fx,
                           "fy": 0.995 * fy, "fz": -0.1, "fovDeg": 65, "h": 1080}})
        self.gone = []

    def run(self):
        """Pose until the world has settled, then drive when asked to. True when all of it finished in time."""
        loaded, quiet_s = session_tool().loaded, session_tool().QUIET_S
        a, end, last = self.a, time.monotonic() + self.a.timeout, 0.0
        drive0, vx, vy = None, 0.0, 0.0
        while time.monotonic() < end:
            now = time.monotonic()
            quiet = now - self.rec.last_file >= quiet_s
            if drive0 is None:
                ready = self.far_done is not None and quiet and loaded(self.progress)
                if a.stop_after and self.now() >= a.stop_after:
                    ready = True
                if ready and not a.drive_s:
                    return self.far_done is not None and loaded(self.progress)
                if ready or (a.drive_s and a.drive_at is not None and self.now() >= a.drive_at):
                    drive0 = now
                    h = math.radians(a.heading)
                    vx, vy = a.speed * math.sin(h), a.speed * math.cos(h)
            elif now - drive0 >= a.drive_s:
                if vx or vy:
                    vx = vy = 0.0
                    end = min(end, now + 120)
                if quiet and loaded(self.progress):
                    return True
            if now - last >= POSE_S:
                dt = min(now - last, 1.0) if last else 0.0
                last = now
                self.x, self.y = self.x + vx * dt, self.y + vy * dt
                self.pose(vx, vy)
                self.follow(vx, vy)
            try:
                self.on(self.recv(0.05))
            except TimeoutError:
                pass
        return False


def chosen(a):
    """{setting: value} of the command line: --quick, --revamped-roads, then --setting."""
    out = {"viewDistanceMode": "fixed", "viewDistanceKm": QUICK_VIEW_KM} if a.quick else {}
    if a.revamped_roads:
        out["expRoadRevamp"] = True
    for kv in a.setting:
        k, sep, v = kv.partition("=")
        if not sep:
            raise SystemExit(f"--setting: NAME=VALUE, not {kv!r}")
        out[k] = v
    return out


def capture(a):
    """Run one capture (a: the CLI's arguments) and return its meta."""
    a.out, a.cache = os.path.abspath(os.path.expanduser(a.out)), os.path.abspath(os.path.expanduser(a.cache))
    a.server_dir = os.path.abspath(a.server_dir)
    check_extra(a.extra)
    settings = Settings(a.server_dir, chosen(a))
    check_folders(a.cache, a.out, a.force)
    for d in (a.out, a.cache, os.path.join(a.out, "jobtrace")):
        os.makedirs(d, exist_ok=True)
    env = dict(os.environ, PYTHONUNBUFFERED="1", BNGE_JOBTRACE=os.path.join(a.out, "jobtrace"))
    if a.rebuild:
        env["BNE_REVISIT"] = "off"
    given = {}
    for kv in a.env:
        k, sep, v = kv.partition("=")
        if not sep:
            raise SystemExit(f"--env: NAME=VALUE, not {kv!r}")
        given[k] = env[k] = v
    user = tempfile.mkdtemp(prefix="worldlab-user-")
    try:
        settings.write(user)
        env, ids = server_env(a.server_dir, user, env)
    except BaseException:
        shutil.rmtree(user, ignore_errors=True)
        raise
    meta = {"format": FORMAT, "lat": a.lat, "lon": a.lon, "settings": settings.given, "quick": a.quick,
            "graphics": {k: v for k, v in settings.after_hello()[-1].items() if k != "type"}, "experimental": ids,
            "switches": switches_of(env), "env": given, "rebuild": a.rebuild,
            "extra": a.extra, "drive": {"heading": a.heading, "speed": a.speed, "seconds": a.drive_s},
            "server": git_state(a.server_dir), "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "cpus": os.cpu_count(), "offline": a.offline, "settled": False}
    write_meta(a.out, meta)
    for p in (os.path.join(a.server_dir, "tests"), a.server_dir):
        if p not in sys.path:
            sys.path.insert(0, p)
    from netclient import Client, stop_server
    tool = session_tool()
    cmd = [sys.executable, os.path.join(a.server_dir, "earthd.py"), "--port", "0", "--user-dir", user, "--cache-dir",
           a.cache, "--update-check", "off", "--telemetry", "off", "--companion-feed", "off",
           *tool.RECOMMENDED, *(["--offline"] if a.offline else []), *a.extra]
    log = open(os.path.join(a.out, "server.log"), "w", encoding="utf-8")
    t_start = time.monotonic()
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=log, text=True, env=env, errors="replace")
    rec = client = usage = None
    try:
        port = _port(proc, log)
        meta["server_start_s"] = round(time.monotonic() - t_start, 2)
        rec = Recorder(a.out, user)
        usage = Usage(proc.pid, os.path.join(a.out, "usage.jsonl"), lambda: time.monotonic() - rec.t0)
        usage.start()
        client = Client(port)
        player = Player(client, rec, a, settings)
        try:
            player.begin(tool.mod_hello(a.server_dir))
            meta["settled"] = player.run()
        except (TimeoutError, RuntimeError, ConnectionError) as exc:      # (what came is kept: it shows the failure)
            meta["error"] = f"{type(exc).__name__}: {exc}"
        meta.update(seconds=round(player.now(), 1), graded_s=_r(player.graded), far_done_s=_r(player.far_done),
                    messages=rec.n, missing_files=rec.missing, progress=player.progress)
    except RuntimeError as exc:         # (the server never listened: server.log says why)
        meta["error"] = str(exc)
    finally:
        if usage:
            usage.stop.set()
            usage.join(5)
        if client:
            client.close()
        stop_server(proc)
        if rec:
            rec.close()
        log.close()
        shutil.rmtree(user, ignore_errors=True)
        write_meta(a.out, meta)
    return meta


def _r(v):
    return None if v is None else round(v, 2)


def write_meta(out, meta):
    with open(os.path.join(out, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=1)


def _port(proc, log):
    """The port the server says it listens on; its further output goes to the log."""
    ready = queue.Queue()

    def drain():
        for line in proc.stdout:
            log.write(line)
            if "listening on 127.0.0.1:" in line:
                ready.put(int(line.split("127.0.0.1:")[1].split()[0]))
        ready.put(None)
    threading.Thread(target=drain, daemon=True).start()
    try:
        port = ready.get(timeout=180)
    except queue.Empty:
        port = None
    if port is None:
        raise RuntimeError("the server did not start: see server.log in the capture")
    return port
