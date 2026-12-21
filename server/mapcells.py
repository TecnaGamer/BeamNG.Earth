"""The global data-cell grid of the map-data pipeline (docs/ARCHITECTURE.md "Map data").

Map data (roads, buildings, water, land use, land cover, canopy height) is fetched, cached and
handed out per *cell*: a Web-Mercator (EPSG:3857) XYZ tile at zoom ZOOM = 14, the same tiling the
imagery and elevation sources already use (USGS, EOX, Mapterhorn, AWS Terrain Tiles are XYZ
tiles), that the Meta/WRI canopy height files are cut in (quadkey level 10: one file holds exactly
16 x 16 cells), and that vector tile services use (z14 is their densest level). A cell key is
(z, x, y) with x east from -180 deg and y south from +85.0511 deg; it depends on nothing but a
position on the Earth (never on the anchor, the player or the load order), so the deterministic
content generators and v1.4 M6's global far tiles key on it directly: a tile of any shape asks
cells_for_bbox() for the cells under its footprint and merges their content by feature id.

Why z14 Web-Mercator and not a geodetic (lat/lon) grid or S2:
  * one source file never needs a partial cell on the canopy height side, and the imagery/DEM
    caches line up with it (a z14 cell = 16 x 16 z18 imagery tiles);
  * ~2.4 km at the equator, 1.9 km at 39 N, 1.2 km at 60 N: a few thousand buildings and road
    segments in a dense city, a few MB of compact arrays, one Overture row group or two per theme;
  * the area shrinks with cos(lat) like a geodetic grid's; S2 cells are more even in area but no
    data source is cut in them;
  * cells stop at +-85.0511 deg (MAX_LAT), as the imagery and the DEM do: no roads or buildings
    worth streaming lie beyond, and positions there have no cell (cell_of raises ValueError).

Cells never cross the antimeridian (x wraps modulo 2**z). The local frame of a cell is the ENU
tangent plane at its centre (geodesy.EnuFrame(lat_c, lon_c, 0)), in metres: east, north.
"""
import math
from typing import NamedTuple

import numpy as np
import dmath
import dnp

ZOOM = 14
MAX_LAT = 85.0511287798066          # Web-Mercator latitude limit (y in [0, 2**z))
EARTH_CIRC = 40075016.686           # m, equatorial circumference (Web-Mercator scale)


def _lat_of(yf, n):
    """Latitude of the fractional tile row yf (0 = north edge) at n tiles per axis."""
    return math.degrees(dmath.atan(dmath.sinh(math.pi * (1.0 - 2.0 * yf / n))))


def tile_xy(lat, lon, z=ZOOM):
    """Fractional Web-Mercator tile coordinates (x east, y south) of lat/lon at zoom z (arrays ok)."""
    n = 2.0 ** z
    lat = np.clip(np.asarray(lat, np.float64), -MAX_LAT, MAX_LAT)
    x = (np.asarray(lon, np.float64) / 360.0 + 0.5) * n
    y = (0.5 - dnp.arcsinh(dnp.tan(np.radians(lat))) / (2 * np.pi)) * n
    return x, y


class CellKey(NamedTuple):
    """A global data cell: Web-Mercator tile (z, x, y). str() is 'z/x/y' (also its cache path)."""
    z: int
    x: int
    y: int

    def __str__(self):
        return f"{self.z}/{self.x}/{self.y}"

    @property
    def n(self):
        return 1 << self.z

    def bounds(self):
        """(lon0, lat0, lon1, lat1): west, south, east, north edges in degrees."""
        n = self.n
        return (self.x / n * 360.0 - 180.0, _lat_of(self.y + 1, n),
                (self.x + 1) / n * 360.0 - 180.0, _lat_of(self.y, n))

    def center(self):
        """(lat, lon) of the cell's Web-Mercator centre: the origin of its local ENU frame."""
        n = self.n
        return _lat_of(self.y + 0.5, n), (self.x + 0.5) / n * 360.0 - 180.0

    def quadkey(self):
        """Bing quadkey (one digit per level), as the Meta/WRI canopy files are named."""
        d = []
        for i in range(self.z, 0, -1):
            m = 1 << (i - 1)
            d.append(str((1 if self.x & m else 0) + (2 if self.y & m else 0)))
        return "".join(d)

    def parent(self, z):
        """The cell containing this one at zoom z <= self.z."""
        if z > self.z:
            raise ValueError(f"zoom {z} is finer than {self.z}")
        s = self.z - z
        return CellKey(z, self.x >> s, self.y >> s)

    def size_m(self):
        """(width, height) in metres on the ground, at the cell's centre latitude."""
        lat, _ = self.center()
        e = EARTH_CIRC / self.n * dmath.cos(math.radians(lat))
        return e, e

    def neighbours(self):
        """The 8 cells around this one (x wraps; none beyond the poles' rows), in a fixed order."""
        out = []
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                if (dx or dy) and 0 <= self.y + dy < self.n:
                    out.append(CellKey(self.z, (self.x + dx) % self.n, self.y + dy))
        return out


def check(key):
    """The key, if it is a valid cell (0 <= x, y < 2**z); ValueError otherwise."""
    z, x, y = key
    if not (0 <= z <= 24 and 0 <= x < (1 << z) and 0 <= y < (1 << z)):
        raise ValueError(f"cell key out of range: {tuple(key)!r}")
    return key


def parse(text):
    """'z/x/y' (or 'z_x_y') -> CellKey, checked."""
    parts = str(text).replace("_", "/").split("/")
    if len(parts) != 3:
        raise ValueError(f"not a cell key: {text!r}")
    z, x, y = (int(p) for p in parts)
    return check(CellKey(z, x, y))


# Edges are exact: column x holds lon0 <= lon < lon1 and row y holds lat0 < lat <= lat1, with the
# edges as CellKey.bounds() computes them (a point on an edge belongs to the cell east / south of it).
# The tile formula alone is off by one for ~1 in 7 points that lie exactly on a north edge (its
# atan / asinh round trip is not exact), so a floor within EDGE_EPS of an integer is checked against
# the edges themselves.
EDGE_EPS = 1e-6                     # tile units (~2 mm at z14)


def _lon_of(x, n):
    return x / n * 360.0 - 180.0


MAPCELLS_KERNEL = 637       # earthfast mapcells_xy / mapcells_cell (native/earthfast/src/mapcells.rs)


def cell_of(lat, lon, z=ZOOM):
    """The cell containing lat/lon (a point on an edge belongs to the cell east / south of it, exactly
    as CellKey.bounds() puts the edge; 180 E wraps to x = 0). Native: mapcells.rs mapcells_cell."""
    import fast
    x, y = fast._ef.mapcells_cell(float(lat), float(lon), int(z))
    return CellKey(z, x, y)


def cells_xy(lat, lon, z=ZOOM):
    """(x, y) int64 arrays of the cells of arrays of points at zoom z: cell_of's cells (the tile formula, its exact
    edge rules within EDGE_EPS of an edge), no Python object a point (native: mapcells.rs mapcells_xy; road planning
    asked cell_of point by point ~60000 times per 16 city road tiles, 2026-10-26; the ground under the decks grouped
    its points one CellKey each, 2026-11-26). ValueError for a latitude beyond MAX_LAT."""
    import fast
    lat = np.ascontiguousarray(np.asarray(lat, np.float64).ravel())
    lon = np.ascontiguousarray(np.asarray(lon, np.float64).ravel())
    if not len(lat):
        return np.zeros(0, np.int64), np.zeros(0, np.int64)
    return fast._ef.mapcells_xy(lat, lon, int(z))


def cells_of(lat, lon, z=ZOOM):
    """[cell_of(lat[i], lon[i])] for arrays of points, at once (cells_xy)."""
    xs, ys = cells_xy(lat, lon, z)
    return [CellKey(z, cx, cy) for cx, cy in zip(xs.tolist(), ys.tolist())]


class CellBudgetExceeded(ValueError):
    """A spatial query exceeds its fixed map-cell budget."""


def _coverage():
    import fast
    fast.require(703, "map cell coverage")
    if getattr(fast._ef, "MAP_COVERAGE_ABI", None) != 1:
        raise fast.NativeMissing("map cell coverage needs a rebuilt earthfast")
    return fast._ef


def cells_for_bbox(lat0, lon0, lat1, lon1, z=ZOOM, max_cells=4096):
    """Every cell that intersects the lat/lon box (west lon0 to east lon1; lon1 < lon0 crosses the
    antimeridian), in row-major order (north to south, west to east), each once. Latitudes are
    clamped to MAX_LAT; a box entirely beyond it has no cells. Raises ValueError for more than
    max_cells cells."""
    n = 1 << z
    ix0, ix1, iy0, iy1 = _coverage().mapcells_box(lat0, lon0, lat1, lon1, z)
    if iy1 < iy0:
        return []
    count = (ix1 - ix0 + 1) * (iy1 - iy0 + 1)
    if count > max_cells:
        raise CellBudgetExceeded(f"{count} cells in the box (max {max_cells})")
    return [CellKey(z, ix % n, iy) for iy in range(iy0, iy1 + 1) for ix in range(ix0, ix1 + 1)]


def cells_for_coords(lat, lon, origin_lon, max_cells=4096):
    """Cells under a local footprint, with west and east measured around its frame origin."""
    lon = np.asarray(lon)
    local = np.where(lon < origin_lon - 180., lon + 360., np.where(lon > origin_lon + 180., lon - 360., lon))
    west, east = float(local.min()), float(local.max())
    if west < -180.:
        west += 360.
    if east > 180.:
        east -= 360.
    return cells_for_bbox(float(np.min(lat)), west, float(np.max(lat)), east, max_cells=max_cells)


def cells_for_frame_box(frame, box, pad=0., max_cells=4096):
    x0, y0, x1, y1 = box
    la, lo, _ = frame.enu_to_geodetic(np.array([x0 - pad, x1 + pad, x1 + pad, x0 - pad]),
                                      np.array([y0 - pad, y0 - pad, y1 + pad, y1 + pad]), 0.)
    return cells_for_coords(la, lo, frame.lon0, max_cells)


def bbox_ranges(lat0, lon0, lat1, lon1, z=ZOOM):
    """cells_for_bbox of many boxes at once (arrays): per box its columns ix0..ix1 (wrapped mod 2**z) and rows
    iy0..iy1, the same cells (an empty row range where it has none). For small boxes only: a box of more than 4096
    cells raises ValueError, as cells_for_bbox does."""
    arrays = np.broadcast_arrays(*(np.asarray(v, np.float64) for v in (lat0, lon0, lat1, lon1)))
    values = _coverage().mapcells_ranges(*(v.ravel() for v in arrays), z)
    return tuple(v.reshape(arrays[0].shape) for v in values)


def cells_for_points(lat, lon, pad_lat=0.0, pad_lon=0.0, z=ZOOM, max_cells=4096):
    """The cells of the points' box (cells_for_bbox, padded), or, for points spread farther apart than max_cells
    cells (a long road; one that runs to a pole, its longitudes all round the globe: the South Pole Traverse), the
    cells around each point (cells_near_points). Points past MAX_LAT have none."""
    lat = np.asarray(lat, np.float64).ravel()
    lon = np.asarray(lon, np.float64).ravel()
    if not lat.size:
        return []
    try:
        return cells_for_bbox(float(lat.min()) - pad_lat, float(lon.min()) - pad_lon,
                              float(lat.max()) + pad_lat, float(lon.max()) + pad_lon, z, max_cells)
    except ValueError:
        m = np.abs(lat) <= MAX_LAT + pad_lat
        return cells_near_points(lat[m], lon[m], pad_lat, pad_lon, z)


def cells_near_points(lat, lon, pad_lat, pad_lon, z=ZOOM):
    """The cells that intersect the box [lat - pad_lat, lat + pad_lat] x [lon - pad_lon, lon + pad_lon] of any
    point, in row-major order like cells_for_bbox (a subset of the points' bbox cells, perhaps a cell more on an
    exact edge). For points spread far apart: a straight 27 km track has two vertices, and their bbox ~240 cells."""
    n = 1 << z
    lat = np.asarray(lat, np.float64).ravel()
    lon = np.asarray(lon, np.float64).ravel()
    if not lat.size:
        return []
    x0, y1 = tile_xy(lat - pad_lat, lon - pad_lon, z)
    x1, y0 = tile_xy(lat + pad_lat, lon + pad_lon, z)
    ix0, ix1 = np.floor(x0).astype(np.int64), np.floor(x1).astype(np.int64)
    iy0 = np.clip(np.floor(y0).astype(np.int64), 0, n - 1)
    iy1 = np.clip(np.floor(y1).astype(np.int64), 0, n - 1)
    keys = set()
    for dx in range(int((ix1 - ix0).max()) + 1):
        for dy in range(int((iy1 - iy0).max()) + 1):
            ok = (ix0 + dx <= ix1) & (iy0 + dy <= iy1)
            keys.update(zip(((ix0[ok] + dx) % n).tolist(), (iy0[ok] + dy).tolist()))
    return [CellKey(z, x, y) for y, x in sorted((y, x) for x, y in keys)]


def owner(lon_c, lat_c, z=ZOOM):
    """Cell x, y arrays of the cells that own points (lon_c, lat_c): a feature that spans several
    cells is listed in each of them, and owned by the one containing its bbox centre (so a
    generator that builds only the owned features of each cell builds every feature once). Edges
    as cell_of(), except that a centre at exactly 180 E belongs to the last column: only that cell
    lists such a feature (its box ends at 180; the first column's starts at -180)."""
    lon, lat = np.asarray(lon_c, np.float64), np.asarray(lat_c, np.float64)
    x, y = _coverage().mapcells_owner(lon.ravel(), lat.ravel(), z)
    return x.reshape(lon.shape), y.reshape(lat.shape)


def load_cells(md, keys, layers, kind="demand"):
    """[md.cell(key, layers, kind) for key in keys] with the cells' layers loaded side by side (MapData.cells); one
    after another for a map data without it (the tests' stand-ins)."""
    many = getattr(md, "cells", None)
    if many is None:
        return [md.cell(k, layers=layers, kind=kind) for k in keys]
    return many(list(keys), layers, kind)
