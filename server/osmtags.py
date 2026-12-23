"""OpenStreetMap road tags (lane count, width, sidewalks, speed limit, lighting, smoothness...) for a map cell's
roads, joined to Overture's road segments by their OpenStreetMap way id (the user, 2026-10-22: "map data sources that
have more info about the roads, lane count, road types").

Overture's transportation theme has no lane count (removed in 2024, not back in schema v2.0.0) and few widths, but
98.6 % of its segments come from OpenStreetMap and keep the way id (sources[1].record_id "w<id>@<version>"). OSM US's
Layercake publishes every OSM highway as one GeoParquet file (https://layercake.openstreetmap.us/layers/highways/,
ODbL, ~29 GB, 2,467 row groups, spatially clustered, rebuilt about weekly), with the tags as columns and a bbox struct.
Like overture.py, only what a cell needs is read, through rangeread (netfetch's limits, the block cache), with DuckDB
reading the blocks: the footer once (9 MB), the bbox columns of the row groups whose statistics touch the cell, then
the tag columns of the row groups that hold a matching way. Tagged highways also supply geometry for matching
replaced source way IDs. The tag values are parsed in the query
(lanes must be a whole count, width "7 m" / "23'" -> metres, maxspeed "30 mph" -> km/h).

The file is rewritten in place: a version is pinned by its ETag (the cache directory; every range request carries
If-Match, rangeread.Changed when it moved on), and the next version is taken on the next start (version()).

A layer of its own is not needed: mapdata joins the tags into the roads layer when it decodes a cell (MapData._osm_join,
since roads 10; the cell file is Overture's alone), from the server run's one build of the weekly tag shards
(osmtagshards.py, pagesdata's session), so a road's lanes and width agree in every cell and process of a run, and that
build is in every key made of them (MapData.versions() "osmtags"). This file is read when the run has no shard build
(the decode is then keyed "layercake"), or stands in for a shard that could not be read (a stand-in: nothing kept is
made of it). Unreachable: no tags, the roads use their width guesses (roads.carriageway), as before.
"""
import json
import logging
import os
import zipfile
import re
import threading
import time

import numpy as np
import dnp

import netfetch
import overture
import rangeread
import xproc

log = logging.getLogger("earthd.mapdata")

URL = "https://data.openstreetmap.us/layercake/highways.parquet"
HOST = "data.openstreetmap.us"
VERSION_TTL_S = 7 * 86400       # a pinned version is checked again after this long (the file changes ~weekly)
RETRY_S = 120                   # the source unreachable: asked again after this long, doubling per failure in a row up to VERSION_TTL_S (rangeread.pinned_version); short to start: a host back up must not stay shut out (2026-11-08)
PATH = "osm/highways.parquet"   # (the path DuckDB reads it under)

# The query: OSM way id and the parsed tags (NULL where absent or not understood).
_NUM = r"'^\s*([0-9]+(?:\.[0-9]+)?)'"
COLUMNS = {
    "lanes": "TRY_CAST(regexp_extract(lanes, '^\\s*([0-9]+)\\s*$', 1) AS INTEGER)",
    "width": (f"TRY_CAST(regexp_extract(width, {_NUM}, 1) AS DOUBLE) * "
              "CASE WHEN width LIKE '%ft%' OR width LIKE '%''%' THEN 0.3048 ELSE 1.0 END"),
    "maxspeed": (f"TRY_CAST(regexp_extract(maxspeed, {_NUM}, 1) AS DOUBLE) * "
                 "CASE WHEN maxspeed LIKE '%mph%' THEN 1.609344 ELSE 1.0 END"),
    "sidewalk": "sidewalk",
    "lit": "lit",
    "smoothness": "smoothness",
    "osm_surface": "surface",
    "osm_oneway": "oneway",
    "osm_layer": "TRY_CAST(layer AS INTEGER)",
    # a bridge's kind (bridge=covered, movable, boardwalk...: footbridges.parts' light span only on a plain "yes")
    "osm_bridge": "bridge",
    # for the segments Overture took from a relation (no way id: Samara's Novo-Sadovaya, "r3851280@53", drawn 10 m wide
    # instead of its 6 lanes, the user 2026-10-24): the way of the same name around them (join)
    "name": "name",
    # a road not built yet (GitHub #184: a trunk road under construction, opening 2026-12-31, drawn as a finished road;
    # Overture calls highway=construction "unknown"): only these two values, every other highway NULL
    "osm_highway": "CASE WHEN highway IN ('construction', 'proposed') THEN highway END",
    # a motorway's or trunk's (and their links') class: their current geometry is read to match ways Overture's
    # release still names by an older id (roadlanes.join, PR #471)
    "lane_hw": "CASE WHEN highway IN ('motorway', 'trunk', 'motorway_link', 'trunk_link') THEN highway END",
    "bx0": "bbox.xmin", "by0": "bbox.ymin", "bx1": "bbox.xmax", "by1": "bbox.ymax",
}
TEXT_COLUMNS = {"sidewalk", "lit", "smoothness", "osm_surface", "osm_oneway", "name", "osm_highway", "lane_hw",
                "osm_bridge"}
INT_COLUMNS = {"lanes", "osm_layer"}
GROUPS_FILE = overture.GROUPS_FILE     # the version's parsed row groups (OsmTags._groups)
TABLE_DIR = "rg"        # a row group's decoded ways (OsmTags._table), in the version's folder
TABLE_MEM = 6           # decoded row groups kept in memory (~6 MB each; a place's cells share 3-5)
EXACT32 = {"bx0", "by0", "bx1", "by1", "lanes", "osm_layer"}   # float32 (the file's bbox; small integers)
TABLE_WAIT_S = 60.0     # a row group another process decodes is waited for this long
USED = {"id", "bbox", "lanes", "width", "maxspeed", "sidewalk", "lit", "smoothness", "surface", "oneway", "layer", "name",
        "bridge"}
# the tags that make a way a row (the query's filter): USED but its box, id and bridge=*, read only on a way kept for another
# tag. A bridge-only way kept as a row skipped the same-named way's tags in the join (osmjoin: its id found), changing
# the roads' width and surface where facts and plans are kept by format (the Layercake path's constant "layercake";
# Codex r2 on #1605): the rows are those from before the bridge column
ROW_TAGS = tuple(sorted(USED - {"id", "bbox", "bridge"}))
FLOATS = ("lanes", "width", "maxspeed", "osm_layer")
TEXTS = ("sidewalk", "lit", "smoothness", "osm_surface", "osm_oneway", "osm_highway", "osm_bridge")
# text columns a published tag shard build may lack (built before them: osmtagshards.schema_ok takes it; cell_rows reads
# them as NULL there): osm_bridge (#1605), until the next weekly build has it
OPTIONAL_TEXT = ("osm_bridge",)
GEOMETRY_MARGIN_M = 6.0    # m round a tagged highway's bbox a replaced way's line may reach (roadlanes.join's 6 m)
UNBUILT = ("construction", "proposed")      # osm_highway's values: not drawn (roads.unbuilt)
NAME_MATCH_M = 25.0     # m a segment's middle may lie outside the bbox of the same-named way it takes the tags of
ONEWAY_YES = ("yes", "1", "-1", "true")


# Racetracks (GitHub #143) and bus-only carriageways: Overture's transportation theme has no highway=raceway (Daytona's
# oval and road course, the Nordschleife: nothing) and no highway=busway (the Dutch Zuidtangent). Both come from the
# same Layercake file with their geometry, read only from the row groups that contain one.
RACEWAY_COLUMNS = ("id", "highway", "name", "surface", "width", "lanes", "layer", "bridge", "tunnel", "oneway")


def way_id(record):
    """The OSM way id of an Overture source record ("w1360453999@2" -> 1360453999), else None."""
    m = re.match(r"^w(\d+)", record or "")
    return int(m.group(1)) if m else None


class OsmTags:
    """Tags by OSM way id per map cell, from the pinned Layercake version."""

    DIR = "osmtags"             # the pinned version's and its blocks' folder under raw_dir (osmfuel.OsmFuel: its own)

    def __init__(self, raw_dir, fetcher, url=URL):
        self.raw_dir, self.url = raw_dir, url
        self.fetcher = rangeread.HostDown(fetcher, os.path.join(raw_dir, self.DIR, "hostdown"))
        self._lock = threading.Lock()
        self._probing = threading.Lock()    # (the one thread asking the host for its version: _version)
        self._remote = None         # (etag, RemoteFile)
        self._checked = 0.0
        self._reader = overture.Reader(raw_dir, fetcher)
        self._meta = None           # (RemoteFile, row groups) of the version in use: _groups
        self._tables = {}           # (id(RemoteFile), row group) -> its decoded ways (_table), least recent first

    def version(self, kind="demand"):
        """(etag, RemoteFile) of the version in use: the one pinned on disk while fresh, else the server's."""
        if self._probing.locked():      # (another thread is asking the host: not waiting behind it)
            raise rangeread.RangeError(f"{self.url}: being asked by another thread")
        with self._lock:
            if self._remote is not None and time.time() - self._checked < VERSION_TTL_S:
                return self._remote
            # (a pin past VERSION_TTL_S stays in use when the server cannot be asked: stale-if-error, upstream dev's
            # rangeread.pinned_version.) The fork's HostDown wrapper (self.fetcher) and its one-asker rule stay: the
            # asking thread holds _probing, and every other thread is turned away at the top of this method at once
            # (RangeError) instead of waiting on the lock behind a dead host's connect timeouts (2026-11-08, GitHub #435)
            self._probing.acquire()
            try:
                etag, size, fresh_for = rangeread.pinned_version(
                    self.fetcher, self.url, os.path.join(self.raw_dir, self.DIR), kind, VERSION_TTL_S, RETRY_S,
                    f"{self.DIR}: {self.url}")
            finally:
                self._probing.release()
            d = os.path.join(self.raw_dir, self.DIR, re.sub(r"[^A-Za-z0-9]+", "_", etag).strip("_"))
            self._remote = (etag, rangeread.RemoteFile([self.url], size, d, self.fetcher, if_match=etag))
            self._checked = time.time() - VERSION_TTL_S + fresh_for     # (asked again after fresh_for)
            return self._remote

    def _forget(self):
        with self._lock:
            self._remote = None
            try:
                os.remove(os.path.join(self.raw_dir, self.DIR, "pinned"))
            except OSError:
                pass

    def cell(self, bounds, kind="demand"):
        """({way id: {column: value}} of the OSM highways whose bbox touches bounds (lon0, lat0, lon1, lat1), [the
        highway=raceway and highway=busway ways among them: {"id", "coords" (k, 2) lon/lat, tags...}]): one pass for
        both. A version that changed under the reads is dropped and the cell asked once more on the new one."""
        for attempt in (0, 1):
            etag, remote = self.version(kind)
            try:
                return self._cell(remote, bounds, kind)
            except rangeread.Changed:
                if attempt:
                    raise
                log.info("osmtags: %s changed (was %s), taking the new version", self.url, etag)
                self._forget()
        return {}, []

    def highway_geometry(self, bounds, kind="demand", need=None):
        """{way id: (k, 2) lon/lat} of the tagged motorways / trunks (and their links) with a lane count whose bbox
        touches bounds: PR #471's match for a highway whose Overture way id OSM no longer has (roadlanes.join). Asked
        only then (roadlanes.join's geometry callback): the geometry column of their row groups was ~33 MB more of a
        cold downtown Los Angeles visit (4 road tiles, 2026-11-04) when every cell read it. need: [(lon0, lat0, lon1,
        lat1)] of the highways to match: only the ways whose bbox (GEOMETRY_MARGIN_M round it) holds one of them
        (roadlanes.join's own first test) and their row groups' geometry are read; none: nothing is read."""
        etag, remote = self.version(kind)
        rd = self._reader
        files = {PATH: remote}
        con, proto, errors = rd._connect(files, kind)
        out = {}
        try:
            uri = f"'{proto}://{PATH}'"
            groups = self._groups(con, uri, remote, kind)
            cand = self._candidates(groups, bounds)
            lane_rows = []
            for rg in cand:
                t = self._table(con, uri, groups, rg, remote, kind)
                lane_rows.extend(f for f, _ in _lane_rows(cell_rows(t, bounds), need))
            if not lane_rows or not any('geometry' in groups[rg]['cols'] for rg in cand):
                return out
            hit = sorted({rg for r in lane_rows for rg in cand
                          if groups[rg]['first'] <= r < groups[rg]['first'] + groups[rg]['n']})
            rd._fetch(files, {PATH: [v for rg in hit for v in groups[rg]['cols'].get('geometry', [])]}, kind)
            try:
                con.execute('SET enable_geoparquet_conversion = false')
            except Exception:
                pass
            wanted = ', '.join(str(int(r)) for r in lane_rows)
            for wid, wkb in con.execute(f'SELECT id, geometry FROM read_parquet({uri}, file_row_number=true) '
                                        f'WHERE file_row_number IN ({wanted})').fetchall():
                if wkb is not None:
                    p = _linestring(bytes(wkb))
                    if p is not None:
                        out[int(wid)] = p
        except rangeread.Changed:
            raise
        except Exception as e:
            for err in errors:
                if isinstance(err, rangeread.Changed):
                    raise err
            log.warning('osmtags: highway geometry unavailable; keeping way tags: %s', e)
        finally:
            con.close()
        return out

    def _groups(self, con, uri, remote, kind):
        """{row group: {"first", "n", "bbox": {leaf: (min, max)}, "cols": {column: [byte ranges]}}} of the file,
        parsed once per version (0.6 s of every cell's two queries, 2026-10-22: Central Park's first block waited
        90 s for its cells)."""
        with self._lock:
            got = self._meta
        if got is not None and got[0] is remote:
            return got[1]
        # parsed once per version on disk too (0.8 s of every server process's first cell, the footer's ~84k rows)
        groups = overture.parquet_row_groups(con, uri, remote, kind)
        with self._lock:
            self._meta = (remote, groups)
        return groups

    @staticmethod
    def _candidates(groups, bounds):
        lon0, lat0, lon1, lat1 = bounds

        def stat(g, leaf, i, default):
            try:
                return float(g["bbox"][leaf][i])
            except (KeyError, TypeError, ValueError):
                return default
        return [rg for rg, g in sorted(groups.items())
                if stat(g, "xmin", 0, -1e9) <= lon1 and stat(g, "xmax", 1, 1e9) >= lon0
                and stat(g, "ymin", 0, -1e9) <= lat1 and stat(g, "ymax", 1, 1e9) >= lat0]

    def _table(self, con, uri, groups, rg, remote, kind):
        """Row group rg's ways with a tag the roads use (or highway=raceway): {"id", "race", "frn", COLUMNS..., and for
        a text column "<c>_off" (its UTF-8 bytes' offsets) and "<c>_ok" (not NULL)} as arrays, NaN for a missing number.
        Decoded once per version: kept in memory (TABLE_MEM) and in the version's folder (TABLE_DIR, the other
        processes read it; xproc: one decodes)."""
        k = (id(remote), rg)
        with self._lock:
            t = self._tables.pop(k, None)
            if t is not None:
                self._tables[k] = t             # (most recently used last)
                return t
        path = os.path.join(remote.cache_dir, TABLE_DIR, f"{int(rg)}.npz")

        def load():
            try:
                with np.load(path, allow_pickle=False) as f:
                    if "osm_bridge_ok" not in f.files or "bus" not in f.files:  # (decoded before busways: decoded again)
                        return None
                    return {c: f[c] for c in f.files}
            except (OSError, ValueError, KeyError, EOFError, zipfile.BadZipFile):    # (damaged: decoded again)
                return None
        t, mine = xproc.once(path + ".lock", load, TABLE_WAIT_S, kind)
        if t is None:
            try:
                t = self._decode(con, uri, groups, rg, remote, kind)
                self._save_table(path, t)
            finally:
                if mine:
                    xproc.release(path + ".lock")
        with self._lock:
            self._tables[k] = t
            while len(self._tables) > TABLE_MEM:
                self._tables.pop(next(iter(self._tables)))
        return t

    @staticmethod
    def _save_table(path, t):
        """Row group table t saved at path for the other processes; the decoded table is used whether or not that
        works. A bare os.replace failed on Windows whenever another process had the file open (it loads it, or
        decoded it too after waiting TABLE_WAIT_S): PermissionError (WinError 5), and the whole cell lost its OpenStreetMap
        tags (lanes, widths: cached so for good) and decoded the row group again for each of its neighbours (GitHub #663:
        16 times in a session, each before the road workers "may be stuck")."""
        import staging
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp.npz"
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            np.savez_compressed(tmp, **t)
            staging.replace_cached(tmp, path)       # (Windows: retried; a copy there and in use is kept)
        except OSError as e:
            log.debug("osmtags: row group table %s not saved: %s: %s", os.path.basename(path), type(e).__name__, e)
            try:
                os.remove(tmp)
            except OSError:
                pass

    def _decode(self, con, uri, groups, rg, remote, kind):
        g = groups[rg]
        rd = self._reader
        want = {c for c in g["cols"] if c in USED or c == "highway"}
        rd._fetch({PATH: remote}, {PATH: [r for c, rs in g["cols"].items() if c in want for r in rs]}, kind)
        cols = ", ".join(f"{expr} AS \"{name}\"" for name, expr in COLUMNS.items())
        # only the ways with a tag the roads use (and the raceways and busways): join() treats a way without one as
        # one not here, and building a dict per way of every highway in the cell was most of this thread's CPU
        # (osmtags, 14 CPU-s of a Deck's teleport, 2026-10-23)
        some = " OR ".join([f"{c} IS NOT NULL" for c in ROW_TAGS]
                           + [f"highway IN ({', '.join(repr(v) for v in UNBUILT)})"])
        got = con.execute(f"""SELECT id, highway = 'raceway', highway = 'busway', file_row_number, {cols}
            FROM read_parquet({uri}, file_row_number = true)
            WHERE file_row_number BETWEEN {g['first']} AND {g['first'] + g['n'] - 1}
            AND (highway = 'raceway' OR highway = 'busway' OR {some})""").fetchall()
        t = {"id": np.array([r[0] for r in got], np.int64), "race": np.array([bool(r[1]) for r in got], bool),
             "bus": np.array([bool(r[2]) for r in got], bool), "frn": np.array([r[3] for r in got], np.int64)}
        for j, name in enumerate(COLUMNS, 4):
            vals = [r[j] for r in got]
            if name in TEXT_COLUMNS:          # (one UTF-8 blob and offsets: fixed-width strings took ~20 MB)
                enc = [b"" if v is None else str(v).encode("utf-8") for v in vals]
                t[name + "_ok"] = np.array([v is not None for v in vals], bool)
                t[name + "_off"] = np.concatenate([[0], np.cumsum([len(b) for b in enc])]).astype(np.int32)
                t[name] = np.frombuffer(b"".join(enc), np.uint8)
            else:
                t[name] = np.array([np.nan if v is None else float(v) for v in vals],
                                   np.float32 if name in EXACT32 else np.float64)
        return t

    def _cell(self, remote, bounds, kind):
        rd = self._reader
        files = {PATH: remote}
        con, proto, errors = rd._connect(files, kind)
        try:
            uri = f"'{proto}://{PATH}'"
            groups = self._groups(con, uri, remote, kind)
            cand = self._candidates(groups, bounds)
            if not cand:
                return {}, []
            # each row group decoded once (_table) and the cell's ways picked from it by their bbox: the file is
            # spatially clustered, so a place's cells share a few row groups (81 cells round Nottingham: 243 decodes
            # of 3 row groups), and the decoding was most of this thread's CPU (23 CPU-s of a teleport, 2026-10-30)
            rows = []
            for rg in cand:
                rows.extend(cell_rows(self._table(con, uri, groups, rg, remote, kind), bounds))
            extra = [r[_ROW_FRN] for r in rows if r[1] or r[2]]
            # the raceways inside the box of each one that may be a facility's outline (_outline_rows), from every row
            # group under that box: the decision is the way's own, the same in every cell it reaches
            inside = {r[_ROW_FRN]: self._inside_rows(con, uri, groups, remote, kind, r) for r in rows
                      if r[1] and _maybe_outline(r)}
            want = sorted(set(extra).union(*inside.values())) if extra else []
            got = []
            if extra:           # (rare: the raceways' and busways' own columns and geometry, of their row groups only)
                hit = sorted({rg for r in want for rg in groups
                              if groups[rg]["first"] <= r < groups[rg]["first"] + groups[rg]["n"]})
                rd._fetch(files, {PATH: [r for rg in hit for c in RACEWAY_COLUMNS + ("geometry",)
                                         for r in groups[rg]["cols"].get(c, [])]}, kind)
                try:            # (the geometry as its WKB bytes: no spatial extension needed)
                    con.execute("SET enable_geoparquet_conversion = false")
                except Exception:
                    pass
                rcols = ", ".join(f'"{c}"' for c in RACEWAY_COLUMNS)
                rows_in = ", ".join(str(int(r)) for r in want)
                got = con.execute(f"""SELECT file_row_number, {rcols}, geometry FROM read_parquet({uri},
                    file_row_number = true) WHERE file_row_number IN ({rows_in})""").fetchall()
        except Exception:
            for e in errors:
                if isinstance(e, rangeread.Changed):
                    raise e
            raise
        finally:
            con.close()
        lines = {}
        for row in got:
            coords = _linestring(bytes(row[-1]))
            if coords is None or len(coords) < 2:
                continue
            d = {c: v for c, v in zip(RACEWAY_COLUMNS, row[1:-1]) if v is not None}
            d["coords"] = coords
            lines[int(row[0])] = d
        return tags_and_ways(rows, extra, inside, lines)

    def _inside_rows(self, con, uri, groups, remote, kind, r):
        """The file rows of the other raceways whose bbox lies inside raceway row r's (r: a _rows tuple)."""
        x0, y0, x1, y1 = (r[_ROW_VAL + _NAMES.index(c)] for c in ("bx0", "by0", "bx1", "by1"))
        out = []
        for rg in self._candidates(groups, (x0, y0, x1, y1)):
            t = self._table(con, uri, groups, rg, remote, kind)
            if not len(t["id"]):
                continue
            b = np.float32
            m = (t["race"] & (t["frn"] != r[_ROW_FRN]) & (t["bx0"].astype(b) >= b(x0)) & (t["bx1"].astype(b) <= b(x1))
                 & (t["by0"].astype(b) >= b(y0)) & (t["by1"].astype(b) <= b(y1)))
            out.extend(int(f) for f in t["frn"][m])
        return out

_ROW_FRN = 3    # _rows: (id, raceway, busway, file row, COLUMNS...)
_NAMES = list(COLUMNS)

# A circuit's facility mapped on the track's tag (GitHub #1010: Tsukuba Circuit's leisure=sports_centre outline, way
# 438021322, is also highway=raceway) was drawn as a 12 m track round the whole site, over the lanes along its fence.
# Layercake's file has no leisure or area column, so it is told by its shape: a closed ring without a surface, width,
# lane count or oneway round another raceway, no raceway in its box coming within OUTLINE_CLEAR_M of it. (An oval keeps its
# infield course: the course joins the oval; so does a kart course's loop round its own joined inner links: Tsukuba's
# Course 1000, way 264443876, round an unjoined 40 m link was taken for an outline while any one clear raceway sufficed.)
OUTLINE_CLOSED_M = 1.0      # m between a ring's ends
OUTLINE_CLEAR_M = 5.0       # m an enclosed raceway keeps from the outline


def _maybe_outline(r):
    """Whether raceway row r (a _rows tuple) has none of the tags a drawn track carries (surface, width, lanes, oneway:
    Suzuka's ene-1 kart track, a closed ring round another kart track, has oneway=yes only)."""
    return all(r[_ROW_VAL + _NAMES.index(c)] is None for c in ("osm_surface", "width", "lanes", "osm_oneway"))


def is_outline(ring, others):
    """Whether lon/lat line ring is closed, wholly encloses one of others (lon/lat lines: the raceways in its box) and
    comes within OUTLINE_CLEAR_M of none of them. Pure."""
    from polygon import Path
    ring = np.asarray(ring, np.float64)
    if len(ring) < 4:
        return False
    kx = 111320.0 * dnp.cos(np.radians(float(ring[:, 1].mean())))
    scale = np.array([kx, 110540.0])
    R = (ring - ring[0]) * scale
    if dnp.hypot(*(R[-1] - R[0])) > OUTLINE_CLOSED_M:
        return False
    poly = Path(R)
    enclosed = False
    for o in others:
        P = (np.asarray(o, np.float64) - ring[0]) * scale
        if not len(P):
            continue
        if min(_seg_dist(P, R), _seg_dist(R, P)) <= OUTLINE_CLEAR_M:
            return False                # (a raceway joins it or runs along it: a track)
        enclosed = enclosed or bool(np.all(poly.contains_points(P)))
    return enclosed


def _seg_dist(pts, line):
    """The least distance from points pts (k, 2) to polyline line (n, 2)."""
    a, b = line[:-1], line[1:]
    if not len(a):
        return float(np.min(dnp.hypot(*(pts - line[0]).T)))
    ab = b - a
    t = np.clip(dnp.vecdot(pts[:, None, :] - a[None], ab) / np.maximum((ab * ab).sum(1), 1e-12), 0, 1)
    d = pts[:, None, :] - (a[None] + t[..., None] * ab[None])
    return float(np.sqrt((d * d).sum(-1)).min())
_ROW_VAL = 4


def _rows(t, idx):
    """Rows idx of a decoded row group (OsmTags._table) as (id, raceway, busway, file row, COLUMNS' values)
    (earthfast osmrows::osm_rows). Input contract (R2a): t an exact dict of OsmTags._decode's arrays (int64 id / frn,
    bool race / bus, a text column's uint8 bytes with int32 / int64 offsets and bool NULL flags, float32 / float64
    numbers), idx an int64 array; anything else TypeError."""
    import fast
    fast.require(453, "osm_rows")
    if not isinstance(idx, np.ndarray):
        if type(idx) not in (list, tuple) or any(type(i) is not int for i in idx):
            raise TypeError("osmtags._rows: idx is an int64 array or a list / tuple of ints (the contract)")
        idx = np.array(idx, np.int64)
    return fast._ef.osm_rows(t, idx, list(COLUMNS),
                             sorted(TEXT_COLUMNS), sorted(INT_COLUMNS))


def _tags_of(rows):
    """{way id: {column: value}} of rows (_rows' tuples), the None values left out (earthfast osmrows::osm_tags)."""
    import fast
    fast.require(453, "osm_tags")
    return fast._ef.osm_tags(rows if type(rows) is list else list(rows), list(COLUMNS))


def cell_rows(t, bounds, only=None):
    """The rows (_rows tuples) of decoded table t (a Layercake row group's, or a tag shard tile's) whose bbox touches
    bounds (lon0, lat0, lon1, lat1): in float32, as the file's bbox and DuckDB's comparison with it (a way whose box
    ends on the cell's edge). only ((n,) bool): of these rows of t alone (_lane_ways, _join_ways)."""
    if t is None or not len(t["id"]):
        return []
    gone = [c for c in OPTIONAL_TEXT if c + "_ok" not in t]
    if gone:                            # (a shard build from before the column: NULL in every row)
        n = len(t["id"])
        t = dict(t)
        for c in gone:
            t[c + "_ok"], t[c + "_off"], t[c] = np.zeros(n, bool), np.zeros(n + 1, np.int32), np.zeros(0, np.uint8)
    lon0, lat0, lon1, lat1 = bounds
    b = np.float32
    hit = ((t["bx0"].astype(b) <= b(lon1)) & (t["bx1"].astype(b) >= b(lon0))
           & (t["by0"].astype(b) <= b(lat1)) & (t["by1"].astype(b) >= b(lat0)))
    return _rows(t, np.flatnonzero(hit if only is None else hit & only))


def _lane_ways(t):
    """(n,) bool: the rows of decoded table t with a motorway / trunk class (lane_hw): _lane_rows' and roadlanes.join's."""
    return np.asarray(t["lane_hw_ok"], bool)


def _named_rows(t):
    """{name (UTF-8 bytes): its rows (k,)} of decoded tile t, made once and kept on it."""
    got = t.get("_named_rows")
    if got is None:
        raw, off = np.asarray(t["name"], np.uint8).tobytes(), np.asarray(t["name_off"]).tolist()
        rows = {}
        for i in np.flatnonzero(t["name_ok"]).tolist():
            rows.setdefault(raw[off[i]:off[i + 1]], []).append(i)
        got = t["_named_rows"] = {k: np.array(v, np.int64) for k, v in rows.items()}
    return got


def _join_ways(t, feats, extra):
    """(n,) bool: the rows of decoded tile t a join of the roads layer feats can read, with the raceways and busways
    extra (from_tile's) appended to it: the ways its source records name, those named as one of its roads (join's same-named way), and the motorways and trunks (roadlanes.join's match along
    a line). A long road's layer reads kilometres
    of a city's tiles (MapData._osm_extent): five cells round Porte Maillot made 465 000 ways into tags for the
    20 000 these are (#721)."""
    out = _lane_ways(t).copy()
    recs, names = feats.attrs.get("src_record"), feats.attrs.get("name")
    ids = {int(w["id"]) for w in extra}
    if recs is not None:
        ids |= {way_id(str(r)) for r in np.unique(np.asarray(recs))} - {None}
    out |= np.isin(t["id"], np.array(sorted(ids), np.int64))
    called = {str(w.get("name") or "") for w in extra}
    if names is not None:
        called |= {str(v) for v in np.unique(np.asarray(names))}
    at = _named_rows(t)
    for v in called:
        rows = at.get(v.encode("utf-8", "surrogatepass"))
        if rows is not None:
            out[rows] = True
    return out


def tags_and_ways(rows, extra, inside, lines):
    """OsmTags.cell's answer from the cell's rows (cell_rows), the file rows of its raceways and busways (extra), of the
    raceways inside each raceway that may be a facility's outline (inside: {file row: [file rows]}) and the raceway /
    busway lines {file row: {RACEWAY_COLUMNS..., "coords"}}: ({way id: tags}, [the drawn raceways and busways])."""
    tags = _tags_of(rows)
    outlines = {f for f, ins in inside.items() if f in lines
                and is_outline(lines[f]["coords"], [lines[g]["coords"] for g in ins if g in lines])}
    if outlines:
        log.info("osmtags: %d raceway(s) taken for a facility's outline, not drawn: %s", len(outlines),
                 ", ".join(str(lines[f].get("id")) for f in sorted(outlines)))
    return tags, [lines[f] for f in extra if f in lines and f not in outlines]


def _lane_rows(rows, need):
    """[(file row, way id)] of rows (cell_rows) with a lane count and a motorway / trunk class (lane_hw) whose bbox,
    GEOMETRY_MARGIN_M round it, holds one of need's boxes (None: all of them): OsmTags.highway_geometry's ways."""
    lanes, hw = _ROW_VAL + _NAMES.index("lanes"), _ROW_VAL + _NAMES.index("lane_hw")
    box = [_ROW_VAL + _NAMES.index(c) for c in ("bx0", "by0", "bx1", "by1")]
    out = []
    for r in rows:
        if r[lanes] is None or r[hw] is None:
            continue
        if need is not None:
            x0, y0, x1, y1 = (r[i] for i in box)
            dx = GEOMETRY_MARGIN_M / (111320.0 * max(0.1, float(dnp.cos(np.radians((y0 + y1) / 2)))))
            dy = GEOMETRY_MARGIN_M / 110574.0
            if not any(x0 - dx <= a0 and x1 + dx >= a1 and y0 - dy <= b0 and y1 + dy >= b1
                       for a0, b0, a1, b1 in need):
                continue
        out.append((r[_ROW_FRN], r[0]))
    return out


def from_tile(t, bounds):
    """OsmTags.cell's answer for bounds from a decoded tag shard tile (osmtagshards.TagShards.tile; None: a tile
    without rows): the same rows, raceways, outlines and tags as the Layercake row groups give."""
    rows = cell_rows(t, bounds)
    if not rows:
        return {}, []
    extra = [r[_ROW_FRN] for r in rows if r[1] or r[2]]
    inside = {r[_ROW_FRN]: list(t["inside"].get(r[_ROW_FRN], [])) for r in rows if r[1] and _maybe_outline(r)}
    want = set(extra).union(*inside.values()) if extra else set()
    lines = {}
    for f, wid, cols, coords in t["lines"]:
        if f in want:
            lines[f] = {"id": int(wid), **cols, "coords": coords}
    return tags_and_ways(rows, extra, inside, lines)


def tags_from_tile(t, bounds, feats=None, extra=()):
    """from_tile's tags alone ({way id: tags} of the rows whose box touches bounds), without its raceways; feats: the
    roads layer they are joined into (extra: the raceways and busways appended to it first), the ways its join can read
    alone (_join_ways)."""
    if t is None or not len(t["id"]):
        return {}
    return _tags_of(cell_rows(t, bounds, None if feats is None else _join_ways(t, feats, extra)))


def geometry_from_tile(t, bounds, need=None):
    """OsmTags.highway_geometry's answer for bounds from a decoded tag shard tile: {way id: (k, 2) lon/lat}."""
    if t is None or not len(t["id"]):
        return {}
    geom = t["geom"]
    return {int(w): geom[f] for f, w in _lane_rows(cell_rows(t, bounds, _lane_ways(t)), need) if f in geom}


RACEWAY_PAVED = {"", "asphalt", "concrete", "paved", "chipseal"}


def raceway_features(ways):
    """The raceways (raceways()) as road Features: class "raceway", ids "osm-raceway-<way id>" (after every Overture
    GERS id: mapgeom.concat appends them), OSM's surface / width / lanes / layer / bridge / tunnel as Overture's rules
    and the osm_* columns."""
    return _appended_features(ways, "raceway")


def busway_features(ways):
    """The busways as road Features: class "busway", ids "osm-busway-<way id>" (these sort before osm-raceway ids, and
    both after an Overture id, so mapgeom.concat keeps the cell ascending). Seven metres unless a width is mapped.
    OSM's surface / width / lanes / layer / bridge / tunnel / oneway become Overture's rules."""
    return _appended_features(ways, "busway", default_width=7.0, oneway=True)


def _appended_features(ways, cls, default_width=None, oneway=False):
    """OSM ways Overture does not emit, as road Features of class cls and ids "osm-<cls>-<way id>"."""
    import mapgeom as mg
    ways = sorted(ways, key=lambda w: int(w["id"]))
    if not ways:
        return mg.empty("roads")
    coords, coord_off, flags, levels, surfaces, widths, oneways = [], [0], [], [], [], [], []
    for i, w in enumerate(ways):
        c = np.asarray(w["coords"], np.float64)
        coords.append(c)
        coord_off.append(coord_off[-1] + len(c))
        if str(w.get("bridge") or "no") not in ("no", ""):
            flags.append((i, "is_bridge", None))
        if str(w.get("tunnel") or "no") not in ("no", ""):
            flags.append((i, "is_tunnel", None))
        try:
            lv = float(w.get("layer"))
            if lv:
                levels.append((i, lv, None))
        except (TypeError, ValueError):
            pass
        sf = str(w.get("surface") or "").lower()
        surfaces.append((i, "paved" if sf in RACEWAY_PAVED else sf, None))
        try:
            wd = float(re.match(r"^\s*([0-9]+(?:\.[0-9]+)?)", str(w.get("width") or "")).group(1))
        except (AttributeError, ValueError):
            wd = default_width
        if wd is not None:
            widths.append((i, wd, None))
        ow = str(w.get("oneway") or "").lower()
        if oneway and ow in ONEWAY_YES:
            oneways.append((i, -1.0 if ow == "-1" else 1.0, None))
    n = len(ways)
    lonlat = np.concatenate(coords)
    f = mg.Features("roads", mg.text_column([f"osm-{cls}-{int(w['id']):012d}" for w in ways]),
                    np.full(n, mg.LINE, np.uint8), np.arange(n + 1, dtype=np.int64), np.arange(n + 1, dtype=np.int64),
                    np.array(coord_off, np.int64), lonlat)
    f.attrs = {"class": mg.text_column([cls] * n), "subtype": mg.text_column(["road"] * n),
               "subclass": mg.text_column([""] * n), "name": mg.text_column([w.get("name") for w in ways]),
               "src_dataset": mg.text_column(["OpenStreetMap"] * n),
               "src_record": mg.text_column([f"w{int(w['id'])}@0" for w in ways]),
               "cx": np.array([float(c[:, 0].min() + c[:, 0].max()) / 2 for c in coords]),
               "cy": np.array([float(c[:, 1].min() + c[:, 1].max()) / 2 for c in coords])}
    f.rules = {"flags": mg.rule_table(flags), "level": mg.rule_table(levels, "float"),
               "surface": mg.rule_table(surfaces), "width": mg.rule_table(widths, "float")}
    if oneway:
        f.rules["oneway"] = mg.rule_table(oneways, "float")
    f.clipped = np.zeros(n, bool)
    # the mapped lane count, so a busway's dashes can see it. join() writes this same column from the cell's tags.
    import roadlanes
    counted = [roadlanes.count(w.get("lanes")) for w in ways]
    f.attrs["osm_lanes"] = np.array([np.nan if v is None else float(v) for v in counted], np.float64)
    return f


def _linestring(wkb):
    """(k, 2) lon/lat of a WKB LineString (2D, either byte order), else None."""
    import struct
    if len(wkb) < 9:
        return None
    end = "<" if wkb[0] == 1 else ">"
    typ = struct.unpack_from(end + "I", wkb, 1)[0]
    if typ % 1000 != 2 or typ >= 1000 or typ & 0x20000000:
        return None
    n = struct.unpack_from(end + "I", wkb, 5)[0]
    if 9 + 16 * n > len(wkb):
        return None
    return np.frombuffer(wkb, dtype=end + "f8", count=2 * n, offset=9).reshape(n, 2).astype(np.float64)


def join(feats, tags, geometry=None):
    """The tags of each road feature (its source record's way id) as attrs columns: floats (NaN where unknown) for
    FLOATS, text ('' where unknown) for TEXTS. feats: an Overture roads Features (attrs src_record). A segment without a
    known way (from a relation) takes the tags of the same-named way around it (_named_way), but its oneway: that way may
    be one carriageway of the road the segment draws. A way without a lane count takes the count of the same-named way
    around it going the same way (one-way or not): OpenStreetMap's lanes ahead of the class's width (Portland's
    arterials carry lanes on some of their ways only, the rest were drawn at the class's guess, the user 2026-10-27).
    earthfast osmjoin::osm_join; roadlanes.join after it. Input contract (R2a): feats.attrs an exact dict whose
    src_record / name / class columns are of the contract, tags osm_tags' exact dict of int way ids -> exact dicts,
    int64 offsets and a float64 (k, 2) lonlat; anything else TypeError."""
    import fast
    import mapgeom as mg
    import roadlanes
    fast.require(455, "osm_join")
    ids = fast._ef.osm_join(feats.attrs, tags, len(feats), feats.part_off, feats.ring_off, feats.coord_off,
                            feats.lonlat, list(FLOATS), list(TEXTS), sorted(roadlanes.HIGHWAYS), list(ONEWAY_YES),
                            way_id, mg.text_column)
    roadlanes.join(feats, tags, ids, geometry)
    return feats
