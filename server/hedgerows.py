"""France's hedgerows: IGN BD TOPO `haie` (Etalab Licence Ouverte 2.0), the mapped lines of hedges and windbreaks, as
trees and bushes along them (PR #1425, Madderose).

The records of a z14 map cell flow as France's measured buildings do (bdtopo.Source: the same WFS, lane, background
download, disk and memory cache): vegetation.py asks for them as a cell's build starts, waits a bounded time before it
places them, and a cell built without them is not kept (Vegetation._short). earthfast.hedge_items places the items:
one every 2.4 m along a line, off roads, buildings and water, as tall as the canopy heights or the record say; cypress,
olives and bushes in the Mediterranean climate (vegetation.mediterranean), broadleaved trees and bushes elsewhere.

Off: BNE_BDTOPO_HAIE=off. Outside France nothing is asked and nothing changes.
"""
import math
import os

import numpy as np

import bdtopo

ON = os.environ.get("BNE_BDTOPO_HAIE", "on") != "off"
VERSION = 1                     # the records' layout on disk
FIELDS_NPZ = ("line_off", "lonlat", "h")


def parse(features):
    """The arrays (line_off, lonlat, h) of BD TOPO `haie` GeoJSON features (CRS:84): the lines of 2 finite points or
    more, h their height (m, 0 none said). Pure."""
    coords, off, hs = [], [0], []
    for f in features or ():
        g = f.get("geometry") if isinstance(f, dict) else None
        cs = g.get("coordinates") if isinstance(g, dict) else None
        if not isinstance(cs, list) or not cs:
            continue
        kind = g.get("type")
        lines = [cs] if kind == "LineString" else cs if kind == "MultiLineString" else ()
        h = bdtopo._num((f.get("properties") or {}).get("hauteur"))
        for line in lines:
            try:
                arr = np.asarray([(float(p[0]), float(p[1])) for p in line], np.float64)
            except (TypeError, ValueError, IndexError):
                continue
            if len(arr) < 2 or not np.isfinite(arr).all():
                continue
            coords.append(arr)
            off.append(off[-1] + len(arr))
            hs.append(h if math.isfinite(h) and h > 0.0 else 0.0)
    return {"line_off": np.asarray(off, np.int64),
            "lonlat": np.ascontiguousarray(np.concatenate(coords)) if coords else np.zeros((0, 2), np.float64),
            "h": np.asarray(hs, np.float32)}


class Records:
    """A cell's hedge lines (FIELDS_NPZ arrays)."""

    def __init__(self, arrays):
        self.line_off = np.ascontiguousarray(arrays["line_off"], np.int64)
        self.lonlat = np.ascontiguousarray(arrays["lonlat"], np.float64)
        self.h = np.ascontiguousarray(arrays["h"], np.float32)
        self.n = len(self.h)


EMPTY = Records(parse(()))


class Source(bdtopo.Source):
    NAME, FOLDER, FIELDS_NPZ, EMPTY = "haie", ("bdtopo", f"haie_v{VERSION}"), FIELDS_NPZ, EMPTY
    TYPENAME, FIELDS, SORTBY = "BDTOPO_V3:haie", "geometrie,cleabs,hauteur", "cleabs"

    @staticmethod
    def on():
        return ON

    @staticmethod
    def parse(features):
        return parse(features)

    @staticmethod
    def records(arrays):
        return Records(arrays)


def credited_near(cache_dir, lat, lon, near_m):
    """bdtopo.credited_near for this layer's cells."""
    return bdtopo.credited_near(cache_dir, lat, lon, near_m, Source)


def items(recs, chm, hs, blocked, bounds):
    """(vegetation.Items, mask) of a cell's Records: hs the canopy heights (m) and blocked the pixels no plant stands on,
    both on the canopy grid chm; mask: the pixels the hedges take (nothing else is scattered there), None without any.
    Pure."""
    import vegetation as veg
    if recs is None or recs.n == 0:
        return veg._empty(), None
    first = recs.lonlat[recs.line_off[:-1]]
    med = veg.mediterranean(first[:, 1], first[:, 0])       # (a line's climate: its first point's)
    lon, lat, h, rad, kind, grp, rank, yaw, scale, mask = bdtopo.native("hedge_items")(
        recs.line_off, recs.lonlat, recs.h, np.ascontiguousarray(med, bool), np.ascontiguousarray(hs, np.float32),
        np.ascontiguousarray(blocked, bool), (float(chm.x0), float(chm.y0), float(chm.dx), float(chm.dy)),
        tuple(float(v) for v in bounds), (veg.G_CYPRESS, veg.G_OLIVE, veg.G_DECIDUOUS, veg.G_SHRUB),
        (veg.KIND_TREE, veg.KIND_BUSH))
    if not len(lon):
        return veg._empty(), None
    return veg.Items(lon, lat, h, rad, kind, grp, rank, yaw, scale), mask
