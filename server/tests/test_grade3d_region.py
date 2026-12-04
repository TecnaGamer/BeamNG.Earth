"""grade3d.region: the solve in the build. Blocks fixed on the planning frame's grid, each solved once; a cell's heights
blended from the blocks round it, the same at a point whichever cell asks; every member's line reads its height through
the grader's _shape_at."""
import threading

import numpy as np

import geodesy
import gradeshapes as gsh
import grading
import linenet
import mapcells
from gradeshapes import Member
from grade3d import outputs, region


def _line(x0, y0, x1, y1, step=20.0):
    n = max(2, int(np.hypot(x1 - x0, y1 - y0) / step) + 1)
    return np.stack([np.linspace(x0, x1, n), np.linspace(y0, y1, n)], axis=1)


class _Planner:
    """What the region reads of a planner: its frame, lock, elevation and each cell's members (here every cell has them
    all: load keeps each key once)."""

    def __init__(self, members):
        self.frame = geodesy.EnuFrame(45.0, 7.0)
        self.lock = threading.RLock()
        self.members = members
        self.shared = None          # (no plan cache shared with other processes)
        self.region = (0, 0)

    def _shape_members(self, _k):
        return self.members

    def elev(self, la, lo):
        e, n, _ = self.frame.geodetic_to_enu(np.asarray(la, np.float64), np.asarray(lo, np.float64), 0.0)
        return 20.0 + 5.0 * np.sin(np.asarray(e) / 300.0) + 3.0 * np.cos(np.asarray(n) / 250.0)


class _Region:
    def __init__(self, frame, prof):
        self.frame, self.prof = frame, prof

    def _shape_region(self, _home):
        return self.prof


def _city(lo, hi):
    ms = [Member(("mw", "ground", "0"), _line(0, lo, 0, hi), "ground", "motorway", 100, 0.0, 6.0, None, None, lane=6.0)]
    for k, y in enumerate(np.arange(lo + 100, hi, 300.0)):
        ms += [Member(("s%d" % k, "ground", "0"), _line(lo, y, -60, y), "ground", "secondary", None, 0.0, 4.0, None,
                      None, lane=4.0),
               Member(("s%d" % k, "deck", 0, int(y)), _line(-60, y, 60, y, 10.0), "deck", "secondary", None, 1.0, 4.0,
                      None, None, lane=4.0),
               Member(("s%d" % k, "ground", "1"), _line(60, y, hi, y), "ground", "secondary", None, 0.0, 4.0, None,
                      None, lane=4.0)]
    return ms


def setup_function(_f):
    linenet.reset()


def test_two_cells_agree_and_every_line_reads_its_height(monkeypatch):
    monkeypatch.setattr(region, "BLOCK_M", 500.0)
    monkeypatch.setattr(region, "RAMP_M", 60.0)
    monkeypatch.setattr(region, "MARGIN_M", 200.0)
    monkeypatch.setattr(region, "READ_PAD_M", 100.0)
    pl = _Planner([])
    home = mapcells.cell_of(45.0, 7.0)
    lo, hi = region.cell_box(pl, home)
    east = mapcells.CellKey(home.z, home.x + 1, home.y)
    pl.members = _city(float(lo[1]) - 300, float(hi[1]) + 300)
    prof = {c: region.cell_profiles(pl, c) for c in (home, east)}
    assert len(pl._grade3d_blocks) >= 4
    assert all(b.diagnostics.get("status") == "Solved" for b in pl._grade3d_blocks.values() if b.prof)
    # (every member over the cell reads its whole line, in its mode)
    for m in pl.members:
        if not region.touches(m.line, lo, hi):
            continue
        zz, modes = grading._Planner._shape_at(_Region(pl.frame, prof[home]), m.line, m.line, outputs.fid_of(m),
                                               (outputs.MODE[m.kind],))
        assert np.isfinite(zz).all(), m.key
    # (where both cells have a road, one height, and one narrowing each side: the shoulders that fit there, #161)
    diffs, wdiffs = [], []
    for fid, lst in prof[home].items():
        for xy, zz, mode, narrow in lst:
            if fid in prof[east]:
                zb, _ = grading._Planner._shape_at(_Region(pl.frame, prof[east]), xy, xy, fid, (mode,))
                ok = np.isfinite(zb)
                diffs.append(np.abs(zb[ok] - zz[ok]))
                left, right = grading._Planner._shape_narrow_at(_Region(pl.frame, prof[east]), xy, xy, fid, (mode,))
                ok = np.isfinite(left)
                wdiffs.append(np.abs(np.c_[left, right][ok] - narrow[ok]))
    assert diffs and np.concatenate(diffs).max() < 0.02
    assert wdiffs and np.concatenate(wdiffs).max() < 0.05
    # (each bridge clears the motorway, read where the build reads it)
    for k, y in enumerate(np.arange(float(lo[1]) - 200, float(hi[1]) + 300, 300.0)):
        if not lo[1] + 100 < y < hi[1] - 100:
            continue
        q = np.array([[0.0, y]])
        zd, _ = grading._Planner._shape_at(_Region(pl.frame, prof[home]), q, q, "s%d" % k, ("deck",))
        zm, _ = grading._Planner._shape_at(_Region(pl.frame, prof[home]), q, q, "mw", ("set",))
        assert zd[0] - zm[0] >= gsh.HEADROOM_M + gsh.deck_depth(120.0) - 0.1


def test_a_block_is_solved_once():
    pl = _Planner(_city(-800, 800))
    a = region.block(pl, 0, 0)
    assert region.block(pl, 0, 0) is a and a.prof


def test_a_block_with_no_answer_is_solved_once_too(monkeypatch, tmp_path):
    # (Pregerson's block, 6-10 min a solve, was solved again by every cell asking for it: kept, its NotSolved raised)
    import plancache
    import pytest
    from grade3d import solve
    calls = []

    def none(planner, bx, by):
        calls.append((bx, by))
        raise solve.NotSolved("grade3d: block has no answer: these cannot hold together")

    monkeypatch.setattr(region, "solve_block", none)
    pl = _Planner([])
    for _ in range(3):
        with pytest.raises(solve.NotSolved, match="no answer"):
            region.block(pl, 2, 3)
    assert calls == [(2, 3)]
    # (and through the plan cache the run's processes share: another process reads it, solves nothing)
    pl.shared, pl.region = plancache.PlanCache(str(tmp_path), "t"), (5, 6)
    with pytest.raises(solve.NotSolved):
        region.block(pl, 4, 4)
    other = _Planner([])
    other.shared, other.region = plancache.PlanCache(str(tmp_path), "t"), (5, 6)
    with pytest.raises(solve.NotSolved, match="cannot hold together"):
        region.block(other, 4, 4)
    assert calls == [(2, 3), (4, 4)]


class _Cell:
    """What a planner's _shape_members reads of a cell: its plan (one track, on the ground then on a deck) and its nodes."""

    def __init__(self):
        self.lock = threading.RLock()

    def _cell_enu(self, _k):
        return {"ground": [], "ground_lane": [], "ground_core": [], "bridges": [], "bridge_lane": [],
                "rail_ground": [_line(0, 0, 100, 0)], "rail_ground_ids": ["t1"],
                "rail_bridges": [_line(100, 0, 200, 0)], "rail_bridge_ids": ["t1"], "rail_bridge_levels": [1.0]}

    def _cell_nodes(self, _k):
        line = _line(0, 0, 200, 0)
        return {"t1": (frozenset({"n0", "n1", "n2"}), (("n0", 0.0, 0.0), ("n1", 100.0, 0.0), ("n2", 200.0, 0.0)),
                       (0.0, 100.0, 200.0), line, line[:, 0].copy())}

    def _shape_tunnels(self, _k):
        return []


def test_a_cells_tracks_carry_their_map_nodes():
    # (a track meets a road where the map joins them, as a road meets a road: without its nodes it was read as joined
    # wherever a point of each lay within 5 cm, Yokohama's rail deck to the street under it)
    # (each piece the nodes on its own stretch: the ground 0..100 m, the deck 100..200 m, both the one they meet at)
    ms = {m.kind: m for m in grading._Planner._shape_members(_Cell(), "k")}
    assert sorted(ms) == ["rail", "rail_deck"]
    assert ms["rail"].nodes == frozenset({"n0", "n1"}) and len(ms["rail"].node_xy) == 2
    assert ms["rail_deck"].nodes == frozenset({"n1", "n2"}) and len(ms["rail_deck"].node_xy) == 2


class _LinkCell(_Cell):
    """A cell with a motorway and a motorway link on the ground (the link's ground part: ground_link)."""

    def _cell_enu(self, _k):
        return {"ground": [(_line(0, 0, 100, 0), 5.0, "motorway"), (_line(0, 10, 100, 10), 3.0, "motorway")],
                "ground_ids": [("m", 0, 1.0, 1.0), ("l", 0, 1.0, 1.0)], "ground_link": [False, True],
                "ground_lane": [4.0, 2.0], "ground_core": [5.0, 3.0], "bridges": [],
                "bridge_lane": []}

    def _cell_nodes(self, _k):
        return {}


def test_a_links_ground_part_is_a_link():
    # (Pregerson's HOV connector: its ground part read as a motorway, held to a motorway's 934 m curves and 6.5 %
    # where its deck had a link's; its block had no answer)
    ms = {str(m.key[0]): m for m in grading._Planner._shape_members(_LinkCell(), "k")}
    assert ms["m"].cls == "motorway" and ms["l"].cls == "motorway_link"


def test_a_lines_points_on_its_deck():
    # (a road's line every 4 m and its deck from 9 to 30 m along it, decks.find's ends: the points between them; a
    # deck of the road elsewhere, past this line's end, none of its points; one that begins on it and ends past its
    # end, to its end)
    xy = np.stack([np.arange(0.0, 41.0, 4.0), np.zeros(11)], axis=1)
    on = region._on_decks(xy, [(np.array([9.0, 0.5]), np.array([30.0, -0.5]))])
    assert on.tolist() == [False, False, False, True, True, True, True, True, False, False, False]
    assert not region._on_decks(xy, [(np.array([200.0, 0.0]), np.array([240.0, 0.0]))]).any()
    assert not region._on_decks(xy, []).any()
    on = region._on_decks(xy, [(np.array([30.0, 0.0]), np.array([60.0, 0.0]))])
    assert on.tolist() == [False] * 8 + [True] * 3


def test_a_deck_s_line_runs_from_its_own_end_to_its_own_end_not_from_the_road_s_points_on_it():
    # (#439: the deck as the build draws it; the road's points on it start up to a step inside its ends, and the
    # ground before its first one was held to nothing: Porte Maillot's lid deck 3f87a954, 3.8 m)
    xy = np.stack([np.arange(0.0, 41.0, 4.0), np.zeros(11)], axis=1)
    z = np.arange(11, dtype=np.float64)
    (dxy, dz), = region.deck_lines(xy, z, [(np.array([9.0, 0.5]), np.array([30.0, -0.5]))])
    assert np.allclose(dxy[:, 0], [9.0, 12.0, 16.0, 20.0, 24.0, 28.0, 30.0]) and np.allclose(dxy[:, 1], 0.0)
    assert np.allclose(dz, dxy[:, 0] / 4.0)
    (dxy, _dz), = region.deck_lines(xy, z, [(np.array([30.0, 0.0]), np.array([60.0, 0.0]))])
    assert np.allclose(dxy[[0, -1], 0], [30.0, 40.0])             # (an end past the line's end: the line's end)
    assert region.deck_lines(xy, z, [(np.array([200.0, 0.0]), np.array([240.0, 0.0]))]) == []


def test_a_road_the_solve_makes_a_deck_of_is_read_as_that_deck_or_as_the_road_on_the_ground():
    # (cell_profiles gives such a road's piece both: what it is narrowed by as the road on the ground, and as the deck
    # made of it; the deck's builder reads the one, the ground's the other, and a piece with no deck has the one)
    from types import SimpleNamespace
    xy = np.stack([np.arange(0.0, 41.0, 4.0), np.zeros(11)], axis=1)
    ground, deck = np.tile([4.2, 0.0], (11, 1)), np.tile([3.0, 2.5], (11, 1))
    reg = {"r": [(xy, np.zeros(11), "set", ground, deck)], "q": [(xy + [0.0, 50.0], np.zeros(11), "set", ground)]}
    pl = SimpleNamespace(_shape_region=lambda h: reg)
    pts = xy[2:6] + [1.0, 0.2]
    read = grading._Planner._shape_narrow_at
    assert np.allclose(read(pl, pts, pts, "r", ("deck", "set"), ["k"], True), [[3.0] * 4, [2.5] * 4])
    assert np.allclose(read(pl, pts, pts, "r", ("fill", "cut", "set"), ["k"]), [[4.2] * 4, [0.0] * 4])
    assert np.allclose(read(pl, pts[::-1], pts[::-1], "r", ("deck", "set"), ["k"], True), [[2.5] * 4, [3.0] * 4])
    far = pts + [0.0, 50.0]
    assert np.allclose(read(pl, far, far, "q", ("deck", "set"), ["k"], True), [[4.2] * 4, [0.0] * 4])


def _z_at_every_segment(blk, fid, mode, pts, tan):
    """z_at as it was before its index: every point measured against every segment of the piece (the oracle)."""
    out = np.full(len(pts), np.nan)
    got = blk.prof.get((fid, mode))
    if got is None or not len(pts):
        return out
    a, b, za, zb = got
    ab = b - a
    L2 = np.maximum((ab * ab).sum(1), 1e-12)
    u = ab / np.sqrt(L2)[:, None]
    q = pts[:, None, :]
    t = np.clip(((q - a) * ab).sum(2) / L2, 0.0, 1.0)
    d = np.hypot(*(a + t[..., None] * ab - q).transpose(2, 0, 1))
    d = np.where(np.abs(tan @ u.T) >= region.DIR_COS, d, np.inf)
    j = np.argmin(d, axis=1)
    r = np.arange(len(j))
    return np.where(d[r, j] <= region.NEAR_M, za[j] + (zb[j] - za[j]) * t[r, j], np.nan)


def test_z_at_reads_what_every_segment_would_give():
    # (#210: a cell's every point met every segment of its road in every block, 12.8 million distances a cell at
    # Compiegne; indexed, each meets the segments that can lie within NEAR_M of it, with the same answer)
    rng = np.random.default_rng(7)
    s = np.linspace(0.0, 900.0, 181)
    line = np.c_[s, 40.0 * np.sin(s / 120.0)]
    back = line[::-1] + [0.0, 2.0]          # (the road over itself the other way, 2 m off: never its height)
    a = np.r_[line[:-1], back[:-1], line[10:60:7] + [0.5, 1.0]]
    b = np.r_[line[1:], back[1:], line[11:61:7] + [0.5, 1.0]]
    za, zb = rng.uniform(0, 30, len(a)), rng.uniform(0, 30, len(a))
    blk = region.Block((np.zeros(2), np.full(2, 1500.0)), {("r", "set"): (a, b, za, zb)}, 0.0, {})
    pts = np.r_[line + rng.normal(0, 2.0, line.shape), rng.uniform(-50, 950, (400, 2)), line[:40]]
    tan = rng.normal(size=pts.shape)
    tan[:181] = region._tangents(line)
    tan /= np.hypot(*tan.T)[:, None]
    want = _z_at_every_segment(blk, "r", "set", pts, tan)
    got = region.z_at(blk, "r", "set", pts, tan)
    assert np.isfinite(want).sum() > 150 and np.isnan(want).sum() > 150     # (both: heights found and none found)
    assert np.array_equal(np.isnan(got), np.isnan(want))
    assert np.allclose(got[np.isfinite(want)], want[np.isfinite(want)], rtol=0, atol=1e-9)
    assert np.isnan(region.z_at(blk, "q", "set", pts, tan)).all()


def test_z_at_reads_a_road_whichever_copy_of_it_its_block_solved():
    # (Popoli's A25 west of its viaduct: its block solved the road under its own id, the cell asked for its lane
    # section "<road>~lanes<a>-<b>" there, and no height was found: SolveMissing, the cell's plans not made)
    x = np.linspace(0.0, 100.0, 11)
    line = np.c_[x, np.zeros_like(x)]
    seg = lambda ln, z: (ln[:-1], ln[1:], z[:-1], z[1:])
    blk = region.Block((np.zeros(2), np.full(2, 1500.0)),
                       {("r", "set"): seg(line, np.full(11, 5.0)),
                        ("r~lanes010-020", "set"): seg(line + [0.0, 1.0], np.full(11, 7.0)),
                        ("rx", "set"): seg(line, np.full(11, 9.0))}, 0.0, {})
    tan = np.tile([1.0, 0.0], (3, 1))
    pts = np.array([[50.0, 0.0], [50.0, 0.9], [50.0, 0.5]])
    # (the nearest of the road's copies; as near, its own id's)
    assert np.allclose(region.z_at(blk, "r", "set", pts, tan), [5.0, 7.0, 5.0])
    assert np.allclose(region.z_at(blk, "r~lanes010-020", "set", pts, tan), [5.0, 7.0, 7.0])
    assert np.allclose(region.z_at(blk, "r~lanes000-010", "set", pts, tan), [5.0, 7.0, 5.0])
    assert np.isnan(region.z_at(blk, "r", "deck", pts, tan)).all()      # (another mode: another piece)
    assert np.allclose(region.z_at(blk, "rx", "set", pts, tan), 9.0)      # (another road, its name begun the same)


def test_a_road_s_move_in_plan_is_read_and_blended_as_its_height(monkeypatch):
    # (#319, #443: a block's moves (Block.moves) are read as its heights are, the road's family and its way, and blended
    # across the blocks over a point by the same weights; a block that solved the point and moves it none moves it 0)
    x = np.linspace(0.0, 100.0, 11)
    line = np.c_[x, np.zeros_like(x)]
    seg = lambda ln, z: (ln[:-1], ln[1:], z[:-1], z[1:])
    move = np.c_[np.zeros(11), np.linspace(0.0, 1.0, 11)]
    moved = region.Block((np.zeros(2), np.full(2, 1500.0)), {("r", "set"): seg(line, np.full(11, 5.0))}, 0.0, {},
                         moves={("r", "set"): seg(line, move)})
    still = region.Block((np.zeros(2), np.full(2, 1500.0)), {("r", "set"): seg(line, np.full(11, 7.0))}, 0.0, {})
    pts = np.array([[50.0, 0.0], [100.0, 0.0]])
    tan = np.tile([1.0, 0.0], (2, 1))
    assert np.allclose(region.move_at(moved, "r~lanes000-010", "set", pts, tan), [[0.0, 0.5], [0.0, 1.0]])
    assert np.allclose(region.move_at(moved, "r", "deck", pts, tan), 0.0)     # (another mode: no move)
    assert np.allclose(region.move_at(still, "r", "set", pts, tan), 0.0)
    monkeypatch.setattr(region.solve, "blend_weight", lambda xy, core, ramp: np.ones(len(xy)))
    z, v = region.blended([moved, still], "r", "set", pts)
    assert np.allclose(z, 6.0) and np.allclose(v, [[0.0, 0.25], [0.0, 0.5]])
    z, v = region.blended([still], "r", "set", pts)
    assert np.allclose(z, 7.0) and np.allclose(v, 0.0)


def test_the_build_reads_the_roads_where_the_solve_put_them_and_the_solve_the_map_s_own(monkeypatch):
    # (#319, #443: MapData hands a build the roads layer through the process's plan store, the solve the map's own)
    from types import SimpleNamespace
    import mapdata
    import roads
    monkeypatch.setattr(grading, "planned_roads", lambda store, md, key, f: ("planned", store, key, f))
    md = SimpleNamespace(plan_store_fn=lambda: "store")
    layer = [object()]
    assert mapdata.MapData._planned(md, "16/1/2", "roads", layer) == ("planned", "store", "16/1/2", layer)
    with roads.map_only():
        assert mapdata.MapData._planned(md, "16/1/2", "roads", layer) is layer
    assert mapdata.MapData._planned(md, "16/1/2", "buildings", layer) is layer
    assert mapdata.MapData._planned(SimpleNamespace(plan_store_fn=None), "16/1/2", "roads", layer) is layer


def test_a_block_with_no_answer_names_where_and_the_test_side_what():
    # (#210: the server names the block and its place, no player waiting minutes for the search; the test and eval
    # side search what contradicts there: region.conflict, server/evals/block_conflict.py)
    import pytest
    from grade3d import solve
    # (a level-2 deck, and a road under it at level 1 that turns and comes back over it at level 3 20 m on, in the
    # middle of block (0, 0): two clearances that cannot both hold, as test_grade3d_solve's)
    c = 750.0
    ms = [Member(("mid", "deck", "0"), _line(c - 300, c, c + 300, c, 10.0), "deck", "secondary", None, 2.0, 4.0, None,
                 None, lane=4.0),
          Member(("lo", "deck", "0"), np.array([[c - 10, c - 300], [c - 10, c + 10], [c + 10, c + 10]]), "deck",
                 "secondary", None, 1.0, 4.0, None, None, lane=4.0),
          Member(("hi", "deck", "0"), _line(c + 10, c + 10, c + 10, c - 300, 10.0), "deck", "secondary", None, 3.0, 4.0,
                 None, None, lane=4.0)]
    pl = _Planner(ms)
    pl.region = (12, -3)
    with pytest.raises(solve.NotSolved) as e:
        region.block(pl, 0, 0)
    msg = str(e.value)
    la, lo, _ = pl.frame.enu_to_geodetic(np.array([c]), np.array([c]), 0.0)
    assert region.where_of(msg) == [((12, -3), (0, 0), (round(float(la[0]), 5), round(float(lo[0]), 5)))], msg
    assert "\n" not in msg
    named = "\n".join(region.conflict(pl, 0, 0))
    assert "clearance" in named and "mid" in named, named
    assert region.conflict(_Planner(_city(-800, 800)), 0, 0) == []
