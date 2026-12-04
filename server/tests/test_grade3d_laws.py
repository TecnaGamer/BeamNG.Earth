"""grade3d.laws: each path's grade and vertical curve by class and speed (a track's by its city), and what moving each
sample off its terrain costs: its length, its width and its speed squared; nothing for a deck, a tunnel, or where two
lines are stacked."""
import numpy as np

import linenet
from gradeshapes import Member, TRAIN_HALF_M
from grade3d import laws, layers, network, samples


def _line(x0, y0, x1, y1, n=11):
    return np.stack([np.linspace(x0, x1, n), np.linspace(y0, y1, n)], axis=1)


def _m(key, line, kind="ground", cls="secondary", kmh=None, level=0.0, half=4.0):
    return Member(key, np.asarray(line, np.float64), kind, "rail" if kind.startswith("rail") else cls, kmh, level,
                  half, None, None, lane=TRAIN_HALF_M if kind.startswith("rail") else half)


def setup_function(_f):
    linenet.reset()


def _lay(ms, elev=None):
    net = network.build(ms)
    sm = samples.sample(net, layers.order(net))
    g = np.full(len(sm), 10.0) if elev is None else elev(sm.xy)
    return net, sm, laws.lay(net, sm, g)


def _p(net, key):
    return net.at[[str(m.key) for m in net.members].index(key)][0]


def test_a_faster_road_has_the_gentler_laws_and_costs_more_to_move():
    net, sm, lw = _lay([_m("mw", _line(0, 0, 500, 0), cls="motorway", kmh=110),
                        _m("st", _line(0, 300, 500, 300), cls="residential", kmh=30)])
    mw, st = _p(net, "mw"), _p(net, "st")
    assert lw.grade[sm.of(mw)].max() < lw.grade[sm.of(st)].min() and lw.R[sm.of(mw)].min() > lw.R[sm.of(st)].max()
    # (a metre of road a metre off its terrain: its width times (speed / REF_KMH)^2)
    per_m = {p: lw.w[sm.of(p)][1:-1] / sm.h[p] for p in (mw, st)}
    assert np.allclose(per_m[mw], 8.0 * (110 / laws.REF_KMH) ** 2)
    assert np.allclose(per_m[st], 8.0 * (30 / laws.REF_KMH) ** 2)
    # (a major road driven over at its class's driving speed: its drive law; a street has none)
    v = laws.DRIVE_MS["motorway"]
    assert np.allclose(lw.drive[sm.of(mw)], v * v / (laws.DRIVE_LIFT_G * laws.DRIVE_G))
    assert np.all(lw.drive[sm.of(st)] == 0.0)


def test_the_drive_law_is_the_drivability_measures():
    # (#321: one law, the solve's and the measure's: its speeds, its chord and its g)
    import drivability as dv
    assert laws.DRIVE_MS == dv.SPEED_MS and laws.DRIVE_CHORD_M == dv.LIFT_HALF and laws.DRIVE_G == dv.G
    assert laws.DRIVE_LIFT_G == dv.METRICS["lift_g"][0]
    # (#500: and the step law, on every line: its change of grade at a sample)
    assert laws.STEP_LAW == dv.METRICS["step_m"][0]


def test_the_chain_s_curve_holds_the_step_law_on_every_line():
    # (#500: a street following a crest of 20 m (its terrain's own curve, AGENTS.md 3) and a service road at its class's
    # 60 m, at 4 m samples, turned 0.2 and 0.067 at one sample; the measure's step limit is 0.10)
    hump = lambda xy: 10.0 - (xy[:, 0] - 200.0) ** 2 / (2.0 * 20.0)
    net, sm, lw = _lay([_m("st", _line(0, 0, 400, 0, 101), cls="residential", kmh=30),
                        _m("sv", _line(0, 300, 400, 300, 101), cls="service")], hump)
    for key in ("st", "sv"):
        p = _p(net, key)
        ch = lw.chain(sm, p)
        turn = (ch["ds"][:-1] + ch["ds"][1:]) / 2.0 / ch["R"][1:-1]     # (the most its curve lets it turn at a sample)
        assert turn.max() <= laws.STEP_LAW + 1e-12, key
        assert np.all(ch["R"] >= lw.R[sm.of(p)])                        # (never looser than its own law)


def test_a_link_going_on_into_its_motorway_keeps_its_own_laws():
    # (Pregerson's HOV connector chained into the Century Freeway: one path, the link's stretch held to the freeway's
    # 6.5 % and 844 m curves, its block with no answer)
    net, sm, lw = _lay([_m("link", _line(0, 0, 300, 0), cls="motorway_link"),
                        _m("mw", _line(300, 0, 900, 0), cls="motorway", kmh=110)])
    (p,) = range(len(net.paths))
    x = sm.xy[sm.of(p), 0]
    link, mw = x < 299.0, x > 301.0
    keys = [str(m.key) for m in net.members]
    want_link = laws.law_of(net.members[keys.index("link")])
    want_mw = laws.law_of(net.members[keys.index("mw")])
    assert want_link[0] > want_mw[0]
    assert np.allclose(lw.grade[sm.of(p)][link], want_link[0]) and np.allclose(lw.grade[sm.of(p)][mw], want_mw[0])
    assert np.allclose(lw.R[sm.of(p)][link], want_link[1]) and np.allclose(lw.R[sm.of(p)][mw], want_mw[1])
    gl = lw.glim[sm.of(p)][:-1]
    assert np.allclose(gl[x[:-1] < 298.0], want_link[0]) and np.allclose(gl[x[:-1] > 301.0], want_mw[0])


def test_a_track_in_a_city_bends_more_and_is_slower():
    # (the city round the whole track: its city is read where it runs)
    streets = [_m("s%d" % k, _line(-450, y, 450, y, 19), cls="residential") for k, y in enumerate(range(-200, 201, 50))]
    net, sm, lw = _lay([_m("city", _line(-200, 25, 200, 25), "rail")] + streets
                       + [_m("open", _line(5000, 0, 5400, 0), "rail")])
    c, o = _p(net, "city"), _p(net, "open")
    assert lw.urban[sm.of(c)].all() and not lw.urban[sm.of(o)].any()
    assert lw.R[sm.of(c)].max() < lw.R[sm.of(o)].min() and lw.grade[sm.of(c)].min() > lw.grade[sm.of(o)].max()
    assert lw.kmh[sm.of(c)].max() < lw.kmh[sm.of(o)].min()


def test_a_track_is_in_a_city_where_it_runs_not_where_its_path_is_in_the_middle():
    # (#267, Shanghai South: a track 3.6 km long, its middle in an empty yard, held to the open country's 2.5 % under the
    # station's streets, where the track beside it was held to 3.5 %)
    streets = [_m("s%d" % k, _line(-400, y, 400, y), cls="residential") for k, y in enumerate(range(-225, 226, 25))]
    net, sm, lw = _lay([_m("track", _line(-300, 10, 3000, 10, 34), "rail")] + streets)
    p = _p(net, "track")
    x = sm.xy[sm.of(p), 0]
    city, out = x < 100.0, x > 800.0
    assert np.median(x) > 1000.0 and city.any() and out.any()
    assert lw.urban[sm.of(p)][city].all() and not lw.urban[sm.of(p)][out].any()
    assert np.allclose(lw.grade[sm.of(p)][city], laws.RAIL_CITY_GRADE)
    assert np.allclose(lw.grade[sm.of(p)][out], laws.RAIL_GRADE)
    assert lw.kmh[sm.of(p)][city].max() < lw.kmh[sm.of(p)][out].min()


def test_a_deck_and_a_tunnel_cost_nothing_to_move():
    ms = [_m("a", _line(0, 0, 100, 0)), _m("d", _line(100, 0, 300, 0), "deck", level=1.0),
          _m("b", _line(300, 0, 400, 0)), _m("t", _line(400, 0, 700, 0), "tunnel", level=-1.0),
          _m("c", _line(700, 0, 800, 0))]
    net, sm, lw = _lay(ms)
    (p,) = range(len(net.paths))
    x = sm.xy[sm.of(p), 0]
    assert np.all(lw.w[sm.of(p)][((x > 100.5) & (x < 299.5)) | ((x > 400.5) & (x < 699.5))] == 0.0)
    assert np.all(lw.w[sm.of(p)][(x > 0.5) & (x < 99)] > 0.0)


def test_under_a_deck_the_road_keeps_its_ground_and_the_deck_s_approaches_yield():
    # (AGENTS.md 3: "a road that is neither an overpass nor a tunnel stays at ground level ... it is not dug under its
    # ground, nor lifted off it, to make room for another structure"; AGENTS.md 5: the road meeting a bridge rises from
    # it within its grade limits until it meets the ground, filled under. A deck over a street: the street's samples under
    # it keep their earthwork, the deck's approaches cost nothing within the reach their grade needs to clear it, #487)
    ms = [_m("w", _line(-300, 0, -60, 0)), _m("deck", _line(-60, 0, 60, 0, 13), "deck", level=1.0),
          _m("e", _line(60, 0, 300, 0)), _m("st", _line(0, -300, 0, 300, 61))]
    net, sm, lw = _lay(ms)
    st = _p(net, "st")
    assert np.all(lw.w[sm.of(st)] > 0.0)
    road = _p(net, "w")
    x = sm.xy[sm.of(road), 0]
    w = lw.w[sm.of(road)]
    assert np.all(w[np.abs(x) < 100.0] == 0.0)            # (its approaches, within reach)
    assert np.all(w[np.abs(x) > 290.0] > 0.0)             # (far off, on its terrain)


def test_a_road_may_follow_ground_steeper_than_its_grade():
    net, sm, lw = _lay([_m("a", _line(0, 0, 400, 0, 41), cls="motorway", kmh=110)],
                       lambda xy: 10.0 + 0.2 * xy[:, 0])                   # (a 20 % slope under a motorway)
    p = _p(net, "a")
    gl = lw.glim[sm.of(p)][:-1]
    assert lw.grade[sm.of(p)].max() < 0.1 and np.allclose(gl, 0.2)


def test_a_road_on_the_ground_may_follow_its_terrain_s_own_curve_read_over_the_measure_s_chord():
    # (the user, 2026-12-04, #321: Plymouth's Normandy Hill, its class's 193 m curve tighter than nothing it drives, sank
    # 3.7 m into its hill; on a deck the class's laws hold, a major road keeps its drive law)
    hump = lambda xy: 10.0 - (xy[:, 0] - 200.0) ** 2 / (2.0 * 20.0)        # (a crest of radius 20 m)
    net, sm, lw = _lay([_m("st", _line(0, 0, 400, 0, 101), cls="residential", kmh=30),
                        _m("mw", _line(0, 300, 400, 300, 101), cls="motorway", kmh=110),
                        _m("dk", _line(0, 600, 400, 600, 101), "deck", cls="residential", kmh=30, level=1.0)], hump)
    st, mw, dk = _p(net, "st"), _p(net, "mw"), _p(net, "dk")

    def on_its_terrain(p):
        # (the road lying on its terrain, straight between its samples, within its grade and curve laws)
        sl = sm.of(p)
        ds = np.diff(sm.s[sl])
        g = np.diff(lw.t[sl]) / ds
        bend = np.abs(np.diff(g)) - (ds[:-1] + ds[1:]) / 2.0 / lw.R[sl][1:-1]
        return bool((np.abs(g) <= lw.glim[sl][:-1] + 1e-9).all() and (bend <= 1e-9).all())
    assert on_its_terrain(st) and on_its_terrain(mw)
    assert lw.R[sm.of(st)].min() < 20.0                                     # (tighter than its class's 35.7 m)
    assert lw.R[sm.of(dk)].min() > 35.0 and not on_its_terrain(dk)         # (a deck: its class's)
    v = laws.DRIVE_MS["motorway"]
    assert np.allclose(lw.drive[sm.of(mw)], v * v / (laws.DRIVE_LIFT_G * laws.DRIVE_G))


def test_the_chain_is_what_the_solve_reads():
    net, sm, lw = _lay([_m("a", _line(0, 0, 200, 0))])
    ch = lw.chain(sm, 0)
    assert set(ch) == {"t", "w", "xy", "ds", "glim", "R", "drive", "lo", "tube", "step"}
    assert len(ch["t"]) == len(ch["lo"]) == len(sm) and len(ch["ds"]) == len(ch["glim"]) == len(sm) - 1
    assert abs(ch["step"] - sm.h[0]) < 1e-12


def test_a_deck_s_approach_down_its_embankment_stands_on_the_fill_up_to_the_top():
    # (#510: Tartu mnt's decks end part-way down their embankments; priced against the slope, the approach pulled the
    # deck down 1.5 m over the street under it. From the deck's end up to where its terrain stops rising, the fill's top)
    ms = [_m("w", _line(-300, 0, -28, 0, 69)), _m("deck", _line(-28, 0, 28, 0, 15), "deck", level=1.0),
          _m("e", _line(28, 0, 300, 0, 69))]
    bank = lambda xy: 10.0 + 7.0 * np.clip((np.abs(np.asarray(xy)[:, 0]) - 20.0) / 20.0, 0.0, 1.0)
    net, sm, lw = _lay(ms, bank)
    for k in ("w", "e"):
        p = _p(net, k)
        x = sm.xy[sm.of(p), 0]
        t = lw.t[sm.of(p)]
        assert np.allclose(t[np.abs(x) > 28.5], 17.0, atol=0.05), (k, t[np.abs(x) < 45])     # (past the deck's end)
    flat = lambda xy: np.full(len(xy), 10.0)              # (on flat ground: nothing to fill)
    net, sm, lw = _lay(ms, flat)
    assert np.allclose(lw.t, 10.0)
