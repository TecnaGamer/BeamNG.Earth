"""A build's immutable snapshot of the drawn deck tops and the terrain lattice at its abutments."""
import functools
import hashlib
import os

import numpy as np

ON = os.environ.get("BNE_DECK_SEAT", "on") != "off"
FORMAT = 2
MAX_GRID_NODES = 400_000  # same limit as the exact deck hand-over
MAX_SOUP_VERTICES = 1_000_000
MAX_SOUP_TRIANGLES = 2_000_000


def active():
    import roadsys
    return ON and roadsys.CEIL


class InputsUnavailable(RuntimeError):
    """The requested build needs a deck or ground input that could not be read."""


def tile_elev(frame, sample, zoom, g, ground):
    """A road tile's physics ground (lifted under roads: grading.ROAD_LIFT), as its build has it: ground(frame, la,
    lo, the DEM at zoom, g) graded by g. sample: the DEM's sample(la, lo, zoom); ground: blockworker.ground."""
    import grading

    def elev(la, lo):
        z = ground(frame, la, lo, sample(la, lo, zoom), g)
        return g.apply(la, lo, z, grading.ROAD_LIFT) if g is not None else z
    elev.tag = ("tile", int(zoom), id(g))
    return elev


def road_tile_inputs(gx, gy, mapdata, sample, grader_for, view_for, ground, cells_m=None):
    """(tile, bridges, cells, cell keys) of geotile (gx, gy)'s road build, as it hands deck_faces its decks: the tile's
    frame and box (geotiles.geobox), its grader (grader_for(frame)), its ground (tile_elev at the tile's DEM zoom),
    its bridges view (view_for(frame, elev): the process's bridge chains in the tile's frame), its map cells
    (roads.cells_of_tile, cells_m round it: roads.OVERLAP). Every input explicit: the worker and the server pass their
    own state."""
    import dem as demmod
    import geotiles
    import mapcells
    import roads
    tile = geotiles.geobox(gx, gy)
    zoom = demmod.zoom_for(geotiles.centre(gx, gy)[0], 1.25, demmod.FINE_ZOOM)
    g = grader_for(tile.frame)
    elev = tile_elev(tile.frame, sample, zoom, g, ground)
    bridges = view_for(tile.frame, elev)
    keys = roads.cells_of_tile(tile.frame, tile, None, roads.OVERLAP if cells_m is None else cells_m)
    cells = [cd.layers.get("roads") for cd in mapcells.load_cells(mapdata, keys, ("roads",))]
    if any(cell is None for cell in cells):
        raise InputsUnavailable(f"road input unavailable for geotile {(gx, gy)}")
    return tile, bridges, cells, keys


def roads_box(tile):
    """The road tile's box as its build hands deck_faces it (roads.tile_bbox's x0, y0, x1, y1)."""
    import roads
    return roads.tile_bbox(tile, None)


def tiles_of_box(frame, box):
    """The geotiles (gx, gy) under the frame box, sorted."""
    import geotiles
    x0, y0, x1, y1 = box
    la, lo, _u = frame.enu_to_geodetic(np.array([x0, x1, x0, x1]), np.array([y0, y0, y1, y1]), np.zeros(4))
    ts = [geotiles.tile_of(float(a), float(b)) for a, b in zip(np.ravel(la), np.ravel(lo))]
    gxs, gys = [int(t[0]) for t in ts], [int(t[1]) for t in ts]
    west, east = min(gxs), max(gxs)
    width = 1 << geotiles.Z
    xs = range(west, east + 1)
    if east - west > width // 2:
        xs = (*range(west + 1), *range(east, width))
    if len(xs) * (max(gys) - min(gys) + 1) > 512:
        raise InputsUnavailable("deck end spans too many geotiles")
    return [(gx, gy) for gx in xs for gy in range(min(gys), max(gys) + 1)]


class Seat:
    """Plans for one job. Finish reading its inputs before publishing any of its plans."""

    def __init__(self, frame, cell_fn, ground_for, q, tops_for, box):
        import heightmap
        self.frame, self.cell_fn, self.box = frame, cell_fn, box
        self.q, self.s = float(q), float(heightmap.SQUARE)
        inputs = hashlib.sha256(repr((FORMAT, frame.lat0, frame.lon0, getattr(frame, "h0", 0.), self.q, self.s)).encode())
        # Multiple ends can use one tile. Keep these tops only while constructing this snapshot.
        tile_tops = functools.lru_cache(maxsize=64)(lambda gx, gy: self._tile(tops_for, gx, gy))
        self._raises, tops = {}, {}
        for b in self._end_boxes(box):
            nodes, hits = self._make(b, ground_for, tile_tops, inputs)
            for node, (target, before) in nodes.items():
                delta = target - before
                if delta > self._raises.get(node, 0.0):
                    self._raises[node] = delta
            for node, z in hits.items():
                tops.setdefault(node, z)
        self._tops = [(i, j, tops[i, j]) for i, j in sorted(tops)]
        self._raise_extent = None
        if self._raises:
            indices = np.asarray(list(self._raises))
            self._raise_extent = ((indices.min(axis=0) - 1) * self.s, (indices.max(axis=0) + 1) * self.s)
        self.key = ("deckseat", FORMAT, inputs.hexdigest())

    def _end_boxes(self, box):
        """The canonical boxes of the hand-over ends round the frame box (their own, snapped out to the lattice)."""
        import roadsys
        ends = roadsys.ends_for_box(self.frame, self.cell_fn, box)
        if ends is None:
            raise InputsUnavailable("deck ends unavailable")
        if not ends.count():
            return []
        s = self.s
        out = set()
        for b in ends.boxes(2.0 * s):
            snapped = (float(np.floor(b[0] / s) * s), float(np.floor(b[1] / s) * s),
                       float(np.ceil(b[2] / s) * s), float(np.ceil(b[3] / s) * s))
            if (snapped[2] + s >= box[0] and snapped[0] - s <= box[2] and
                    snapped[3] + s >= box[1] and snapped[1] - s <= box[3]):
                out.add(snapped)
        return sorted(out)

    def _tile(self, tops_for, gx, gy):
        """Project a required tile only once for all the ends using it."""
        import geotiles
        got = tops_for(gx, gy)
        if got[0] == "short":
            raise InputsUnavailable(f"drawn deck tops unavailable for {(gx, gy)}")
        if got[0] == "none" or not len(got[2]):
            return got[0], None, None, got[-1]
        if len(got[1]) > MAX_SOUP_VERTICES or len(got[2]) > MAX_SOUP_TRIANGLES:
            raise InputsUnavailable("deck tile exceeds the geometry budget")
        xyz = np.asarray(got[1], np.float64)
        tf = geotiles.geobox(gx, gy).frame
        la, lo, h = tf.enu_to_geodetic(xyz[:, 0], xyz[:, 1], xyz[:, 2])
        points = np.column_stack(self.frame.geodetic_to_enu(la, lo, h))
        return "ok", points, np.asarray(got[2], np.int64), got[-1]

    def _make(self, b, ground_for, tile_tops, inputs):
        import fast
        import heightmap
        import roadsys
        ends = roadsys.ends_for_box(self.frame, self.cell_fn, b)
        if ends is None:
            raise InputsUnavailable(f"deck ends unavailable for {b}")
        inputs.update(repr(b).encode())
        inputs.update(ends.ceil([], []).input())
        s, q = self.s, self.q
        i0, j0 = int(np.floor(b[0] / s)), int(np.floor(b[1] / s))
        nx, ny = int(np.floor(b[2] / s)) - i0 + 2, int(np.floor(b[3] / s)) - j0 + 2
        if nx * ny > MAX_GRID_NODES:
            raise InputsUnavailable(f"deck end grid exceeds {MAX_GRID_NODES} nodes")
        P, T = [], []
        nv = nt = 0
        for gx, gy in tiles_of_box(self.frame, b):
            status, points, tris, chain = tile_tops(gx, gy)
            inputs.update(repr((gx, gy, status, chain)).encode())
            if points is not None:
                nt += len(tris)
                if nv + len(points) > MAX_SOUP_VERTICES or nt > MAX_SOUP_TRIANGLES:
                    raise InputsUnavailable("deck end exceeds the geometry budget")
                P.append(points)
                T.append(tris + nv)
                nv += len(points)
        if not P:
            return {}, {}
        P, T = np.ascontiguousarray(np.vstack(P)), np.ascontiguousarray(np.vstack(T))
        xs, ys = heightmap.lattice_coords(i0, nx), heightmap.lattice_coords(j0, ny)
        pre, cut = ground_for(b)
        samples = {}

        def unseated(la, lo):
            before = pre(la, lo)
            samples["pre"] = before
            return cut(la, lo, before)

        el, u = heightmap.surface(self.frame, unseated, xs, ys)
        u = np.asarray(u, np.float64)
        zq = np.rint(u * (1.0 / q)) * q
        dg = np.asarray(samples["pre"], np.float64) - np.asarray(el, np.float64)
        for array in (P, T, u, zq, dg):
            inputs.update(repr(array.shape).encode())
            inputs.update(np.ascontiguousarray(array))
        M = np.zeros(len(T), np.int64)
        plan, tops = fast._ef.roadsys_seat_plan(ends, P, T, M, 0, i0, j0, s, np.ascontiguousarray(zq),
                                                 np.ascontiguousarray(dg))
        nodes = {(int(i), int(j)): (float(t), float(u[j - j0, i - i0])) for i, j, t in plan}
        return nodes, {(int(i), int(j)): float(t) for i, j, t in tops}

    def raises(self, box):
        """{(i, j): raise m} of the lattice nodes round the box the seat raises (the highest where plans meet)."""
        return self._raises

    def tops(self, box):
        """The snapshot's deck top samples in global lattice order."""
        return self._tops

    def apply_grid(self, u, i0, j0, box):
        """The terrain's final pass: u ([j, i] from lattice node (i0, j0)) raised at every planned node in it."""
        r = self.raises(box)
        ny, nx = u.shape
        for (i, j), delta in r.items():
            a, b = i - i0, j - j0
            if 0 <= a < nx and 0 <= b < ny:
                u[b, a] += delta
        return u

    def raise_at(self, e, n):
        """The raise at the frame points (e, n), interpolated on the terrain's own triangles (its diagonal by the global
        lattice parity) from the planned nodes' raises (0 elsewhere)."""
        e, n = np.asarray(e, np.float64), np.asarray(n, np.float64)
        out = np.zeros(e.shape)
        ok = np.isfinite(e) & np.isfinite(n)
        extent = getattr(self, "_raise_extent", None)
        if extent is not None:
            (x0, y0), (x1, y1) = extent
            ok &= (e >= x0) & (e <= x1) & (n >= y0) & (n <= y1)
        if not ok.any():
            return out
        s = self.s
        box = (float(e[ok].min()) - s, float(n[ok].min()) - s, float(e[ok].max()) + s, float(n[ok].max()) + s)
        r = self.raises(box)
        if not r:
            return out
        import fast
        xy = np.column_stack((e[ok], n[ok]))

        def nodes(points):
            return np.fromiter((r.get((int(i), int(j)), 0.0) for i, j in points / s), np.float64, len(points))

        out[ok] = fast._ef.cliff_terrain_sample(xy, s, nodes)
        return out


class ContentBands:
    """Conservative footprints for anchor-free content. Test a complete source run before tiling it.

    The snapped end boxes enclose every possible raised node. A square on either side can
    interpolate that node. Keep the neighbouring cell's boxes for spans with remote supports.
    """

    def __init__(self, frame, cell_fn):
        import roadsys
        import heightmap
        self.frame = frame

        @functools.lru_cache(maxsize=64)
        def boxes(key):
            ends = roadsys.ends_of_cell(frame, cell_fn, key)
            if ends is None:
                raise InputsUnavailable(f"deck ends unavailable for {key}")
            return ends.boxes(2.0 * heightmap.SQUARE)
        self.boxes = boxes

    def candidates(self, lo, hi, pad):
        import mapcells
        x0, y0 = lo - pad
        x1, y1 = hi + pad
        la, lon, _ = self.frame.enu_to_geodetic(np.array([x0, x0, x1, x1]), np.array([y0, y1, y0, y1]), 0.0)
        lon = (np.asarray(lon) - self.frame.lon0 + 180) % 360 - 180
        west, east = (np.array([lon.min(), lon.max()]) + self.frame.lon0 + 180) % 360 - 180
        keys = mapcells.cells_for_bbox(float(np.min(la)), west, float(np.max(la)), east, max_cells=128)
        for key in keys:
            for a, b, c, d in self.boxes(key):
                if c >= x0 and d >= y0 and a <= x1 and b <= y1:
                    yield (a - pad, b - pad, c + pad, d + pad)

    def intersects(self, points, pad=0.0, filled=False):
        """True for a source line crossing an end box, or a filled unit whose bounds overlap it."""
        import roads
        xy = np.asarray(points, np.float64)
        if not xy.size:
            return False
        xy = np.atleast_2d(xy)[:, :2]
        if not np.isfinite(xy).all():
            return True
        lo, hi = xy.min(axis=0), xy.max(axis=0)
        try:
            for box in self.candidates(lo, hi, pad):
                if filled or len(xy) == 1 or roads.clip_polyline(xy, *box):
                    return True
        except (ValueError, OverflowError):
            # An oversized or malformed footprint cannot be safely placed as a whole.
            return True
        return False

    def points(self, xy, pad=0.0):
        """One verdict per support, also for the end of a span owned by another tile."""
        xy = np.asarray(xy, np.float64).reshape(-1, 2)
        if not len(xy):
            return np.zeros(0, bool)
        hit = ~np.isfinite(xy).all(axis=1)
        good = xy[~hit]
        if len(good):
            try:
                for a, b, c, d in self.candidates(good.min(axis=0), good.max(axis=0), pad):
                    hit |= (xy[:, 0] >= a) & (xy[:, 0] <= c) & (xy[:, 1] >= b) & (xy[:, 1] <= d)
            except (ValueError, OverflowError):
                hit[~hit] = [self.intersects(p, pad) for p in good]
        return hit

    def rail_cells(self, cells):
        """Filter a rail feature before track, crossings and catenary are split among tiles."""
        import mapgeom
        out = []
        for f in cells:
            if f is not None and len(f) and "subtype" in f.attrs:
                keep = np.ones(len(f), bool)
                for i in np.flatnonzero(np.asarray(f.attrs["subtype"]) == "rail"):
                    for part in f.parts(i):
                        if part:
                            xy = np.column_stack(mapgeom.enu_xy(f, self.frame, np.asarray(part[0], np.float64)))
                            if self.intersects(xy, 16.0):
                                keep[i] = False
                                break
                f = mapgeom.take(f, keep)
            out.append(f)
        return out
