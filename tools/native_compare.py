#!/usr/bin/env python3
"""Compare the native (Python-free) world server with the Python server: same elevation, same requests, same answers.

Writes a synthetic elevation mirror with server/dem.py, starts both servers of this checkout offline, each with its own
copy, and asks both for the first terrain block, a neighbour block and ground heights at the PLACES below. Any
difference that is not in ACCEPTED, a missing answer or a time-out is reported. While no release has the native server,
the report is only a warning, also in the summary of the CI job, and the exit code stays 0; --strict makes it 1. A Python
server that ends before or during the comparison always fails: it is the one that players have.

Needs Rust and the server's Python packages. Runs in tools/quality_gate.py after tools/native_server_gate.py, whose
launcher build it uses.

    python3 tools/native_compare.py                      # builds the launcher if needed
    python3 tools/native_compare.py --launcher FILE      # another build of it
    python3 tools/native_compare.py --strict             # every report fails
"""
import argparse
import contextlib
import io
import json
import math
import os
from pathlib import Path
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback

import native_server_gate as gate

sys.path[:0] = [str(gate.ROOT / "server"), str(gate.ROOT / "server" / "tests")]
import netclient  # noqa: E402

WAIT_S = 120                    # the longest wait for a server to listen, and for one answer
LIMIT_S = 480                   # for all answers together (they take less than a minute)
EARTH = 40075017                # m, its circumference
RELEASE = "0.0.13"              # names the mirror's folder; nothing is downloaded
SIZE = 2048                     # samples along a block's edge
# (latitude, longitude, height of the hills, mean height), all in metres or degrees
PLACES = {
    "north": (46.5, 8.0, 300, 900),
    "south": (-33.91, 151.2, 60, 60),
    "below sea level": (64.13, -21.9, 40, -30),
    "date line": (12.0, 179.995, 120, 120),
    "equator": (0.0005, 6.61, 1.5, 0),
    "high relief": (27.988, 86.925, 3000, 3000),
}
ZOOMS = {10: 20000, 11: 3000, 12: 3000, 13: 3000, 15: 1700, 16: 1700}      # elevation zoom -> metres around a place
OPTIONS = ("--port 0 --offline --imagery off --surface off --airports off --near-visual terrain --cells 32 "
           f"--block {SIZE} --weather off --telemetry off --gravity off").split()
# What the native server does not have yet, off in the Python server too.
PYTHON_OPTIONS = ("--roads off --grading off --road-widths off --sidewalks off --traffic off --map-tiles off "
                  "--geo-tiles off --global-far off --trees off --season off --download-ahead off --route-prefetch off "
                  "--update-check off --companion-feed off").split()
HELLO = {"type": "hello", "protocol": 4, "format": 3, "streamLease": 1, "terrainFiles": 1, "geoTiles": 17,
         "roadGeo": 1, "turbineGeo": 1}

ANY, ABSENT = "any value", "absent"
ELEVATION = "Elevation: Mapterhorn (https://mapterhorn.com/attribution), AWS Terrain Tiles / Mapzen"
# The known differences: (reply, field): (Python's value, the native server's value). A new one: with its date and PR.
ACCEPTED = {
    # All of 2026-12, #2227. Random for each start:
    ("hello", "sessionId"): (ANY, ANY),
    ("hello", "leaseId"): (ANY, ANY),
    # depend on the computer; the native server does not read its time zone or memory yet
    ("hello", "privacyRegion"): (ANY, "neutral"),
    ("hello", "memoryTier"): (ANY, ABSENT),
    ("hello", "memoryNote"): (ANY, ABSENT),
    # parts the native server does not have yet: place details, map data, wet roads, the restart button, wind turbines
    ("hello", "apiCaps"): (ANY, []),
    ("hello", "overtureRelease"): (ANY, ""),
    ("hello", "wetPacks"): (ANY, ABSENT),
    ("hello", "startSettings"): (ANY, ABSENT),
    ("hello", "startFixed"): (ANY, ABSENT),
    ("hello", "turbineGeo"): (1, ABSENT),
    # the native server always names the source of the climate that it sends in anchor_ready (2026-12, #2302)
    ("hello", "attribution"): (ELEVATION, f"{ELEVATION} | Climate: Beck et al. (2023), Köppen-Geiger, CC BY 4.0 "
                                          "(coastal votes)"),
    # the native server never sends graded ground; the Python server has nothing left to grade with roads off
    ("anchor_ready", "provisional"): (False, True),
}


class Failed(Exception):
    """No comparison. title: what did not work; broken: the released server's own fault."""

    def __init__(self, what, title="The native server did not take part in the comparison", broken=False):
        super().__init__(what)
        self.title, self.broken = title, broken


def launcher():
    """The launcher that tools/native_server_gate.py tests last: same command and target folder, so no second build."""
    os.environ.setdefault("CARGO_TARGET_DIR", str(gate.TARGET))
    crate = "native/launcher"
    command = gate.cargo_test(crate, gate.CRATES[crate][-1]) + ["--no-run", "--message-format", "json"]
    print("+ " + " ".join(command), flush=True)
    built = subprocess.run(command, cwd=gate.ROOT, stdout=subprocess.PIPE, encoding="utf-8")
    if not built.returncode:
        for made in map(json.loads, built.stdout.splitlines()):
            if made.get("executable") and made["target"]["kind"] == ["bin"] and not made["profile"]["test"] \
                    and made["target"]["name"] == "earth-launcher":
                return made["executable"]
    raise Failed(f"the launcher was not built (cargo exit {built.returncode})", "The native launcher was not built")


def write_mirror(cache):
    """The synthetic elevation, packed and named by dem.py itself: hills, bumps and one steep step at every place."""
    import numpy as np
    import dem
    import netfetch
    store = dem.Dem(str(cache / "dem"), fetcher=netfetch.Fetcher(offline=True))
    count = 0
    for lat, lon, hills, mean in PLACES.values():
        px, py = (lon + 180) / 360, (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2
        for zoom, reach in ZOOMS.items():
            n = 1 << zoom
            tiles = reach / (EARTH * math.cos(math.radians(lat))) * n
            for x in range(math.floor(px * n - tiles), math.floor(px * n + tiles) + 1):
                for y in range(math.floor(py * n - tiles), math.floor(py * n + tiles) + 1):
                    # (one function of the world position: neighbour tiles and all zooms agree)
                    u = ((x + (np.arange(512) + .5) / 512) / n - px) * EARTH
                    v = ((y + (np.arange(512)[:, None] + .5) / 512) / n - py) * EARTH
                    h = mean + hills * (np.sin(u / 1900) * np.cos(v / 1700) + .1 * np.sin(u / 97 + v / 120)
                                        + .03 * np.sin(u / 11) * np.sin(v / 13))
                    h += np.where(np.abs(u + .4 * v - 200) < 14, min(35, hills), 0)
                    if store._mirror_put((zoom, x % n, y), (np.round(h * 256) / 256).astype(np.float32)) is None:
                        raise Failed("server/dem.py wrote no tile", "The elevation for both servers was not written")
                    count += 1
    return count


class Server:
    """One world server with its own cache, profile and home folder, for `with`: it is always stopped."""

    def __init__(self, name, command, mirror, folder):
        self.name, self.folder, self.log, self.client = name, folder / name, folder / f"{name}.log", None
        self.end = time.monotonic() + LIMIT_S
        shutil.copytree(mirror, self.folder / "cache")
        for sub in ("profile", "home", "temp"):
            (self.folder / sub).mkdir()
        self.command = [*command, *OPTIONS, "--user-dir", str(self.folder / "profile"),
                        "--cache-dir", str(self.folder / "cache")]

    def __enter__(self):
        home, temp = str(self.folder / "home"), str(self.folder / "temp")
        env = dict(os.environ, HOME=home, USERPROFILE=home, LOCALAPPDATA=home, APPDATA=home, XDG_CACHE_HOME=home,
                   XDG_CONFIG_HOME=home, XDG_DATA_HOME=home, TMPDIR=temp, TEMP=temp, TMP=temp,
                   PYTHONIOENCODING="utf-8")
        try:
            self.process = subprocess.Popen(self.command, cwd=self.folder, env=env, stdin=subprocess.DEVNULL,
                                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                            start_new_session=os.name != "nt")
        except OSError as e:
            self.fail(f"not started: {e}", ended=True)
        self.port = queue.Queue()
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()
        return self

    def __exit__(self, *_):
        if self.client:
            self.client.close()
        netclient.stop_server(self.process)
        if os.name != "nt":     # (a worker process that was still starting does not see that its server ended)
            with contextlib.suppress(OSError):
                os.killpg(self.process.pid, signal.SIGKILL)
        self.reader.join(10)

    def read(self):
        """The server's output into its log until it ends (a full pipe would block it); its port for connect()."""
        with open(self.log, "wb") as log:
            for line in self.process.stdout:
                log.write(line)
                log.flush()
                if b"listening on 127.0.0.1:" in line:
                    self.port.put(int(line.split(b"127.0.0.1:")[1].split()[0]))
        self.port.put(None)

    def fail(self, what, ended=False, closed=False):
        if closed:      # (its connection or output is gone: mostly a server that is ending)
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.process.wait(10)
        code = None if ended else self.process.poll()
        state = "no process" if ended else "still running" if code is None else f"exit code {code}"
        lines = self.log.read_text(encoding="utf-8", errors="replace").splitlines() if self.log.exists() else []
        what = f"{self.name} server: {what} ({state}); the end of its output:\n  " + "\n  ".join(lines[-15:])
        if self.name != "python":
            raise Failed(what)
        broken = ended or code is not None
        raise Failed(what, f"The Python server, the one players have, {'ended' if broken else 'gave no usable answer'}",
                     broken)

    def wait(self):
        """How long this server may still take for its next answer."""
        return min(WAIT_S, max(1.0, self.end - time.monotonic()))

    def connect(self):
        try:
            port = self.port.get(timeout=(wait := self.wait()))
        except queue.Empty:
            self.fail(f"not listening after {wait:.0f} s")
        if port is None:
            self.fail("ended before it listened", closed=True)
        try:
            self.client = netclient.Client(port)
        except OSError as e:
            self.fail(f"no connection: {e}", closed=True)

    def send(self, message):
        try:
            self.client.send(message)
        except OSError as e:
            self.fail(f"{message['type']} not sent: {e}", closed=True)

    def answer(self, kind, error=None):
        """The next reply of this kind. (other messages, such as progress, do not make the wait longer)"""
        end = time.monotonic() + (wait := self.wait())
        try:
            while (message := self.client.recv(end - time.monotonic()))["type"] not in (kind, error):
                pass
        except TimeoutError:
            self.fail(f"no {kind} within {wait:.0f} s")
        except OSError as e:
            self.fail(f"no {kind}: {e}", closed=True)
        if message["type"] == error:
            self.fail(f"refused: {json.dumps(message)}")
        return message

    def file(self, path):
        try:
            return (self.folder / "profile" / path.lstrip("/")).read_bytes()
        except OSError as e:
            self.fail(f"a file that it named cannot be read: {e}")


def differing(a, b):
    """'N of M differ, first ...' for two rows of values, None if they are the same."""
    if len(a) != len(b):
        return f"{len(a)} values from Python, {len(b)} from native"
    wrong = [i for i, pair in enumerate(zip(a, b)) if repr(pair[0]) != repr(pair[1])]
    if wrong:
        i = wrong[0]
        return f"{len(wrong)} of {len(a)} differ, first number {i}: Python {a[i]}, native {b[i]}"


def compare_reply(replies, sessions):
    """The fields in which two replies differ, without the ACCEPTED ones. (terrain's own fields as terrain.x)"""
    kind = replies[0]["type"]
    flat = []
    for reply, session in zip(replies, sessions):
        fields = {k: v for k, v in reply.items() if k != "terrain"}
        fields.update((f"terrain.{k}", v) for k, v in reply.get("terrain", {}).items())
        # (a session's file names hold its id)
        flat.append({k: v.replace(f"/{session}/", "/SESSION/") if isinstance(v, str) else v for k, v in fields.items()})
    for field in sorted({*flat[0], *flat[1]}):
        python, native = (fields.get(field, ABSENT) for fields in flat)
        if json.dumps(python) == json.dumps(native):        # (text: here true is not 1)
            continue
        accepted = ACCEPTED.get((kind, field), (None, None))
        if all(want == ANY or json.dumps(want) == json.dumps(got) for want, got in zip(accepted, (python, native))):
            continue
        both = isinstance(python, list) and isinstance(native, list)
        yield f"{kind}.{field}: " + (differing(python, native) if both else f"Python {python!r}, native {native!r}")


def compare_block(files):
    """The differences of two blocks, each its .ter file and its height PNG."""
    import numpy as np
    from PIL import Image
    ters, images = zip(*files)
    # .ter: 5 bytes of header, a u16 height and a u8 material per sample, the materials' names (server/heightmap.py)
    n = SIZE * SIZE
    if min(map(len, ters)) <= 5 + 3 * n:
        yield f".ter: too short for {SIZE} x {SIZE} samples: Python {len(ters[0])} bytes, native {len(ters[1])}"
    elif ters[0] != ters[1]:
        parts = {"header": (0, 5, "u1"), "heights": (5, 5 + 2 * n, "<u2"), "materials": (5 + 2 * n, 5 + 3 * n, "u1"),
                 "names": (5 + 3 * n, None, "u1")}
        for part, (start, end, kind) in parts.items():
            if found := differing(*(np.frombuffer(t[start:end], kind).tolist() for t in ters)):
                yield f".ter {part}: {found}"
    # (pixels: the native server compresses less, so the PNG files are never the same)
    pixels = [np.asarray(Image.open(io.BytesIO(data))) for data in images]
    shapes = [(p.shape, p.dtype.name) for p in pixels]
    if shapes[0] != shapes[1]:
        yield f"height image: Python {shapes[0]}, native {shapes[1]}"
    elif not np.array_equal(*pixels):
        yield "height image: " + differing(*(p.ravel().tolist() for p in pixels))


def compare(servers):
    """Ask both servers the same questions. Returns the differences and the numbers of blocks and ground heights."""
    found, sessions, blocks, heights = [], [], 0, 0

    def ask(where, message, kind, error=None):
        for s in servers:
            s.send(message)
        replies = [s.answer(kind, error) for s in servers]
        found.extend(f"{where}: {d}" for d in compare_reply(replies, sessions or [r["sessionId"] for r in replies]))
        return replies

    def block(where, terrains):
        files = [(s.file(t["ter"]), s.file(t["heightmap"])) for s, t in zip(servers, terrains)]
        found.extend(f"{where}: {d}" for d in compare_block(files))

    for s in servers:
        s.connect()
    sessions = [m["sessionId"] for m in ask("greeting", HELLO, "hello")]
    points = [v for i in range(300) for v in ((i * 37 % 1900) - 950 + i / 7, (i * 91 % 1900) - 950 + i / 11)]
    points += [False, 0]        # (a point without a position, as the mod sends it)
    for number, (place, (lat, lon, *_)) in enumerate(PLACES.items(), 1):
        began = time.monotonic()
        request = {"type": "prepare_anchor", "requestId": number, "lat": lat, "lon": lon}
        if number > 1:
            request["purpose"] = "teleport"
        first = ask(f"{place}, first block", request, "anchor_ready", "anchor_error")
        block(f"{place}, first block", [m["terrain"] for m in first])
        anchor = first[0]["anchorId"]
        for s in servers:
            s.send({"type": "commit_anchor", "anchorId": anchor})
        ground = ask(f"{place}, ground", {"type": "ground", "id": number, "anchorId": anchor, "pts": points},
                     "ground_result")
        for s, reply in zip(servers, ground):
            z = [z for z in reply["z"] if type(z) in (int, float)]
            if (known := len(z)) != 300:
                s.fail(f"{place}: {known} of 300 ground heights: {json.dumps(reply)[:200]}")
            if min(z) == max(z):        # (the mirror's hills were not read)
                s.fail(f"{place}: flat ground, {z[0]} m")
        heights += known
        cx, cy = ((512, 0), (0, 512), (-512, 0), (0, -512))[number % 4]
        beside = ask(f"{place}, neighbour block", {"type": "prepare_terrain", "requestId": number, "anchorId": anchor,
                                                   "cx": cx, "cy": cy}, "terrain_ready", "terrain_error")
        block(f"{place}, neighbour block", beside)
        blocks += 2
        for s, a, b in zip(servers, first, beside):     # (read: let them go)
            s.send({"type": "terrain_release",
                    "tickets": [a["terrain"].get("terrainTicket"), b.get("terrainTicket")]})
        print(f"  {place}: asked in {time.monotonic() - began:.1f} s", flush=True)
    return found, blocks, heights


def report(title, what, fails):
    """Say what is wrong; the exit code."""
    if fails:
        print(f"native compare: FAILED: {title}: {what}", file=sys.stderr, flush=True)
        return 1
    print(f"native compare: WARNING, does not fail: {title}: {what}", flush=True)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::warning title=Comparison of the world servers::{title}. This does not fail the job. Details: the "
              "job's summary.", flush=True)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as f:
            f.write(f"### Comparison of the native and the Python world server\n\n**{title}.** This does not fail the "
                    "job, because no release has the native server yet.\n\n" + "".join(f"    {line}\n" for line in what[:20000].splitlines()) + "\n")
    return 0


def stopped(*_):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)       # (a second one must not end the stopping of the servers)
    sys.exit("native compare: FAILED: stopped")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--launcher", type=os.path.abspath, help="compare this launcher, do not build one")
    ap.add_argument("--strict", action="store_true", help="exit code 1 for a difference")
    args = ap.parse_args()
    # (a Windows console encoding cannot print every log line)
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.stderr.reconfigure(errors="backslashreplace")
    # (a cancelled CI step: the servers are stopped too)
    signal.signal(signal.SIGTERM, stopped)
    try:
        program = args.launcher or launcher()
        # No setting of this shell or CI step may reach only one of the two.
        for name in [n for n in os.environ if n.upper().startswith(("BNE_", "BNGE_", "BNGEARTH_"))]:
            del os.environ[name]
        os.environ.update(BNGE_DEM_CDN=RELEASE, BNE_MT_ENDPOINT="off", BNE_TELEMETRY="off")
        began = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="native-compare-", ignore_cleanup_errors=True) as folder:
            folder = Path(folder)
            tiles = write_mirror(folder / "mirror")
            print(f"native compare: {tiles} elevation tiles written in {time.monotonic() - began:.1f} s", flush=True)
            python = [sys.executable, str(gate.ROOT / "server" / "earthd.py"), *PYTHON_OPTIONS]
            with Server("python", python, folder / "mirror", folder) as a, \
                    Server("native", [program, "--server"], folder / "mirror", folder) as b:
                found, blocks, heights = compare((a, b))
    except Failed as e:
        return report(e.title, str(e), args.strict or e.broken)
    except Exception:       # (a reply this tool does not understand must not stop the job either)
        return report("tools/native_compare.py itself broke off", traceback.format_exc(), args.strict)
    if found:
        return report("The native server differs from the Python server. A wanted change of the Python server alone "
                      "needs nothing more", f"{len(found)} differences that are not in ACCEPTED in "
                      "tools/native_compare.py:\n  " + "\n  ".join(found), args.strict)
    print(f"native compare: passed: {blocks} terrain blocks, {heights} ground heights at {len(PLACES)} places and the "
          f"reply fields are the same ({time.monotonic() - began:.0f} s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
