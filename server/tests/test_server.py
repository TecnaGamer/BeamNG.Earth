"""Protocol 4 end-to-end against an in-process server with a synthetic DEM and synthetic
imagery (no network): anchors, terrain-follow, far-field swap groups, rebase, in terrain
near-visual mode with imagery off (the v1.2 behaviour) and in mesh mode with imagery, the mesh
mode with both tile layouts (docs/V1_4_SPEC.md §3.1 M1: 32 cells = v1.3.1, FORMAT 3, the default;
64 cells = FORMAT 4 with hello.cells and far_tile.tex), with the 1 km terrain block (§3.5 M4; 1024² at 1 m
since 2026-11-01: hello.blockSize / squareSize, terrain.size 1024 on a 128 m grid, the 1 km follow table's
prefetch), and
with the M1h horizon (§3.6: --horizon, hello.horizon, status.radius, the disc to the line-of-sight
horizon with L10 tiles, a bigger grid for a climbing eye, a grid per anchor)."""
import asyncio
import glob
import math
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from types import SimpleNamespace
from unittest import mock
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cdae  # noqa: E402
import earthd  # noqa: E402
import protocol  # noqa: E402
import farpvs  # noqa: E402
import revisitpack  # noqa: E402
import farfield as ff  # noqa: E402
import genground  # noqa: E402
import geodesy  # noqa: E402
import heightmap  # noqa: E402
import imagery  # noqa: E402
import mapcells  # noqa: E402
import modsim  # noqa: E402
from netclient import Client, FarState  # noqa: E402

LAT, LON = 36.5785, -118.2923


class FakeDem:
    def sample(self, lat, lon, zoom, progress=None):
        if progress:
            progress(1, 1)
        return 1500 + 300 * np.sin(np.asarray(lat) * 90) * np.cos(np.asarray(lon) * 70)

    def stats_snapshot(self):
        return {}


def overlaps(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def cells(keys, cell=256.0):
    """Set of `cell`-sized squares covered by tiles (cell <= the smallest tile)."""
    out = set()
    for k in keys:
        t = ff.tile_of(k)
        n = int(t.size // cell)
        out |= {(t.i * n + a, t.j * n + b) for a in range(n) for b in range(n)}
    return out


class FakeImagery(imagery.Imagery):
    """Imagery whose 'downloads' are synthetic tiles: seeded noise, red channel 60 for usgs and
    140 for the global Sentinel-2 layer (no network). usgs has data only east of LON (so the chain falls back to
    eox2016 west of it); counts every load."""

    def __init__(self, cache_dir, chain=("usgs", "eox2016"), **kw):     # (no lazy NAIP: timing)
        super().__init__(cache_dir, chain, **kw)
        self.loads = 0

    def _load(self, key):
        src, z, x, y = key
        self.loads += 1
        if src.name == "usgs" and (x + 0.5) / 2 ** z * 360 - 180 < LON:
            return None
        rng = np.random.default_rng([z, x, y])
        a = rng.integers(20, 220, (256, 256, 3), dtype=np.uint8)
        a[..., 0] = 60 if src.name == "usgs" else 140         # tells the sources apart
        return imagery.as_tile(a)


class ServerHarness(unittest.TestCase):
    """An in-process server with the synthetic DEM and a connected client, plus protocol helpers
    (no tests here; also used by test_protocol_agreement.py). Defaults: the v1.2 behaviour
    (--near-visual terrain --imagery off); cells: the tile layout (--cells); block: the terrain
    block size (--block); horizon: --horizon (M1h)."""
    far_format = "cdae"
    near_visual = "terrain"
    with_imagery = False
    cells = 32
    block = None                # (the server's: 1 km; terrain mode its frozen 2 km block)
    horizon = False
    MOD_FORMAT = 4              # the mod's hello.format (core.lua FORMAT: the newest it reads)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.server = earthd.Server(self.tmp.name, os.path.join(self.tmp.name, "cache"), tile_workers=3,
                                    far_format=self.far_format, imagery=None, near_visual=self.near_visual,
                                    cells=self.cells, block=self.block, horizon=self.horizon)
        self.block = self.server.layout.block
        self.layout = self.server.layout
        if self.with_imagery:
            self.server.imagery = FakeImagery(os.path.join(self.tmp.name, "cache", "imagery"))
        self.server.dem = FakeDem()
        self.server.prune_delay = 0.5
        self.server.prune_recheck = 0.05
        self.server.delete_interval = 0.002
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

        async def start():
            return await protocol.start_server(
                lambda r, w: earthd.Connection(self.server, r, w).run(), "127.0.0.1", 0)
        self.srv = asyncio.run_coroutine_threadsafe(start(), self.loop).result(10)
        self.c = Client(protocol.listen_port(self.srv))

    def tearDown(self):
        self.c.close()

        async def stop():
            self.srv.close()
            tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.sleep(0.05)       # let the transports close
        asyncio.run_coroutine_threadsafe(stop(), self.loop).result(10)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(10)
        self.loop.close()
        self.server.tile_pool.shutdown(wait=True)
        self.server.hm_pool.shutdown(wait=True)
        if self.server.horizon_pool is not None:
            self.server.horizon_pool.shutdown(wait=True)
        if self.server.imagery is not None:
            self.server.imagery.close()
        revisitpack.reset()
        end = time.monotonic() + 10
        while True:                         # (a photo still being fetched may write its tile meanwhile: imagery's close
            try:                            # does not wait for it)
                self.tmp.cleanup()
                break
            except OSError:
                if time.monotonic() > end:
                    raise
                time.sleep(0.1)

    def conn(self):
        return next(iter(self.server.connections))

    def record_dispatch(self):
        """[tile key] in the order the server starts their builds (Server.tile, on the event loop): its scheduling
        decision. The send order is the builds' completion order, and under load one worker descheduled in a build lets
        the others finish any number of later tiles first (gate 303: an under-block corner tile sent after 3 tiles
        outside the block; a slack of tile_workers - 1 positions assumed every build took as long)."""
        s, order, tile = self.server, [], self.server.tile

        def spy(anchor, t, *a, **kw):
            ck = s.far_ck(anchor.id, t.key)
            if ck not in s.tiles and ck not in s.tile_inflight and ck not in s.renewing:
                order.append(t.key)
            return tile(anchor, t, *a, **kw)
        s.tile = spy
        return order

    def fs(self, vfs):
        self.assertTrue(vfs.startswith(f"/temp/beamngEarth/{self.server.sid}/"))
        return os.path.join(self.tmp.name, vfs.lstrip("/"))

    def hello(self, mod_format=None):
        self.c.send({"type": "hello", "protocol": 4, "format": mod_format or self.MOD_FORMAT, "modVersion": "0.4.0"})
        m, seen = self.c.until(lambda m: m["type"] == "hello", timeout=10)
        self.assertFalse([s for s in seen if s["type"] == "status" and "mismatch" in s["text"]])
        self.assertEqual((m["protocol"], m["format"]), (4, {32: 3, 64: 4}[self.cells]))
        # M1: hello.cells with FORMAT 4 only (a FORMAT 3 hello is exactly v1.3.1's)
        self.assertEqual(m.get("cells"), 64 if self.cells == 64 else None)
        # the terrain block, always (2026-11-01): samples per edge and their spacing
        self.assertEqual((m["blockSize"], m["squareSize"]), (self.block, heightmap.SQUARE))
        self.assertEqual(m.get("horizon"), True if self.horizon else None)                 # M1h: --horizon only
        self.assertEqual(m["sessionId"], self.server.sid)
        self.assertEqual(m["farFormat"], self.far_format)
        self.assertEqual(m["material"], ff.MATERIAL)
        self.assertEqual(m["nearVisual"], self.near_visual)
        self.assertIn("Elevation:", m["attribution"])
        self.assertEqual("Imagery:" in m["attribution"], self.with_imagery)

    def prepare_anchor(self, req, lat, lon, **hint):
        self.c.send({"type": "prepare_anchor", "requestId": req, "lat": lat, "lon": lon, **hint})
        m, _ = self.c.until(lambda m: m["type"] in ("anchor_ready", "anchor_error"), timeout=60)
        self.assertEqual(m["type"], "anchor_ready", m)
        self.assertEqual(m["requestId"], req)
        return m

    def pose(self, aid, x, y, vx=0.0, vy=0.0, held=None):
        m = {"type": "pose", "anchorId": aid, "x": x, "y": y, "z": 0, "lat": LAT, "lon": LON,
             "speed": math.hypot(vx, vy), "vx": vx, "vy": vy,
             "cam": {"x": x, "y": y - 8, "z": 3, "fx": 0, "fy": 1, "fz": 0, "fovDeg": 60}}
        if held is not None:
            m["held"] = held
        self.c.send(m)

    def stream_until_done(self, far, anchor_id, timeout=120):
        done, seen = self.c.until(lambda m: m["type"] == "far_done" and m["anchorId"] == anchor_id,
                                  timeout=timeout)
        far.apply(seen)
        return done, seen

    def check_terrain(self, t, cx, cy):
        self.assertEqual(set(t), {"cx", "cy", "heightmap", "size", "squareSize", "zBase", "maxHeight", "q", "ter"})
        self.assertEqual((t["cx"], t["cy"]), (cx, cy))
        self.assertEqual((t["size"], t["squareSize"]), (self.block, heightmap.SQUARE))
        self.assertEqual(t["maxHeight"], t["q"] * 65536)
        self.assertEqual(t["zBase"] % t["q"], 0)
        with Image.open(self.fs(t["heightmap"])) as im:
            self.assertEqual(im.size, (self.block, self.block))
            q = np.asarray(im).astype(np.int64)[::-1]           # [gy, gx]
        return heightmap.heights(q, t["zBase"], t["maxHeight"])

    def check_tile_msgs(self, msgs, aid):
        for m in msgs:
            if m["type"] != "far_tile":
                continue
            keys = {"type", "anchorId", "key", "level", "shape", "pos", "err", "skirt", "state"}
            if m["level"] == 0 and self.near_visual == "terrain":
                keys.add("sink")
            if self.with_imagery:
                keys |= {"material", "texture", "detail"}
                if self.far_format == "cdae":           # a pooled shape file's send serial (matslots.py)
                    keys.add("slotSerial")
                if self.layout.format >= 4:             # M1: the texture size (the mod's unit kind)
                    keys.add("tex")
                    # M1h: 256/128 px from L8; flying high (or the 3D map) as fine as on the screen; in sight and resolved
                    # finer on screen than its level's, larger (farpvs.UP_ON), farpvs.UP_PX_MAX at most
                    self.assertIn(m["tex"], {self.server.tex_size(m["level"]),
                                             *range(earthd.MAP_TEX_MIN_PX, self.server.tex_size(m["level"])),
                                             *(1 << k for k in range(8, farpvs.UP_PX_MAX.bit_length()))})
                self.assertTrue(self.server.matslots.owns((aid, m["key"]), m["material"]), m)     # its pooled name
                self.assertEqual(m["texture"], f"/temp/beamngEarth/{self.server.sid}/far_{aid}_{m['key']}.dds")
                self.assertIs(m["detail"], True)
                self.assertTrue(os.path.exists(self.fs(m["texture"])))
            self.assertEqual(set(m), keys, m)
            t = ff.tile_of(m["key"])
            self.assertEqual(m["level"], t.level)
            self.assertEqual(m["pos"][:2], list(t.bbox[:2]))
            self.assertEqual(m["state"], "group")
            own = f"far_{aid}_{m['key']}.{self.far_format}"        # a textured cdae tile: its pooled file (matslots.py)
            if "material" in m and self.far_format == "cdae":
                own = f"slot_{m['material'].rsplit('_', 1)[1]}.cdae"
            self.assertEqual(m["shape"], f"/temp/beamngEarth/{self.server.sid}/{own}")
            self.assertGreaterEqual(m["err"], 0)
            self.assertGreaterEqual(m["skirt"], ff.skirt_depth(t.size, m["err"]) - 0.01)
            if "sink" in m:
                self.assertGreaterEqual(m["sink"], ff.SINK_MARGIN)
            self.assertTrue(os.path.exists(self.fs(m["shape"])))

    def check_swaps(self, msgs, aid):
        for m in msgs:
            if m["type"] != "far_swap":
                continue
            self.assertEqual(set(m), {"type", "anchorId", "id", "add", "remove", "dIn", "dOut"})
            self.assertEqual(m["anchorId"], aid)
            self.assertTrue(m["add"] or m["remove"])
            self.assertGreaterEqual(min(m["dIn"], m["dOut"]), 0)
            if m["add"] and m["remove"]:        # no hole, no overlap (on the group's smallest tile)
                cell = min(ff.tile_of(k).size for k in m["add"] + m["remove"])
                self.assertEqual(cells(m["add"], cell), cells(m["remove"], cell))

    def check_cover(self, far, aid, px, py, blocks, radius=ff.RADIUS):
        """The shown tiles tile the radius square exactly once (checked on 64 m cells), with all
        L0 under the blocks (4 x 4 L0 tiles under a 1 km block on the 256 m grid, 5 x 5 off it)."""
        tiles = {k: ff.tile_of(k) for k in far.keys(aid)}
        c = cells(tiles, 64.0)
        n = sum(int(t.size // 64) ** 2 for t in tiles.values())
        self.assertEqual(n, len(c), "overlapping tiles")
        x0, x1 = math.floor((px - radius) / 64), math.ceil((px + radius) / 64)
        y0, y1 = math.floor((py - radius) / 64), math.ceil((py + radius) / 64)
        want = {(i, j) for i in range(x0, x1) for j in range(y0, y1)}
        self.assertFalse(want - c, "uncovered cells")
        for b in blocks:
            bb = ff.Block(*b, self.block).bbox
            under = [t for t in tiles.values() if overlaps(t.bbox, bb)]
            l0 = ff.level_size(0)
            self.assertEqual(len(under), (math.ceil(bb[2] / l0) - math.floor(bb[0] / l0))
                             * (math.ceil(bb[3] / l0) - math.floor(bb[1] / l0)))
            self.assertTrue(all(t.level == 0 for t in under))


class ServerTest(ServerHarness):
    far_format = "cdae"

    def test_session(self):
        c, far = self.c, FarState()
        self.hello()

        # --- teleport: anchor 1 with its first terrain at (0, 0) ---
        a1 = self.prepare_anchor(1, LAT, LON)
        self.assertEqual(set(a1), {"type", "requestId", "anchorId", "lat", "lon", "groundZ", "floorZ", "terrain",
                                   "provisional", "koppen"})
        self.assertFalse(a1["provisional"], "no grading here: the first block is the graded one")
        self.assertIsNone(a1["floorZ"], "not in a tunnel")
        aid = a1["anchorId"]
        h = self.check_terrain(a1["terrain"], 0.0, 0.0)
        self.assertEqual(a1["terrain"]["q"], 1 / 128)     # 600 m relief over the survey, under 512 m in a block (survey_q on block-sized windows, 2026-11-12)
        self.assertRegex(a1["terrain"]["heightmap"], rf"^/temp/beamngEarth/{self.server.sid}/hm_{aid}_0_0_\d+\.png$")
        self.assertAlmostEqual(a1["groundZ"], h[1024, 1024], delta=0.001)   # sample (1024, 1024) = (0, 0)

        dispatched = self.record_dispatch()
        # (the camera before the commits: the builds started before the mod's first pose go by distance alone, and how
        # many there are depends on the machine's load; MeshServerTest.start)
        self.pose(aid, 0, 0)                # (a pose of a prepared, newer anchor commits it: connection_pose)
        c.send({"type": "commit_anchor", "anchorId": aid})
        c.send({"type": "commit_terrain", "anchorId": aid, "cx": 0, "cy": 0})
        self.pose(aid, 0, 0)
        t0 = time.monotonic()
        done, seen = self.stream_until_done(far, aid)
        print(f"\n  initial far set: {done['count']} tiles in {time.monotonic() - t0:.2f} s (synthetic DEM, "
              f"build median {1000 * sorted(self.server.build_stats)[len(self.server.build_stats) // 2]:.1f} ms)",
              file=sys.stderr)
        want, _ = ff.select(0.0, 0.0, [ff.Block(0.0, 0.0, self.block).bbox])
        self.assertEqual(far.keys(aid), set(want))
        self.assertEqual(done["count"], len(want))
        self.assertFalse(far.held)
        tiles = [m for m in seen if m["type"] == "far_tile"]
        self.assertEqual(len(tiles), len(want))         # each sent once
        self.check_tile_msgs(seen, aid)
        self.check_swaps(seen, aid)
        self.check_cover(far, aid, 0, 0, [(0, 0)])
        # The initial set is one-sided groups (nothing to replace).
        self.assertTrue(all(not s["remove"] for s in far.swaps))
        # The 64 L0 tiles under the committed (2 km) block are built first, then nearest-first (the order the builds
        # start in: record_dispatch; each built once).
        dispatched = list(dispatched)       # (the initial set's)
        self.assertEqual(sorted(dispatched), sorted(want))
        under = [m for m in tiles if overlaps(ff.tile_of(m["key"]).bbox, ff.Block(0, 0, self.block).bbox)]
        under_keys = {m["key"] for m in under}
        self.assertEqual(len(under), 64)
        self.assertEqual(set(dispatched[:64]), under_keys)
        # The other tiles nearest first, up to tile_workers positions (the selection's own groups and ties). The block
        # tiles are left out: a corner one (1086 m away) is farther than the 1024 m ring outside the block.
        # (view-weighted, 2026-10-16: the poses' camera looks north from 8 m behind the player)
        cone = ff.view_cone({"x": 0, "y": -8, "fx": 0, "fy": 1, "fovDeg": 60})
        rest = [ff.view_distance(want[k], cone, 0, 0) for k in dispatched if k not in under_keys]
        ds = sorted(rest)
        slack = self.server.tile_workers
        late = [i for i in range(len(rest)) if rest[i] > ds[min(i + slack, len(ds) - 1)]]
        self.assertFalse(late, [(i, rest[i], ds[i]) for i in late[:5]])
        # The shapes are .cdae with the static material.
        shape = cdae.read(self.fs(tiles[0]["shape"])) if self.far_format == "cdae" else None
        if shape:
            self.assertEqual(shape["materials"][0]["name"], ff.MATERIAL)

        # --- the player drives 600 m east: swap groups only ---
        mark = len(far.order)
        self.pose(aid, 600, 0)
        done, seen = self.stream_until_done(far, aid)
        self.check_tile_msgs(seen, aid)
        self.check_swaps(seen, aid)
        swaps = [m for m in seen if m["type"] == "far_swap"]
        self.assertTrue(swaps)
        self.assertTrue(any(m["add"] and m["remove"] for m in swaps))
        conn = self.conn()
        self.assertEqual(far.keys(aid), set(conn.desired))
        self.assertEqual(conn.predicted_block, ff.Block(512.0, 0.0, self.block))     # 600 m out: the next block is forced too
        self.check_cover(far, aid, 600, 0, [(0, 0), (512, 0)])
        self.assertFalse(far.held)
        # Every tile shown later was sent before its swap.
        for kind, a, x in far.order[mark:]:
            if kind == "swap":
                self.assertFalse(set(x["add"]) & set(far.held))

        # --- terrain-follow: prepare + commit a block centred at (512, 0): no tile changes ---
        c.send({"type": "prepare_terrain", "requestId": 5, "anchorId": aid, "cx": 512, "cy": 0})
        tr, seen = c.until(lambda m: m["type"] == "terrain_ready", timeout=60)
        far.apply(seen)
        self.assertFalse([m for m in seen if m["type"] in ("far_tile", "far_swap")])
        self.assertEqual(set(tr), {"type", "requestId", "anchorId", "cx", "cy", "heightmap", "size",
                                   "squareSize", "zBase", "maxHeight", "q", "ter"})
        self.assertEqual((tr["requestId"], tr["anchorId"]), (5, aid))
        h2 = self.check_terrain({k: tr[k] for k in tr if k not in ("type", "requestId", "anchorId")}, 512.0, 0.0)
        # Same anchor frame and quantum: the overlap is bit-identical (§1.8). Block 2 sample
        # (gx, gy) is block 1 sample (gx + 512, gy) (1 m samples).
        self.assertTrue((h2[:, :1536] == h[:, 512:]).all())
        c.send({"type": "commit_terrain", "anchorId": aid, "cx": 512, "cy": 0})
        quiet = c.drain(0.5)
        far.apply(quiet)
        self.assertFalse([m for m in quiet if m["type"].startswith("far_")], "a commit changed far tiles")
        self.assertEqual(self.conn().block, ff.Block(512.0, 0.0, self.block))

        # --- prefetch: driving east at 30 m/s from x = 900 predicts a block at 1024 ---
        self.pose(aid, 900, 0, vx=30)
        key = (aid, 1024., 0.)
        end = time.monotonic() + 30
        while key not in self.server.hm and time.monotonic() < end:
            time.sleep(0.02)
        self.assertIn(key, self.server.hm, "prefetch did not build the predicted terrain")
        time.sleep(0.2)
        # Served from the cache: no build of that block again, the prefetched file sent (a reply time limit of 0.15 s
        # measured the machine's load: 0.18 s with the interpreter contended).
        cached = self.server.hm[key]["heightmap"]
        built = []
        make = self.server.make_heightmap

        def counted(anchor, cx, cy, *a, **kw):
            built.append((anchor.id, cx, cy))
            return make(anchor, cx, cy, *a, **kw)
        self.server.make_heightmap = counted
        c.send({"type": "prepare_terrain", "requestId": 6, "anchorId": aid, "cx": 1024, "cy": 0})
        tr, seen = c.until(lambda m: m["type"] == "terrain_ready", timeout=30)
        self.server.make_heightmap = make
        self.assertEqual((tr["requestId"], tr["cx"]), (6, 1024.0))
        self.assertNotIn(key, built)
        self.assertEqual(os.path.basename(tr["heightmap"]), cached)
        far.apply(seen)
        if not [m for m in seen if m["type"] == "far_done"] or self.conn().dirty:
            self.stream_until_done(far, aid)
        self.check_cover(far, aid, 900, 0, [(512, 0), (1024, 0)])

        # --- origin rebase: new anchor at the player's position, terrain hinted at (256, 0) ---
        lat2, lon2, _ = self.server.anchors[aid].frame.enu_to_geodetic(900.0, 0.0, 0.0)
        a2 = self.prepare_anchor(7, float(lat2), float(lon2), cx=300, cy=-20)
        aid2 = a2["anchorId"]
        self.assertGreater(aid2, aid)
        self.check_terrain(a2["terrain"], 256.0, 0.0)
        old_keys = far.keys(aid)
        f1, f2 = self.server.anchors[aid].frame, self.server.anchors[aid2].frame
        mark = len(far.order)
        c.send({"type": "commit_anchor", "anchorId": aid2})
        far.switch(aid2)
        c.send({"type": "commit_terrain", "anchorId": aid2, "cx": 256, "cy": 0})
        self.pose(aid2, 0, 0, held=[aid])                   # the mod keeps the old tiles meanwhile
        done, seen = self.stream_until_done(far, aid2)
        self.check_swaps(seen, aid2)
        # (hysteresis may keep a node refined that a fresh select() at exactly (0, 0) would not)
        self.assertEqual(far.keys(aid2), set(self.conn().desired))
        self.check_cover(far, aid2, 0, 0, [(256, 0)])
        self.assertEqual(far.keys(aid), set())              # every old tile was removed...
        order = far.order[mark:]
        old_removed = [i for i, (k, a, _) in enumerate(order) if k == "remove" and a == aid]
        self.assertEqual(len(old_removed), len(old_keys))
        # ...each one only after every new tile covering its (transformed) area had been swapped in.
        for r in old_removed:
            bb = ff.transform_bbox(f1, f2, ff.tile_of(order[r][2]).bbox)
            later = [k for kd, a, x in order[r + 1:] if kd == "swap" and a == aid2 for k in x["add"]]
            self.assertFalse([k for k in later if overlaps(ff.tile_of(k).bbox, bb)], order[r])
        self.assertGreater(max(old_removed), len(order) // 2)   # progressively, not all up front
        self.assertFalse([m for m in seen if m["type"] in ("far_tile", "far_swap", "far_done")
                          and m["anchorId"] == aid])
        # The superseded anchor's files go once the new set is complete, after a delay (the mod
        # may still show old tiles right after far_done)...
        before = len(glob.glob(os.path.join(self.server.out_dir, f"far_{aid}_*")))
        self.assertTrue(before)
        # ...and never while the mod still has objects of that anchor (pose.held). In-game
        # 2026-10-10 a rebase reload at speed outlasted the fixed delay: the engine then logged
        # "Could not open '...far_<old>_....cdae'" for every old tile still shown.
        time.sleep(4 * self.server.prune_delay)
        self.assertEqual(len(glob.glob(os.path.join(self.server.out_dir, f"far_{aid}_*"))), before)
        self.assertIn(aid, self.server.held_anchors())
        self.pose(aid2, 0, 0, held={})                      # empty Lua table: may encode as {}
        # Deleted gradually, not in one burst (a burst stalled the game ~300 ms, in-game 2026-10-10):
        # once deletion has started there are still files left for a while.
        # (delete_interval 2 ms: on Windows ~16 ms, its event loop's timer resolution; the pacing itself is
        # DeleteQueueTest's)
        # Waited for until the server says its part is done: the old anchor pruned (a prune waits while one of its
        # builds runs) and the paced queue drained. A wall-clock limit measured the machine's load instead: under the
        # gate's idle-priority lanes the loop, the delete thread and the builds took >20 ms per file of hops between
        # them (gates 295, 298: 659 files left after 18 s while the queue was still draining).
        s = self.server

        async def drained():        # (on the loop: prune() forgets the anchor and queues its files in one callback)
            return aid not in s.anchors and not s.delete_queue and not s._deleting

        def server_done():
            return asyncio.run_coroutine_threadsafe(drained(), self.loop).result(60)
        end = time.monotonic() + 300
        partial = False
        while time.monotonic() < end:
            done = server_done()        # (read before the listing: a file listed after it is a file the server left)
            n = len(glob.glob(os.path.join(self.server.out_dir, f"far_{aid}_*")))
            partial |= 0 < n < before
            if n == 0 or done:
                break
            time.sleep(0.01)
        self.assertTrue(partial, "old tile files were deleted all at once")
        self.assertEqual(glob.glob(os.path.join(self.server.out_dir, f"far_{aid}_*")), [])
        self.assertTrue(glob.glob(os.path.join(self.server.out_dir, f"far_{aid2}_*")))

    def test_hysteresis_no_churn(self):
        """A player oscillating +-40 m around an LOD threshold changes nothing after the first swap."""
        c, far = self.c, FarState()
        self.hello()
        aid = self.prepare_anchor(1, LAT, LON)["anchorId"]
        c.send({"type": "commit_anchor", "anchorId": aid})
        self.pose(aid, -40, 0)
        self.stream_until_done(far, aid)
        self.pose(aid, 40, 0)                   # L1 node 1_3_0 refines (d < 3 * 512)
        _, seen = self.stream_until_done(far, aid)
        self.assertTrue([m for m in seen if m["type"] == "far_swap" and "1_3_0" in m["remove"]])
        time.sleep(0.3)
        for x in (-40, 40, -40, 40, -40):
            self.pose(aid, x, 0)
        quiet = c.drain(0.6)
        self.assertFalse([m for m in quiet if m["type"].startswith("far_")], quiet[:3])

    def test_pending_block_streams_first(self):
        """prepare_terrain forces L0 over the pending block, built ahead of everything else."""
        c, far = self.c, FarState()
        self.hello()
        aid = self.prepare_anchor(1, LAT, LON)["anchorId"]
        c.send({"type": "commit_anchor", "anchorId": aid})
        self.pose(aid, 0, 0)
        self.stream_until_done(far, aid)
        # A block 3 km away (beyond the L0 range of the K rule): its 64 L0 tiles (2 km) are new.
        c.send({"type": "prepare_terrain", "requestId": 2, "anchorId": aid, "cx": 3072, "cy": 3072})
        _, seen = self.stream_until_done(far, aid)
        bb = ff.Block(3072, 3072, self.block).bbox
        tiles = [m["key"] for m in seen if m["type"] == "far_tile"]
        l0 = [k for k in tiles if ff.tile_of(k).level == 0 and overlaps(ff.tile_of(k).bbox, bb)]
        self.assertEqual(len(l0), 64)
        self.assertLessEqual(set(l0), set(tiles[:64 + self.server.tile_workers - 1]))    # see test_session
        self.check_cover(far, aid, 0, 0, [(0, 0), (3072, 3072)])

    def test_resync_hint_far_from_origin_not_clamped(self):
        """Regression (in-game 2026-10-10): after a server restart the mod re-registers its origin
        and asks for the block around the player, e.g. (1280, 0). Clamping that to ±768 made the
        mod reject every answer as stale and re-request ~4 times per second, forever."""
        self.hello()
        for i, (cx, cy) in enumerate([(1280, 0), (-9984, 4096), (16128, -16128)]):  # up to the 16 km rebase max
            t = self.prepare_anchor(10 + i, LAT, LON, cx=cx, cy=cy)["terrain"]
            self.assertEqual((t["cx"], t["cy"]), (cx, cy))

    def test_teleport_streams_around_new_origin(self):
        """After a teleport the far field is built around the new origin even before
        the first pose in the new frame (the mod sends none while placing the player)."""
        c, far = self.c, FarState()
        self.hello()
        aid = self.prepare_anchor(1, LAT, LON)["anchorId"]
        c.send({"type": "commit_anchor", "anchorId": aid})
        self.pose(aid, 3000, 0)
        self.stream_until_done(far, aid)
        aid2 = self.prepare_anchor(2, LAT + 2, LON + 3)["anchorId"]
        c.send({"type": "commit_anchor", "anchorId": aid2})
        far.switch(aid2)
        c.send({"type": "commit_terrain", "anchorId": aid2, "cx": 0, "cy": 0})
        done, seen = self.stream_until_done(far, aid2)
        want, _ = ff.select(0.0, 0.0, [ff.Block(0.0, 0.0, self.block).bbox])
        adds = [k for m in seen if m["type"] == "far_swap" and m["anchorId"] == aid2 for k in m["add"]]
        self.assertEqual(sorted(adds), sorted(want))
        self.assertEqual(far.keys(aid2), set(want))
        self.assertEqual(far.keys(aid), set())

    def test_resync_streams_around_first_terrain(self):
        """A resync after a server restart commits an anchor whose first terrain is around a
        distant player: before its first pose the far field starts there, not at the origin."""
        self.hello()
        aid = self.prepare_anchor(1, LAT, LON, cx=12288, cy=-4096)["anchorId"]

        async def commit():
            self.conn().commit_anchor(aid)
            return self.conn().focus
        self.assertEqual(asyncio.run_coroutine_threadsafe(commit(), self.loop).result(10), (12288.0, -4096.0))

    @mock.patch.object(earthd, "HM_CACHE", 6)     # (the eviction rule, at the cache size it was written for)
    def test_fresh_terrain_survives_eviction_after_rebase(self):
        """Regression (integration drive, 2026-10-10): after a rebase the protected heightmaps (the
        last three committed, the last two sent, every recent anchor's first terrain) outnumbered
        HM_CACHE, so each new prefetch was deleted as soon as it was built and rebuilt on every
        pose. The terrain just built is kept, and a committed anchor's first terrain is not
        protected any more."""
        s = self.server
        frame = s.new_anchor(LAT, LON).frame
        s.anchors = {1: earthd.Anchor(1, LAT, LON, frame, first_terrain=(0.0, 0.0)),
                     2: earthd.Anchor(2, LAT, LON, frame, first_terrain=(512.0, 0.0))}

        class Conn:
            active = 2
        s.connections = {Conn()}
        s.hm_committed.extend([(1, 2560.0, 0.0), (1, 3072.0, 0.0), (2, 512.0, 0.0)])
        s.hm_sent.extend([(2, 512.0, 0.0), (2, 1024.0, 256.0)])
        for key in [(1, 0.0, 0.0), (1, 2048.0, 0.0), (1, 2560.0, 0.0), (1, 3072.0, 0.0), (2, 512.0, 0.0),
                    (2, 1024.0, 256.0)]:
            s.hm[key] = {}
        fresh = (2, 768.0, 256.0)
        s.hm[fresh] = {}
        s.evict_heightmaps(fresh=fresh)
        self.assertIn(fresh, s.hm)
        self.assertLessEqual(len(s.hm), earthd.HM_CACHE)
        self.assertNotIn((1, 0.0, 0.0), s.hm)               # anchor 1 is committed: not protected
        for key in set(s.hm_committed) | set(s.hm_sent):
            self.assertIn(key, s.hm)
        s.connections = set()

    @mock.patch.object(earthd, "HM_CACHE", 6)
    def test_blocks_built_ahead_survive_eviction(self):
        """A fast player's chain of blocks built ahead is longer than the cache has room for beside the protected
        ones: the blocks the prediction lists stay, the ones behind the car go, the one listed longest ago first
        (in the order they were built the next block on the car's road went first and was built again as the car
        asked for it, 17 of a 300 km/h drive's 83 blocks, 2026-11-18)."""
        s = self.server
        frame = s.new_anchor(LAT, LON).frame
        s.anchors = {1: earthd.Anchor(1, LAT, LON, frame)}
        block = s.layout.block_at
        ahead = [(1, 384.0 * i, 0.0) for i in range(4, 13)]         # (the next block and 8 after it)
        behind = [(1, 384.0 * i, 0.0) for i in range(-2, 1)]        # (passed: no prediction lists them any more)

        class Conn:
            active = 1
            predicted_block = block(*ahead[0][1:])
            predicted_chain = [block(*k[1:]) for k in ahead[1:]]
            chain_wanted_at = {**{k[1:]: 100.0 for k in ahead}, behind[0][1:]: 50.0, behind[2][1:]: 70.0}
        s.connections = {Conn()}
        try:
            s.hm_committed.extend([(1, 384.0 * i, 0.0) for i in (1, 2, 3)])
            s.hm_sent.append((1, 384.0 * 3, 0.0))
            for key in ahead[:5] + behind[::-1] + list(s.hm_committed) + ahead[5:]:      # (built in any order)
                s.hm[key] = {}
            s.evict_heightmaps(fresh=ahead[-1])
            for key in ahead + list(s.hm_committed):
                self.assertIn(key, s.hm)
            self.assertEqual([k for k in behind if k in s.hm], [])
            # with room for some of what is behind: the one no prediction listed goes first, then the oldest listing
            s.hm.clear()
            for key in behind + list(s.hm_committed) + ahead[:1]:
                s.hm[key] = {}
            Conn.predicted_chain = []
            with mock.patch.object(earthd, "HM_CACHE", 6):
                s.evict_heightmaps()
            self.assertEqual([k for k in behind if k in s.hm], [behind[0], behind[2]])
            with mock.patch.object(earthd, "HM_CACHE", 5):
                s.evict_heightmaps()
            self.assertEqual([k for k in behind if k in s.hm], [behind[2]])
        finally:
            s.connections = set()
            s.hm.clear()
            s.removes_flush()

    @mock.patch.object(earthd, "HM_CACHE", 6)
    def test_blocks_built_past_a_rebase_survive_eviction(self):
        """The blocks built for the anchor a rebase asked for (Connection.predict_rebase) stay as the ones this
        frame's prediction lists do: no prediction of this frame lists them, and they were the first to go."""
        s = self.server
        frame = s.new_anchor(LAT, LON).frame
        new = earthd.Anchor(2, LAT, LON, frame)
        s.anchors = {1: earthd.Anchor(1, LAT, LON, frame)}
        block = s.layout.block_at
        past = [(2, 384.0 * i, 0.0) for i in range(1, 5)]
        behind = [(1, 384.0 * i, 0.0) for i in range(-6, 0)]

        class Conn:
            active = 1
            predicted_block = None
            predicted_chain = []
            chain_wanted_at = {k[1:]: 50.0 for k in behind}
            rebase_to = (new, 0.0, 0.0)
            rebase_chain = [block(*k[1:]) for k in past]
        s.connections = {Conn()}
        try:
            for key in past + behind:
                s.hm[key] = {}
            s.evict_heightmaps()
            self.assertEqual([k for k in past if k not in s.hm], [])
            self.assertEqual(len(s.hm), 6)
        finally:
            s.connections = set()
            s.hm.clear()
            s.removes_flush()
    @mock.patch.object(earthd, "HM_CACHE", 4)
    def test_eviction_drops_the_blocks_the_mod_never_had_first(self):
        """Daytona laps (2026-11-19): ~30 prefetched guesses a lap beside the ~10 blocks the mod asked for pushed those
        out before the car was back on them. The guesses go first, then the used ones, least recently used first."""
        s = self.server
        s.hm.clear()
        s.hm_committed.clear()
        s.hm_sent.clear()
        used = [(1, 0.0, 0.0), (1, 128.0, 0.0), (1, 256.0, 0.0)]
        for key in used:
            s.hm[key] = {}
            s.hm_sent.append(key)
        guesses = [(1, 0.0, 512.0), (1, 0.0, 640.0), (1, 0.0, 768.0)]
        for key in guesses:
            s.hm[key] = {}
        s.hm_committed.append(used[-1])
        s.evict_heightmaps(fresh=guesses[-1])
        self.assertEqual(set(s.hm), {used[0], used[1], used[2], guesses[-1]})
        self.assertIn(used[0], s.hm_sent.ever)
        self.assertNotIn(guesses[0], s.hm_sent.ever)
        s.hm[(1, 0.0, 896.0)] = {}           # (one more: the last guess goes, no longer the fresh one)
        s.evict_heightmaps(fresh=(1, 0.0, 896.0))
        self.assertEqual(set(s.hm), set(used) | {(1, 0.0, 896.0)})
        s.hm_sent.append((1, 0.0, 896.0))    # (the mod has it: now the least recently used it had goes, never protected)
        s.hm[(1, 0.0, 1024.0)] = {}
        s.evict_heightmaps(fresh=(1, 0.0, 1024.0))
        self.assertEqual(set(s.hm), {used[1], used[2], (1, 0.0, 896.0), (1, 0.0, 1024.0)})
        self.assertNotIn(used[0], s.hm_sent.ever)
        s.hm.clear()
        s.removes_flush()

    def test_a_slow_terrain_request_is_logged_and_still_answered(self):
        c = self.c
        self.hello()
        aid = self.prepare_anchor(1, LAT, LON)["anchorId"]
        c.send({"type": "commit_anchor", "anchorId": aid})
        slow = self.server.make_heightmap

        def make(*a, **kw):
            time.sleep(0.5)
            return slow(*a, **kw)
        with mock.patch.object(earthd, "TERRAIN_STUCK_S", 0.2), mock.patch.object(self.server, "make_heightmap", make), \
                self.assertLogs("earthd", "WARNING") as logs:
            c.send({"type": "prepare_terrain", "requestId": 3, "anchorId": aid, "cx": 512, "cy": 0})
            tr, _ = c.until(lambda m: m["type"] == "terrain_ready", timeout=60)
        self.assertEqual(tr["requestId"], 3)
        self.assertTrue(any("still building" in m for m in logs.output), logs.output)

    def test_prefetch_predicts_from_the_pending_block(self):
        """With a terrain request pending, the mod's next request comes after it commits that one,
        so the prefetch predicts from the pending block (not the committed one)."""
        c = self.c
        self.hello()
        aid = self.prepare_anchor(1, LAT, LON)["anchorId"]
        c.send({"type": "commit_anchor", "anchorId": aid})
        c.send({"type": "commit_terrain", "anchorId": aid, "cx": 0, "cy": 0})
        c.send({"type": "prepare_terrain", "requestId": 2, "anchorId": aid, "cx": 512, "cy": 0})
        c.until(lambda m: m["type"] == "terrain_ready", timeout=60)
        self.pose(aid, 760, 0, vx=30)
        rule = self.server.follow                       # terrain mode's 2 km table
        want = ff.Block(*earthd.predict_request(760, 0, 30, 0, 512, 0, rule), self.block)
        self.assertEqual(want, ff.Block(1024.0, 0.0, self.block))
        self.assertNotEqual(want, ff.Block(*earthd.predict_request(760, 0, 30, 0, 0, 0, rule), self.block))
        end = time.monotonic() + 10
        while self.conn().predicted_block != want and time.monotonic() < end:
            time.sleep(0.02)
        self.assertEqual(self.conn().predicted_block, want)
        self.assertEqual(self.conn().pending_block, ff.Block(512.0, 0.0, self.block))

    def test_retired_tiles_survive_cache_eviction(self):
        """A tile swapped out (or evicted from the held set) stays on disk for retired_keep: the mod
        still shows it until the swap has run and deletes it time-sliced (minutes with a backlog)."""
        self.assertGreaterEqual(earthd.RETIRED_KEEP, 600.0)
        self.server.retired_keep = 60.0

        async def run():
            conn = self.conn()
            conn.active = 1
            conn.far.retire_at((1, "0_0_0"), time.monotonic())
            used = self.server.in_use()
            conn.far.retire_at((1, "0_0_0"), conn.retired[(1, "0_0_0")] - 61.0)
            return used, self.server.in_use()
        self.hello()
        used, later = asyncio.run_coroutine_threadsafe(run(), self.loop).result(10)
        self.assertIn((1, "0_0_0"), used)
        self.assertNotIn((1, "0_0_0"), later)

    def test_cache_eviction_spares_tiles_still_to_send(self):
        """Regression (in-game 2026-10-10): with the cache over TILE_CACHE, eviction must not pick
        tiles of the active anchor that are desired but not sent yet: their files were deleted
        right before the far_tile went out, and the mod's import failed ("No Mesh")."""
        self.assertEqual(self.server.tile_cache, earthd.TILE_CACHE[self.cells])
        self.server.tile_cache = 40     # far below the ~700-tile initial set (this server only)
        c, far = self.c, FarState()
        self.hello()
        aid = self.prepare_anchor(1, LAT, LON)["anchorId"]
        c.send({"type": "commit_anchor", "anchorId": aid})
        c.send({"type": "commit_terrain", "anchorId": aid, "cx": 0, "cy": 0})
        self.pose(aid, 0, 0)
        done, seen = self.stream_until_done(far, aid)
        missing = [m["shape"] for m in seen if m["type"] == "far_tile"
                   and not os.path.exists(os.path.join(self.server.out_dir, os.path.basename(m["shape"])))]
        self.assertEqual(missing, [])

    @mock.patch.object(earthd, "HM_CACHE", 6)     # (the eviction rule, at the cache size it was written for)
    def test_heightmap_cleanup_and_errors(self):
        c = self.c
        self.hello()
        a = self.prepare_anchor(1, LAT, LON)
        aid = a["anchorId"]
        c.send({"type": "commit_anchor", "anchorId": aid})
        heights = {0: os.path.basename(a["terrain"]["heightmap"])}
        for n, cx in enumerate(range(256, 256 * 10, 256)):
            c.send({"type": "prepare_terrain", "requestId": 10 + n, "anchorId": aid, "cx": cx, "cy": 0})
            m, _ = c.until(lambda m: m["type"] == "terrain_ready" and m["requestId"] == 10 + n, timeout=60)
            heights[cx] = os.path.basename(m["heightmap"])
            if n == 2:
                c.send({"type": "commit_terrain", "anchorId": aid, "cx": cx, "cy": 0})
        end = time.monotonic() + 20             # (the cache's trimming deletes run on a thread: wait for them, not a fixed 0.2 s)
        while time.monotonic() < end and len(glob.glob(os.path.join(self.server.out_dir, "hm_*.png"))) > earthd.HM_CACHE:
            time.sleep(0.02)
        files = sorted(os.path.basename(p) for p in glob.glob(os.path.join(self.server.out_dir, "hm_*.png")))
        self.assertLessEqual(len(files), earthd.HM_CACHE, files)
        # Never deleted: the committed terrain, the two before it, the last two handed out.
        for cx in (0, 768, 2048, 2304):
            self.assertIn(heights[cx], files)
        self.assertNotIn(heights[256], files)
        # Unknown anchor / missing fields -> terrain_error; the connection stays up.
        c.send({"type": "prepare_terrain", "requestId": 99, "anchorId": 42, "cx": 0, "cy": 0})
        m, _ = c.until(lambda m: m["type"] == "terrain_error", timeout=10)
        self.assertEqual((m["requestId"], m["anchorId"]), (99, 42))
        c.send({"type": "prepare_terrain", "requestId": 100, "anchorId": aid})
        m, _ = c.until(lambda m: m["type"] == "terrain_error", timeout=10)
        self.assertEqual(m["requestId"], 100)
        c.send({"type": "commit_terrain", "anchorId": aid, "cx": "x"})
        c.send({"type": "pose", "anchorId": aid, "x": float("nan")})
        self.hello()

    def test_protocol_mismatch(self):
        self.c.send({"type": "hello", "protocol": 3, "modVersion": "0.3.0"})
        m, _ = self.c.until(lambda m: m["type"] == "status", timeout=10)
        self.assertIn("protocol mismatch", m["text"])
        self.assertEqual(m["backlog"], 0)               # no anchor yet
        # a v1.3.1 mod (format 3) is fine with the 32-cell server; any newer format too (it reads 3)
        self.hello(3)
        self.hello(4)

    def test_status_backlog(self):
        """status.backlog (V1_4_SPEC §4, M0) = desired - shown of the current anchor. Status goes out
        on events only by default (v1.3.1); --status-interval re-sends it while the backlog changes."""
        c, far = self.c, FarState()
        self.hello()
        aid = self.prepare_anchor(1, LAT, LON)["anchorId"]
        c.send({"type": "commit_anchor", "anchorId": aid})
        self.pose(aid, 0, 0)
        _, seen = self.stream_until_done(far, aid)
        rest = c.drain(1.0)                 # the set around the predicted block follows; then quiet
        far.apply(rest)
        seen += rest
        status = [m for m in seen if m["type"] == "status"]
        ready = [m for m in status if m["text"].startswith("Far field ready")]
        self.assertTrue(ready)
        self.assertEqual(status[-1], ready[-1])
        self.assertEqual(ready[-1]["backlog"], 0)
        loading = [m for m in status if m["text"].startswith("Far field loading")]
        self.assertTrue(loading and all(m["backlog"] > 0 for m in loading), loading[:2])
        # default: poses alone send no status (v1.3.1)
        for _ in range(3):                  # (0, 0) sits exactly on the 1536 m L1 split distance
            self.pose(aid, 0, 0)
        self.assertFalse([m for m in c.drain(0.4) if m["type"] == "status"])
        # --status-interval: a move far enough to change the far set reports the backlog, which the
        # streaming then drains back to 0
        self.server.status_interval = 0.01
        conn = self.conn()
        self.pose(aid, 3000, 0)
        backlogs = []
        for _ in range(400):
            m, seen = c.until(lambda m: m["type"] in ("status", "far_done"), timeout=60)
            far.apply(seen + [m])
            if m["type"] == "status":
                backlogs.append(m["backlog"])
            elif m["anchorId"] == aid:
                break
            self.pose(aid, 3000, 0)
        self.assertGreater(max(backlogs), 20)
        self.pose(aid, 3000, 0)
        time.sleep(0.05)
        self.pose(aid, 3000, 0)
        m, _ = c.until(lambda m: m["type"] == "status", timeout=10)
        self.assertEqual(m["backlog"], 0)
        self.assertEqual(conn.backlog(), 0)
        self.assertEqual(m["text"], conn.last_status)       # the last text, re-sent
        self.pose(aid, 3000, 0)                             # unchanged backlog: nothing re-sent
        self.assertFalse([m for m in c.drain(0.3) if m["type"] == "status"])


class DaeServerTest(ServerTest):
    """The --far-format dae fallback: same protocol, Collada shapes."""
    far_format = "dae"

    # One full session is enough for the fallback.
    test_hysteresis_no_churn = test_pending_block_streams_first = None
    test_resync_hint_far_from_origin_not_clamped = test_teleport_streams_around_new_origin = None
    test_heightmap_cleanup_and_errors = test_protocol_mismatch = test_status_backlog = None


class MeshServerTest(ServerHarness):
    """--near-visual mesh with imagery (the v1.3 default): tiles down to the exact level (L-2; L-1
    with 64 cells), no block forcing, no sink, every tile with its own material and DDS texture."""
    near_visual = "mesh"
    with_imagery = True

    def start(self, x=0.0, y=0.0, cam_first=False):
        """cam_first: a pose (its camera) before the commits. The mod sends it a frame after them; the builds the server
        starts meanwhile go by distance alone (it has no view cone yet), and how many depends on the machine's load."""
        far = FarState()
        self.hello()
        aid = self.prepare_anchor(1, LAT, LON)["anchorId"]
        self.dispatched = self.record_dispatch()
        if cam_first:
            self.pose(aid, x, y)        # (a pose of a prepared, newer anchor commits it: connection_pose)
        self.c.send({"type": "commit_anchor", "anchorId": aid})
        self.c.send({"type": "commit_terrain", "anchorId": aid, "cx": 0, "cy": 0})
        self.pose(aid, x, y)
        t0 = time.monotonic()
        done, seen = self.stream_until_done(far, aid)
        return far, aid, done, seen, time.monotonic() - t0

    def test_session(self):
        c = self.c
        # (the camera before the first build: under the gate's load up to a worker round of tiles was started before
        # the mod's first pose and sent first, ranked [0, 0, 0, 16, ...] by view distance, gates 295 and 298)
        far, aid, done, seen, dt = self.start(cam_first=True)
        stats = self.server.level_stats
        print(f"\n  mesh initial set: {done['count']} tiles in {dt:.2f} s (synthetic DEM + imagery); "
              "per level build/texture ms: " + ", ".join(
                  f"L{lvl} {1000 * np.median([v[0] for v in st]):.0f}/{1000 * np.median([v[1] for v in st]):.0f}"
                  for lvl, st in sorted(stats.items())), file=sys.stderr)
        lay = self.layout
        ex = lay.exact_level
        want, _ = ff.select(0.0, 0.0, [], min_level=lay.min_level, layout=lay)
        self.assertEqual(far.keys(aid), set(want))
        self.assertEqual(done["count"], len(want))
        self.assertEqual(min(ff.tile_of(k).level for k in want), ex)
        tiles = [m for m in seen if m["type"] == "far_tile"]
        self.check_tile_msgs(seen, aid)
        self.check_swaps(seen, aid)
        self.check_cover(far, aid, 0, 0, [])
        self.assertFalse([m for m in tiles if "sink" in m])
        # nearest first (view-weighted: the poses' camera looks north from 8 m behind the player), by the order the
        # builds start in (record_dispatch: the sends are in completion order, any number apart under load), up to
        # tile_workers positions
        dispatched = list(self.dispatched)  # (the initial set's)
        self.assertEqual(sorted(dispatched), sorted(want))
        cone = ff.view_cone({"x": 0, "y": -8, "fx": 0, "fy": 1, "fovDeg": 60})
        vd = sorted(ff.view_distance(ff.tile_of(k), cone, 0, 0) for k in want)
        slack = self.server.tile_workers
        ranks = [sum(1 for v in vd if v < ff.view_distance(ff.tile_of(k), cone, 0, 0)) for k in dispatched[:8]]
        self.assertTrue(all(ff.view_distance(ff.tile_of(k), cone, 0, 0) <= vd[8 + slack] for k in dispatched[:8]),
                        f"the first 8 built ranked {ranks} by view distance (slack {slack})")
        self.assertEqual(ff.tile_of(dispatched[0]).level, ex)
        # textures: DXT1 with mips, the layout's size per level (32 cells: TEX_NEAR for the two
        # finest levels, TEX_FAR beyond; 64: 256 px to L1, 512 from L2); shapes name the material
        # and have the layout's triangle count (8704 with 64 cells) up to L0
        for m in tiles[:3] + [t for t in tiles if t["level"] >= 0][:3] + [t for t in tiles if t["level"] >= 2][:2]:
            with open(self.fs(m["texture"]), "rb") as f:
                w, h, mips, fourcc, _ = imagery.read_dds_info(f.read())
            px = lay.tex_size(m["level"])
            if self.cells == 32:
                self.assertEqual(px, earthd.TEX_NEAR if m["level"] <= -1 else earthd.TEX_FAR)
            else:
                self.assertEqual(px, 512 if m["level"] >= 2 else 256)
            self.assertEqual((w, h, mips, fourcc), (px, px, int(math.log2(px)) + 1, b"DX10" if imagery.FAR_SRGB else b"DXT1"))
            shape = cdae.read(self.fs(m["shape"]))
            self.assertEqual(shape["materials"][0]["name"], m["material"])
            self.assertEqual(shape["meshes"][0]["tverts2"][0], shape["meshes"][0]["verts"][0])
            if m["level"] < ff.ADAPT_MIN_LEVEL:      # the lattice; adaptive meshes beyond (no more)
                self.assertEqual(shape["meshes"][0]["indices"][0], 3 * lay.tris)
            else:
                self.assertLessEqual(shape["meshes"][0]["indices"][0], 3 * lay.tris)
        # the terrain block is physics only: following it changes no tile
        c.send({"type": "prepare_terrain", "requestId": 5, "anchorId": aid, "cx": 512, "cy": 0})
        tr, seen = c.until(lambda m: m["type"] == "terrain_ready", timeout=60)
        far.apply(seen)
        c.send({"type": "commit_terrain", "anchorId": aid, "cx": 512, "cy": 0})
        quiet = c.drain(0.5)
        self.assertFalse([m for m in seen + quiet if m["type"].startswith("far_")])
        # driving: every step covers the radius square exactly once, swaps replace footprints
        changes = 0
        for x in range(30, 331, 60):
            self.pose(aid, float(x), 10.0, vx=30.0)
            conn = self.conn()
            t0 = time.monotonic()
            while conn.focus != (float(x), 10.0) and time.monotonic() - t0 < 10:   # pose handled
                time.sleep(0.005)
            # focus changes before selection, which can release the GIL. Observe the result on its owner loop,
            # after the pose handler, rather than mistaking the old set for a quiet step mid-selection.
            async def selected():
                return set(conn.desired)
            desired = asyncio.run_coroutine_threadsafe(selected(), self.loop).result(10)
            if desired == far.keys(aid):
                # a step inside the hysteresis band changes nothing (64 cells: 60 m is under half the
                # exact tile), so no far_done follows; nothing may be streamed either
                seen = c.drain(0.3)
                far.apply(seen)
                self.assertFalse([m for m in seen if m["type"].startswith("far_")], seen[:2])
            else:
                changes += 1
                done, seen = self.stream_until_done(far, aid)
            self.check_tile_msgs(seen, aid)
            self.check_swaps(seen, aid)
            self.check_cover(far, aid, float(x), 10.0, [])
            self.assertEqual(far.keys(aid), set(self.conn().desired))
            r = lay.near_radii[ex]
            for k in far.keys(aid):
                t = ff.tile_of(k)
                if t.distance(x, 10.0) < r - 0.25 * r:
                    self.assertEqual(t.level, ex, k)
        self.assertGreaterEqual(changes, 2)
        self.assertFalse(far.held)

    def test_hysteresis_no_churn_near(self):
        """+-20 m around the 150 m threshold to the exact level: no tile changes after the first
        swap. (32 cells: node -1_1_0, x 128..256, refines at d < 150 m, i.e. x > -22; 64 cells:
        node 0_1_0, x 256..512, at x > 106.)"""
        node = ff.Tile(self.layout.exact_level + 1, 1, 0)
        thr = node.bbox[0] - self.layout.near_radii[self.layout.exact_level]
        far, aid, _, _, _ = self.start(thr - 38.0, 30.0)
        self.pose(aid, thr + 20.0, 30.0)
        _, seen = self.stream_until_done(far, aid)
        self.assertTrue([m for m in seen if m["type"] == "far_swap" and node.key in m["remove"]])
        time.sleep(0.3)
        for x in (thr - 20.0, thr + 20.0, thr - 20.0, thr + 20.0, thr - 20.0):
            self.pose(aid, float(x), 30.0)
        quiet = self.c.drain(0.6)
        self.assertFalse([m for m in quiet if m["type"].startswith("far_")], quiet[:3])

    @mock.patch.object(genground, "ON", False)      # (the 1 m photos' failures: BNE_GEN_GROUND=off)
    def test_imagery_failure_allocates_fallback_material_for_retexture(self):
        """Under temporary network trouble (online mode), tiles receive a pooled material and fallback
        texture so they can be retextured in-place via far_retex once the host recovers (ROADMAP)."""
        class Broken(FakeImagery):
            def render(self, *a, **kw):
                raise imagery.ImageryError("host timeout")
        self.server.imagery = Broken(os.path.join(self.tmp.name, "cache", "broken"))
        far = FarState()
        self.c.send({"type": "hello", "protocol": 4, "format": self.MOD_FORMAT, "modVersion": "0.4.0"})
        aid = self.prepare_anchor(1, LAT, LON)["anchorId"]
        self.c.send({"type": "commit_anchor", "anchorId": aid})
        self.pose(aid, 0, 0)
        _, seen = self.stream_until_done(far, aid)
        tiles = [m for m in seen if m["type"] == "far_tile"]
        self.assertTrue(tiles)
        self.assertTrue(all("material" in m and "texture" in m for m in tiles))
        self.assertEqual(len(self.server.degraded), len(tiles))
        shape = cdae.read(self.fs(tiles[0]["shape"]))
        self.assertTrue(shape["materials"][0]["name"].startswith("bngEarthFar_"))
        self.assertNotEqual(shape["meshes"][0]["tverts2"][0], 0)

    @mock.patch.object(genground, "ON", False)      # (the 1 m photos' failures: BNE_GEN_GROUND=off)
    def test_offline_imagery_failure_falls_back_to_palette(self):
        """In offline mode, tiles keep the shared palette material (bnge_far_palette) with no per-tile
        material slot."""
        class Broken(FakeImagery):
            def render(self, *a, **kw):
                raise imagery.ImageryError("offline")
        self.server.net.offline_flag = True
        self.server.imagery = Broken(os.path.join(self.tmp.name, "cache", "broken"))
        far = FarState()
        self.c.send({"type": "hello", "protocol": 4, "format": self.MOD_FORMAT, "modVersion": "0.4.0"})
        aid = self.prepare_anchor(1, LAT, LON)["anchorId"]
        self.c.send({"type": "commit_anchor", "anchorId": aid})
        self.pose(aid, 0, 0)
        _, seen = self.stream_until_done(far, aid)
        tiles = [m for m in seen if m["type"] == "far_tile"]
        self.assertTrue(tiles)
        self.assertFalse([m for m in tiles if "material" in m or "texture" in m or "tex" in m])
        shape = cdae.read(self.fs(tiles[0]["shape"]))
        self.assertEqual(shape["materials"][0]["name"], ff.MATERIAL)
        self.assertEqual(shape["meshes"][0]["tverts2"][0], 0)

    @mock.patch.object(genground, "ON", False)      # (the 1 m photos' failures: BNE_GEN_GROUND=off)
    def test_temporary_full_breaker_outage_allocates_material_and_recovers_via_retex(self):
        """When all breakers are open during a full temporary outage (Fetcher.offline is True,
        but offline_flag is False), tiles still receive fallback material and recover in-place via
        far_retex once breakers close and hosts recover."""
        class Broken(FakeImagery):
            def render_where(self, *a, **kw):
                raise imagery.ImageryError("temporary outage: all breakers open")
        working_dir = os.path.join(self.tmp.name, "cache", "working")
        broken_dir = os.path.join(self.tmp.name, "cache", "broken")
        self.server.imagery = Broken(broken_dir)
        self.server.net.register_chain("imagery", [s_.url for s_ in self.server.imagery.chain])

        # Trip all breakers across all registered chains: makes Fetcher.offline True!
        with self.server.net._lock:
            all_hosts = {h for c in self.server.net._chains.values() for h in c}
        for h_name in all_hosts:
            self.server.net.host(h_name).breaker.trip(60.0)
        self.assertTrue(self.server.net.offline)
        self.assertFalse(self.server.net.offline_flag)

        far = FarState()
        self.c.send({"type": "hello", "protocol": 4, "format": self.MOD_FORMAT, "modVersion": "0.4.0"})
        aid = self.prepare_anchor(1, LAT, LON)["anchorId"]
        self.c.send({"type": "commit_anchor", "anchorId": aid})
        self.pose(aid, 0, 0)
        _, seen = self.stream_until_done(far, aid)
        tiles = [m for m in seen if m["type"] == "far_tile"]
        self.assertTrue(tiles)
        # Even with all breakers open, tiles received pooled material and fallback texture!
        self.assertTrue(all("material" in m and "texture" in m for m in tiles))
        self.assertEqual(len(self.server.degraded), len(tiles))

        # Now hosts recover: reset breakers and restore working imagery
        self.server.imagery = FakeImagery(working_dir)
        for h_name in all_hosts:
            b = self.server.net.host(h_name).breaker
            with mock.patch.object(b, "clock", return_value=b.open_until):
                self.assertEqual(b.allow()[:2], (True, True))
                self.assertTrue(b.success())
        self.assertFalse(self.server.net.offline)

        # Close circuit for imagery hosts to trigger recovery
        self.server.retex_rate = 500
        for host in self.server.imagery_hosts():
            self.server._on_circuit_closed(host)

        # Drain messages until far_retex recovers degraded tiles
        swaps = []
        t0 = time.time()
        while time.time() - t0 < 5.0 and not swaps:
            msgs = self.c.drain(0.2)
            swaps.extend(m for m in msgs if m.get("type") == "far_retex")
        self.assertTrue(len(swaps) > 0)
        self.assertEqual(swaps[0]["type"], "far_retex")
        self.assertTrue(swaps[0]["texture"].endswith("_r1.dds"))
        self.assertLess(len(self.server.degraded), len(tiles))


class MeshServer64Test(MeshServerTest):
    """The same with --cells 64 (docs/V1_4_SPEC.md §3.1, M1): FORMAT 4, hello.cells, far_tile.tex,
    tiles down to L-1 (the physics lattice), 8704 tris, 512 px from L2."""
    cells = 64

    def test_old_mod_format_mismatch(self):
        """A v1.3.1 mod (format 3) cannot read 64-cell tiles: the server says so."""
        self.c.send({"type": "hello", "protocol": 4, "format": 3, "modVersion": "0.4.0"})
        m, _ = self.c.until(lambda m: m["type"] == "status", timeout=10)
        self.assertIn("format mismatch: mod 3, server 4", m["text"])
        h, _ = self.c.until(lambda m: m["type"] == "hello", timeout=10)
        self.assertEqual((h["format"], h["cells"]), (4, 64))

    # (MeshServer64Block512Test ran this with --block 512 (M4); since 2026-11-01 the 1 km block, 1024² at 1 m, is
    # the default. The 2 km one, --block 2048: LayoutServerTest.test_block_sizes and test_protocol_agreement.)
    def test_block_1km_terrain_and_prefetch(self):
        """The 1 km block (docs/V1_4_SPEC.md §3.5, M4): a 1024² physics block on a 128 m grid, and the prefetch
        predicting the mod's 1 km follow table (with its fast mode)."""
        far, aid, _, _, _ = self.start()
        c, conn = self.c, self.conn()
        self.assertEqual(conn.block, ff.Block(0.0, 0.0, 1024))
        # a request snaps to the 128 m grid; the heightmap is 1024² and shares the lattice
        c.send({"type": "prepare_terrain", "requestId": 7, "anchorId": aid, "cx": 130.0, "cy": -190.0})
        tr, _ = c.until(lambda m: m["type"] == "terrain_ready", timeout=60)
        self.assertEqual((tr["cx"], tr["cy"], tr["size"]), (128.0, -128.0, 1024))
        h = self.check_terrain({k: tr[k] for k in ("cx", "cy", "heightmap", "size", "squareSize", "zBase",
                                                   "maxHeight", "q", "ter")}, 128.0, -128.0)
        self.assertEqual(h.shape, (1024, 1024))
        self.assertEqual(conn.pending_block, ff.Block(128.0, -128.0, 1024))
        self.assertEqual(conn.pending_block.bbox, (-384.0, -640.0, 640.0, 384.0))
        c.send({"type": "commit_terrain", "anchorId": aid, "cx": 128.0, "cy": -128.0})
        t0 = time.monotonic()
        while conn.block != ff.Block(128.0, -128.0, 1024) and time.monotonic() - t0 < 10:
            time.sleep(0.01)
        self.assertEqual((conn.block, conn.pending_block), (ff.Block(128.0, -128.0, 1024), None))
        rule = earthd.FOLLOW_RULES[1024.0]
        # normal mode: the prefetch starts 100 m out and predicts the mod's 1 km target
        for (x, y, vx, vy) in ((228.0 + 0.5, -128.0, 30.0, 0.0), (128.0, -10.0, 0.0, 90.0)):
            self.pose(aid, x, y, vx, vy)
            want = ff.Block(*earthd.predict_request(x, y, vx, vy, 128.0, -128.0, rule), 1024)
            end = time.monotonic() + 10
            while conn.predicted_block != want and time.monotonic() < end:
                time.sleep(0.01)
            self.assertEqual(conn.predicted_block, want, (x, y, vx, vy))
            self.assertEqual((want.cx % 128, want.cy % 128), (0.0, 0.0))
        # below the prefetch start: nothing predicted
        self.pose(aid, 200.0, -128.0, 30.0, 0.0)
        end = time.monotonic() + 10
        while conn.predicted_block is not None and time.monotonic() < end:
            time.sleep(0.01)
        self.assertIsNone(conn.predicted_block)
        # fast mode (200 m/s): the mod tests a point 0.75 s ahead, so the prefetch starts at the centre
        self.pose(aid, 128.0, -128.0, 200.0, 0.0)
        want = ff.Block(512.0, -128.0, 1024)                     # 128 + 600 -> 768, within 420 m: 512
        end = time.monotonic() + 10
        while conn.predicted_block != want and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual(conn.predicted_block, want)


    def test_blocks_past_a_rebase_are_built_from_its_request(self):
        """A fast player's rebase: from its request on the blocks the mod asks for after it are built in the new
        anchor's frame (Connection.predict_rebase), this frame's chain past it is not; at the commit they are the new
        frame's chain."""
        far, aid, _, _, _ = self.start()
        c, conn, s = self.c, self.conn(), self.server
        v = 68.0                                            # 345 km/h, north-east, away from the origin
        self.pose(aid, 600.0, 600.0, v, v)
        lat2, lon2, _ = s.anchors[aid].frame.enu_to_geodetic(600.0, 600.0, 0.0)
        aid2 = self.prepare_anchor(7, float(lat2), float(lon2), cx=256, cy=256, purpose="rebase")["anchorId"]
        self.assertEqual((conn.rebase_to[0].id, conn.rebase_to[1:]), (aid2, (256.0, 256.0)))
        self.pose(aid, 700.0, 700.0, v, v)                  # (still this frame's: the mod commits at its distance)
        end = time.monotonic() + 10
        while not conn.rebase_chain and time.monotonic() < end:
            time.sleep(0.01)
        chain = [(aid2, b.cx, b.cy) for b in conn.rebase_chain]
        self.assertGreaterEqual(len(chain), 2, chain)
        self.assertEqual(conn.predicted_chain, [])
        self.assertTrue(all(k[1] > 256.0 or k[2] > 256.0 for k in chain), chain)
        end = time.monotonic() + 60
        while chain[0] not in s.hm and time.monotonic() < end:
            self.pose(aid, 700.0, 700.0, v, v)
            time.sleep(0.05)
        self.assertIn(chain[0], s.hm, "built before the commit")
        self.assertEqual(conn.active, aid)
        c.send({"type": "commit_anchor", "anchorId": aid2})
        end = time.monotonic() + 10
        while conn.active != aid2 and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual(conn.active, aid2)
        self.assertIsNone(conn.rebase_to)
        self.assertEqual(conn.rebase_chain, [])
        self.assertIn(chain[0], s.hm)
        self.assertEqual(conn.block, ff.Block(256.0, 256.0, 1024))
        # the new frame's own prediction goes on with them: no other block instead of the first one built
        self.pose(aid2, 100.0, 100.0, v, v, held=[aid])
        end = time.monotonic() + 10
        while conn.focus != (100.0, 100.0) and time.monotonic() < end:
            time.sleep(0.01)
        ahead = [b for b in [conn.predicted_block] + list(conn.predicted_chain) if b is not None]
        self.assertEqual((aid2, ahead[0].cx, ahead[0].cy), chain[0])


class MeshServer64HorizonTest(ServerHarness):
    """--horizon (docs/V1_4_SPEC.md §3.6, M1h) with 64 cells and imagery: hello.horizon; the 80 km disc
    until the anchor's zmax grid is built, then the disc to the line-of-sight horizon (the synthetic
    ground is 1200-1800 m everywhere: ~170 km from a 3 m eye) tiled exactly once with the cull; every
    status carries the radius; a climb to 10 km builds a bigger grid, re-sends the radius and brings
    L10 tiles with 128 px textures; a rebase gets its own grid and keeps the eye."""
    near_visual = "mesh"
    with_imagery = True
    cells = 64
    horizon = True

    def eye_pose(self, aid, x, y, cam_z):
        self.c.send({"type": "pose", "anchorId": aid, "x": x, "y": y, "z": cam_z - 2.0, "lat": LAT, "lon": LON,
                     "speed": 0.0, "vx": 0.0, "vy": 0.0,
                     "cam": {"x": x, "y": y - 8, "z": cam_z, "fx": 0, "fy": 1, "fz": 0, "fovDeg": 60}})

    def settle(self, far, aid, want_radius, timeout=180):
        """Stream until the connection's selection has the wanted radius and the mod shows it all."""
        conn = self.conn()
        end = time.monotonic() + timeout
        seen = []
        while time.monotonic() < end:
            m, before = self.c.until(lambda m: m["type"] in ("far_done", "status"), timeout=max(1.0, end - time.monotonic()))
            seen += before + [m]
            far.apply(before + [m])
            if (m["type"] == "far_done" and m["anchorId"] == aid and want_radius(conn.radius)
                    and far.keys(aid) == set(conn.desired)):
                return seen
        self.fail(f"no far_done with the wanted radius (radius {conn.radius})")

    def check_selection(self, far, aid, px, py):
        import test_horizon
        conn, grid = self.conn(), self.server.horizon_grids[aid]
        radius, _ = grid.radius(px, py, conn.eye)
        self.assertEqual(conn.radius, radius)
        cull = ff.Horizon(conn.eye, grid)
        want, refined = ff.select(px, py, (), frozenset(), min_level=self.layout.min_level, layout=self.layout,
                                  radius=radius, max_level=ff.HORIZON_MAX_LEVEL, disc=True, horizon=cull)
        self.assertEqual(far.keys(aid), set(want))
        test_horizon.check_partition(self, want, refined, px, py, radius, cull)
        return want

    def test_horizon_session(self):
        c, far = self.c, FarState()
        self.hello()
        aid = self.prepare_anchor(1, LAT, LON)["anchorId"]
        c.send({"type": "commit_anchor", "anchorId": aid})
        c.send({"type": "commit_terrain", "anchorId": aid, "cx": 0, "cy": 0})
        self.eye_pose(aid, 0.0, 0.0, 3.0)
        seen = self.settle(far, aid, lambda r: r > ff.HORIZON_MIN)
        conn = self.conn()
        self.assertAlmostEqual(conn.eye, 3.0, delta=0.01)
        grid = self.server.horizon_grids[aid]
        self.assertEqual(grid.half, ff.horizon_extent(3.0, earthd.ANCHOR_CENTRE_MAX))
        self.assertTrue(1500.0 <= conn.zmax_region <= 1800.0, conn.zmax_region)
        self.assertAlmostEqual(conn.radius, ff.horizon_distance(conn.eye) + ff.horizon_distance(conn.zmax_region))
        want = self.check_selection(far, aid, 0.0, 0.0)
        today, _ = ff.select(0.0, 0.0, [], min_level=self.layout.min_level, layout=self.layout)
        near = {k for k, t in today.items() if t.distance(0.0, 0.0) < ff.HORIZON_MIN}
        self.assertLessEqual(near, set(want))                        # the near field is today's
        self.assertGreater(len(want), len(today))
        self.check_tile_msgs(seen, aid)
        self.check_swaps(seen, aid)
        status = [m for m in seen if m["type"] == "status"]
        self.assertTrue(status and all("radius" in m for m in status))
        self.assertEqual(status[-1]["radius"], round(conn.radius))
        print(f"\n  horizon session: eye {conn.eye:.0f} m, radius {conn.radius / 1000:.0f} km, {len(want)} tiles "
              f"({len(today)} today)", file=sys.stderr)
        # a climb to 10 km: a bigger grid, a larger radius re-sent, L10 tiles (128 px)
        r0 = conn.radius
        self.eye_pose(aid, 0.0, 0.0, 10000.0)
        seen = self.settle(far, aid, lambda r: r > 1.5 * r0)
        self.assertAlmostEqual(conn.eye, 10000.0, delta=0.01)
        self.assertGreater(self.server.horizon_grids[aid].half, grid.half)
        want = self.check_selection(far, aid, 0.0, 0.0)
        self.assertTrue([m for m in seen if m["type"] == "status" and m["radius"] == round(conn.radius)])
        l10 = [m for m in seen if m["type"] == "far_tile" and m["level"] == ff.HORIZON_MAX_LEVEL]
        self.assertTrue(l10)
        self.assertTrue(all(m["tex"] == 128 for m in l10))
        # (flying this high the finer levels' photos go by their size on the screen: never over their level's 256 px,
        # never under MAP_TEX_MIN_PX; 128 px off the screen, as straight down under a level camera)
        fine = [m["tex"] for m in seen if m["type"] == "far_tile" and m["level"] in (8, 9)]
        self.assertTrue(all(earthd.MAP_TEX_MIN_PX <= t <= 256 for t in fine), sorted(set(fine)))
        self.check_tile_msgs(seen, aid)
        self.check_swaps(seen, aid)
        print(f"  at 10 km: radius {conn.radius / 1000:.0f} km, {len(want)} tiles", file=sys.stderr)
        # a rebase 2 km east: the new anchor gets its own grid, the eye stays
        lat, lon, _ = self.server.anchors[aid].frame.enu_to_geodetic(2000.0, 0.0, 0.0)
        b = self.prepare_anchor(2, float(lat), float(lon), cx=0, cy=0)["anchorId"]
        c.send({"type": "commit_anchor", "anchorId": b})
        c.send({"type": "commit_terrain", "anchorId": b, "cx": 0, "cy": 0})
        self.eye_pose(b, 0.0, 0.0, 10000.0)
        self.settle(far, b, lambda r: r > 1.5 * r0)
        self.assertIn(b, self.server.horizon_grids)
        self.assertAlmostEqual(conn.eye, 10000.0, delta=0.5)
        self.check_selection(far, b, 0.0, 0.0)


class LayoutServerTest(unittest.TestCase):
    """Server construction per layout; the default is exactly v1.3.1's (docs/V1_4_SPEC.md §3.1:
    --cells stays 32 until the in-game gate P8 passes)."""

    def make(self, **kw):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        s = earthd.Server(tmp.name, os.path.join(tmp.name, "cache"), imagery=None, **kw)
        self.addCleanup(s.hm_pool.shutdown)
        self.addCleanup(s.tile_pool.shutdown)
        return s

    def test_default_is_v131(self):
        self.assertEqual(earthd.CELLS_DEFAULT, 32)
        s = self.make()
        self.assertEqual(s.layout, ff.V131)
        self.assertEqual((s.layout.format, s.min_level, s.near_radii, s.tile_cache), (3, -2, {-2: 150.0, -1: 400.0}, 6000))
        self.assertEqual([s.tex_size(lvl) for lvl in range(-2, 3)], [256] * 5)
        self.assertIs(s.kfun.__self__, s.layout)                        # the layout's K table
        t = self.make(near_visual="terrain")
        self.assertEqual((t.layout.cells, t.min_level, t.near_radii), (32, 0, {}))
        self.assertEqual([t.tex_size(lvl) for lvl in (0, 1, 2)], [256] * 3)
        a = s.new_anchor(LAT, LON)
        self.assertEqual([a.zooms[lvl] for lvl in range(1, 4)], [13, 12, 11])

    def test_cells_64(self):
        s = self.make(cells=64)
        self.assertEqual((s.layout.cells, s.layout.format, s.min_level, s.tile_cache), (64, 4, -1, 2500))
        self.assertEqual(s.near_radii, {-1: 150.0, 0: 400.0})
        self.assertEqual([s.tex_size(lvl) for lvl in range(-1, 4)], [256, 256, 256, 512, 512])
        self.assertEqual([s.kfun(lvl) for lvl in range(1, 6)], [0.75, 1.5, 1.5, 1.25, 1.25])
        a = s.new_anchor(LAT, LON)
        self.assertEqual([a.zooms[lvl] for lvl in range(1, 4)], [14, 13, 12])
        # a second server with the other layout in the same process changes nothing here
        b = self.make().new_anchor(LAT, LON)
        self.assertEqual([b.zooms[lvl] for lvl in range(1, 4)], [13, 12, 11])
        self.assertEqual([s.new_anchor(LAT, LON).zooms[lvl] for lvl in range(1, 4)], [14, 13, 12])
        self.assertEqual([self.make(cells=64, tex=(128, 256)).tex_size(lvl) for lvl in (-1, 0, 4)], [128, 256, 256])
        with self.assertRaises(ValueError):
            self.make(cells=64, near_visual="terrain")              # terrain mode is frozen at 32
        with self.assertRaises(ValueError):
            self.make(cells=48)

    def test_block_sizes(self):
        """The block (docs/V1_4_SPEC.md §3.5): 1024² at 1 m (1 km, on a 128 m grid; BLOCK_DEFAULT) in mesh and
        detail mode; 2048² (2 km, on a 256 m grid) with either cell count, terrain mode's only block."""
        self.assertEqual(earthd.BLOCK_DEFAULT, 1024)
        s = self.make()
        self.assertEqual((s.layout.block, s.layout.grid, s.follow), (1024, 128.0, earthd.FOLLOW_RULES[1024.0]))
        self.assertEqual((s.snap(63.9), s.snap(64.0), s.snap(-64.1)), (0.0, 128.0, -128.0))
        self.assertEqual(s.layout.block_at(128.0, 0.0).bbox, (-384.0, -512.0, 640.0, 512.0))
        for cells in (32, 64):
            s = self.make(cells=cells, block=2048)
            self.assertEqual((s.layout.block, s.layout.grid, s.follow), (2048, 256.0, earthd.FOLLOW_RULES[2048.0]))
            self.assertEqual((s.snap(127.9), s.snap(128.0)), (0.0, 256.0))             # 2048: the 256 m grid
            self.assertEqual(s.layout.block_at(256.0, 0.0).bbox, (-768.0, -1024.0, 1280.0, 1024.0))
        t = self.make(near_visual="terrain")                         # terrain mode: its frozen 2 km block
        self.assertEqual((t.layout.block, t.layout.grid), (earthd.TERRAIN_BLOCK, 256.0))
        with self.assertRaises(ValueError):
            self.make(block=1024, near_visual="terrain")             # terrain mode is frozen at 2048 (2 km at 1 m)
        with self.assertRaises(ValueError):
            self.make(block=512)


class SessionCleanupTest(unittest.TestCase):
    """A stale session (marker untouched for SESSION_STALE_S) goes at start; a younger one waits for a
    game to claim it (test_restart.SessionAdoptionTest)."""

    def test_old_sessions_and_engine_caches_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = os.path.join(tmp, "temp", "beamngEarth", "20200101-000000-abcd")
            cache = os.path.join(tmp, *earthd.CDAE_ROOT, "20200101-000000-abcd")
            foreign = os.path.join(tmp, *earthd.CDAE_ROOT, "someone-else")
            for d in (old, cache, foreign):
                os.makedirs(d)
            marker = os.path.join(old, earthd.SESSION_MARKER)
            open(marker, "w").close()
            stale = time.time() - earthd.SESSION_STALE_S - 60
            os.utime(marker, (stale, stale))
            open(os.path.join(cache, "far_1_0_0_0.cdae"), "w").close()
            server = earthd.Server(tmp, os.path.join(tmp, "cache"))
            try:
                self.assertFalse(os.path.exists(old))
                self.assertFalse(os.path.exists(cache))
                self.assertTrue(os.path.exists(foreign))
                # moved out of the game's folder (one rename, at the start), and gone from the trash too (the trash
                # thread deletes it)
                trash = os.path.join(tmp, "cache", earthd.TRASH_DIR)
                self.assertTrue(os.path.isdir(trash))
                self.assertIsNotNone(server.trash_thread)
                server.trash_thread.join(10)
                self.assertEqual(os.listdir(trash), [])
                self.assertEqual(server.cdae_dir, os.path.join(tmp, "temp", "temp", "beamngearth", server.sid.lower()))
            finally:
                server.tile_pool.shutdown()
                server.hm_pool.shutdown()


class TrashLeftoversTest(unittest.TestCase):
    """GitHub #599 (GBs of old sessions): a server ended mid-delete (the game closing ends it) left the rest of a session
    in the cache's trash for good. The next start deletes it, but not a running server's own delete."""

    def test_leftovers_deleted_at_start_a_live_servers_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            trash = os.path.join(tmp, "cache", earthd.TRASH_DIR)
            dead = os.path.join(trash, "20261028-204450-0eea_999999999_123")      # (no such pid)
            live = os.path.join(trash, f"20261030-101010-beef_{os.getppid()}_456")  # a process that runs
            odd = os.path.join(trash, "something-else")
            for d in (dead, live, odd):
                os.makedirs(os.path.join(d, "sub"))
                open(os.path.join(d, "sub", "far_1_0_0_0.cdae"), "w").close()
            server = earthd.Server(tmp, os.path.join(tmp, "cache"))
            try:
                self.assertIsNotNone(server.trash_thread)
                server.trash_thread.join(10)
                self.assertFalse(os.path.exists(dead), "left by a run that ended mid-delete")
                self.assertFalse(os.path.exists(odd))
                self.assertTrue(os.path.exists(live), "another server's delete under way")
            finally:
                server.tile_pool.shutdown()
                server.hm_pool.shutdown()

    def test_nothing_there(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = earthd.Server(tmp, os.path.join(tmp, "cache"))
            try:
                self.assertIsNone(server.trash_thread)
            finally:
                server.tile_pool.shutdown()
                server.hm_pool.shutdown()


class DeleteQueueTest(unittest.TestCase):
    """Rate-limited file deletes (P9: a burst of loaded files stalls the game): one file at a time,
    5 files/s in terrain mode whatever the backlog (the v1.2 rate); in mesh mode a long queue drains
    faster (the mode writes ~5x as many files per km), up to DELETE_MAX_RATE; an evicted tile that
    is built again before its queued delete keeps its new file."""

    def make(self, mode):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        server = earthd.Server(tmp.name, os.path.join(tmp.name, "cache"), near_visual=mode, imagery=None)
        self.addCleanup(server.tile_pool.shutdown)
        self.addCleanup(server.hm_pool.shutdown)
        return server

    def test_gap(self):
        terrain, mesh = self.make("terrain"), self.make("mesh")
        for n in (0, 10, 300, 1200, 5000, 100000):
            for srv in (terrain, mesh):
                srv.delete_queue = earthd.deque([("x", None)] * n)
            self.assertEqual(terrain.delete_gap(), earthd.DELETE_INTERVAL, n)
            want = max(1 / earthd.DELETE_MAX_RATE, min(earthd.DELETE_INTERVAL, earthd.DELETE_DRAIN_S / max(n, 1)))
            self.assertAlmostEqual(mesh.delete_gap(), want, msg=n)
        self.assertAlmostEqual(mesh.delete_gap(), 1 / earthd.DELETE_MAX_RATE)        # capped

    def test_rate_and_rebuilt_tile(self):
        mesh = self.make("mesh")
        paths = []
        for k in range(3000):                               # backlog / DRAIN_S > the cap
            paths.append(os.path.join(mesh.out_dir, f"f{k}"))
            open(paths[-1], "w").close()
        kept = os.path.join(mesh.out_dir, "far_1_0_0_0.cdae")
        open(kept, "w").close()
        times = []
        remove = mesh._remove

        def timed(p):
            times.append(time.monotonic())
            remove(p)
        mesh._remove = timed

        async def run():
            mesh.queue_delete([kept], (1, "0_0_0"))         # evicted, then built again (below)
            mesh.queue_delete(paths)
            mesh.tiles[(1, "0_0_0")] = object()
            # (until WANT deletes ran, not for a fixed window: how many run per wall second depends on the machine)
            end = time.monotonic() + 30.0
            while len(times) < want and time.monotonic() < end:
                await asyncio.sleep(0.05)
        cap = earthd.DELETE_MAX_RATE
        want = 60
        asyncio.run(run())
        self.assertTrue(os.path.exists(kept))
        # What this real-time test proves, and what it does not. A loaded machine (the gate runs the heavy tests beside
        # this one) wakes the loop late; when the next due time has already passed the limiter restarts from now instead
        # of catching up, so a fixed 2 s window held 36, 54, then 5 and 1 deletes (gates 3 and 4 2026-12-05, gate B
        # 2026-12-14). So no per-wall-second floor is asserted. Proved: at least WANT deletes ran within 30 s (a
        # limiter slower than ~2 deletes/s, or stalled, fails, a stalled one after ~30 s; a limiter slower than the cap
        # but faster than that PASSES here: the schedule itself is pinned by test_limiter_schedule below, with a fake
        # clock); over the real elapsed time the rate never exceeds 1.15x the cap (46/s; the cap is 40/s: this is also
        # a mean gap of at least ~0.87 of the cap's gap); no half second holds more than 1.5x the cap's share (32
        # deletes); the rebuilt tile keeps its file. Not proved: even spacing (some zero gaps are allowed, only the 5th
        # percentile is checked), that the rate reaches the cap, nor that the real dispatch path adds no per-delete
        # latency (beyond ~0.5 s each: the fake-clock test does not see it).
        self.assertGreaterEqual(len(times), want, "the limiter keeps delivering (30 s deadline, not a rate floor)")
        dt = np.diff(times)
        elapsed = times[-1] - times[0]
        self.assertLessEqual((len(times) - 1) / elapsed, 1.15 * cap, "never faster than the cap, over the real time")
        self.assertGreater(float(np.percentile(dt, 5)), 0.0)
        # (a burst: any 0.5 s window holding far more than the cap allows)
        w = 0.5
        most = max(int(((np.array(times) >= t) & (np.array(times) < t + w)).sum()) for t in times)
        self.assertLessEqual(most, 1.5 * cap * w + 2, "no burst in any half second")

    def test_limiter_schedule(self):
        """The limiter's schedule on a fake clock (no machine speed involved): after every delete the next one is
        requested one gap after the previous one was DUE, not after it ran; a stall longer than a gap restarts the
        schedule from now (one gap ahead, never an immediate catch-up burst); lateness below a gap keeps the original
        schedule (the average rate holds)."""
        import heapq
        from unittest import mock

        class Fut:
            def add_done_callback(self, cb):
                cb(self)

        class Loop:
            def __init__(self):
                self.now, self.q, self.n = 0.0, [], 0

            def time(self):
                return self.now

            def call_later(self, delay, fn, *a):
                self.n += 1
                heapq.heappush(self.q, (self.now + delay, self.n, delay, fn))

            def is_closed(self):
                return False

        def drive(late, steps=40):
            """Run `steps` deletes; late(i) = seconds the i-th step runs after its requested time. Returns the
            (requested delay, time the step ran) of each."""
            mesh = self.make("mesh")
            mesh._remove = lambda p: None
            loop = Loop()
            ran, delays = [], []
            with mock.patch.object(earthd.asyncio, "get_running_loop", return_value=loop), \
                    mock.patch.object(earthd.farowner, "dispatch", lambda lp, pool, fn: (fn(), Fut())[1]):
                mesh.queue_delete([f"f{k}" for k in range(3000)])      # gap = the cap's, 1/40 s
                for i in range(steps):
                    when, _, delay, fn = heapq.heappop(loop.q)
                    delays.append(delay)
                    loop.now = when + late(i)
                    ran.append(loop.now)
                    fn()
            return mesh.delete_gap(), delays, ran

        gap, delays, ran = drive(lambda i: 0.0)
        self.assertAlmostEqual(gap, 1 / earthd.DELETE_MAX_RATE)
        for d in delays:
            self.assertAlmostEqual(d, gap, msg="on time: one gap to the next")
        # lateness below a gap (alternately 0 and 0.8 gap): every step still lands on its original slot
        gap, delays, ran = drive(lambda i: 0.8 * gap if i % 2 else 0.0)
        for i, t in enumerate(ran):
            self.assertAlmostEqual(t - (0.8 * gap if i % 2 else 0.0), (i + 1) * gap, msg="the schedule is kept")
        # a stall of 40 gaps at step 10: the next one is one gap after the stall (no catch-up), later ones a gap apart
        gap, delays, ran = drive(lambda i: 40 * gap if i == 10 else 0.0)
        self.assertAlmostEqual(delays[11], gap, msg="after the stall: one gap ahead, not 0")
        self.assertGreater(min(delays), 0.0)
        for a, b in zip(ran[11:], ran[12:]):
            self.assertAlmostEqual(b - a, gap, msg="no burst after the stall")

    def test_a_slow_delete_does_not_hold_the_event_loop(self):
        """os.remove under a busy disk held the event loop 2.8 and 5.0 s after a teleport (2026-11-09): the file work
        runs on the delete thread, the loop keeps answering; a tile built again while its delete waited keeps its file."""
        mesh = self.make("mesh")
        slow = os.path.join(mesh.out_dir, "slow")
        kept = os.path.join(mesh.out_dir, "far_1_0_0_1.cdae")
        for p in (slow, kept):
            open(p, "w").close()
        remove = mesh._remove

        def stuck(p):
            if p == slow:
                time.sleep(1.0)
            remove(p)
        mesh._remove = stuck
        gaps = []

        async def run():
            mesh.queue_delete([slow])
            mesh.queue_delete([kept], (1, "0_0_1"))
            t = time.monotonic()
            for _ in range(30):                 # the loop ticks every 50 ms while the slow delete runs
                await asyncio.sleep(0.05)
                now = time.monotonic()
                gaps.append(now - t)
                t = now
                if 0.2 < sum(gaps) < 0.3:
                    mesh.tiles[(1, "0_0_1")] = object()     # built again while the slow one held the thread
            for _ in range(400):                # (then wait for the delete itself, up to 20 s: a loaded machine runs the 1 s one late)
                if not os.path.exists(slow):
                    break
                await asyncio.sleep(0.05)
        asyncio.run(run())
        self.assertLess(max(gaps), 0.5, "the event loop kept running during a 1 s delete")
        self.assertFalse(os.path.exists(slow))
        self.assertTrue(os.path.exists(kept), "rebuilt meanwhile: its file stays")


class _GeoConn:
    def __init__(self, roads):
        self.roads = roads


class GeoFilesTest(unittest.TestCase):
    """GitHub #599: a geotile every game dropped loses its session files after GEO_FILES_GRACE_S (a road geotile's
    content, skins and exact variants; a far geotile's json, shape and pieces), unless one has it again; an anchor's
    pruned files include its geotile skins (rs_ / rx_) and its rail and tunnel shapes."""

    def make(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        server = earthd.Server(tmp.name, os.path.join(tmp.name, "cache"), near_visual="mesh", imagery=None)
        self.addCleanup(server.tile_pool.shutdown)
        self.addCleanup(server.hm_pool.shutdown)
        os.makedirs(server.out_dir, exist_ok=True)
        return server

    def touch(self, server, *names):
        for n in names:
            open(os.path.join(server.out_dir, n), "w").close()

    def test_files_of_a_geotile(self):
        s = self.make()
        mine = ["rg_g17_5_7.json", "rg_g17_5_7.skin.pkl", "rg_g17_5_7_bld.cdae", "rs_1_g17_5_7.json",
                "rs_12_g17_5_7_road.cdae", "rx_3_g17_5_7_deck.cdae"]
        others = ["rg_g17_5_77.json", "rg_g17_55_7_bld.cdae", "rs_1_g17_5_70_road.cdae", "bf_g17_5_7.json"]
        self.touch(s, *mine, *others)
        self.assertEqual([os.path.basename(p) for p in s.geo_files("roads", "g17_5_7")], sorted(mine))
        self.touch(s, "bb_g15_2_3.json", "bb_g15_2_3_g17_8_12.cdae", "bb_g15_2_33.json")
        self.assertEqual([os.path.basename(p) for p in s.geo_files("brfar", "g15_2_3")],
                         ["bb_g15_2_3.json", "bb_g15_2_3_g17_8_12.cdae"])
        self.assertEqual(s.geo_files("veg", "g15_2_3"), [])

    def setUp(self):
        p = mock.patch.object(earthd, "GEO_LIST_BATCH_S", 0.01)      # (the tests' short graces)
        p.start()
        self.addCleanup(p.stop)

    def test_tiles_expiring_together_share_one_listing(self):
        """GitHub #758: 32 road tiles expiring at once scanned the session folder 96 times; now once per batch."""
        s = self.make()
        names = [f"rg_g17_{x}_7.json" for x in range(5, 9)]
        self.touch(s, *names)
        calls = []
        real = os.listdir

        def counted(d):
            calls.append(d)
            return real(d)

        async def run():
            with mock.patch.object(earthd.os, "listdir", counted):
                for x in range(5, 9):
                    s.geo_dropped("roads", (x, 7), f"g17_{x}_7", grace=0.02)
                for _ in range(400):            # (wait for the batch's deletes, up to 20 s, not a fixed 1 s: a loaded machine runs it late)
                    if not any(os.path.exists(os.path.join(s.out_dir, n)) for n in names):
                        break
                    await asyncio.sleep(0.05)
                await asyncio.sleep(0.2)        # (a second listing would come with a later batch: leave room for it)
        asyncio.run(run())
        self.assertEqual(len([c for c in calls if c == s.out_dir]), 1, calls)
        for n in names:
            self.assertFalse(os.path.exists(os.path.join(s.out_dir, n)), n)

    def test_dropped_then_deleted_unless_held(self):
        s = self.make()
        gone = ["rg_g17_5_7.json", "rg_g17_5_7_road.cdae"]
        held = ["rg_g17_6_7.json"]
        self.touch(s, *gone, *held)
        s.connections.add(_GeoConn(types.SimpleNamespace(geo=True, sent={(6, 7)}, building=set())))

        async def run():
            s.geo_dropped("roads", (5, 7), "g17_5_7", grace=0.05)
            s.geo_dropped("roads", (6, 7), "g17_6_7", grace=0.05)      # (another game still has it)
            for _ in range(400):                # (wait for the deletes themselves, up to 20 s: a loaded machine runs them late)
                if not any(os.path.exists(os.path.join(s.out_dir, n)) for n in gone):
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.2)            # (room for a wrong delete of the held file)
        asyncio.run(run())
        for n in gone:
            self.assertFalse(os.path.exists(os.path.join(s.out_dir, n)), n)
        self.assertTrue(os.path.exists(os.path.join(s.out_dir, held[0])))

    def test_sent_again_before_its_turn_keeps_its_files(self):
        s = self.make()
        self.touch(s, "rg_g17_5_7.json")
        tracker = types.SimpleNamespace(geo=True, sent=set(), building=set())
        s.connections.add(_GeoConn(tracker))
        s.delete_queue.extend([("x", None)] * 5)        # (a queue ahead of it)

        async def run():
            s.geo_dropped("roads", (5, 7), "g17_5_7", grace=0.01)
            await asyncio.sleep(0.05)
            tracker.building.add((5, 7))                    # requested again meanwhile
            await asyncio.sleep(1.5)
        asyncio.run(run())
        self.assertTrue(os.path.exists(os.path.join(s.out_dir, "rg_g17_5_7.json")))

    def test_prune_takes_the_anchors_skins_and_rails(self):
        for stem in ("rs", "rx", "rail", "railcol", "tunnel"):
            self.assertIn(stem, earthd.ANCHOR_TILE_FILES)


class WarmPlaceTest(unittest.TestCase):
    def test_roads_first_nearest_first(self):
        # an anchor request fetches the map data of the road tiles around it at once, roads before buildings and water
        got = []

        class MD:
            def warm(self, needs, kind="demand"):
                got.extend(needs)
                return len(needs)
        s = SimpleNamespace(mapdata=MD(), sea=object(), buildings=True, road_widths=None)
        anchor = SimpleNamespace(frame=geodesy.EnuFrame(LAT, LON))
        n = earthd.Server.warm_place(s, anchor, 0.0, 0.0)
        self.assertEqual(n, len(got))
        self.assertEqual(len(got), len(set(got)))
        layers = [ly for _, ly in got]
        order = {"roads": 0, "infrastructure": 1, "town_areas": 1}
        self.assertEqual(layers, sorted(layers, key=order.__getitem__), "roads first")
        own = mapcells.cell_of(LAT, LON)
        self.assertEqual(got[0], (own, "roads"), "the anchor's own cell first")
        self.assertNotIn((own, "water"), got, "the tiles' own buildings and water: when each starts")
        self.assertIn((own, "infrastructure"), got)
        # the town signs' communes of the cells under the car (the first road tile waited for them), those alone
        towns = [k for k, ly in got if ly == "town_areas"]
        self.assertIn(own, towns)
        self.assertLessEqual(len(towns), 9)
        self.assertEqual(earthd.Server.warm_place(SimpleNamespace(mapdata=None), anchor, 0.0, 0.0), 0)

    def test_coast_reuses_default_footprint_only(self):
        """The sea floors asked for are always the default footprint's; its cells are looked up again only for another
        radius."""
        import roadz
        frame = geodesy.EnuFrame(0.0, 0.0)
        sea = mock.Mock()
        server = SimpleNamespace(mapdata=mock.Mock(), sea=sea)
        for radius in (None, earthd.roadsmod.SEND_M, 1.0):
            with self.subTest(radius=radius), mock.patch.object(roadz, "PROVIDER", None), \
                    mock.patch.object(earthd.roadsmod, "cells_of_tile", wraps=earthd.roadsmod.cells_of_tile) as query:
                earthd.Server.warm_place(server, SimpleNamespace(frame=frame), 0.0, 0.0, radius)
                full = list(earthd.roadsmod.tiles_near(0.0, 0.0, earthd.roadsmod.SEND_M))
                extra = list(earthd.roadsmod.tiles_near(0.0, 0.0, 1.0)) if radius == 1.0 else []
                self.assertEqual(query.call_count, len(full) + len(extra))
        self.assertTrue(sea.prefetch_full.call_args.args[0])
        self.assertEqual(sea.prefetch_full.call_args_list, [sea.prefetch_full.call_args] * 3)

    def test_pick_reuses_cells_and_skips_later_building_layers(self):
        """The road and bridge layers of tile_needs, without asking it for the buildings' and water's."""
        import gradesep
        from roads import cells_of_tile, tile_needs, tiles_near
        for separate in (True, False):
            with self.subTest(separate=separate), mock.patch.object(gradesep, "ON", separate):
                frame = geodesy.EnuFrame(LAT, LON)
                need = {pair for tx, ty in tiles_near(0.0, 0.0, 300.0)
                        for pair in tile_needs(frame, tx, ty, True, True, 1) if pair[1] in ("roads", "infrastructure")}
                need.update((k, "town_areas") for tx, ty in tiles_near(0.0, 0.0, 1.0)
                            for k in cells_of_tile(frame, tx, ty))
                seen = []

                def warm(order, kind):
                    self.assertEqual(kind, "prefetch")
                    seen.extend(order)
                    return len(order)
                server = SimpleNamespace(mapdata=SimpleNamespace(warm=warm))
                with mock.patch.object(earthd.roadsmod, "tile_needs", side_effect=AssertionError("unneeded layers")):
                    n = earthd.Server.warm_place(server, SimpleNamespace(frame=frame), 0.0, 0.0, 300.0, "prefetch")
                self.assertEqual(n, len(need))
                self.assertEqual(set(seen), need)

    def test_a_preloads_files_in_batches_the_cells_under_the_tiles_first(self):
        """prefetch_place: the cells and layers warm_place starts from, as raw files (mapdata.tiles_prefetch)."""
        got = []

        class MD:
            def tiles_prefetch(self, needs, kind="demand"):
                got.append((set(needs), kind))
                return len(needs)
        s = SimpleNamespace(mapdata=MD(), sea=object(), buildings=True, road_widths=None)
        anchor = SimpleNamespace(frame=geodesy.EnuFrame(LAT, LON))
        n = earthd.Server.prefetch_place(s, anchor, 0.0, 0.0)
        self.assertEqual(len(got), 1)
        first = got[0][0]
        n += earthd.Server.prefetch_place(s, anchor, 0.0, 0.0, None, True)
        rest = set().union(*(needs for needs, _kind in got[1:]))
        self.assertEqual((n, {kind for _needs, kind in got}), (len(first) + len(rest), {"prefetch"}))
        self.assertEqual(first | rest, earthd.Server.place_needs(s, anchor, 0.0, 0.0))
        batches = [{k for k, _ly in needs} for needs, _kind in got]
        self.assertEqual(sum(map(len, batches)), len(set().union(*batches)), "a cell's layers in one batch")
        self.assertLessEqual(max(map(len, batches)), earthd.Server.PREFETCH_CELLS)
        cells = {k for k, _ly in first}
        self.assertIn(mapcells.cell_of(LAT, LON), cells)
        self.assertTrue(rest, "the rings round them after")
        got.clear()
        earthd.Server.prefetch_place(s, anchor, 0.0, 0.0, 256.0)
        self.assertEqual(len(got), 1, "a hover: the cells under its tiles alone")
        self.assertTrue({k for k, _ly in got[0][0]} <= cells)
        self.assertEqual(earthd.Server.prefetch_place(SimpleNamespace(mapdata=None), anchor, 0.0, 0.0), 0)

        got.clear()
        self.assertEqual(earthd.Server.prefetch_place(s, anchor, 0.0, 0.0, None, True, lambda: len(got) < 1),
                         len(got[0][0]), "no longer wanted: no batch after the one under way")
        self.assertEqual(len(got), 1)

        def refused(needs, kind):
            raise OSError("busy")
        s.mapdata.tiles_prefetch = refused
        self.assertEqual(earthd.Server.prefetch_place(s, anchor, 0.0, 0.0), 0, "a refused fetch ends no preload")


class FlagsTest(unittest.TestCase):
    def test_texture_and_radii_flags(self):
        import argparse
        self.assertEqual(earthd.parse_tex_px("512"), 512)
        self.assertEqual(earthd.parse_tex_px("16"), 16)
        for bad in ("300", "8", "4096", "0"):
            with self.assertRaises(argparse.ArgumentTypeError):
                earthd.parse_tex_px(bad)
        self.assertEqual(earthd.parse_radii("150,400"), (150.0, 400.0))
        with self.assertRaises(argparse.ArgumentTypeError):
            earthd.parse_radii("400,150")
        self.assertEqual(earthd.parse_tex_list("256,256,256,512"), (256, 256, 256, 512))
        self.assertEqual(earthd.parse_tex_list("128"), (128,))
        with self.assertRaises(argparse.ArgumentTypeError):
            earthd.parse_tex_list("256,300")
        # --cells 64 is mesh mode only (the argument check runs before anything starts)
        import subprocess
        r = subprocess.run([sys.executable, str(Path(earthd.__file__)), "--cells", "64", "--near-visual", "terrain"],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 2)
        self.assertIn("--cells 64 needs --near-visual mesh", r.stderr)
        r = subprocess.run([sys.executable, str(Path(earthd.__file__)), "--block", "1024", "--near-visual", "terrain"],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 2)
        self.assertIn("--block 1024 needs --near-visual mesh", r.stderr)
        r = subprocess.run([sys.executable, str(Path(earthd.__file__)), "--block", "512"],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 2)


class AnchorQTest(unittest.TestCase):
    def test_survey_relief_matches_overlapping_windows(self):
        import earthfast

        self.assertEqual(earthfast.SURVEY_RELIEF_ABI, 1)
        a = np.random.default_rng(1149).normal(size=(23, 19))
        for grid in (a, a.T, a[::-1, ::2]):
            for k in (1, 2, 9, min(grid.shape)):
                windows = np.lib.stride_tricks.sliding_window_view(grid, (k, k))
                relief = np.ptp(windows, axis=(2, 3))
                for p in (0., 17., 50., 95., 100.):
                    self.assertEqual(earthfast.survey_relief(grid, k, p), np.percentile(relief, p))
        with self.assertRaises(ValueError):
            earthfast.survey_relief(a, 20, 95.)
        a[-1, -1] = np.nan
        self.assertTrue(math.isnan(earthfast.survey_relief(a, 9, 95.)))
        a[-1, -1] = np.inf
        self.assertTrue(math.isnan(earthfast.survey_relief(a, 9, 100.)))

    def test_survey_q(self):
        import geodesy

        class Dem:
            def __init__(self, relief):
                self.relief = relief

            def sample(self, lat, lon, zoom, progress=None):
                self.zoom = zoom
                return 1000 + self.relief * (np.asarray(lat) - LAT) / 0.27     # +-15 km = +-0.135 deg
        f = geodesy.EnuFrame(LAT, LON)
        d = Dem(10)
        self.assertEqual(earthd.survey_q(f, d), 1 / 1024)
        self.assertEqual(d.zoom, earthd.SURVEY_ZOOM)
        # the relief inside block-sized windows decides, not the whole survey's: a steady slope of
        # 3000 m over 30 km is 100 m per window (9 samples, 1 km, for a block of 1024 m)
        self.assertEqual(earthd.survey_q(f, Dem(3000), 1024.0), 1 / 512)      # (+ zBase's 16 m: 128 m)
        self.assertEqual(earthd.survey_q(f, Dem(9000), 1024.0), 1 / 128)     # 300 m per window
        self.assertEqual(earthd.survey_q(f, Dem(9000), 2048.0), 1 / 64)      # bigger blocks, bigger windows (600 m)
        self.assertEqual(earthd.survey_q(f, Dem(18000), 2048.0), 1 / 32)     # 1200 m

        class Peak(Dem):            # flat, with one 1200 m spike: its few windows do not decide (its blocks are coarser)
            def sample(self, lat, lon, zoom, progress=None):
                la, lo = np.asarray(lat), np.asarray(lon)
                return 1000 + 1200 * np.exp(-(((la - LAT) * 111320) ** 2 + ((lo - LON) * 86000) ** 2) / 600.0 ** 2)
        self.assertEqual(earthd.survey_q(f, Peak(0), 1024.0), 1 / 1024)     # (the plain round it, not its top: 1/32)
        self.assertEqual(heightmap.block_params(1000.0, 2200.0, 1 / 256)[0], 1 / 32)
        for relief in (10.0, 180.0, 440.0, 950.0, 1900.0, 5000.0):    # block_q: block_params' rule, its worst zBase
            self.assertEqual(heightmap.block_q(relief), heightmap.block_params(
                1015.99, 1015.99 + relief, heightmap.Q_LADDER[0])[0])

        class Range(Dem):           # a mountain range over half the survey: it decides
            def sample(self, lat, lon, zoom, progress=None):
                lo = np.asarray(lon)
                return 1000 + 1200 * (np.sin((lo - LON) * 86000 / 700.0) > 0) * (lo > LON)
        self.assertEqual(earthd.survey_q(f, Range(0), 1024.0), 1 / 32)


class PredictTest(unittest.TestCase):
    def test_predict_centre(self):
        p = earthd.predict_centre
        self.assertEqual(p(0, 0, 0, 0, 6), (0.0, 0.0))
        self.assertEqual(p(900, 0, 30, 0, 6), (1024.0, 0.0))
        # Clamped so the player stays within REACH = 420 m of the centre (§1.2).
        self.assertEqual(p(0, 0, 200, -200, 6), (256.0, -256.0))
        self.assertEqual(earthd.FOLLOW_REACH, 420.0)
        for px in (-1000.0, -3.0, 130.0, 777.0):
            for v in (-90.0, 0.0, 90.0):
                cx, cy = p(px, -px, v, v, 6)
                self.assertEqual(cx % 256, 0)
                self.assertLessEqual(abs(cx - px), 420)
                self.assertLessEqual(abs(cy + px), 420)

    def test_predict_request_matches_mod(self):
        """The prefetch predicts exactly what the mod's follow rule (follow.lua) asks for when
        driving straight: the target at the first frame past the 300 m box."""
        def mod_request(px, py, vx, vy, cx, cy, dt=0.05):
            while max(abs(px - cx), abs(py - cy)) <= 300:
                px, py = px + vx * dt, py + vy * dt
            return earthd.predict_centre(px, py, vx, vy, 4.0)
        for cx, cy in ((0.0, 0.0), (512.0, -256.0)):
            for vx, vy in ((30, 0), (21.2, 21.2), (-12, 40), (60, -5), (8, 0)):
                for t in (5.0, 7.0, 8.5, 9.6, 12.0):
                    px, py = cx + vx * t, cy + vy * t
                    if max(abs(px - cx), abs(py - cy)) < 200:
                        continue                    # the server prefetches from 200 m on
                    self.assertEqual(earthd.predict_request(px, py, vx, vy, cx, cy),
                                     mod_request(px, py, vx, vy, cx, cy), (cx, cy, vx, vy, t))

    def test_predict_request_matches_mod_1km(self):
        """M4: the same against the mod's 1 km rule (modsim's port of follow.decide, checked against
        follow.lua by test_modsim), normal and fast mode, from 100 m out (the 1 km prefetch start;
        fast mode: the test point 0.75 s ahead)."""
        rule = earthd.FOLLOW_RULES[1024.0]

        def mod_request(px, py, vx, vy, cx, cy, dt=0.05):
            while True:
                a = modsim.follow_decide(px, py, vx, vy, cx, cy, None, size=1024)
                if a:
                    return a[1:]
                px, py = px + vx * dt, py + vy * dt
        n = 0
        for cx, cy in ((0.0, 0.0), (384.0, -128.0)):
            for vx, vy in ((30, 0), (21.2, 21.2), (-12, 40), (60, -5), (134, 0), (95, 95), (200, 0), (-180, 110)):
                ahead = rule.mode(vx, vy)[2]
                for t in (0.0, 0.3, 0.6, 1.0, 1.5, 2.5, 4.0):
                    px, py = cx + vx * t, cy + vy * t
                    if max(abs(px + vx * ahead - cx), abs(py + vy * ahead - cy)) < rule.prefetch_start:
                        continue
                    n += 1
                    self.assertEqual(earthd.predict_request(px, py, vx, vy, cx, cy, rule),
                                     mod_request(px, py, vx, vy, cx, cy), (cx, cy, vx, vy, t))
        self.assertGreater(n, 40)



class MachineProfileTest(unittest.TestCase):
    """earthd.machine_profile: a small machine gets the small process counts and the analyses off (from 1.7.3 to
    1.8.1 that only happened with the BNGE_FAST_BASE_V A/B switch set)."""

    def _args(self):
        import argparse
        return argparse.Namespace(road_processes=earthd.ROAD_PROCESSES, workers=earthd.WORKERS, deshadow="full",
                                  colormatch="s2")

    def test_small(self):
        import budget
        old = earthd.FAST_BASE_V
        try:
            a = self._args()
            with mock.patch.dict(os.environ, {}, clear=False), mock.patch.object(budget, "tier", return_value="small"):
                os.environ.pop("BNGE_FAST_BASE_V", None)     # (the small tier: a 6 GB test runner is a lean one)
                earthd.machine_profile(a, True)
            self.assertEqual(a.road_processes, budget.SMALL_ROAD_PROCESSES)
            # (the compact layout's one far-tile process: earthd.SMALL_COMPACT; else the small profile's)
            self.assertEqual(a.workers, budget.LEAN_FAR_WORKERS if earthd.SMALL_COMPACT else budget.SMALL_FAR_WORKERS)
            a = self._args()
            with mock.patch.object(budget, "tier", return_value="small"), \
                    mock.patch.object(earthd, "SMALL_COMPACT", False):
                earthd.machine_profile(a, True)
            self.assertEqual(a.workers, budget.SMALL_FAR_WORKERS, "BNGE_SMALL_COMPACT=off: the small profile's")
            if budget.SMALL_ANALYSES_OFF:
                self.assertEqual((a.deshadow, a.colormatch), ("off", "off"))
            self.assertEqual(earthd.FAST_BASE_V, earthd.SMALL_FAST_BASE_V)
        finally:
            earthd.FAST_BASE_V = old

    def test_lean(self):
        """An 8 GB machine (budget.tier 'lean'): one road-tile and one far-tile process, the tier kept for main_async's
        pools; a player's own --workers / --road-processes stand."""
        import budget
        old = earthd.FAST_BASE_V
        try:
            for tier in ("lean", "emergency"):
                a = self._args()
                with mock.patch.object(budget, "tier", return_value=tier):
                    earthd.machine_profile(a, True)
                self.assertEqual((a.road_processes, a.workers, a.far_max, a.tier),
                                 (budget.LEAN_ROAD_PROCESSES, budget.LEAN_FAR_WORKERS, budget.LEAN_FAR_WORKERS, tier))
            a = self._args()
            a.workers, a.road_processes = 4, 3
            with mock.patch.object(budget, "tier", return_value="lean"):
                earthd.machine_profile(a, True)
            self.assertEqual((a.road_processes, a.workers), (3, 4), "the player's choice")
            a = self._args()
            with mock.patch.object(budget, "tier", return_value="small"):
                earthd.machine_profile(a, True)
            self.assertEqual((a.road_processes, a.workers),
                             (budget.SMALL_ROAD_PROCESSES,
                              budget.LEAN_FAR_WORKERS if earthd.SMALL_COMPACT else budget.SMALL_FAR_WORKERS))
        finally:
            earthd.FAST_BASE_V = old

    def test_emergency_trims_the_extras(self):
        import budget
        old = earthd.FAST_BASE_V
        try:
            for tier, trim, want in (("emergency", "on", "off"), ("lean", "on", "on"), ("emergency", "off", "on")):
                a = self._args()
                a.trees = a.gas_stations = a.airports = a.roads = a.buildings = "on"
                with mock.patch.object(budget, "tier", return_value=tier), \
                        mock.patch.object(earthd, "EMERGENCY_TRIM", trim == "on"):
                    earthd.machine_profile(a, True)
                self.assertEqual((a.trees, a.gas_stations, a.airports), (want,) * 3, (tier, trim))
                self.assertEqual((a.roads, a.buildings), ("on", "on"), "the essentials stay")
        finally:
            earthd.FAST_BASE_V = old

    def test_lean_processes(self):
        with mock.patch.dict(os.environ, {"BNGE_LEAN_PROCS": ""}):
            self.assertEqual(earthd.lean_processes("lean"), earthd.LEAN_PROCS["lean"])
            self.assertEqual(earthd.lean_processes("emergency"), earthd.LEAN_PROCS["emergency"])
            self.assertEqual(earthd.lean_processes("small"), 4)
        for v in ("1", "2", "4"):
            with mock.patch.dict(os.environ, {"BNGE_LEAN_PROCS": v}):
                self.assertEqual(earthd.lean_processes("lean"), int(v))
        with mock.patch.dict(os.environ, {"BNGE_LEAN_PROCS": "7"}):
            self.assertEqual(earthd.lean_processes("lean"), earthd.LEAN_PROCS["lean"], "not a level: the default")

    def test_block_shared(self):
        s = earthd.Server.__new__(earthd.Server)
        p, q = object(), object()
        s.block_pools = [(p, q), (p, q)]
        self.assertTrue(s.block_shared())
        s.block_pools = [(p, q), (object(), object())]
        self.assertFalse(s.block_shared())
        s.block_pools = []
        self.assertFalse(s.block_shared())

    def test_photo_process_not_on_a_small_machine(self):
        with mock.patch.dict(os.environ, {"BNGE_PHOTO_PROCESS": ""}):
            self.assertTrue(earthd.photo_process(16, False))
            self.assertFalse(earthd.photo_process(16, True), "a 16-thread 16 GB PC: memory first")
            self.assertFalse(earthd.photo_process(8, False))
        with mock.patch.dict(os.environ, {"BNGE_PHOTO_PROCESS": "on"}):
            self.assertTrue(earthd.photo_process(4, True))

    def test_far_processes_by_the_chosen_cores(self):
        """tq248: the far-tile processes were sized from os.cpu_count() whatever server cores the player chose: at
        most FAR_PER_CORE per chosen core; Auto as before."""
        import budget
        for cores, want in (("", 10), ("auto", 10), ("4", 8), ("2", 4), ("1", earthd.WORKERS), ("8", 10)):
            a = self._args()
            env = {"BNGE_SERVER_CORES": cores} if cores != "auto" else {}
            with mock.patch.dict(os.environ, env), mock.patch.object(budget, "road_processes", return_value=4), \
                    mock.patch.object(budget, "total_gb", return_value=34.4), \
                    mock.patch.object(budget, "desktop_sizes", return_value=(0, 0, 0, 0, 16, 18)), \
                    mock.patch.object(earthd.os, "cpu_count", return_value=16):
                if cores == "auto":
                    os.environ.pop("BNGE_SERVER_CORES", None)
                earthd.machine_profile(a, False)
            self.assertEqual(a.far_max, want, cores)

    def test_desktop(self):
        import budget
        a = self._args()
        with mock.patch.object(budget, "road_processes", return_value=4):
            earthd.machine_profile(a, False)
        self.assertEqual(a.road_processes, 4)
        self.assertEqual(a.workers, earthd.WORKERS)
        self.assertEqual((a.deshadow, a.colormatch), ("full", "s2"))


if __name__ == "__main__":
    unittest.main()


class PerfLogTest(ServerHarness):
    """The mod's performance log (perflog.lua): its lines go into the server's log, cut to size."""

    def test_lines_logged(self):
        self.hello()
        with self.assertLogs("earthd", level="INFO") as cm:
            self.c.send({"type": "perf_log", "lines": ["perf hitch 412 ms at 39.28345,-76.59341, 52 mph",
                                                       "x" * 5000, 7, "two\nlines"] + ["more"] * 100})
            self.c.send({"type": "pose", "anchorId": 1, "x": 0, "y": 0, "z": 0})     # (after the perf_log)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and sum("game: " in r for r in cm.output) < 39:
                time.sleep(0.05)
        got = [r.split("game: ", 1)[1] for r in cm.output if "game: " in r]
        self.assertEqual(got[0], "perf hitch 412 ms at 39.28345,-76.59341, 52 mph")
        self.assertEqual(len(got[1]), 2000, "a line cut to PERF_LOG_CHARS")
        self.assertEqual(got[2], "two lines", "one log line each, not a number")
        self.assertEqual(len(got), 39, "the first PERF_LOG_LINES entries of a message, the number among them left out")


class LoadProgressTest(ServerHarness):
    """The loading line's counts (Connection.send_progress): [done, wanted] of the road, tree and far tiles after a pose."""

    def test_progress_after_a_pose(self):
        self.hello()
        aid = self.prepare_anchor(1, LAT, LON)["anchorId"]
        self.c.send({"type": "commit_anchor", "anchorId": aid})
        self.pose(aid, 0.0, 0.0)
        m, _ = self.c.until(lambda m: m["type"] == "load_progress", timeout=30)
        self.assertEqual(m["anchorId"], aid)
        for k in ("ground", "roads", "trees", "far"):
            self.assertEqual(len(m[k]), 2)
            self.assertTrue(0 <= m[k][0] <= m[k][1], k)
        self.assertGreater(m["far"][1], 0, "far tiles wanted round the player")
