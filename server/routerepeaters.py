"""Sparse OSM route shields when no regional/weekly shield inventory is installed.

Full-way stations and local deterministic thinning make placement independent of
streaming tiles. This never guesses a route number or a mile reference.
"""
from collections import OrderedDict
import math
import threading
import numpy as np
import dmath
import fast
import osmtags
import routeindex
import signstates

fast.require(703, "route shield stations")
_native = fast._ef
if getattr(_native, 'ROUTE_POST_ABI', None) != 1:
    raise fast.NativeMissing(f"route shields need ROUTE_POST_ABI 1: {fast.REBUILD}")

CELL_DEG = .1
CANDIDATE_M = _native.ROUTE_POST_STEP
SEPARATION_M = _native.ROUTE_POST_SEPARATION
HALO_M = SEPARATION_M + 200.


def read_routes(tags, remote, bounds, kind='demand'):
    """Read route refs separately so ordinary road-tag decoding stays unchanged."""
    rd, files = tags._reader, {osmtags.PATH: remote}
    con, proto, errors = rd._connect(files, kind)
    try:
        uri = f"'{proto}://{osmtags.PATH}'"
        groups = tags._groups(con, uri, remote, kind)
        candidates = tags._candidates(groups, bounds)
        if not candidates or not all('ref' in groups[g]['cols'] for g in candidates):
            return []
        cols = ('id', 'bbox', 'highway', 'ref')
        rd._fetch(files, {osmtags.PATH: [r for g in candidates for c in cols
                                       for r in groups[g]['cols'].get(c, ())]}, kind)
        x0, y0, x1, y1 = map(float, bounds)
        predicate = (f"bbox.xmin <= {x1} AND bbox.xmax >= {x0} AND bbox.ymin <= {y1} AND bbox.ymax >= {y0} "
                     "AND highway IN ('motorway','trunk','primary','secondary','tertiary') "
                     "AND regexp_matches(ref, '(?i)(^|;)\\s*(I|US)[ -]?[0-9]{1,3}\\s*(;|$)')")
        rows = con.execute(f'SELECT file_row_number FROM read_parquet({uri}, file_row_number=true) WHERE {predicate}').fetchall()
        if not rows:
            return []
        hit = [g for g in candidates if any(groups[g]['first'] <= r[0] < groups[g]['first']+groups[g]['n'] for r in rows)]
        wanted = ('oneway', 'bridge', 'tunnel', 'access', 'junction', 'direction')
        available = set.intersection(*(set(groups[g]['cols']) for g in hit))
        rd._fetch(files, {osmtags.PATH: [r for g in hit for c in (*wanted, 'geometry')
                                       for r in groups[g]['cols'].get(c, ())]}, kind)
        try:
            con.execute('SET enable_geoparquet_conversion = false')
        except Exception:
            pass
        columns = ', '.join(f'"{c}"' if c in available else f'NULL AS "{c}"' for c in wanted)
        numbers = ','.join(str(int(r[0])) for r in rows)
        result = []
        for wid, highway, ref, *rest in con.execute(
                f'SELECT id, highway, ref, {columns}, geometry FROM read_parquet({uri}, file_row_number=true) '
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


def _ways(ways):
    """Use the same OSM metadata as the weekly index, including Unicode refs."""
    for wid, line, tags in ways:
        routes = routeindex.route_refs(tags, ())
        if not routes or tags.get('highway') not in routeindex.ROAD_CLASSES or not routeindex.ground(tags):
            continue
        posted = (routeindex.posted_cardinal(tags, (), 1), routeindex.posted_cardinal(tags, (), -1))
        yield (wid, np.asarray(line, float), routeindex.exitsigns._direction(tags), posted,
               [(kind, number, bool(int(number) % 2)) for kind, number in routes[:3]])


def candidates(ways):
    return _native.route_posts(list(_ways(ways)), None)


def keys(obj):
    return {(r['kind'], r['number'], r.get('direction', '')) for r in obj.get('roadside', {}).get('routes', ())}


def distance(a, b):
    return _native.route_post_distance(a['lon'], a['lat'], b['lon'], b['lat'])


def _sites(objects, indexed=False):
    return [(0 if indexed else o['id'], o['lon'], o['lat'], list(keys(o))) for o in objects]


def _in_states(out):
    if out:
        states = signstates.states(np.array([o['lat'] for o in out]), np.array([o['lon'] for o in out]))
        out = [o for o, state in zip(out, states) if state]
    return out


def thin(objects, bounds):
    """Keep local priority minima, including competitors in the supplied halo."""
    objects = list(objects)
    indices = _native.route_post_select(_sites(objects), tuple(bounds), None)
    return _in_states([objects[i] for i in indices])


class Source:
    def __init__(self, raw_dir, fetcher):
        self.tags = osmtags.OsmTags(raw_dir, fetcher)
        self.cache = OrderedDict()
        self.lock = threading.Lock()

    def _cell(self, x, y):
        for attempt in (0, 1):
            version, remote = self.tags.version()
            key = version, x, y
            if key not in self.cache:
                box = (x*CELL_DEG, y*CELL_DEG, (x+1)*CELL_DEG, (y+1)*CELL_DEG)
                dy = HALO_M/110000.
                dx = dy/max(.25, dmath.cos(math.radians(max(abs(box[1]), abs(box[3]))+dy)))
                area = (box[0]-dx, box[1]-dy, box[2]+dx, box[3]+dy)
                try:
                    # Only materialize the selected dictionaries at the Python boundary.
                    ways = read_routes(self.tags, remote, area)
                    self.cache[key] = _in_states(_native.route_posts(list(_ways(ways)), box))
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

    def query(self, lon0, lat0, lon1, lat1, existing=()):
        # Explicit US refs only. Avoid an optional download outside US latitudes.
        if lon1 < -180 or lon0 > -60 or lat1 < 18 or lat0 > 72:
            return []
        result = []
        with self.lock:
            for x in range(math.floor(lon0/CELL_DEG), math.floor(lon1/CELL_DEG)+1):
                for y in range(math.floor(lat0/CELL_DEG), math.floor(lat1/CELL_DEG)+1):
                    result.extend(o for o in self._cell(x, y) if lon0 <= o['lon'] <= lon1 and lat0 <= o['lat'] <= lat1)
        shields = [o for o in existing if o.get('roadside', {}).get('type') == 'shield']
        if not shields or not result:
            return result
        kept = _native.route_post_select(_sites(result), None, _sites(shields, indexed=True))
        return [result[i] for i in kept]
