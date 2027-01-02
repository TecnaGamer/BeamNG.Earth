"""tq335 (Codex r331b P1-2): BNE_ROADSYS=surface hides a legacy bridge chunk only where the road system draws instead.

- roadsys._deck_faces takes `covered` from the features owning a surviving clipped top triangle (clip_tris_convex's
  source index), not from the kernel's whole output (it builds DECK_KEEP_M past the tile): a feature whose faces all
  clip away, or survive only as parapet strips, keeps its legacy chunk.
- roadsys._deck_read returns None on a provisional (_bnge_fallback) layer: the tile keeps today's decks.
- The fid-less arm (rampmerges' ramp-merge paint) hides a chunk only where the road system draws the same paint
  (roadsys.paint_drawn).

The build_tile tests drive the real roads.build_tile, roadsys._deck_faces and native clip_tris_convex; stubbed are the
legacy chunks (roads._bridge_chunks, built by the real roads._deck_chunks), the map read (roadsys._deck_read) and the
native deck solve (earthfast.roadsys_decks). First test: the repro of branch repro-334-335 (54497b65d), now passing."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import fast  # noqa: E402
import revisit  # noqa: E402
import roads  # noqa: E402
import roadsurf3  # noqa: E402
import roadsys  # noqa: E402
from test_roads import FRAME, flat  # noqa: E402

NATIVE = fast.AVAILABLE and getattr(fast._ef, "VERSION", 0) >= roadsys.SURFACE_KERNEL
PAINT = {"m": "line_white", "tl": 3.0, "p": 30, "ramp_merge": "merge"}     # (rampmerges: roads._chunk keeps the key)


def _pair(x0, x1, y0, y1, z):
    """Two triangles of a flat quad (x0..x1, y0..y1) at height z: (vertices (4, 3), triangles (2, 3))."""
    v = np.array([[x0, y0, z], [x1, y0, z], [x1, y1, z], [x0, y1, z]], np.float64)
    return v, np.array([[0, 1, 2], [0, 2, 3]], np.int64)


def _mark_chunk(x0, x1, y0, y1, z, mat="line_white"):
    """A road-system marking chunk (rs_mark) as _deck_faces makes it: a flat quad of mat."""
    v, t = _pair(x0, x1, y0, y1, z)
    ch = roadsurf3._tri_chunk(v[:, :2], np.zeros((len(v), 2)), t, mat, 10.0, 30, "mark")
    ch.update(fixed=True, deck_z=v[np.unique(t), 2], rs_mark=True)
    return ch


@unittest.skipUnless(NATIVE, "earthfast with roadsys_decks (SURFACE_KERNEL) required")
class DeckHideTest(unittest.TestCase):
    def setUp(self):
        # (counters put back after; no water reader unless a test sets one: an earlier test's closed MapData may
        # still be roadsys.WATER_FN, Codex r335fix-r3)
        for p in (patch.dict(roadsys.DECK_STATS), patch.dict(roadsys.STATS), patch.object(roadsys, "WATER_FN", None)):
            p.start()
            self.addCleanup(p.stop)
        roadsys.clear_memory()
        self.addCleanup(roadsys.clear_memory)
        self.box = roads.tile_bbox(0, 0)
        x0, y0, x1, y1 = self.box
        self.mid = (y0 + y1) / 2
        self.z = 20.

    def _build(self, outside_kind=0, outside_in_tile=False, paint=(), marks=(), read=None, skew=False, cell_fn=None,
               runs=()):
        """build_tile over two bridge features ("outside": legacy chunk ending 3 m inside the tile's west edge, its
        native faces 5 m short of that edge unless outside_in_tile; "inside": across the tile, faces in it) plus the
        fid-less paint polylines; marks: (x0, x1, y0, y1, colour) road-system marking quads; runs: the native parapet
        runs. Returns (legacy chunks by
        fid, fid-less chunks, deck_faces' result)."""
        x0, y0, x1, y1 = self.box
        mid, z = self.mid, self.z
        spec = roads.Spec(8., "paved", True, "primary", False)
        inside_pts = np.array([[x0 + 60., mid + 40., z], [x1 - 60., mid + 40., z]])
        outside_pts = np.array([[x0 - 40., mid - 40., z], [x0 + 3., mid - 40., z]])
        legacy = roads._deck_chunks([("outside|0", spec, outside_pts, 0.), ("inside|0", spec, inside_pts, 0.)], self.box)
        fidless = [roads._chunk(PAINT, 0.35, [list(map(float, p)) for p in pts]) for pts in paint]
        for ch in fidless:
            ch["fixed"] = True
        legacy = legacy + fidless
        decks = {ch.get("fid"): ch for ch in legacy if ch.get("deck") and not ch.get("ctx")}
        self.assertEqual(set(decks), {"outside|0", "inside|0"}, "precondition: a legacy deck chunk per feature")

        def roadsys_decks(segs, quad, ground, lines, cut, boxes, **kw):
            if skew:                    # (the kernel asks for the tile's skews as Preview's does: skew_query)
                seen["skews"] = kw["skew_query"]([list(map(float, self.box))])
            q = np.asarray(quad, np.float64)
            qx0, qx1 = q[:, 0].min(), q[:, 0].max()
            if outside_in_tile:
                vo, to = _pair(qx0 + 5., qx0 + 40., mid - 44., mid - 36., z)
            else:
                vo, to = _pair(qx0 - 40., qx0 - 5., mid - 44., mid - 36., z)
            vi, ti = _pair(qx0 + 60., qx1 - 60., mid + 36., mid + 44., z)
            V = np.vstack((vo, vi))
            T = np.vstack((to, ti + len(vo)))
            K = np.array([outside_kind, outside_kind, 0, 0], np.int64)
            F = np.array([0, 0, 1, 1], np.int64)                # (feats[0] "outside", feats[1] "inside")
            D = np.zeros(len(T), np.float64)
            mv, mt, mc = [], [], []
            for mx0, mx1, my0, my1, colour in marks:
                v, t = _pair(mx0, mx1, my0, my1, z)
                mt.extend((t + sum(len(a) for a in mv)).tolist())
                mv.append(v)
                mc.extend([colour, colour])
            MV = np.vstack(mv) if mv else np.zeros((0, 3), np.float64)
            MT = np.asarray(mt, np.int64).reshape(-1, 3)
            return V, T, K, F, D, ["outside", "inside"], list(runs), MV, MT, np.asarray(mc, np.int64), [], "{}"

        seen = {}
        line = np.array([[x0, mid], [x1, mid]], np.float64)
        bridges = SimpleNamespace(
            cell_fn=cell_fn or (lambda k: None), _ground=lambda xy: np.full(len(xy), 10.),
            parts=lambda cells, pbox, **kw: [("outside|0", spec, line, np.full(2, z), 0.),
                                             ("inside|0", spec, line, np.full(2, z), 0.)])
        real_faces = roadsys.deck_faces

        def deck_faces(*a, **k):
            got = real_faces(*a, **k)
            seen["got"] = got
            return got

        read = read or (lambda *a, **k: (None, [], [], set()))
        with patch.object(roadsys, "SURFACE", True), patch.object(roadsys, "SKEW", skew), \
                patch.object(roadsys, "_deck_read", read), \
                patch.object(fast._ef, "roadsys_decks", roadsys_decks, create=True), \
                patch.object(roadsys, "deck_faces", deck_faces), \
                patch.object(roads, "_bridge_chunks", return_value=legacy):
            roads.build_tile(FRAME, 0, 0, [], flat, bridges=bridges)
        self.seen = seen
        return decks, fidless, seen.get("got")

    def test_clipped_out_feature_keeps_its_legacy_chunk(self):
        """(the repro, flipped) "outside"'s native faces lie wholly outside the exact tile and are clipped away, those
        of "inside" survive: "outside"'s legacy chunk stays drawn, "inside"'s is hidden and its face chunk drawn."""
        x0 = self.box[0]
        decks, _f, got = self._build()
        self.assertIsNotNone(got, "precondition: the road system drew faces in this tile")
        face_chunks, covered = got
        drawn = np.vstack([np.asarray(ch["xy"], np.float64)[:, :2] for ch in face_chunks if ch.get("tri")])
        self.assertTrue((drawn[:, 0] >= x0 - 1e-6).all() and (drawn[:, 1] > self.mid).all(),
                        "precondition: only inside's faces are drawn (outside's were clipped away)")
        self.assertEqual(covered, {"inside"})
        self.assertTrue(decks["inside|0"].get("rs_hide"), "the surviving feature's legacy chunk hidden")
        self.assertFalse(decks["outside|0"].get("rs_hide"), "the clipped-out feature's legacy deck stays drawn")

    def test_parapet_runs_name_their_bridge(self):
        """Every parapet run carries the feature the kernel names for it (all of a tile's runs ride on one chunk without
        a fid of its own): without it BNE_BRIDGE_RAILINGS could not tell a village's bridge and gave St. Ilgen's
        Meiergasse (OSM way 268148236) the guard rail (the user's report, 2026-12-22). None for a run of no feature."""
        x0, _y0, x1, _y1 = self.box
        pts = np.array([[x0 + 70., self.mid, self.z], [x1 - 70., self.mid, self.z]])
        out = np.array([[0., 1.], [0., 1.]])
        _d, _f, got = self._build(runs=[(pts, out, False, 1), (pts, -out, False, 0), (pts, out, False, -1)])
        self.assertIsNotNone(got)
        runs = next(ch["deck_runs"] for ch in got[0] if ch.get("deck_runs"))
        self.assertEqual([r["fid"] for r in runs], ["inside", "outside", None])

    def test_strip_only_feature_is_not_covered(self):
        """A feature surviving in the tile only as parapet base strips (K_STRIP) owns no drawn top: not covered."""
        decks, _f, got = self._build(outside_kind=roadsys.K_STRIP, outside_in_tile=True)
        self.assertIsNotNone(got)
        self.assertTrue(any(ch.get("rs_slab") for ch in got[0]), "precondition: outside's strips survive the clip")
        self.assertEqual(got[1], {"inside"})
        self.assertFalse(decks["outside|0"].get("rs_hide"))
        self.assertTrue(decks["inside|0"].get("rs_hide"))

    def test_surviving_top_still_covers(self):
        """Both features' tops in the tile: both covered, both legacy chunks hidden (unchanged behaviour)."""
        decks, _f, got = self._build(outside_in_tile=True)
        self.assertEqual(got[1], {"inside", "outside"})
        self.assertTrue(decks["inside|0"].get("rs_hide") and decks["outside|0"].get("rs_hide"))

    def test_fidless_paint_hidden_only_where_road_system_paints(self):
        """Two ramp-merge paint chunks on "inside"'s deck: under the first the road system draws a white marking, the
        second lies 2 m beside it. Only the first is hidden; a yellow marking under the second does not count."""
        x0 = self.box[0]
        mid, z = self.mid, self.z
        on = [[x0 + 80., mid + 40., z], [x0 + 120., mid + 40., z]]
        beside = [[x0 + 80., mid + 42., z], [x0 + 120., mid + 42., z]]
        marks = [(x0 + 78., x0 + 122., mid + 39.9, mid + 40.1, 0),     # (white, under "on")
                 (x0 + 78., x0 + 122., mid + 41.9, mid + 42.1, 1)]     # (yellow, under "beside")
        decks, fidless, got = self._build(paint=(on, beside), marks=marks)
        self.assertIsNotNone(got)
        self.assertTrue(any(ch.get("rs_mark") for ch in got[0]), "precondition: the markings drawn")
        self.assertTrue(fidless[0].get("rs_hide"), "paint the road system draws: hidden")
        self.assertFalse(fidless[1].get("rs_hide"), "paint nothing replaces: kept")
        self.assertTrue(decks["inside|0"].get("rs_hide"))

    def test_provisional_layer_keeps_todays_decks(self):
        """_deck_read over a cell whose layer is provisional (_road_layer's _bnge_fallback copy: its read faulted)
        returns None, faults the build and counts short_cell; build_tile then hides nothing. The rest of the read is
        stubbed so that, without the check, it would return a complete read (this test fails on the old code)."""
        def cell_fn(k):
            revisit.fault()                 # (the layer's own read was short: _road_layer marks it _bnge_fallback)
            return SimpleNamespace(ids=[])
        stubs = (patch.object(roadsys, "_cells_for", lambda fn: SimpleNamespace(table=lambda k, layers: {"ids": [], "ll": []})),
                 patch.object(roadsys, "_areas", lambda md, cells, frame: (None, None)),
                 patch.object(roadsys, "_segments", lambda *a, **k: []),
                 patch.object(fast._ef, "roadsys_reads", lambda *a, **k: ([], [], 0, 0.0), create=True))
        for p in stubs:
            p.start()
            self.addCleanup(p.stop)
        real_read = roadsys._deck_read
        layers = {}
        short0 = roadsys.DECK_STATS["short_cell"]
        with revisit.scope() as reads:
            got = real_read(FRAME, cell_fn, self.box, None, self.box, None, layers)
        self.assertIsNone(got)
        self.assertFalse(reads.inputs_complete, "the build is faulted")
        self.assertEqual(roadsys.DECK_STATS["short_cell"] - short0, 1)
        self.assertTrue(layers and all("_bnge_fallback" in vars(v) for v in layers.values()),
                        "precondition: the layer read is provisional")

        with revisit.scope() as reads:
            decks, _f, faces = self._build(read=lambda *a, **k: real_read(FRAME, cell_fn, self.box, None, self.box,
                                                                           None, {}))
        self.assertFalse(reads.inputs_complete, "the tile's build is faulted")
        self.assertIsNone(faces, "no road-system decks from a provisional read")
        self.assertFalse(decks["inside|0"].get("rs_hide") or decks["outside|0"].get("rs_hide"))

    def test_a_tile_knows_the_bridges_of_the_cell_beyond_its_edge(self):
        """Two bridges meet at a node past the tile's edge, one wholly in the next map cell. Both tiles give the road
        system the same deck lines, whatever cells each was handed: it decides at the node from all of them. What stands
        in for a face of no feature comes from the tile's own bridges."""
        x0, _y0, x1, _y1 = self.box
        w = x1 - x0
        own, beyond, empty = (SimpleNamespace(name=n) for n in ("own", "beyond", "empty"))
        spec = roads.Spec(8., "paved", True, "primary", False)
        lines = {"own": ("m|0", [[x1 - 50., self.mid], [x1 + 8., self.mid]]),
                 "beyond": ("a|0", [[x1 + 8., self.mid], [x1 + 14., self.mid]])}

        def parts(cells, pbox, **kw):
            named = [c.name for c in cells if c is not None]
            return [(lines[n][0], spec, np.array(lines[n][1]), np.full(2, self.z), 0.) for n in dict.fromkeys(named)
                    if n in lines]

        def run(box, cells, features=None):
            seen = {}

            def read(frame, cell_fn, _box, style, tile_box=None, features=None, layers=None):
                layers.update(k1=own, k2=beyond, k3=empty)
                return None, [], ["k1", "k2", "k3"], set()

            def kernel(segs, quad, ground, got, cut, boxes, **kw):
                seen["lines"] = sorted((f, np.asarray(p).round(3).tolist()) for f, p in got)
                v, t = _pair(box[0] + 5., box[0] + 9., self.mid - 4., self.mid + 4., self.z)
                none = np.zeros((0, 3))
                return (v, t, np.zeros(2, np.int64), np.array([0, -1], np.int64), np.zeros(2), [lines["own"][0][0]], [],
                        none, none.astype(np.int64), np.zeros(0, np.int64), [], "{}")
            bridges = SimpleNamespace(cell_fn=lambda k: None, _ground=lambda xy: np.full(len(xy), 10.), parts=parts,
                                      depth_of=lambda fid: {"m|0": 1.25, "a|0": 3.5}[fid])
            with patch.object(roadsys, "_deck_read", read), patch.object(fast._ef, "roadsys_decks", kernel, create=True):
                seen["got"] = roadsys._deck_faces(FRAME, box, bridges, cells, "US", None)
            return seen
        west = run(self.box, [own, empty, None])
        east = run((x0 + w, self.box[1], x1 + w, self.box[3]), [own, beyond])
        self.assertEqual([f for f, _p in west["lines"]], ["a", "m"])
        self.assertEqual(west["lines"], east["lines"])
        depths = {round(float(d), 3) for ch in west["got"][0] if ch.get("tri") for d in np.ravel(ch.get("deck_depth", []))}
        self.assertEqual(depths, {1.25}, "the next cell's deeper bridge does not stand in for a face of this tile")
        # (no bridge of its own: nothing read, as before)
        self.assertNotIn("lines", run(self.box, [empty]))
        # (the second read, with the next cell, comes back without the tile's own bridge: today's decks, asked again later)
        whole = parts

        def parts(cells, pbox, **kw):
            got = whole(cells, pbox, **kw)
            return got if beyond not in cells else [g for g in got if g[0] != "m|0"]
        with revisit.scope() as reads:
            short = run(self.box, [own, empty, None])
        self.assertIsNone(short["got"])
        self.assertNotIn("lines", short)
        self.assertFalse(reads.inputs_complete)

    def _skew_build(self, short):
        """build_tile with skews ENABLED (Preview's): the kernel's skew_query reads the cells round the tile through
        the real tile_skews / _ends_from; short: those layers' reads fault (_road_layer: _bnge_fallback copies)."""
        import mapgeom

        def cell_fn(k):
            if short:
                revisit.fault()
            return mapgeom.empty("roads")
        with revisit.scope() as reads:
            got = self._build(skew=True, cell_fn=cell_fn)
        return got, reads

    def test_skew_read_complete_still_hides(self):
        """(control) skews on, complete layers: the skews resolve (none here) and the decks hide as before."""
        (decks, _f, faces), reads = self._skew_build(False)
        self.assertEqual(self.seen.get("skews"), [], "precondition: the skew callback ran on complete layers")
        self.assertTrue(reads.inputs_complete)
        self.assertIsNotNone(faces)
        self.assertTrue(decks["inside|0"].get("rs_hide"))

    def test_provisional_skew_layer_keeps_todays_decks(self):
        """Codex r335fix-r1 P2: skews on, the skew callback's cells provisional: no skews from them, no road-system
        decks for the tile, nothing hidden (the old code took the provisional skews and hid "inside"'s deck)."""
        short0 = roadsys.DECK_STATS["short"]
        (decks, _f, faces), reads = self._skew_build(True)
        self.assertIn("skews", self.seen, "precondition: the skew callback ran")
        self.assertIsNone(self.seen["skews"], "no skews from a provisional layer")
        self.assertFalse(reads.inputs_complete)
        self.assertIsNone(faces)
        self.assertEqual(roadsys.DECK_STATS["short"] - short0, 1)
        self.assertFalse(decks["inside|0"].get("rs_hide") or decks["outside|0"].get("rs_hide"))

    def test_provisional_water_in_skew_solve_keeps_todays_decks(self):
        """Codex r335fix-r2 P2: skews on, road layers complete, but the skew solve's water layer is mapdata's
        provisional stand-in (BNGE_PMT_BASE: a failed tile read, faulted, _bnge_fallback): no road-system decks."""
        import mapgeom
        calls = []

        def water_fn(k):
            calls.append(k)
            revisit.fault()
            w = mapgeom.empty("water")
            w._bnge_fallback = 1.0
            return w
        p = patch.object(roadsys, "WATER_FN", water_fn)
        p.start()
        self.addCleanup(p.stop)
        (decks, _f, faces), reads = self._skew_build(False)
        self.assertTrue(calls, "precondition: the skew solve read the water")
        self.assertFalse(reads.inputs_complete)
        self.assertIsNone(faces)
        self.assertFalse(decks["inside|0"].get("rs_hide") or decks["outside|0"].get("rs_hide"))

    def test_faulted_bridge_inventory_in_skew_solve_keeps_todays_decks(self):
        """Codex r335fix-r2 P2: skews on, road layers complete, a bridge end in the solve, the bridge inventory's
        file not had (nbiskew.table faults, returns None: map-derived skew): no road-system decks."""
        import nbiskew
        x0, y0, x1, y1 = self.box
        la, lo, _ = FRAME.enu_to_geodetic(np.array([x0 + 60., x1 - 60.]), np.array([self.mid + 40.] * 2), np.zeros(2))
        ll = np.c_[np.asarray(lo, np.float64), np.asarray(la, np.float64)]
        calls = []

        def table():
            calls.append(1)
            revisit.fault()
            return None

        class Layer:
            def __len__(self):
                return 1
        for p in (patch.object(roadsys, "_end_rows", lambda feats: [("b", "inside|0", 0, ll, 4.0)]),
                  patch.object(roadsys, "_rails", lambda feats: []), patch.object(roadsys, "XSEC", False),
                  patch.object(nbiskew, "table", table)):
            p.start()
            self.addCleanup(p.stop)
        with revisit.scope() as reads:
            decks, _f, faces = self._build(skew=True, cell_fn=lambda k: Layer())
        self.assertTrue(calls, "precondition: the skew solve read the inventory")
        self.assertFalse(reads.inputs_complete)
        self.assertIsNone(faces)
        self.assertFalse(decks["inside|0"].get("rs_hide") or decks["outside|0"].get("rs_hide"))


@unittest.skipUnless(NATIVE, "earthfast with roadsys_decks (SURFACE_KERNEL) required")
class V3DeckHideTest(unittest.TestCase):
    """Codex r335fix-r2 P2: Preview runs V3 (roadsurf3_decks) and the road system's decks together. V3's deck faces
    carry no fid; once the road system draws the tile's decks they are hidden (else two collidable decks). Real V3
    producer through build_tile (roads._bridge_chunks wrapped, not stubbed); stubbed: the road system's map read and
    native deck solve (one top face over "main"), V3's lane events (none)."""

    def setUp(self):
        # (counters put back after; no water reader unless a test sets one: an earlier test's closed MapData may
        # still be roadsys.WATER_FN, Codex r335fix-r3)
        for p in (patch.dict(roadsys.DECK_STATS), patch.dict(roadsys.STATS), patch.object(roadsys, "WATER_FN", None)):
            p.start()
            self.addCleanup(p.stop)
        roadsys.clear_memory()
        self.addCleanup(roadsys.clear_memory)

    def test_v3_deck_faces_hidden_under_road_system_decks(self):
        import roadsurf3
        from test_seamprobe import Bridges
        x0, y0, x1, y1 = roads.tile_bbox(0, 0)
        mid = (y0 + y1) / 2
        spec = roads.Spec(5.5, "paved", False, "motorway", True, dir=1, lanes=1)
        x = np.arange(x0 - 40., x1 + 41., 5.)
        line = np.c_[x, np.full_like(x, mid), np.full_like(x, 8.)]
        bridges = Bridges([("main", spec, line, float(FRAME.lon0) if hasattr(FRAME, "lon0") else -76.)],
                          lambda xy: np.zeros(len(xy)))
        bridges.cell_fn = lambda k: None

        def roadsys_decks(segs, quad, ground, lines, cut, boxes, **kw):
            v, t = _pair(x0 - 10., x1 + 10., mid - 4., mid + 4., 8.)
            e3, e = np.zeros((0, 3), np.float64), np.zeros((0, 3), np.int64)
            return (v, t, np.zeros(2, np.int64), np.zeros(2, np.int64), np.zeros(2), ["main"], [], e3, e,
                    np.zeros(0, np.int64), [], "{}")
        out = []
        real_chunks = roads._bridge_chunks

        def bridge_chunks(*a, **k):
            got = list(real_chunks(*a, **k))
            out.extend(got)
            return got
        with patch.object(roadsurf3, "ON", True), patch("roadsurf3._tile_events", return_value=[]), \
                patch.object(roadsys, "SURFACE", True), patch.object(roadsys, "SKEW", False), \
                patch.object(roadsys, "_deck_read", lambda *a, **k: (None, [], [], set())), \
                patch.object(fast._ef, "roadsys_decks", roadsys_decks, create=True), \
                patch.object(roads, "_bridge_chunks", bridge_chunks):
            roads.build_tile(FRAME, 0, 0, [], flat, bridges=bridges, v3={"cell_fn": lambda k: None})
        v3 = [ch for ch in out if ch.get("fid") is None and ch.get("tri") and not ch.get("tunnel")]
        self.assertTrue(v3, "precondition: V3 drew fid-less deck faces in the tile")
        self.assertTrue(all(ch.get("rs_hide") for ch in v3), "V3's deck faces hidden under the road system's decks")
        self.assertTrue(all(ch.get("rs_hide") for ch in out if ch.get("fid") is not None and not ch.get("ctx")))


@unittest.skipUnless(NATIVE, "earthfast with clip_tris_convex required")
class SurvivingFeatsTest(unittest.TestCase):
    def test_edge_sliver_owns_nothing(self):
        """A triangle wholly outside the box with one edge on its edge clips to a zero-area sliver: owns nothing."""
        quad = np.array([[0., 0.], [10., 0.], [10., 10.], [0., 10.]])
        V = np.array([[0., 2., 0.], [0., 8., 0.], [-5., 5., 0.], [2., 2., 0.], [8., 2., 0.], [5., 8., 0.]])
        T = np.array([[0, 1, 2], [3, 4, 5]], np.int64)
        F = np.array([7, 3], np.int64)
        xyz, _uv, clipped, src = fast._ef.clip_tris_convex(V, np.zeros((len(V), 2)), T, quad, True)
        self.assertEqual(roadsys._surviving_feats(xyz, clipped, F[np.asarray(src, np.int64)]), [3])


class PaintDrawnTest(unittest.TestCase):
    """roadsys.paint_drawn: at least half the stations (2 m) within 0.6 m (plan) of a same-material marking triangle,
    within 3 m of its height."""
    LINE = [[0., 0., 5.], [20., 0., 5.]]            # (11 stations: 0, 2, .. 20)

    def test_on_marking(self):
        self.assertTrue(roadsys.paint_drawn(self.LINE, "line_white", [_mark_chunk(-1., 21., -0.1, 0.1, 5.)]))

    def test_within_margin(self):
        self.assertTrue(roadsys.paint_drawn(self.LINE, "line_white", [_mark_chunk(-1., 21., 0.5, 0.7, 5.)]))

    def test_beside_marking(self):
        self.assertFalse(roadsys.paint_drawn(self.LINE, "line_white", [_mark_chunk(-1., 21., 0.7, 0.9, 5.)]))

    def test_other_colour(self):
        self.assertFalse(roadsys.paint_drawn(self.LINE, "line_white",
                                             [_mark_chunk(-1., 21., -0.1, 0.1, 5., "line_yellow")]))

    def test_other_level(self):
        self.assertFalse(roadsys.paint_drawn(self.LINE, "line_white", [_mark_chunk(-1., 21., -0.1, 0.1, 16.5)]))

    def test_half_share(self):
        """6 of 11 stations (x 0..10) near a marking: drawn; 5 of 11 (x 0..8): not."""
        self.assertTrue(roadsys.paint_drawn(self.LINE, "line_white", [_mark_chunk(-1., 10., -0.1, 0.1, 5.)]))
        self.assertFalse(roadsys.paint_drawn(self.LINE, "line_white", [_mark_chunk(-1., 8.5, -0.1, 0.1, 5.)]))

    def test_zero_area_marking_matches_nothing(self):
        """Codex r335fix-r1 P2: a clipped marking triangle with three coincident corners (on the line) matches no
        station (the old side tests all read zero: every station "inside")."""
        dot = {"m": "line_white", "rs_mark": True, "xy": np.array([[1., 0.], [1., 0.], [1., 0.]]),
               "T": np.array([[0, 1, 2]]), "deck_z": np.array([5., 5., 5.])}
        self.assertFalse(roadsys.paint_drawn(self.LINE, "line_white", [dot]))
        flat_ = dict(dot, xy=np.array([[-1., 0.], [10., 0.], [21., 0.]]))        # (collinear: zero area too)
        self.assertFalse(roadsys.paint_drawn(self.LINE, "line_white", [flat_]))

    def test_height_at_the_nearest_point(self):
        """Codex r335fix-r1 P2: a marking rising 10.0 -> 10.6 m over x 0..10; a 1 m dash at its low end: at 13.4 m
        (3.4 m above the marking there, though within 3 m of its top) no match; at 12.9 m a match. The same on the
        marking's side (plan distance 0.5 m: the nearest edge point's height)."""
        def slope(y0, y1):
            ch = _mark_chunk(0., 10., y0, y1, 0.)
            ch["deck_z"] = 10.0 + 0.06 * np.asarray(ch["xy"], np.float64)[:, 0]
            return ch
        for y0, y1 in ((-0.1, 0.1), (0.5, 0.7)):
            self.assertFalse(roadsys.paint_drawn([[0., 0., 13.4], [1., 0., 13.4]], "line_white", [slope(y0, y1)]))
            self.assertTrue(roadsys.paint_drawn([[0., 0., 12.9], [1., 0., 12.9]], "line_white", [slope(y0, y1)]))

    def test_faces_and_markings_only(self):
        """A deck top face (not rs_mark) under the paint does not count; no faces at all: not drawn."""
        top = _mark_chunk(-1., 21., -0.1, 0.1, 5.)
        top.pop("rs_mark")
        self.assertFalse(roadsys.paint_drawn(self.LINE, "line_white", [top]))
        self.assertFalse(roadsys.paint_drawn(self.LINE, "line_white", []))
        self.assertFalse(roadsys.paint_drawn([], "line_white", [_mark_chunk(-1., 21., -0.1, 0.1, 5.)]))


if __name__ == "__main__":
    unittest.main()
