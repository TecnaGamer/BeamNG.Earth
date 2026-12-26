"""A deck's slab, parapets and sidewalks follow each side's shoulder where it fits after the solve (#161: "build
shoulders only where they fit"; roads.cut_fn, _deck_body, _deck_ws), its lanes and their lines on its own line."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import roadmesh
import roads


def _deck(width=18.0, cls="motorway"):
    pts = np.c_[np.linspace(-60.0, 60.0, 61), np.zeros(61), np.full(61, 20.0)]
    return ("d", roads.Spec(width, "paved", False, cls, True), pts, 7.0)


def _slab(chunks):
    """(left, right) offsets of the drawn slab's edges from y = 0 at x = 0 (roadmesh.ribbons of its deck chunks)."""
    for ch, rb in zip(chunks, roadmesh.ribbons(chunks)):
        if not ch.get("deck") or ch.get("ctx") or rb is None:
            continue
        left, right = rb[0], rb[1]
        k = int(np.argmin(np.abs(left[:, 0])))
        if abs(left[k, 0]) < 1.0:
            return float(left[k, 1]), float(right[k, 1])
    raise AssertionError("no deck chunk at x = 0")


def _lines(chunks):
    return sorted(round(float(np.asarray(ch["n"])[0][1]), 3) for ch in chunks if not ch.get("deck"))


class DeckShouldersTest(unittest.TestCase):
    box = (-40.0, -30.0, 40.0, 30.0)

    def test_a_side_narrowed_moves_that_edge_alone_and_no_lane_line(self):
        d = _deck()
        whole = roads._deck_chunks([d], self.box)
        cut = roads._deck_chunks([d], self.box, cut_of=lambda fid, spec, pts: (np.zeros(len(pts)),
                                                                              np.full(len(pts), 2.9)))
        self.assertTrue(np.allclose(_slab(whole), (9.0, -9.0), atol=0.02), _slab(whole))
        self.assertTrue(np.allclose(_slab(cut), (9.0, -6.1), atol=0.02), _slab(cut))
        self.assertEqual(_lines(whole), _lines(cut))

    def test_a_sidewalk_follows_its_sides_edge(self):
        d = _deck(12.0, "primary")
        body, walks = roads._deck_body(d[1], (2.0, (1, -1)), d[2], (np.full(61, 1.5), np.zeros(61)))
        self.assertTrue(np.allclose(np.asarray(walks[1]), 6.0 - 1.5 + 1.0))
        self.assertTrue(np.allclose(np.asarray(walks[-1]), -(6.0 + 1.0)))
        self.assertTrue(np.allclose(body[:, 1], -0.75))

    def test_no_cut_where_the_solve_fits_the_whole_shoulder(self):
        hook = roads.NARROW_HOOK
        try:
            roads.NARROW_HOOK = lambda frame, lines, fids, deck: [(np.zeros(len(ln)), np.zeros(len(ln)),
                                                                  np.zeros(len(ln), bool)) for ln in lines]
            self.assertIsNone(roads.cut_fn(None, True)("d", _deck()[1], _deck()[2]))
            roads.NARROW_HOOK = lambda frame, lines, fids, deck: [(np.zeros(len(ln)), np.full(len(ln), 2.5),
                                                                  np.zeros(len(ln), bool)) for ln in lines]
            cl, cr = roads.cut_fn(None, True)("d", _deck()[1], _deck()[2])
            self.assertTrue(np.allclose(cl, 0.0) and np.allclose(cr, 2.5))
        finally:
            roads.NARROW_HOOK = hook


if __name__ == "__main__":
    unittest.main()
