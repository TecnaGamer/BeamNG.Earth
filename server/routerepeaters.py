"""Sparse OSM route shields when no regional/weekly shield inventory is installed.

Full-way stations and local deterministic thinning make placement independent of
streaming tiles. This never guesses a route number or a mile reference.
"""
from collections import OrderedDict
import json
import logging
import math
import os
import threading
from pathlib import Path
import tempfile
import time
from concurrent.futures import CancelledError
import numpy as np
import dmath
import dnp
import osmtags
import routeindex
import signstates
import staging
import xproc
import highwayroutes
import revisit
import routerelations

log = logging.getLogger("earthd.route_repeaters")
CANDIDATE_CACHE_VERSION = 2

CELL_DEG = .1
SEPARATION_M = routeindex.SHIELD_SPACING        # duplicate suppression only; stations come from junctions
HALO_M = SEPARATION_M + 200.
ROUTES_DIR = "routes2"      # a cell's ways (read_routes), in the OSM file version's folder; 2: their format and the query
ROUTES_WAIT_S = 60.         # a cell another process reads is waited for this long (osmtags.TABLE_WAIT_S)
FEDERAL = r'(?i)(^|;)\s*(I|US)[ -]?[0-9]{1,3}\s*(;|$)'      # an Interstate or US ref (read_routes)
BOX_EPS = 1e-4             # degrees: the file's boxes are 32 bit


def covered(bounds):
    """Whether this search can reach the US route data."""
    lon0, lat0, lon1, lat1 = bounds
    return lon1 >= -180 and lon0 <= -60 and lat1 >= 18 and lat0 <= 72


def _whole(snapshot):
    """Is what is made with snapshot final for its digest (None: no weekly data this run)?"""
    return not snapshot.degraded and (snapshot.index is None or snapshot.index.ready)


def expanded(bounds):
    x0,y0,x1,y1=bounds
    dy=HALO_M/110000.
    dx=dy/max(.2,dmath.cos(math.radians(max(abs(y0),abs(y1))+dy)))
    return x0-dx,y0-dy,x1+dx,y1+dy


def _meeting(rows):
    """Of rows (file row, bbox corners, ref) the file rows a shield can need: the ways with a ref, and those whose box
    touches one's (they may share a node, a junction)."""
    boxes = np.array([r[1:5] for r in rows], float)
    numbered = np.array([bool(r[5]) for r in rows])
    keep = numbered.copy()
    own = boxes[numbered]
    for i in np.flatnonzero(~numbered):
        x0, y0, x1, y1 = boxes[i] + (-BOX_EPS, -BOX_EPS, BOX_EPS, BOX_EPS)
        keep[i] = ((own[:, 0] <= x1) & (own[:, 2] >= x0) & (own[:, 1] <= y1) & (own[:, 3] >= y0)).any()
    return [r[:1] for r, k in zip(rows, keep) if k]


def read_routes(tags, remote, bounds, kind='demand', memberships=True):
    """Read route refs separately so ordinary road-tag decoding stays unchanged. memberships=False (no weekly route
    data): only the refs on the ways can name a route, so geometry is read only from row groups with an Interstate or
    US ref here, and only ways that have a ref or may meet one are decoded."""
    rd, files = tags._reader, {osmtags.PATH: remote}
    con, proto, errors = rd._connect(files, kind)
    try:
        uri = f"'{proto}://{osmtags.PATH}'"
        groups = tags._groups(con, uri, remote, kind)
        candidates = tags._candidates(groups, bounds)
        if not candidates or not (memberships or all('ref' in groups[g]['cols'] for g in candidates)):
            return []
        cols = ('id', 'bbox', 'highway', 'ref')
        rd._fetch(files, {osmtags.PATH: [r for g in candidates for c in cols
                                       for r in groups[g]['cols'].get(c, ())]}, kind)
        x0, y0, x1, y1 = map(float, bounds)
        predicate = (f"bbox.xmin <= {x1} AND bbox.xmax >= {x0} AND bbox.ymin <= {y1} AND bbox.ymax >= {y0} "
                     "AND highway IN ('motorway','trunk','primary','secondary','tertiary')")
        select = 'file_row_number' if memberships else (
            'file_row_number, bbox.xmin, bbox.ymin, bbox.xmax, bbox.ymax, ref, '
            f"coalesce(regexp_matches(ref, '{FEDERAL}'), false)")
        rows = con.execute(f'SELECT {select} FROM read_parquet({uri}, file_row_number=true) WHERE {predicate}').fetchall()
        within = lambda g, r: groups[g]['first'] <= r[0] < groups[g]['first']+groups[g]['n']
        hit = [g for g in candidates if any((memberships or r[6]) and within(g, r) for r in rows)]
        if not hit:
            return []
        wanted = ('oneway', 'bridge', 'tunnel', 'access', 'junction', 'direction')
        if memberships:
            wanted += ('network', 'modifier')
        else:
            rows = _meeting([r for r in rows if any(within(g, r) for g in hit)])
        available = set.intersection(*(set(groups[g]['cols']) for g in hit))
        rd._fetch(files, {osmtags.PATH: [r for g in hit for c in (*wanted, 'geometry')
                                       for r in groups[g]['cols'].get(c, ())]}, kind)
        try:
            con.execute('SET enable_geoparquet_conversion = false')
        except Exception:
            pass
        columns = ', '.join(f'"{c}"' if c in available else f'NULL AS "{c}"' for c in wanted)
        numbers = ','.join(str(int(r[0])) for r in rows)
        ref_column='ref' if 'ref' in available else 'NULL AS ref'
        result = []
        for wid, highway, ref, *rest in con.execute(
                f'SELECT id, highway, {ref_column}, {columns}, geometry FROM read_parquet({uri}, file_row_number=true) '
                f'WHERE file_row_number IN ({numbers})').fetchall():
            line = osmtags._linestring(bytes(rest[-1])) if rest[-1] is not None else None
            if line is not None and len(line) >= 2:
                attrs = dict(highway=highway, ref=ref, **{c: v for c, v in zip(wanted, rest) if v is not None})
                result.append((int(wid), line, attrs))
        return result
    except Exception:
        for err in errors:
            if isinstance(err, osmtags.rangeread.Changed):
                raise err
        raise
    finally:
        con.close()


def cell_routes(tags, remote, x, y, bounds, kind='demand', memberships=True):
    """read_routes of cell (x, y), whose bounds are its own (_cell): read once per version of the file and kept in the
    version's folder (ROUTES_DIR) for the server's other processes and the next run. Every road process read each cell
    itself, ~0.7 CPU-s and 1-2 s apiece, four of them before its first signs tile. The ways read without the weekly route
    data (memberships=False) are a part of the others: a file of their own, never taken for the whole."""
    folder = getattr(remote, 'cache_dir', None)
    if folder is None:
        return read_routes(tags, remote, bounds, kind, memberships=memberships)
    path = os.path.join(folder, ROUTES_DIR, f"{int(x)}_{int(y)}{'' if memberships else '_refs'}.json")
    box = [float(b) for b in bounds]

    def load():
        try:
            with open(path, encoding='utf-8') as f:
                got = json.load(f)
            if got['bounds'] != box:        # (another CELL_DEG's or HALO_M's)
                return None
            return [(int(wid), np.asarray(line, np.float64), attrs) for wid, line, attrs in got['ways']]
        except (OSError, ValueError, KeyError, TypeError):     # (not there, or damaged: read again)
            return None
    try:
        ways, mine = xproc.once(path + '.lock', load, ROUTES_WAIT_S, kind)
    except OSError as e:            # (no lock to be had, a full disk: read here, as without the file)
        log.debug('route ways %s: no lock: %s: %s', os.path.basename(path), type(e).__name__, e)
        ways, mine = None, False
    if ways is None:
        try:
            ways = read_routes(tags, remote, bounds, kind, memberships=memberships)
            _save_routes(path, box, ways)
        finally:
            if mine:
                xproc.release(path + '.lock')
    return ways


def _save_routes(path, box, ways):
    """The ways of bounds box kept at path (floats as their shortest exact text); used whether or not that works."""
    tmp = f'{path}.{os.getpid()}.{threading.get_ident()}.tmp'
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump({'bounds': box, 'ways': [[wid, np.asarray(line, float).tolist(), attrs]
                                               for wid, line, attrs in ways]}, f, separators=(',', ':'))
        staging.replace_cached(tmp, path)
    except (OSError, TypeError, ValueError) as e:
        log.debug('route ways %s not kept: %s: %s', os.path.basename(path), type(e).__name__, e)
        try:
            os.remove(tmp)
        except OSError:
            pass


def candidates(ways, relations=None):
    # Full geometry from the existing parquet reader; shared coordinate IDs join
    # adjacent OSM ways without restarting stations at way or streaming seams.
    coords, rows = {}, []
    import hashlib
    def node(point):
        key = tuple(round(float(v),7) for v in point)
        nid = int.from_bytes(hashlib.blake2b(repr(key).encode(),digest_size=8).digest(),'little')
        coords[nid] = key
        return nid
    for wid,line,tags in ways:
        rows.append((wid,[node(p) for p in line],tags))
    out = routeindex.index_records(rows,coords,relations)
    for obj in out:
        obj['roadside'] = obj.pop('ways')[0]
    return out


def keys(obj):
    return {highwayroutes.identity(r) for r in obj.get('roadside', {}).get('routes', ())}


def distance(a, b):
    return routeindex.spacing_kernel().shield_distance((a['lon'], a['lat']), (b['lon'], b['lat']))


def _visible(objects, bounds, existing=()):
    # Intern full panel identities across both lists, including posted direction.
    panels = {}

    def marker(o, oid):
        routes = o.get('roadside', {}).get('routes', ())
        ids = [panels.setdefault(highwayroutes.identity(r), len(panels)) for r in routes]
        return oid, (o['lon'], o['lat']), ids

    inventory = [marker(o, 0) for o in existing if o.get('roadside', {}).get('type') == 'shield'
                 and o['roadside'].get('routes')]
    if bounds is None and not inventory:
        return objects
    rows = [marker(o, o['id']) for o in objects]
    keep = routeindex.spacing_kernel().shield_visible(rows, bounds, inventory, SEPARATION_M)
    return [objects[i] for i in keep]


def without_existing(objects, existing):
    return _visible(objects, None, existing)


def thin(objects, bounds):
    """Keep local priority minima. Supply all competitors within HALO_M."""
    out = _visible(list(objects), tuple(bounds))
    if out:
        states = signstates.states(np.array([o['lat'] for o in out]), np.array([o['lon'] for o in out]))
        out = [o for o, state in zip(out, states) if state]
    return out


class Source:
    def __init__(self, raw_dir, fetcher=None, relations=None):
        self.tags = osmtags.OsmTags(raw_dir, fetcher)
        self.relations = relations if relations is not None else routerelations.Source(raw_dir, fetcher)
        self.cache = OrderedDict()
        self.lock = threading.Lock()
        self.saved = Path(raw_dir)/'route-candidates-v2'
        self.retry_at = OrderedDict()
        self.persisted = OrderedDict()
        self.warned = -float("inf")

    def _saved_cell(self, path, snapshot):
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            if data['format'] != CANDIDATE_CACHE_VERSION or data.get('membership') != snapshot.digest:
                return None
            objects = data['objects']
            if not isinstance(objects, list):
                return None
            for obj in objects:
                float(obj['lon']); float(obj['lat']); int(obj['id'])
                if obj['roadside']['type'] != 'shield' or not obj['roadside']['routes']:
                    return None
            return objects
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _cell(self, x, y, snapshot=None):
        if snapshot is None:
            snapshot = self.relations.prepare(download=False)
        path = self.saved/f'{x}_{y}.json'
        if time.monotonic() < self.retry_at.get((x,y), 0):
            saved = self._saved_cell(path, snapshot)
            if saved is not None:
                revisit.fault(here=True)        # (older roads: the tile is built again once the source answers)
                return saved
        try:
            result = self._online_cell(x, y, snapshot)
        except CancelledError:
            raise
        except Exception:
            saved = self._saved_cell(path, snapshot)
            if saved is None:
                raise
            revisit.fault(here=True)
            self.retry_at[(x,y)] = time.monotonic()+osmtags.RETRY_S
            while len(self.retry_at)>32: self.retry_at.popitem(last=False)
            log.warning('Road source unavailable for cell %s,%s; using saved shield candidates', x, y)
            return saved
        # Persist semantic candidates, never mixed Parquet blocks from two releases.
        self.retry_at.pop((x,y), None)
        if not _whole(snapshot):
            return result
        try:
            if self.persisted.get((x,y)) is not result:
                path.parent.mkdir(parents=True, exist_ok=True)
                fd, temp = tempfile.mkstemp(prefix=path.stem+'-', suffix='.tmp', dir=path.parent)
                try:
                    with os.fdopen(fd, 'w', encoding='utf-8') as f:
                        json.dump(dict(format=CANDIDATE_CACHE_VERSION, saved_at=time.time(),
                                       membership=snapshot.digest, objects=result), f)
                    os.replace(temp, path)
                    self.persisted[(x,y)] = result
                    self.persisted.move_to_end((x,y))
                    while len(self.persisted)>32: self.persisted.popitem(last=False)
                finally:
                    if os.path.exists(temp): os.remove(temp)
        except OSError as error:
            log.debug('Cannot save shield candidates: %s', error)
        return result

    def _online_cell(self, x, y, snapshot):
        index = snapshot.index
        for attempt in (0, 1):
            version, remote = self.tags.version()
            key = version, snapshot.digest, x, y
            if key not in self.cache:
                box = (x*CELL_DEG, y*CELL_DEG, (x+1)*CELL_DEG, (y+1)*CELL_DEG)
                dy = HALO_M/110000.
                dx = dy/max(.25, dmath.cos(math.radians(max(abs(box[1]), abs(box[3]))+dy)))
                area = (box[0]-dx, box[1]-dy, box[2]+dx, box[3]+dy)
                try:
                    ways = cell_routes(self.tags, remote, x, y, area, memberships=index is not None)
                    relations = index.query(wid for wid, _, _ in ways) if index is not None else {}
                    result = thin(candidates(ways, relations), box)
                    if not _whole(snapshot):
                        return result  # explicit refs work now; retry memberships on the next cell request
                    self.cache[key] = result
                except osmtags.rangeread.Changed:
                    self.tags._forget()
                    if attempt:
                        raise
                    continue
            self.cache.move_to_end(key)
            result = self.cache[key]
            while len(self.cache) > 32:
                self.cache.popitem(last=False)
            return result

    def query(self, lon0, lat0, lon1, lat1, existing=(), snapshot=None):
        # Explicit US refs only. Avoid an optional download outside US latitudes.
        if not covered((lon0, lat0, lon1, lat1)):
            return []
        if snapshot is None:
            snapshot = self.relations.prepare(download=False)
        result, answered, failure = [], 0, None
        with self.lock:
            for x in range(math.floor(lon0/CELL_DEG), math.floor(lon1/CELL_DEG)+1):
                for y in range(math.floor(lat0/CELL_DEG), math.floor(lat1/CELL_DEG)+1):
                    try:
                        objects = self._cell(x, y, snapshot)
                    except CancelledError:
                        raise
                    except Exception as error:
                        failure = error
                        continue
                    answered += 1
                    result.extend(o for o in objects if lon0 <= o['lon'] <= lon1 and lat0 <= o['lat'] <= lat1)
            if failure is not None:
                if not answered:
                    raise failure
                revisit.fault(here=True)
                if time.monotonic()-self.warned >= 60.:
                    self.warned = time.monotonic()
                    log.warning('Partial shield coverage: unavailable uncached cells; keeping available candidates: %s', failure)
        return without_existing(result, existing)
