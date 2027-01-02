"""The scenery phase of a saved area (areas.py mode "world"): its trees, and the far buildings, skyline and far bridges
seen from inside it, built into the revisit cache ahead of play. Both are kept under keys without an anchor
(blockworker.veg_geo, blockworker.far_geo), so what is built here is the tile play asks for.

A step is a map cell (z14) of one kind: the tiles under it in one job, as the first one builds what the others read (the
cell's trees, its roads' facts). trees_job and far_job run in a road process; steps, reach and grown make the plan, pure
functions of the box and the building distance (earthd.Connection.make_far_trackers has the same reaches)."""
import math
import os
import threading

import dmath

CELL_Z = 14
KINDS = ("bldpack", "bldfar", "brfar", "bldsky", "bldhz")       # (built in this order: the nearest kinds first)
HORIZON_M = 35000.0     # the horizon ring built ahead at most (at "max" it reaches 120 km: play has the rest)
VFS = "/x"              # (nothing of a job's files is served)
# the estimate's rough numbers a step (a suburb of ~2,500 road geotiles, 2026-12-30): seconds in a process, bytes kept
COST = {"trees": (25.0, 0.6e6), "bldpack": (6.0, 3.0e6), "bldfar": (8.0, 4.1e6), "bldsky": (2.0, 0.65e6),
        "brfar": (0.2, 1e4), "bldhz": (0.1, 1e4)}


# --- the plan -------------------------------------------------------------------------------------------------------
def reach(scale):
    """{kind: m outside the area its tiles are asked for} at building distance scale."""
    import bldhz
    import buildings as b
    far = b.FAR_SEND_M * scale
    out = {"bldpack": far, "bldfar": min(far, b.PACK_INNER_M), "brfar": b.BRIDGE_FAR_SEND_M * scale,
           "bldsky": b.SKY_SEND_M * scale, "bldhz": min(HORIZON_M, bldhz.reach(scale))}
    return {k: out[k] for k in KINDS if out[k] > 0}


def grown(box, route, m):
    """(box, route) of an area with m metres round it."""
    dla = m / 111195.0
    s, w, n, e = box
    dlo = dla / max(0.01, dmath.cos(math.radians(max(abs(s), abs(n)))))
    out = (max(-85.0, s - dla), max(-180.0, w - dlo), min(85.0, n + dla), min(180.0, e + dlo))
    return out, None if route is None else dict(route, half=route["half"] + m)


def cell_layers(kind):
    """The map cell layers a far tile of kind reads (buildings.far_needs, sky_items; blockworker._far_geo_build)."""
    import buildings as b
    if kind in ("bldfar", "bldpack"):
        return tuple(b.FAR_LAYERS)
    return {"brfar": ("roads",), "bldhz": ()}.get(kind, ("buildings", "building_parts", "roads"))


def steps(box, route, tiles_of, scale, trees, far):
    """(the map cells the far tiles read: [("cell", z, x, y, layer)], the builds: [("trees", z, x, y)] and
    [("far", z, x, y, kind)]). tiles_of(box, route) -> tiles(z, ring) (areas.box_tiles / route_tiles)."""
    cells, build = {}, []
    if trees:
        build += [("trees", CELL_Z, x, y) for x, y in tiles_of(box, route)(CELL_Z, 0)]
    for kind, m in (reach(scale) if far else {}).items():
        tiles = tiles_of(*grown(box, route, m))
        z = min(CELL_Z, zoom(kind))
        build += [("far", z, x, y, kind) for x, y in tiles(z, 0)]
        for layer in cell_layers(kind):     # (a tile's edge touches the next cell)
            for x, y in tiles(CELL_Z, 1):
                cells[("cell", CELL_Z, x, y, layer)] = True
    return list(cells), build


def height_steps(build, hm_zooms):
    """The height tiles the far tiles of build read, [("fardem", z, x, y)]: at the near terrain's zoom (hm_zooms(x6, y6),
    areas.Areas._hm_zooms) with one round each map cell (an outline over its edge), and z12 with one round it (the ground
    filter's; the horizon ring reads z12 alone). heights() goes on to the coarser tiles where there is none."""
    import dem
    low, out = dem.GLOBAL_ZOOM, {}

    def add(z, x0, x1, y0, y1):
        n = 1 << z
        for y in range(max(0, y0), min(n, y1)):
            for x in range(x0, x1):
                out[("fardem", z, x % n, y)] = True
    for z, x, y, hz in dict.fromkeys((*st[1:4], st[4] == "bldhz") for st in build if st[0] == "far"):
        for tz in (low,) if hz else (max(low, hm_zooms(x >> (z - 6), y >> (z - 6))), low):
            if tz >= z:
                k = tz - z
                add(tz, (x << k) - 1, (x + 1 << k) + 1, (y << k) - 1, (y + 1 << k) + 1)
            else:
                k = z - tz
                add(tz, (x >> k) - 1, (x >> k) + 2, (y >> k) - 1, (y >> k) + 2)
    return list(out)


def heights(dem, z, x, y):
    """The tiles still to download for the heights at (z, x, y): it, then, each time there is none, the one above it that
    dem.Dem reads instead (down to z12). The next one is looked for after the caller has asked for the last."""
    import dem as demmod
    while True:
        if not dem.has(z, x, y):
            yield z, x, y
        if z <= demmod.GLOBAL_ZOOM or os.path.exists(dem._path(demmod.MAPTERHORN, z, x, y)):
            return
        z, x, y = z - 1, x >> 1, y >> 1


def zoom(kind):
    import blockworker
    return blockworker.far_geo_zoom(kind)


# --- in a road process ---------------------------------------------------------------------------------------------
class _Asked:
    """The revisit key the builder called inside looks its tile up under (this thread's look of that kind alone). The
    builder makes the key itself, so it is the one play looks for."""
    _lock = threading.Lock()

    def __init__(self, kind):
        self.kind, self.key = kind, None

    def __enter__(self):
        import revisit
        me, look = threading.get_ident(), revisit.load
        self._lock.acquire()
        self._real = look

        def load(cache_dir, kind, k):
            if kind == self.kind and threading.get_ident() == me:
                self.key = k
            return look(cache_dir, kind, k)
        revisit.load = load
        return self

    def __exit__(self, *exc):
        import revisit
        revisit.load = self._real
        self._lock.release()


_swept = set()


def _job(kind, tiles, scratch, build):
    """build(tile, folder) of each tile not kept yet, its files thrown away: ([its key once it is kept, else None], the
    last error of a tile not kept, or None)."""
    import blockworker as bw
    import revisit
    import scratchdir
    os.makedirs(scratch, exist_ok=True)
    if scratch not in _swept:           # (a killed process's folders, once a process)
        _swept.add(scratch)
        scratchdir.sweep(scratch, prefixes=(".scenery-",))
    out, error = [], None
    with scratchdir.owned(".scenery-", scratch) as d:
        for t in tiles:
            with _Asked(kind) as asked:
                try:
                    build(t, d)
                except Exception as e:      # (the other tiles still, their keys with it: the area pins them)
                    error = e
            k = asked.key
            out.append(k if k is not None and revisit.has(bw._s.cache_dir, kind, k) else None)
    return out, error if None in out else None


def under(z, x, y, tz):
    """The tiles of zoom tz under tile (z, x, y)."""
    n = 1 << (tz - z)
    return [(x * n + i, y * n + j) for j in range(n) for i in range(n)]


def trees_job(aid, lat, lon, zoom, x, y, scratch, flat=True):
    """The trees geotiles of map cell (x, y) built into the revisit cache: _job's answer. aid: an
    anchor no session has, this cell's own (a process keeps an anchor's frame under its id)."""
    import blockworker as bw
    import geotiles
    return _job("vegg", under(CELL_Z, x, y, geotiles.Z), scratch,
                lambda t, d: bw.veg_geo(aid, lat, lon, zoom, *t, d, VFS, flat))


def far_job(kind, tiles, scratch):
    """Far geotiles (gx, gy, DEM zoom, lamp region) of kind built into the revisit cache: _job's answer."""
    import blockworker as bw
    return _job(kind, tiles, scratch, lambda t, d: bw.far_geo(kind, *t[:3], d, VFS, t[3]))
