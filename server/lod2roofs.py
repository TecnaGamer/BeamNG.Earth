"""Measured roofs: the shape and height of each building from open national and state LoD2 building models.

Overture and OSM rarely know a building's roof, so buildings.plan predicts it. Where a country publishes its buildings
as LoD2 models, tools/build_lod2_roofs.py reads them once and keeps one small record per building: where it stands, the
roof shape as an AdV roofType code (read from the model, or from the roof faces by tools/lod2_classify.py where the
model has none), the measured height, the height of the roof itself and (from BUILD_REV on) the way its ridge runs. The
records are served as shards of a z10 tile (~25 km), a folder per country and in it one per revision of the shards,
<PAGES>/<folder>/r<rev>/<x>/<y>.npz (SOURCES, namespace()), and fetched like the other shards of BeamNG.Earth-data
(railtags.py). Nothing is parsed while playing.

Which shards a country reads is decided here, in SOURCES (Country.rev), not by what the site has:
- rev 1, the shards published before the revisions: the country's folder itself (<folder>/<x>/<y>.npz), without a
  ridge. They are read, kept and drawn exactly as they were (tests/test_lod2roofs_today.py), and named in the building
  tiles' key by the folder alone. A country stays on them until its new shards are published and checked
  (tools/check_lod2_shards.py) and its rev is raised; each country moves on its own.
- BUILD_REV, what tools/build_lod2_roofs.py makes now: with the ridge, and "mixed" / "other" roofs read from their faces.
  Shards of another content (a new column, another classification) get another revision, so the disk cache, the shards in
  memory and the building tiles (identity(): MapData.versions(buildings=True)) of one never mix with another's.

A revision's manifest is decided once for the server run, as the weekly datasets' are (pagesdata.Manifest's session,
MapData.freeze_manifests), and its build ("built", or "none": a first run offline) is in the building tiles' key next to
the revision (identity()), and in the path its shards and its 404s are kept under. Shards of a build are read from that
build alone (pagesdata.Manifest.fetch: its own "data" folder, or Pages while Pages serves it; else pagesdata.OtherBuild,
not had in this run): a later build that adds a state changes the shards along its borders too. Without a manifest a run
has no measured roofs of that country, keys its tiles "@none" and builds them again when it has one.

A record joins the footprint it stands in, so the footprints stay the map's. What the map says itself wins: a mapped
roof:shape or height is kept; a machine-learned height is not a mapped one and gives way to the survey's (OVER_GUESS).
A shard may also carry the roof's colour (`rgb`, from an aerial photo: New Zealand's): it fills
roof_color, and for a pitched roof roof_material (roof_material()), where the map has neither.
Outside the countries' boxes, where a shard is missing, or offline: no records, today's predicted roofs. The sources and
their licences are in CREDITS.md; each country's credit shows near its shards.

  BNE_LOD2_ROOFS=off   no measured roofs
  BNE_LOD2_DIR         a local folder instead of the site (testing a build before it is published): each country's
                       <dir>/<folder>/r<BUILD_REV>/<x>/<y>.npz when that folder is there, else <dir>/<folder>/<x>/<y>.npz;
                       nothing is fetched then
"""
import colorsys
import io
import logging
import math
import os
import re
import threading
import time
import zipfile
from collections import namedtuple

import numpy as np
import dmath

import netfetch
import pagesdata
import railtags
from polygon import Path

log = logging.getLogger("earthd.lod2roofs")

ON = os.environ.get("BNE_LOD2_ROOFS", "on") != "off"
ZOOM = 10
RETRY_S = 3600                  # unreachable: asked again after this long
CELL_M = 32.0                   # the grid a tile's records are looked up in
NO_RIDGE = 255                  # a shard's ridge for none (a flat roof, a pyramid: tools/build_lod2_roofs.RIDGED)
# Several records in one footprint (a terrace, a farmhouse and its barn under one map outline): the tallest names the
# building, its ridge only when every record's ridge runs within this of it (degrees). A cross wing's or a barn's
# ridge would turn the whole outline's roof.
RIDGE_AGREE_DEG = 30.0

# A country's shards: its folder on the site (and in the cache), the box nothing outside of asks for one (south, west,
# north, east), its credit (credits.FEATURES) and the revision of its shards this code reads (namespace()). A folder per
# country: each is built and published on its own, and the z10 tiles on a border (Basel, Konstanz) hold each country's
# records in its own shard.
# To switch a country to its new shards: publish them as <folder>/r<BUILD_REV>/ first (shards, then the manifest), then
# set its rev to BUILD_REV here. The other way round its tiles would be built with predicted roofs meanwhile.
BUILD_REV = 3                   # what tools/build_lod2_roofs.py makes (its REV; 2 was never published)
# steel: the roof_material word of a steel roof there ("corrugated_iron": New Zealand's painted corrugated sheet; else "metal")
Country = namedtuple("Country", "key folder box credit rev steel", defaults=("metal",))
SOURCES = (
    Country("de", "lod2", (47.2, 5.8, 55.1, 15.1), "roof:lod2-de", 3),              # the German states (AdV): r3, 2027-01-01
    Country("ch", "lod2-ch", (45.8, 5.9, 47.85, 10.55), "roof:lod2-ch", 1),        # swissBUILDINGS3D: CH and Liechtenstein
    Country("ee", "lod2-ee", (57.45, 21.6, 59.85, 28.25), "roof:lod2-ee", 1),      # Estonia
    Country("wien", "lod2-wien", (48.11, 16.17, 48.33, 16.58), "roof:lod2-wien", 1),   # Vienna (the city's roof model)
)
# Countries whose shards are not published: not asked for, so nothing is requested, keyed or credited there. Once the data
# site has them, move the country into SOURCES (its tiles' key then names its folder: built again with the roofs).
UNPUBLISHED = (
    # New Zealand: roofs and heights measured from LINZ's 1 m lidar surface and terrain models, with photo colours
    Country("nz", "lod2-nz", (-47.5, 166.3, -34.3, 178.7), "roof:lidar-nz", 1, "corrugated_iron"),
)
if os.environ.get("BNE_LOD2_DIR"):      # (a local folder's shards: testing a build before it is published)
    SOURCES += UNPUBLISHED
# The countries whose surveyed height replaces a machine-learned one (_guessed). Not Switzerland's: its records' walls come
# out at 5.2 m a storey on two-storey houses (Winterthur; Freising 3.1, Vienna 3.0), about 4 m too tall a house.
OVER_GUESS = {"de", "ee", "wien"}
BOX = SOURCES[0].box            # (Germany's: kept for callers that ask for it)
# AdV roofType -> roof:shape. 5000 (mixed), 9999 (other) and an empty code say nothing about the shape: predicted, with
# the measured roof height as its rise (roof_survey: buildings.plan).
SHAPES = {1000: "flat", 2100: "skillion", 2200: "skillion", 3100: "gabled", 3200: "hipped", 3300: "half-hipped",
          3400: "mansard", 3500: "pyramidal", 3600: "pyramidal", 3700: "dome", 3800: "skillion", 3900: "round",
          4000: "pyramidal"}
# A record's height is its highest point, its roof height that less its lowest eaves. A flat roof with more than this
# between them (m) is several levels under one outline (0.6 % of Germany's flat records, 1.8 % of Vienna's, none of
# Switzerland's): drawn to the middle of them, not the whole outline to the highest. Against OSM's storeys on such
# buildings (Luebeck, Stuttgart, the Rhine, Vienna; 2027-01-01) the highest point is 3 to 4 m too tall at the median, the
# lowest eaves 3 m too low, the middle 0.2 m off. A lift housing or a parapet (up to 3 m) changes nothing.
LEVELS_M = 3.0


TILE_MARGIN_M = 100.0       # m round a tile's box its measured roofs are read from (Source.tile)
KEY_MARGIN_M = 50.0         # m more for its key (tile_versions): a geotile's content reaches a little past its box


def namespace(c, local=None):
    """A country's shards of the revision read: its folder on the site and in the cache ("lod2/r3"), rev 1 the folder
    itself ("lod2"). local: in that local folder (BNE_LOD2_DIR), BUILD_REV's when it is there, else today's."""
    new = f"{c.folder}/r{BUILD_REV}"
    if local:
        return new if os.path.isdir(os.path.join(local, *new.split("/"))) else c.folder
    return c.folder if c.rev == 1 else f"{c.folder}/r{int(c.rev)}"


def revised(ns):
    """Is a namespace a revision's (its shards with a ridge, bound to its manifest's build), not a rev 1 folder?"""
    return "/" in ns


def identity(md):
    """The building tiles' key for the measured roofs of map data md: "off" (none), else each country's namespace, a
    revision's with the run's build of it: "lod2/r3@2027-01-10" ("@none": no manifest this run, no measured roofs from
    it), "lod2-ch" for a country still on its rev 1 folder; for a local folder's shards (BNE_LOD2_DIR) "local:" and the
    namespaces. A new revision or build builds the building tiles again; tiles built with another's roofs, or without
    them, are never served (the reviews of PR #1577, 2026-12-01 and 2026-12-02)."""
    src = getattr(md, "lod2_roofs", None)
    if not ON or src is None:
        return "off"
    if getattr(src, "local", None):
        return "local:" + ",".join(namespace(c, src.local) for c in SOURCES)
    names = [namespace(c) for c in SOURCES]
    return ",".join(f"{ns}@{src.build(ns) or 'none'}" if revised(ns) else ns for ns in names)


def tile_versions(versions, frame, box):
    """The map data's versions (MapData.versions(buildings=True)) as a building tile with the frame-local box (x0, y0,
    x1, y1) is keyed: its "lod2" (identity) with the countries whose box the tile's roofs are asked in (Source.tile)
    alone, none of it away from all of them. A new build of Estonia's shards built the building tiles of the whole
    world again (the automated review of PR #1577, 2026-12-22). Both sides of the geotile key go through here
    (blockworker._geo_content_key: a road process's and the server's). Versions without "lod2", or none: as they are."""
    if not isinstance(versions, dict) or "lod2" not in versions:
        return versions
    s, w, n, e = _reach(frame, *box[:4], TILE_MARGIN_M + KEY_MARGIN_M)
    near = [c for c in SOURCES if tiles_over(s, w, n, e, c.box)]
    out = {k: v for k, v in versions.items() if k != "lod2"}
    if near:
        ident = versions["lod2"]
        head, names = ("local:", ident[len("local:"):]) if ident.startswith("local:") else ("", ident)
        mine = {c.folder for c in near}
        out["lod2"] = ident if ident == "off" else head + ",".join(
            p for p in names.split(",") if p.split("@")[0].split("/")[0] in mine)
    return out


def _reach(frame, x0, y0, x1, y1, m):
    """(south, west, north, east) of a frame-local box grown by m metres."""
    lats, lons, _ = frame.enu_to_geodetic(np.array([x0 - m, x1 + m, x0 - m, x1 + m]),
                                          np.array([y0 - m, y0 - m, y1 + m, y1 + m]), 0.0)
    return float(np.min(lats)), float(np.min(lons)), float(np.max(lats)), float(np.max(lons))


def tile_of(lat, lon, zoom=ZOOM):
    """(x, y) of the web-mercator tile at lat, lon."""
    n = 1 << zoom
    r = math.radians(lat)
    return int((lon + 180.0) / 360.0 * n), int((1.0 - dmath.asinh(dmath.tan(r)) / math.pi) / 2.0 * n)


def tiles_over(south, west, north, east, box=BOX):
    """[(x, y)] of the z10 tiles over a box, none outside box (Germany's by default)."""
    s, w, n, e = max(south, box[0]), max(west, box[1]), min(north, box[2]), min(east, box[3])
    if s > n or w > e:
        return []
    x0, y0 = tile_of(n, w)
    x1, y1 = tile_of(s, e)
    return [(x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]


def local_dir():
    return os.environ.get("BNE_LOD2_DIR") or None


def credited_near(cache_dir, lat, lon, near_m, local=None):
    """The credits (credits.FEATURES ids) of the countries whose measured roof shards with records are on this
    computer for the z10 tiles within near_m of lat, lon (the LoD2 licences ask for attribution); an empty set: none.
    On-disk shards only, never a download (the road tiles are built in the workers, which share the cache)."""
    local = local or local_dir()
    if not ON or not (cache_dir or local):
        return set()
    dlat = near_m / 110540.0
    dlon = near_m / (111320.0 * max(0.1, dmath.cos(math.radians(lat))))
    got = set()
    for c in SOURCES:
        for x, y in tiles_over(lat - dlat, lon - dlon, lat + dlat, lon + dlon, c.box):
            ns = namespace(c, local)
            if local:
                paths = [os.path.join(local, *ns.split("/"), str(x), f"{y}.npz")]
            else:
                paths = [os.path.join(d, f"{x}_{y}.npz") for d in _kept_dirs(cache_dir, ns)]
            if any(_has_bytes(p) for p in paths):
                got.add(c.credit)
                break
    return got


def _has_bytes(path):
    try:
        return os.path.getsize(path) > 0
    except OSError:
        return False


def _shard_dir(cache_dir, ns, built=None):
    """The folder of the disk cache a namespace's shards are kept in: a revision's per build of it (as
    railtags.Shards.shard does), a rev 1 folder's as they always were."""
    d = os.path.join(cache_dir, "pagesdata", *ns.split("/"))
    return os.path.join(d, re.sub(r"[^0-9A-Za-z]+", "_", str(built))) if revised(ns) else d


def _kept_dirs(cache_dir, ns):
    """Every folder of the disk cache with shards of a namespace (a revision's: one per build had)."""
    if not revised(ns):
        return [_shard_dir(cache_dir, ns)]
    try:
        with os.scandir(os.path.join(cache_dir, "pagesdata", *ns.split("/"))) as it:
            return sorted(e.path for e in it if e.is_dir())
    except OSError:
        return []


MISS_TTL_S = 7 * 86400     # s: a shard the site did not have (404) asked again after this


class Source:
    """The shards of every country: each fetched once, kept on disk, and held in memory for the tiles around it (or
    read from the local folder, BNE_LOD2_DIR)."""

    def __init__(self, cache_dir, fetcher, local=None):
        self.cache_dir = cache_dir
        self.local = local or local_dir()
        self.fetcher = fetcher
        self.lock = threading.Lock()
        self.shards = {}            # (namespace, x, y) -> decode()'s arrays, or {} none there
        self.down_at = 0.0
        self.sites = {}             # namespace -> railtags.Shards: its manifest (pinned, refreshed daily), its "data" host

    def _site(self, ns):
        with self.lock:
            s = self.sites.get(ns)
            if s is None:
                s = self.sites[ns] = railtags.Shards(self.cache_dir, self.fetcher, ns)
                if revised(ns):
                    # (no manifest this run is "@none" in the building tiles' key, identity: not a fault, osmyears' way)
                    s.manifest.fault_none = False
                else:
                    # (rev 1's shards are kept without a build and none is in a tile's key: Pages' files whatever build
                    # it has, as before; not the weekly datasets' build check, which would only drop roofs)
                    s.manifest.any_build = True
            return s

    def build(self, ns):
        """The run's build of a revision's namespace (its manifest's "built"), None: no manifest this run (offline on a
        first run). Decided once for the run in every process (pagesdata.Manifest's session; the main process decides it
        before its workers start, MapData.freeze_manifests); without a fetcher, the pin on disk."""
        m = self._site(ns).manifest
        return m.build() if self.fetcher is not None else m.known()

    def shard(self, x, y, ns=None):
        """The decoded shard of z10 tile (x, y) of namespace ns (namespace(): Germany's by default), {} none."""
        ns = ns or namespace(SOURCES[0], self.local)
        with self.lock:
            got = self.shards.get((ns, x, y))
        if got is not None:
            return got
        if self.local:
            try:
                with open(os.path.join(self.local, *ns.split("/"), str(x), f"{y}.npz"), "rb") as fh:
                    body = fh.read()
            except OSError:
                body = b""
        else:
            built = self.build(ns) if revised(ns) else None
            # (a revision without a manifest this run: none, as its "@none" in the building tiles' key says)
            body = b"" if revised(ns) and built is None else self._fetched(x, y, ns, built)
            if body is None:
                return {}
        got = decode(body, revised(ns))
        with self.lock:
            self.shards[(ns, x, y)] = got
        return got

    def _fetched(self, x, y, ns, built=None):
        """The shard's bytes from the disk cache or the site (b"": the site has none), None: not had now. ns: the
        namespace the shard is asked for under; built: the run's build of a revision's (None: rev 1's folder)."""
        d = _shard_dir(self.cache_dir, ns, built) if self.cache_dir else None
        path = os.path.join(d, f"{x}_{y}.npz") if d else None
        stale_miss = False
        if path and os.path.exists(path):
            try:
                # (a shard the site didn't have, kept as an empty file, is asked again after MISS_TTL_S: before the
                # shards were published every tile answered 404, and kept for good the roofs never came)
                stale_miss = os.path.getsize(path) == 0 and time.time() - os.path.getmtime(path) > MISS_TTL_S
                if not stale_miss:
                    with open(path, "rb") as fh:
                        return fh.read()
            except OSError:
                pass
        # (a "none there" answer past MISS_TTL_S stays the answer while the site cannot be asked: stale-if-error, its
        # failure faults no build, netfetch.stale_ok)
        if self.fetcher is None or time.time() - self.down_at < RETRY_S:
            if built is not None and self.fetcher is not None and not stale_miss:
                # (the first failure faulted through FetchError; every shard asked within RETRY_S of it is none
                # as well, and a tile built from it would keep its predicted roofs under "@<built>" for good: the
                # review of PR #1577, 2026-12-02. A later visit builds it with them, as osmyears does in DOWN_S)
                import revisit
                revisit.fault()
            return b"" if stale_miss else None
        try:
            # (the folder's manifest names the host of its shards, data_url: R2 behind the CDN; none had (offline,
            # an old manifest): Pages, as before)
            site = self._site(ns)
            with netfetch.stale_ok(stale_miss):
                site.version()
                body = site.get(f"{x}/{y}.npz")
        except netfetch.NotFound:
            body = b""
        except pagesdata.OtherBuild as e:
            # (the site has moved on to another build of the revision: not this run's shard, and it faulted the tile
            # being built. The site is up: the other countries' shards are still asked)
            log.debug("lod2 shard %s %s %s: %s", ns, x, y, e)
            return b"" if stale_miss else None
        except Exception as e:      # (offline, or not published: the predicted roofs)
            log.debug("lod2 shard %s %s %s: %s: %s", ns, x, y, type(e).__name__, e)
            self.down_at = time.time()
            return b"" if stale_miss else None
        if path:
            os.makedirs(d, exist_ok=True)
            pagesdata.write_atomic(path, body)      # (a name of this process and thread's own)
        return body

    def tile(self, frame, x0, y0, x1, y1):
        """The Records of an anchor-frame box, or None when there are none: a tile outside every country's box costs
        nothing."""
        if not ON:
            return None
        m = TILE_MARGIN_M
        s, w, n, e = _reach(frame, x0, y0, x1, y1, m)
        got = [(self.shard(x, y, namespace(c, self.local)), c.key in OVER_GUESS, c.steel)
               for c in SOURCES for x, y in tiles_over(s, w, n, e, c.box)]
        shards = [dict(sh, over_guess=over, steel=steel) for sh, over, steel in got if sh]
        if not shards:
            return None
        return Records(frame, shards, x0 - m, y0 - m, x1 + m, y1 + m)


def decode(body, ridged=True):
    """The arrays of a shard's bytes ({} empty or unreadable). ridged: a revision's shard, which has each roof's ridge
    (True), or a rev 1 one, which has none."""
    if not body:
        return {}
    try:
        with np.load(io.BytesIO(body), allow_pickle=False) as z:
            out = {"lat": z["lat"].astype(np.float64) / 1e6, "lon": z["lon"].astype(np.float64) / 1e6,
                   "code": z["code"].astype(np.int32), "height": z["height"].astype(np.float32) / 10.0,
                   "roof": z["roof"].astype(np.float32) / 10.0, "ridged": bool(ridged)}
            if ridged:
                # the ridge's azimuth (whole degrees 0..179 from true north, NO_RIDGE none). Every shard of a revision
                # has it: one without it is not of that revision (KeyError: unreadable, none), never read as roofs
                # without a ridge (the review of PR #1577, 2026-12-01)
                r = z["ridge"].astype(np.float32)
                out["ridge"] = np.where(r < 180, r, np.nan).astype(np.float32)
            else:
                out["ridge"] = np.full(len(out["lat"]), np.nan, np.float32)
            if "rgb" in z.files:        # (the roof's colour from an aerial photo, uint8 n x 3; 0 0 0: not known; optional)
                c = z["rgb"].astype(np.float32)
                if c.shape != (len(out["lat"]), 3):
                    raise ValueError(f"rgb is {c.shape}, not {(len(out['lat']), 3)}")
                known = c.any(axis=1)
                c = c / 255.0
                c[~known] = np.nan
                out["rgb"] = c
            return out
    except (OSError, ValueError, KeyError, EOFError, zipfile.BadZipFile) as e:   # (EOFError: empty, BadZipFile: cut short)
        log.warning("lod2 shard unreadable: %s", e)
        return {}


class Records:
    """A tile's records in its frame, found by the footprint they stand in."""

    def __init__(self, frame, shards, x0, y0, x1, y1):
        e, n, code, height, roof, ridge, over, ridged, pos, rgb, steel = [], [], [], [], [], [], [], [], [], [], []
        for s in shards:
            k = (s["lat"] > -90.0)
            ee, nn, _ = frame.geodetic_to_enu(s["lat"][k], s["lon"][k], 0.0)
            keep = (ee >= x0) & (ee < x1) & (nn >= y0) & (nn < y1)
            e.append(ee[keep])
            n.append(nn[keep])
            code.append(s["code"][k][keep])
            height.append(s["height"][k][keep])
            roof.append(s["roof"][k][keep])
            ridge.append(s["ridge"][k][keep])
            over.append(np.full(int(keep.sum()), bool(s.get("over_guess"))))
            ridged.append(np.full(int(keep.sum()), bool(s["ridged"])))
            pos.append(np.stack([s["lat"][k][keep], s["lon"][k][keep]], 1))
            rgb.append(s["rgb"][k][keep] if "rgb" in s else np.full((int(keep.sum()), 3), np.nan, np.float32))
            steel.append(np.full(int(keep.sum()), s.get("steel", "metal"), dtype=object))
        self.e, self.n = np.concatenate(e), np.concatenate(n)
        self.code, self.height, self.roof = np.concatenate(code), np.concatenate(height), np.concatenate(roof)
        self.ridge = np.concatenate(ridge)
        self.over_guess = np.concatenate(over)
        self.ridged, self.pos = np.concatenate(ridged), np.concatenate(pos)
        self.rgb = np.concatenate(rgb)
        self.steel = np.concatenate(steel)
        self.grid = {}
        for i, key in enumerate(zip((self.e // CELL_M).astype(np.int64).tolist(),
                                    (self.n // CELL_M).astype(np.int64).tolist())):
            self.grid.setdefault(key, []).append(i)

    def near(self, e, n):
        """Indices of the records in the cells of the box of a ring."""
        out = []
        for gx in range(int(e.min() // CELL_M), int(e.max() // CELL_M) + 1):
            for gy in range(int(n.min() // CELL_M), int(n.max() // CELL_M) + 1):
                out += self.grid.get((gx, gy), ())
        return out

    def inside(self, e, n):
        """The indices of the records standing in the ring (e, n) (an empty array: none)."""
        idx = self.near(e, n)
        if not idx:
            return np.zeros(0, np.int64)
        ii = np.array(idx)
        return ii[Path(np.stack([e, n], 1)).contains_points(np.stack([self.e[ii], self.n[ii]], 1))]

    def find(self, e, n):
        """The index of the largest-roofed record standing in the ring (e, n), or None. Parts of one building are
        records of their own: the tallest says what the building is."""
        ii = self.inside(e, n)
        return self.tallest(ii) if len(ii) else None

    def tallest(self, ii):
        """The index of the record of ii that says what the building is: the tallest. Among equally tall ones (a
        terrace's are, often) the one with the higher roof, then the lower code, ridge, latitude and longitude: the
        record itself decides, not its place in the shard or in this tile's grid, which differs between two anchors'
        frames and between the near and the far detail of one building. Rev 1 shards keep the first, as they always did
        (their roofs do not change before their country is switched, SOURCES)."""
        h = self.height[ii]
        first = int(ii[np.argmax(h)])
        top = ii[h == self.height[first]]
        if len(top) == 1 or not self.ridged[top].all():
            return first

        def order(i):
            az = float(self.ridge[i])
            return (-float(self.roof[i]), int(self.code[i]), az if np.isfinite(az) else 360.0, *self.pos[i].tolist())
        return int(min(top.tolist(), key=order))

    def ridge_of(self, ii, i):
        """The ridge (degrees 0..180 from true north) record i gives the footprint its records ii stand in, or None:
        it has none, or another record's ridge there runs more than RIDGE_AGREE_DEG off it."""
        az = float(self.ridge[i])
        if not np.isfinite(az):
            return None
        for j in ii:
            other = float(self.ridge[j])
            if np.isfinite(other) and abs((other - az + 90.0) % 180.0 - 90.0) > RIDGE_AGREE_DEG:
                return None
        return az

    def fill(self, at, e, n, lonlat=None):
        """at (a building's attributes) with what the measured record adds; the map's own values stay, but for a
        machine-learned height (_guessed). lonlat: the outline e, n as the map has it ((n, 2) degrees), for the way the
        ridge runs in it (along_outline)."""
        ii = self.inside(e, n)
        if not len(ii):
            return at
        i = self.tallest(ii)
        shape = SHAPES.get(int(self.code[i]))
        mapped = bool(at.get("roof_shape"))
        if shape and not mapped:
            at["roof_shape"] = shape
            if self.roof[i] > 0 and not _known(at.get("roof_height")):
                at["roof_height"] = float(self.roof[i])
        if self.height[i] > 0 and (not _known(at.get("height")) or (self.over_guess[i] and _guessed(at))):
            at["height"] = float(self.height[i])
            if shape == "flat" and at.get("roof_shape") == "flat" and self.roof[i] > LEVELS_M:
                at["height"] = levels_height(at["height"], float(self.roof[i]), at.get("num_floors"))
            if at.get("height_src"):
                at["height_src"] = "lod2"       # (no longer the guess: plan's floors check and twins' rank read it)
        if not shape and not mapped and self.roof[i] > 0 and not _known(at.get("roof_height")) \
                and _known(at.get("height")) and not _guessed(at):
            at["roof_survey"] = float(self.roof[i])     # (a rise without a shape: plan predicts the shape with it)
        az = self.ridge_of(ii, i)
        if az is not None:          # (buildings.ridge_frame: a mapped roof:orientation or roof:direction still wins)
            at["roof_ridge"] = az if lonlat is None else along_outline(az, lonlat)
        c = self.rgb[i]
        if np.isfinite(c).all() and not _text(at.get("roof_color")):
            # the roof's colour in the aerial photo: the map's own colour and material win
            at["roof_color"] = "#%02x%02x%02x" % tuple(int(round(float(v) * 255)) for v in c)
            if not _text(at.get("roof_material")) and at.get("roof_shape") in PITCHED:
                at["roof_material"] = roof_material(c, self.steel[i])
        return at


def levels_height(height, roof, floors=None):
    """The height (m) a flat roof of several levels (LEVELS_M) is drawn with: the middle between its highest point and
    its lowest eaves (height - roof), not under the storeys the map gives it. Pure."""
    import buildings
    body = height - min(roof, height) / 2
    if _known(floors) and floors > 0:
        body = max(body, min(height, float(floors) * buildings.FLOOR_M))
    return body


M_PER_DEG = 111132.0        # m a degree of latitude (along_outline: only the outline's proportions count)
E2 = 0.00669437999014       # WGS84's first eccentricity squared (NIMA TR8350.2, 2000, table 3.3)


def along_outline(az, lonlat):
    """The ridge az (degrees from true north) turned to the nearer axis of its building's outline (degrees 0..180 from
    true north): the outline's own box, measured in metres east and north of its first corner. That needs only the map's
    coordinates, which are the same numbers in every tile that draws the building. Compared in the tile's frame
    (buildings.ridge_frame) a ridge near 45 degrees to the outline came out along it in one anchor's frame and across
    it in another's, or in the far detail's: their norths part by the meridians' convergence (0.7 degrees 40 miles east
    or west of the anchor in Germany), so the roof turned by 90 degrees on the way there (our review of PR #1577,
    2026-12-13). On an axis of the outline it is 45 degrees away from the other answer in any frame."""
    import buildings
    p = np.asarray(lonlat, np.float64)
    if len(p) > 1 and (p[0] == p[-1]).all():
        p = p[:-1]
    lat = math.radians(float(p[0, 1]))
    s = dmath.sin(lat)
    k = dmath.cos(lat) * (1.0 - E2 * s * s) / (1.0 - E2) * M_PER_DEG     # (a degree of longitude, in the same measure)
    try:
        _c, u, _hl, _hw = buildings.oriented_box(np.stack([(p[:, 0] - p[0, 0]) * k, (p[:, 1] - p[0, 1]) * M_PER_DEG], 1))
    except ValueError:
        return az
    a = math.radians(az)
    e, n = dmath.sin(a), dmath.cos(a)
    ux, uy = float(u[0]), float(u[1])
    if abs(e * -uy + n * ux) > abs(e * ux + n * uy):
        ux, uy = -uy, ux
    return math.degrees(dmath.atan2(ux, uy)) % 180.0


def _guessed(at):
    """Whether a building's height on the map is a machine-learned one (Overture merges Microsoft's and Google's onto OSM
    footprints): the surveyed height replaces it, as France's BD TOPO does (bdtopo.py)."""
    import buildings
    return str(at.get("height_src") or "") in buildings.ML_HEIGHT_SOURCES


# the roof shapes a material is chosen for (a flat or unknown roof keeps the generator's material: only its colour is set)
PITCHED = frozenset(("gabled", "hipped", "half-hipped", "skillion", "mansard", "pyramidal", "gambrel"))


def roof_material(rgb, steel="metal"):
    """The roof material a pitched roof of this colour (r, g, b in 0..1) is drawn in: "tile" for terracotta (orange to
    red-brown hues, fairly saturated), else steel (the word of its source: Country.steel; painted steel: grey, green,
    charcoal, red, blue; most roofs of New Zealand, Australia and many other places)."""
    h, s, v = colorsys.rgb_to_hsv(float(rgb[0]), float(rgb[1]), float(rgb[2]))
    return "tile" if 10.0 / 360.0 <= h <= 40.0 / 360.0 and 0.28 <= s <= 0.80 and v >= 0.30 else steel


def _text(v):
    return isinstance(v, str) and bool(v.strip())


def _known(v):
    return v is not None and np.isfinite(v)
