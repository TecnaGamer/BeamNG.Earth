"""Ice on the lakes near the car (BNE_WINTER). The water there is the mod's own water objects (seatiles.py, its sea.lua), drawn
over the ground's photo, which alone is white where a lake is frozen. So a lake tile that is frozen gets one flat sheet in the
photo's own colour of ice: message 'sea_ice' {anchorId, v, tiles [[key, r, g, b]]} after 'sea', to a mod that says hello.seaIce.
Which tiles, and their colour: snowlook/sheet.rs, from the snow the photos are made with (snowcover.spec_for_square). A changed
state is seen by the server's snow generation (Server.snow_changed). Nothing here writes what the photos remember."""
import logging
import os
import time

import numpy as np

import fast
import snowcover

log = logging.getLogger("earthd.seaice")

PROTO = 1                   # hello.seaIce and the message's v
NATIVE = 1                  # snowlook/sheet.rs NEAR_ICE_ABI
ON = os.environ.get("BNE_NEAR_ICE", "on").strip().lower() != "off"      # (off: the water near the car stays open, as before)
AGAIN_S = 60.0              # what it is told from was not all at hand, or it failed: asked again after this
EVERY_S = 1.0               # ... and after a change of the snow at most this often


def sheets(frame, lakes, sea, level_m):
    """The message's rows for these lake tiles (seatiles.Tile), or None: not known now (a pack read failed, a cell's river
    outlines not at hand). level_m: the side of the blocks' photos, whose view of the lakes it takes. (A worker thread.)"""
    if not lakes:
        return []
    at = np.array([(t.x, t.y, t.z, t.size, t.nx, t.ny) for t in lakes], np.float64)
    half = at[:, 3] / 2
    x0, y0 = float((at[:, 0] - half).min()), float((at[:, 1] - half).min())
    size = max(float((at[:, 0] + half).max()) - x0, float((at[:, 1] + half).max()) - y0)
    spec = snowcover.spec_for_square(frame, x0, y0, size, level_m=level_m)
    if spec is None:
        return []
    if spec.short:
        return None
    xs, ys, zs, per_tile = fast._ef.near_ice_points(at)
    lat, lon, _ = frame.enu_to_geodetic(xs, ys, 0.0)
    asked = sea.warm_asked
    moving = np.ascontiguousarray(sea.outline_at(lat, lon), np.uint8)
    if sea.warm_asked != asked:
        return None
    # (the height grid is not read: the points have their tiles' heights)
    look = snowcover.look(spec, frame, x0, y0, size, np.zeros((2, 2)), x0, y0, size)
    rgba = look.lake_sheet(xs, ys, zs, moving, per_tile)
    return [[t.key, int(r), int(g), int(b)] for t, (r, g, b, a) in zip(lakes, rgba) if a]


def begin(conn, hello):
    """A connection's Sheets, or None: winter or this off, an older mod or native module."""
    if not (ON and snowcover.ON) or hello.get("seaIce") != PROTO:
        return None
    if getattr(fast._ef, "NEAR_ICE_ABI", None) != NATIVE:
        log.warning("ice near the car left out: the native module has no lake sheets")
        return None
    old = getattr(conn, "near_ice", None)
    if old is None:
        return Sheets(conn)
    old.sent = old.done = None      # (a mod that says hello again: the tiles as planned, their ice sent anew)
    return old


class Sheets:
    """What one connection's mod has of them. On the event loop; the rows are made in the water plans' thread."""

    def __init__(self, conn):
        self.conn = conn
        self.plan = None            # (anchor id, frame, the lake tiles) of the last 'sea' plan
        self.sent = None            # (anchor id, rows) of the last message
        self.done = None            # (plan, snow generation) the last rows were asked for ...
        self.at = 0.0               # ... when (monotonic) ...
        self.known = True           # ... and whether they were had
        self.busy = False

    def planned(self, aid, frame, tiles):
        """The mod has these water tiles now."""
        plan = (aid, frame, tuple(t for t in tiles if t.key.startswith("L")))
        if self.plan is None or self.plan[0] != aid or self.plan[2] != plan[2]:
            self.plan = plan
        if self.sent is not None and self.sent[0] != aid:
            self.sent = (None, self.sent[1])        # (the mod drops the old frame's rows at the new one's 'sea')
        self.step(time.monotonic())

    def on_pose(self, aid):
        """Again if the snow changed since, or the last rows were not had."""
        if self.busy or self.plan is None or self.plan[0] != aid:
            return
        now = time.monotonic()
        if now - self.at >= (EVERY_S if self.known else AGAIN_S):
            self.step(now)

    def step(self, now):
        want = (self.plan, self.conn.s.snow_gen)
        if self.busy or self.known and self.done is not None and self.done[0] is want[0] and self.done[1] == want[1]:
            return
        self.busy, self.done, self.at = True, want, now
        if self.conn.spawn(self.run(want)) is None:
            self.busy = False

    async def run(self, want):
        aid, frame, lakes = want[0]
        s = self.conn.s
        rows = None
        try:
            rows = await self.conn.loop.run_in_executor(s.sea_pool, sheets, frame, lakes, s.sea, block_m(s))
        except Exception as e:      # (the mod keeps the sheets it has)
            log.warning("ice near the car: %s: %s", type(e).__name__, e)
        finally:
            self.busy = False
        self.known = rows is not None
        if self.plan is not want[0]:        # (planned anew meanwhile: those tiles' rows instead)
            self.known = True
            self.step(time.monotonic())
        elif rows is not None and (rows or self.sent is not None and self.sent[1]) and self.sent != (aid, rows):
            self.sent = (aid, rows)
            self.conn.send({"type": "sea_ice", "anchorId": aid, "v": PROTO, "tiles": rows})


def block_m(server):
    """The side of a block's photo (Server.base_snow's)."""
    import heightmap
    return server.layout.block * heightmap.SQUARE
