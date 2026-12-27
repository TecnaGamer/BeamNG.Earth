"""Record what the real world server sends the game for one place, with no game running.

Starts server/earthd.py with the launcher's recommended options, plays the mod's side of the protocol (the hello of the
mod beside the server, a teleport, commits, poses with a chase camera, optionally a straight drive with terrain follow
and origin rebases) and keeps everything in one folder, a "capture":

  meta.json        the place, the options, the server's code (git), how the run ended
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
QUIET_S = 6.0           # s without a message naming a file before a settled session ends
REBASE_M = 8000.0       # a drive asks for a new origin this far out (the viewer's; core.lua's is a setting)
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
    """The server's CPU seconds and resident memory, its worker processes included, once a second (Linux only)."""

    def __init__(self, pid, path, clock):
        super().__init__(daemon=True)
        self.pid, self.path, self.clock, self.stop = pid, path, clock, threading.Event()

    def sample(self):
        tick, page = os.sysconf("SC_CLK_TCK"), os.sysconf("SC_PAGE_SIZE")
        cpu, rss, n, todo = 0.0, 0, 0, [self.pid]
        while todo:
            p = todo.pop()
            try:
                with open(f"/proc/{p}/stat") as f:
                    s = f.read().rsplit(")", 1)[1].split()
                with open(f"/proc/{p}/task/{p}/children") as f:
                    todo += [int(k) for k in f.read().split()]
            except (OSError, IndexError, ValueError):
                continue
            cpu, rss, n = cpu + (int(s[11]) + int(s[12])) / tick, rss + int(s[21]) * page, n + 1
        return {"t": round(self.clock(), 2), "cpu_s": round(cpu, 2), "rss_mb": round(rss / 2 ** 20, 1), "procs": n}

    def run(self):
        if not os.path.isdir(f"/proc/{self.pid}/task"):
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


class Player:
    """The mod's side of one session."""

    def __init__(self, client, rec, a):
        self.c, self.rec, self.a = client, rec, a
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
        self.wait(("hello",), 60, "the server's hello")
        # what core.lua sends after every hello
        self.send({"type": "gas_stations", "on": True})
        self.send({"type": "highway_signs", "on": True})
        self.send({"type": "graphics", "lodScale": 1.3, "treeScale": 1.3, "buildingScale": 1.3, "photoPx": 2048,
                   "viewM": self.a.view_m})
        self.rec.start()
        import geodesy
        self.req += 1
        self.send({"type": "prepare_anchor", "requestId": self.req, "lat": self.a.lat, "lon": self.a.lon,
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
        self.block = (t["cx"], t["cy"], float(t.get("size") or 1024) * float(t.get("squareSize") or 2))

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
            self.asked = None
            self.commit_block(m)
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

    def follow(self):
        """Terrain follow and origin rebases, as the viewer's (world.js followTerrain / update)."""
        if self.rebasing is None and max(abs(self.x), abs(self.y)) > REBASE_M:
            lat, lon, _ = self.anchor.enu_to_geodetic(self.x, self.y, 0.0)
            self.req += 1
            self.rebasing, self.asked = self.req, None
            self.send({"type": "prepare_anchor", "requestId": self.req, "lat": float(lat), "lon": float(lon),
                       "purpose": "rebase", "px": 0.0, "py": 0.0})
            return
        if self.rebasing or self.asked or not self.block:
            return
        cx, cy, span = self.block
        if max(abs(self.x - cx), abs(self.y - cy)) >= span / 4:
            step = span / 8
            self.req += 1
            self.asked = self.req
            self.send({"type": "prepare_terrain", "requestId": self.req, "anchorId": self.aid,
                       "cx": round(self.x / step) * step, "cy": round(self.y / step) * step})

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
        loaded = session_tool().loaded
        a, end, last = self.a, time.monotonic() + self.a.timeout, 0.0
        drive0, vx, vy = None, 0.0, 0.0
        while time.monotonic() < end:
            now = time.monotonic()
            quiet = now - self.rec.last_file >= QUIET_S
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
                self.follow()
            try:
                self.on(self.recv(0.05))
            except TimeoutError:
                pass
        return False


def capture(a):
    """Run one capture (a: the CLI's arguments) and return its meta."""
    a.out, a.cache = os.path.abspath(os.path.expanduser(a.out)), os.path.abspath(os.path.expanduser(a.cache))
    a.server_dir = os.path.abspath(a.server_dir)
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
    meta = {"format": FORMAT, "lat": a.lat, "lon": a.lon, "view_m": a.view_m, "env": given, "rebuild": a.rebuild,
            "extra": a.extra, "drive": {"heading": a.heading, "speed": a.speed, "seconds": a.drive_s},
            "server": git_state(a.server_dir), "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "cpus": os.cpu_count(), "offline": a.offline, "settled": False}
    write_meta(a.out, meta)
    for p in (os.path.join(a.server_dir, "tests"), a.server_dir):
        if p not in sys.path:
            sys.path.insert(0, p)
    from netclient import Client, stop_server
    tool = session_tool()
    user = tempfile.mkdtemp(prefix="worldlab-user-")
    os.makedirs(os.path.join(user, "settings"))
    with open(os.path.join(user, "settings", "beamngEarth.json"), "w") as f:
        json.dump({"teleportPriority": True}, f)
    cmd = [sys.executable, os.path.join(a.server_dir, "earthd.py"), "--port", "0", "--user-dir", user, "--cache-dir",
           a.cache, "--update-check", "off", "--telemetry", "off", "--companion-feed", "off", "--lod-px", "2",
           *tool.RECOMMENDED, *tool.PINNED_ARGS, *(["--offline"] if a.offline else []), *a.extra]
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
        player = Player(client, rec, a)
        try:
            player.begin(tool.mod_hello(a.server_dir))
            meta["settled"] = player.run()
        except (TimeoutError, RuntimeError, ConnectionError) as exc:      # (what came is kept: it shows the failure)
            meta["error"] = f"{type(exc).__name__}: {exc}"
        meta.update(seconds=round(player.now(), 1), graded_s=_r(player.graded), far_done_s=_r(player.far_done),
                    messages=rec.n, missing_files=rec.missing, progress=player.progress)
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
