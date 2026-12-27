"""Picnic tables from OpenStreetMap, for a map cell.

Overture's infrastructure class list includes picnic_table, but release 2026-09-23.1 does not
populate it: none of the cells cached from a drive had one, and Stagecoach Park (Carlsbad) is a
land-use park whose mapped tables are only in OSM. Layercake's POIs file carries leisure, amenity
and tourism (https://data.openstreetmap.us/layercake/pois.parquet, ODbL). Like osmtags, only the
row groups whose bbox touches the cell are read, and geometry only for a group that has a picnic
row. A cell is remembered for the session.
"""
import json
import logging
import os
import re
import threading
import time

import numpy as np

import mapgeom
import overture
import rangeread

log = logging.getLogger("earthd.picnic")

URL = "https://data.openstreetmap.us/layercake/pois.parquet"
PATH = "osm/pois.parquet"
VERSION_TTL_S = 7 * 86400
RETRY_S = 3600
DOWN_S = 600                # s a failed read answers for every cell; then the file is asked again
COLUMNS = ("id", "leisure", "amenity", "tourism")
TABLES = {"picnic_table"}
SITES = {"picnic_site"}
GRILLS = {"bbq", "barbecue", "bbq_grill"}
MARKS = ("lower(leisure) IN ('picnic_table', 'picnic_site') OR "
         "lower(amenity) IN ('picnic_table', 'bbq', 'barbecue', 'bbq_grill') OR "
         "lower(tourism) = 'picnic_site'")
# The wide rows (localpoi.py's, from PR #1154: Source(wide=True), only with BNE_LOCALPOI on): also the fire pits, the
# shelters that are no building (a picnic hut; a roofed bus stop is Overture's, shelters.py), the roadside crosses and
# shrines, and the memorials with their description. The published cells (cip.py's f:picnic) and the rows kept for
# picnic.py have none of these columns: the wide rows are kept apart (WIDE_CELLS) and never read from a published cell.
WIDE_COLUMNS = ("historic", "description")
WIDE_CELLS = "cells-localpoi1"  # (another name when _query's wide rows change)
FIREPITS = {"firepit"}
SHELTERS = {"shelter"}
HISTORIC = {"wayside_cross", "wayside_shrine", "memorial", "monument", "stone"}
DESCRIPTION_MAX = 160
WIDE_MARKS = (MARKS + " OR lower(leisure) = 'firepit' OR (lower(amenity) = 'shelter' AND {building} IS NULL) OR "
              "lower({historic}) IN ('wayside_cross', 'wayside_shrine', 'memorial', 'monument', 'stone')")


class Source:
    """Picnic features of a map cell, from the pinned Layercake POIs version."""
    wide = False                # (__init__: the local points of interest's rows too)
    clock = staticmethod(time.monotonic)
    _down_at = None             # (when a read failed last, by clock)

    def __init__(self, reader, fetcher, url=URL, wide=None):
        """wide: with the local points of interest's columns and rows (WIDE_COLUMNS; None: as localpoi.enabled())."""
        if wide is None:
            import localpoi
            wide = localpoi.enabled()
        self.reader, self.fetcher, self.url, self.wide = reader, fetcher, url, bool(wide)
        self.raw_dir = reader.raw_dir
        self._lock = threading.Lock()
        self._remote = None
        self._checked = 0.0
        self._meta = None           # (RemoteFile, row groups)
        self._cells = {}            # (etag, z, x, y) -> Features
        self._down = False
        self._ready = {}            # (z, x, y) -> Features read (cells(wait=False))
        self._threads = {}          # (z, x, y) -> its background read

    def _failed(self):
        self._down_at = self.clock()
        self._down = True

    def _is_down(self):
        """Did a read fail less than DOWN_S ago? (One failure left the rest of the server's run without tables.)"""
        return self._down and (self._down_at is None or self.clock() - self._down_at < DOWN_S)

    def cells(self, keys, kind="demand", wait=True, pending=None):
        """Features of the picnic rows in these map cells (an empty list when the file cannot be read). wait=False (a
        road tile): only cells already read in this process; the others are read in the background, for the tile's
        next build (a first visit's road tiles waited for this file's ~26 MB, 2026-11-03: minutes on a slow line).
        pending (a list, wait=False): the keys whose read is still running are appended (tq532: the tile is not kept,
        picnic.pending_fault); one whose read ended without features (failed, the file down) is not pending, but for the
        wide rows: a published cell never has them, so a tile without them is not kept either. For the others the tile
        is kept only until the file is asked again (DOWN_S after the failure, revisit.expires): not without its tables
        for good, and not built again and again meanwhile (a player offline for hours)."""""
        found = []
        for key in keys or ():
            if wait:
                feats = self._cell(key, kind)
            else:
                k = (key.z, key.x, key.y)
                feats = self._ready.get(k)
                if feats is None:
                    t = self._later(key)    # never waited for: the next build (its read began at the build's start)
                    # (alive first: the read sets _ready before its thread ends, so a read found ended has its answer)
                    running = t is not None and t.is_alive()
                    feats = self._ready.get(k)
                    if feats is None and pending is not None:
                        if running or self.wide:
                            pending.append(key)
                        elif self._down and self._down_at is not None:
                            import revisit
                            left = max(0.0, DOWN_S - (self.clock() - self._down_at))
                            revisit.expires(time.time() + left, here=True)
            if feats is not None and len(feats):
                found.append(feats)
        return found

    def prefetch(self, keys):
        """The background reads of these cells started now (a road tile's build start), without waiting: by the time the
        tile asks for them (cells(wait=False), at the end of its build) they are mostly there."""
        for key in keys or ():
            if (key.z, key.x, key.y) not in self._ready:
                self._later(key)

    def _later(self, key):
        """The background read of cell key (started once; again DOWN_S after a failure): its thread, or None (the file
        is down)."""
        k = (key.z, key.x, key.y)
        with self._lock:
            t = self._threads.get(k)
            down = self._is_down()
            again = self._down and not down and k not in self._ready    # (it may have failed: DOWN_S is over)
            if t is not None and (t.is_alive() or not again):
                return t                # (begun before the file went down: still its own, running or ended; tq532)
            if down:
                return None

            def run():
                try:
                    feats = self._cell(key, "demand")
                except Exception as ex:     # (the file changed twice while it was read)
                    self._failed()
                    log.warning("picnic tables: OSM pois failed (%s: %s)", type(ex).__name__, ex)
                    return
                if feats is not None:
                    self._ready[k] = feats
            t = self._threads[k] = threading.Thread(target=run, name="picnic-osm", daemon=True)
            t.start()
            return t

    def _cell(self, key, kind):
        import cip
        got = None if self.wide else cip.side_json(cip.any_reader(), "f:picnic", key)
        if got is not None:             # (the cell's rows as the builder read them: CIP on)
            return features_of([(int(fid), le, am, to, bytes.fromhex(g)) for fid, le, am, to, g in got])
        if self._is_down():
            return None
        for attempt in (0, 1):
            try:
                etag, remote = self._version(kind)
            except Exception as ex:
                self._failed()
                log.warning("picnic tables: OSM pois unavailable (%s: %s)", type(ex).__name__, ex)
                return None
            cached = self._cells.get((etag, key.z, key.x, key.y))
            if cached is not None:
                return cached
            try:
                rows = _rows_load(remote, key, self.wide)
                if rows is None:
                    rows = self._query(remote, key.bounds(), kind)
                    _rows_save(remote, key, rows, self.wide)
                feats = features_of(rows)
            except rangeread.Changed:
                if attempt:
                    raise
                log.info("picnic tables: %s changed (was %s)", self.url, etag)
                self._forget()
                continue
            except Exception as ex:
                self._failed()
                log.warning("picnic tables: OSM pois failed (%s: %s)", type(ex).__name__, ex)
                return None
            self._cells[(etag, key.z, key.x, key.y)] = feats
            return feats
        return None

    def _version(self, kind):
        with self._lock:
            if self._remote is not None and time.time() - self._checked < VERSION_TTL_S:
                return self._remote
            # (a pin past VERSION_TTL_S stays in use when the server cannot be asked: stale-if-error)
            etag, size, fresh_for = rangeread.pinned_version(
                self.fetcher, self.url, os.path.join(self.raw_dir, "picnicsource"), kind, VERSION_TTL_S, RETRY_S,
                f"picnic tables: {self.url}")
            d = os.path.join(self.raw_dir, "picnicsource", re.sub(r"[^A-Za-z0-9]+", "_", etag).strip("_"))
            self._remote = (etag, rangeread.RemoteFile([self.url], size, d, self.fetcher, if_match=etag))
            self._checked = time.time() - VERSION_TTL_S + fresh_for     # (asked again after fresh_for)
            return self._remote

    def _forget(self):
        with self._lock:
            self._remote = None
            self._meta = None
            self._cells.clear()
            try:
                os.remove(os.path.join(self.raw_dir, "picnicsource", "pinned"))
            except OSError:
                pass

    def _groups(self, con, uri, remote, kind):
        with self._lock:
            got = self._meta
        if got is not None and got[0] is remote:
            return got[1]
        # (parsed once per version on disk, as osmtags does: each server process parsed the planet file's footer)
        groups = overture.parquet_row_groups(con, uri, remote, kind)
        with self._lock:
            self._meta = (remote, groups)
        return groups

    def _select(self, groups):
        """(columns to fetch, SQL of the columns past tourism, SQL of the rows wanted). A column the file does not have
        reads as empty: the wide ones are the file maker's to drop, and the tables must not go with them."""
        if not self.wide:
            return set(COLUMNS) | {"bbox"}, "", MARKS
        have = set().union(*(g["cols"] for g in groups.values()))
        name = {c: c if c in have else "CAST(NULL AS VARCHAR)" for c in (*WIDE_COLUMNS, "building")}
        extra = "".join(f", {name[c]} AS {c}" for c in WIDE_COLUMNS)
        return set(COLUMNS) | {"bbox", "building", *WIDE_COLUMNS}, extra, WIDE_MARKS.format(**name)

    def _query(self, remote, bounds, kind):
        lon0, lat0, lon1, lat1 = bounds
        rd = self.reader
        files = {PATH: remote}
        con, proto, errors = rd._connect(files, kind)
        try:
            uri = f"'{proto}://{PATH}'"
            groups = self._groups(con, uri, remote, kind)
            cand = _candidates(groups, bounds)
            if not cand:
                return []
            want, extra, mark = self._select(groups)
            rd._fetch(files, {PATH: [r for rg in cand for c, rs in groups[rg]["cols"].items() if c in want
                                     for r in rs]}, kind)
            only = " OR ".join(f"file_row_number BETWEEN {groups[rg]['first']} AND "
                               f"{groups[rg]['first'] + groups[rg]['n'] - 1}" for rg in cand)
            box = (f"bbox.xmin <= {lon1!r} AND bbox.xmax >= {lon0!r} AND bbox.ymin <= {lat1!r} "
                   f"AND bbox.ymax >= {lat0!r}")
            rows = con.execute(f"""SELECT id, leisure, amenity, tourism, file_row_number{extra}
                FROM read_parquet({uri}, file_row_number = true)
                WHERE ({only}) AND {box} AND ({mark})""").fetchall()
            if not rows:
                return []
            hit = sorted({rg for row in rows for rg in cand
                          if groups[rg]["first"] <= row[4] < groups[rg]["first"] + groups[rg]["n"]})
            rd._fetch(files, {PATH: [r for rg in hit for span in groups[rg]["cols"].get("geometry", [])
                                     for r in (span,)]}, kind)
            try:
                con.execute("SET enable_geoparquet_conversion = false")
            except Exception:
                pass
            nums = ", ".join(str(int(row[4])) for row in rows)
            geoms = dict(con.execute(f"""SELECT file_row_number, geometry
                FROM read_parquet({uri}, file_row_number = true)
                WHERE file_row_number IN ({nums})""").fetchall())
        except Exception:
            for e in errors:
                if isinstance(e, rangeread.Changed):
                    raise e
            raise
        finally:
            con.close()
        out = []
        for fid, leisure, amenity, tourism, num, *rest in rows:
            geom = geoms.get(num)
            if geom is None:
                continue
            out.append((int(fid), leisure, amenity, tourism, bytes(geom), *rest))
        return out

    def store_many(self, keys, kind="demand"):
        """The rows of cells keys read in one scan of their union's row groups and kept as _cell keeps each cell's
        (_rows_save; tools/build_cip.py: a z10 unit's 256 cells were 256 scans of the same row groups, ~0.1 s each).
        Each cell's rows are _query's for it: its box tested in DuckDB with the same expression, the rows in file order
        (_query's single-threaded scan order). Errors are raised (the builder records the cells as lacking)."""
        keys = list(keys)
        for attempt in (0, 1):
            etag, remote = self._version(kind)
            todo = [k for k in keys if _rows_load(remote, k, self.wide) is None]
            try:
                got = self._query_many(remote, [k.bounds() for k in todo], kind) if todo else []
            except rangeread.Changed:
                if attempt:
                    raise
                log.info("picnic tables: %s changed (was %s)", self.url, etag)
                self._forget()
                continue
            for k, rows in zip(todo, got):
                _rows_save(remote, k, rows, self.wide)
            return len(todo)
        return 0

    def _query_many(self, remote, bounds_list, kind):
        out = [[] for _ in bounds_list]
        if not bounds_list:
            return out
        u = (min(b[0] for b in bounds_list), min(b[1] for b in bounds_list), max(b[2] for b in bounds_list),
             max(b[3] for b in bounds_list))
        rd = self.reader
        files = {PATH: remote}
        con, proto, errors = rd._connect(files, kind)

        wide = "".join(f", {c}" for c in WIDE_COLUMNS) if self.wide else ""

        def box(b):
            lon0, lat0, lon1, lat1 = b
            return (f"bbox.xmin <= {lon1!r} AND bbox.xmax >= {lon0!r} AND bbox.ymin <= {lat1!r} "
                    f"AND bbox.ymax >= {lat0!r}")
        try:
            uri = f"'{proto}://{PATH}'"
            groups = self._groups(con, uri, remote, kind)
            cand = _candidates(groups, u)
            if not cand:
                return out
            want, extra, mark = self._select(groups)
            rd._fetch(files, {PATH: [r for rg in cand for c, rs in groups[rg]["cols"].items() if c in want
                                     for r in rs]}, kind)
            only = " OR ".join(f"file_row_number BETWEEN {groups[rg]['first']} AND "
                               f"{groups[rg]['first'] + groups[rg]['n'] - 1}" for rg in cand)
            con.execute(f"""CREATE TEMP TABLE pu AS SELECT id, leisure, amenity, tourism, file_row_number, bbox{extra}
                FROM read_parquet({uri}, file_row_number = true) WHERE ({only}) AND {box(u)} AND ({mark})""")
            per = [con.execute(f"""SELECT id, leisure, amenity, tourism, file_row_number{wide} FROM pu WHERE {box(b)}
                ORDER BY file_row_number""").fetchall() for b in bounds_list]
            nums = sorted({int(row[4]) for rows in per for row in rows})
            if not nums:
                return out
            hit = sorted({rg for n in nums for rg in cand
                          if groups[rg]["first"] <= n < groups[rg]["first"] + groups[rg]["n"]})
            rd._fetch(files, {PATH: [r for rg in hit for span in groups[rg]["cols"].get("geometry", [])
                                     for r in (span,)]}, kind)
            try:
                con.execute("SET enable_geoparquet_conversion = false")
            except Exception:
                pass
            geoms = dict(con.execute(f"""SELECT file_row_number, geometry
                FROM read_parquet({uri}, file_row_number = true)
                WHERE file_row_number IN ({', '.join(map(str, nums))})""").fetchall())
        except Exception:
            for e in errors:
                if isinstance(e, rangeread.Changed):
                    raise e
            raise
        finally:
            con.close()
        for i, rows in enumerate(per):
            out[i] = [(int(fid), le, am, to, bytes(geoms[num]), *rest) for fid, le, am, to, num, *rest in rows
                      if geoms.get(num) is not None]
        return out


def _rows_path(remote, key, wide=False):
    return os.path.join(remote.cache_dir, WIDE_CELLS if wide else "cells", str(key.z), str(key.x), f"{key.y}.json")


def _rows_load(remote, key, wide=False):
    """A cell's picnic rows kept from an earlier read of this version (_rows_save), or None. Every server process
    queried each cell's row groups again (a scan of the POI file's few columns per cell, ~1.3 CPU-s of a warm Le Mans
    block + 4 road tiles, 2026-11-11), and every run after the first."""
    try:
        with open(_rows_path(remote, key, wide), encoding="utf-8") as f:
            if wide:
                return [(int(fid), le, am, to, bytes.fromhex(g), hi, de) for fid, le, am, to, g, hi, de in json.load(f)]
            return [(int(fid), le, am, to, bytes.fromhex(g)) for fid, le, am, to, g in json.load(f)]
    except (OSError, ValueError, TypeError):
        return None


def _rows_save(remote, key, rows, wide=False):
    path = _rows_path(remote, key, wide)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump([[int(fid), le, am, to, bytes(g).hex(), *rest] for fid, le, am, to, g, *rest in rows], f)
        os.replace(tmp, path)
    except (OSError, TypeError, ValueError) as e:
        log.debug("picnic rows of %s not kept: %s", key, e)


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


def _mark(leisure, amenity, tourism, historic=None, description=None, wide=False):
    """(class, tags) of a picnic row (wide: or of a local point of interest), else None."""
    leisure = str(leisure or "").strip().lower()
    amenity = str(amenity or "").strip().lower()
    tourism = str(tourism or "").strip().lower()
    tags = {}
    if leisure:
        tags["leisure"] = leisure
    if amenity:
        tags["amenity"] = amenity
    if tourism:
        tags["tourism"] = tourism
    if leisure in TABLES or amenity in TABLES:
        return "picnic_table", tags
    if tourism in SITES or leisure in SITES:
        return "picnic_site", tags
    if amenity in GRILLS:
        return "bbq", tags
    if not wide:
        return None
    historic = str(historic or "").strip().lower()
    if leisure in FIREPITS:
        return "firepit", tags
    if amenity in SHELTERS:
        return "shelter", tags
    if historic in HISTORIC:
        tags["historic"] = historic
        text = str(description or "").strip()
        if text:
            tags["description"] = text[:DESCRIPTION_MAX]
        return historic, tags
    return None


def features_of(rows):
    """Features of (id, leisure, amenity, tourism, wkb) rows, or of the wide ones (.., historic, description). Ids sort
    as osm-picnic-<id>."""
    built = []
    for fid, leisure, amenity, tourism, wkb, *rest in rows:
        mark = _mark(leisure, amenity, tourism, *rest, wide=bool(rest))
        if mark is None or not wkb:
            continue
        try:
            kind, parts = mapgeom.parse_wkb(wkb)
        except Exception:
            continue
        if kind not in (mapgeom.POINT, mapgeom.POLYGON) or not parts:
            continue
        built.append((int(fid), kind, parts, mark[0], mark[1]))
    built.sort(key=lambda r: r[0])
    if not built:
        return mapgeom.empty("infrastructure")
    ids = mapgeom.text_column([f"osm-picnic-{fid:012d}" for fid, *_ in built])
    feats = mapgeom.build("infrastructure", ids, [(k, p) for _, k, p, _, _ in built])
    feats.attrs = {
        "class": mapgeom.text_column([cls for *_, cls, _ in built]),
        "subtype": mapgeom.text_column(["recreation"] * len(built)),
        "tags": mapgeom.text_column([json.dumps(tags) for *_, tags in built]),
    }
    return feats
