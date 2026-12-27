#!/usr/bin/env python3
"""Compare the elevation that the native server downloads itself with the Python server's. By hand, not in CI.

Both get the same files from a small tile host on this computer: packs made here, or with --packs real ones (a folder
as below the tile host's dem/mapterhorn/0.0.13). For each place, equal must be:
  A  the requests, and the files that they leave in an empty cache (Python: dem.Dem for the points of the survey, of
     both blocks and of a ground question; native: earth-launcher --server with BNGEARTH_FETCH_ELEVATION=1);
  B  both terrain blocks, their numbers and the ground heights: native from its own downloads, native and the Python
     server offline from the cache that Python filled;
  C  the same from the cache that native filled: the Python server offline, and native offline with the option;
  D  a ground question that reads a coarse tile which only a tile of zoom 13 can decide (made packs only): no answer
     while that tile is not there, and the Python server's when it is.
A place that the file list gives finer tiles must fail without a request for a zoom 12 pack. So must a place where the
Python server asks for Canada's lidar mosaic, and only such a place.

    .venv/bin/python tools/native_elevation_check.py [--program EARTH_LAUNCHER] [--packs FOLDER] [--place NAME]...
        [--within KM] [--controls] [--server FOLDER] [--keep FOLDER]

With the real file list a far question can need finer tiles, as in D. Then it gets no answer, and --within helps.
"""
import argparse
from collections import Counter
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import urllib.request

sys.dont_write_bytecode = True
from native_worker_check import Peer, SERVER, compared    # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
RELEASE = "0.0.13"
AT = f"/dem/mapterhorn/{RELEASE}/"
# Papeete: the class of its tiles is unknown, so the file list decides. Reykjavik and Torshavn: lidar, but no tile
# finer than zoom 12. Four packs meet at the corner, at zoom 10 and at zoom 12. Lisbon has finer tiles. At Norilsk the
# points near the anchor need zoom 11, in the south zoom 10. Taupo: lidar also at the coarse zooms.
PLACES = {"Athens": (37.98, 23.73), "Cape Town": (-33.93, 18.42), "Reykjavik": (64.15, -21.94), "Male": (4.175, 73.51),
          "Santorini": (36.42, 25.43), "Papeete": (-17.54, -149.57), "corner": (-24.527135, -67.5),
          "Torshavn": (62.012, -6.772), "Lisbon": (38.72, -9.14), "Norilsk": (69.35, 88.2), "south": (-79.0, 20.0),
          "Delhi": (28.61, 77.21), "Taupo": (-38.7, 176.1), "date line": (0.01, 179.99), "Boston": (42.36, -71.06),
          "Seattle": (47.61, -122.33), "Iqaluit": (63.75, -68.52), "south of the outline": (44.827, -73.17),
          "edge of the outline": (44.8499, -73.17), "Toronto": (43.65, -79.38)}
# At the outline (hrdem.covers) the limit is 44.85 degrees north, and the zoom 12 tile that reaches across it begins at
# 44.8403. All of that tile belongs to the outline. (Only the made file list has no finer tiles at Boston and Seattle.)
LISTED = "Lisbon"
CANADA = ("Toronto", "edge of the outline")
FLAGS = [flag for flag in SERVER if flag != "--offline"] + ["--surface", "off", "--roads", "off", "--grading", "off"]
OPTION = {"BNGEARTH_FETCH_ELEVATION": "1"}
WITHIN = [5000.0]       # km, the furthest point of a question


def questions(place):
    """The points of the ground question, from 200 m to 2,750 km times the cosine of the latitude: all zooms from 13 to
    1. Three points at each distance, about 20 pixels apart, so that some are in holes and some are not."""
    d = 1834 * math.cos(math.radians(place[0]))         # (from here on both servers need zoom 11)
    out = [200, 0]
    steps = (0.4, 0.95, 1.2, 1.9, 2.5, 3.9, 4.6, 9, 17, 33, 70, 130, 300, 600, 1500)
    for i, k in enumerate(k for k in steps if k * d <= WITHIN[0] * 1000):
        for angle in (0.7 + 2.4 * i, 0.95 + 2.4 * i, 1.2 + 2.4 * i):
            out += [round(k * d * math.cos(angle), 2), round(k * d * math.sin(angle), 2)]
    return out


def answering(place):
    """The tiles that these points read."""
    import dem
    import geodesy
    frame, points, out = geodesy.EnuFrame(*place), questions(place), set()
    for x, y in zip(points[::2], points[1::2]):
        lat, lon, _ = (float(v) for v in frame.enu_to_geodetic(x, y, 0.0))
        zoom = min(dem.zoom_for(lat, max(16.0, math.hypot(x, y) / 48)), 15)
        u, v = (t * 512 - 0.5 for t in tile_xy(lat, lon, zoom))
        out |= {(zoom, int((u + i) // 512) % 2 ** zoom, int((v + j) // 512)) for i in (0, 1) for j in (0, 1)}
    return out


def middle(zoom, x, y):
    """The zoom 12 tile that decides about a coarser one."""
    s = 12 - zoom
    return (x << s) + (1 << s) // 2, (y << s) + (1 << s) // 2


def tile_xy(lat, lon, zoom):
    n = 2 ** zoom
    return (lon + 180) / 360 * n, (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n


def reach(place, zoom, metres):
    """The tiles of a square around the place."""
    dy, dx = metres / 111320, metres / 111320 / math.cos(math.radians(place[0]))
    (x0, y0), (x1, y1) = tile_xy(place[0] + dy, place[1] - dx, zoom), tile_xy(place[0] - dy, place[1] + dx, zoom)
    return {(zoom, x % 2 ** zoom, y) for x in range(int(x0), int(x1) + 1) for y in range(int(y0), int(y1) + 1)}


# ---- the tile host

def image(heights):
    import numpy as np
    from PIL import Image
    v = np.round((heights + 32768) * 256).astype(np.int64)
    out = io.BytesIO()
    Image.fromarray(np.stack([v >> 16, v >> 8 & 255, v & 255], -1).astype(np.uint8)).save(out, "WEBP", lossless=True,
                                                                                         method=0)
    return out.getvalue()


def made_tile(zoom, x, y):
    """Hills up to 270 m and a sea of 0 m around them, with a few steep steps for the ground filter. Coarse tiles have
    holes that the fill radius of their row just closes, next to holes that are two pixels wider."""
    import dem
    import numpy as np
    v, u = np.mgrid[0:512, 0:512] / 512
    s = 2 ** (12 - zoom)
    u, v = (u + x) * s * 7, (v + y) * s * 7
    h = 90 + 100 * np.sin(u * 1.1) * np.cos(v * 0.9) + 50 * np.sin(u * 5 + v) + 30 * np.cos(v * 9)
    h[(np.floor(u * 11) + np.floor(v * 11)) % 9 == 0] += 25
    if zoom < 12 and zoom != 10:
        wide = 2 * dem.hole_px(zoom, y)
        column = np.arange(512) % (2 * wide + 10)
        h[:, (column >= 4) & (column < 4 + wide) | (column >= 8 + wide)] = 0
    return image(np.maximum(h, 0))


def made_files():
    """The host's files for all places. Every tile that no block and no survey reads is absent, also some of those
    that only the ground filter looks at: from a pack, or with the whole pack from the index."""
    import tilepack
    packs = {}
    for place in PLACES.values():
        points = {key for key in answering(place) if key[0] <= 12}
        near = reach(place, 12, 1700) | {key for key in points if key[0] == 12}
        ring = {(12, (x + i) % 4096, y + j) for _, x, y in near for i in (-1, 0, 1) for j in (-1, 0, 1)}
        own = {tilepack.pack_of(*key, 3)[0] for key in near}
        ring = {key for key in ring if (key[1] + 2 * key[2]) % 5 and tilepack.pack_of(*key, 3)[0] in own}
        for key in reach(place, 10, 15100) | near | ring | points:
            pack, i = tilepack.pack_of(*key, min(3, key[0]))
            tiles = packs.setdefault(pack, {})
            tiles[i] = tiles.get(i) or made_tile(*key)
    files = {tilepack.path(*pack): tilepack.build(*pack, min(3, pack[0]), tiles) for pack, tiles in packs.items()}
    files["index.bin"] = tilepack.index_build(3, 12, packs)
    cell = "6-%d-%d" % tuple(int(v) for v in tile_xy(*PLACES[LISTED], 6))
    items = [{"name": "planet.pmtiles", "max_zoom": 12}, {"name": cell + ".pmtiles", "max_zoom": 17}]
    files["download_urls.json"] = json.dumps({"version": RELEASE, "items": items}).encode()
    return files


class Host:
    """Serves files on this computer and keeps what it is asked, also with a wrong method or path."""

    def __init__(self, files):
        self.asked = asked = []

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                body = files.get(self.path.removeprefix(AT)) if self.path.startswith(AT) else None
                self.send_response(404 if body is None else 200)
                self.send_header("Content-Length", str(len(body or b"")))
                self.end_headers()
                self.wfile.write(body or b"")

            def log_request(self, *_):
                asked.append((self.command, self.path, *map(self.headers.get, ("Range", "User-Agent",
                                                                               "Accept-Encoding"))))

            def log_message(self, *_):
                pass

        web = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{web.server_port}"
        threading.Thread(target=web.serve_forever, daemon=True).start()

    def take(self):
        got, self.asked[:] = list(self.asked), []
        return got


# ---- the two servers

def environment(top, more):
    keep = ("PATH", "LANG", "SYSTEMROOT", "TEMP", "TMP")        # (no proxy settings: all is on this computer)
    return {**{k: v for k, v in os.environ.items() if k.upper() in keep}, "HOME": str(top), "USERPROFILE": str(top),
            "LOCALAPPDATA": str(top), "BNGE_DEM_CDN": RELEASE, "BNE_TELEMETRY": "off", "BNGE_PROVISIONAL": "0",
            "PYTHONDONTWRITEBYTECODE": "1", **more}


def block(folder, reply):
    """The files of a block and the reply: numbers, ground height, names. Of the picture the pixels count: the two
    servers compress differently. The native server calls its block provisional, as it has no roads yet."""
    from PIL import Image
    stem = reply.get("terrain", reply)["ter"].rsplit("/", 1)[-1][:-4]
    with Image.open(folder / f"{stem}.png") as picture:
        out = {".png": f"{picture.mode} {picture.size} {hashlib.sha256(picture.tobytes()).hexdigest()}"}
    out[".ter"] = hashlib.sha256((folder / f"{stem}.ter").read_bytes()).hexdigest()
    reply.pop("provisional", None)
    return {"files": out, "reply": compared(reply, stem)}


def session(command, top, place, more):
    """The first block, the next one and a ground question, or the error and the log."""
    user = top / "game"
    shutil.rmtree(user, ignore_errors=True)
    user.mkdir()
    with open(top / "server.log", "wb") as log:
        p = subprocess.Popen([*command, *FLAGS, "--user-dir", str(user), "--cache-dir", str(top / "cache")],
                             env=environment(top, more), cwd=top, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=log, text=True)
    try:
        port = next((m[1] for m in (re.search(r"listening on 127\.0\.0\.1:(\d+)", line) for line in p.stdout) if m),
                    None)
        if port is None:
            raise RuntimeError("the server did not start")
        threading.Thread(target=p.stdout.read, daemon=True).start()
        peer = Peer(int(port))
        peer.send(type="hello", protocol=4, format=3, streamLease=1, terrainFiles=1, geoTiles=17, roadGeo=1,
                  turbineGeo=1)
        folder = user / "temp" / "beamngEarth" / peer.until("hello")["sessionId"]
        peer.send(type="prepare_anchor", requestId=1, lat=place[0], lon=place[1])
        out = {"first": block(folder, peer.until("anchor_ready"))}
        aid = out["first"]["reply"]["anchorId"]
        peer.send(type="commit_anchor", anchorId=aid)
        peer.send(type="commit_terrain", anchorId=aid, cx=0, cy=0)
        peer.send(type="prepare_terrain", requestId=2, anchorId=aid, cx=512, cy=0)
        out["next"] = block(folder, peer.until("terrain_ready"))
        peer.send(type="ground", id=7, anchorId=aid, pts=questions(place))
        out["ground"] = peer.until("ground_result")["z"]
        return out
    except RuntimeError as e:
        return {"error": str(e), "log": (top / "server.log").read_text(encoding="utf-8", errors="replace")[-2000:]}
    finally:
        p.terminate()
        p.wait(60)


def ground(got):
    return got["first"]["reply"]["groundZ"] if "first" in got else None


def fill(base, cache, lat, lon):
    """In a process of its own: what the Python server asks for the survey and the two blocks, with its own code."""
    import netfetch
    netfetch.POLICIES["127.0.0.1"] = netfetch.POLICIES[base.split("://")[1]]    # (imagery.py leaves out the port)
    real = netfetch.HttpsTransport.request

    def request(self, url, *args, **kwargs):
        if not url.startswith(base + "/"):
            print("another host:", url.split("?")[0], flush=True)
            raise OSError("not this computer")
        return real(self, url, *args, **kwargs)

    netfetch.HttpsTransport.request = request
    import dem
    import earthd
    import geodesy
    import heightmap
    store = dem.Dem(cache + "/dem", fetcher=netfetch.Fetcher(stats_dir=cache + "/netstats"))
    frame, zoom = geodesy.EnuFrame(lat, lon), dem.zoom_for(lat, 1.25, dem.FINE_ZOOM)
    earthd.survey_q(frame, store, 2048 * heightmap.SQUARE)
    for cx in (0.0, 512.0):
        heightmap.grid_u(frame, lambda la, lo: store.sample(la, lo, zoom), cx, 0.0, 2048)
    asker = SimpleNamespace(s=SimpleNamespace(dem=store))
    points = questions((lat, lon))
    earthd.Connection._ground_heights(asker, SimpleNamespace(frame=frame, hm_zoom=zoom), points[::2], points[1::2])
    print("filled", flush=True)
    os._exit(0)


def python_fill(server, top, host, place):
    """The requests, and what went wrong."""
    done = subprocess.run([sys.executable, "-B", __file__, "--server", str(server), "--within", str(WITHIN[0]),
                           "--fill", host.base, str(top / "cache"), *map(str, place)],
                          cwd=top, stdout=subprocess.PIPE, text=True,
                          stderr=open(top / "fill.log", "wb"), env=environment(top, {"BNGE_CDN_BASE": host.base}))
    return host.take(), "" if done.stdout == "filled\n" else f"exit {done.returncode} {done.stdout[-500:]}"


# ---- the comparison

def stored(cache):
    """{name: digest, or the rows of a column's index of absent tiles without their times}."""
    out = {}
    for top in (cache / "dem" / "mapterhorn", cache / "dem" / "bngmt"):
        for path in top.rglob("*"):
            name = path.relative_to(cache).as_posix()
            if path.is_file() and path.name == "_misses":
                out[name] = sorted({int(row.split()[0]) for row in path.read_text().splitlines()})
            elif path.is_file():
                out[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def differ(python, native):
    """What is not equal in A, named."""
    (asked, files), (asked2, files2) = python, native
    bad = []
    if set(asked) != set(asked2):
        bad.append(f"requests: {sorted(set(asked) ^ set(asked2), key=str)[:4]}")
    # (Python's threads may ask for index.bin at once: dem._cdn_index has no lock)
    bad += [f"requests: native asked {n} times for {k[1]}" for k, n in Counter(asked2).items() if n > 1]
    for name in sorted(files.keys() | files2.keys()):
        if files.get(name) != files2.get(name):
            bad.append(f"{'rows' if name.endswith('_misses') else 'file'}: {name}")
    return bad


def unlike(got, expect, path=""):
    """The fields that are not equal in B and C."""
    if isinstance(got, dict) and isinstance(expect, dict):
        return [line for k in {**expect, **got} for line in unlike(got.get(k), expect.get(k), f"{path}/{k}")]
    return [] if got == expect else [f"{path}: {got} for {expect}"]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--program", help="the built earth-launcher with elevation-http; default: build it with cargo")
    ap.add_argument("--packs", help="a folder with real packs, index.bin and download_urls.json")
    ap.add_argument("--place", action="append", choices=PLACES, help="only this one; may be repeated")
    ap.add_argument("--within", type=float, default=WITHIN[0], help="ask for no point further away than this, in km")
    ap.add_argument("--controls", action="store_true", help="also show that the comparison sees single changes")
    ap.add_argument("--server", default=str(ROOT / "server"), help="the Python server's folder")
    ap.add_argument("--keep", help="a new folder for the caches, files and logs; default: a temporary one")
    ap.add_argument("--fill", nargs=4, help=argparse.SUPPRESS)
    args = ap.parse_args()
    WITHIN[0] = args.within
    server = Path(args.server).resolve()
    sys.path.insert(0, str(server))
    if args.fill:
        fill(*args.fill[:2], *map(float, args.fill[2:]))
    program = args.program
    if program is None:
        target = Path(os.environ.setdefault("CARGO_TARGET_DIR", str(ROOT / "build" / "native-server")))
        subprocess.run(["cargo", "build", "--release", "--locked", "--bin", "earth-launcher", "--features",
                        "elevation-http", "--manifest-path", "native/launcher/Cargo.toml"], cwd=ROOT, check=True)
        program = target / "release" / ("earth-launcher.exe" if os.name == "nt" else "earth-launcher")
    native, python = [str(Path(program).resolve()), "--server"], [sys.executable, str(server / "earthd.py")]
    print("program", hashlib.sha256(Path(program).read_bytes()).hexdigest())
    if args.packs:
        found = [path for path in Path(args.packs).rglob("*") if path.is_file()]
        files = {path.relative_to(args.packs).as_posix(): path.read_bytes() for path in found}
    else:
        files = made_files()
    top = Path(args.keep or tempfile.mkdtemp(prefix="earth-elevation-check-")).resolve()
    top.mkdir(parents=True, exist_ok=not args.keep)
    bad = 0

    def report(ok, text, why=()):
        nonlocal bad
        bad += not ok
        print(("ok    " if ok else "WRONG ") + text, flush=True)
        for line in () if ok else why[:12]:
            print("        " + str(line)[:900], flush=True)

    def folder(tag, cache=None):                # (nobody reads what another run kept)
        path = top / tag.replace(" ", "-")
        path.mkdir()
        if cache:
            shutil.copytree(cache / "cache", path / "cache")
        return path

    def download(tag, place, files):
        """Native from an empty cache: its folder, the requests with the files, and the blocks."""
        host, where = Host(files), folder(tag)
        got = session(native, where, place, {**OPTION, "BNGE_CDN_BASE": host.base})
        return where, (host.take(), stored(where / "cache")), got

    control = None
    for name in args.place or PLACES:
        place = PLACES[name]
        mine, a, own = download(f"{name} native", place, files)
        if name == LISTED or name in CANADA:
            asked = [k[1].removeprefix(AT) for k in a[0]]
            report("error" in own and ("regional lidar" in own["log"]) == (name == LISTED) and
                   any(k.startswith("10/") for k in asked) and not any(k.startswith("12/") for k in asked),
                   f"{name}: refused after {sorted(asked)}", [own])
            if name in CANADA:
                import hrdem
                fault = python_fill(server, folder(f"{name} python"), Host(files), place)[1]
                report(hrdem.HOST in fault, f"{name}: the Python server asks {hrdem.HOST}", [fault])
            print("      " + own.get("log", "").strip().replace("\n", "\n      "))
            continue
        theirs = folder(f"{name} python")
        host = Host(files)
        asked, fault = python_fill(server, theirs, host, place)
        want = asked, stored(theirs / "cache")
        rows = sum(len(v) for v in want[1].values() if isinstance(v, list))
        report(not fault, f"{name}: the Python server's cache is filled", [fault])
        why = differ(want, a)
        report(not why and len(asked) > 3, f"{name}: A: {len(set(asked))} addresses (Python {len(asked)} requests, "
               f"native {len(a[0])}), {len(want[1])} files, {rows} absent tiles", why)
        expect = session([*python, "--offline"], folder(f"{name} python offline", theirs), place, {})
        ter = [expect[k]["files"][".ter"][:16] for k in ("first", "next")] if "error" not in expect else None
        heights = expect.get("ground", [])
        report(ter and len(heights) == len(questions(place)) // 2 and not any(z is False for z in heights),
               f"{name}: the Python server: {ter}, groundZ {ground(expect)}, {len(heights)} points {heights[::6]}",
               [expect])
        report(own == expect, f"{name}: B: native from its downloads", unlike(own, expect))
        raw = folder(f"{name} python without decoded", theirs)       # (only the tiles as they were downloaded)
        shutil.rmtree(raw / "cache" / "dem" / "decoded")
        for text, command, cache, more in (
                ("B: native offline from Python's cache", native, theirs, {}),
                ("B: native offline from the originals in Python's cache", native, raw, OPTION),
                ("C: Python offline from native's cache", python, mine, {}),
                ("C: native offline from its own cache, with the option", native, mine, OPTION)):
            silent = Host({})
            got = session([*command, "--offline"], folder(f"{name} {text[3:]}", cache), place,
                          {**more, "BNGE_CDN_BASE": silent.base} if command is native else more)
            report(got == expect and not silent.asked, f"{name}: {text}", unlike(got, expect) + silent.asked)
        if not args.packs:
            def run(tag, command, cache, more):
                command = native if command == "native" else python
                return session([*command, "--offline"], folder(f"{name} {tag}", cache), place, more)

            undecided(name, place, raw, expect, report, run)
        if rows and "error" not in own and control is None:
            control = name, place, mine, want, a, own
        elif not bad and not args.keep:             # (a gigabyte for some places)
            for path in top.glob(name.replace(" ", "-") + "-*"):
                shutil.rmtree(path)
    if args.controls and control is None:
        report(False, "controls: no place with an absent tile to try them at")
    elif args.controls:
        controls(control, files, report, folder, download)
    print(f"{bad} of the checks failed; files and logs: {top}" if bad or args.keep else "all checks passed")
    if not bad and not args.keep:
        shutil.rmtree(top, ignore_errors=True)
    return 1 if bad else 0


def undecided(name, place, raw, expect, report, run):
    """D, with finer tiles in the list for all such tiles whose zoom 6 cell the place does not touch."""
    import dem
    classes = dem._class12_decoded()                    # (two bits for each tile)
    own = {(x >> z - 6, y >> z - 6) for z, x, y in reach(place, 10, 15100)}
    middles = {middle(*key) for key in answering(place) if key[0] < 12}
    middles = {(x, y) for x, y in middles if classes[1024 * y + x // 4] >> x % 4 * 2 & 3 == 0
               and (x >> 6, y >> 6) not in own}
    top = raw / "cache" / "dem" / "mapterhorn" / RELEASE
    path = top / "download_urls.json"
    listed = json.loads(path.read_bytes())
    listed["items"] += [{"name": f"6-{x >> 6}-{y >> 6}.pmtiles", "max_zoom": 13} for x, y in middles]
    path.write_text(json.dumps(listed))
    want = {**expect, "ground": []}
    got = run("native undecided", "native", raw, OPTION)
    report(got == want and middles, f"{name}: D: no answer while {len(middles)} tiles are not decided",
           unlike(got, want))
    for x, y in middles:
        child = top / "13" / str(2 * x) / f"{2 * y}.webp"
        child.parent.mkdir(parents=True, exist_ok=True)
        child.write_bytes(made_tile(13, 2 * x, 2 * y))
    want, got = (run(f"{kind} decided", kind, raw, OPTION if kind == "native" else {}) for kind in ("python", "native"))
    changed = sum(a != b for a, b in zip(want.get("ground", []), expect["ground"]))
    report(got == want and changed, f"{name}: D: with their zoom 13 there, which changes {changed} heights",
           unlike(got, want))


def controls(place_, files, report, folder, download):
    """One change each, which the comparison above must see, and nothing else."""
    import dem
    import tilepack
    name, place, mine, want, a, own = place_
    key = (12, *(int(v) for v in tile_xy(*place, 12)))

    def changed(tag, kind, edit):
        where = folder(f"control {tag}", mine)
        edit(where / "cache" / "dem" / "mapterhorn" / RELEASE)
        why = differ(want, (a[0], stored(where / "cache")))
        report(len(why) == 1 and why[0].startswith(kind), f"control: {tag}: {why}")

    def one_byte(top):
        path = top / "{}/{}/{}.webp".format(*key)
        body = bytearray(path.read_bytes())
        body[-9] ^= 1
        path.write_bytes(body)

    def one_row(top):
        path = min(top.rglob("_misses"))
        path.write_bytes(b"".join(path.read_bytes().splitlines(True)[1:]))

    report(not differ(want, a), f"control: {name} without a change is equal")
    changed("one byte of a tile", "file: ", one_byte)
    changed("one row of _misses", "rows: ", one_row)
    host = Host(files)
    urllib.request.build_opener(urllib.request.ProxyHandler({})).open(host.base + AT + "index.bin").read()
    why = differ(want, (a[0] + host.take(), a[1]))
    report(bool(why) and all(w.startswith("requests: ") for w in why), f"control: one more request: {len(why)} finding")
    # One height at the place, in what native gets.
    pack, i = tilepack.pack_of(*key, 3)
    tiles = tilepack.parse(files[tilepack.path(*pack)])[4]
    heights = dem.decode_terrarium(tiles[i], 512).astype(float)
    x, y = (int(v % 1 * 512) for v in tile_xy(*place, 12))
    heights[y, x] -= 5
    body = tilepack.build(*pack, 3, {**tiles, i: image(heights)})
    _, seen, got = download("control one height", place, {**files, tilepack.path(*pack): body})
    why = differ(want, seen)
    same = got.get("first") == own["first"]
    report(len(why) == 1 and "error" not in got and not same, f"control: one height: {why}, the block is "
           f"{'equal' if same else 'different'}, groundZ {ground(got)} for {ground(own)}", [got])
    # A list with finer tiles at the place, for native alone.
    cell = "6-%d-%d" % tuple(int(v) for v in tile_xy(*place, 6))
    listed = json.loads(files["download_urls.json"])
    listed["items"].append({"name": cell + ".pmtiles", "max_zoom": 13})
    _, seen, got = download("control list", place, {**files, "download_urls.json": json.dumps(listed).encode()})
    report("error" in got and bool(differ(want, seen)), f"control: a list with zoom 13: {got.get('error')}", [got])


if __name__ == "__main__":
    sys.exit(main())
