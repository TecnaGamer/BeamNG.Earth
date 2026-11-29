"""grading.lane_surface (#154): under a road's carriageway the ground is that road's solved surface, whatever the
grading round it did there."""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import grading  # noqa: E402


def _plan(y, z0, z1, road_half=3.5, rank=5, bank=None, **flags):
    x = np.linspace(0.0, 100.0, 21)
    p = grading.Plan(np.c_[x, np.full_like(x, y)], np.linspace(z0, z1, len(x)), road_half + 1.5, road_half=road_half)
    p.rank = rank
    if bank is not None:
        p.bank = np.full(len(x), bank)
    for k, v in flags.items():
        setattr(p, k, v)
    return p


def _at(plans, pts, lift=0.0):
    """(surface, share) at the points."""
    pts = np.asarray(pts, np.float64)
    got = grading.lane_surface(pts[:, 0], pts[:, 1], grading.PlanPack(plans), lift)
    return (np.full(len(pts), np.nan), np.zeros(len(pts))) if got is None else got


def test_the_carriageway_is_the_solved_line_its_shoulder_fades_and_its_core_ends_round():
    z, share = _at([_plan(0.0, 10.0, 20.0)], [(50, 0), (50, 3.4), (50, -3.4), (50, 4.25), (50, 5.1), (-3, 0), (-5.1, 0),
                                              (103, 0)], lift=0.04)
    assert np.allclose(z[:3], 15.04) and np.allclose(share[:3], 1.0)
    assert np.isclose(z[3], 15.04) and np.isclose(share[3], 0.5)        # (half way over its 1.5 m shoulder)
    assert share[4] == 0.0
    assert np.isclose(z[5], 10.04) and share[5] == 1.0                   # (past its end, round as the grading's core)
    assert share[6] == 0.0 and np.isclose(z[7], 20.04)


def test_a_banked_road_tilts_across_its_carriageway_toward_its_left():
    z, _share = _at([_plan(0.0, 10.0, 10.0, bank=0.05)], [(50, 2.0), (50, -2.0)])
    assert np.allclose(z, [10.1, 9.9])


def test_overlapping_carriageways_at_one_level_go_from_one_surface_to_the_other_with_no_step():
    # (two roads 4 m apart, 3.5 m half carriageways: the solve left them 1 m apart where their lanes overlap, #155)
    plans = [_plan(0.0, 10.0, 10.0), _plan(4.0, 11.0, 11.0)]
    y = np.linspace(-3.0, 7.0, 101)
    z, share = _at(plans, np.c_[np.full_like(y, 50.0), y])
    assert np.allclose(share, 1.0)
    assert np.isclose(z[np.argmin(abs(y - 2.0))], 10.5)
    assert np.abs(np.diff(z)).max() < 0.05          # (no ledge anywhere across)


def test_where_two_levels_overlap_the_point_is_the_road_s_it_lies_deepest_in():
    # (A20: a small road 9.4 m under the motorway where the map's bridge ends short of it: the motorway keeps its own)
    z, _share = _at([_plan(0.0, 34.0, 34.0, road_half=7.0), _plan(1.0, 24.6, 24.6, road_half=1.75)], [(50, 0), (50, 1)])
    assert np.allclose(z, 34.0)
    # (two roads 6 m apart at two levels, their 5 m cores overlapping by 4 m: split at its middle, 3 m from each)
    plans = [_plan(0.0, 34.0, 34.0), _plan(6.0, 24.0, 24.0)]
    z, share = _at(plans, [(50, 2.9), (50, 3.1)])
    assert np.allclose(z, [34.0, 24.0]) and np.allclose(share, 1.0)


def test_a_covered_tube_and_what_is_no_road_hold_no_surface():
    _z, share = _at([_plan(0.0, 5.0, 5.0, tunnel_section=True), _plan(20.0, 5.0, 5.0, rank=grading.GRADE_RANK_NONE)],
                    [(50, 0), (50, 20)])
    assert np.allclose(share, 0.0)
