"""Stable, bounded source neighbourhoods for sign placement; road generation is unchanged."""
from collections import OrderedDict
import threading

import numpy as np
import dnp

import mapcells
import mapgeom


MARGIN_M = 320.                 # neighbouring pavement around the full sign approach
MAX_CONTEXTS = 12
MAX_BYTES = 64 * 1024 * 1024


def merge(cells):
    """Whole source features and their rules, once by ID, in deterministic cell order."""
    rows = {}
    for feats in cells:
        if feats is not None:
            for i, fid in enumerate(feats.ids):
                rows.setdefault(str(fid), (feats, i))
    ids = sorted(rows)
    ordered = [rows[fid] for fid in ids]
    by_source = {}
    for dst, (feats, src) in enumerate(ordered):
        _, dsts, srcs = by_source.setdefault(id(feats), (feats, [], []))
        dsts.append(dst)
        srcs.append(src)
    sources = []
    for feats, dsts, srcs in by_source.values():
        remap = np.full(len(feats), -1, np.int32)
        remap[srcs] = dsts
        sources.append((feats, np.asarray(dsts), np.asarray(srcs), remap))

    out = mapgeom.build('roads', np.array(ids, dtype=str),
                        [(int(f.kind[i]), f.parts(i)) for f, i in ordered])
    for name in sorted({k for f, _, _, _ in sources for k in f.attrs}):
        cols = [(f.attrs[name], dsts, srcs) for f, dsts, srcs, _ in sources if name in f.attrs]
        dtype = np.result_type(*[col.dtype for col, _, _ in cols])
        missing = '' if dtype.kind in 'US' else (np.nan if dtype.kind in 'fc' else 0)
        merged = np.full(len(ids), missing, dtype=dtype)
        for col, dsts, srcs in cols:
            merged[dsts] = col[srcs]
        out.attrs[name] = merged
    for name in sorted({k for f, _, _, _ in sources for k in f.rules}):
        fi, values, starts, ends = [], [], [], []
        for f, _, _, remap in sources:
            if (table := f.rules.get(name)) is None:
                continue
            rows = np.flatnonzero((table.feature >= 0) & (table.feature < len(remap)))
            index = remap[table.feature[rows]]
            keep = index >= 0
            rows = rows[keep]
            fi.append(index[keep])
            values.append(table.value[rows])
            starts.append(table.start[rows])
            ends.append(table.end[rows])
        fi = np.concatenate(fi)
        order = np.argsort(fi, kind='stable')
        # Retain each feature's own rule row order when grouping rows by output feature.
        out.rules[name] = mapgeom.RuleTable(fi[order], np.concatenate(values)[order],
                                          np.concatenate(starts, dtype=np.float32)[order],
                                          np.concatenate(ends, dtype=np.float32)[order])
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
        pad = MARGIN_M / 110540.
        lon_pad = pad / max(.01, float(dnp.cos(np.radians(points[:, 1])).min()))
        keys = tuple(mapcells.cells_near_points(points[:, 1], points[:, 0], pad, lon_pad))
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
