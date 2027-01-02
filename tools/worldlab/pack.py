"""Offline map data packs: the raw downloads one small place is built from, in one zip file, for captures without a
network that give the same world every time.

What a pack holds is an allow-list (RULES): files as they were downloaded, each with its source and licence. What the
server makes from them (plans, tiles, graded blocks, decoded heights: LEFT_OUT) stays out, or it would hide a change of the
code that makes it. A file neither list knows stops the command. The compact cells ("cip") and the tile packs are the
project's own published builds of open data: they are inputs here as they are for a player.

A pack comes from somewhere else, so nothing of it is trusted: its paths have to match the same RULES, its hashes the
manifest, its JSON files may name no path outside, and it carries no options for the server."""
import collections
import glob
import hashlib
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import zipfile
import zlib

import capture as capturemod
import checks
import report
import scene as scenemod

FORMAT = 2                                      # (2: the licence texts its data needs are in it)
VIEW_KM = capturemod.QUICK_VIEW_KM
MOST_KM = 30                                    # (a pack is of a small place)
MOST_FILES, MOST_BYTES = 100_000, 4 << 30       # of a pack
MOST_FILE, MOST_JSON = 256 << 20, 16 << 20      # of a file of it (each is read whole; a .gz unpacked), and of one that is parsed
BROKEN = (RuntimeError, EOFError, zipfile.BadZipFile, zlib.error)       # what reading a bad zip file raises
FIXED = ("manifest.json", "ATTRIBUTION.txt")
# Nothing that is asked anew each time or goes by the day: 3dmr.eu's models, the weather, finished plans and lidar answers
# the project hosts (results of the code, which is what a capture is to test)
SETTINGS = {**capturemod.STEADY, "models3dmr": False, "viewDistanceMode": "fixed"}
ENV = {"BNGE_DECISIONS": "off", "BNGE_LIDARZ": "off"}
EXTRA = ("--weather=off", "--gravity=off")

ODBL = "ODbL-1.0 (https://opendatacommons.org/licenses/odbl/1-0/)"
CC_BY = "CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/)"
OSM = "© OpenStreetMap contributors"
# id: (what it is, licence, credit), as CREDITS.md, server/overture.py and the published files' own manifests have them
SOURCES = {
    "mapterhorn": ("Mapterhorn elevation tiles, and the lists that say where they are", "per source: https://mapterhorn.com/attribution",
                   "Elevation: Mapterhorn (https://mapterhorn.com/attribution)"),
    "index": ("BeamNG.Earth's own indexes of what it publishes (no map data)", "the project's", ""),
    "s2-esa": ("ESA WorldCover Sentinel-2 composite 2021, tone-mapped into BeamNG.Earth's tile packs", CC_BY,
               "© ESA WorldCover project 2021 / Contains modified Copernicus Sentinel data (2021) processed by ESA WorldCover consortium"),
    "s2-eox": ("Sentinel-2 cloudless 2016", CC_BY, "EOxCloudless https://cloudless.eox.at by EOX IT Services GmbH (Contains "
               "modified Copernicus Sentinel data 2016 & 2017)"),
    "cip": ("BeamNG.Earth's compact cells (CIP): a collective database of map layers and road heights, by section",
            f"map layers, rail, lanes, fuel: {ODBL}, but for features under CC BY 4.0 or in the public domain (the data sets below); places: CDLA-Permissive-2.0, "
            f"Apache-2.0 (Foursquare) or CC0-1.0 by source; bathymetry: CC0-1.0; land cover and canopy: {CC_BY}; heights: USGS 3DEP, public domain; airports: public domain",
            f"{OSM}, Overture Maps Foundation (https://docs.overturemaps.org/attribution/); © ESA WorldCover project 2021; Canopy height: Meta and World Resources "
            "Institute (WRI); USGS 3DEP; OurAirports"),
    "overture": ("Overture Maps, packed by BeamNG.Earth", f"{ODBL}; parts of it CC BY 4.0, PDDL and CC0: https://docs.overturemaps.org/attribution/",
                 f"{OSM}, Overture Maps Foundation"),
    "osm": ("OpenStreetMap tags, signs, stations and road routes", ODBL, OSM),
    "worldcover": ("ESA WorldCover 10 m 2021 v200", CC_BY,
                   "© ESA WorldCover project 2021 / Contains modified Copernicus Sentinel data (2021) processed by ESA WorldCover consortium"),
    "canopy": ("Meta / WRI High Resolution Canopy Height Maps v2", CC_BY,
               "Canopy height: Meta and World Resources Institute (WRI), High Resolution Canopy Height Maps"),
    "fra": ("US level crossings", "public domain (US Federal Railroad Administration)", ""),
    "nbi": ("US bridges' skew", "public domain (US Federal Highway Administration, National Bridge Inventory)", ""),
    "ourairports": ("OurAirports", "public domain", "OurAirports (https://ourairports.com/data/)"),
}
_REL, _HEX, _AT = r"\d{4}-\d\d-\d\d\.\d{1,2}", r"[0-9a-f]", r"\d{4}_\d\d_\d\dT\d\d_\d\d_\d\dZ"
_PARTS = r"parts/\w[\w\-]*(\.\w[\w\-]*)*/(head\.(bin|json)|leaf/\d+_\d+)"
RULES = [(source, re.compile(pattern, re.A)) for source, pattern in (
    ("mapterhorn", r"dem/mapterhorn/\d+\.\d+\.\d+/(\d+/\d+/(\d+\.webp|_misses)|download_urls\.json)"),
    ("mapterhorn", rf"dem/mtarchive/v2/{_HEX}{{32}}/(head\.bin|meta\.json|leaf/\d+_\d+)"),
    ("index", r"dem/bngmt/\d+\.\d+\.\d+/index\.bin|dem/mtarchive/v2/bindings\.json|cdn/cdn\.json|pagesdata/dedecks/manifest\.json"),
    ("s2-esa", r"imagery/bngs2/\d+/\d+/(\d+\.jpg|_misses)"),
    ("s2-eox", r"imagery/eox2016/\d+/\d+/(\d+\.jpg|_misses)"),
    ("cip", rf"mapdata/raw/cip/(?P<rel>{_REL})/(?P<build>{_HEX}{{16}})/((airports|runways)\.csv\.gz|cells/(index\.json|{_PARTS}|tiles/14/\d+/\d+\.cip))"),
    ("overture", rf"mapdata/raw/bnwt/{_REL}/(base|transportation)/(index\.json|{_PARTS}|tiles/\d+/\d+/\d+\.bnwt)"),
    ("overture", rf"pagesdata/(tallbld/(manifest\.json|{_AT}/(p\d+/(head\.(bin|json)|leaf/\d+_\d+)|tiles/-?\d+_-?\d+\.otg))"
                 rf"|regional/(manifest\.json|{_HEX}{{16}}/country_bands\.bin))"),
    ("osm", rf"mapdata/raw/(osmtags|osmfuel|picnicsource)/(pinned|{_HEX}{{32}}_\d+/\d+\.blk)"),
    ("osm", rf"pagesdata/(osmtags|osmyears|osmcolours|osmareas)/(manifest\.json|{_AT}/(p\d+/(head\.(bin|json)|leaf/\d+_\d+)|tiles/-?\d+_-?\d+\.otg))"),
    ("osm", rf"pagesdata/(signs|stations)/(manifest\.json|{_AT}/-?\d+_-?\d+\.json\.gz)"),
    ("osm", rf"pagesdata/routes/(manifest\.json|{_HEX}{{64}}\.sqlite)"),
    ("worldcover", r"mapdata/raw/worldcover/v200-2021/[NS]\d\d[EW]\d{3}/(\d+\.blk|size|404)"),
    ("canopy", r"mapdata/raw/chm/v2-ml3/\d+/(\d+\.blk|size|404)"),
    ("fra", rf"pagesdata/fra/(manifest\.json|{_AT}/-?\d+_-?\d+\.json\.gz)"),
    ("nbi", rf"pagesdata/nbiskew/nbiskew/(v1/manifest\.json|v1-{_HEX}{{16}}/nbiskew\.npz)"),
    ("ourairports", rf"airports/ourairports/(current\.json|\d{{8}}T\d{{6}}Z-{_HEX}+/(airports|runways)\.csv)"),
)]
LEFT_OUT = re.compile(          # results of the server's code, and its own notes
    r"(VERSION|index\.tsv|telemetry_id|terrainpacks[\w.]*|(blocks|plans|revisit|roadwidth|roadz/(?!v\d+/ept)[^/]+|vegetation|staticmaps|"
    r"turbines|mapdata-mirror|mapdata/v\d+|mapdata/raw/(stationindex|route-candidates-v\d+|overture/[^/]+/stac)|mapdata/raw/osm(tags|fuel)/[^/]+/groups\.json|"
    r"cdn/overture_[^/]*|dem/(decoded|locks|bngmt/[^/]+/claims|mtarchive/v2/start)|imagery/fin\d[^/]*|seacarve/v\d+|pagesdata/(session|routes/verified\.json)|"
    r"airports/run|airports/ourairports/[^/]+/parsed[^/]*|netgate|netstats|xproc-servers|paintmaking)(/.*)?|.*/_misses_migrated)", re.A)
LICENCES = {"ODbL-1.0", "CDLA-Permissive-2.0", "Apache-2.0", "CC0-1.0", "CC-BY-4.0"}        # a compact cell's features may have
CLEARED = {("USGS Lidar", "LicenseRef-Public-Domain-US")}        # one data set's own terms (building heights; CREDITS.md: USGS 3DEP)
TEXT_GOES_WITH = ("CDLA-Permissive-2.0", "Apache-2.0")      # who passes these on passes on the licence's text: docs/licenses/<id>.txt
NOTICE = "Foursquare-OS-Places-NOTICE"                       # (and Foursquare's notice, with its places)
DEEP = re.compile(r"dem/(mapterhorn/[\d.]+/(1[3-9]|2\d)/|mtarchive/v2/[0-9a-f]{32}/leaf/)")       # Mapterhorn's detailed zooms (13 and up)
PINNED = re.compile(r'"[\w\-]+"\n\d+\n[\d.]+\n?', re.A)


# The server never waits for the land cover and the canopy: a road plan or a photo made before they are decoded goes by a
# default, and which ones are is a race. Decoded before the server starts, they are there for all of them.
DECODE = """import sys
sys.path.insert(0, sys.argv[1])
import mapcells, mapdata, netfetch
cache, box = sys.argv[2], [float(v) for v in sys.argv[3:7]]
md = mapdata.MapData(cache, fetcher=netfetch.Fetcher(offline=True), use_switch=True)
n = 0
for key in mapcells.cells_for_bbox(*box):
    for layer in ("landcover", "canopy"):
        try:
            n += bool(md.prefetch(key, (layer,)))
        except Exception:       # (not in the pack: nothing read it when the pack was made)
            pass
print(n)
"""


class Refused(SystemExit):
    """A pack that is not made, or not opened."""


# --- what goes in ---------------------------------------------------------------------------------------------------------
def safe(path):
    return bool(path) and not re.search(r"[\\:\x00-\x1f]", path) and all(p.strip(". ") for p in path.split("/"))


def source_of(path):
    """The source of a file of the server's cache (its path there, with slashes): None: left out; False: not known."""
    if not safe(path):
        return False
    for source, rule in RULES:
        if rule.fullmatch(path):
            return source
    return None if LEFT_OUT.fullmatch(path) else False


def files_in(cache):
    for d, _, names in os.walk(cache):
        for n in names:
            yield os.path.relpath(os.path.join(d, n), cache).replace(os.sep, "/")


def select(cache):
    """{path: source} of the cache's raw files. An empty one is kept too: it says that a source has nothing there."""
    got = {p: source_of(p) for p in sorted(files_in(cache))}
    bad = [p for p, s in got.items() if s is False]
    if bad:
        kinds = collections.Counter("/".join(p.split("/")[:3]) for p in bad)
        raise Refused("this place reads data that no rule of tools/worldlab/pack.py lets into a pack (its licence is not cleared, or it is "
                      f"new): {', '.join(f'{k} ({n} files)' for k, n in kinds.most_common(6))}; for example {bad[0]}. Another place or a "
                      "smaller --radius may do without it (a coast reads more sources, tens of km away too)")
    return {p: s for p, s in got.items() if s}


def builds(files):
    """(Overture release, build of the compact cells) of the files."""
    got = {(m["rel"], m["build"]) for p in files for s, r in RULES if s == "cip" and (m := r.fullmatch(p))}
    if len(got) != 1:
        raise Refused(f"a pack needs the compact cells of one build, not of {len(got)}")
    return got.pop()


def cell_data(cache, files):
    """[{dataset, licence, features}] of the compact cells, by the provenance they carry; data not cleared is refused."""
    if capturemod.SERVER not in sys.path:
        sys.path.insert(0, capturemod.SERVER)
    import cip
    import fra
    import mapcells
    out, heights = collections.Counter(), set()
    for p in files:
        if not p.endswith(".cip") or not os.path.getsize(os.path.join(cache, p)):
            continue
        with open(os.path.join(cache, p), "rb") as f:
            data = f.read()
        key = mapcells.CellKey(*(int(v) for v in p[:-4].split("/")[-3:]))
        names = [s[0] for s in cip.cell_sections(data)]
        west, south, east, north = key.bounds()
        usa = fra.in_us((south + north) / 2, (west + east) / 2)         # (USGS's; other countries' heights have other terms)
        heights |= {s for s in names if s.startswith("z:") and not (usa and s.startswith("z:lidar"))}
        for a in cip.decode_cell(key, data, [s for s in names if s.startswith("m:")]).values():
            for d in (json.loads(str(a["provenance"])) or {}).get("datasets", []) if "provenance" in a else ():
                out[str(d["dataset"]), str(d["license"])] += int(d["features"])
    bad = {f"{licence} ({d})" for d, licence in out if licence not in LICENCES and (d, licence) not in CLEARED}
    if bad or heights:
        raise Refused(f"map data under licences not cleared for a pack: {', '.join([*sorted(bad), *(f'road heights {h}' for h in sorted(heights))])}")
    return [{"dataset": d, "licence": v, "features": n} for (d, v), n in sorted(out.items())]


def attribution(m):
    """The text of ATTRIBUTION.txt, from the manifest."""
    L = ["Map data for tests of BeamNG.Earth without a network (tools/worldlab, docs/WORLDLAB.md): copies of files as they were",
         "downloaded. manifest.json names each file's source.", ""]
    for s, v in sorted(m["sources"].items()):
        L += [t for t in (f"[{s}] {v['name']}", f"Licence: {v['licence']}", v["credit"]) if t] + [""]
    if m.get("cell_data"):
        L += ["The data sets of the features in the compact cells:"] + [f"- {d['dataset']}: {d['licence']}" for d in m["cell_data"]] + [""]
    if m.get("overture"):
        L += ["Overture Maps' own credits, by theme (https://docs.overturemaps.org/attribution/):"] + [
            f"- {k}: {v}" for k, v in sorted(m["overture"].items())] + [""]
    return "\n".join(L)


def texts(m):
    """{name in the pack: text} of the licences and notices that have to go with the data, by the manifest's data sets."""
    out, there = {}, m.get("cell_data") or ()
    for x in [x for x in TEXT_GOES_WITH if any(d["licence"] == x for d in there)] + [NOTICE] * any(map(_foursquare, there)):
        with open(os.path.join(capturemod.ROOT, "docs", "licenses", x + ".txt"), encoding="utf-8") as f:
            out[f"licences/{x}.txt"] = f.read().encode()            # (the same bytes whatever line ends the checkout has)
    return out


def _foursquare(d):
    return "foursquare" in d["dataset"].lower()


def before_publishing(files, data):
    """What is left to whoever publishes the pack. data: as cell_data gives it."""
    out = [f"add the NOTICE of {d['dataset']}, if it has one (Apache-2.0)" for d in data if d["licence"] == "Apache-2.0" and not _foursquare(d)]
    if any(DEEP.match(p) for p in files):
        out.append("ask Mapterhorn whether its elevation tiles of zoom 13 and up may be passed on: only zooms 0 to 12 are cleared (CREDITS.md)")
    return out


# --- the file ---------------------------------------------------------------------------------------------------------------
def write(path, cache, files, about):
    """The zip file (the same bytes for the same files and `about`)."""
    listed, used = [], sorted(set(files.values()))
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        def put(name, data):
            z.writestr(zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0)), data, zipfile.ZIP_DEFLATED)
        for p, source in sorted(files.items()):
            with open(os.path.join(cache, p), "rb") as f:
                data = f.read()
            put("files/" + p, data)
            listed.append({"path": p, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "source": source})
        m = {"format": FORMAT, **about, "sources": {s: dict(zip(("name", "licence", "credit"), SOURCES[s])) for s in used}, "files": listed}
        put("manifest.json", json.dumps(m, indent=1, ensure_ascii=False).encode())
        put("ATTRIBUTION.txt", attribution(m).encode())
        for name, data in texts(m).items():
            put(name, data)


def _plain(v):
    """Is a JSON value free of anything that could lead a path elsewhere: a backslash, a "..", an absolute path?"""
    if isinstance(v, dict):
        return all(_plain(k) and _plain(x) for k, x in v.items())
    if isinstance(v, list):
        return all(map(_plain, v))
    return not isinstance(v, str) or not (re.search(r"[\\\x00]|(^|/)\.\.(/|$)|^/|^[A-Za-z]:", v))


def manifest_of(z):
    """The manifest of an open pack, with every field that is used checked."""
    try:
        info = z.getinfo("manifest.json")
        if info.file_size > MOST_JSON:
            raise ValueError("a manifest too long")
        with z.open(info) as r:
            data = r.read(MOST_JSON + 1)
        if len(data) != info.file_size:
            raise ValueError("a manifest of another length")
        m = json.loads(data)
        if m["format"] != FORMAT:
            raise Refused(f"the pack has format {m['format']!r}; this worldlab reads {FORMAT}")
        for k, low, high in (("lat", -90, 90), ("lon", -180, 180), ("radius_km", 1, 1000)):
            if isinstance(m[k], bool) or not isinstance(m[k], (int, float)) or not low <= m[k] <= high:
                raise ValueError(k)
        files = {}
        for f in m["files"]:
            p, n = f["path"], f["bytes"]
            if not isinstance(p, str) or not source_of(p) or source_of(p) != f["source"] or p.lower() in files:
                raise ValueError(f"the path {p!r}")
            if type(n) is not int or not 0 <= n <= (MOST_JSON if p.endswith(".json") else MOST_FILE) or not re.fullmatch(r"[0-9a-f]{64}", f["sha256"]):
                raise ValueError(f"the entry of {p}")
            files[p.lower()] = f
        if len(files) > MOST_FILES or sum(f["bytes"] for f in files.values()) > MOST_BYTES:
            raise ValueError("more than a pack may hold")
        if (m["overture_release"], m["cip_build"]) != builds([f["path"] for f in files.values()]):
            raise ValueError("its builds")
        if set(m["sources"]) != {f["source"] for f in files.values()} or not all(v["licence"] and v["name"] for v in m["sources"].values()):
            raise ValueError("its sources")
        for name, text in {"ATTRIBUTION.txt": attribution(m).encode(), **texts(m)}.items():
            with z.open(name) as r:
                if r.read(len(text) + 1) != text:
                    raise ValueError(f"{name} is not what its manifest asks for")
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError, OSError, *BROKEN) as e:
        raise Refused(f"not a pack this worldlab can trust: {type(e).__name__}: {e}") from None
    return m


def unpack(path, cache):
    """The pack's files into the empty folder `cache`, all of them checked. -> its manifest."""
    try:
        z = zipfile.ZipFile(path)
    except (OSError, ValueError, *BROKEN) as e:
        raise Refused(f"{path}: {e}") from None
    with z:
        if any(i.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) for i in z.infolist()):
            raise Refused("the pack is packed in a way worldlab does not write")
        m = manifest_of(z)
        want = {"files/" + f["path"]: f for f in m["files"]}
        names = [i.filename for i in z.infolist()]
        if sorted(names) != sorted([*want, *FIXED, *texts(m)]):
            raise Refused("the pack holds other files than its manifest says")
        for name, f in want.items():
            info = z.getinfo(name)
            if info.file_size != f["bytes"]:
                raise Refused(f"{f['path']}: not the size the manifest says")
            try:
                with z.open(info) as r:
                    data = r.read(f["bytes"] + 1)
            except (OSError, ValueError, *BROKEN) as e:
                raise Refused(f"{f['path']}: {e}") from None
            if len(data) != f["bytes"] or hashlib.sha256(data).hexdigest() != f["sha256"]:
                raise Refused(f"{f['path']}: not the file the manifest says")
            if name.endswith(".gz") and not _gz_fits(data):
                raise Refused(f"{f['path']}: larger than a pack may hold, or damaged")
            to = os.path.join(cache, *f["path"].split("/"))
            os.makedirs(os.path.dirname(to), exist_ok=True)
            with open(to, "wb") as w:
                w.write(_fresh(f["path"], data, want))
    return m


MOST_MEMBERS = 64       # gzip members in one file (a download has one; each more copies what is left of the file)


def _gz_fits(data):
    """Does this gzip file unpack to no more than MOST_FILE, from no more than MOST_MEMBERS members? (the server unpacks
    it without asking)"""
    n = members = 0
    try:
        while data:
            members += 1
            if members > MOST_MEMBERS:
                return False
            d = zlib.decompressobj(31)
            while not d.eof:
                got = d.decompress(data, 1 << 20)
                n, data = n + len(got), d.unconsumed_tail
                if n > MOST_FILE or not (got or data or d.eof):
                    return False
            data = d.unused_data
    except zlib.error:
        return False
    return True


def _fresh(path, data, names):
    """A file as it is laid down. The server asks some of them anew when they are old, by the file's time (now: they are
    new files) or by a date inside: that is set to now."""
    if path.endswith("/pinned"):
        text = data.decode("latin-1")
        if not PINNED.fullmatch(text):
            raise Refused(f"{path}: not what the server writes")
        return "\n".join([*text.split("\n")[:2], f"{time.time()}", ""]).encode()
    if not path.endswith(".json"):
        return data
    try:
        doc = json.loads(data)
        plain = _plain(doc)
    except (ValueError, RecursionError):
        raise Refused(f"{path}: not JSON") from None
    if not plain:
        raise Refused(f"{path}: names a path outside the pack")
    if path == "airports/ourairports/current.json":
        # (its folder is joined to a path where a pickle is looked for: airports.py)
        if not isinstance(doc, dict) or f"files/airports/ourairports/{doc.get('gen')}/airports.csv" not in names:
            raise Refused(f"{path}: names a folder that is not in the pack")
        return json.dumps({**doc, "checked": time.time(), "attempt": time.time(), "error": None}).encode()
    return data


# --- a capture from it ------------------------------------------------------------------------------------------------------
class NoNetwork(threading.Thread):
    """The proxy the server is given: it writes down every request that would have left the computer, and refuses it."""

    def __init__(self):
        super().__init__(daemon=True)
        self.asked = []
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.listener.getsockname()[1]}"
        self.start()

    def run(self):
        while True:
            try:
                c, _ = self.listener.accept()
            except OSError:         # (closed)
                return
            with c:
                c.settimeout(2.0)
                try:
                    line = c.recv(2048).split(b"\r\n", 1)[0].decode("latin-1")
                    self.asked.append(line.split("?", 1)[0][:200])
                    c.sendall(b"HTTP/1.1 403 offline\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                except OSError:
                    self.asked.append("?")

    def env(self):
        return {**{k: self.url for n in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY") for k in (n, n.lower())},
                "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"}

    def close(self):
        self.listener.close()


def _remove(folder):
    """Workers may still hold files open for a moment (Windows)."""
    for _ in range(20):
        shutil.rmtree(folder, ignore_errors=True)
        if not os.path.exists(folder):
            return
        time.sleep(0.5)
    print(f"{folder} could not be removed: delete it by hand", file=sys.stderr)


def _box(lat, lon, km):
    dlat = km / 111.32
    dlon = dlat / max(0.05, math.cos(math.radians(lat)))
    return lat - dlat, lon - dlon, lat + dlat, lon + dlon


def pins(release, build):
    return {"BNGE_OVERTURE_RELEASE": release, "BNE_V2_CIP_BUILD": build}


def decode(cache, m, server_dir, env):
    """The rasters of the cells round the place, decoded into the cache by the server's own code (DECODE). -> how many."""
    box = _box(m["lat"], m["lon"], m["radius_km"])
    r = subprocess.run([sys.executable, *(["-P"] if sys.version_info >= (3, 11) else []), "-c", DECODE, server_dir, cache, *(repr(v) for v in box)], capture_output=True, text=True,
                       env={**os.environ, **env}, timeout=600)
    if r.returncode or not r.stdout.strip().isdigit():
        raise Refused(f"the pack's map data could not be decoded: {r.stderr.strip()[-400:]}")
    return int(r.stdout)


def _args(a, out, cache, lat, lon, radius_km, **kw):
    """The arguments of a capture for a pack, the user's own after the fixed ones."""
    given = {k: getattr(a, k, None) or [] for k in ("setting", "env", "extra")}
    out = {"lat": lat, "lon": lon, "out": out, "cache": cache, "force": False, "rebuild": False, "offline": False, "revamped_roads": False,
           "small": False, "steady": True, "quick": False, "timeout": 900.0, "stop_after": None, "drive_s": 0.0, "drive_at": None,
           "heading": 0.0, "speed": 20.0, "server_dir": capturemod.SERVER, "own_env": {},
           **{k: v for k, v in vars(a).items() if k in ("timeout", "server_dir", "force", "stop_after", "drive_s", "drive_at", "heading",
                                                        "speed", "small", "revamped_roads", "rebuild", "settle_after_drive")}, **kw}
    mode = next((s.partition("=")[2] for s in reversed(given["setting"]) if s.startswith("viewDistanceMode=")), "fixed")
    km = {"viewDistanceKm": radius_km} if mode == "fixed" else {}
    out["setting"] = [f"{k}={json.dumps(v).strip(chr(34))}" for k, v in {**SETTINGS, **km}.items()] + given["setting"]
    out["env"] = [f"{k}={v}" for k, v in ENV.items()] + given["env"]
    out["extra"] = [*EXTRA, *given["extra"]]
    return types.SimpleNamespace(**out)


def capture(a):
    """capture --pack: the place of the pack, from a new cache that holds nothing but the pack, with no network."""
    if a.cache != capturemod.DEFAULT_CACHE:
        raise SystemExit("--pack: it brings its own cache (no --cache)")
    a.out = os.path.abspath(os.path.expanduser(a.out))
    capturemod.check_folders(a.cache, a.out, a.force, clear=False)          # (capture() clears it, once all this is checked)
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    cache = tempfile.mkdtemp(prefix="wl-", dir=os.path.dirname(a.out))
    net = NoNetwork()
    try:
        m = unpack(a.pack, cache)
        if a.lat is not None and (a.lat, a.lon) != (m["lat"], m["lon"]):
            raise SystemExit(f"--pack: it is of {m['lat']} {m['lon']}")
        own = {**net.env(), **pins(m["overture_release"], m["cip_build"])}
        decode(cache, m, os.path.abspath(a.server_dir), own)
        b = _args(a, a.out, cache, m["lat"], m["lon"], m["radius_km"], offline=True, own_env=own)
        meta = capturemod.capture(b)
        meta["pack"] = {"file": os.path.basename(a.pack), "sha256": sha256(a.pack), "asked": net.asked[:50], "asked_total": len(net.asked)}
        capturemod.write_meta(a.out, meta)
        return meta
    finally:
        net.close()
        _remove(cache)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while b := f.read(1 << 20):
            h.update(b)
    return h.hexdigest()


# --- making one -------------------------------------------------------------------------------------------------------------
def _online_faults(cap):
    """Why an online capture is not good enough to make a pack of."""
    out, hosts = [], collections.Counter()
    if not cap.meta.get("settled"):
        out.append(f"it did not settle ({cap.meta.get('error') or 'raise --timeout'})")
    for r in checks.trace(cap):
        if r.get("ev") == "netfault" and r.get("fault") and r.get("stage") == "logical" and r.get("err") != "Offline":
            hosts[r.get("host")] += 1
        elif r.get("ev") == "net" and r.get("host") == "tiles.mapterhorn.com":      # (heights kept in memory only: dem.py)
            hosts["tiles.mapterhorn.com (standing in for the elevation archives)"] += 1
    if lost := checks.trace_lost(cap):
        out.append(f"its job trace is not whole ({lost})")
    if hosts:
        out.append("downloads failed: " + ", ".join(f"{h} ({n})" for h, n in hosts.most_common()))
    return out          # (road plans short of data: a first visit has them, decode())


def make(a, say=print):
    """worldlab pack: capture the place online until its raw files are all there, write the pack, prove it with two
    captures without a network that give the world of the online one. -> what was made."""
    out = os.path.abspath(os.path.expanduser(a.out))
    if os.path.exists(out):
        raise SystemExit(f"--out: {out} is there already")
    if not (-85 <= a.lat <= 85 and -180 <= a.lon <= 180 and 1 <= a.radius <= MOST_KM):
        raise SystemExit(f"a place on the map, and a --radius of 1 to {MOST_KM} km")
    if capturemod.SERVER not in sys.path:
        sys.path.insert(0, capturemod.SERVER)
    import mapcells
    import overture
    try:
        mapcells.cells_for_bbox(*_box(a.lat, a.lon, a.radius))
    except ValueError as e:
        raise SystemExit(f"a smaller --radius: {e}") from None
    git = capturemod.git_state(capturemod.SERVER, ("server", "native", "mod", "start.py", "tools/worldlab", "docs/licenses"))
    if not git["commit"] or git["dirty"]:
        raise SystemExit("a pack names the code it was made and proved with: commit the changes in server/, native/, mod/, tools/worldlab/ and docs/licenses/ first")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    if a.keep:
        a.keep = os.path.abspath(os.path.expanduser(a.keep))
        if os.path.isdir(a.keep) and os.listdir(a.keep):
            raise SystemExit(f"--keep: {a.keep} is not empty")
        os.makedirs(a.keep, exist_ok=True)
    work = a.keep or tempfile.mkdtemp(prefix="wl-", dir=os.path.dirname(out))
    part = os.path.join(work, "pack.zip")
    try:
        files, cache = {}, None
        for n in range(1, 5):               # the first run can leave out what it could do without; the next has all it left
            new = tempfile.mkdtemp(prefix=f"c{n}-", dir=work)
            for p in files:
                os.makedirs(os.path.dirname(os.path.join(new, p)), exist_ok=True)
                shutil.copy2(os.path.join(cache, p), os.path.join(new, p))
            if cache:
                _remove(cache)
            cache, online = new, os.path.join(work, f"online{n}")
            own = {}
            if files:           # (the same builds again, and what is there already as a capture from the pack has it)
                own = pins(*builds(files))
                decode(cache, {"lat": a.lat, "lon": a.lon, "radius_km": a.radius}, capturemod.SERVER, own)
            say(f"online capture {n} ...")
            capturemod.capture(_args(a, online, cache, a.lat, a.lon, a.radius, own_env=own))
            cap = scenemod.Capture(online)
            why = _online_faults(cap)
            if why:
                raise Refused(f"no pack made: the online capture {n} is not whole: " + "; ".join(why))
            before, files = set(files), select(cache)
            data = cell_data(cache, files)          # (refused now, not after the other captures)
            if n > 1 and set(files) == before:
                break
        else:
            raise Refused("no pack made: each of 4 online captures still downloaded something new")
        release, build = builds(files)
        write(part, cache, files, {"lat": a.lat, "lon": a.lon, "radius_km": a.radius, "made": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                   "server": git, "overture_release": release, "cip_build": build, "cell_data": data,
                                   "overture": overture.THEME_LICENCES})
        runs = [cap]
        for n in (1, 2):
            say(f"capture {n} without a network ...")
            b = types.SimpleNamespace(**{**vars(a), "pack": part, "out": os.path.join(work, f"offline{n}"), "cache": capturemod.DEFAULT_CACHE, "force": False,
                                         "server_dir": capturemod.SERVER})
            capture(b)
            runs.append(scenemod.Capture(b.out))
            bad = checks.run(runs[-1], only=["pack"])
            if bad:
                raise Refused("no pack made: a capture from it was not whole:\n" + checks.text(bad))
        for what, x, y in (("the online world and the one from the pack", runs[0], runs[1]), ("two captures from the pack", runs[1], runs[2])):
            d = report.differences(x, y)
            if d:
                raise Refused(f"no pack made: {what} are not the same: {'; '.join(d)}")
        shutil.move(part, out)
    finally:
        if not a.keep:
            _remove(work)
        else:
            for d in glob.glob(os.path.join(glob.escape(work), "c[0-9]-*")):
                _remove(d)
    return {"pack": out, "bytes": os.path.getsize(out), "sha256": sha256(out), "files": len(files), "overture_release": release, "cip_build": build,
            "sources": sorted(set(files.values())), "cell_data": data,
            "before_you_publish": before_publishing(files, data)}
