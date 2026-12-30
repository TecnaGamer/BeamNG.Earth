"""Stable, bounded source neighbourhoods for sign placement; road generation is unchanged."""
from collections import OrderedDict
import threading

import numpy as np
import fast

import mapcells
import mapgeom


MARGIN_M = 320.                 # neighbouring pavement around the full sign approach
MAX_CONTEXTS = 12
MAX_BYTES = 64 * 1024 * 1024


def native():
    fast.require(735, "sign pavement")
    if getattr(fast._ef, "SIGN_PAVEMENT_ABI", None) != 1:
        raise fast.NativeMissing("sign pavement needs SIGN_PAVEMENT_ABI 1")
    return fast._ef


def cells_near(points, margin):
    lat = points[:, 1]
    pad, lon_pad = native().sign_padding(lat.tobytes(), margin)
    return tuple(mapcells.cells_near_points(lat, points[:, 0], pad, lon_pad))


def merge(cells):
    """Whole source features and their rules, once by ID, in deterministic cell order."""
    cells = [f for f in cells if f is not None]
    names = [f.ids.tolist() if isinstance(f.ids, np.ndarray) and f.ids.dtype.kind == 'U'
             else list(map(str, f.ids)) for f in cells]
    geometry = [(np.asarray(f.kind, np.uint8).tobytes(), f.part_off.tolist(), f.ring_off.tolist(),
                 f.coord_off.tolist(), np.asarray(f.lonlat, float).tobytes()) for f in cells]
    ids, groups, (kind, parts, rings, coords, xy) = native().sign_features(names, geometry)
    sources = [(cells[c], np.asarray(dst), np.asarray(src), remap) for c, dst, src, remap in groups]
    out = mapgeom.Features('roads', np.array(ids, dtype=str), np.frombuffer(kind, np.uint8).copy(),
                           np.asarray(parts, np.int64), np.asarray(rings, np.int64), np.asarray(coords, np.int64),
                           np.frombuffer(xy, float).reshape(-1, 2))
    for name in sorted({k for f, _, _, _ in sources for k in f.attrs}):
        cols = [(f.attrs[name], dsts, srcs) for f, dsts, srcs, _ in sources if name in f.attrs]
        dtype = np.result_type(*[col.dtype for col, _, _ in cols])
        missing = '' if dtype.kind in 'US' else (np.nan if dtype.kind in 'fc' else 0)
        merged = np.full(len(ids), missing, dtype=dtype)
        for col, dsts, srcs in cols:
            merged[dsts] = col[srcs]
        out.attrs[name] = merged
    for name in sorted({k for f, _, _, _ in sources for k in f.rules}):
        tables = [(f.rules[name], remap) for f, _, _, remap in sources if name in f.rules]
        fi, rows, order = native().sign_rules([(r, t.feature.tolist()) for t, r in tables])

        # Reuse the gather indices across values and both ends of every span.
        rows = [np.asarray(idx, np.intp) for idx in rows]
        order = np.asarray(order, np.intp)

        def gather(column, dtype=None):
            values = [getattr(t, column)[idx] for (t, _), idx in zip(tables, rows)]
            return np.concatenate(values, dtype=dtype)[order]

        out.rules[name] = mapgeom.RuleTable(np.asarray(fi, np.int32), gather("value"),
                                           gather("start", np.float32), gather("end", np.float32))
    return out


class Context:
    def __init__(self, cell):
        self.cell = cell
        self.cache = OrderedDict()
        self.bytes = 0
        self.lock = threading.RLock()

    def around(self, points):
        """One stable neighbourhood for a whole source line or an OSM exit approach."""
        points = np.asarray(points, float)
        if not len(points):
            return mapgeom.empty('roads')
        keys = cells_near(points, MARGIN_M)
        with self.lock:
            got = self.cache.get(keys)
            if got is None:
                context = merge([self.cell(key) for key in keys])
                # Reserve space for derived pavement outlines as well as source arrays.
                size = 3 * sum(a.nbytes for a in context.to_arrays('').values())
                got = context, size
                self.cache[keys] = got
                self.bytes += size
                while (len(self.cache) > MAX_CONTEXTS or self.bytes > MAX_BYTES) and len(self.cache) > 1:
                    _, (_, old_size) = self.cache.popitem(last=False)
                    self.bytes -= old_size
            else:
                self.cache.move_to_end(keys)
            return got[0]
