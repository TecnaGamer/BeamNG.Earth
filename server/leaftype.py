"""The forests' leaf type at a point: the conifers' and the evergreen broadleaves' shares of the forest around it, from
the Copernicus Global Land Service's Land Cover 100 m, collection 3, epoch 2019, Forest Type layer (Buchhorn et al.
2020, CC BY 4.0), counted per 0.05 degree pixel by tools/build_leaftype.py (leaftype_2019.png beside the modules: an
LA PNG from 180 W, 90 N, band 0 the conifers' share 0-250, band 1 the evergreen broadleaves', 255 too little forest to
say). Vegetation uses the two bands together to recognise predominantly deciduous woods."""
import functools
import hashlib
import os
import threading

import numpy as np

_DIR = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(_DIR, "leaftype_2019.png")
# The maps averaged where more than one has a say, each alone where only it has one. Only LC100 ships for now.
# (39, PR #1545) ESA's CCI Land Cover map of 2020 (C3S), the same layout, was a second one (against the national
# forest inventories' plots, EU-Forest, 675 one-degree cells in Europe, the conifer share's error 0.185 for the mean of the two, 0.201 for
# LC100 alone); its builder now reads CCI Land Cover v2.0.7, 2015, from CEDA (tools/build_leaftype_cci.py ->
# leaftype_cci_2015.png: "any purpose" with the acknowledgement, SOURCES.md), and that map joins PATHS only once it is
# built and shipped (tools/build_app.py, SOURCES.md's table and the species rules' data files with it). A listed map
# that is missing raises: a checkout without one must not quietly build another world.
PATHS = (PATH,)
SIZE = (7200, 3600)     # (width, height): 0.05 degrees over the globe
MODE = "LA"             # band 0 the conifers' share, band 1 the evergreen broadleaves'
NONE = 255

_grids = {}         # path -> (h, w, 2) uint8
_ids = {}           # (path, mtime, size) -> its sha256 (forest_id)
_lock = threading.Lock()


def _load(path=PATH):
    with _lock:
        if path not in _grids:
            import staticmaps

            def decode():
                return staticmaps.decode_png(path, SIZE, MODE, np.uint8)
            g = staticmaps.mapped(path, decode)      # (shared with the worker processes)
            staticmaps.expect(g, (SIZE[1], SIZE[0], 2), np.uint8, os.path.basename(path))
            _grids[path] = g                          # (only a map that loaded and passed: a failure is not kept)
        return _grids[path]


def _bilinear(lat, lon, band):
    """Per point: band's share (0-1), the mean of the maps (PATHS) that have a say there; NaN where none has."""
    import staticmaps
    lat, lon = staticmaps.points(lat, lon)
    if band not in (0, 1, "evergreen"):
        raise ValueError(f"leaftype: unknown band {band!r}")
    num, n = 0.0, 0
    for path in PATHS:
        v = _bilinear1(lat, lon, band, path)
        ok = ~np.isnan(v)
        num = num + np.where(ok, v, 0.0)
        n = n + ok
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(np.asarray(n) > 0, num / np.maximum(n, 1), np.nan)


def _bilinear1(lat, lon, band, path):
    """Per point: one map's band share (0-1), bilinear between the pixels' centres over those with a say; NaN where
    none of the four has one."""
    g = _load(path)
    h, w = g.shape[:2]
    res = 180.0 / h
    fy = (90.0 - lat) / res - 0.5
    fx = ((lon + 180.0) % 360.0) / res - 0.5
    y0, x0 = np.floor(fy).astype(np.int64), np.floor(fx).astype(np.int64)
    ty, tx = fy - y0, fx - x0
    num = np.zeros(lat.shape)
    den = np.zeros(lat.shape)
    for dy, wy in ((0, 1.0 - ty), (1, ty)):
        j = np.clip(y0 + dy, 0, h - 1)
        for dx, wx in ((0, 1.0 - tx), (1, tx)):
            i = (x0 + dx) % w
            if band == "evergreen":
                # Both bands in one lookup. Check no-data before adding, and never add as uint8.
                a, b = g[j, i, 0], g[j, i, 1]
                ok = (a != NONE) & (b != NONE)
                v = a.astype(np.float64) + b
            else:
                v = g[j, i, band]
                ok = v != NONE
            wt = np.where(ok, wy * wx, 0.0)
            num += wt * np.where(ok, v, 0) / 250.0
            den += wt
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(den > 1e-9, num / np.maximum(den, 1e-9), np.nan)


def evergreen_share(lat, lon):
    """Conifers plus evergreen broadleaves in the global forest type maps. NaN where no map has forest."""
    return np.minimum(1.0, _bilinear(lat, lon, "evergreen"))


@functools.lru_cache(maxsize=1)
def forest_id(paths):
    """The bundled forest maps are immutable for this run. Key vegetation cells by their contents."""
    ids = []
    for path in paths:
        st = os.stat(path)
        k = (path, st.st_mtime_ns, st.st_size)      # (asked at every cell lookup: 2.4 MB hashed once a process)
        got = _ids.get(k)
        if got is None:
            with open(path, "rb") as f:
                got = _ids[k] = hashlib.sha256(f.read()).hexdigest()
        ids.append(got)
    return tuple(ids)


TREEGENUS_WEIGHT = 0.5     # (39) Europe: ForestPaths' genus map's share against the two maps' mean


def conifer_share(lat, lon):
    """Per point: the conifers' share of the forest (0-1); NaN where there is no forest about (the caller's rule).
    (39) In Europe the genus map's (treegenus.py, ForestPaths 2020, 10 m) and the leaf type maps' mean (PATHS: LC100
    alone for now), half and half. Measured by PR #1545 with LC100 and CCI 2020 both listed, against the national
    inventories' areas (England 0.33, France 0.32, Poland 0.70, Saxony 0.63, Baden-Wurttemberg 0.52) the error
    0.050 for this mix, 0.062 for the genus map alone, 0.104 for LC100 and CCI 2020 (England 0.61); against EU-Forest's plots (half of them, the other half unseen) 0.110 (the genus map was trained on
    such plots: not an independent score)."""
    m = _bilinear(lat, lon, 0)
    import treegenus
    g = np.reshape(treegenus.conifer_share(lat, lon), np.shape(m))
    both = ~np.isnan(m) & ~np.isnan(g)
    out = np.where(np.isnan(m), g, m)
    return np.where(both, TREEGENUS_WEIGHT * g + (1.0 - TREEGENUS_WEIGHT) * m, out)


def evergreen_broad_share(lat, lon):
    """Per point: the evergreen broadleaves' share of the forest (0-1); NaN where there is no forest about."""
    return _bilinear(lat, lon, 1)
