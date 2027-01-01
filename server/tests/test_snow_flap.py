"""A snow state change re-renders and re-sends only what it really changes (the user's drive, 2026-11-28 ~01:00: Hungary,
the Stelvio, California, then Baltimore with no snow and a wet road; lag, buildings vanishing and coming back).

What the server log showed and what each test pins:
  - "snowy roads changed: road tiles again" 8 times in 13 min, twice in Baltimore (01:05:34 the teleport, 01:05:50 its
    first state) though no snow lay before or after: a bare road look's winter part ({"q": 1, banks 0}) differed from
    none, and each change gave every connection a NEW road tracker (every tile's content again, the builds running
    dropped). Now a bare look is no winter part (snowroad.bare), and a change rebuilds the skins alone
    (roads.GeoTracker.reskin), the content left as the mod has it.
  - "snow state changed (real): 1403 far tiles to texture again" for a road share moving in one plow class (01:00:01,
    01:01:38): every far tile re-rendered though only the few with texels fine enough for the roads draw road shares.
    Now Server.snow_changed takes the tables before and after and marks only the textures whose look differs
    (snowcover.look_changes); no snow before and after is no change; a tile rendering through the change is made again
    once it is in; tiles nobody shows are left stale, not queued (the "dropped 5688").
Fake fetches and fixtures only (no network, no game).
"""
import asyncio
import contextlib
import itertools
import sys
import threading
import unittest
from collections import OrderedDict
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import blockworker  # noqa: E402
import earthd  # noqa: E402
import farfield  # noqa: E402
import farowner  # noqa: E402
import fast  # noqa: E402
import genground  # noqa: E402
import imagery  # noqa: E402
import snow  # noqa: E402
import snowcover  # noqa: E402
import snowroad  # noqa: E402
from test_snow import RESPONSES, last_hour  # noqa: E402
from test_snow_place import ATLANTA, LONDON, MILD, VALDEZ, ByCell, Conn, Server, pose  # noqa: E402
from test_snow import FakeCover  # noqa: E402
from test_rule_k import LAT, LON, _ServerCase  # noqa: E402
import test_rule_k2  # noqa: E402
import test_server  # noqa: E402

NATIVE = fast._ef is not None and getattr(fast._ef, "VERSION", 0) >= snowroad.NATIVE


class Recorder(Server):
    """test_snow_place's server, keeping the fields each snow_changed got."""

    def __init__(self, svc):
        super().__init__(svc)
        self.fields = []

    def snow_changed(self, fields=None):
        self.changes += 1
        self.fields.append(fields)


@unittest.skipUnless(NATIVE, "needs earthfast 640 (snowroad_look)")
class BareRoadsTest(unittest.TestCase):
    def setUp(self):
        self.loop = asyncio.new_event_loop()
        self.on = mock.patch.object(snowroad, "ON", True)
        self.on.start()

    def tearDown(self):
        self.on.stop()
        self.loop.close()

    def session(self, fetch, now):
        self.now = [now]
        svc = snow.Service(fetch=fetch, mode="real", clock=lambda: self.now[0], cover=FakeCover(), winter=True)
        server = Recorder(svc)
        return svc, server, Conn(server, self.loop), snow.Tracker()

    def test_bare_look_is_no_winter_part(self):
        look = dict(fast._ef.snowroad_look([[0, 0, 500, 0, 0, 0, 0, 0]] * 10, 0, 0, 999, False, 500, 2, [-1] * 5))
        self.assertTrue(snowroad.bare(look), look)
        self.assertIsNone(snowroad.wear_snow(look), "no snow on the roads: the skins as without winter")
        self.assertEqual(snowroad.skin_key({"tier": 2}), ())
        # snow on the ground: paint hidden, banks, covered walks: a winter part
        snowy = dict(fast._ef.snowroad_look([[10, 800, -300, 10, 900, 0, 0, 2000]] * 10, 1500, 8, 2, False, -500, 2,
                                            [-1] * 5))
        self.assertFalse(snowroad.bare(snowy), snowy)
        self.assertEqual(snowroad.wear_snow(snowy)["q"], 1)
        for part, v in (("bank_bin", [0, 1, 0, 0, 0]), ("marking", [1000, 1000, 640, 1000, 1000]),
                        ("deck_cover", [0, 0, 0, 125, 0]), ("walks", [[3, 0], [1, 5], [3, 0], [3, 0]])):
            self.assertFalse(snowroad.bare(dict(look, **{part: v})), part)

    def test_baltimore_teleport_sends_no_road_tile_again(self):
        """California (dry, no snow) then Baltimore (no snow, its first fetch deferred): before, 3 road resends
        (California's first state, the teleport, Baltimore's first state); now none, and no texture either."""
        fetch = ByCell({ATLANTA: "atlanta_dry", LONDON: "london_dry"}, fail={LONDON: 1})
        svc, server, conn, tr = self.session(fetch, MILD["atlanta_dry"]["hourly"]["time"][-7])
        pose(tr, conn, ATLANTA)
        conn.settle()
        self.assertIsNotNone(svc.table)
        self.assertIsNone(svc.road_snow)
        pose(tr, conn, LONDON)                  # (the teleport: its first fetch deferred, "busy, background dropped")
        conn.settle()
        self.now[0] += snow.RETRY_FAST_S + 1
        pose(tr, conn, LONDON)
        conn.settle()
        self.assertEqual(tr.fails, 0)
        states = [m for m in conn.sent if m["type"] == "snowstate"]
        self.assertEqual(len(states), 2)
        self.assertTrue(all("look" in m for m in states), "W3's look still sent (the mod's materials)")
        self.assertEqual(server.road_changes, 0, "no snow on any road before or after: no road tile again")
        self.assertEqual(server.changes, 0, "no snow drawn before or after: no texture again")

    def test_snow_still_changes_the_roads(self):
        """Snow where it snowed (the user's rule): a snowy state's roads take their winter part; leaving for a bare
        place takes it off (one skin refresh each way); the textures follow with both tables."""
        fetch = ByCell({VALDEZ: "davos", ATLANTA: "atlanta_dry"})
        svc, server, conn, tr = self.session(fetch, last_hour(RESPONSES["davos"]) - 24 * 3600 + 600)
        pose(tr, conn, VALDEZ[:2] + (1500.0,))      # (the forcing's snow lies at 1,500 m, not at 100 m)
        conn.settle()
        self.assertIsNotNone(svc.road_snow, "snow on the roads: a winter part")
        self.assertEqual(server.road_changes, 1)
        self.assertEqual(server.changes, 1)
        old, new = server.fields[-1]
        self.assertIsNone(old)
        self.assertIsNotNone(new, "the new table as the provider's Field")
        self.now[0] = MILD["atlanta_dry"]["hourly"]["time"][-7]
        pose(tr, conn, ATLANTA)
        self.assertEqual(server.road_changes, 2, "the teleport: the snowy skins off")
        self.assertEqual(server.fields[-1][1], None)
        conn.settle()
        self.assertIsNone(svc.road_snow)
        self.assertEqual(server.road_changes, 2, "Atlanta's bare state: nothing more")
        self.assertEqual(server.changes, 2)


@unittest.skipUnless(fast._ef is not None and getattr(fast._ef, "VERSION", 0) >= snow.NATIVE, "earthfast 624")
class NewAnchorTest(unittest.TestCase):
    """Codex on 17fb1d0e: the mod drops the origin's state at a teleport (winter.lua onTeleport) and takes the next one
    as the destination's; the server sends a state for here after every new anchor, and one still in flight for the
    last anchor is dropped."""

    def test_a_state_after_every_new_anchor(self):
        import geodesy
        loop = asyncio.new_event_loop()
        try:
            a = (61.13, -146.36, 100.0)
            b = (61.24, -146.36, 100.0)         # (12 km north: under NEW_PLACE_M and the mod's PLACE_M)
            c = (61.33, -146.36, 100.0)
            fetch = ByCell({a: "davos", b: "davos", c: "davos"})
            now = [last_hour(RESPONSES["davos"]) - 24 * 3600 + 600]
            svc = snow.Service(fetch=fetch, mode="real", clock=lambda: now[0], cover=FakeCover(), winter=True)
            server = Recorder(svc)
            conn, tr = Conn(server, loop), snow.Tracker()

            def states():
                return [m for m in conn.sent if m["type"] == "snowstate"]
            pose(tr, conn, a)
            conn.settle()
            self.assertEqual((len(states()), len(fetch.calls)), (1, 1))
            pose(tr, conn, a)                   # (the same anchor, the same place: nothing new)
            conn.settle()
            self.assertEqual(len(states()), 1)
            # a rebase (a new anchor, the car where it was): this place's state again, from the cached forcing
            f2 = geodesy.EnuFrame(a[0] + 0.002, a[1])
            x, y, _ = f2.geodetic_to_enu(a[0], a[1], 0.0)
            tr.on_pose(conn, f2, float(x), float(y), a[2])
            conn.settle()
            self.assertEqual((len(states()), len(fetch.calls)), (2, 1), "sent again, no new fetch")
            # a teleport to b, then on to c before b's state is in: b's is dropped, c's sent
            pose(tr, conn, b)
            pose(tr, conn, c)
            conn.settle()
            got = states()
            self.assertEqual(len(got), 3, [m["lat"] for m in got])
            self.assertLess(abs(got[-1]["lat"] - c[0]), 0.1)
        finally:
            loop.close()

    def test_a_snapped_teleport_under_a_new_anchor_id(self):
        """Codex on 2ebc7b8f: a snapped teleport lands under a NEW anchor id whose frame has the same origin as the
        last, 2 km from the origin and 10 m higher (under REFETCH_M and REZ_M): the destination's first pose still
        gets a state (the mod dropped the origin's at the teleport), not one at the next UTC hour."""
        import geodesy
        loop = asyncio.new_event_loop()
        try:
            a = (61.13, -146.36, 100.0)
            fetch = ByCell({a: "davos"})
            now = [last_hour(RESPONSES["davos"]) - 24 * 3600 + 600]
            svc = snow.Service(fetch=fetch, mode="real", clock=lambda: now[0], cover=FakeCover(), winter=True)
            server = Recorder(svc)
            conn, tr = Conn(server, loop), snow.Tracker()
            frame = geodesy.EnuFrame(a[0], a[1])
            same = geodesy.EnuFrame(a[0], a[1])         # (anchor 2's frame: the snapped grid point, the same origin)

            def states():
                return [m for m in conn.sent if m["type"] == "snowstate"]
            tr.on_pose(conn, frame, 0.0, 0.0, a[2], 1)
            conn.settle()
            tr.on_pose(conn, frame, 0.0, 300.0, a[2], 1)      # (driving under anchor 1: nothing new)
            conn.settle()
            self.assertEqual(len(states()), 1)
            self.assertLess(2000.0, snow.REFETCH_M)
            self.assertLess(10.0, snow.REZ_M)
            tr.on_pose(conn, same, 0.0, 2000.0, a[2] + 10.0, 2)      # (2 km north: the same forcing cell)
            conn.settle()
            self.assertEqual(len(states()), 2, "the destination's first pose: its state at once")
            tr.on_pose(conn, same, 0.0, 2050.0, a[2] + 10.0, 2)
            conn.settle()
            self.assertEqual(len(states()), 2, "then as before: by the hour, the distance, the height")
            self.assertEqual(len(fetch.calls), 1, "the same cell and hour: from the cache")
        finally:
            loop.close()


def table(rows, road=(8,) * 15, ice=0):
    return snowcover.Field(0.1, uniform=snowcover.Table(rows, road, ice))


class LookChangeTest(unittest.TestCase):
    ROWS = ((0, 6, 2, 0), (2000, 8, 4, 0))

    def test_effective_look(self):
        a = table(self.ROWS, (0, 5, 5, 5, 8, 0, 2, 2, 2, 6, 0, 5, 5, 6, 8))
        b = table(self.ROWS, (0, 5, 5, 5, 8, 0, 2, 2, 2, 6, 0, 5, 5, 8, 8))     # (the Stelvio's 01:00:01 change)
        self.assertEqual(snowcover.uniform_changes(a, b), (True, False), "road shares: the road texels' only")
        self.assertEqual(snowcover.uniform_changes(None, None), (False, False))
        bare = table(((0, 0, 0, 0), (3000, 0, 0, 1)))
        self.assertEqual(snowcover.uniform_changes(None, bare), (False, False), "zero snow to zero snow")
        self.assertEqual(snowcover.uniform_changes(a, None), (True, True))
        self.assertEqual(snowcover.uniform_changes(a, table(((0, 6, 3, 0), (2000, 8, 4, 0)))), (True, True))
        self.assertEqual(snowcover.uniform_changes(a, table(self.ROWS, a.uniform.road, 4)), (True, True), "lake ice")
        # by cell: per box
        cells = snowcover.Field(0.1, cells={(1800, 400): snowcover.Table(self.ROWS, (8,) * 15)})
        self.assertIsNone(snowcover.uniform_changes(cells, None))
        far = (10.0, 10.0, 10.05, 10.05)
        near = (49.95, 0.0, 50.0, 0.05)         # (cell 1800, 400: lon 0.0-0.1, lat 50.0-49.9)
        self.assertFalse(snowcover.look_changes(cells, None, far, True))
        self.assertTrue(snowcover.look_changes(cells, None, near, True))

    def test_server_marks_only_what_changes(self):
        import earthd
        import surface
        if not surface.far_photo_roads(256.0, 1024):
            self.skipTest("roads not painted in the ground (BNGE_ROADS_IN_GROUND=0)")
        tile_far = SimpleNamespace(level=6, size=16384.0)       # (16 m texels: no road shares)
        tile_near = SimpleNamespace(level=0, size=256.0)        # (0.25 m texels: the roads' plow classes)

        def info(tile):
            return SimpleNamespace(material="m", texture="t.dds", stale=False, tile=tile, tex_px=0, retex_repeat=0)
        tiles = {(1, "far"): info(tile_far), (1, "near"): info(tile_near), (1, "hidden"): info(tile_near),
                 (1, "bare"): SimpleNamespace(material=None, texture=None, stale=False)}
        queued = []
        srv = SimpleNamespace(tiles=tiles, near_visual="detail", anchors={1: object()}, base_stale=set(),
                              photo_shown={k: earthd.Shown("a.jpg", None) for k in ((1, 0, 0), (2, 0, 0))},
                              hm={(1, 0, 0): {}, (2, 0, 0): {}}, tex_size=lambda level: 1024, map_on=lambda: False)
        srv.retex_request = lambda ck, pump=True: queued.append(ck)
        srv._retex_pump = lambda: None
        srv._retex_viewers = lambda ck: ck[1] != "hidden"
        a = table(self.ROWS, (0, 5, 5, 5, 8) * 3)
        b = table(self.ROWS, (0, 5, 5, 6, 8) * 3)
        # zero snow to zero snow: nothing
        self.assertEqual(earthd.Server.snow_changed(srv, fields=(None, None)), 0)
        self.assertEqual((queued, srv.base_stale), ([], set()))
        # a road share: the tiles fine enough for the roads and the block photos; the far one keeps its texture
        self.assertEqual(earthd.Server.snow_changed(srv, fields=(a, b)), 2)
        self.assertEqual(queued, [(1, "near")], "nobody shows 'hidden': stale, not queued")
        self.assertFalse(tiles[(1, "far")].stale)
        self.assertTrue(tiles[(1, "hidden")].stale)
        self.assertEqual(srv.base_stale, {(1, 0, 0)})
        self.assertEqual((srv.snow_gen, sorted(srv.snow_hist)), (2, [1, 2]), "each change a generation")
        # with the 3D map open too: by the size each texture was rendered at, not its level's or the map's
        for what, px in (("near", 128), ("hidden", 1024), ("far", 1024)):
            tiles[(1, what)].tex_px, tiles[(1, what)].stale = px, False
        srv.map_on = lambda: True
        self.assertEqual(earthd.Server.snow_changed(srv, fields=(b, a)), 1)
        self.assertEqual([k[1] for k, i in tiles.items() if i.stale], ["hidden"])
        # snow gone: everything with a texture
        queued.clear()
        self.assertEqual(earthd.Server.snow_changed(srv, fields=(a, None)), 3)
        self.assertTrue(tiles[(1, "far")].stale)
        self.assertNotIn((1, "bare"), queued)

    def test_a_far_tile_is_keyed_by_the_roads_it_draws(self):
        """far_snow's spec holds the road shares, and a share's change makes the texture again, exactly where the
        render's snow has a road mask (snow_masks, snowcover.masks over real roads): by the tile
        and the size it is rendered at: all with road paint (texels up to 2 m), so no painted road is under the fields'
        snow. The mapped water is drawn at all of those."""
        import earthd
        import farfield
        import surface
        from test_paintlist import FakeSurface
        from test_roads import FRAME, features
        if not surface.far_photo_roads(256.0, 1024):
            self.skipTest("roads not painted in the ground (BNGE_ROADS_IN_GROUND=0)")
        roads = features([[(-900, y), (900, y)] for y in (-600, -300, -100, 100, 300, 600)], ["residential"] * 6)
        river = features([[(-900, 50), (900, 50)]], ["river"], subtypes=["river"])
        water_map = SimpleNamespace(cell=lambda key, layers, kind: SimpleNamespace(layers={"water": river}))
        srv = SimpleNamespace(surface=FakeSurface([roads], [], []), road_widths=None, mapdata=water_map,
                              map_on=lambda: True, tex_size=lambda level: 1024)     # (the 3D map open: its sizes)
        srv.tile_where = lambda a, t: (FRAME, *(t.base if isinstance(t, farfield.Piece) else t).bbox[:2], 1000.0)
        anchor = SimpleNamespace(frame=FRAME)
        tiles = [farfield.Tile(0, 0, 0), farfield.Tile(1, 0, 0), farfield.Tile(2, 0, 0),
                 farfield.Piece(1, 0, 0, 8, 1, 1, (), (0.0,) * 8), farfield.GTile(8, 1, 1, 4, (0.0,) * 8, 1000.0)]
        plowed, white = table(self.ROWS, (0, 5, 5, 5, 8) * 3), table(self.ROWS)
        self.addCleanup(snowcover.set_provider, None)
        seen = set()
        for snow_roads in (True, False):
            with mock.patch.object(snowroad, "ON", snow_roads), \
                    mock.patch.multiple(snowcover, ON=True, MODE="real"):
                for tile in tiles:
                    for px in (128, 256, 512, 1024):
                        what = (snow_roads, tile.key, px)
                        mask, water = earthd.Server.snow_masks(srv, anchor, tile, px, "spec", None)
                        sigs = []
                        for f in (plowed, white):
                            snowcover.set_provider(lambda *_, f=f: f)
                            sigs.append(earthd.Server.far_snow(srv, anchor, tile, px).sig)
                        self.assertEqual(sigs[0] != sigs[1], mask is not None, what)
                        self.assertEqual(earthd.Server._snow_roads_of(srv, tile, SimpleNamespace(tex_px=px)),
                                         mask is not None, what)
                        self.assertEqual(earthd.Server._snow_draws_water(tile, px),
                                         water is not None, what)
                        if not isinstance(tile, farfield.GTile):
                            node = tile.base if isinstance(tile, farfield.Piece) else tile
                            painted = surface.far_photo_roads(node.size, px)
                            seen.add((painted, mask is not None))
                            drawn = water is not None and (water == snowcover.WATER_MOVING).any()
                            self.assertEqual(drawn, painted, what)
        self.assertEqual(seen, {(False, False), (True, True)}, "a painted road has its own share of the snow")

    def test_a_plowed_road_stays_dark_on_the_near_far_tiles(self):
        """The 256 m far tile at its usual 256 px (1.07 m texels with the gutter): its painted residential road, plowed
        bare, is not as white as the field beside it, with W3's zones and with the paved mask alone."""
        import earthd
        import farfield
        import imagery
        import numpy as np
        import surface
        from test_paintlist import FakeSurface
        from test_roads import FRAME, features
        if not surface.far_photo_roads(256.0, 1024):
            self.skipTest("roads not painted in the ground (BNGE_ROADS_IN_GROUND=0)")
        tile = farfield.Tile(0, 0, 0)
        px = farfield.Layout(64, 1024, True).tex_size(tile.level)
        sq = imagery.gutter_square(*tile.bbox[:2], tile.size, px)
        self.assertGreater(sq[2] / px, 1.0)
        ground = 100.0 + 0.08 * np.arange(65.0)[:, None] + np.zeros((65, 65))   # (2 %: exactly flat reads as a lake)
        srv = SimpleNamespace(surface=FakeSurface([features([[(-900, 128), (900, 128)]], ["residential"])], [], []),
                              road_widths=None, mapdata=None)
        self.addCleanup(snowcover.set_provider, None)
        for snow_roads in (True, False):
            with self.subTest(zones=snow_roads), mock.patch.object(snowroad, "ON", snow_roads), \
                    mock.patch.multiple(snowcover, ON=True, MODE="real"):
                photo = np.full((px, px, 3), (130, 135, 100), np.uint8)
                photo = surface.paint_square(photo, FRAME, *sq, srv.surface)
                snowcover.set_provider(lambda *_: table(((0, 8, 4, 0),), (0,) * 15))
                spec = snowcover.spec_for_square(FRAME, *sq)
                road, water = earthd.Server.snow_masks(srv, SimpleNamespace(frame=FRAME), tile, px, spec, None)
                look = snowcover.look(spec, FRAME, *sq, ground, *sq[:2], sq[2] / 64, road, water)
                out = look.apply(photo).astype(int)
                row = int((sq[1] + sq[2] - 128.0) / sq[2] * px)     # (rows from the north)
                self.assertGreater(out[row - 40, px // 2, 0], 200, "the field: white")
                lanes = np.s_[row - 1:row + 2, px // 2]
                self.assertLessEqual(int(np.abs(out[lanes] - photo[lanes].astype(int)).max()), 2,
                                     "the plowed road: its painted asphalt")

    def server(self, tiles=None):
        import earthd
        queued = []
        srv = SimpleNamespace(tile_inflight={}, tiles=dict(tiles or {}), degraded=set(), near_visual="far", hm={},
                              anchors={}, base_stale=set(), matslots=SimpleNamespace(short=lambda: False),
                              tile_cache=10 ** 6, tex_size=lambda level: 1024, map_on=lambda: False)
        srv.note_lod_err = lambda ck, info: None
        srv.retex_request = lambda ck, pump=True: queued.append(ck)
        srv._retex_pump = lambda: None
        srv.far_live = lambda ck: True       # (Server.far_live: the anchor kept)
        srv._far_redo = lambda lease, pump=True: earthd.Server._far_redo(srv, lease, pump)
        farowner.init(srv)
        return earthd.Server, srv, queued

    def built(self, tile, px=0):
        fut = Future()
        fut.set_result(SimpleNamespace(material="m", texture="t.dds", stale=False, retex_repeat=0,
                                       cm_pending=frozenset(), rock_pending=False, tile=tile, tex_px=px))
        return fut

    def test_a_sharper_render_through_a_change_is_made_again(self):
        """The 3D map sharpens a tile whose texture draws no roads while a road share changes: the texture it has does
        not change, the one being rendered does (it may have read the old shares), judged by its own size when it is
        in."""
        import surface
        if not surface.far_photo_roads(256.0, 1024):
            self.skipTest("roads not painted in the ground (BNGE_ROADS_IN_GROUND=0)")
        tile, ck = SimpleNamespace(level=0, size=256.0), (1, "k")
        for px, stale in ((1024, True), (128, False)):
            old = self.built(tile, 64).result()
            S, srv, queued = self.server({ck: old})
            srv.map_on = lambda: True
            srv._cm_unwait = srv._send_retex = lambda *a: None
            srv.degraded_fails, srv.degraded_retry = {}, {}
            lease = farowner.admit(srv, ck, "retex")
            self.assertEqual(S.snow_changed(srv, fields=(table(self.ROWS, (0, 5, 5, 5, 8) * 3),
                                                         table(self.ROWS, (0, 5, 5, 6, 8) * 3))), 0)
            self.assertFalse(old.stale)
            fut = self.built(tile, px)
            S._tile_done(srv, ck, fut, lease)
            self.assertEqual((fut.result().stale, queued), (stale, [ck] * stale), px)

    def test_a_change_through_a_render_at_the_colour_cap_is_made_again(self):
        """Codex's third review: a sharper render that is still stale for a colour correction (its region pending though
        its status says ready) at the last of its RETEX_REPEAT attempts skipped the check for a snow change since its
        start: the scheduler dropped it and the old road snow stayed. The change starts the count over, once: the
        renders after it, no snow change among them, stop at the cap again. A change that leaves its look alone starts
        nothing over."""
        import earthd
        import surface
        if not surface.far_photo_roads(256.0, 1024):
            self.skipTest("roads not painted in the ground (BNGE_ROADS_IN_GROUND=0)")
        tile, ck, cap = SimpleNamespace(level=0, size=256.0, distance=lambda *_: 0.0), (1, "k"), earthd.RETEX_REPEAT
        a, b = table(self.ROWS, (0, 5, 5, 5, 8) * 3), table(self.ROWS, (0, 5, 5, 6, 8) * 3)
        for px, again in ((1024, cap), (128, 0)):
            old = self.built(tile, 64).result()
            old.stale, old.retex_repeat = True, cap - 1
            S, srv, _queued = self.server({ck: old})
            srv.anchors = {1: object()}
            srv._cm_unwait = srv._send_retex = lambda *a: None
            srv.degraded_fails, srv.degraded_retry, srv.cm_waiting, srv.retex_todo = {}, {}, {}, set()
            srv.retex_stats = {"dropped": 0}
            srv._region_status = lambda rk: True
            srv._retex_viewers = lambda ck: [SimpleNamespace(view_focus=(0.0, 0.0))]
            srv.retex_request = lambda ck, pump=True: srv.retex_todo.add(ck)

            def render(change=None):
                srv.retex_todo.discard(ck)
                lease = farowner.admit(srv, ck, "retex")
                if change:
                    self.assertEqual(S.snow_changed(srv, fields=change), 0, "the texture it has draws no roads")
                fut = self.built(tile, px)
                fut.result().stale, fut.result().cm_pending = True, frozenset({"region"})
                S._tile_done(srv, ck, fut, lease)
            render((a, b))
            renders = 0
            while S._retex_pick(srv) == ck and renders < 3 * cap:
                render()
                renders += 1
            self.assertEqual(renders, again, px)

    def test_a_first_render_through_a_change_is_made_again(self):
        """Codex on 17fb1d0e: a FIRST build (nothing cached yet) submitted before a snow change read the old state;
        when it is in it is stale (the far stream sends it and asks for its re-render, farstate.rs), unless the change
        leaves its look as it was."""
        near, far = SimpleNamespace(level=0, size=256.0), SimpleNamespace(level=6, size=16384.0)
        a = table(self.ROWS, (0, 5, 5, 5, 8) * 3)
        b = table(self.ROWS, (0, 5, 5, 6, 8) * 3)
        for tile, fields, stale in ((near, (None, a), True), (far, (None, a), True), (near, (a, b), True),
                                    (far, (a, b), False), (near, (None, None), False)):
            S, srv, queued = self.server()
            ck = (1, "k")
            lease = farowner.admit(srv, ck, "build")    # (tile(): its build admitted, the snow state it reads)
            fut = self.built(tile)
            farowner.bind(srv, lease, fut)
            self.assertEqual(S.snow_changed(srv, fields=fields), 0, "not cached: nothing to mark yet")
            S._tile_done(srv, ck, fut, lease)
            self.assertIs(srv.tiles[ck], fut.result())
            self.assertEqual(srv.tiles[ck].stale, stale, (tile.size, fields is None))
            self.assertEqual(queued, [ck] if stale else [])
            self.assertEqual((srv.far_owner, srv.tile_inflight), ({}, {}), "its lease released once in")
        # submitted after the change: as fresh as it is
        S, srv, queued = self.server()
        S.snow_changed(srv, fields=(None, a))
        lease = farowner.admit(srv, (1, "k"), "build")
        fut = self.built(near)
        S._tile_done(srv, (1, "k"), fut, lease)
        self.assertFalse(fut.result().stale)
        # older than the kept generations: made again
        S, srv, queued = self.server()
        lease = farowner.admit(srv, (1, "k"), "build")
        for _ in range(earthd_hist_max() + 1):
            S.snow_changed(srv, fields=(a, b))
        fut = self.built(far)
        S._tile_done(srv, (1, "k"), fut, lease)
        self.assertTrue(fut.result().stale)


def earthd_hist_max():
    import earthd
    return earthd.SNOW_HIST_MAX


class ReskinTest(unittest.TestCase):
    """roads.GeoTracker.reskin: the skins again, never the content (its buildings); earthd's snow_roads_changed keeps
    each connection's tracker."""

    def test_snow_roads_changed_keeps_the_trackers(self):
        import earthd
        import roads
        geo, anchor = roads.GeoTracker(), roads.Tracker()
        geo.sent, geo.skins = {(1, 2), (3, 4)}, {(1, 2), (3, 4)}
        c1, c2 = SimpleNamespace(roads=geo), SimpleNamespace(roads=anchor)
        srv = SimpleNamespace(connections=[c1, c2, SimpleNamespace(roads=None)])
        self.assertEqual(earthd.Server.snow_roads_changed(srv), 1)
        self.assertIs(c1.roads, geo, "the same tracker: no content again, no build dropped")
        self.assertIs(c2.roads, anchor, "anchor road tiles never read the winter part")
        self.assertFalse(geo.closed)
        self.assertEqual(geo.sent, {(1, 2), (3, 4)})
        self.assertEqual(geo.skins, set())
        self.assertEqual(geo.reskinning, {(1, 2), (3, 4)})

    def test_skin_started_before_a_reskin_stays_due(self):
        import roads
        tr = roads.GeoTracker()
        tr.aid, key = 1, (5, 6)
        tr.sent, tr.skins = {key}, {key}
        tr.reskin()
        msgs = []
        conn = SimpleNamespace(send=msgs.append)

        def done(h):
            f = Future()
            f.set_result({"content": None, "skin": ("/x/rs.json", {"h": h}), "exact": {}, "time": {}})
            return f
        tr._built(conn, 1, key, done("old"), False, True, None, 0)     # (started before the reskin)
        self.assertEqual([m["type"] for m in msgs], ["roads_skin"])
        self.assertNotIn(key, tr.skins, "made with the old winter part: still due")
        self.assertIn(key, tr.reskinning)
        tr._built(conn, 1, key, done("new"), False, True, None, tr.skin_gen)
        self.assertIn(key, tr.skins)
        self.assertEqual(tr.reskinning, set())
        self.assertFalse([m for m in msgs if m["type"] == "roads_tile"], "no content sent")

    @unittest.skipUnless(fast._ef is not None and getattr(fast._ef, "VERSION", 0) >= 588, "earthfast 588 (road_geo)")
    def test_reskin_rebuilds_skins_only(self):
        """A scripted drive to steady state, a reskin, the same poses: every skin built and sent again, no content
        built or sent, the loading progress whole throughout."""
        import threading
        from concurrent.futures import wait
        import geodesy
        import roads
        lat, lon = 39.2834, -76.5934
        jobs, lock = [], threading.Lock()

        class Loop:
            def __init__(self):
                self.futs = []

            def run_in_executor(self, pool, fn, *args):
                f = pool.submit(fn, *args)
                self.futs.append(f)
                return f

        msgs = []
        conn = SimpleNamespace(send=lambda m: msgs.append(m))

        def build(aid, gx, gy, content, skin, exact):
            with lock:
                jobs.append((gx, gy, content, skin))
            return {"content": ("/x/rg.json", 1, {"h": f"h{gx}_{gy}", "parts": {}}, []) if content else None,
                    "skin": ("/x/rs.json", {}) if skin else None, "exact": {}, "time": {}}
        frame = geodesy.EnuFrame(lat, lon)
        tr, loop = roads.GeoTracker(), Loop()

        def drive():
            n0 = len(jobs)
            for _ in range(60):
                tr.on_pose(conn, 1, 0.0, 0.0, loop, build, frame=frame)
                wait(loop.futs)
                if not tr.building and all(k in tr.sent and k in tr.skins for k in tr.car) and \
                        not any(tr.need.get((k, 1)) for k in tr.car):
                    break
            return jobs[n0:]
        drive()
        done = tr.progress()
        self.assertEqual(done[0], done[1])
        skinned = set(tr.skins)
        m0 = len(msgs)
        tr.reskin()
        self.assertEqual(tr.progress(), done, "a winter look change is no loading")
        again = drive()
        tr.close()
        self.assertEqual([j for j in again if j[2]], [], "no content built again")
        self.assertEqual({(j[0], j[1]) for j in again if j[3]}, skinned & {(j[0], j[1]) for j in again})
        self.assertTrue(skinned <= tr.skins)
        types = [m["type"] for m in msgs[m0:]]
        self.assertNotIn("roads_tile", types)
        self.assertEqual(types.count("roads_skin"), len(skinned))


@unittest.skipUnless(fast._ef is not None and getattr(fast._ef, "VERSION", 0) >= snowcover.LOOK_NATIVE, "no native lake ice")
class DrawnFromTest(unittest.TestCase):
    """THE INVARIANT (snowcover.look_changes, Server.snow_short_probe): a shown texture is listed to be drawn again
    (stale; a block's photo in base_stale) whenever the spec made for it now differs from the one it was drawn from, and
    one drawn from a short read of the winter packs stays marked (TileInfo.snow_drawn, Server.photo_shown) until the
    look that finds its spec whole lists it. Nothing kept per map box decides it. A texture is listed for no more: the
    ice counts that its own record says it reads. The record goes with the texture, also through a version swap.
    A model of the server: far tiles (two pieces of one node among them, three coarse ones without a water mask) and block
    photos over a made-up water pack whose halves east and west of Greenwich can fail, a snow field by cell; a render is
    the spec the server makes (far_snow, base_snow) and what _make_tile and _retexture put on the record
    (DrawnRecordTest runs the real ones)."""

    FRAME = (59.0, -0.004)
    # (ck, x0, y0, size, texels a side): a and b are the pieces of one node; d, e and f have no water mask
    FAR = (("a", -512.0, -512.0, 1024.0, 1024), ("b", -512.0, -512.0, 1024.0, 1024),
           ("c", -128.0, -128.0, 256.0, 512), ("d", -8192.0, -8192.0, 16384.0, 256),
           ("e", -6000.0, -1000.0, 2048.0, 512), ("f", -20480.0, -4096.0, 8192.0, 128))
    BLOCKS = ((1, 0.0, 0.0), (1, 1024.0, 0.0))

    def setUp(self):
        import earthd
        import geodesy
        import heightmap
        from test_snowcover import LookTest, winter
        self.earthd, self.S = earthd, earthd.Server
        cm = winter("real")
        self.sc = cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        self.addCleanup(self.sc.set_packs, None)
        self.down, self.share = set(), lambda la, lo: np.full(np.broadcast(la, lo).shape, 180)
        packs = LookTest.water_packs(lambda la, lo: self.share(la, lo))
        read = packs.water_grid

        def grid(*box):
            g = read(*box)
            if "raises" in self.down:
                raise OSError("no shard")
            lon = g.west + (np.arange(g.values.shape[1]) + 0.5) * g.res
            gone = ("east" in self.down) & (lon > 0.0) | ("west" in self.down) & (lon < 0.0)
            if not gone.any():
                return g
            v = g.values.copy()
            v[:, gone] = 255
            return g._replace(values=v, short=True)
        packs.water_grid = grid
        self.sc.set_packs(packs)
        self.frame = geodesy.EnuFrame(*self.FRAME)
        anchor = SimpleNamespace(id=1, frame=self.frame)
        tile = lambda x0, y0, size: SimpleNamespace(level=0, size=size, bbox=(x0, y0, x0 + size, y0 + size))
        self.tile = {(1, k): (tile(x0, y0, size), px) for k, x0, y0, size, px in self.FAR}
        self.asked = []

        class Loop:
            def is_closed(self):
                return False

            def run_in_executor(self, _pool, fn, *a):
                f = Future()
                f.set_result(fn(*a))
                return f
        srv = self.srv = SimpleNamespace(
            tiles={}, hm={}, anchors={1: anchor}, base_stale=earthd.BaseStale(), base_pending={}, near_visual="detail",
            far_owner={},
            loop=Loop(), tex_size=lambda level: 1024, map_on=lambda: False, _retex_pump=lambda: None,
            _retex_viewers=lambda ck: True, layout=SimpleNamespace(block=int(round(1024.0 / heightmap.SQUARE))),
            retex_request=lambda ck, pump=True, event=False: self.asked.append(ck))
        srv.tile_where = lambda a, t: self.S.tile_where(srv, a, t)
        srv.base_shown, srv.photo_shown, srv.base_snow_gens = OrderedDict(), {}, {}
        srv.note_base = lambda key, name: self.S.note_base(srv, key, name)
        self.anchor, self.drawn, self.made, self.n = anchor, {}, {}, 0
        self.field = None
        self.mod, self.held = {}, {}    # (the mod: block -> its photo's name; the swap's held ones)
        srv.connections, srv.vfs_dir = [SimpleNamespace(send=self.send, loop=SimpleNamespace(
            call_soon_threadsafe=lambda fn, *a: fn(*a), call_later=lambda _s, fn, *a: self.later.append((fn, a))))], "v"
        srv.hm_inflight, srv.seat_tries, srv.roads_rebuild, srv.roads_need = {}, {}, set(), {}
        srv.retire_terrain, srv.evict_heightmaps = list, lambda fresh: None
        srv.quick_base_name, self.later, self.sent = (lambda key: f"quick{key[1]:.0f}"), [], []

    def send(self, m):
        """The mod (core.lua): a terrain message's photo is shown, or held with its swap until the commit (none named: the
        block keeps the one it has); block_base's is shown at once, also during a swap; swap_abort drops what is held."""
        key = (m.get("anchorId"), m.get("cx"), m.get("cy"))
        if m["type"] == "terrain_refresh":
            if m["base"]:
                (self.held if "swap" in m else self.mod)[key] = m["base"]
        elif m["type"] == "block_base":
            self.mod[key] = m["base"].split("/")[-1]
            self.sent.append(key)
        elif m["type"] == "swap_abort":
            self.held.clear()

    def commit(self, ok):
        """The mod's answer to swap_end: what it held is shown, or dropped."""
        if ok:
            self.mod.update(self.held)
        self.held.clear()

    def shows(self, why=None):
        """The server's record names the photo the mod shows, for every block, and has that file's facts."""
        self.assertEqual({k: r.name for k, r in self.srv.photo_shown.items()}, self.mod, why)
        for key, name in self.mod.items():
            self.assertEqual(self.srv.photo_shown[key].drawn, self.sc.drawn(self.made[name]), (why, key, name))

    # -- the model
    def cells(self, rnd, old=None, part=1.0):
        """A field's tables by cell round the frame; of old's, a share `part` of the cells made anew."""
        sc, out = self.sc, dict(old or {})
        for i in range(714, 727):
            for j in range(118, 131):
                if old is not None and rnd.random() >= part:
                    continue
                small, wide = rnd.choice((0, 0, 8)), rnd.choice((0, 0, 8))
                rows = tuple((h, 8, rnd.choice((3, 3, 4)), 8, 3, 0, small, wide) for h in (0, 150, 300))
                out[(i, j)] = sc.lake_table(rows) if rnd.random() < 0.1 else sc.Table(rows, sc.NO_ROAD, wide and 1)
        return out

    def ice(self, rnd, old):
        """Old's cells with their lakes' ice alone made anew, as at the day's turn: the small lakes', the wide ones' or both."""
        out, which = {}, rnd.choice(("small", "wide", "both"))
        for c, t in old.items():
            small, wide = (rnd.choice((0, 8)) if which in (k, "both") else t.rows[0][n]
                           for k, n in (("small", 6), ("wide", 7)))
            snow = any(r[1] for r in t.rows)
            out[c] = self.sc.Table(tuple(r[:6] + (small if snow else 0, wide) for r in t.rows), t.road, 1)
        return out

    def field_of(self, small, wide):
        rows = tuple((h, 8, 3, 8, 3, 0, small, wide) for h in (0, 150, 300))
        return {(i, j): self.sc.Table(rows, self.sc.NO_ROAD, 0) for i in range(714, 727) for j in range(118, 131)}

    def weather(self, cells):
        """The field is cells from now on, as snow.Service publishes a change: the provider first, then snow_changed."""
        old, self.field = self.field, self.sc.Field(0.25, cells=cells)
        self.sc.set_provider(lambda *_: self.field)
        if old is not None:
            self.S.snow_changed(self.srv, fields=(old, self.field))

    def spec(self, key):
        if len(key) == 3:
            return self.S.base_snow(self.srv, self.anchor, key[1], key[2])
        return self.S.far_snow(self.srv, self.anchor, *self.tile[key])

    def render(self, key):
        """The texture of far tile key (anchor, name) or the photo of block key made now and shown."""
        if len(key) == 3:
            self.send({"type": "terrain_refresh", "anchorId": key[0], **self.terrain_msg(key, self.block(key))})
            self.drawn[key] = self.made[self.srv.hm[key]["base"]]
            return
        srv, snow = self.srv, self.spec(key)
        self.n += 1
        tile, px = self.tile[key]
        srv.tiles[key] = SimpleNamespace(material="m", texture=f"t{self.n}.dds", stale=False, tile=tile, tex_px=px,
                                         retex_repeat=0, snow_drawn=self.sc.drawn(snow))
        self.drawn[key] = snow

    def terrain_msg(self, key, info):
        """Connection.terrain_msg, of which the photo alone counts here: the native one notes it (terrain_message)."""
        self.srv.note_base(key, info["base"])
        return {"cx": key[1], "cy": key[2], "base": info["base"]}

    def paint(self, key, name=None, naip=()):
        """A photo of block key written (its thread): its file, its marks by the key alone, its facts. -> its name"""
        srv, gen0, snow = self.srv, getattr(self.srv, "snow_gen", 0), self.spec(key)
        self.n += 1
        name = name or f"base{self.n}"
        self.made[name] = snow
        srv.base_pending[key] = frozenset(naip)
        (srv.base_stale.add if naip else srv.base_stale.discard)(key)
        self.S._base_snow_note(srv, name, gen0, self.sc.drawn(snow))
        return name

    def refresh(self, key, at=None, fails=None, park=False):
        """The real Connection.base_refresh of block key, listed. at: called while it is rendered, after its photo is
        written, before it is sent. fails: it raises, "early" (nothing rendered) or "late" (rendered, not sent). park: it
        has a revisit key and stops where it keeps the photo there, on the entry and not sent; -> what ends it."""
        import asyncio
        srv, E, tasks, raised = self.srv, self.earthd, [], []
        committed, sent = getattr(srv, "hm_committed", []), getattr(srv, "hm_sent", [])

        def elsewhere(*_a, **_k):
            if fails == "early":
                raise RuntimeError("no render")
            name = self.paint(key)
            if at is not None:
                at()
            if fails == "late":
                raise RuntimeError("not kept")
            return name
        srv.hm_committed, srv.hm_sent = [key], [key]
        srv.base_rev, srv.base_skipped, srv.base_backoff, srv.imagery = itertools.count(1), set(), {}, object()
        srv.photo_pool, srv.block_pools, srv.hm_pool = object(), None, None
        srv._base_from_revisit = lambda *a, **k: (None, None)
        srv.base_revisit_key = lambda *a, **k: "bk" if park else None
        srv._base_keep = self.PARK
        srv._base_elsewhere, srv.base_name = elsewhere, lambda key: "hm_base"
        conn = SimpleNamespace(s=srv, base_busy=False, send=self.send, spawn=tasks.append, loop=SimpleNamespace(
            run_in_executor=self.now))
        self.assertTrue(self.listed(key))
        srv.hm[key].pop("baseRetryAt", None)
        with mock.patch.object(E.fast._ef, "photo_refresh_key", lambda *a: key if key in srv.base_stale else None, create=True), \
                mock.patch.object(E.fast, "require", lambda *a: None), mock.patch.object(
                    E.log, "exception", lambda *_a: raised.append(sys.exc_info()[1])):
            E.Connection.base_refresh(conn, 1)
            self.assertEqual(len(tasks), 1)
            # (its steps end at once: driven to its end here, also inside the loop of a swap)
            def end():
                with self.assertRaises(StopIteration):
                    tasks[0].send(None)
            tasks[0].send(None) if park else end()
        self.assertEqual([str(e) for e in raised], {None: [], "early": ["no render"], "late": ["not kept"]}[fails])
        srv.hm_committed, srv.hm_sent = committed, sent
        return end

    @staticmethod
    def PARK(*_a, **_k):
        raise AssertionError("parked: never run")

    @staticmethod
    async def now(_pool, fn, *a):
        if getattr(fn, "func", fn) is DrawnFromTest.PARK:
            await asyncio.sleep(0)      # (a bare yield)
            return None
        return fn(*a)

    def late_photo(self, key, name=None, **expected):
        """The real Server._base_later: block key's photo done after the block was sent without it."""
        f = Future()
        f.set_result((name or self.paint(key), [], 0.0))
        self.S._base_later(self.srv, key, f, **expected)

    def block(self, key, photo=None, fails=False, no_photo=False, naip=(), done=None):
        """Block key built: its photo (its thread: _base_photo, _base_kept take the block off the list by key), then its
        entry (_hm_done), or it fails after the photo. photo: called between the two. no_photo: it is late, the block
        comes without; naip: its imagery still to come; done: called once its entry is in hm."""
        srv = self.srv
        name = None if no_photo else self.paint(key, naip=naip)
        self.n += 1
        n = name or f"block{self.n}"
        if photo is not None:
            photo()
        if fails:
            raise RuntimeError("no block")
        info = {"base": name, "heightmap": n + ".png", "ter": n + ".ter", "zoom": 0, "seconds": 0.0, "zBase": 0.0,
                "maxHeight": 1.0, "q": 1.0}
        built = Future()
        built.set_result(info)
        self.S._hm_done(srv, key, built)
        if done is not None:
            done()
        return info

    def swap(self, key, how, out=None, photo=None, begun=None, staged=None, heard=None, late=None, **made):
        """The real Connection.stale_swap of block key, shown from the older version. how: "committed", "same" (it came
        out the same), "refused" (the mod's ok false), "failed" (no block, its photo done), "late" (done after the
        build's time) or "late failed". Called on the way, each once: out (the shown block's entry out of hm, before the
        new photo), photo (the new photo done, its entry not in hm yet), begun (all built, the old entry back in hm),
        staged (the new block sent after it), heard (the mod has committed, the server not heard of it yet),late (the
        swap given up, the build still going). made: of the new block (block's no_photo, naip, done)."""
        import asyncio
        srv, anchor, S = self.srv, self.anchor, self.S
        old = srv.hm[key]
        old["stale"] = "old"
        anchor.stale, anchor.stale_fresh, anchor.swap_gate = ({"id": "old"},), set(), None
        loop = asyncio.new_event_loop()
        hold, tasks = asyncio.Event(), []
        wrong = []

        def call(fn):       # (a check that fails in it is the test's, not a swap given up)
            try:
                return fn() if fn is not None else None
            except AssertionError as e:
                wrong.append(e)
                raise

        class Inline:
            def submit(self, fn, *a):
                f = Future()
                f.set_result(fn(*a))
                return f

        async def terrain(_anchor, cx, cy, lane=None):
            tasks.append(asyncio.current_task())
            self.assertNotIn(key, srv.hm)
            call(out)
            if how.startswith("late"):
                await hold.wait()
            return self.block(key, lambda: call(photo), how.endswith("failed"),
                              **dict(made, done=lambda: call(made.get("done"))))

        async def wait_for(aw, timeout):
            if how.startswith("late") and not hold.is_set():
                for _ in range(5):
                    await asyncio.sleep(0)
                raise asyncio.TimeoutError
            return await aw

        def answer():
            self.commit(how != "refused")
            call(heard)
            conn.swap_done.set_result(how != "refused")

        def send(m):
            self.send(m)
            if m["type"] == "terrain_refresh":
                call(lambda: self.shows((how, "staged")))
                call(staged)
                call(lambda: self.shows((how, "sent while staged")))
            elif m["type"] == "swap_begin":
                call(begun)
            elif m["type"] == "swap_end":
                loop.call_soon(answer)
        srv.ui_pool, srv.out_dir, srv.terrain = Inline(), "/nowhere", terrain
        srv.hm_committed, srv.hm_sent = [k for k in srv.hm if k != key] + [key], [key]
        srv.is_abandoned, srv.remove_off_loop, srv.retire_terrain = (lambda aid: False), list, list
        conn = SimpleNamespace(s=srv, roads=SimpleNamespace(), active=1, closing=False, send=send, loop=loop,
                               veg=None, signs=SimpleNamespace(refresh=lambda: None), terrain_msg=self.terrain_msg,
                               rim_skirt=False, SWAP_BUILD_S=5.0, SWAP_COMMIT_S=5.0,
                               _block_digest=lambda info: how == "same" or info["ter"])

        async def run():
            ok = await self.earthd.Connection.stale_swap(conn, anchor, {"id": "old"}, 0.0)
            if how.startswith("late"):
                self.assertIs(srv.hm[key], old)
                call(late)
                hold.set()
                await asyncio.gather(*tasks, return_exceptions=True)
                await asyncio.sleep(0)
            return ok
        try:
            with mock.patch.object(asyncio, "wait_for", wait_for), self.assertLogs("earthd", "INFO"):
                ok = loop.run_until_complete(run())
        finally:
            loop.close()
        if wrong:
            raise wrong[0]
        self.assertEqual(ok, how in ("committed", "same"))
        self.assertEqual(srv.hm[key]["ter"] == old["ter"], how != "committed", "the block the mod shows")
        if heard is None:           # (else the server cannot know which of two photos is shown)
            self.shows(how)
        if key in self.mod:
            self.drawn[key] = self.made[self.mod[key]]

    def listed(self, key):
        if len(key) == 3:               # (as base_refresh reads the list)
            self.S._base_owe(self.srv, [key])
            return key in self.srv.base_stale
        return self.srv.tiles[key].stale

    def marked(self, key):
        if len(key) == 3:
            return self.srv.photo_shown[key].drawn.short
        return self.srv.tiles[key].snow_drawn.short

    def look(self):
        """Server.snow_short_probe, its wait over; the keys it listed."""
        before = {k for k in self.drawn if self.listed(k)}
        self.srv._snow_probe_at = 0.0
        self.S.snow_short_probe(self.srv)
        return {k for k in self.drawn if self.listed(k)} - before

    def whole(self, key):
        down, self.down = self.down, set()
        try:
            return self.spec(key)
        finally:
            self.down = down

    def check(self, why, looked=False):
        for key, drawn in self.drawn.items():
            now = self.spec(key)
            if drawn.short:
                self.assertTrue(self.listed(key) or self.marked(key), (why, key, "drawn short, on no list"))
                if looked and not now.short:
                    self.assertTrue(self.listed(key), (why, key, "its part is back and looked at: not listed"))
                continue
            if now.short:       # (drawn whole: against the whole spec of now)
                now = self.whole(key)
            if tuple(now.sig) != tuple(drawn.sig):
                self.assertTrue(self.listed(key), (why, key, "would be drawn from another spec, not listed"))

    # -- the review's case
    def test_a_sibling_read_whole_hides_no_repaint(self):
        """The review of a404723ac: piece a drawn with the shard east of it failed (its pond counts as wide by the missing
        part: open); the shard back, its sibling b drawn whole (no wide lake in their square); then the wide lakes' share
        alone goes from 0 to 8. Drawn afresh a is white: it is listed, by the change and, without one, by the look."""
        ice = lambda small, wide: {(i, j): self.sc.Table(tuple((h, 8, 3, 8, 3, 0, small, wide) for h in (0, 150, 300)),
                                                         self.sc.NO_ROAD, 0) for i in range(714, 727) for j in range(118, 131)}
        for change in (True, False):
            with self.subTest(change=change):
                self.srv.tiles.clear()
                self.drawn.clear()
                self.field = None
                self.weather(ice(8, 0))
                self.down = {"east"}
                self.render((1, "a"))
                self.assertTrue(self.drawn[(1, "a")].short)
                self.down = set()
                self.render((1, "b"))
                self.assertFalse(self.drawn[(1, "b")].short)
                if change:
                    self.weather(ice(8, 8))
                    self.assertTrue(self.srv.tiles[(1, "a")].stale, "the wide ice came: a is drawn again")
                else:
                    self.assertEqual(self.look(), {(1, "a")}, "the shard is back: a is drawn again, b is not")
                self.check("the review's case", looked=not change)

    def test_no_repaint_while_the_part_stays_away(self):
        """A texture drawn short is not drawn again for as long as its part cannot be read, however often it is looked at;
        once it can, once."""
        import random
        self.weather(self.cells(random.Random(1)))
        self.down = {"east"}
        keys = [(1, k) for k, *_ in self.FAR] + list(self.BLOCKS)
        for key in keys:
            self.render(key)
        short = {k for k in keys if self.drawn[k].short}
        self.assertTrue(short and {(1, "a"), (1, "b"), self.BLOCKS[0]} <= short, short)
        for _ in range(50):
            self.assertEqual(self.look(), set())
        self.assertEqual(self.asked, [])
        self.check("away")
        self.down = set()
        self.assertEqual(self.look(), short)
        self.check("back", looked=True)
        for key in short:
            self.render(key)
        self.assertEqual((self.look(), [k for k in keys if self.listed(k) or self.marked(k)]), (set(), []))

    # -- a version swap (Connection.stale_swap)
    HOW = ("committed", "same", "refused", "failed", "late", "late failed")

    def begin(self, field, down=()):
        """Everything anew: block BLOCKS[0] shown, drawn under `field` with the parts `down` of the pack away."""
        srv, key = self.srv, self.BLOCKS[0]
        srv.hm.clear(), srv.base_stale.clear(), srv.base_stale.marks.clear(), srv.base_pending.clear()
        srv.photo_shown.clear(), srv.base_snow_gens.clear(), self.mod.clear()
        self.drawn.clear()
        self.field, self.down = None, set()
        self.weather(self.field_of(*field))
        self.down = set(down)
        self.render(key)
        self.assertEqual((self.drawn[key].short, self.listed(key)), (bool(down), False))
        return key

    def away(self, *down):
        self.down = set(down)

    def settled(self, key, listed):
        """Block key after a swap is listed or not; and all that is still to come: one paint where it is listed or its
        part is back, then none."""
        self.assertEqual(self.listed(key), listed)
        self.check("after the swap")
        short, self.down = self.drawn[key].short, {"east"}
        self.assertEqual(self.look(), set(), "the part is away: nothing to draw")
        self.down = set()
        self.assertEqual(self.look(), {key} if short and not listed else set())
        self.check("the part is back", looked=True)
        if self.listed(key):
            self.render(key)
        self.assertEqual((self.look(), self.listed(key), self.marked(key)), (set(), False, False))

    def test_a_swap_keeps_each_photos_own_record(self):
        """Candidate drawn short over an old photo drawn whole, and the reverse, however the swap ends, the old photo on
        the list or not: the shown photo keeps its own record and its own place on the list."""
        for old_short in (False, True):
            for new_short in (False, True):
                for why in (None, "pending", "snow"):
                    for how in self.HOW:
                        with self.subTest(how, old_short=old_short, new_short=new_short, listed=why):
                            key = self.begin((0, 0), ("east",) if old_short else ())
                            if why == "pending":
                                self.srv.base_pending[key] = frozenset({"naip"})
                                self.srv.base_stale.add(key)
                            elif why == "snow":
                                self.weather(self.field_of(8, 0))
                                self.assertTrue(self.listed(key))
                            self.swap(key, how, out=lambda: self.away(*(("east",) if new_short else ())))
                            old = how != "committed"
                            self.assertEqual(self.marked(key), old_short if old else new_short)
                            self.settled(key, old and why == "snow")    # (imagery: by the key alone, tq 886)

    def test_a_swap_drops_the_other_photos_mark(self):
        """The candidate's mark (the wide lakes' ice came while it was made: drawn short it reads it, the old one does not)
        is gone after a swap given up. The old one's, come while the new one was staged, stays after a commit, by the key
        alone: one paint more, then none."""
        wide = lambda: self.weather(self.field_of(8, 8))
        for how in self.HOW:
            with self.subTest("the candidate's", how=how):
                key = self.begin((8, 0))
                self.swap(key, how, out=lambda: self.away("east"), photo=wide)
                self.settled(key, how == "committed")
        for how in ("committed", "same", "refused"):
            with self.subTest("the old one's, by a change", how=how):
                key = self.begin((8, 0), ("east",))
                self.swap(key, how, out=self.away, staged=wide)
                if how == "same":       # (nothing staged: the change comes after)
                    wide()
                self.settled(key, True)
        key = self.begin((8, 0), ("east",))
        self.swap(key, "committed", out=self.away, staged=lambda: self.assertEqual(self.look(), {key}))
        self.settled(key, True)

    def test_a_change_during_a_swap_is_not_missed(self):
        """The snow changes while the shown block's entry is out of hm (snow_changed walks hm), or while the new one is:
        the photo shown after the swap is listed when it was drawn before the change."""
        snow = lambda: self.weather(self.field_of(8, 0))
        for how in self.HOW:
            for when in ("out", "photo", "staged", "late"):
                if when == "staged" and how not in ("committed", "refused") or when == "late" and not how.startswith("late"):
                    continue
                with self.subTest(how, when=when):
                    key = self.begin((0, 0))
                    self.swap(key, how, **{when: snow})
                    self.settled(key, how != "committed" or when != "out")

    def test_a_refresh_lost_to_a_swap_is_asked_for_again(self):
        """The shown photo was listed by a change, and base_refresh's render of it was done (it took the block off the list)
        when the swap took the entry out of hm: its photo reaches no entry. The old photo is listed again."""
        for how in self.HOW:
            with self.subTest(how):
                key = self.begin((0, 0))
                self.weather(self.field_of(8, 0))
                self.srv.base_stale.discard(key)
                self.swap(key, how)
                self.settled(key, how != "committed")

    def test_a_swap_lists_no_old_photo_for_its_age(self):
        """Changes that did not touch the photo, more of them than are kept (SNOW_HIST_MAX), before the swap: not listed."""
        with mock.patch.object(self.earthd, "SNOW_HIST_MAX", 3):
            for how in self.HOW:
                with self.subTest(how):
                    key = self.begin((8, 0))
                    for wide in (8, 0) * 4:
                        self.weather(self.field_of(8, wide))
                    self.assertFalse(self.listed(key))
                    self.swap(key, how)
                    self.settled(key, False)

    def test_a_refresh_that_fails_is_asked_for_again(self):
        """base_refresh takes a block off the list when it fails: its photo is owed another still, so it is listed again
        where the list is read (_base_owe), with no other look."""
        key = self.begin((8, 0), ("east",))
        self.down = set()
        self.assertEqual(self.look(), {key})
        for _ in range(3):
            self.assertEqual(self.look(), set(), "listed once")
            self.srv.base_stale.discard(key)
            self.assertTrue(self.listed(key))
        self.down = {"east"}
        for _ in range(20):
            self.assertEqual(self.look(), set())

    # -- what is not drawn again
    # -- photos sent on their own (block_base) round a swap
    def test_a_refresh_during_a_swap_keeps_its_own_record(self):
        """The review of 44c64bd74: a whole photo (it reads no wide lake) is listed for its imagery; its refresh is drawn
        without the eastern part and sent while the version swap builds or holds the new block. Given up, the mod shows the
        refresh: the wide lakes' ice, or the part back, lists it. Committed, it shows the new block's."""
        def refresh(how):
            self.away("east")
            self.srv.base_stale.add(key)
            self.refresh(key)
            sent.append(self.mod[key])
            self.away()
        for how, when in (("refused", "done"), ("refused", "staged"), ("same", "done"), ("late", "done"), ("late", "late"),
                          ("late failed", "late"), ("committed", "done"), ("committed", "staged")):
            for change in (True, False):
                with self.subTest(how, when=when, change=change):
                    key, sent = self.begin((8, 0)), []
                    self.swap(key, how, **{when: lambda: refresh(how)})
                    if (how, when) == ("committed", "staged"):      # (the new block's own; its mark may have gone with
                        self.assertNotEqual(self.mod[key], sent[0])     # the refresh's: once more)
                        self.settled(key, True)
                        continue
                    self.assertEqual(self.mod[key], sent[0])    # (published before it: the new block's message has it too)
                    self.assertEqual((self.marked(key), self.listed(key)), (True, False))
                    if change:
                        self.weather(self.field_of(8, 8))
                    else:
                        self.assertEqual(self.look(), {key})
                    self.assertTrue(self.listed(key))
                    self.check("the refresh is shown")

    def test_a_committed_block_gets_its_own_photo_and_mark_back(self):
        """tq 886: the new block's photo came late, during the swap (its entry not there to take the name), or a refresh of
        the older block's took the new one's imagery mark off the list: after the commit the block is listed, once."""
        def refresh():
            self.assertIn(key, self.srv.base_stale)
            self.refresh(key)
            self.assertNotIn(key, self.srv.base_stale)
        for what, made in ((lambda: self.late_photo(key), {"no_photo": True}), (refresh, {"naip": ("naip",)})):
            with self.subTest(**made):
                key = self.begin((8, 0))
                self.swap(key, "committed", staged=what, **made)
                self.assertTrue(self.listed(key))
                self.refresh(key)
                self.shows()
                self.assertEqual(self.srv.hm[key]["base"], self.mod[key])
                self.assertFalse(self.listed(key))
        # (nothing sent meanwhile: its own mark stays as its photo set it, and none is made up)
        for naip in ((), ("naip",)):
            key = self.begin((8, 0))
            self.swap(key, "committed", naip=naip)
            self.assertEqual(self.listed(key), bool(naip))

    def test_a_failed_builds_late_photo_takes_no_mark_away(self):
        """A swap's build fails before its own photo is done: that photo, done later and never sent, takes the block off
        the list by its key. The shown one is owed another for its snow still: listed where the list is read."""
        for how in ("failed", "late failed"):
            with self.subTest(how):
                key = self.begin((0, 0))
                self.weather(self.field_of(8, 0))
                self.swap(key, how)
                self.paint(key)
                self.assertNotIn(key, self.srv.base_stale)
                self.settled(key, True)

    def test_a_file_made_again_under_its_name(self):
        """A block not in use yet is built again under the same photo name (base_name without a revision): the mod reads
        the file at its commit, the record takes the new file's facts, and is judged by its snow's generation."""
        key = self.begin((0, 0))
        name, srv = self.mod[key], self.srv
        gen0, before = srv.snow_gen if hasattr(srv, "snow_gen") else 0, self.spec(key)
        self.weather(self.field_of(8, 0))
        self.assertTrue(self.listed(key))
        self.paint(key, name)
        self.assertFalse(self.listed(key), "the new file has the snow")
        self.shows()
        # (and one whose spec was made before the change)
        self.made[name] = before
        srv.base_stale.discard(key)
        self.S._base_snow_note(srv, name, gen0, self.sc.drawn(before))
        self.shows()
        self.assertTrue(self.listed(key), "drawn before the change")

    def test_a_refresh_that_raises_leaves_it_owed(self):
        """The real base_refresh, failing before or after its photo is drawn: nothing sent, listed still, and it waits."""
        for fails in ("early", "late"):
            with self.subTest(fails):
                key = self.begin((0, 0))
                self.weather(self.field_of(8, 0))
                shown = self.mod[key]
                self.refresh(key, fails=fails)
                self.assertEqual(self.mod[key], shown)
                self.shows()
                self.assertGreater(self.srv.hm[key].get("baseRetryAt", 0.0), self.earthd._base_clock())
                self.settled(key, True)

    def test_an_ice_change_draws_only_what_reads_it(self):
        """The ice alone changes (each day at midnight UTC): of the coarse textures without a water mask those with a lake are
        listed, the dry ones are not; one with a mask but no wide lake not for the wide lakes' ice. A render under way is
        judged the same when it is in (_snow_since, _snow_block_since). The blocks' photos (1, 2) are read as a's texture."""
        far = [(1, k) for k, *_ in self.FAR]
        blocks = dict(zip("12", self.BLOCKS))
        for name, share, small, wide in (("dry", 40, "abc", ""), ("ponds", 180, "abcdef", ""),
                                         ("a wide lake", 250, "abcdef", "abcdef")):
            self.share = lambda la, lo, share=share: np.full(np.broadcast(la, lo).shape, share)
            for ice, want in (((0, 0, 8, 0), small), ((8, 0, 8, 8), wide)):
                with self.subTest(name, ice=ice):
                    self.field = None
                    self.weather(self.field_of(*ice[:2]))
                    for key in far + list(self.BLOCKS):
                        self.render(key)
                    gen0 = self.srv.snow_gen if hasattr(self.srv, "snow_gen") else 0
                    self.weather(self.field_of(*ice[2:]))
                    self.assertEqual("".join(k for a, k in far if self.listed((a, k))), want)
                    self.assertEqual("".join(k for a, k in far if self.S._snow_since(
                        self.srv, gen0, (a, k), self.srv.tiles[(a, k)])), want)
                    for k, key in blocks.items():
                        self.assertEqual(self.listed(key), "a" in want, k)
                        self.assertEqual(self.S._snow_block_since(self.srv, gen0, key, self.srv.photo_shown[key].drawn),
                                         "a" in want, k)
                    self.check((name, ice))

    def test_a_dry_texture_keeps_its_record_without_ice(self):
        """Drawn on a day with no ice at all, a dry texture is still one that reads none: tomorrow's does not list it."""
        self.share = lambda la, lo: np.full(np.broadcast(la, lo).shape, 40)
        self.weather(self.field_of(0, 0))
        self.render((1, "d"))
        self.assertEqual(self.srv.tiles[(1, "d")].snow_drawn, (False, False, False))
        self.weather(self.field_of(8, 8))
        self.assertFalse(self.listed((1, "d")))
        self.check("no ice, then ice")

    def test_a_short_drawn_texture_counts_all_ice(self):
        """Over dry ground, but drawn with a part of the pack missing: any lake can be in it, any ice draws it again."""
        self.share = lambda la, lo: np.full(np.broadcast(la, lo).shape, 40)
        for ice in ((8, 0), (0, 8)):
            with self.subTest(ice=ice):
                self.down, self.field = set(), None
                self.weather(self.field_of(0, 0))
                self.render((1, "f"))
                self.down = {"east"}
                self.render((1, "d"))
                self.assertEqual(self.srv.tiles[(1, "d")].snow_drawn, (True, True, True))
                self.weather(self.field_of(*ice))
                self.assertTrue(self.listed((1, "d")))
                self.check("short")

    def test_one_table_everywhere(self):
        """A field of one S1 table everywhere is judged per texture as well: some read its lakes' ice, some do not. The W2
        tables' ice is in every texture's key, whatever its lakes (uniform_changes: one answer), and the presets are W2."""
        sc = self.sc
        one = lambda *ice: sc.Field(0.25, uniform=self.field_of(*ice)[(720, 124)])
        self.assertIsNone(sc.uniform_changes(one(0, 0), one(8, 8)))
        self.assertIsNone(sc.uniform_changes(None, one(8, 8)))
        self.assertFalse([k for k, t in sc.PRESETS.items() if sc._is_s1(t)])
        w2 = lambda ice: sc.Field(0.25, uniform=sc.Table(((0, 8, 3, 0), (300, 8, 3, 0)), sc.NO_ROAD, ice))
        self.assertEqual(sc.uniform_changes(w2(0), w2(8)), (True, True))
        self.assertEqual(sc.uniform_changes(w2(8), w2(8)), (False, False))
        for old, new, want in ((one(0, 0), one(8, 8), ""), (w2(0), w2(8), "df")):
            for share in (40, 250):
                with self.subTest(want=want, share=share):
                    self.share = lambda la, lo: np.full(np.broadcast(la, lo).shape, share)
                    self.field = old
                    sc.set_provider(lambda *_: self.field)
                    for key in ((1, "d"), (1, "f")):
                        self.render(key)
                    self.field = new
                    self.S.snow_changed(self.srv, fields=(old, new))
                    self.assertEqual("".join(k for k in "df" if self.listed((1, k))), want if share == 40 else "df")
                    self.check("one table")

    # -- the look's own reads
    def test_a_look_that_fails_again_spoils_no_build(self):
        """The probe reads the packs in a worker thread: a part that still fails is a fault (winterpacks: revisit.fault),
        and one said in a thread without a build scope is every running build's, whose texture would not be kept."""
        import threading

        import revisit
        self.weather(self.field_of(8, 8))
        self.down = {"east"}
        self.render((1, "a"))
        self.render(self.BLOCKS[0])
        packs, asked = self.sc._packs, []
        read = packs.water_grid

        def grid(*box):
            asked.append(threading.current_thread().name)
            revisit.fault()
            return read(*box)
        packs.water_grid = grid

        def run(_pool, fn, *a):
            f = Future()
            t = threading.Thread(target=lambda: f.set_result(fn(*a)), name="look")
            t.start()
            t.join()
            return f
        self.srv.loop.run_in_executor = run
        with revisit.scope() as build:
            self.assertEqual(self.look(), set())
        self.assertEqual(set(asked), {"look"})
        self.assertGreaterEqual(len(asked), 2)
        self.assertTrue(revisit.saveable(build), build.why_not())
        self.assertTrue(self.marked((1, "a")) and self.marked(self.BLOCKS[0]))

    # -- any order
    def test_any_order_of_failures_renders_and_changes(self):
        """Random sequences of pack parts failing and coming back, renders (of siblings, of what is listed, of anything),
        changes of the lakes' and the snow's shares, looks, and version swaps of a block that end in any way, with or
        without a change on the way: after each step the invariant holds for every shown texture, nothing is listed for
        less, and a look lists only what can be drawn whole now."""
        import random
        shares = {"ponds that are wide by a missing part": lambda la, lo: np.full(np.broadcast(la, lo).shape, 180),
                  "a wide lake": lambda la, lo: np.full(np.broadcast(la, lo).shape, 250),
                  "a lake in the east": lambda la, lo: np.where(lo > 0.002, 250, 0),
                  "ponds": lambda la, lo: np.where((np.floor(la * 250 + 1e-6) % 8 < 2) & (np.floor(lo * 250 + 1e-6) % 8 < 2), 240, 0),
                  "dry": lambda la, lo: np.full(np.broadcast(la, lo).shape, 40)}
        keys = [(1, k) for k, *_ in self.FAR] + list(self.BLOCKS)
        steps = {"short": 0, "looked": 0, "listed by a change": 0, "listed by a look": 0, "dry left alone": 0,
                 "swapped": 0, "swap given up": 0, "listed by a swap": 0,
                 "refreshed": 0, "refresh failed": 0, "photo during a swap": 0}

        def no_more(why, before):       # (and for no more: what is listed would be another picture)
            for key in keys:
                if self.listed(key) and key not in before and not self.drawn[key].short:
                    self.assertNotEqual(tuple(self.whole(key).sig), tuple(self.drawn[key].sig),
                                        (*why, key, "listed, but its spec is the one it has"))
        for seed in range(96):
            rnd = random.Random(7280 + seed)
            name = rnd.choice(sorted(shares))
            self.share, self.down = shares[name], set()
            self.srv.tiles.clear(), self.srv.hm.clear(), self.srv.base_stale.clear(), self.drawn.clear()
            self.srv.base_pending.clear()
            self.srv.photo_shown.clear(), self.srv.base_snow_gens.clear(), self.mod.clear()
            self.field = None
            self.weather(self.cells(rnd))
            for key in keys:
                if rnd.random() < 0.3:
                    self.down = {rnd.choice(("east", "west", "raises"))}
                self.render(key)
            self.down = set(rnd.sample(("east", "west"), rnd.randrange(3)))
            for n in range(36):
                do, looked = rnd.choice(("fail", "back", "render", "serve", "weather", "weather", "ice", "look",
                                         "swap", "swap", "refresh")), False
                if do == "fail":
                    self.down = self.down | {rnd.choice(("east", "west", "raises"))}
                elif do == "back":
                    self.down = self.down - {rnd.choice(("east", "west", "raises"))} if rnd.random() < 0.6 else set()
                elif do == "render":
                    self.render(rnd.choice(keys))
                elif do == "serve":         # (the repaint queue: what is listed, drawn again)
                    for key in [k for k in keys if self.listed(k)]:
                        self.render(key)
                elif do in ("weather", "ice"):      # (one cell's snow and ice, a few cells', all of the field's; ice alone)
                    before, old = {k for k in keys if self.listed(k)}, self.field
                    self.weather(self.ice(rnd, old.cells) if do == "ice" else
                                 self.cells(rnd, old.cells, rnd.choice((0.01, 0.01, 0.1, 1.0))))
                    steps["listed by a change"] += len({k for k in keys if self.listed(k)} - before)
                    no_more((seed, name, n, do), before)
                    for key in keys:
                        if key not in before and not self.listed(key) and self.drawn[key].lakes == (False, False):
                            box = self.S._snow_tile_box(self.srv, key, self.tile[key][0]) if len(key) == 2 else \
                                self.S._snow_block_box(self.srv, key)
                            steps["dry left alone"] += self.sc.look_changes(old, self.field, box, len(key) == 3)
                elif do == "swap":
                    key, how = rnd.choice(self.BLOCKS), rnd.choice(self.HOW)
                    before = {k for k in keys if self.listed(k)}
                    waited = key in before
                    down = set(rnd.sample(("east", "west"), rnd.choice((0, 0, 1, 2))))
                    steps_at = {"out": lambda: self.away(*down)}
                    when = rnd.choice((None, None, "photo", "staged", "late"))
                    if when is not None:
                        steps_at[when] = lambda: self.weather(self.cells(rnd, self.field.cells, rnd.choice((0.1, 1.0))))
                    act, made = rnd.choice((None, None, "refresh", "late photo")), {}
                    if act is not None:         # (another photo sent on its own on the way)
                        at, was = rnd.choice(("done", "staged", "late")), len(self.sent)

                        def sends(also=steps_at.get(at), act=act, key=key):
                            if act == "late photo":
                                self.late_photo(key)
                            else:
                                self.srv.base_stale.add(key)
                                self.refresh(key, fails=rnd.choice((None, None, "early", "late")))
                            if also is not None:
                                also()
                        steps_at[at], made = sends, {"no_photo": act == "late photo"}
                    self.swap(key, how, **steps_at, **made)
                    if act is not None:
                        before.add(key)
                        steps["photo during a swap"] += len(self.sent) > was
                    elif how == "committed":
                        before.discard(key)
                        if when not in ("photo", "staged"):
                            self.assertFalse(self.listed(key), (seed, name, n, how, when, key, "a second paint"))
                        else:           # (the old photo's mark, by the key alone, stays: one paint more at most)
                            before.add(key)
                    else:
                        self.assertTrue(key not in before or self.listed(key), (seed, name, n, how, when, key, "its place"))
                    no_more((seed, name, n, how, when, act), before)
                    steps["swapped" if how == "committed" else "swap given up"] += 1
                    steps["listed by a swap"] += self.listed(key) and not waited
                elif do == "refresh":       # (one block's photo, as listed for its imagery: sent, or it fails)
                    key, fails = rnd.choice(self.BLOCKS), rnd.choice((None, None, "early", "late"))
                    before = {k for k in keys if self.listed(k)} | {key}
                    self.srv.base_stale.add(key)
                    change = lambda: self.weather(self.cells(rnd, self.field.cells, rnd.choice((0.1, 1.0))))
                    if rnd.random() < 0.5:
                        before = set(keys)
                    self.refresh(key, at=change if len(before) == len(keys) else None, fails=fails)
                    self.drawn[key] = self.made[self.mod[key]]
                    no_more((seed, name, n, do, fails), before)
                    steps["refresh failed" if fails else "refreshed"] += 1
                else:
                    new, looked = self.look(), True
                    for key in new:
                        self.assertFalse(self.spec(key).short, (seed, n, key, "listed by a look, still short"))
                    steps["listed by a look"] += len(new)
                    steps["looked"] += 1
                steps["short"] += sum(s.short for s in self.drawn.values())
                self.shows((seed, name, n, do))
                self.check((seed, name, n, do), looked)
        self.assertTrue(all(v > 20 for v in steps.values()), steps)


class SwapPhotoTest(unittest.TestCase):
    """What a refresh, a late photo and a version swap of one block leave (tq 728): the block's entry names the photo the
    mod shows, or the block is listed, but for the faults dev has (tq 886)."""

    earthd = earthd

    def setUp(self):
        self.m = DrawnFromTest()        # (its model of the server and the mod)
        self.m.setUp()
        self.addCleanup(self.m.doCleanups)

    def shown_again(self, key, name):
        """The block sent again leaves the mod on photo name, which has its imagery."""
        m = self.m
        self.assertEqual((m.srv.hm[key]["base"], m.mod[key]), (name, name))
        m.send({"type": "terrain_refresh", "anchorId": key[0], **m.terrain_msg(key, m.srv.hm[key])})
        m.shows()
        self.assertEqual((m.mod[key], m.srv.base_pending[key], m.listed(key)), (name, frozenset(), False))

    def begin(self):
        """A block shown whose photo lacks imagery, listed."""
        key = self.m.begin((8, 0))
        self.lacks_imagery(key)
        return key

    def lacks_imagery(self, key):
        self.m.srv.base_pending[key] = frozenset(("naip",))
        self.m.srv.base_stale.add(key)

    def test_a_refresh_that_ends_after_a_swap_that_changed_nothing(self):
        """The new block's photo comes late, without its imagery, and is sent; the refresh with all of it is on the entry
        and being kept when the swap ends, the block the same; then it is sent."""
        m, key, on_entry = self.m, self.begin(), []

        def both():
            m.late_photo(key, m.paint(key, naip=("naip",)))
            on_entry.append((m.refresh(key, park=True), m.srv.hm[key]["base"]))
        m.swap(key, "same", begun=both, no_photo=True)
        (end, name), = on_entry
        self.assertNotEqual(m.mod[key], name)
        end()
        self.shown_again(key, name)

    def test_a_photo_for_the_new_block_alone_that_ends_within_its_swap(self):
        """A late photo that waits for its own block (batch 7: _base_later's expected), done while the older entry is back in
        hm: it is dropped, and its render has taken the block off the list. The block goes in with its stand-in, which has
        today's snow and owes nothing for it: it is listed all the same."""
        m, key, new = self.m, self.m.begin((0, 0)), []
        m.weather(m.field_of(8, 0))

        def built():
            info = m.srv.hm[key]
            new.append(info)
            info["base"] = quick = m.paint(key)
            m.srv.quick_base_name = lambda _key: quick

        def staged():
            name = m.paint(key)
            m.late_photo(key, name, expected=new[0])
            self.assertNotEqual(m.mod[key], name, "not on the older block")
            self.assertNotIn(key, m.srv.base_stale)
        m.swap(key, "committed", staged=staged, no_photo=True, done=built)
        self.assertIs(m.srv.hm[key], new[0])
        self.assertFalse(m.srv.photo_shown[key].owed)
        self.assertEqual(m.later, [], "nothing that could come after a newer photo")
        self.assertIn(key, m.srv.base_stale)
        m.refresh(key)
        self.shown_again(key, m.srv.hm[key]["base"])

    def test_a_late_photo_while_a_refresh_is_kept_after_a_swap_given_up(self):
        m, key = self.m, self.begin()
        m.swap(key, "refused", no_photo=True)
        self.lacks_imagery(key)
        end = m.refresh(key, park=True)
        name = m.srv.hm[key]["base"]
        m.late_photo(key)
        self.assertNotEqual(m.mod[key], name)
        end()
        self.shown_again(key, name)

    def test_a_mark_made_while_a_block_is_staged_stays(self):
        """A render thread marks the block for imagery while the new block's message is made; the shown photo's record,
        with what its snow owes, is not the staged photo's business."""
        m, key = self.m, self.m.begin((0, 0))
        m.weather(m.field_of(8, 0))
        rec = m.srv.photo_shown[key]
        self.assertTrue(rec.owed)
        real, seen = m.terrain_msg, []

        def terrain_msg(key, info):
            self.assertNotIn(key, m.srv.base_stale)     # (the new photo's render took it off)
            out = real(key, info)
            m.srv.base_stale.add(key)
            seen.append(key)
            return out

        def staged():
            self.assertIn(key, m.srv.base_stale)
            self.assertIs(m.srv.photo_shown[key], rec)
        m.terrain_msg = terrain_msg
        m.swap(key, "refused", staged=staged)
        self.assertEqual(seen, [key])
        self.assertIn(key, m.srv.base_stale)
        self.assertIs(m.srv.photo_shown[key], rec)
        self.assertTrue(rec.owed)

    def test_a_message_for_the_banks_alone_leaves_the_record(self):
        """The block's rock comes late (banks_later): the mod takes only that from the message for the block in use
        (core.lua: its .ter is loaded already), all of it for one not committed yet."""
        for committed in (True, False):
            with self.subTest(committed=committed):
                m, key = self.m, self.m.begin((8, 0))
                m.swap(key, "same", no_photo=True)
                srv, info, first = m.srv, m.srv.hm[key], m.srv.hm[key]["base"]
                m.away("east")
                m.late_photo(key)           # (a late photo, drawn short: the entry keeps its own)
                late = m.mod[key]
                self.assertNotEqual(late, first)
                self.assertTrue(m.marked(key))
                srv.hm_committed, srv.hm_sent = [key] if committed else [(1, 9.0, 9.0)], [key]
                m.anchor.stale, m.anchor.swap_gate = (), None
                tasks, out = [], []

                def add(info, _dir):
                    info["cutBanks"] = "banks"
                conn = SimpleNamespace(s=srv, active=1, rim_skirt=True, loop=SimpleNamespace(run_in_executor=m.now),
                                       spawn=tasks.append, terrain_msg=m.terrain_msg, send=out.append)
                import cliffsettings
                import cutbanks
                with mock.patch.object(cutbanks, "add", add), \
                        mock.patch.object(cliffsettings, "SETTINGS", SimpleNamespace(projected=True)):
                    self.earthd.Connection.banks_later(conn, key, info)
                    with self.assertRaises(StopIteration):
                        tasks[0].send(None)
                self.assertEqual([msg["base"] for msg in out], [first])
                if not committed:
                    m.send(out[0])
                self.assertEqual(m.mod[key], late if committed else first)
                m.shows()
                m.away()
                self.assertEqual(m.look(), {key} if committed else set())

    def bare(self):
        """A block shown without a photo (its own skipped), listed; its stand-in is made. -> what delivers that"""
        m, key, held = self.m, self.m.begin((0, 0)), []
        srv, loop = m.srv, m.srv.connections[0].loop
        srv.photo_shown.clear(), m.mod.clear(), m.drawn.clear()
        srv.hm[key]["base"] = None
        srv.base_stale.add(key)
        srv.quick_lock, srv.quick_running, srv.quick_made, srv.out_dir = threading.Lock(), {}, {}, "/nowhere"
        srv._quick_once = lambda *a: self.earthd.Server._quick_once(srv, *a)
        srv._far_quick = lambda *_a: m.made.setdefault("quick", m.spec(key)) and "quick"
        with mock.patch.object(loop, "call_soon_threadsafe", held.append):
            self.earthd.Server._quick_later(srv, m.anchor, *key[1:])
        return key, held.pop()

    def snow(self):
        self.m.weather(self.m.field_of(8, 0))

    def test_a_stand_in_sent_after_a_swap_is_judged_for_the_snow(self):
        """The snow changes while the block's entry is out of hm for a swap, before the new block's photo is drawn or after
        it (Codex ice13); that photo is dropped and the stand-in, drawn before, comes: one more paint. None without a change."""
        for how in ("same", "refused"):
            for when in (None, "out", "photo"):
                with self.subTest(how, snow=when):
                    m, (key, deliver) = self.m, self.bare()
                    m.swap(key, how, **({when: self.snow} if when else {}))
                    deliver()
                    self.assertEqual(m.mod, {key: "quick"})
                    self.assertEqual(m.listed(key), when is not None)
                    if when:
                        m.refresh(key)
                        m.shows()
                        self.assertFalse(m.listed(key))

    def test_a_block_published_after_a_snow_change_is_listed(self):
        """The new block's photo took the block off the list; the snow changed before its entry came, and the swap drops it
        unsent: the block, still without a photo, is listed. Not without a change."""
        for how in ("same", "refused"):
            for change in (None, self.snow):
                with self.subTest(how, change=bool(change)):
                    m, (key, _deliver) = self.m, self.bare()
                    m.swap(key, how, photo=change)
                    self.assertEqual((m.mod, m.listed(key)), ({}, bool(change)))

    def test_a_block_with_a_stand_in_is_listed_at_publication_too(self):
        """A stand-in made after the snow changed may show the old snow (its far textures'), its record cannot say so: the
        new block's outdated photo, published late, lists the block, as on dev."""
        m, (key, _deliver) = self.m, self.bare()

        def then():
            self.snow()
            m.refresh(key, fails="early")       # (the change's own mark is gone)
            self.earthd.Server._quick_later(m.srv, m.anchor, *key[1:])
            self.assertEqual((m.mod, m.listed(key)), ({key: "quick"}, False))
        m.swap(key, "late", photo=then, heard=lambda: None)
        self.assertEqual((m.mod, m.listed(key)), ({key: "quick"}, True))

    def test_a_refresh_looks_at_what_is_owed(self):
        """The photo of a swap given up took the block off the list; base_refresh itself puts it back for its snow."""
        for change in (None, self.snow):
            with self.subTest(change=bool(change)):
                m, key, seen = self.m, self.m.begin((0, 0)), []
                if change:
                    change()
                m.swap(key, "refused")
                self.assertNotIn(key, m.srv.base_stale)
                m.srv.base_stale.add("another")         # (an empty list is not looked at)
                m.srv.imagery = object()
                with mock.patch.object(self.earthd.fast, "require", lambda *a: None), mock.patch.object(
                        self.earthd.fast._ef, "photo_refresh_key", lambda *a: seen.append(key in m.srv.base_stale), create=True):
                    self.earthd.Connection.base_refresh(SimpleNamespace(s=m.srv, base_busy=False), 1)
                self.assertEqual(seen, [bool(change)])

    def test_a_block_never_sent_is_listed_for_a_snow_change(self):
        """A block built ahead with a stand-in photo, whose refresh failed and took both marks: a snow change lists it as
        on dev, and its first message leaves it listed."""
        m, key = self.m, self.m.begin((0, 0))
        ahead = m.BLOCKS[1]
        m.srv.hm[ahead] = {"base": "quick", "heightmap": "h.png", "ter": "h.ter"}
        self.assertNotIn(ahead, m.srv.base_stale)
        m.weather(m.field_of(8, 0))
        self.assertNotIn(ahead, m.srv.photo_shown)
        self.assertIn(ahead, m.srv.base_stale)
        m.terrain_msg(ahead, m.srv.hm[ahead])
        self.assertIn(ahead, m.srv.photo_shown)
        self.assertIn(ahead, m.srv.base_stale)

    def test_the_paint_after_a_commit_is_asked_for_until_it_is_sent(self):
        """The mod commits the new block, drawn whole, then takes a refresh drawn short which the server sent before it
        heard of the commit. Which of the two is shown the server cannot know: owed, also when its next paint fails."""
        m, key = self.m, self.m.begin((8, 0))

        def refresh():
            m.away("east")
            self.lacks_imagery(key)
            m.refresh(key)
            m.away()
        m.swap(key, "committed", heard=refresh)
        self.assertTrue(m.sc.drawn(m.made[m.mod[key]]).short)
        for _ in range(3):
            self.assertTrue(m.listed(key))
            m.refresh(key, fails="early")
        self.assertTrue(m.listed(key))
        m.refresh(key)
        m.shows()
        self.assertFalse(m.listed(key))


class DrawnRecordTest(_ServerCase):
    """What a far texture was drawn from is on its record wherever the real server draws one (TileInfo.snow_drawn)."""

    def setUp(self):
        super().setUp()
        off = mock.patch.object(genground, "ON", False)
        off.start()
        self.addCleanup(off.stop)
        self.s, self.a = self.server()
        self.s.dem = test_server.FakeDem()          # (no elevation from the network)
        self.now = None
        self.s.far_snow = lambda anchor, tile, px=None: self.now
        finish = self.s.finish_tile_texture         # (the snow itself is not drawn: its record is asked for)
        self.s.finish_tile_texture = lambda anchor, tile, px, rgb, grid, texture, snow, **k: \
            finish(anchor, tile, px, rgb, grid, texture, None, **k)

    def spec(self, small, wide, short):
        self.now = snowcover.Spec(("snow", f"{small}{wide}{short}"), None, False, short=short, lakes=(small, wide))
        return snowcover.Drawn(small, wide, short)

    CASES = ((False, False, False), (True, False, False), (True, True, False), (True, True, True))

    def test_make_tile(self):
        for case in self.CASES:
            want = self.spec(*case)
            self.assertEqual(self.s._make_tile(self.a, farfield.tile_of("2_1_0")).snow_drawn, want)
        self.now = None
        self.assertIsNone(self.s._make_tile(self.a, farfield.tile_of("2_1_0")).snow_drawn)

    def test_a_kept_far_texture_is_not_short(self):
        """Drawn whole and kept: taken again from the revisit cache, or from its sibling piece, by a tile whose own look at
        the packs failed in a part, it is no short one, and the probe asks for nothing. Rendered then, it is."""
        whole = snowcover.Spec(("snow", "x"), None, False, short=False, lakes=(True, False))
        short = whole._replace(short=True)
        q = farfield.tile_of("2_1_0")
        pieces = [test_rule_k2._piece("2_1_0", i) for i in (0, 1)]
        for first, second in ((q, q), pieces):
            for kept in (True, False):
                with self.subTest(second.key, kept=kept):
                    self.s.piece_parts.clear()
                    self.now = whole
                    self.assertFalse(self.s._make_tile(self.a, first).snow_drawn.short)
                    self.now, drew = short, []
                    render = self.s.render_tile
                    miss = [] if kept else [mock.patch.object(earthd.revisitmod, "load", lambda *a, **k: None)]
                    if not kept:
                        self.s.piece_parts.clear()
                    with mock.patch.object(self.s, "render_tile", lambda *a, **k: drew.append(1) or render(*a, **k)), \
                            miss[0] if miss else contextlib.nullcontext():
                        info = self.s._make_tile(self.a, second)
                    self.assertEqual((bool(drew), info.snow_drawn), (not kept, (True, False, not kept)))
                    # (the part is back: the probe's look)
                    self.now, ck = whole, self.s.far_ck(self.a.id, second.key)
                    self.s.tiles.clear()
                    self.s.tiles[ck], self.s.anchors[self.a.id] = info, self.a
                    asked = []
                    self.s._snow_probe_at = 0.0
                    self.s.loop = SimpleNamespace(is_closed=lambda: False, run_in_executor=self.at_once)
                    with mock.patch.multiple(earthd.Server, far_snow=lambda s, *a: self.now,    # (as the probe calls it)
                                             far_stale=lambda s, ck, *a, **k: asked.append(ck)), \
                            mock.patch.object(snowcover, "ON", True):
                        self.s.snow_short_probe()
                    self.assertEqual(asked, [] if kept else [ck])

    @staticmethod
    def at_once(_pool, fn, *a):
        f = Future()
        f.set_result(fn(*a))
        return f

    def test_a_block_gone_takes_its_photos_record(self):
        """evict_heightmaps, and an anchor's prune: the record and the files' facts go with the block; others' stay."""
        s, aid = self.s, self.a.id
        keys = [(aid, 0.0, 0.0), (aid, 1024.0, 0.0)]
        for key in keys:
            s.hm[key] = {"base": s.base_name(key, 3), "heightmap": "x.png", "ter": "x.ter"}
            s._base_snow_note(s.base_name(key, 3), 0, None)
            s.note_base(key, s.base_name(key, 3))
        s.hm_committed.append(keys[1])
        with mock.patch.object(earthd, "HM_CACHE", 1), mock.patch.object(s, "remove_off_loop", lambda *a, **k: None):
            s.evict_heightmaps()
        self.assertEqual((list(s.photo_shown), list(s.base_snow_gens)), ([keys[1]], [s.base_name(keys[1], 3)]))
        s.hm.clear()
        other = s.new_anchor(LAT, LON + 1.0)
        kept = (other.id, 0.0, 0.0)
        s.hm[kept] = {"base": "b", "heightmap": "y.png", "ter": "y.ter"}
        s.note_base(kept, "b")
        s.hm_committed.clear()
        s.anchors.update({aid: self.a, other.id: other})
        s.prune(other.id)
        self.assertNotIn(aid, s.anchors)
        self.assertEqual((list(s.photo_shown), list(s.base_snow_gens)), ([kept], []))

    def retexture(self, tile, prev):
        for case in self.CASES + (None,):
            want = self.spec(*case) if case else None
            if case is None:
                self.now = None
            rev, got = prev.rev, self.s._retexture(self.a, tile, prev)
            self.assertEqual((got.rev, got.snow_drawn), (rev + 1, want))
            prev = got
        return prev

    def test_retexture_here(self):
        tile = farfield.tile_of("2_1_0")
        prev = self.retexture(tile, self.s._make_tile(self.a, tile))
        # (no photo to be had: the texture it has stays, and what that was drawn from)
        self.spec(True, True, True)
        prev = self.s._retexture(self.a, tile, prev)
        self.spec(False, False, False)
        with mock.patch.object(self.s, "render_tile", side_effect=imagery.ImageryError("offline")):
            got = self.s._retexture(self.a, tile, prev)
        self.assertEqual((got.texture, got.snow_drawn), (prev.texture, (True, True, True)))

    def test_retexture_in_a_far_tile_process(self):
        """The 3D map's: a tile of the anchor's, and a global one."""
        tile = farfield.tile_of("2_1_0")
        prev = self.s._make_tile(self.a, tile)
        x, y = int((LON + 180) / 360 * 2 ** 11), int((1 - np.arcsinh(np.tan(np.radians(LAT))) / np.pi) / 2 * 2 ** 11)
        globe = farfield.GTile(11, x, y, 3, (0, 0, 1, 0, 1, 1, 0, 1), 15000.0)
        self.s.worker_retex = lambda: True
        self.s.far_pool = mock.Mock()
        self.s.far_pool.submit = mock.Mock(side_effect=lambda *a: SimpleNamespace(result=lambda: (None, (77, {}))))
        self.addCleanup(setattr, self.s, "far_pool", None)
        for t, job in ((tile, blockworker.far_tile), (globe, blockworker.far_global_tile)):
            with self.subTest(job.__name__):
                self.s.far_pool.submit.reset_mock()
                self.assertEqual(self.retexture(t, prev).tex_bytes, 77)
                self.assertEqual({c.args[0] for c in self.s.far_pool.submit.call_args_list}, {job})


class NetTickTest(unittest.TestCase):
    def test_the_tick_looks_at_the_short_textures(self):
        """The server's slow tick (earthd.net_log, main_async's) asks snow_short_probe, each time."""
        async def run():
            asked, twice = [], asyncio.Event()

            def probe():
                asked.append(1)
                if len(asked) == 2:
                    twice.set()
            server = SimpleNamespace(host=None, connections=[], degraded=set(), snow_short_probe=probe)
            task = asyncio.create_task(earthd.net_log(server, SimpleNamespace(tick=lambda: None)))
            try:
                await asyncio.wait_for(twice.wait(), 10.0)
            finally:
                task.cancel()
        with mock.patch.object(earthd, "NET_TICK_S", 0.001):
            asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
