"""grade3d.decks: a road on the ground over a tube is a tunnel by default, a deck over the tube where the terrain has no
room for that: the tube's opening within MOUTH_M of its edge, or the cover over the vault under SOIL_M."""
import numpy as np

import linenet
from gradeshapes import Member
from grade3d import decks, ground, laws, layers, network, problem, samples, solve


def _line(x0, y0, x1, y1, n=11):
    return np.stack([np.linspace(x0, x1, n), np.linspace(y0, y1, n)], axis=1)


def _m(key, line, kind="ground", cls="secondary", level=0.0):
    return Member(key, np.asarray(line, np.float64), kind, cls, None, level, 4.0, None, None, lane=4.0)


def setup_function(_f):
    linenet.reset()


def _decks(ms, elev):
    net = network.build(ms)
    sm = samples.sample(net, layers.order(net))
    g = ground.smooth(sm, ground.read(elev, sm))
    pr = problem.pose(net, sm, laws.lay(net, sm, g))
    z = solve.solve(pr).z
    return decks.find(net, sm, pr, z)


def _tube(x0, x1, portal_w, portal_e):
    """A road along x from x0 to x1, in its tunnel between portal_w and portal_e (its approaches on the ground)."""
    return [_m("app_w", _line(x0, 0, portal_w, 0)), _m("tube", _line(portal_w, 0, portal_e, 0), "tunnel", level=-1.0),
            _m("app_e", _line(portal_e, 0, x1, 0))]


def test_a_street_by_the_portal_is_a_deck():
    # (the street 3 m from the west portal: no room for the opening between them)
    ms = _tube(-600, 600, -10, 300) + [_m("street", _line(-3, -200, -3, 200))]
    got = _decks(ms, lambda xy: np.full(len(xy), 10.0))
    (fid, a, b), = got
    assert fid == "street"
    ys = sorted([a[1], b[1]])
    assert ys[0] < -4.0 and ys[1] > 4.0 and abs(a[0] + 3) < 1e-6 and abs(b[0] + 3) < 1e-6


def test_a_skewed_crossing_clears_the_open_lanes_with_square_ends():
    # (the street crossing the tube at 45 degrees 6 m from its west portal: its south-west end's acute corner lies
    # beside the open road west of the portal, so that end reaches the street's half width times the cotangent further
    # and both its corners are clear of the road's half and the pad; the north-east end's acute corner lies over the
    # tube, east, and that end is as before, #187)
    ms = _tube(-600, 600, -6, 300) + [_m("street", _line(-200, -200, 200, 200))]
    (fid, a, b), = _decks(ms, lambda xy: np.full(len(xy), 10.0))
    assert fid == "street"
    sw, ne = (a, b) if a[0] < b[0] else (b, a)
    u = (ne - sw) / np.hypot(*(ne - sw))
    n = np.array([-u[1], u[0]])
    for corner in (sw + 4.0 * n, sw - 4.0 * n):
        assert abs(corner[1]) >= 4.0 + problem.CLEAR_PAD_M - 0.3, corner
    s45 = np.sin(np.radians(45.0))
    H = 4.0 + problem.CLEAR_PAD_M
    assert abs(float(np.hypot(*sw)) - (H + 4.0 * s45) / s45) < 0.5
    assert abs(float(np.hypot(*ne)) - H / s45) < 0.5


def test_a_longer_end_stops_where_another_roads_band_begins():
    # (as above, a road along y = -14 beside the tube: the street's carriageway, 4 m each side, reaches its 4 m half
    # 8.5 m along from the crossing, short of the 11.8 m the open lanes ask; the south-west end stops there, where the
    # junction sets the heights, the user's "Stop at other roads", #187)
    ms = _tube(-600, 600, -6, 300) + [_m("street", _line(-200, -200, 200, 200)), _m("side", _line(-200, -14, 200, -14))]
    got = [d for d in _decks(ms, lambda xy: np.full(len(xy), 10.0)) if d[0] == "street"]
    (_fid, a, b), = got
    sw, ne = (a, b) if a[0] < b[0] else (b, a)
    s45 = np.sin(np.radians(45.0))
    H = 4.0 + problem.CLEAR_PAD_M
    far = 6.0 / s45
    assert H / s45 < far < (H + 4.0 * s45) / s45
    assert abs(float(np.hypot(*sw)) - far) <= decks.ALONE_STEP_M + 0.05, sw
    assert abs(float(np.hypot(*ne)) - H / s45) < 0.5


def test_a_street_over_the_middle_of_a_deep_tube_is_a_tunnel():
    # (a hill 15 m over the tube's line: the street over it has the cover, the portals far)
    def hill(xy):
        return 10.0 + 15.0 * np.clip(1.0 - np.abs(xy[:, 0]) / 250.0, 0.0, 1.0)
    ms = _tube(-600, 600, -250, 250) + [_m("street", _line(0, -200, 0, 200))]
    assert _decks(ms, hill) == []


def test_a_deck_over_a_tube_is_drawn_as_deep_as_the_roof_the_solve_held():
    # (the solve stands a road on the ground the tube's headroom and COVER_M of roof over its floor; the deck made of
    # it there is that roof, whatever its length: by its span the SR17's 40 m deck over Via Aldo Moro at Popoli drew
    # 1.83 m of slab and girders in that 1 m, 3.9 m over the street, #193. A deck the solve laid as a deck keeps the
    # depth of its span, which the solve held)
    from types import SimpleNamespace
    from unittest import mock

    import gradeshapes
    import grading
    import roads
    from test_roads import FRAME, features

    xy = np.stack([np.linspace(-40.0, 40.0, 21), np.zeros(21)], axis=1)
    # (a car park's storey, a deck lying on its car park's limit lines, is drawn on its slab: the user, 2026-12-04, #318)
    park = [(xy, roads.CarPark(roads.CAR_PARK_HEADROOM_M))]
    for laid, want, lims in ((["set"] * 21, gradeshapes.COVER_M, []), ([None] + ["set"] * 20, gradeshapes.COVER_M, []),
                             (["deck"] * 21, None, []), (["set"] * 3 + ["deck"] * 18, None, []),
                             (["deck"] * 21, gradeshapes.CAR_PARK_SLAB_M, park),
                             (["deck"] * 21, None, [(xy, 2.3)])):
        pl = SimpleNamespace(frame=FRAME, _shape_at=lambda a, b, fid, modes, laid=laid: (np.full(len(a), 16.0), laid),
                             _cell_enu=lambda k, lims=lims: {"height_limits": lims})
        store = SimpleNamespace(planners_of=lambda la, lo, pl=pl: [(pl, 0)])
        with mock.patch.object(grading, "_ACTIVE_STORE", store), mock.patch.object(grading, "_SOLVED_DECK_FIDS", {"up"}):
            (z, depth), = grading._deck_z_hook(FRAME, [xy], ["up"])
        assert depth == want, (laid[:4], depth)
        assert np.allclose(z, 16.0, atol=1e-3)

    f = features([[(-100, 0), (100, 0)], [(0, -60), (0, 60)]], ["primary", "residential"], levels=[(0, 1.0, 0.3, 0.7)],
                 ids=["up", "low"])

    def built(depth):
        def hook(frame, lines, fids):
            return [(np.full(len(ln), 16.0), depth) if fid == "up" else None for ln, fid in zip(lines, fids)]
        with mock.patch.object(roads, "DECK_Z_HOOK", hook):
            bp = roads.BridgeProfiles(FRAME, lambda key: f, lambda la, lo: np.full(np.shape(la), 10.0))
            zs = [z for fid, _sp, _xy, z, _lon in bp.parts([f], (-500, -500, 500, 500)) if fid == "up"]
            return bp.depth_of("up"), zs
    own, zs = built(None)
    assert zs and all(np.allclose(z, 16.0) for z in zs)
    assert own > gradeshapes.COVER_M + 0.1, own            # (the depth of its span, roads.deck_depth: 1.2 m)
    roof, zs = built(gradeshapes.COVER_M)
    assert zs and all(np.allclose(z, 16.0) for z in zs)
    assert roof == gradeshapes.COVER_M


def test_a_thin_cover_far_from_the_portals_is_kept_by_the_tube_going_down():
    # (flat ground, the portals 250 m off: the tube goes down under the street to keep SOIL_M over its vault, and the
    # street on the ground is its cover, no deck. Was: a deck over the tube, held by the clearance alone, opened under
    # it as its roof; near Fuji that laid a deck the map does not have with a cut beside it, #526: the coordinator's
    # decision, invariants 3 and 4)
    ms = _tube(-600, 600, -250, 250) + [_m("street", _line(0, -200, 0, 200))]
    net = network.build(ms)
    sm = samples.sample(net, layers.order(net))
    g = ground.smooth(sm, ground.read(lambda xy: np.full(len(xy), 10.0), sm))
    pr = problem.pose(net, sm, laws.lay(net, sm, g))
    z = solve.solve(pr).z
    assert decks.find(net, sm, pr, z) == []
    clear = [(c, w) for c, (w, _k) in zip(pr.couplings, pr.why) if w == "clear"]
    assert clear
    for (pu, iu, pl, il, _kind, need), _w in clear:
        assert z[sm.off[pu] + iu] - z[sm.off[pl] + il] >= need - 1e-6
        assert need >= decks.SOIL_M
