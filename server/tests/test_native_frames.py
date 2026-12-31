"""Nothing that can wait runs under a native call (.agents/skills/port-module/SKILL.md, step 4): the bridge decks' and
low roads' ground (a tile's download, another process's plan), a tunnel portal's map parts (a neighbour's cell) and the
resource tracker of the shared blocks (a process to start). The kernels are stand-ins that refuse callbacks."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
from _plainkernel import PlainKernel  # noqa: E402
import netstate  # noqa: E402
import roads  # noqa: E402
import seatiles  # noqa: E402

LINE = np.array([[0.0, 0.0], [60.0, 0.0], [120.0, 0.0]])


class DeckTest(unittest.TestCase):
    def test_a_path_asks_the_ground_between_two_calls(self):
        s, asked = np.arange(3.0), np.arange(10.0).reshape(5, 2)
        bounds = (s, s + 1, s + 2, (3.0, 0.1), (4.0, 0.2))
        path = PlainKernel(queries=lambda: asked, constrain=lambda *a: bounds, crest=lambda c: 900.0,
                           project=lambda z: {0: z})
        kernel = PlainKernel(deck_path=lambda *a: path)

        def ground(xy):
            path.idle("ground")
            kernel.idle("ground")
            return xy[:, 0]
        curve = mock.Mock(side_effect=lambda *a, **k: path.idle("curve") or s)
        crossings = [(0, 5.0, 1.0), (0, 6.0, 1.0, roads.RoadClear(4.9)), (0, 7.0, 1.0, 7.5)]
        with mock.patch.object(roads, "_deck_path_kernel", return_value=kernel), \
                mock.patch.object(roads, "curve_profile", curve):
            parts, xy, at, z = roads._path_curve([LINE], [(0, False)], ground, crossings, (), 5.3, 0.3, None)
        self.assertEqual(kernel.log, ["deck_path", "ground"])
        self.assertEqual(path.log, ["queries", "ground", "constrain", "crest", "curve", "project"])
        self.assertEqual((parts, xy.tolist(), at is s, z is s), ({0: s}, asked[:3].tolist(), True, True))
        self.assertEqual(curve.call_args.args[1].tolist(), [0.0, 2.0, 4.0], "the grid's heights, not the approaches'")
        self.assertEqual(curve.call_args.args[3:7], (3.0, 4.0, 0.1, 0.2))

    def test_branches_are_solved_from_python(self):
        s = np.arange(2.0)
        chain = PlainKernel(groups=lambda: [[0, 1, 2]], ends=lambda *a: ((1.0, 0.0), None), record=lambda *a: None)
        kernel = PlainKernel(DeckBranches=lambda *a: chain)
        ends = []

        def path(lines, order, *args, ends=(None, None), log=ends):
            chain.idle(f"path {order[0][0]}")
            log.append(ends)
            return {k: s + k for k, _ in order}, LINE[:2, :2], s, s
        graph = [LINE[0]] * 4, [(0, 1, s), (1, 2, s), (1, 3, s)], None
        with mock.patch.multiple(roads, _branch_kernel=lambda: kernel, _curve_graph=lambda *a: graph,
                                 _simple_path=lambda *a: None, _path_curve=path,
                                 _deck_paths=lambda *a: [[(0, False), (1, False)], [(2, False)]]):
            got = roads.deck_curve([LINE] * 3, None, [(1, 5.0, 1.0)])
        self.assertEqual(chain.log, ["groups", "path 0", "record", "ends", "path 2"])
        self.assertEqual(ends, [(None, None), ((1.0, 0.0), None)])
        self.assertEqual([z.tolist() for z in got], [[0.0, 1.0], [1.0, 2.0], [2.0, 3.0]])

    def test_easing_and_abutments(self):
        s, off = np.array([0.0, 60.0, 120.0]), []
        chain = PlainKernel(ends=lambda: LINE[::2], heights=lambda z: [z], distances=lambda: ([(0, 1, s)], [s]))
        kernel = PlainKernel(deck_ease=lambda xy, z, span: None if z[0] else (s, z),
                             deck_lift_smooth=lambda s, z, floor, iters, cfg: floor, BridgeChain=lambda *a: chain)

        def ground(xy):
            kernel.idle("ground")
            chain.idle("ground")
            off.append(len(xy))
            return np.full(len(xy), 7.0)
        with mock.patch.object(roads, "_easing_kernel", return_value=kernel), \
                mock.patch.object(roads, "_bridge_kernel", return_value=kernel):
            got = roads._ease([LINE] * 3, [np.zeros(3), np.ones(3), np.array([0.0, np.nan, 0.0])], ground, 0.5)
            self.assertEqual(kernel.log, ["deck_ease", "ground", "deck_lift_smooth", "deck_ease"])
            np.testing.assert_array_equal(got, [[7.5] * 3, [1.0] * 3, [0.0, np.nan, 0.0]])
            chain.log.clear()
            self.assertEqual(roads.deck_heights([], ground), [])
            self.assertEqual(roads.deck_heights([LINE], ground)[0].tolist(), [7.0, 7.0])
            edges, ez, dist = roads._end_dists([LINE], ground)
        self.assertEqual((len(edges), ez.tolist(), len(dist)), (1, [7.0, 7.0], 1))
        self.assertEqual(chain.log, ["ends", "ground", "heights", "ends", "ground", "distances"])
        self.assertEqual(off, [3, 2, 2])


class PortalTest(unittest.TestCase):
    def test_the_map_is_read_from_python(self):
        ring, longer = LINE[:, :2] / 111320.0, np.zeros((4, 2))
        end = PlainKernel(clear=lambda index, i, race: longer if i == 0 else None)
        kernel = PlainKernel(portal_length=lambda r: 60.0 if len(r) == 3 else 500.0,
                             portal_bounds=lambda p: np.zeros((1, 4)),
                             portal_end=lambda r, start, half, cfg: end if start else None)

        def read(name, answer):
            def ask(*a):
                kernel.idle(name)
                end.idle(name)
                return answer
            return ask
        spec = SimpleNamespace(cls="primary", width=8.0)
        with mock.patch.multiple(roads, _portal_kernel=lambda: kernel, tunnel_specs=read("specs", [spec, spec]),
                                 road_specs=read("road specs", [None, spec]), _parts_by_level=read("parts", [ring]),
                                 _tunnel_part_goes_on=read("goes on", False),
                                 _layer_memo=lambda feats, name, make: make()):
            got = roads._clear_portals([0, 1], 0, [ring])
            self.assertIs(got[0], longer)
            self.assertEqual(kernel.log, ["specs", "portal_length", "goes on", "portal_end", "road specs", "parts",
                                          "portal_bounds", "goes on", "portal_end"], "no road asked for a short end")
            self.assertIs(roads._clear_end([0, 1], 1, ring, True, 5.0), ring)
            whole = np.zeros((5, 2))
            self.assertIs(roads._clear_portals([0, 1], 0, [whole])[0], whole, "too long to be carried on")


class LowRoadTest(unittest.TestCase):
    def test_the_dem_is_asked_from_python(self):
        pts = np.arange(8.0).reshape(4, 2)
        kernel = PlainKernel(low_road_shortlist=lambda *a: (pts, np.array([False, False, True, False])),
                             low_road_samples=lambda frame, lines, step: pts)
        frame, asked = SimpleNamespace(enu_to_geodetic=lambda e, n, u: (e, n, u)), []

        def ground(la, lo):
            kernel.idle("ground")
            asked.append(la.tolist())
            return np.where(la == 0.0, 50.0, -50.0)

        def sea(la, lo):
            kernel.idle("sea")
            return la == 6.0
        with mock.patch.object(seatiles, "_road_native", return_value=kernel):
            got = seatiles.low_cells(frame, 0.0, 0.0, [(pts, None)], ground, sea)
        h = seatiles.LOW_TUNNEL_HALF_M
        self.assertEqual(kernel.log, ["low_road_shortlist", "ground"] + ["sea"] * 9)
        self.assertEqual(asked, [[0.0, 2.0, 6.0]], "a tunnel's point is not graded")
        self.assertEqual(got.tolist(), [[2.0, 3.0], [4.0, 5.0], [4.0 + h, 5.0], [4.0 - h, 5.0], [4.0, 5.0 + h],
                                        [4.0, 5.0 - h]])

    def test_a_cell_with_a_gap_is_not_kept(self):
        pts = np.arange(4.0).reshape(2, 2)
        frame = SimpleNamespace(enu_to_geodetic=lambda e, n, u: (e, n, u))
        with mock.patch.object(seatiles, "road_points", side_effect=lambda frame, lines: pts[:len(lines)]):
            got = seatiles.road_cell(frame, [0], lambda la, lo: la, [0])
            self.assertEqual([v.tolist() for v in got], [[[0.0, 1.0], [0.0, 1.0]], [0.0, 0.0], [False, True]])
            self.assertIsNone(seatiles.road_cell(frame, [0], lambda la, lo: la * np.nan, [0]))


class BlockTest(unittest.TestCase):
    def test_the_tracker_is_called_from_python(self):
        block = PlainKernel(close=lambda: None)
        kernel = PlainKernel(net_block=lambda: block)

        def step(name):
            def call(key, kind):
                kernel.idle(name)
                block.idle(name)
                self.assertEqual((key, kind), (block.tracked, "shared_memory"))
            return call
        with mock.patch("multiprocessing.resource_tracker.register", step("register")), \
                mock.patch("multiprocessing.resource_tracker.unregister", step("unregister")):
            block.tracked = "/psm_0"
            netstate.drop_block(netstate.own_block(kernel.net_block))
            self.assertEqual(kernel.log, ["net_block", "register", "unregister"])
            self.assertEqual(block.log, ["register", "close", "unregister"])
            block.tracked = None                # (attached, or Windows)
            block.log.clear()
            netstate.drop_block(netstate.own_block(kernel.net_block))
            self.assertEqual(block.log, ["close"])

    def test_no_tracker_no_block(self):
        block = PlainKernel(close=lambda: None)
        block.tracked = "/psm_0"
        with mock.patch("multiprocessing.resource_tracker.register", side_effect=OSError):
            with self.assertRaises(OSError):
                netstate.own_block(lambda: block)
        self.assertEqual(block.log, ["close"])


if __name__ == "__main__":
    unittest.main()
