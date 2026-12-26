"""grading.under_decks (#195): the ground stands nowhere over the road of a deck the 3D solve laid. A deck costs the
solve no earthwork, so it runs through a rise of the ground too (Popoli's A25 viaduct, its last 80 m 0.2 to 1.4 m
under the ground, which stood over its asphalt), and the ground is lowered to it."""
import os
import shutil
import sys
import tempfile
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import grading  # noqa: E402
import plancache  # noqa: E402
import roadmesh  # noqa: E402

UNDER = grading.DECK_UNDER_M
FLAT = 5.0 + grading.DECK_UNDER_PAST_M          # (the decks below: 5 m to their slab's edge)


def _deck(x0, x1, z0, z1, y=0.0, half=5.0):
    x = np.linspace(x0, x1, 31)
    return np.c_[x, np.full_like(x, y), np.linspace(z0, z1, len(x))], half


def _under(decks, pts, ground):
    pts = np.asarray(pts, np.float64)
    return grading.under_decks(pts[:, 0], pts[:, 1], np.full(len(pts), float(ground)), grading.DeckPack(decks))


def test_the_ground_over_a_deck_is_lowered_under_its_top_across_its_slab_and_a_slope_beside_it():
    got = _under([_deck(0, 60, 10, 10)], [(30, 0), (30, 4.9), (30, -FLAT + 0.1), (30, FLAT + 2.0), (30, FLAT + 4.0)], 13.0)
    assert np.allclose(got[:3], 10.0 - UNDER)
    assert np.isclose(got[3], 10.0 - UNDER + grading.DECK_UNDER_RAMP * 2.0)      # (1 in 2 back up beside it)
    assert np.isclose(got[4], 10.0 - UNDER + grading.DECK_UNDER_RAMP * 4.0)
    far = FLAT + (13.0 - (10.0 - UNDER)) / grading.DECK_UNDER_RAMP + 0.5
    assert _under([_deck(0, 60, 10, 10)], [(30, far)], 13.0)[0] == 13.0             # (the slope has met the ground)


def test_the_ground_is_never_raised_and_a_ground_already_under_the_decks_top_is_left():
    # (the deck's own structure may lie in the ground, as at every abutment: only the ground over its road is lowered)
    got = grading.under_decks(np.full(4, 30.0), np.zeros(4), np.array([4.0, 9.0, 10.0 - UNDER, np.nan]),
                              grading.DeckPack([_deck(0, 60, 10, 10)]))
    assert np.array_equal(got[:3], [4.0, 9.0, 10.0 - UNDER]) and np.isnan(got[3])
    assert np.isclose(_under([_deck(0, 60, 10, 10)], [(30, 0)], 10.0)[0], 10.0 - UNDER)


def test_a_sloping_deck_holds_the_ground_under_its_own_height_there():
    got = _under([_deck(0, 60, 10, 16)], [(15, 0), (30, 2), (45, -3)], 30.0)
    assert np.allclose(got, np.array([11.5, 13.0, 14.5]) - UNDER)


def test_past_its_ends_the_ground_is_left_to_the_road_the_deck_goes_on_into():
    got = _under([_deck(0, 60, 10, 10)], [(-0.1, 0), (-3, 2), (60.1, 0), (64, -4), (-1, FLAT + 2.0), (-0.1, FLAT - 1.0)],
                 13.0)
    assert np.array_equal(got, [13.0] * 6)                      # (its own plan's ground: square-ended, none before it)
    assert np.isclose(_under([_deck(0, 60, 10, 10)], [(0.1, FLAT - 1.0)], 13.0)[0], 10.0 - UNDER)


def test_two_decks_forking_from_one_point_lower_nothing_behind_it():
    """Prague (#924's site): a 23.6 m wide deck and a narrower one start at one point, the road on the ground they
    carry on from behind it, another road's shoulder 9 m beside that one. Each read as going on from the other, they
    lowered the ground behind their start as far as their slabs reach: 0.9 m off that shoulder."""
    x = np.linspace(0.0, 30.0, 16)
    wide = (np.c_[20.0 + x, 4.0 - 0.28 * x, np.full_like(x, 10.0)], 11.8)
    narrow = (np.c_[20.0 + x, 4.0 - 0.1 * x, np.full_like(x, 10.0)], 6.7)
    assert np.array_equal(_under([wide, narrow], [(11.0, 12.5), (15.0, 12.5), (17.0, 8.0)], 13.0), [13.0] * 3)
    assert np.isclose(_under([wide, narrow], [(24.0, 12.5)], 13.0)[0], 10.0 - UNDER)       # (beside the wide one)


def test_a_deck_going_on_into_another_a_little_beside_it_leaves_no_row_of_the_lattice_between_them():
    a = _deck(0, 19.4, 10, 10, y=2.0)
    b = _deck(19.5, 50, 10, 10, y=3.8)                          # (Prague's: the next deck's line starts 1.8 m beside)
    got = _under([a, b], np.c_[np.full(9, 19.45), np.linspace(-2.0, 8.0, 9)], 13.0)
    assert np.allclose(got, 10.0 - UNDER)


def test_between_two_decks_side_by_side_the_ground_is_under_the_lower():
    got = _under([_deck(0, 60, 10, 10), _deck(0, 60, 11, 11, y=11.0)], [(30, 0), (30, 5.5), (30, 11)], 13.0)
    # (between them, over both slabs' sides: the lower one's; under the higher one's line the lower one's slope)
    assert np.allclose(got, [10.0 - UNDER, 10.0 - UNDER, 11.0 - UNDER])


def test_a_points_ground_is_its_own_whatever_other_points_are_asked_with_it():
    rng = np.random.default_rng(5)
    pts = np.c_[rng.uniform(-20, 110, 400), rng.uniform(-30, 40, 400)]
    x = np.linspace(0.0, 40.0, 21)
    decks = [_deck(0, 60, 10, 13), (np.c_[60.0 + x, 0.2 * x, 13.0 - 0.05 * x], 4.0), _deck(0, 60, 12, 12, y=14.0)]
    whole = _under(decks, pts, 14.0)
    assert (whole < 14.0).sum() > 100
    for k in (0, 57, 200, 399):
        assert _under(decks, pts[k:k + 1], 14.0)[0] == whole[k]
    assert np.array_equal(_under(decks, pts[::-1], 14.0)[::-1], whole)


class _Planner:
    """A planner's two reads _deck_unders makes: its cell's members and the solve's pieces of its region."""
    _deck_unders = grading._Planner._deck_unders

    def __init__(self, members, region):
        self._members, self._region = members, region

    def _shape_members(self, key):
        return self._members

    def _shape_region(self, key):
        return self._region

    def _span_unders(self, key):        # (no tracks' spans over road tunnels here: railways.span_undersides, #269)
        return []


def _member(fid, kind, half):
    return SimpleNamespace(key=(fid, kind, 0, 0), kind=kind, half=half)


def test_a_cells_decks_are_the_solves_deck_pieces_of_its_roads_with_their_slab():
    xy = np.c_[np.linspace(0.0, 88.0, 45), np.zeros(45)]
    z = np.linspace(20.0, 22.0, 45)
    short = np.c_[np.linspace(0.0, 12.0, 7), np.full(7, 30.0)]
    region = {"a~lanes001-002": [(xy, z, "deck", np.zeros((45, 2))), (xy + [88.0, 0.0], z, "set", np.zeros((45, 2)))],
              "b": [(short, np.full(7, 5.0), "deck", np.zeros((7, 2)))],
              "c": [(xy + [0.0, 50.0], z, "deck", np.zeros((45, 2)))],        # (another cell's road: that cell's)
              "rail:9": [(xy + [0.0, 80.0], z, "track", np.zeros((45, 2)))]}
    # (the cell lists road a's unsplit copy, the solve laid its lane sections: one road)
    members = [_member("a", "deck", 4.2), _member("a", "ground", 5.2), _member("b", "deck", 3.0),
               _member("d", "ground", 3.0)]
    got = _Planner(members, region)._deck_unders("cell")
    assert len(got) == 2
    (la, ha), (lb, hb) = got
    assert np.array_equal(la, np.c_[xy, z]) and np.isclose(ha, 4.2 + roadmesh.PARAPET_W)
    assert np.array_equal(lb, np.c_[short, np.full(7, 5.0)]) and np.isclose(hb, 3.0 + roadmesh.PARAPET_W)
    assert _Planner([_member("d", "ground", 3.0)], region)._deck_unders("cell") == []


def test_a_deck_the_solve_makes_of_a_road_over_a_tube_is_one_of_them():
    # (#339: the Peripherique's trunk at Porte Maillot, a road on the ground the solve makes a deck of over the tube
    # under it, its "set" piece's points on that deck (cell_profiles' sixth value): the ground stood 0.6 m over it.
    # From the deck's own ends (the blocks' decks, region.decks_at), as the build draws it, not the piece's first and
    # last points on it: those lie up to a step inside, and Porte Maillot's lid deck 3f87a954 began 3.8 m after the
    # road it comes off ended, that road's ground over it there, #439)
    from unittest import mock
    from grade3d import region as g3region
    xy = np.c_[np.linspace(0.0, 60.0, 31), np.zeros(31)]
    z = np.linspace(32.2, 32.0, 31)
    on = (xy[:, 0] >= 20.0) & (xy[:, 0] <= 40.0)
    deck = np.zeros((31, 2))
    region = {"t": [(xy, z, "set", np.zeros((31, 2)), deck, on)],
              "u": [(xy + [0.0, 30.0], z, "set", np.zeros((31, 2)))]}        # (on the ground all along: no deck)
    members = [_member("t", "ground", 4.15), _member("u", "ground", 4.15)]
    ends = [(np.array([19.0, 0.0]), np.array([41.0, 0.0]))]
    with mock.patch.object(g3region, "decks_at", lambda pl, fid, pts: ends if fid == "t" else []):
        got = _Planner(members, region)._deck_unders("cell")
    assert len(got) == 1
    line, half = got[0]
    s = np.r_[19.0, xy[on, 0], 41.0]
    assert np.allclose(line, np.c_[s, np.zeros(len(s)), np.interp(s, xy[:, 0], z)])
    assert np.isclose(half, 4.15 + roadmesh.PARAPET_W)
    # (the ground is under it there, the road on the ground either side of it as it was)
    pts = np.c_[[10.0, 30.0, 50.0], [0.0, 0.0, 0.0]]
    g = grading.under_decks(pts[:, 0], pts[:, 1], np.full(3, 32.8), grading.DeckPack(got))
    assert g[0] == 32.8 and g[2] == 32.8
    assert g[1] <= float(np.interp(30.0, xy[:, 0], z)) + 1e-9


def test_a_cells_decks_are_kept_with_its_plans():
    d = tempfile.mkdtemp()
    try:
        os.environ[plancache.RUN_ENV] = "test"
        pc = plancache.PlanCache(d, "s")
        key = (14, 4000, 6000)
        unders = [_deck(0, 60, 10, 13, half=4.65), _deck(5, 9, 3, 3, half=3.45)]
        assert pc.store(key, [], [], [], [], [], unders)
        got = pc.load(key)[5]
        assert len(got) == 2
        for (line, half), (line2, half2) in zip(unders, got):
            assert np.array_equal(line, line2) and half == half2
        assert pc.store((14, 4000, 6001), [], [], [], [])
        assert pc.load((14, 4000, 6001))[5] is None             # (plans kept without them: their reader makes them)
    finally:
        os.environ.pop(plancache.RUN_ENV, None)
        shutil.rmtree(d, True)


def test_a_packs_cell_index_is_made_once_and_gives_the_pairs_made_without_it():
    pack = grading.DeckPack([_deck(0, 60, 10, 10), _deck(20, 90, 3, 12, half=3.45)])
    rng = np.random.default_rng(7)
    px, py = rng.uniform(-20, 110, 400), rng.uniform(-30, 30, 400)
    for extra in (grading.DECK_UNDER_REACH_M, 0.0):
        fresh = grading._lane_pairs(px, py, pack.a, pack.b, pack.flat + extra)
        for _ in range(2):                  # (the second call reads the pack's index)
            grading._under_pairs(px, py, pack, extra)
        index = pack.__dict__["_cell_index"][extra]
        kept = grading._lane_pairs(px, py, pack.a, pack.b, pack.flat + extra, index)
        assert np.array_equal(fresh[0], kept[0]) and np.array_equal(fresh[1], kept[1])
    ground = np.full(len(px), 13.0)
    first = grading.under_decks(px, py, ground, pack)
    assert np.array_equal(first, grading.under_decks(px, py, ground, pack))
    assert pack.__dict__["_cell_index"][grading.DECK_UNDER_REACH_M] is not None


def test_tunnel_entrances_of_the_same_covers_are_made_once():
    pl = grading._Planner.__new__(grading._Planner)
    import threading
    pl.lock = threading.RLock()
    covers = [np.array([[0.0, 0.0], [50.0, 0.0]]), np.array([[200.0, 0.0], [260.0, 5.0], [300.0, 9.0]])]
    got = pl._entrances_of(covers)
    want = grading.tunnel_entrances([c[:, :2] for c in covers])
    assert np.array_equal(got[0], want[0]) and np.array_equal(got[1], want[1])
    assert pl._entrances_of(covers) is got                      # (the same covers: the kept answer)
    assert pl._entrances_of(covers[:1]) is not got
