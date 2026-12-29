"""A build's immutable snapshot of the drawn deck tops and the terrain lattice at its abutments."""
import functools
import hashlib
import os
from itertools import chain

import numpy as np

import revisit

ON = os.environ.get("BNE_DECK_SEAT", "on") != "off"
FORMAT = 5
MAX_GRID_NODES = 400_000  # same limit as the exact deck hand-over
MAX_SOUP_VERTICES = 1_000_000
MAX_SOUP_TRIANGLES = 2_000_000


def active():
    import roadsys
    return ON and roadsys.CEIL


def tile_elev(frame, sample, zoom, g, ground):
    """A road tile's physics ground (lifted under roads: grading.ROAD_LIFT), as its build has it: ground(frame, la,
    lo, the DEM at zoom, g) graded by g. sample: the DEM's sample(la, lo, zoom); ground: blockworker.ground."""
    import grading

    def elev(la, lo):
        z = ground(frame, la, lo, sample(la, lo, zoom), g)
        return g.apply(la, lo, z, grading.ROAD_LIFT) if g is not None else z
    elev.tag = ("tile", int(zoom), id(g))
    return elev


def tiles_of_box(frame, box):
    """The geotiles (gx, gy) under the frame box, sorted. Empty if the end exceeds the tile budget."""
    import geotiles
    x0, y0, x1, y1 = box
    la, lo, _u = frame.enu_to_geodetic(np.array([x0, x1, x0, x1]), np.array([y0, y0, y1, y1]), np.zeros(4))
    ts = [geotiles.tile_of(float(a), float(b)) for a, b in zip(np.ravel(la), np.ravel(lo))]
    gxs, gys = [int(t[0]) for t in ts], [int(t[1]) for t in ts]
    west, east = min(gxs), max(gxs)
    width = 1 << geotiles.Z
    columns = [range(west, east + 1)]
    if east - west > width // 2:
        columns = [range(west + 1), range(east, width)]
    rows = range(min(gys), max(gys) + 1)
    if sum(map(len, columns)) * len(rows) > 512:
        return []
    return [(gx, gy) for gx in chain.from_iterable(columns) for gy in rows]


class Seat:
    """Plans for one job. A snapshot built with stand-in inputs has no final cache key."""

    def __init__(self, frame, cell_fn, ground_for, q, tops_for, box):
        import heightmap
        self.frame, self.cell_fn, self.box = frame, cell_fn, box
        self.q, self.s = float(q), float(heightmap.SQUARE)
        inputs = hashlib.sha256(repr((FORMAT, frame.lat0, frame.lon0, getattr(frame, "h0", 0.), self.q, self.s)).encode())
        self._raises, tops = {}, {}
        with revisit.scope() as reads:
            for b in self._end_boxes(box):
                try:
                    nodes, hits = self._make(b, ground_for, tops_for, inputs)
                except OSError:  # An unavailable top or ground sample affects this end only.
                    revisit.fault()
                    continue
                for node, (target, before) in nodes.items():
                    delta = target - before
                    if delta > self._raises.get(node, 0.0):
                        self._raises[node] = delta
                for node, z in hits.items():
                    tops.setdefault(node, z)
        self._tops = [(i, j, tops[i, j]) for i, j in sorted(tops)]
        self._set_extent()
        self.cacheable = reads.complete
        self.key = ("deckseat", FORMAT, inputs.hexdigest()) if reads.inputs_complete else None

    def snapshot(self):
        """This seat as plain data for Seat.again, in another process of this session (blockworker._build's seat_kept):
        None unless every input was there (cacheable)."""
        if self.key is None or not self.cacheable:
            return None
        r = self._raises
        return {"key": self.key, "q": self.q, "box": tuple(map(float, self.box)),
                "raises": (np.array(list(r), np.int64).reshape(-1, 2), np.array(list(r.values()), np.float64)),
                "tops": (np.array([t[:2] for t in self._tops], np.int64).reshape(-1, 2),
                         np.array([t[2] for t in self._tops], np.float64))}

    @classmethod
    def again(cls, frame, cell_fn, q, box, kept):
        """The seat snapshot() was taken of, nothing read or solved: the caller has checked that no input changed
        (blockcache.ground_guard). None when it is another box's or quantum's."""
        import heightmap
        if kept["q"] != float(q) or kept["box"] != tuple(map(float, box)):
            return None
        self = cls.__new__(cls)
        self.frame, self.cell_fn, self.box = frame, cell_fn, box
        self.q, self.s = float(q), float(heightmap.SQUARE)
        (at, dz), (top_at, z) = kept["raises"], kept["tops"]
        self._raises = {(i, j): d for (i, j), d in zip(at.tolist(), dz.tolist())}
        self._tops = [(i, j, t) for (i, j), t in zip(top_at.tolist(), z.tolist())]
        self._set_extent()
        self.cacheable, self.key = True, kept["key"]
        return self

    def _set_extent(self):
        self._raise_extent = None
        if self._raises:
            indices = np.asarray(list(self._raises))
            self._raise_extent = ((indices.min(axis=0) - 1) * self.s, (indices.max(axis=0) + 1) * self.s)

    def _end_boxes(self, box):
        """The canonical boxes of the hand-over ends round the frame box (their own, snapped out to the lattice)."""
        import roadsys
        ends = roadsys.ends_for_box(self.frame, self.cell_fn, box)
        if ends is None or not ends.count():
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

    def _tile(self, tops_for, gx, gy, box, features, nv, nt):
        """Read the faces needed by this end in the drawing tile's frame."""
        import geotiles
        got = tops_for(gx, gy, self.frame, box, features)
        if got[0] == "short":
            revisit.fault()
            return "short", None, None, got[-1]
        if got[0] in ("none", "budget") or not len(got[2]):
            return got[0], None, None, got[-1]
        if nv + len(got[1]) > MAX_SOUP_VERTICES or nt + len(got[2]) > MAX_SOUP_TRIANGLES:
            return "budget", None, None, got[-1]
        xyz = np.asarray(got[1], np.float64)
        tf = geotiles.geobox(gx, gy).frame
        la, lo, h = tf.enu_to_geodetic(xyz[:, 0], xyz[:, 1], xyz[:, 2])
        points = np.column_stack(self.frame.geodetic_to_enu(la, lo, h))
        return "ok", points, np.asarray(got[2], np.int64), got[-1]

    def _make(self, b, ground_for, tops_for, inputs):
        import fast
        import heightmap
        import roadsys
        inputs.update(repr(b).encode())
        s, q = self.s, self.q
        i0, j0 = int(np.floor(b[0] / s)), int(np.floor(b[1] / s))
        nx, ny = int(np.floor(b[2] / s)) - i0 + 2, int(np.floor(b[3] / s)) - j0 + 2
        if nx * ny > MAX_GRID_NODES:
            return {}, {}
        tiles = tiles_of_box(self.frame, b)
        if not tiles:
            return {}, {}
        sources = {}
        ends = roadsys.ends_for_box(self.frame, self.cell_fn, b, sources)
        if ends is None:
            return {}, {}
        inputs.update(ends.ceil([], []).input())
        P, T = [], []
        nv = nt = 0
        features = sorted({fid for x, y in ends.points() if b[0] <= x <= b[2] and b[1] <= y <= b[3]
                           for fid in sources.get((x, y), ())})
        inputs.update(repr(features).encode())
        for gx, gy in tiles:
            status, points, tris, chain = self._tile(tops_for, gx, gy, b, features, nv, nt)
            inputs.update(repr((gx, gy, status, chain)).encode())
            if status in ("short", "budget"):
                return {}, {}
            if points is not None:
                nt += len(tris)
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
        fast.require(roadsys.CEIL_KERNEL, "roadsys_seat_plan")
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
    """One content geotile's deck bands in the fixed frame of its parent road cell."""

    def __init__(self, frame, cell_fn):
        self.frame, self.cell_fn = frame, cell_fn
        self.short = False
        self._windows = {}
        self._window_ends = {}          # _windows' key -> its deck ends (earthfast.RoadsysEnds)
        self.kept_supports = set()
        self._last = None

    @functools.cached_property
    def layers(self):
        import mapcells
        import pools
        import roadsys
        home = mapcells.cell_of(self.frame.lat0, self.frame.lon0)
        layers = {}
        with revisit.scope() as reads:
            for key in sorted([home, *home.neighbours()]):
                try:
                    layer = roadsys._road_layer(self.cell_fn, key, layers)
                except pools.Abandoned:
                    raise
                except Exception:
                    layer = None
                if layer is None:
                    revisit.fault()
                layers[key] = layer
        self.short = not reads.inputs_complete
        return layers

    @functools.cached_property
    def nearby(self):
        import roads
        for layer in self.layers.values():
            if layer is None or not len(layer):
                continue
            has = layer.__dict__.get("_has_seat_bridge")
            if has is None:
                has = bool((roads._tag_flat(layer)[2] == 1).any())
                layer._has_seat_bridge = has
            if has:
                return True
        return False

    def __bool__(self):
        return self.nearby

    def window(self, xy, pad):
        """Resolve a unit in a fixed frame using only cells shared by all tiles drawing it.

        The padded footprint must fit two adjacent z14 columns and rows. Longer indivisible
        source units keep their ordinary geometry in every tile.
        """
        import geotiles
        import heightmap
        import mapcells
        import roadsys
        if not self.nearby:
            return self.frame, ()
        la, lo, _ = self.frame.enu_to_geodetic(xy[:, 0], xy[:, 1], 0.)
        # The minimum source cell is invariant under reversed lines and rotated rings.
        xs, ys = mapcells.cells_xy(np.round(la, 10), np.round(lo, 10))
        x = int(xs.min())
        owner = mapcells.CellKey(mapcells.ZOOM, x, int(ys[xs == x].min()))
        frame = geotiles.frame(owner.x, owner.y, owner.z)
        points = np.round(geotiles.world_xy_map(self.frame, frame, xy), 6)
        box = (*points.min(axis=0), *points.max(axis=0))
        try:
            keys = tuple(sorted(mapcells.cells_for_frame_box(frame, box, pad + roadsys.END_CONTEXT_M, max_cells=4)))
        except mapcells.CellBudgetExceeded:
            return frame, None
        if len({k.x for k in keys}) > 2 or len({k.y for k in keys}) > 2:
            return frame, None
        # A support can be supplied as context by another span owner. Consult its own window
        # even there. The compact footprint limit applies before any such demand read.
        cache_key = owner, keys
        if cache_key not in self._windows:
            regions = [roadsys.end_region(frame, k) for k in keys]
            if not regions:
                return frame, ()
            region = (*np.min(np.asarray(regions)[:, :2], axis=0), *np.max(np.asarray(regions)[:, 2:], axis=0))
            with revisit.scope() as reads:
                ends = roadsys._ends_from(frame, self.cell_fn, keys, region, snapshot=dict(self.layers))
            self.short |= not reads.inputs_complete
            if len(self._windows) >= 64:
                self._window_ends.pop(next(iter(self._windows)), None)
                self._windows.pop(next(iter(self._windows)))
            self._window_ends[cache_key] = ends
            self._windows[cache_key] = ends.boxes(2.0 * heightmap.SQUARE) if ends is not None else ()
        self._last = cache_key
        return frame, self._windows[cache_key]

    def candidates(self, xy, pad):
        import geotiles
        frame, boxes = self.window(xy, pad)
        if not boxes:
            return
        points = np.round(geotiles.world_xy_map(self.frame, frame, xy), 6)
        x0, y0 = points.min(axis=0) - pad
        x1, y1 = points.max(axis=0) + pad
        for a, b, c, d in boxes:
            if c >= x0 and d >= y0 and a <= x1 and b <= y1:
                yield points, (a - pad, b - pad, c + pad, d + pad)

    def intersects(self, points, pad=0.0, filled=False, part_starts=()):
        """True for a source line crossing an end box, or a filled unit whose bounds overlap it."""
        import roads
        xy = np.asarray(points, np.float64)
        if not xy.size:
            return False
        xy = np.atleast_2d(xy)[:, :2]
        if not np.isfinite(xy).all():
            return True
        try:
            for projected, box in self.candidates(xy, pad):
                if filled:
                    return True
                for line in np.split(projected, part_starts) if len(part_starts) else (projected,):
                    if len(line) == 1:
                        x, y = line[0]
                        if box[0] <= x <= box[2] and box[1] <= y <= box[3]:
                            return True
                    elif roads.clip_polyline(line, *box):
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
        if self.nearby:
            for i in np.flatnonzero(~hit):
                hit[i] = self.intersects(xy[i], pad)
        return hit

    def modules(self, xy, pad):
        """[bool] of a barrier run's modules (their middles (n, 2), each reaching pad): its ground is one a deck's seat
        can raise for some anchor (RoadsysEnds.seat_band), so a content tile leaves it out. Only those modules: the rest
        of the run stands (GitHub #1650: one bridge on a mountain road took all of the road's rails with it)."""
        xy = np.asarray(xy, np.float64).reshape(-1, 2)
        hit = np.zeros(len(xy), bool)
        if not len(xy) or not self.nearby:
            return hit
        if np.isfinite(xy).all():       # (a run with no end's box near its bounds: one look)
            corners = np.array([xy.min(axis=0), xy.max(axis=0)])
            if self.window(corners, pad)[1] is not None and next(self.candidates(corners, pad), None) is None:
                return hit
        hit = self.points(xy, pad)
        for i in np.flatnonzero(hit):
            hit[i] = self._seated(xy[i], pad)
        return hit

    def _seated(self, p, pad):
        """Does p, or a point pad from it, lie in a deck end's seat band (True where the ends are not known)?"""
        import geotiles
        self._last = None
        frame, _boxes = self.window(p[None], pad)
        ends = self._window_ends.get(self._last)
        if ends is None:
            return True
        q = p + np.array([[0., 0.], [pad, 0.], [-pad, 0.], [0., pad], [0., -pad]])
        q = np.round(geotiles.world_xy_map(self.frame, frame, q), 6)
        return any(ends.seat_band(q[:, 0].tolist(), q[:, 1].tolist()))

    def clear_wires(self, props, wires, context):
        """Decide each physical span once, with every conductor and both supports present.

        Owner tiles supply the same incident spans for a shared pole. Each retained
        span keeps its supports. A rejected span with no other use loses both.
        """
        import fast
        import furniture
        conductors = {}
        for wire in context:
            points, radius = wire if isinstance(wire, tuple) else (wire, furniture.WIRE_R)
            conductors.setdefault(points.span_id, []).append((points, radius))
        spans, supports, members = {}, {}, {}
        span_hits, edges = [], set()
        for identity, wires_of_span in conductors.items():
            lines, rows = [], {}
            for points, radius in wires_of_span:
                lines.append(np.asarray(points)[:, :2])
                for site, pole, mounted in zip(points.support_ids, points.ends, points.mounted):
                    for row in (pole, mounted):
                        if row is not None:
                            rows[site, tuple(row[:3])] = row[1:3]
            footprint = np.concatenate(lines + [np.asarray([p]) for p in rows.values()])
            if len(footprint) and np.isfinite(footprint).all() and self.window(footprint, max(r for _, r in wires_of_span))[1] is None:
                # The whole over-budget span, its poles and mounted fixtures keep
                # their ordinary geometry, including at a remote support's owner.
                self.kept_supports.update(key for site, key in rows)
                continue
            span = spans[identity] = len(spans)
            span_hits.append(any(self.intersects(points, r) for points, r in wires_of_span))
            for (site, key), xy in rows.items():
                support = supports.setdefault(site, len(supports))
                edges.add((span, support))
                members[support, key] = xy
        member_hits = self.points(list(members.values()))
        if not any(span_hits) and not member_hits.any():
            return
        fast.require(670, "wire_assembly_cull")
        drop_spans, drop_rows = fast._ef.wire_assembly_cull(
            span_hits, sorted(edges), [support for support, _row in members], member_hits.tolist())
        if props:
            kept = {key for (_, key), drop in zip(members, drop_rows) if not drop}
            gone = {key for (_, key), drop in zip(members, drop_rows) if drop} - kept
            props[:] = [r for r in props if tuple(r[:3]) not in gone or tuple(r[:3]) in self.kept_supports]
        rejected = {key for key, at in spans.items() if drop_spans[at]}
        wires[:] = [w for w in wires if (w[0] if isinstance(w, tuple) else w).span_id not in rejected]

    def rail_cells(self, cells):
        """Filter a rail feature before track, crossings and catenary are split among tiles."""
        import mapgeom
        out = []
        for f in cells:
            if f is not None and len(f) and "subtype" in f.attrs:
                keep = np.ones(len(f), bool)
                for i in np.flatnonzero(np.asarray(f.attrs["subtype"]) == "rail"):
                    lines = [part[0] for part in f.parts(i) if part and len(part[0])]
                    if lines:
                        ll = np.concatenate(lines)
                        xy = np.column_stack(mapgeom.enu_xy(f, self.frame, ll))
                        keep[i] = not self.intersects(xy, 16.0, part_starts=np.cumsum([len(line) for line in lines[:-1]]))
                f = mapgeom.take(f, keep)
            out.append(f)
        return out
