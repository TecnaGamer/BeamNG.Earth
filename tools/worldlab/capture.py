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
  usage.jsonl      the server's CPU seconds, memory and write counters, all its processes, once a second (Linux)
  jobtrace/        the server's job trace (BNGE_JOBTRACE; tools/jobtrace_report.py reads it too)
  server.log
"""
import contextlib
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
FORMAT = 2              # of a capture; 1 had no settings, switches or map release in meta.json (scene.py reads this)
POSE_S = 0.25
QUICK_VIEW_KM = 8       # --quick: the far field's radius
# --steady: nothing that goes by the day or the weather (expWinter's off takes the leaf cycle, the local snow and the
# local road state with it: experimental.py FEATURES)
STEADY = {"seasonDate": "10-15", "expWinter": False, "expWetRoads": False}
SMALL_RAM_GB = "4"      # --small: the Max RAM setting at most (budget.py: fewer workers, smaller caches, a coarser far field)
SERVER_READS = {"teleportPriority"}     # settings the server reads from the file that RESTART_KEYS leaves out (cpupin.player_settings)
SECRET = r"KEY|TOKEN|SECRET|(?<!UNDER)PASS(?!AGE)|AUTH|CRED|COOKIE|PROXY|PAT(?:$|[_-])|(?<=.)(?<!^OLD)PWD$|PW$|JWT|SAS$|CONN(?:ECTION)?_?STR|DSN|HOOK"       # in a name: its value is not kept
OWN_OPTIONS = ("--cache-dir", "--user-dir", "--port")   # earthd options --extra may not give (argparse takes a prefix too)
# follow.lua's numbers for a block of 2048 m and up, and for a smaller one: the block centres' grid, how far from the
# centre the next block is asked for and shown, how far it may be from the car, the look-ahead (s, and m at least)
# rebase.lua's: how much earlier than rebaseDistance the next origin is asked for, the wait after an anchor_error (s),
# the lead of a request past the distance (s, over the last answer's time), how far a prepared block may be from the car
# (by block size, as FOLLOW), and how far inside a small block's edges a car past that must be to take it all the same
REBASE_ASK_M, RETRY_S, REBASE_LEAD_S, STALE_M, KEEP_EDGE_M = 300.0, 5.0, 1.0, {True: 450, False: 192}, 150.0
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


def _lua_assigned(text, name):
    """The number of `M.name = 1`, or of its place in `M.a, M.name = 1, 2`."""
    for names, values in re.findall(r"^(M\.\w+(?:\s*,\s*M\.\w+)*)\s*=\s*([^\n]*)", text, re.M):
        names = [n.strip()[2:] for n in names.split(",")]
        if name in names:
            return re.match(r"\s*(-?[\d.]+)", values.split(",")[names.index(name)]).group(1)
    raise SystemExit(f"capture: M.{name} not found in the mod's Lua: update capture.py")


class _Seen(dict):
    """Settings that note which of them are read."""

    def __init__(self, values):
        super().__init__(values)
        self.names = set()

    def __getitem__(self, k):
        self.names.add(k)
        return super().__getitem__(k)


class Settings:
    """The mod's settings as a new player has them (settings.lua SCHEMA beside server_dir), with given = {name: value}
    changed. What would do nothing here is refused: a name or a value the mod would not take, and a setting that only
    the game reads. quality sets its preset's knobs (settings.lua setQuality), before the others given."""

    def __init__(self, server_dir, given=None):
        text = _lua(server_dir, "settings.lua")
        self.version = int(re.search(r"^M\.VERSION\s*=\s*(\d+)", text, re.M).group(1))
        self.kinds, self.values, self.choices, self.limits = {}, {}, {}, {}
        schema = text[text.index("M.SCHEMA = {"):]
        entries = list(re.finditer(r"^  (\w+)\s*=\s*\{\s*kind\s*=\s*'(\w+)',\s*default\s*=\s*('[^']*'|[\w.\-]+)", schema, re.M))
        for e, after in zip(entries, [e.start() for e in entries[1:]] + [len(schema)]):
            name, kind, value = e.groups()
            rest = schema[e.end():after].split("label")[0]
            self.kinds[name], self.values[name] = kind, self._value(server_dir, value)
            m = re.search(r"values\s*=\s*\{([^}]*)\}", rest)
            self.choices[name] = re.findall(r"'([^']*)'", m.group(1)) if m else None
            self.limits[name] = [self._value(server_dir, m.group(1)) if (m := re.search(rf"\b{w}\s*=\s*([\w.\-]+)", rest)) else None
                                 for w in ("min", "max")]
        self.tables = {t: _lua_numbers(text, t) for t in ("TERRAIN_DETAIL", "BUILDING_DISTANCE")}
        self.tables["trees"] = _lua_numbers(_lua(server_dir, "trees.lua"), "DISTANCES")
        # what a capture reads: what the server reads at its start, what the mod tells it, the car's origin moves
        read = set(re.findall(r"'(\w+)'", re.search(r"^M\.RESTART_KEYS\s*=\s*\{([^}]*)\}", text, re.M).group(1)))
        seen = _Seen(self.values)
        self._messages(seen)
        seen["viewDistanceKm"]          # (read in the fixed mode only)
        self.read = read | seen.names | {"rebaseDistance"} | SERVER_READS
        m = re.search(r"^M\.NEEDS\s*=\s*\{([^}]*)\}", text, re.M)
        needs = dict(re.findall(r"(\w+)\s*=\s*'(\w+)'", m.group(1))) if m else {}
        self.given, self.saved, given = {}, {}, dict(given or {})
        if "quality" in given:
            self.given["quality"] = q = given.pop("quality")
            presets = dict(re.findall(r"^  (\w+) = \{(.*?)\},?$", re.search(r"^M\.PRESETS = \{\n(.*?)^\}", text, re.M | re.S).group(1),
                                      re.M | re.S))
            if q not in presets:
                raise SystemExit(f"--setting quality: one of {', '.join(presets)}")
            self.saved = {"quality": q, **{k: _lua_value(v) for k, v in re.findall(r"(\w+)\s*=\s*('[^']*'|[\w.\-]+)", presets[q])}}
            self.values.update(self.saved)
        for k, v in given.items():
            v = self._valid(k, v)
            self.values[k] = self.given[k] = self.saved[k] = v
        if "viewDistanceKm" in given and self.values["viewDistanceMode"] != "fixed":    # (read in the fixed mode only)
            if "viewDistanceMode" in given:
                raise SystemExit("--setting viewDistanceKm: it does nothing while viewDistanceMode is horizon")
            print("--setting viewDistanceKm: viewDistanceMode set to fixed, or it would do nothing", file=sys.stderr)
            self.values["viewDistanceMode"] = self.given["viewDistanceMode"] = self.saved["viewDistanceMode"] = "fixed"
        for k, need in needs.items():
            if self.given.get(k) is True and self.values.get(need) is False:
                raise SystemExit(f"--setting {k}: it does nothing while {need} is off")

    @staticmethod
    def _value(server_dir, s):
        return _lua_value(_lua_assigned(_lua(server_dir, "rebase.lua"), s[7:]) if s.startswith("rebase.") else s)

    def _valid(self, k, v):
        """The value as the mod would keep it (settings.lua validate): a number is moved into its range."""
        if k not in self.kinds:
            raise SystemExit(f"--setting {k}: the mod has no such setting (settings.lua SCHEMA)")
        if k not in self.read:
            raise SystemExit(f"--setting {k}: only the game reads it: it would change nothing in a capture")
        kind, choices, (low, high) = self.kinds[k], self.choices[k], self.limits[k]
        if kind in ("bool", "number"):
            try:
                v = json.loads(str(v).lower())
            except ValueError:
                v = None
        if k == "seasonDate":
            ok = v == "real" or bool(re.fullmatch(r"(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])", str(v)))
        elif kind == "bool":
            ok = isinstance(v, bool)
        elif kind == "number":
            ok = isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
        else:
            ok = not choices or v in choices
        if not ok:
            raise SystemExit(f"--setting {k}: " + ("real or MM-DD" if k == "seasonDate" else
                                                   f"one of {', '.join(choices)}" if choices else f"a {kind}"))
        if kind == "number":
            kept = max(low if low is not None else v, min(high if high is not None else v, v))
            if kept != v:
                print(f"--setting {k}: {v} is out of the mod's range, taken as {kept}", file=sys.stderr)
            v = kept
        return v

    def after_hello(self):
        """What core.lua sends once the server has answered its hello, in its order."""
        return self._messages(self.values)

    def _messages(self, v):
        return [{"type": "gas_stations", "on": True}, {"type": "highway_signs", "on": v["highwaySigns"]},
                {"type": "direction_signs", "on": v["directionSigns"]}, {"type": "road_signs", "on": v["roadSigns"]},
                {"type": "german_junctions", "on": v["germanJunctionSigns"]}, {"type": "town_signs", "on": v["townSigns"]},
                {"type": "road_wear", "value": v["roadDetail"]},
                {"type": "graphics", "lodScale": self.tables["TERRAIN_DETAIL"][v["terrainDetail"]],
                 "treeScale": self.tables["trees"][v["treeDistance"]],
                 "buildingScale": self.tables["BUILDING_DISTANCE"][v["buildingDistance"]], "photoPx": int(v["groundPhoto"]),
                 "viewM": v["viewDistanceKm"] * 1000 if v["viewDistanceMode"] == "fixed" else 0, "lodPx": v["lodPx"],
                 "rimSkirt": v["rimSkirt"] is True}]

    def write(self, user):
        """The game's settings file in the user folder `user`: what the mod would have saved."""
        os.makedirs(os.path.join(user, "settings"), exist_ok=True)
        with open(os.path.join(user, "settings", "beamngEarth.json"), "w", encoding="utf-8") as f:
            json.dump({"version": self.version, **self.saved}, f)


START_ENV = """
import json, os, sys
sys.path.insert(0, sys.argv[1])
import start
pick = start.overture_pick(sys.argv[3:]) if hasattr(start, "overture_pick") else None
release = pick.release() if pick is not None else None
env, ids = start.server_env(sys.argv[2], dict(os.environ), *([(), release] if release else []))
print("\\n" + json.dumps([env, ids, release, pick.why if release else None]))
"""


def server_env(server_dir, user, env, options=()):
    """(the environment start.py gives the server for the settings file in `user`, the experimental switches it turned
    on, the map data's release it picked for a server with these options (their --cache-dir is asked and kept in), why
    that one): that checkout's own code, in a process of its own. Every BNE_ switch is read at import, so it must be there
    before the server starts; a variable already in env is kept."""
    p = subprocess.run([sys.executable, "-c", START_ENV, os.path.dirname(server_dir), user, *options], env=env, capture_output=True,
                       text=True, encoding="utf-8", timeout=120)
    if p.returncode:
        raise SystemExit(f"start.py's settings could not be applied:\n{p.stderr[-2000:]}")
    out, ids, release, why = json.loads(p.stdout.splitlines()[-1])
    for k in ("BNGEARTH_RESTARTABLE", "BNGEARTH_START_SETTINGS", "BNGEARTH_RESTART_TIMES"):
        out.pop(k, None)                # (nothing here would start it again)
    return out, ids, release, why


def _secret(name, value=""):
    """May the value of what is called `name` be a secret: by its name, or a login in an address (user:password@) or among
    settings (password=)?"""
    return bool(re.search(SECRET, name, re.I) or re.search(r"://[^/\s@]+@|(?:password|passwd|pwd|accesskey|accountkey)\s*=", str(value), re.I))


def without_secrets(env):
    """env with only the name of a variable that may hold a secret."""
    return {k: "(set)" if _secret(k, v) else v for k, v in env.items()}


def options_without_secrets(options):
    """The same for a command line's options: --name=value, --name value."""
    out, name = [], ""
    for t in options:
        opt, sep, v = t.partition("=")
        if t.startswith("--"):
            name = "" if sep else t
            out.append(f"{opt}=(set)" if sep and _secret(opt, v) else t)
        else:
            out.append("(set)" if _secret(name, t) else t)
            name = ""
    return out


def known(meta):
    """meta.json as it is shown: an older capture may have kept a secret that is masked now."""
    for k, mask in (("env", without_secrets), ("switches", without_secrets), ("extra", options_without_secrets)):
        if meta.get(k):
            meta[k] = mask(meta[k])
    return meta


def switches_of(env):
    """The server's BNE_ and BNGE_ variables, for meta.json (the map release and the job trace's folder apart)."""
    return without_secrets({k: v for k, v in sorted(env.items()) if k.startswith(("BNE_", "BNGE_"))
                            and k not in ("BNGE_JOBTRACE", "BNGE_OVERTURE_RELEASE")})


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
    _grid, _ask, _show, _reach, ahead, least = FOLLOW[big]
    v = math.hypot(vx, vy)
    lead = max(v * ahead, least) if v > 2 else v * ahead
    k = lead / v if v else 0.0
    return centre_near(x + vx * k, y + vy * k, x, y, big)


def centre_ahead(x, y, vx, vy, cx, cy, big=False):
    """follow.lua centreAhead. After a commit the new centre can still be in front of the car."""
    grid, _, _, _, ahead, least = FOLLOW[big]
    v2 = vx * vx + vy * vy
    return (least > 0 and v2 > 4 and v2 * ahead * ahead < least * least
            and (cx - x) * vx + (cy - y) * vy > 0 and max(abs(cx - x), abs(cy - y)) <= least + grid)


def centre_near(tx, ty, x, y, big=False):
    """The block centre nearest to (tx, ty) that a car at (x, y) is within reach of (follow.lua centreNear)."""
    grid, reach = FOLLOW[big][0], FOLLOW[big][3]

    def axis(t, p):
        c = math.floor(t / grid + 0.5) * grid
        if c > p + reach:
            c = math.floor((p + reach) / grid) * grid
        elif c < p - reach:
            c = math.ceil((p - reach) / grid) * grid
        return float(c)
    return axis(tx, x), axis(ty, y)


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
        return bool(files) and all(files.values())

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
        # /proc/PID/io already includes waited-for children. Only sum live
        # entries, otherwise the same worker's writes count again at exit.
        # These counters cover all server activity, including logs and IPC.
        writes = [self.io(p) for p in seen]
        if writes and all(w is not None for w in writes):
            for key in ("syscw", "wchar", "write_bytes", "cancelled_write_bytes"):
                out[key] = sum(w[key] for w in writes)
        if self.samples % self.PSS_EVERY == 0:
            out["pss_mb"] = round(sum(self.pss(p) for p in seen) / 1024, 1)
        self.samples += 1
        return out

    @staticmethod
    def io(pid):
        try:
            with open(f"/proc/{pid}/io") as f:
                stats = dict(line.split(":") for line in f)
            return {k: int(stats[k]) for k in ("syscw", "wchar", "write_bytes", "cancelled_write_bytes")}
        except (OSError, ValueError, KeyError):
            return None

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


def git_state(root, paths=("server", "native")):
    """The commit of the checkout `root` is in, and whether these of its folders have changes that are not in it."""
    def git(*a):
        try:
            return subprocess.run(["git", "-C", root, *a], capture_output=True, text=True, timeout=20).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            return ""
    return {"commit": git("rev-parse", "HEAD"), "dirty": bool(git("status", "--porcelain", "--", *(f":/{p}" for p in paths)))}


def check_folders(cache, out, force=False, clear=True):
    """The player's cache is never used (a dev run's eviction would delete the user's files), and only a folder that
    is empty or an earlier capture is written over (force: that is removed here; clear=False: only looked at)."""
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
        for name in ("meta.json", "messages.jsonl", "usage.jsonl", "server.log") if clear else ():
            if os.path.isfile(os.path.join(out, name)):
                os.remove(os.path.join(out, name))
        for name in ("blobs", "jobtrace") if clear else ():
            shutil.rmtree(os.path.join(out, name), ignore_errors=True)


def check_extra(extra):
    """The options --extra may not give the server: its cache (the player's could be named past check_folders), its
    user folder and its port are this tool's."""
    for t in extra:
        name = t.split("=", 1)[0]
        if len(name) > 2 and any(o.startswith(name) for o in OWN_OPTIONS):
            raise SystemExit(f"--extra {t}: {', '.join(OWN_OPTIONS)} are worldlab's own (--cache names the cache)")


SETTLE_AFTER_DRIVE = 120.0


class Player:
    """The mod's side of one session."""

    def __init__(self, client, rec, a, settings):
        self.c, self.rec, self.a, self.settings = client, rec, a, settings
        self.next = None                            # the block that is ready and not yet shown
        self.aid, self.anchor, self.req = None, None, 0
        self.x = self.y = self.z = 0.0
        self.block, self.asked = None, None         # the committed block (cx, cy, span); the terrain request out
        self.rebasing, self.slots, self.gone = None, {}, []
        self.skin_receipts = {}
        self.ready, self.rebase_sent, self.retry_at, self.latency = None, 0.0, 0.0, 1.0     # (rebase.lua LATENCY_S)
        self.held = {}                              # previous anchors kept until their tiles go: aid -> expiry
        self.progress, self.graded, self.far_done = None, None, None

    def send(self, m):
        self.rec.add(m, "out")
        self.c.send(m)

    def recv(self, timeout):
        m = self.c.recv(timeout)
        recorded = self.rec.add(m)
        # Stand in for successful installation only after recording every file.
        if m.get("type") == "roads_skin" and m.get("skinReceipt") and recorded and m.get("swap") is None:
            self.skin_receipts[(m["anchorId"], m["key"])] = m["skinReceipt"]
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
        if typ in ("anchor_ready", "anchor_error") and self.rebasing and m.get("requestId") == self.rebasing:
            if typ == "anchor_ready":       # (shown at the distance: _origin)
                self.ready, self.latency = m, time.monotonic() - self.rebase_sent
            else:
                self.rebasing, self.retry_at = None, time.monotonic() + RETRY_S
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

    def in_frame(self, lat, lon):
        """The car's place in the frame of an origin at (lat, lon)."""
        import geodesy
        la, lo, _ = self.anchor.enu_to_geodetic(self.x, self.y, 0.0)
        e, n, _ = geodesy.EnuFrame(lat, lon).geodetic_to_enu(float(la), float(lo), 0.0)
        return float(e), float(n)

    def _origin(self, vx, vy):
        """The origin's moves (rebase.lua decide, core.lua rebaseHint): the next one asked for REBASE_ASK_M before the
        distance, shown at it, and asked for again when its block is no longer round the car. True: it moved."""
        dist, at, now = math.hypot(self.x, self.y), self.settings.values["rebaseDistance"], time.monotonic()
        if self.rebasing is None:
            if dist < at - REBASE_ASK_M or now < self.retry_at:
                return False
            lat, lon, _ = self.anchor.enu_to_geodetic(self.x, self.y, 0.0)
            la, lo = snap_anchor(float(lat), float(lon))
            x, y = self.in_frame(la, lo)
            left, v, big = max(0.0, at - dist), math.hypot(vx, vy), self._big()
            if not left and not big:
                wait = self.latency + REBASE_LEAD_S
                cx, cy = centre_near(x + vx * wait, y + vy * wait, x + vx * self.latency, y + vy * self.latency)
            else:
                k = left / v if v > 1 else 0.0
                cx, cy = follow_target(x + vx * k, y + vy * k, vx, vy, big)
            self.req += 1
            self.rebasing, self.rebase_sent, self.ready = self.req, now, None
            self.send({"type": "prepare_anchor", "requestId": self.req, "lat": la, "lon": lo, "cx": cx, "cy": cy,
                       "purpose": "rebase"})
            return False
        if self.ready is None or dist < at:
            return False
        m, self.ready, self.rebasing = self.ready, None, None
        x, y = self.in_frame(m["lat"], m["lon"])
        t = m.get("terrain") or {}
        away = max(abs(x - t.get("cx", 0.0)), abs(y - t.get("cy", 0.0)))
        half = float(t.get("size") or 1024) * float(t.get("squareSize") or 2) / 2
        if away > STALE_M[self._big()] and (self._big() or half - away < KEEP_EDGE_M):
            return False                    # (asked for again at the next pose)
        self.held[self.aid] = time.monotonic() + 30.0
        self.asked = None
        self.commit(m)
        self.x, self.y = x, y
        return True

    def follow(self, vx=0.0, vy=0.0):
        """The origin's moves and the terrain follow, by the mod's distances (follow.lua)."""
        if self._origin(vx, vy):
            return
        if self.asked or not self.block:
            return
        cx, cy, _span = self.block
        away = max(abs(self.x - cx), abs(self.y - cy))
        _grid, ask, show = FOLLOW[self._big()][:3]
        if self.next is not None:
            if away > show:
                self.commit_block(self.next)
        elif away > ask and not centre_ahead(self.x, self.y, vx, vy, cx, cy, self._big()):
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
        receipts = [t for (aid, _), t in self.skin_receipts.items() if aid == self.aid]
        self.skin_receipts.clear()
        self.send({"type": "pose", **({"skinReceipts": receipts} if receipts else {}), "anchorId": self.aid,
                   "x": self.x, "y": self.y, "z": self.z + 1.0, "vx": vx,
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
        stopped = False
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
                    self.drive_started_s = self.now()
                    drive0 = now
                    h = math.radians(a.heading)
                    vx, vy = a.speed * math.sin(h), a.speed * math.cos(h)
            elif now - drive0 >= a.drive_s:
                if not stopped:
                    stopped = True
                    vx = vy = 0.0
                    end = min(end, now + getattr(a, "settle_after_drive", SETTLE_AFTER_DRIVE))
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


def small_ram(server_dir, env):
    """--small's Max RAM setting: SMALL_RAM_GB, or None where the server's own choice is lower: that checkout's, in the
    environment it will get (BNGE_TOTAL_GB is another machine's RAM), in a process of its own."""
    p = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import budget; print(budget.limit_mb(setting=0))",
                        server_dir], env=env, capture_output=True, text=True, encoding="utf-8", timeout=60)
    if p.returncode:
        raise SystemExit(f"--small: the server's own memory limit could not be read:\n{p.stderr[-2000:]}")
    auto = float(p.stdout.split()[-1])
    return SMALL_RAM_GB if not auto or auto > float(SMALL_RAM_GB) * 1024 else None


def env_given(a):
    """{name: value} of --env."""
    out = {}
    for kv in a.env:
        k, sep, v = kv.partition("=")
        if not sep:
            raise SystemExit(f"--env: NAME=VALUE, not {kv!r}")
        out[k] = v
    return out


def chosen(a):
    """{setting: value} of the command line: --quick, --small, --steady, --revamped-roads, then --setting."""
    out = {"viewDistanceMode": "fixed", "viewDistanceKm": QUICK_VIEW_KM} if a.quick or a.small else {}
    if a.small and (ram := small_ram(a.server_dir, {**os.environ, **env_given(a)})):
        out["maxRamGb"] = ram
    elif a.small:
        print(f"--small: Max RAM left at auto, which is under {SMALL_RAM_GB} GB on this machine", file=sys.stderr)
    if a.steady:
        out.update(STEADY)
    if a.revamped_roads:
        out["expRoadRevamp"] = True
    for kv in a.setting:
        k, sep, v = kv.partition("=")
        if not sep:
            raise SystemExit(f"--setting: NAME=VALUE, not {kv!r}")
        out[k] = v
    if out.get("viewDistanceMode") == "horizon" and not any(kv.startswith("viewDistanceKm=") for kv in a.setting):
        out.pop("viewDistanceKm", None)         # (--quick's, and the horizon asked for all the same)
    return out


@contextlib.contextmanager
def capture_user(cache, repeat):
    """Keep the profile path in the block keys stable across restarts, never the files."""
    if repeat:
        identity = os.fsencode(os.path.normcase(os.path.realpath(cache)))
        tag = hashlib.sha256(identity).hexdigest()[:24]
        user = os.path.join(tempfile.gettempdir(), "worldlab-user-" + tag)
        try:
            os.mkdir(user, 0o700)
        except FileExistsError:
            raise SystemExit("--repeat-profile: temporary folder already exists (another capture or interrupted "
                             f"run). Refusing to reuse it: {user}") from None
    else:
        user = tempfile.mkdtemp(prefix="worldlab-user-")
    try:
        yield user
    finally:
        shutil.rmtree(user, ignore_errors=True)


def capture(a):
    """Run one capture (a: the CLI's arguments) and return its meta."""
    a.out, a.cache = os.path.abspath(os.path.expanduser(a.out)), os.path.abspath(os.path.expanduser(a.cache))
    a.server_dir = os.path.abspath(a.server_dir)
    check_extra(a.extra)
    settings = Settings(a.server_dir, chosen(a))
    check_folders(a.cache, a.out, a.force)
    for d in (a.out, a.cache, os.path.join(a.out, "jobtrace")):
        os.makedirs(d, exist_ok=True)
    # (BNE_START_PRELOAD: an empty user folder, the mod's default start would load beside the place captured)
    env = dict(os.environ, PYTHONUNBUFFERED="1", BNE_START_PRELOAD="off",
               BNGE_JOBTRACE=os.path.join(os.path.realpath(a.out), "jobtrace"))     # (it takes no symbolic link)
    if a.rebuild:
        env["BNE_REVISIT"] = "off"
    env.update(getattr(a, "own_env", None) or {})           # (pack.py's)
    given = env_given(a)
    env.update(given)
    with capture_user(a.cache, getattr(a, "repeat_profile", False)) as user:
        return _record(a, settings, env, given, user)


def _record(a, settings, env, given, user):
    settings.write(user)
    env, ids, release, why = server_env(a.server_dir, user, env, ["--cache-dir", a.cache]
                                        + (["--offline"] if a.offline else []) + a.extra)
    meta = {"format": FORMAT, "lat": a.lat, "lon": a.lon, "settings": settings.given, "quick": a.quick, "small": a.small,
            "graphics": {k: v for k, v in settings.after_hello()[-1].items() if k != "type"}, "experimental": ids,
            "switches": switches_of(env), "map_release": release, "map_release_why": why,
            "env": without_secrets(given), "rebuild": a.rebuild,
            "extra": options_without_secrets(a.extra), "drive": {"heading": a.heading, "speed": a.speed, "seconds": a.drive_s},
            "server": git_state(a.server_dir), "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "cpus": os.cpu_count(), "offline": a.offline, "settled": False}
    if a.drive_s:
        meta["settle_after_drive_s"] = getattr(a, "settle_after_drive", SETTLE_AFTER_DRIVE)
    if getattr(a, "repeat_profile", False):
        meta["repeat_profile"] = True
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
        if hasattr(player, "drive_started_s"):
            meta["drive"]["started_s"] = _r(player.drive_started_s)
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
