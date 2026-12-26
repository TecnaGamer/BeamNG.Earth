"""server/evals/earth_eval.py and earth_view's surface grid: the before / after numbers, the diff picture, the junction set's arguments;
no Earth tree needed.

    python -m pytest tests
"""
import json
import os
import subprocess
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import earth_eval as ee  # noqa: E402
import earth_view as ev  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_default_history(tmp_path, monkeypatch):
    monkeypatch.setattr(ee, "DEFAULT_HISTORY", str(tmp_path / "history-default.json"))


def quad(x0, y0, x1, y1, z):
    a, b, c, d = (x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z)
    return np.array([[a, b, c], [a, c, d]], np.float64)


def scene(deck_z=4.0, road_z=0.0):
    tris = np.concatenate([quad(-10, -10, 10, 10, 0.0), quad(-2, -10, 2, 10, road_z), quad(-2, 5, 2, 8, deck_z)])
    return tris, np.array([ev.GROUND] * 2 + [ev.ROAD] * 2 + [ev.DECK] * 2, np.int8)


def test_the_surface_grid_sees_the_deck_over_the_road_over_the_ground_south_first():
    tris, cls = scene()
    c, z = ev.surface_grid(tris, cls, (-10, -10, 10, 10), step=0.5)
    assert c.shape == (40, 40)
    assert c[2, 2] == ev.GROUND and abs(z[2, 2]) < 1e-6           # (south west corner)
    assert c[2, 20] == ev.ROAD and abs(z[2, 20]) < 1e-6           # the road wins over the ground it lies on
    assert c[30, 20] == ev.DECK and abs(z[30, 20] - 4.0) < 1e-6   # y = 5.25: the deck, at its own height
    assert c[30, 2] == ev.GROUND


def test_nothing_drawn_is_class_minus_one_and_nan():
    c, z = ev.surface_grid(quad(0, 0, 5, 5, 1.0), np.array([ev.ROAD] * 2, np.int8), (-5, -5, 5, 5), step=1.0)
    assert c[0, 0] == -1 and np.isnan(z[0, 0]) and c[7, 7] == ev.ROAD


def grids(**kw):
    tris, cls = scene(**kw)
    return ev.surface_grid(tris, cls, (-10, -10, 10, 10), step=0.5)


def test_the_same_tree_is_the_same():
    r = ee.compare(grids(), grids())
    assert not r["changed"] and r["kind_changed"] == 0.0 and r["ground"]["max"] == 0.0 and r["deck"]["n"] > 0


def test_a_deck_lowered_is_changed_and_measured():
    r = ee.compare(grids(), grids(deck_z=2.5))
    assert r["changed"] and r["kind_changed"] == 0.0
    assert abs(r["deck"]["max"] - 1.5) < 1e-6 and r["road"]["max"] < 1e-6


def test_a_small_move_is_minor_not_changed():
    r = ee.compare(grids(), grids(deck_z=4.1))
    assert r["verdict"] == "minor" and not r["changed"]
    assert ee.compare(grids(), grids())["verdict"] == "same"


def test_a_deck_gone_changes_what_the_surface_is():
    tris, cls = scene()
    after = ev.surface_grid(tris[:4], cls[:4], (-10, -10, 10, 10), step=0.5)
    r = ee.compare(grids(), after)
    assert r["changed"] and r["kind_changed"] > 0.0


def test_the_diff_image_is_white_where_same_red_where_risen_grey_where_changed():
    b = grids()
    a = grids(deck_z=6.0)
    img = ee.diff_image(b, a, 80, 80, ee.SAME_M)
    assert img.shape == (80, 80, 3)
    assert (img[75, 5] == 1.0).all()                       # south west: the ground, the same (north up: last rows south)
    red = img[80 - 31 * 2, 40]                             # the deck (row 30 of the grid, south first, 2 px a sample)
    assert red[0] > 0.8 and red[1] < 0.6 and red[2] < 0.6
    tris, cls = scene()
    gone = ee.diff_image(b, ev.surface_grid(tris[:4], cls[:4], (-10, -10, 10, 10), step=0.5), 80, 80)
    assert np.allclose(gone[80 - 31 * 2, 40], ee.KIND_RGB)


def test_junction_args_anchor_point_and_lines():
    j = {"name": "p", "at": [-31.889125, 115.91902], "radius": 80}
    args = ee.junction_args(j)
    assert "--anchor=-31.89,115.92" in args and "--at=-31.889125,115.91902" in args
    assert args[args.index("--aid") + 1] == "9" and args[args.index("--radius") + 1] == "80.0"
    j = {"name": "q", "anchor": [42.17, 13.83], "aid": 2, "q": 0.015625, "xy": [-446, 880],
         "geometry": ["geometry/ss1.json"]}
    args = ee.junction_args(j)
    assert "--xy=-446,880" in args and args[args.index("--q") + 1] == "0.015625"
    assert os.path.isfile(args[args.index("--geometry") + 1])


def test_the_set_is_well_formed():
    js = ee.load_set(ee.DEFAULT_SET)
    names = [j["name"] for j in js]
    assert len(names) == len(set(names)) >= 5
    for j in js:
        assert j.get("what") and ("at" in j or ("xy" in j and "anchor" in j))
        ee.junction_args(j)
    assert any(abs(j.get("at", [0, 0])[0] - 35.463744) < 1e-6 for j in js)       # (Yokohama)


def test_the_report_names_every_junction(tmp_path):
    class A:
        before, after, out = "b", "a", str(tmp_path)
    r1 = {"name": "x", **ee.compare(grids(), grids(deck_z=2.0))}
    r2 = {"name": "y", "error": "earth_view exited 1"}
    table = ee.write_report([r1, r2], A)
    assert "| x | **changed** |" in table and "| y | error" in table
    data = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert [j["name"] for j in data["junctions"]] == ["x", "y"]


def test_the_before_side_comes_from_a_former_run_when_given(tmp_path):
    import types
    a = types.SimpleNamespace(out=str(tmp_path / "run"), before_from=str(tmp_path / "upstream"))
    assert ee.side_dir(a, "x", "before") == os.path.join(a.before_from, "x", "before")
    assert ee.side_dir(a, "x", "after") == os.path.join(a.out, "x", "after")
    a.before_from = None
    assert ee.side_dir(a, "x", "before") == os.path.join(a.out, "x", "before")


def test_a_missing_captured_before_side_is_an_error_not_a_build(tmp_path):
    import types
    a = types.SimpleNamespace(out=str(tmp_path / "run"), before_from=str(tmp_path / "upstream"))
    logs = []
    err = ee.build_side({"name": "x"}, "before", "unused-tree", a, logs.append)
    assert err and "no before side" in err
    os.makedirs(tmp_path / "upstream" / "x" / "before")
    (tmp_path / "upstream" / "x" / "before" / "view_surface.npz").write_bytes(b"")
    assert ee.build_side({"name": "x"}, "before", "unused-tree", a, logs.append) is None


def test_the_page_lists_the_worst_junction_first_with_both_sides(tmp_path):
    import eval_page
    from PIL import Image
    run = tmp_path / "run"
    run.mkdir()
    rows = [{"name": "clean", "what": "a", "changed": False, "verdict": "same",
             "checks": {"vehicles_hit": [2, 0], "crossings_cut": [0, 0]}},
            {"name": "bad", "what": "b", "changed": True, "worse": ["vehicles_hit"],
             "checks": {"vehicles_hit": [1, 5], "crossings_cut": [0, 1]}}]
    (run / "report.json").write_text(json.dumps({"before": str(tmp_path), "after": str(tmp_path), "junctions": rows}))
    Image.new("RGB", (8, 8)).save(run / "bad.png")
    page = eval_page.build(str(run), str(tmp_path / "page"))
    doc = open(page, encoding="utf-8").read()
    assert doc.index('id="bad"') < doc.index('id="clean"')
    assert "img/bad.jpg" in doc and (tmp_path / "page" / "img" / "bad.jpg").is_file()
    assert "1 &rarr; <b>5</b>" in doc and "3 &rarr; 5" in doc     # (a row, and the column's totals)


def test_the_page_says_why_a_side_failed(tmp_path):
    # (the report says only that earth_view exited: the page reads the side's log for the exception and its detail)
    import eval_page
    run = tmp_path / "run"
    (run / "x" / "after").mkdir(parents=True)
    (run / "x" / "after" / "view.log").write_text(
        "building road tile (0, 4) ...\nTraceback (most recent call last):\n  File \"a.py\", line 1, in <module>\n"
        "grade3d.solve.NotSolved: grade3d: block [0.0, 0.0, 1500.0, 1500.0] has no answer: these cannot hold:\n"
        "  clearance 5.15 m at (1.0, 2.0): [a] over [b]\n  grade 0.120 of [c]\nwrote nothing\n", encoding="utf-8")
    rows = [{"name": "x", "what": "w", "error": "earth_view exited 1 (see after/view.log)"}]
    (run / "report.json").write_text(json.dumps({"before": str(tmp_path), "after": str(tmp_path), "junctions": rows}))
    assert eval_page.failure(str(run), "x") == [("after", [
        "grade3d.solve.NotSolved: grade3d: block [0.0, 0.0, 1500.0, 1500.0] has no answer: these cannot hold:",
        "  clearance 5.15 m at (1.0, 2.0): [a] over [b]", "  grade 0.120 of [c]"])]
    doc = open(eval_page.build(str(run), str(tmp_path / "page")), encoding="utf-8").read()
    assert "after: grade3d: block [0.0, 0.0, 1500.0, 1500.0] has no answer" in doc
    assert "<pre>" in doc and "clearance 5.15 m at (1.0, 2.0): [a] over [b]" in doc and "wrote nothing" not in doc


def test_a_before_only_capture_builds_no_after_side(tmp_path, monkeypatch):
    import types
    built = []
    monkeypatch.setattr(ee, "build_side", lambda j, side, tree, a, log, res=None: built.append(side))
    a = types.SimpleNamespace(out=str(tmp_path), before="b", after="a", sides=["before"])
    res = ee.run_junction({"name": "x"}, a, lambda m: None)
    assert built == ["before"] and "error" not in res


def test_a_sides_timing_is_its_build_and_the_solver_passes_it_logged(tmp_path):
    side = tmp_path / "after"
    (side / "data").mkdir(parents=True)
    (side / "data" / "timing.json").write_text(json.dumps({"block_s": 100.0, "tiles_s": 50.0, "tiles": 3}))
    (side / "view.log").write_text(
        "WARNING earthd.grading: grading: road laws 14/1/2: 3 of 9 plans changed, 4 chains, 2 couplings, 99 samples, "
        "1 networks (0 infeasible, left as they are), 1.50 s\n"
        "WARNING earthd.grading: grading: SHAPES pid 7 region 14/1/2: 9 cells, 5 members, 1 systems (0 infeasible, left "
        "as they are), 1 roads graded, find 0.25 s, solve 2.25 s\n")
    t = ee.load_timing(str(side))
    assert t["build_s"] == 150.0 and t["laws_s"] == 1.5 and t["shapes_s"] == 2.5 and t["solver_s"] == 4.0
    assert ee.load_timing(str(tmp_path / "none")) == {}


def test_the_report_shows_each_side_drivability_when_measured(tmp_path):
    import types
    a = types.SimpleNamespace(before="b", after="a", out=str(tmp_path), side_limit=600.0)
    r1 = {"name": "x", **ee.compare(grids(), grids()),
          "drivability": {"before": {"score": 4.0, "steps": 2, "bad": 1},
                          "after": {"score": 1.0, "steps": 0, "bad": 0}}}
    r2 = {"name": "y", "error": "earth_view exited 1"}
    ee.write_report([r1, r2], a)
    md = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "## Drivability" in md and "| x | 4 | 1 | -3.00 | 2 | 0 | 1 → 0 |" in md
    assert "| **total** | 4.00 | 1.00 | -3.00 | | | |" in md
    data = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert data["junctions"][0]["drivability"]["after"]["score"] == 1.0


def test_drivability_without_a_tree_is_an_error_not_a_crash(tmp_path):
    import types
    a = types.SimpleNamespace(cache=None)
    r = ee.measure_drivability({"name": "x"}, "before", None, a, str(tmp_path), lambda m: None)
    assert "error" in r


def test_the_build_time_table_has_the_change_and_the_total():
    rows = ee.timing_rows([{"name": "j", "timing": {"before": {"build_s": 100.0}, "after": {"build_s": 130.0, "solver_s": 20.0}}},
                           {"name": "k", "timing": {"before": {}, "after": {"build_s": 50.0}}}])
    assert "| j | 100.0 | 130.0 | +30 % | 20.0 | - |" in rows
    assert "| k | - | 50.0 | - | - | - |" in rows
    assert "| **total** | 100 | 130 | +30 % | 20 | |" in rows


def test_a_watched_build_is_stopped_at_its_first_failing_line(tmp_path):
    # (--fail-fast: Shanghai solved on two hours past its first infeasible system)
    script = ("import sys, time\nprint('building', flush=True)\n"
              "print('ERROR earthd.grading: grading: SHAPES infeasible system in region 14/1/2', flush=True)\n"
              "time.sleep(120)\n")
    t = __import__("time").time()
    rc, line, timed, _spy = ee.run_watched([sys.executable, "-c", script], str(tmp_path / "view.log"), dict(os.environ),
                                     str(tmp_path), ee.FAIL_LINES)
    assert "infeasible system" in line
    assert __import__("time").time() - t < 60, "stopped, not waited for"
    assert "building" in (tmp_path / "view.log").read_text(encoding="utf-8")


def test_an_unwatched_or_clean_build_runs_to_its_end(tmp_path):
    script = "print('WARNING region 1: 5 systems (0 infeasible, left as they are)')\n"
    for watch in (None, ee.FAIL_LINES):
        rc, line, timed, _spy = ee.run_watched([sys.executable, "-c", script], str(tmp_path / "view.log"), dict(os.environ),
                                         str(tmp_path), watch)
        assert rc == 0 and line is None and not timed


def _gone(pid):
    """Whether no process has pid."""
    import subprocess
    if sys.platform == "win32":
        return str(pid) not in subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True).stdout
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def _fake_earth_view(tmp_path, monkeypatch, body):
    """A folder with an earth_view.py that is `body`, as earth_eval's HERE: build_side starts it as it starts earth_view."""
    here = tmp_path / "here"
    here.mkdir()
    (here / "earth_view.py").write_text(body, encoding="utf-8")
    monkeypatch.setattr(ee, "HERE", str(here))
    monkeypatch.setenv("BNGE_HEAVY_LOCK_PATH", str(tmp_path / "heavy.lock"))


def _side_args(tmp_path, limit):
    import types
    return types.SimpleNamespace(out=str(tmp_path / "out"), image="10x10", views="top", reuse=False, no_buildings=False,
                                 cache=None, before_from=None, side_limit=limit, before="b", after="a")


def test_a_build_past_its_limit_is_stopped_with_its_processes(tmp_path):
    # (invariant 13: a side stops at its limit; the process it started, as earth_view starts Earth's server, goes too)
    import time
    script = ("import subprocess, sys, time\n"
              "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
              f"open(r'{tmp_path / 'child.pid'}', 'w').write(str(c.pid))\n"
              "time.sleep(120)\n")
    t = time.time()
    for watch in (None, ee.FAIL_LINES):
        rc, line, timed, _spy = ee.run_watched([sys.executable, "-c", script], str(tmp_path / "view.log"), dict(os.environ),
                                         str(tmp_path), watch, 2.0)
        assert timed and line is None
    assert time.time() - t < 2 * (2.0 + 2 * ee.WATCH_S) + 5, "stopped, not waited for"
    time.sleep(1.0)
    assert _gone(int((tmp_path / "child.pid").read_text()))


def test_a_side_past_its_limit_returns_the_timed_out_error_with_its_fake_and_child_gone(tmp_path, monkeypatch):
    import time
    _fake_earth_view(tmp_path, monkeypatch, (
        "import subprocess, sys, time\n"
        "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open(r'{tmp_path / 'fake.pid'}', 'w').write('%d %d' % (__import__('os').getpid(), c.pid))\n"
        "time.sleep(60)\n"))
    logs, res = [], {}
    t = time.time()
    err = ee.build_side({"name": "j", "at": [1.0, 2.0]}, "after", "tree", _side_args(tmp_path, 2.0), logs.append, res)
    assert time.time() - t < 2 + 2 * ee.WATCH_S + 10      # (the limit, two polls, the process's start and the lock)
    assert err == "timed out at 2 s (a critical zone)"
    assert res["timed_out"] == ["after"] and res["seconds"]["after"] >= 2.0
    assert any("after: timed out after" in m for m in logs)
    time.sleep(1.0)
    assert all(_gone(int(p)) for p in (tmp_path / "fake.pid").read_text().split())
    assert ee.red({"error": err})


def test_a_side_that_ends_in_time_has_its_seconds_and_no_timeout(tmp_path, monkeypatch):
    _fake_earth_view(tmp_path, monkeypatch, "import time\ntime.sleep(0.5)\n")
    logs, res = [], {}
    assert ee.build_side({"name": "j", "at": [1.0, 2.0]}, "after", "tree", _side_args(tmp_path, 60.0), logs.append, res) is None
    assert res["timed_out"] == [] and 0.4 <= res["seconds"]["after"] < 30.0
    assert ee.build_side({"name": "j", "at": [1.0, 2.0]}, "after", "tree", _side_args(tmp_path, 60.0), logs.append) is None


def test_the_report_lists_a_timed_out_junction_first_and_the_gate_names_what_ran_over(tmp_path):
    import types
    a = types.SimpleNamespace(before="b", after="a", out=str(tmp_path), side_limit=600.0)
    slow = {"name": "slow", "error": "timed out at 600 s (a critical zone)", "timed_out": ["after"],
            "seconds": {"before": None, "after": 601.2}, "timing": {"before": {}, "after": {}}}
    late = {"name": "late", "error": "x", "timed_out": [], "seconds": {"before": None, "after": 130.0}}
    fast = {"name": "fast", "error": "x", "timed_out": [], "seconds": {"before": None, "after": 20.0}}
    ee.write_report([fast, slow, late], a)
    data = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert data["timed_out"] == [{"junction": "slow", "sides": ["after"], "limit_s": 600.0}]
    assert data["gate"]["over_120_s"] == ["slow", "late"]
    md = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert md.index("## Timed out") < md.index("| junction |") and "**slow**" in md.split("## ")[1]
    assert "| late |" in md and "**130 (over 120 s)**" in md and "| slow | " in md and "**timed out**" in md
    assert "| fast | - | - | - | - | 20 |" in md


def test_the_history_records_a_timed_out_junction_and_it_runs_first_next_time(tmp_path, monkeypatch):
    def fake(j, a, log):
        return {"name": j["name"], "error": "timed out at 600 s (a critical zone)", "timed_out": ["after"]} \
            if j["name"] == "b" else {"name": j["name"], "checks": {"vehicles_hit": [0, 0]}}
    monkeypatch.setattr(ee, "run_junction", fake)
    monkeypatch.setattr(ee, "load_set", lambda p: [{"name": n} for n in ("a", "b")])
    monkeypatch.setattr(ee, "write_report", lambda results, a: "report")
    monkeypatch.setenv("BNGE_HEAVY_LOCK_PATH", str(tmp_path / "heavy.lock"))
    hist = tmp_path / "h.json"
    ee.main(["--before", str(tmp_path), "--after", str(tmp_path), "--out", str(tmp_path / "o"), "--history", str(hist)])
    h = json.loads(hist.read_text())
    assert h["b"]["timed_out"] and h["b"]["red"] and not h["a"]["timed_out"]
    assert [j["name"] for j in ee.fail_first([{"name": "a"}, {"name": "b"}], h)] == ["b", "a"]


def test_red_is_an_error_or_a_hit_or_a_cut_after_the_change():
    assert ee.red({"error": "failed early: x"}) == "failed early: x"
    assert ee.red({"checks": {"vehicles_hit": [3, 0], "crossings_cut": [0, 0], "overview_crossings_cut": [None, None]}}) is None
    assert "2 " in ee.red({"checks": {"vehicles_hit": [0, 0], "crossings_cut": [0, 2]}})


def test_the_junctions_red_last_time_run_first_the_quickest_first():
    js = [{"name": n} for n in ("green", "new", "heavy_red", "quick_red")]
    hist = {"green": {"red": False, "s": 10}, "heavy_red": {"red": True, "s": 10000}, "quick_red": {"red": True, "s": 300}}
    assert [j["name"] for j in ee.fail_first(js, hist)] == ["quick_red", "heavy_red", "new", "green"]


def test_fail_fast_stops_at_the_first_red_junction_and_writes_the_history(tmp_path, monkeypatch):
    ran = []

    def fake(j, a, log):
        ran.append(j["name"])
        return {"name": j["name"], "checks": {"vehicles_hit": [0, 1 if j["name"] == "b" else 0]}}
    monkeypatch.setattr(ee, "run_junction", fake)
    monkeypatch.setattr(ee, "load_set", lambda p: [{"name": n} for n in ("a", "b", "c")])
    monkeypatch.setattr(ee, "write_report", lambda results, a: "report")
    # (a lock of its own: the machine's is an eval build's or drivability's for hours, and the test waited behind it)
    monkeypatch.setenv("BNGE_HEAVY_LOCK_PATH", str(tmp_path / "heavy.lock"))
    hist = tmp_path / "h.json"
    rc = ee.main(["--before", str(tmp_path), "--after", str(tmp_path), "--out", str(tmp_path / "o"), "--fail-fast",
                  "--history", str(hist)])
    assert rc == 1 and ran == ["a", "b"]
    h = json.loads(hist.read_text())
    assert h["b"]["red"] and not h["a"]["red"] and "c" not in h
    ran.clear()
    ee.main(["--before", str(tmp_path), "--after", str(tmp_path), "--out", str(tmp_path / "o2"), "--fail-fast",
             "--history", str(hist)])
    assert ran == ["b"], "the red one first next time, and stopped there"


def test_both_pages_list_what_timed_out_first_with_the_after_wall_column(tmp_path):
    import types
    import eval_page
    import junction_page as jp
    a = types.SimpleNamespace(before=str(tmp_path), after=str(tmp_path), out=str(tmp_path), side_limit=600.0)
    slow = {"name": "slow", "error": "timed out at 600 s (a critical zone)", "timed_out": ["after"],
            "seconds": {"before": None, "after": 601.2}, "timing": {"before": {"build_s": 50.0}, "after": {"build_s": 90.0}}}
    ok = {"name": "ok", "what": "w", "changed": False, "verdict": "same", "kind_changed": 0.0, "timed_out": [],
          "seconds": {"before": None, "after": 30.0}, "timing": {"before": {"build_s": 50.0}, "after": {"build_s": 60.0}},
          "ground": {"max": 0.0, "p99": 0.0, "n": 0}, "road": {"max": 0.0, "p99": 0.0, "n": 0},
          "deck": {"max": 0.0, "p99": 0.0, "n": 0}, "rail": {"max": 0.0, "p99": 0.0, "n": 0},
          "checks": {"vehicles_hit": [0, 0]}}
    ee.write_report([ok, slow], a)
    (tmp_path / "eval.log").write_text("", encoding="utf-8")
    jp.build(str(tmp_path), str(tmp_path / "jp"), "abc", "", str(tmp_path / "eval.log"))
    doc = (tmp_path / "jp" / "index.html").read_text(encoding="utf-8")
    assert doc.index("<h2>Timed out</h2>") < doc.index("<h2>Results") and "timed out at 600 s (after side)" in doc
    assert "after wall (s)" in doc
    page = eval_page.build(str(tmp_path), str(tmp_path / "ep"))
    doc = open(page, encoding="utf-8").read()
    assert doc.index("<h2>Timed out</h2>") < doc.index("Build time") and "after side stopped at 600 s" in doc
    assert "after wall (s)" in doc


def _iteration_args(tmp_path, extra=()):
    base = tmp_path / "base.json"
    if not base.exists():
        base.write_text(json.dumps({"junctions": []}), encoding="utf-8")
    args = ["--before", str(tmp_path), "--after", str(tmp_path), "--out", str(tmp_path / "o"), "--mode", "iteration",
            "--baseline", str(base), *extra]
    if "--history" not in args:
        args += ["--history", str(tmp_path / "history.json")]
    return args


def _ok_solve(js, cache, timeout, answers, log):
    return {js[0][0]: {"status": "ok", "failures": [], "seconds": 0.1}}


def _ok_result(name):
    return {"name": name, "checks": {"vehicles_hit": [0, 0], "crossings_cut": [0, 0], "overview_crossings_cut": [0, 0]},
            "drivability": {"after": {"score": 0.0, "steps": 0, "bad": 0}},
            "seconds": {"after": 5.0}, "timed_out": []}


def _base_entry(name, **kw):
    d = {"name": name, "checks": {"vehicles_hit": [0, 0], "crossings_cut": [0, 0], "overview_crossings_cut": [0, 0]},
         "drivability": {"after": {"score": 0.0, "steps": 0, "bad": 0}},
         "seconds": {"after": 5.0}, "timed_out": []}
    d.update(kw)
    return d


def test_iteration_solves_blocks_first_and_stops_at_a_new_no_answer(tmp_path, monkeypatch, capsys):
    import solve_check
    solved, built = [], []

    def fake_solve(js, cache, timeout, answers, log):
        name = js[0][0]
        solved.append(name)
        if name == "b":
            return {name: {"status": "failed", "failures": ["NotSolved: block (1, 2) of region (3, 4): no answer"],
                           "seconds": 0.1}}
        return _ok_solve(js, cache, timeout, answers, log)

    monkeypatch.setattr(solve_check, "run", fake_solve)
    monkeypatch.setattr(ee, "run_junction", lambda j, a, log: built.append(j["name"]) or _ok_result(j["name"]))
    monkeypatch.setattr(ee, "write_report", lambda results, a: "report")
    solve_base = tmp_path / "solve.json"
    solve_base.write_text(json.dumps({n: {"status": "ok"} for n in ("a", "b", "c")}), encoding="utf-8")
    js = [{"name": n, "at": [1.0, 2.0]} for n in ("a", "b", "c")]
    monkeypatch.setattr(ee, "load_set", lambda p: js)
    monkeypatch.setenv("BNGE_HEAVY_LOCK_PATH", str(tmp_path / "heavy.lock"))
    hist = tmp_path / "hist.json"
    rc = ee.main(_iteration_args(tmp_path, ["--iteration-limit", "60", "--solve-baseline", str(solve_base),
                                            "--history", str(hist)]))
    out = capsys.readouterr().out
    assert rc == 1 and solved == ["a", "b"] and built == [], "stopped solving before any mesh was built"
    assert "stage solve" in out and "failed (worse than main)" in out and "block (1, 2)" in out
    assert "not run: a, c" in out
    h = json.loads(hist.read_text(encoding="utf-8"))
    assert h["b"]["worse"] and h["b"]["red"] and "a" not in h, "the solve failure is written to history"
    assert h["b"]["failed_blocks"] == ["block 1,2 of region 3,4"], "the failed block's id is kept in history"


def test_iteration_orders_failed_blocks_from_history_else_solve_baseline(tmp_path, monkeypatch):
    import solve_check
    seen = []

    def fake_solve(js, cache, timeout, answers, log):
        seen.append(list(js[0][4]) if len(js[0]) > 4 else [])
        return {js[0][0]: {"status": "ok", "failures": [], "seconds": 0.1}}

    monkeypatch.setattr(solve_check, "run", fake_solve)
    monkeypatch.setattr(ee, "run_junction", lambda j, a, log: _ok_result(j["name"]))
    monkeypatch.setattr(ee, "write_report", lambda results, a: "report")
    base = tmp_path / "base.json"
    base.write_text(json.dumps({"junctions": [_base_entry("a")]}), encoding="utf-8")
    solve_base = tmp_path / "solve.json"
    solve_base.write_text(json.dumps({"a": {"status": "failed", "failures": [
        "NotSolved: block (2, -6) of region (519, 349) has no answer"]}}), encoding="utf-8")
    hist = tmp_path / "hist.json"
    hist.write_text(json.dumps({"a": {"red": True, "worse": False, "s": 3.0,
                                      "label": "failed (fails on main too): block (8, -7) of region (519, 349)"}}),
                    encoding="utf-8")
    ee.run_iteration(_iter_ns(tmp_path, base, solve_file=solve_base, hist=hist), [{"name": "a", "at": [1.0, 2.0]}],
                     lambda m: None)
    assert seen[-1] == ["block 8,-7 of region 519,349"], "the history's failed block first"
    seen.clear()
    ee.run_iteration(_iter_ns(tmp_path, base, solve_file=solve_base, hist=None), [{"name": "a", "at": [1.0, 2.0]}],
                     lambda m: None)
    assert seen[-1] == ["block 2,-6 of region 519,349"], "else the solve baseline's"


def test_iteration_a_solve_failure_with_no_build_left_names_stage_solve_and_stores_the_block(tmp_path, monkeypatch):
    import solve_check
    fail = {"status": "failed", "failures": ["NotSolved: block (8, -7) of region (519, 349): no answer"],
            "failed_blocks": ["block 8,-7 of region 519,349"], "seconds": 1.0}
    monkeypatch.setattr(solve_check, "run", lambda js, cache, timeout, answers, log: {"a": dict(fail)})
    base = tmp_path / "base.json"
    base.write_text(json.dumps({"junctions": []}), encoding="utf-8")
    solve_base = tmp_path / "solve.json"
    solve_base.write_text(json.dumps({"a": {"status": "failed", "failures": [
        "NotSolved: block (8, -7) of region (519, 349): no answer"]}}), encoding="utf-8")
    monkeypatch.setattr(ee, "write_report", lambda results, a: "report")
    monkeypatch.setattr(ee, "run_junction", lambda j, a, log: (_ for _ in ()).throw(AssertionError("no build")))
    hist = tmp_path / "hist.json"
    out = []
    rc = ee.run_iteration(_iter_ns(tmp_path, base, solve_file=solve_base, hist=hist), [{"name": "a", "at": [1.0, 2.0]}],
                          out.append)
    text = "\n".join(out)
    assert rc == 1 and "stage reached: solve" in text and "not run: none" in text
    h = json.loads(hist.read_text(encoding="utf-8"))
    assert h["a"]["failed_blocks"] == ["block 8,-7 of region 519,349"]
    assert h["a"]["red"] and not h["a"]["worse"]


def test_iteration_builds_only_when_all_solve_ignores_main_red_and_stops_when_worse(tmp_path, monkeypatch, capsys):
    import solve_check
    monkeypatch.setattr(solve_check, "run", _ok_solve)
    base = tmp_path / "base.json"
    base.write_text(json.dumps({"junctions": [
        {"name": "a", "checks": {"vehicles_hit": [0, 3], "crossings_cut": [0, 0]}},
        {"name": "b", "checks": {"vehicles_hit": [0, 0], "crossings_cut": [0, 0]},
         "drivability": {"after": {"score": 1.0, "steps": 0, "bad": 0}}}]}), encoding="utf-8")
    built = []

    def fake_run(j, a, log):
        built.append(j["name"])
        if j["name"] == "a":     # (already red on main: the same 3 hits, not worse)
            return {"name": "a", "checks": {"vehicles_hit": [0, 3], "crossings_cut": [0, 0],
                                            "overview_crossings_cut": [0, 0]},
                    "seconds": {"after": 10.0}, "timed_out": []}
        return {"name": "b", "checks": {"vehicles_hit": [0, 0], "crossings_cut": [0, 0],
                                        "overview_crossings_cut": [0, 0]},
                "drivability": {"after": {"score": 2.0, "steps": 1, "bad": 1}},
                "seconds": {"after": 10.0}, "timed_out": []}

    monkeypatch.setattr(ee, "run_junction", fake_run)
    monkeypatch.setattr(ee, "write_report", lambda results, a: "report")
    js = [{"name": n, "at": [1.0, 2.0]} for n in ("a", "b", "c")]
    monkeypatch.setattr(ee, "load_set", lambda p: js)
    monkeypatch.setenv("BNGE_HEAVY_LOCK_PATH", str(tmp_path / "heavy.lock"))
    rc = ee.main(_iteration_args(tmp_path, ["--iteration-limit", "60"]))
    out = capsys.readouterr().out
    assert built == ["a", "b"], "all solved, then built in order and stopped at b"
    assert rc == 1 and "b: worse than main" in out and "drivability 1.00 -> 2.00" in out
    assert "stage reached: build" in out and "not run: c" in out


def test_iteration_skips_a_junction_already_failing_its_blocks_on_main(tmp_path, monkeypatch, capsys):
    import solve_check
    fail = {"status": "failed", "failures": ["NotSolved: block (1, 2) of region (3, 4): no answer"], "seconds": 0.1}

    def fake_solve(js, cache, timeout, answers, log):
        return {js[0][0]: dict(fail) if js[0][0] == "a" else {"status": "ok", "failures": [], "seconds": 0.1}}

    monkeypatch.setattr(solve_check, "run", fake_solve)
    base_solve = tmp_path / "solve.json"
    base_solve.write_text(json.dumps({"a": fail}), encoding="utf-8")
    base = tmp_path / "base.json"
    base.write_text(json.dumps({"junctions": [_base_entry("b")]}), encoding="utf-8")
    built = []
    monkeypatch.setattr(ee, "run_junction", lambda j, a, log: built.append(j["name"]) or _ok_result(j["name"]))
    monkeypatch.setattr(ee, "write_report", lambda results, a: "report")
    js = [{"name": n, "at": [1.0, 2.0]} for n in ("a", "b")]
    monkeypatch.setattr(ee, "load_set", lambda p: js)
    monkeypatch.setenv("BNGE_HEAVY_LOCK_PATH", str(tmp_path / "heavy.lock"))
    hist = tmp_path / "hist.json"
    rc = ee.main(_iteration_args(tmp_path, ["--iteration-limit", "60", "--solve-baseline", str(base_solve),
                                            "--history", str(hist)]))
    out = capsys.readouterr().out
    assert rc == 1 and built == ["b"], "the block already had no answer on main: not worse, its mesh not built"
    assert "failed (fails on main too)" in out
    assert "not run: none" in out
    h = json.loads(hist.read_text(encoding="utf-8"))
    assert h["a"]["red"] and not h["a"]["worse"] and "fails on main too" in h["a"]["label"]
    assert h["b"]["worse"] is False and "b" in h


def test_iteration_stops_at_its_time_limit_and_prints_the_stage_reached(tmp_path, monkeypatch, capsys):
    import solve_check
    import time as _time
    monkeypatch.setattr(solve_check, "run", _ok_solve)
    built = []

    def slow(j, a, log):
        built.append(j["name"])
        _time.sleep(0.15)
        r = _ok_result(j["name"])
        r["cut"] = "after build stopped by the iteration limit"
        return r

    monkeypatch.setattr(ee, "run_junction", slow)
    monkeypatch.setattr(ee, "write_report", lambda results, a: "report")
    js = [{"name": n, "at": [1.0, 2.0]} for n in ("a", "b")]
    monkeypatch.setattr(ee, "load_set", lambda p: js)
    monkeypatch.setenv("BNGE_HEAVY_LOCK_PATH", str(tmp_path / "heavy.lock"))
    hist = tmp_path / "hist.json"
    rc = ee.main(_iteration_args(tmp_path, ["--iteration-limit", "0.1", "--history", str(hist)]))
    out = capsys.readouterr().out
    assert rc == 1 and built == ["a"]
    assert "stage build" in out and "0.1 s limit reached" in out and "not run: b" in out
    assert "worse than main" not in out, "a cut run is unfinished, never worse"
    assert not hist.exists() or "a" not in json.loads(hist.read_text(encoding="utf-8")), "a cut junction is not history"


def test_iteration_limit_cut_during_the_last_junctions_drivability_read_is_not_complete(tmp_path, monkeypatch, capsys):
    import solve_check
    import time as _time
    monkeypatch.setattr(solve_check, "run", _ok_solve)
    base = tmp_path / "base.json"
    base.write_text(json.dumps({"junctions": [_base_entry("a")]}), encoding="utf-8")

    def cut_in_read(j, a, log):
        _time.sleep(0.15)
        r = _ok_result(j["name"])
        r["drivability"] = {"after": {"error": "drivability exited None: cut",
                                      "cut": "drivability after read stopped by the iteration limit"}}
        r["cut"] = "drivability after read stopped by the iteration limit"
        return r

    monkeypatch.setattr(ee, "run_junction", cut_in_read)
    monkeypatch.setattr(ee, "write_report", lambda results, a: "report")
    monkeypatch.setattr(ee, "load_set", lambda p: [{"name": "a", "at": [1.0, 2.0]}])
    monkeypatch.setenv("BNGE_HEAVY_LOCK_PATH", str(tmp_path / "heavy.lock"))
    hist = tmp_path / "hist.json"
    rc = ee.main(_iteration_args(tmp_path, ["--iteration-limit", "0.1", "--history", str(hist)]))
    out = capsys.readouterr().out
    assert rc == 1 and "limit reached" in out and "completed" not in out
    assert "not run: none" in out and not hist.exists()


def test_iteration_fails_when_main_has_a_drivability_score_and_ours_failed_or_is_missing(tmp_path, monkeypatch, capsys):
    import solve_check
    monkeypatch.setattr(solve_check, "run", _ok_solve)
    base = tmp_path / "base.json"
    base.write_text(json.dumps({"junctions": [_base_entry("a")]}), encoding="utf-8")
    for drv, needle in (({"after": {"error": "drivability exited 1: boom"}}, "drivability read failed"),
                        ({"after": {}}, "no drivability read")):
        r = _ok_result("a")
        r["drivability"] = drv
        monkeypatch.setattr(ee, "run_junction", lambda j, a, log, r=r: r)
        monkeypatch.setattr(ee, "write_report", lambda results, a: "report")
        monkeypatch.setattr(ee, "load_set", lambda p: [{"name": "a", "at": [1.0, 2.0]}])
        monkeypatch.setenv("BNGE_HEAVY_LOCK_PATH", str(tmp_path / "heavy.lock"))
        rc = ee.main(_iteration_args(tmp_path, ["--iteration-limit", "60"]))
        out = capsys.readouterr().out
        assert rc == 1 and needle in out, out


def test_iteration_reports_a_junction_main_has_no_result_for_as_no_result_on_main(tmp_path, monkeypatch, capsys):
    import solve_check
    monkeypatch.setattr(solve_check, "run", _ok_solve)
    built = []
    monkeypatch.setattr(ee, "run_junction", lambda j, a, log: built.append(j["name"]) or _ok_result(j["name"]))
    monkeypatch.setattr(ee, "write_report", lambda results, a: "report")
    monkeypatch.setattr(ee, "load_set", lambda p: [{"name": "a", "at": [1.0, 2.0]}])
    monkeypatch.setenv("BNGE_HEAVY_LOCK_PATH", str(tmp_path / "heavy.lock"))
    hist = tmp_path / "hist.json"
    rc = ee.main(_iteration_args(tmp_path, ["--iteration-limit", "60", "--history", str(hist)]))
    out = capsys.readouterr().out
    assert rc == 0 and built == ["a"] and "a: no result on main" in out
    h = json.loads(hist.read_text(encoding="utf-8"))
    assert h["a"]["worse"] is False and h["a"]["label"] == "no result on main"


def test_iteration_selects_the_changes_junctions_with_expect(tmp_path, monkeypatch, capsys):
    import solve_check
    monkeypatch.setattr(solve_check, "run", _ok_solve)
    base = tmp_path / "base.json"
    base.write_text(json.dumps({"junctions": [_base_entry("c")]}), encoding="utf-8")
    built = []
    monkeypatch.setattr(ee, "run_junction", lambda j, a, log: built.append(j["name"]) or _ok_result(j["name"]))
    monkeypatch.setattr(ee, "write_report", lambda results, a: "report")
    js = [{"name": n, "at": [1.0, 2.0]} for n in ("a", "b", "c")]
    monkeypatch.setattr(ee, "load_set", lambda p: js)
    monkeypatch.setenv("BNGE_HEAVY_LOCK_PATH", str(tmp_path / "heavy.lock"))
    rc = ee.main(_iteration_args(tmp_path, ["--iteration-limit", "60", "--expect", "c"]))
    out = capsys.readouterr().out
    assert rc == 0 and built == ["c"] and "not run: none" in out


def test_a_result_worse_than_main_is_named_by_the_checks_drivability_or_gate():
    base = {"checks": {"vehicles_hit": [0, 1], "crossings_cut": [0, 0], "overview_crossings_cut": [0, 0]},
            "drivability": {"after": {"score": 2.0, "steps": 4}}, "seconds": {"after": 50.0}, "timed_out": []}
    same = {"checks": {"vehicles_hit": [0, 1]}, "drivability": {"after": {"score": 2.0, "steps": 4}},
            "seconds": {"after": 60.0}, "timed_out": []}
    assert ee.worse_than_ok(same, base) == []
    assert any("vehicles_hit 1 -> 2" in r for r in ee.worse_than_ok(
        {"checks": {"vehicles_hit": [0, 2]}, "drivability": {"after": {"score": 2.0, "steps": 4}},
         "seconds": {"after": 50.0}}, base))
    assert any("drivability 2.00 -> 3.00" in r for r in ee.worse_than_ok(
        {"drivability": {"after": {"score": 3.0, "steps": 4}}, "seconds": {"after": 50.0}}, base))
    assert any("over the 120 s gate" in r for r in ee.worse_than_ok(
        {"drivability": {"after": {"score": 2.0, "steps": 4}}, "seconds": {"after": 130.0}}, base))
    missing = _ok_result("a")
    missing["drivability"] = {"after": {}}
    assert any("no drivability read" in r for r in ee.worse_than_ok(missing, base))
    failed = {"name": "a", "error": "failed early: x", "seconds": {"after": 1.0}, "timed_out": []}
    assert ee.judge_junction(failed, base)[:2] == ("failed", "failed (worse than main): failed early: x")
    assert ee.judge_junction(failed, None, "ok")[2] is True
    assert ee.judge_junction(failed, {"error": "other"})[:2] == (
        "failed", "failed (fails on main too): failed early: x")
    assert ee.judge_junction(failed, {"error": "other"})[2] is False
    assert ee.judge_junction(failed, None)[:2] == ("failed", "failed (no result on main): failed early: x")
    assert ee.judge_junction(failed, None)[2] is False
    assert ee.judge_junction({"name": "a", "cut": "deadline"}, base)[:2] == ("cut", "cut: deadline")


def test_the_iteration_deadline_bounds_both_sides_together(tmp_path, monkeypatch):
    import types
    tests_dir = os.path.join(ee.REPO, "server", "tests")
    if tests_dir not in sys.path:
        sys.path.append(tests_dir)
    import heavylock

    class Clock:
        now = 1000.0

        def monotonic(self):
            return self.now

        def time(self):
            return self.now

    clock = Clock()
    monkeypatch.setattr(ee, "time", clock)
    monkeypatch.setattr(heavylock, "room", lambda *a, **k: 0.0)
    limits = []

    def fake_run(cmd, log_path, env, cwd, watch=None, limit=None, profile=None, timing=None):
        limits.append(limit)
        clock.now += limit
        return None, None, True, None

    monkeypatch.setattr(ee, "run_watched", fake_run)
    a = types.SimpleNamespace(out=str(tmp_path / "out"), image="10x10", views="top", reuse=False, no_buildings=False,
                              cache=None, before_from=None, side_limit=60.0, profile=False, fail_fast=False,
                              search_conflict=False, deadline=1000.5, labels=["before", "after"])
    res = {"seconds": {}, "timed_out": []}
    logs = []
    err1 = ee.build_side({"name": "j", "at": [1.0, 2.0]}, "before", "tree", a, logs.append, res)
    err2 = ee.build_side({"name": "j", "at": [1.0, 2.0]}, "after", "tree", a, logs.append, res)
    assert "timed out" in err1 and "timed out" in err2
    assert limits == [0.5], "the first side got the deadline's time left, not its own full side limit; none was left for the second"
    assert any("no time left" in m for m in logs)
    assert res["timed_out"] == ["before", "after"] and res["seconds"]["after"] == 0.0


def test_the_conflict_search_is_bounded_by_the_iteration_deadline(tmp_path):
    import time as _time
    import types
    out = tmp_path / "out"
    out.mkdir()
    (out / "view.log").write_text("grade3d: block has no answer\n", encoding="utf-8")
    tree = tmp_path / "tree"
    tool = tree / "server" / "evals" / "block_conflict.py"
    tool.parent.mkdir(parents=True)
    tool.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    a = types.SimpleNamespace(cache=None, deadline=_time.monotonic() + 0.25)
    logs = []
    t = _time.time()
    ee.name_conflict(str(out), str(tree), a, dict(os.environ), logs.append)
    assert _time.time() - t < 2.0, "the search stopped at the deadline"
    assert any("stopped at its" in m and "limit" in m for m in logs), logs
    a.deadline = _time.monotonic() - 1.0
    logs.clear()
    ee.name_conflict(str(out), str(tree), a, dict(os.environ), logs.append)
    assert any("no time left" in m for m in logs), logs


def test_iteration_does_not_run_the_conflict_search_and_prints_the_command(tmp_path, monkeypatch):
    import types
    _fake_earth_view(tmp_path, monkeypatch, (
        "import sys\nprint('Traceback (most recent call last):', flush=True)\n"
        "print('grade3d.solve.NotSolved: block has no answer', flush=True)\nsys.exit(1)\n"))
    tree = tmp_path / "tree"
    tool = tree / "server" / "evals" / "block_conflict.py"
    tool.parent.mkdir(parents=True)
    marker = tmp_path / "ran"
    tool.write_text(f"open(r'{marker}', 'w').write('ran')\n", encoding="utf-8")
    a = types.SimpleNamespace(out=str(tmp_path / "out"), image="10x10", views="top", reuse=False, no_buildings=False,
                              cache=None, before_from=None, side_limit=60.0, profile=False, fail_fast=True,
                              search_conflict=False, deadline=None, labels=["before", "after"])
    res = {"seconds": {}, "timed_out": []}
    logs = []
    err = ee.build_side({"name": "j", "at": [1.0, 2.0]}, "after", str(tree), a, logs.append, res)
    assert err and "failed early" in err and "Traceback" in err
    assert not marker.exists(), "the conflict search did not run"
    assert any("run by hand:" in m and "block_conflict.py" in m for m in logs), logs


def test_iteration_writes_a_failed_block_to_history_and_exits_1(tmp_path, monkeypatch, capsys):
    import solve_check
    monkeypatch.setattr(solve_check, "run", _ok_solve)
    base = tmp_path / "base.json"
    base.write_text(json.dumps({"junctions": [_base_entry("a")]}), encoding="utf-8")

    def failed(j, a, log):
        return {"name": "a", "error": "failed early: grade3d.solve.NotSolved: block (1, 2) has no answer",
                "seconds": {"after": 3.0}, "timed_out": []}

    monkeypatch.setattr(ee, "run_junction", failed)
    monkeypatch.setattr(ee, "write_report", lambda results, a: "report")
    monkeypatch.setattr(ee, "load_set", lambda p: [{"name": "a", "at": [1.0, 2.0]}])
    monkeypatch.setenv("BNGE_HEAVY_LOCK_PATH", str(tmp_path / "heavy.lock"))
    hist = tmp_path / "hist.json"
    rc = ee.main(_iteration_args(tmp_path, ["--iteration-limit", "60", "--history", str(hist)]))
    out = capsys.readouterr().out
    assert rc == 1 and "block (1, 2) has no answer" in out and "limit reached" not in out
    h = json.loads(hist.read_text(encoding="utf-8"))
    assert h["a"]["worse"] and h["a"]["red"], "a failed block is a failure in history, not a cut"


def test_iteration_writes_a_junction_main_fails_too_as_red_but_not_worse(tmp_path, monkeypatch, capsys):
    import solve_check
    monkeypatch.setattr(solve_check, "run", _ok_solve)
    base = tmp_path / "base.json"
    base.write_text(json.dumps({"junctions": [_base_entry(
        "a", error="earth_view exited 1 (see after/view.log)",
        checks={"vehicles_hit": [0, 0], "crossings_cut": [0, 0], "overview_crossings_cut": [0, 0]})]}),
        encoding="utf-8")
    monkeypatch.setattr(ee, "run_junction", lambda j, a, log: {
        "name": "a", "error": "failed early: grade3d.solve.NotSolved: block (1, 2) has no answer",
        "seconds": {"after": 3.0}, "timed_out": []})
    monkeypatch.setattr(ee, "write_report", lambda results, a: "report")
    monkeypatch.setattr(ee, "load_set", lambda p: [{"name": "a", "at": [1.0, 2.0]}])
    monkeypatch.setenv("BNGE_HEAVY_LOCK_PATH", str(tmp_path / "heavy.lock"))
    hist = tmp_path / "hist.json"
    rc = ee.main(_iteration_args(tmp_path, ["--iteration-limit", "60", "--history", str(hist)]))
    out = capsys.readouterr().out
    assert rc == 1 and "not run: none" in out and "fails on main too" in out
    h = json.loads(hist.read_text(encoding="utf-8"))
    assert h["a"]["red"] and not h["a"]["worse"], "main fails there too: red, not worse"


def test_the_memory_wait_is_a_cut_naming_what_was_needed_and_free(tmp_path, monkeypatch):
    import types
    import heavylock
    _fake_earth_view(tmp_path, monkeypatch, "import time\ntime.sleep(30)\n")

    def room(gb, what, out=None, held=None, deadline=None):
        assert deadline is not None, "the iteration deadline reaches the memory wait"
        raise heavylock.RoomTimeout(2.5, 0.5, 12.0)

    monkeypatch.setattr(heavylock, "room", room)
    a = types.SimpleNamespace(out=str(tmp_path / "out"), image="10x10", views="top", reuse=False, no_buildings=False,
                              cache=None, before_from=None, side_limit=60.0, profile=False, fail_fast=False,
                              search_conflict=False, deadline=__import__("time").monotonic() + 5.0,
                              labels=["before", "after"])
    res = {"seconds": {}, "timed_out": []}
    logs = []
    err = ee.build_side({"name": "j", "at": [1.0, 2.0]}, "after", "tree", a, logs.append, res)
    assert err and "waiting for memory" in err
    assert "waiting for memory" in res["cut"]
    assert "needed 2.5 GB more" in res["cut"] and "0.5 GB free" in res["cut"]
    assert any("waiting for memory" in m for m in logs)


def test_an_iteration_cut_waiting_for_memory_says_so_and_writes_no_history(tmp_path, monkeypatch, capsys):
    import solve_check
    monkeypatch.setattr(solve_check, "run", _ok_solve)
    base = tmp_path / "base.json"
    base.write_text(json.dumps({"junctions": [_base_entry("a")]}), encoding="utf-8")
    monkeypatch.setattr(ee, "run_junction", lambda j, a, log: {
        "name": "a", "cut": "after build: waiting for memory: needed 2.5 GB more, 0.5 GB free (waited 12 s)"})
    monkeypatch.setattr(ee, "write_report", lambda results, a: "report")
    monkeypatch.setattr(ee, "load_set", lambda p: [{"name": "a", "at": [1.0, 2.0]}])
    monkeypatch.setenv("BNGE_HEAVY_LOCK_PATH", str(tmp_path / "heavy.lock"))
    hist = tmp_path / "hist.json"
    rc = ee.main(_iteration_args(tmp_path, ["--iteration-limit", "60", "--history", str(hist)]))
    out = capsys.readouterr().out
    assert rc == 1 and "limit reached: after build: waiting for memory" in out
    assert "needed 2.5 GB more" in out and "0.5 GB free" in out
    assert not hist.exists()


def _iter_ns(tmp, base_file, solve_file=None, hist=None, limit=60.0):
    import types
    return types.SimpleNamespace(iteration_limit=limit, baseline=str(base_file),
                                 solve_baseline=str(solve_file) if solve_file else None,
                                 history=str(hist) if hist else None, reuse=False, cache=None, solve_answers="off",
                                 sides=["before", "after"], side_limit=600.0, iteration=True, search_conflict=False,
                                 deadline=None)


def test_iteration_build_outcome_table_against_main(tmp_path, monkeypatch):
    trees = {
        "ok": _ok_result("a"),
        "failed": {"name": "a", "error": "failed early: block (1, 2) has no answer",
                   "seconds": {"after": 3.0}, "timed_out": []},
        "cut": {"name": "a", "cut": "after build stopped by the iteration limit"},
        "drvf": {"name": "a", "seconds": {"after": 3.0}, "timed_out": [],
                 "drivability": {"after": {"error": "drivability exited 1: boom"}}},
        "bf_ok": {"name": "a", "main_error": "failed early: block (5, 6) has no answer",
                  "seconds": {"before": 1.0, "after": 2.0}, "timed_out": [],
                  "drivability": {"after": {"score": 0.0, "steps": 0, "bad": 0}}},
        "bf_failed": {"name": "a", "main_error": "failed early: block (5, 6) has no answer",
                      "error": "failed early: block (1, 2) has no answer",
                      "seconds": {"before": 1.0, "after": 2.0}, "timed_out": []},
        "ok9": {"name": "a", "checks": {"vehicles_hit": [0, 0], "crossings_cut": [0, 0], "overview_crossings_cut": [0, 0]},
                "drivability": {"after": {"score": 9.0, "steps": 1, "bad": 1}},
                "seconds": {"after": 5.0}, "timed_out": []},
    }
    mains = {
        "ok": {"junctions": [_base_entry("a")]},
        "failed": {"junctions": [_base_entry("a", error="earth_view exited 1")]},
        "none": {"junctions": []},
        "drvf": {"junctions": [_base_entry("a", drivability={"after": {"error": "drivability exited 1: main boom"}})]},
        "bfread": {"junctions": [_base_entry("a", drivability={
            "before": {"error": "drivability exited 1: upstream capture failed"},
            "after": {"score": 1.0, "steps": 0, "bad": 0}})]},
    }
    table = {
        ("ok", "ok"): ("a: ok", 0, False, False),
        ("ok", "failed"): ("a: ok (main failed)", 0, False, False),
        ("ok", "none"): ("a: no result on main", 0, False, False),
        ("ok", "drvf"): ("a: ok (main failed)", 0, False, False),
        ("failed", "ok"): ("a: failed (worse than main)", 1, True, True),
        ("failed", "failed"): ("a: failed (fails on main too)", 1, False, False),
        ("failed", "none"): ("a: failed (no result on main)", 1, False, False),
        ("failed", "drvf"): ("a: failed (fails on main too)", 1, False, False),
        ("cut", "ok"): ("a: cut: after build stopped", 1, None, True),
        ("cut", "failed"): ("a: cut: after build stopped", 1, None, True),
        ("cut", "none"): ("a: cut: after build stopped", 1, None, True),
        ("cut", "drvf"): ("a: cut: after build stopped", 1, None, True),
        ("drvf", "ok"): ("a: failed (worse than main)", 1, True, True),
        ("drvf", "failed"): ("a: failed (fails on main too)", 1, False, False),
        ("drvf", "none"): ("a: failed (no result on main)", 1, False, False),
        ("drvf", "drvf"): ("a: failed (fails on main too)", 1, False, False),
        ("bf_ok", "ok"): ("a: ok (main failed)", 0, False, False),
        ("bf_ok", "failed"): ("a: ok (main failed)", 0, False, False),
        ("bf_ok", "none"): ("a: ok (main failed)", 0, False, False),
        ("bf_ok", "drvf"): ("a: ok (main failed)", 0, False, False),
        ("bf_failed", "ok"): ("a: failed (fails on main too)", 1, False, False),
        ("bf_failed", "failed"): ("a: failed (fails on main too)", 1, False, False),
        ("bf_failed", "none"): ("a: failed (fails on main too)", 1, False, False),
        ("bf_failed", "drvf"): ("a: failed (fails on main too)", 1, False, False),
        ("ok", "bfread"): ("a: ok", 0, False, False),
        ("ok9", "bfread"): ("a: worse than main: drivability 1.00 -> 9.00", 1, True, True),
    }
    monkeypatch.setattr(ee, "write_report", lambda results, a: "report")
    for (tree, main), (label, rc, worse, stopped) in table.items():
        d = tmp_path / f"build_{tree}_{main}"
        d.mkdir()
        base = d / "base.json"
        base.write_text(json.dumps(mains[main]), encoding="utf-8")
        hist = d / "hist.json"
        res = trees[tree]
        monkeypatch.setattr(ee, "run_junction", lambda j, a, log, res=res: dict(res))
        out = []
        got = ee.run_iteration(_iter_ns(d, base, hist=hist), [{"name": "a"}], out.append)
        text = "\n".join(out)
        assert got == rc, (tree, main, text)
        assert label in text, (tree, main, text)
        assert ("stopped at stage" in text) == stopped, (tree, main, text)
        if worse is None:
            assert not hist.exists(), (tree, main)
        else:
            h = json.loads(hist.read_text(encoding="utf-8"))
            assert h["a"]["worse"] is worse and h["a"]["label"].startswith(label[len("a: "):]), (tree, main, h)
            assert h["a"]["red"] is (tree in ("failed", "drvf", "bf_failed")), (tree, main, h)


def test_iteration_solve_outcome_table_against_main(tmp_path, monkeypatch):
    import solve_check
    solve_results = {
        "ok": {"status": "ok", "failures": [], "seconds": 0.1},
        "failed": {"status": "failed", "failures": ["NotSolved: block (1, 2) of region (3, 4): no answer"],
                   "seconds": 0.1},
        "cut": {"status": "timeout", "failures": ["no result in 60 s"], "seconds": 60.0},
    }
    solve_mains = {
        "ok": {"a": {"status": "ok"}},
        "failed": {"a": {"status": "failed", "failures": ["NotSolved: block (1, 2) of region (3, 4): no answer"]}},
        "none": None,
    }
    table = {
        ("ok", "ok"): ("a: ok", 0, False, False),
        ("ok", "failed"): ("a: ok", 0, False, False),
        ("ok", "none"): ("a: ok", 0, False, False),
        ("failed", "ok"): ("a: failed (worse than main)", 1, True, True),
        ("failed", "failed"): ("a: failed (fails on main too)", 1, False, False),
        ("failed", "none"): ("a: failed (no result on main)", 1, False, False),
        ("cut", "ok"): ("a: cut: solve stopped", 1, None, True),
        ("cut", "failed"): ("a: cut: solve stopped", 1, None, True),
        ("cut", "none"): ("a: cut: solve stopped", 1, None, True),
    }
    monkeypatch.setattr(ee, "write_report", lambda results, a: "report")
    monkeypatch.setattr(ee, "run_junction", lambda j, a, log: _ok_result(j["name"]))
    for (tree, main), (label, rc, worse, stopped) in table.items():
        d = tmp_path / f"solve_{tree}_{main}"
        d.mkdir()
        base = d / "base.json"
        base.write_text(json.dumps({"junctions": [_base_entry("a")]}), encoding="utf-8")
        solve_file = None
        if solve_mains[main] is not None:
            solve_file = d / "solve.json"
            solve_file.write_text(json.dumps(solve_mains[main]), encoding="utf-8")
        hist = d / "hist.json"
        sr = solve_results[tree]
        monkeypatch.setattr(solve_check, "run", lambda js, cache, timeout, answers, log, sr=sr: {js[0][0]: dict(sr)})
        out = []
        got = ee.run_iteration(_iter_ns(d, base, solve_file=solve_file, hist=hist), [{"name": "a", "at": [1.0, 2.0]}],
                               out.append)
        text = "\n".join(out)
        assert got == rc, (tree, main, text)
        assert label in text, (tree, main, text)
        assert ("stopped at stage" in text) == stopped, (tree, main, text)
        if worse is None:
            assert not hist.exists(), (tree, main)
        else:
            h = json.loads(hist.read_text(encoding="utf-8"))
            assert h["a"]["worse"] is worse and h["a"]["label"].startswith(label[len("a: "):]), (tree, main, h)


def test_iteration_a_failed_build_at_the_deadline_is_the_failure_not_a_cut(tmp_path, monkeypatch, capsys):
    import solve_check
    import time as _time
    monkeypatch.setattr(solve_check, "run", _ok_solve)
    base = tmp_path / "base.json"
    base.write_text(json.dumps({"junctions": [_base_entry("a")]}), encoding="utf-8")

    def slow_failure(j, a, log):
        _time.sleep(0.15)
        return {"name": "a", "error": "failed early: block (1, 2) has no answer",
                "seconds": {"after": 0.15}, "timed_out": []}

    monkeypatch.setattr(ee, "run_junction", slow_failure)
    monkeypatch.setattr(ee, "write_report", lambda results, a: "report")
    monkeypatch.setattr(ee, "load_set", lambda p: [{"name": "a", "at": [1.0, 2.0]}])
    monkeypatch.setenv("BNGE_HEAVY_LOCK_PATH", str(tmp_path / "heavy.lock"))
    hist = tmp_path / "hist.json"
    rc = ee.main(_iteration_args(tmp_path, ["--iteration-limit", "0.1", "--history", str(hist)]))
    out = capsys.readouterr().out
    assert rc == 1 and "failed (worse than main): failed early: block (1, 2)" in out
    assert "limit reached" not in out, "a failure is not turned into a cut because time is short"
    h = json.loads(hist.read_text(encoding="utf-8"))
    assert h["a"]["worse"] and h["a"]["red"]


def test_iteration_a_failed_after_build_skips_the_drivability_read(tmp_path, monkeypatch):
    import types
    calls = []

    def build(j, side, tree, a, log, res=None):
        calls.append(side)
        if res is not None:
            res["seconds"][side] = 1.0
        return "failed early: block (1, 2) has no answer" if side == "after" else None

    monkeypatch.setattr(ee, "build_side", build)
    monkeypatch.setattr(ee, "measure_drivability", lambda *a, **k: calls.append("drivability") or {"score": 0.0})
    monkeypatch.setattr(ee, "eval_picture", lambda j, a, res, log: str(tmp_path / "p.png"))
    for side in ("before", "after"):
        (tmp_path / "j" / side / "data").mkdir(parents=True)
    a = types.SimpleNamespace(iteration=True, sides=["before", "after"], before="/b", after="/a", out=str(tmp_path),
                              before_tree="/b", image="10x10", views="top", labels=["before", "after"],
                              side_limit=60.0, cache=None)
    res = ee.run_junction({"name": "j", "at": [1.0, 2.0]}, a, lambda m: None)
    assert calls == ["before", "after"], "no drivability read after the failed after build"
    assert "failed early" in res["error"]


def _before_failed_run(tmp_path, monkeypatch, after_err):
    import types
    calls = []

    def build(j, side, tree, a, log, res=None):
        calls.append(side)
        if res is not None:
            res["seconds"][side] = 1.0
        if side == "before":
            return "failed early: block (1, 2) has no answer"
        return after_err

    def driv(*args, **kw):
        calls.append("drivability")
        return {"score": 0.0, "steps": 0, "bad": 0}

    monkeypatch.setattr(ee, "build_side", build)
    monkeypatch.setattr(ee, "measure_drivability", driv)
    monkeypatch.setattr(ee, "eval_picture", lambda j, a, res, log: str(tmp_path / "p.png"))
    for side in ("before", "after"):
        (tmp_path / "j" / side / "data").mkdir(parents=True)
    a = types.SimpleNamespace(iteration=True, sides=["before", "after"], before="/b", after="/a", out=str(tmp_path),
                              before_tree="/b", image="10x10", views="top", labels=["before", "after"],
                              side_limit=60.0, cache=None)
    return a, calls, ee.run_junction({"name": "j", "at": [1.0, 2.0]}, a, lambda m: None)


def test_iteration_a_failed_before_build_is_mains_outcome_and_this_tree_ok_is_ok(tmp_path, monkeypatch):
    a, calls, res = _before_failed_run(tmp_path, monkeypatch, None)
    assert calls == ["before", "after", "drivability"], "this tree still built and measured; main's before not measured"
    assert "before" not in res.get("drivability", {})
    assert "failed early" in res["main_error"] and res.get("error") is None
    outcome, label, worse = ee.judge_junction(res, _base_entry("a"))
    assert (outcome, label, worse) == ("ok", "ok (main failed)", False)
    ee.write_report([res], a)
    report = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "ok (main failed: failed early: block (1, 2) has no answer)" in report


def test_iteration_a_failed_before_build_and_this_tree_failed_is_fails_on_main_too(tmp_path, monkeypatch):
    a, calls, res = _before_failed_run(tmp_path, monkeypatch, "failed early: block (3, 4) has no answer")
    assert calls == ["before", "after"], "this tree still built after main's before build failed"
    assert "failed early: block (3, 4)" in res["error"] and "failed early: block (1, 2)" in res["main_error"]
    outcome, label, worse = ee.judge_junction(res, _base_entry("a"))
    assert (outcome, label, worse) == ("failed", "failed (fails on main too): failed early: block (3, 4) has no answer",
                                       False)


def test_a_failed_before_drivability_read_is_noted_and_does_not_decide_the_junction(tmp_path, monkeypatch):
    import types
    import numpy as np
    for side in ("before", "after"):
        p = tmp_path / "j" / side
        (p / "data").mkdir(parents=True)
        np.savez(p / "view_surface.npz", cls=np.zeros((2, 2), dtype=np.uint8), z=np.zeros((2, 2), dtype=np.float32),
                 used=np.array([0], dtype=np.uint8))

    def build(j, side, tree, a, log, res=None):
        if res is not None:
            res["seconds"][side] = 1.0
        return None

    monkeypatch.setattr(ee, "build_side", build)
    monkeypatch.setattr(ee, "measure_drivability", lambda j, side, tree, a, sp, log: (
        {"error": "drivability exited 1: capture failed"} if side == "before"
        else {"score": 9.0, "steps": 1, "bad": 1}))
    monkeypatch.setattr(ee, "diff_image", lambda sb, sa, W, H: np.zeros((2, 2, 3)))
    monkeypatch.setattr(ee, "eval_picture", lambda j, a, res, log: str(tmp_path / "p.png"))
    a = types.SimpleNamespace(iteration=True, sides=["before", "after"], before="/b", after="/a", out=str(tmp_path),
                              before_tree="/b", image="10x10", views="top", labels=["before", "after"],
                              side_limit=60.0, cache=None, before_from=None)
    res = ee.run_junction({"name": "j", "at": [1.0, 2.0]}, a, lambda m: None)
    assert "error" in res["drivability"]["before"] and res["drivability"]["after"]["score"] == 9.0
    assert res.get("error") is None
    assert ee.junction_outcome(res) == ("ok", None), "the before read failure does not decide the junction"
    base = _base_entry("a", drivability={"before": {"error": "upstream capture failed"},
                                         "after": {"score": 1.0, "steps": 0, "bad": 0}})
    assert ee.judge_junction(res, base) == ("ok", "worse than main: drivability 1.00 -> 9.00", True)
    row = [r for r in ee.drivability_rows([res]) if r.startswith("| j |")][0]
    assert "| failed |" in row and "| 9 |" in row


def test_full_mode_runs_every_junction_with_no_limit_and_posts_one_table(tmp_path, monkeypatch, capsys):
    base = tmp_path / "base.json"
    base.write_text(json.dumps({"junctions": [
        _base_entry("a"), _base_entry("b", drivability={"after": {"score": 1.0, "steps": 0, "bad": 0}}),
        _base_entry("c", seconds={"after": 130.0}, drivability={"after": {"score": 0.0, "steps": 0, "bad": 0}})]}),
        encoding="utf-8")
    ran, seen, posts = [], [], []

    def fake_run(j, a, log):
        ran.append(j["name"])
        seen.append((a.side_limit, a.deadline, a.unbounded, a.profile))
        if j["name"] == "a":
            return {"name": "a", "error": "failed early: block (1, 2) has no answer",
                    "seconds": {"after": 3.0}, "timed_out": []}
        if j["name"] == "b":
            return {"name": "b", "checks": {"vehicles_hit": [0, 0], "crossings_cut": [0, 0],
                                            "overview_crossings_cut": [0, 0]},
                    "drivability": {"after": {"score": 0.0, "steps": 0, "bad": 0}},
                    "seconds": {"after": 5.0}, "timed_out": []}
        return {"name": "c", "checks": {"vehicles_hit": [0, 0], "crossings_cut": [0, 0],
                                        "overview_crossings_cut": [0, 0]},
                "drivability": {"after": {"score": 0.0, "steps": 0, "bad": 0}},
                "seconds": {"after": 130.0}, "timed_out": []}

    monkeypatch.setattr(ee, "run_junction", fake_run)
    monkeypatch.setattr(ee, "write_report", lambda results, a: "report")
    monkeypatch.setattr(ee, "post_pr_comment", lambda pr, body, commit, log: posts.append((pr, body, commit)))
    monkeypatch.setattr(ee, "tree_commit", lambda path: "abc1234")
    monkeypatch.setattr(ee, "load_set", lambda p: [{"name": n, "at": [1.0, 2.0]} for n in ("a", "b", "c")])
    monkeypatch.setenv("BNGE_HEAVY_LOCK_PATH", str(tmp_path / "heavy.lock"))
    out = tmp_path / "out"
    rc = ee.main(["--mode", "full", "--pr", "12", "--out", str(out), "--baseline", str(base), "--before", str(tmp_path)])
    text = capsys.readouterr().out
    assert rc == 1 and ran == ["a", "b", "c"], "one failure did not stop the next junction"
    assert seen[0] == (None, None, True, True), "full mode: no side limit, no run limit, profiled by default"
    assert len(posts) == 1 and posts[0][0] == 12 and posts[0][2] == "abc1234"
    body = posts[0][1]
    assert "artifact" not in body and "http" not in body and "profile" not in body
    assert "| junction | result | build s | over 120 s | drivability main -> this tree | label |" in body
    assert "| a | failed: failed early: block (1, 2) has no answer | 3 | no | 0.00 -> - | failed (worse than main):" in body
    assert "| b | built | 5 | no | 1.00 -> 0.00 | ok |" in body
    assert "| c | built | 130 | yes | 0.00 -> 0.00 | ok |" in body
    assert "a: failed (worse than main)" in text
    h = json.loads((tmp_path / "history-default.json").read_text(encoding="utf-8"))
    assert h["a"]["red"] and h["a"]["worse"] and h["a"]["label"].startswith("failed (worse than main)")
    assert h["b"]["label"] == "ok"


def test_post_pr_comment_uses_cafe_gh_and_names_its_commit(tmp_path, monkeypatch):
    import shutil as _shutil
    calls = []

    class P:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(cmd, **kw):
        path = cmd[cmd.index("--body-file") + 1]
        calls.append((list(cmd), open(path, encoding="utf-8").read()))
        return P()

    monkeypatch.setattr(_shutil, "which", lambda name: r"C:\cafe\shims\gh.cmd" if name == "gh" else None)
    monkeypatch.setattr(ee.subprocess, "run", fake_run)
    ee.post_pr_comment(7, "table one", "abc1234", lambda m: None)
    ee.post_pr_comment(7, "table two", "def5678", lambda m: None)
    assert len(calls) == 2, "a new comment per run"
    assert calls[0][0][:2] == [r"C:\cafe\shims\gh.cmd", "issue"]
    assert calls[0][0][2:4] == ["comment", "7"] and "--body-file" in calls[0][0]
    assert calls[0][1].splitlines()[0] == "Earth eval, full run for commit abc1234"
    assert calls[0][1].splitlines()[2:4] == ["table one"] or "table one" in calls[0][1]
    assert calls[1][1].splitlines()[0] == "Earth eval, full run for commit def5678"
    monkeypatch.setattr(_shutil, "which", lambda name: None)
    with __import__("pytest").raises(RuntimeError, match="gh"):
        ee.post_pr_comment(7, "x", "abc1234", lambda m: None)


def test_full_mode_a_failed_or_missing_before_side_is_not_our_failure(tmp_path, monkeypatch):
    import types
    monkeypatch.setattr(ee, "build_side", lambda j, side, tree, a, log, res=None: (
        "no before side in cap" if side == "before" else (res["seconds"].update({"after": 4.0}) or None)))
    monkeypatch.setattr(ee, "measure_drivability", lambda *a, **k: {"score": 0.0, "steps": 0, "bad": 0})
    monkeypatch.setattr(ee, "eval_picture", lambda j, a, res, log: "p.png")
    a = types.SimpleNamespace(iteration=False, sides=["before", "after"], before="/b", after="/a", before_tree="/b",
                              out=str(tmp_path), before_from="/cap", image="10x10", views="top", labels=["up", "after"],
                              side_limit=None, cache=None, profile=False, deadline=None)
    res = ee.run_junction({"name": "j", "at": [1.0, 2.0]}, a, lambda m: None)
    assert "no before side" in res["no_before"] and "error" not in res
    assert ee.judge_junction(res, None)[:2] == ("ok", "no result on main")
    body = ee.pr_results_body([res], {})
    assert "| j | built (no upstream capture) |" in body
    ee.write_report([res], a)
    md = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "| j | built (no upstream capture) |" in md


def test_full_mode_a_junction_exception_is_its_row_and_the_table_is_posted(tmp_path, monkeypatch, capsys):
    posts = []

    def fake_run(j, a, log):
        if j["name"] == "a":
            raise ValueError("bad junction")
        return _ok_result(j["name"])

    monkeypatch.setattr(ee, "run_junction", fake_run)
    monkeypatch.setattr(ee, "write_report", lambda results, a: "report")
    monkeypatch.setattr(ee, "post_pr_comment", lambda pr, body, commit, log: posts.append((pr, body, commit)))
    monkeypatch.setattr(ee, "tree_commit", lambda path: "abc1234")
    monkeypatch.setattr(ee, "load_set", lambda p: [{"name": n, "at": [1.0, 2.0]} for n in ("a", "b")])
    monkeypatch.setenv("BNGE_HEAVY_LOCK_PATH", str(tmp_path / "heavy.lock"))
    rc = ee.main(["--mode", "full", "--pr", "12", "--out", str(tmp_path / "o"), "--before", str(tmp_path)])
    assert rc == 1 and len(posts) == 1
    assert "| a | failed: ValueError: bad junction |" in posts[0][1]
    assert "| b | built |" in posts[0][1]


def test_the_short_commands_resolve_defaults_and_name_a_missing_default(tmp_path, monkeypatch, capsys):
    capture = tmp_path / "capture"
    capture.mkdir()
    base = tmp_path / "main-report.json"
    base.write_text(json.dumps({"junctions": [_base_entry("a")]}), encoding="utf-8")
    monkeypatch.setattr(ee, "DEFAULT_BEFORE_FROM", str(capture))
    monkeypatch.setattr(ee, "DEFAULT_BASELINE", str(base))
    shared_history = tmp_path / "shared-history.json"
    monkeypatch.setattr(ee, "DEFAULT_HISTORY", str(shared_history))
    seen = {}
    monkeypatch.setattr(ee, "run_junction", lambda j, a, log: (
        seen.update(before_from=a.before_from, baseline=a.baseline, history=a.history) or _ok_result(j["name"])))
    monkeypatch.setattr(ee, "write_report", lambda results, a: "report")
    monkeypatch.setattr(ee, "load_set", lambda p: [{"name": "a", "at": [1.0, 2.0]}])
    monkeypatch.setenv("BNGE_HEAVY_LOCK_PATH", str(tmp_path / "heavy.lock"))
    out = tmp_path / "o"
    rc = ee.main(["--mode", "iteration", "--expect", "a", "--out", str(out), "--reuse"])
    assert rc == 0
    assert seen["before_from"] == str(capture) and seen["baseline"] == str(base)
    assert seen["history"] == str(shared_history) and shared_history.is_file()
    assert not (out / "history.json").exists(), "the default history is one shared file, not inside --out"

    missing_base = tmp_path / "missing-base.json"
    monkeypatch.setattr(ee, "DEFAULT_BASELINE", str(missing_base))
    with __import__("pytest").raises(SystemExit) as ex:
        ee.main(["--mode", "iteration", "--expect", "a", "--out", str(tmp_path / "o2"), "--reuse"])
    assert str(missing_base) in str(ex.value)

    monkeypatch.setattr(ee, "DEFAULT_BASELINE", str(base))
    missing_capture = tmp_path / "missing-capture"
    monkeypatch.setattr(ee, "DEFAULT_BEFORE_FROM", str(missing_capture))
    with __import__("pytest").raises(SystemExit) as ex:
        ee.main(["--mode", "iteration", "--expect", "a", "--out", str(tmp_path / "o3"), "--reuse"])
    assert str(missing_capture) in str(ex.value)


def test_full_mode_has_no_side_limit_and_no_drivability_timeout(tmp_path, monkeypatch):
    import types
    seen = []

    def fake_run(cmd, log_path, env, cwd, watch=None, limit=None, profile=None, timing=None):
        seen.append(limit)
        return 0, None, False, None

    monkeypatch.setattr(ee, "run_watched", fake_run)
    tree = tmp_path / "tree"
    (tree / "server").mkdir(parents=True)
    (tree / "server" / "blockworker.py").write_text("", encoding="utf-8")
    side = tmp_path / "side"
    (side / "data").mkdir(parents=True)
    a = types.SimpleNamespace(out=str(tmp_path / "out"), image="10x10", views="top", reuse=False, no_buildings=False,
                              cache=None, before_from=None, side_limit=None, profile=False, fail_fast=False,
                              search_conflict=False, deadline=None, unbounded=True, labels=["before", "after"])
    logs, res = [], {"seconds": {}, "timed_out": []}
    assert ee.build_side({"name": "j", "at": [1.0, 2.0]}, "after", str(tree), a, logs.append, res) is None
    assert seen[-1] is None, "the full-mode build has no side limit"
    ee.measure_drivability({"name": "j", "at": [1.0, 2.0]}, "after", str(tree), a, str(side), logs.append)
    assert seen[-1] is None, "the full-mode drivability read has no timeout"


def test_history_default_is_one_shared_file_across_fresh_outs(tmp_path, monkeypatch):
    shared = tmp_path / "shared.json"
    monkeypatch.setattr(ee, "DEFAULT_HISTORY", str(shared))
    base = tmp_path / "base.json"
    base.write_text(json.dumps({"junctions": [_base_entry("a")]}), encoding="utf-8")
    monkeypatch.setattr(ee, "load_set", lambda p: [{"name": "a", "at": [1.0, 2.0]}])
    monkeypatch.setattr(ee, "write_report", lambda results, a: "report")
    monkeypatch.setattr(ee, "run_junction", lambda j, a, log: _ok_result(j["name"]))
    monkeypatch.setenv("BNGE_HEAVY_LOCK_PATH", str(tmp_path / "heavy.lock"))
    for name in ("o1", "o2"):
        out = tmp_path / name
        rc = ee.main(["--mode", "iteration", "--expect", "a", "--out", str(out), "--before", str(tmp_path),
                      "--baseline", str(base), "--reuse"])
        assert rc == 0 and not (out / "history.json").exists()
        h = json.loads(shared.read_text(encoding="utf-8"))
        assert h["a"]["label"] == "ok" and h["a"]["worse"] is False


def test_save_history_keeps_both_entries_when_two_runs_end_together(tmp_path):
    path = tmp_path / "shared.json"
    code = (
        f"import sys\n"
        f"sys.path.insert(0, {os.path.join(ee.REPO, 'server', 'evals')!r})\n"
        f"import earth_eval as ee\n"
        f"n = sys.argv[1]\n"
        f"for i in range(15):\n"
        f"    ee.save_history({str(path)!r}, 'j' + n + '_' + str(i), {{'red': False, 's': i}})\n"
    )
    ps = [subprocess.Popen([sys.executable, "-c", code, n], cwd=ee.REPO) for n in ("one", "two")]
    assert [p.wait(timeout=120) for p in ps] == [0, 0]
    h = json.loads(path.read_text(encoding="utf-8"))
    assert len(h) == 30 and all(f"j{n}_{i}" in h for n in ("one", "two") for i in range(15))


def test_full_mode_writes_each_result_and_resumes_same_out_and_commit(tmp_path, monkeypatch):
    out = tmp_path / "out"
    base = tmp_path / "base.json"
    base.write_text(json.dumps({"junctions": [_base_entry("a"), _base_entry("b")]}), encoding="utf-8")
    monkeypatch.setattr(ee, "load_set", lambda p: [{"name": n, "at": [1.0, 2.0]} for n in ("a", "b")])
    monkeypatch.setattr(ee, "write_report", lambda results, a: "report")
    monkeypatch.setattr(ee, "tree_commit", lambda path: "commitA")
    monkeypatch.setattr(ee.earth_profile, "pyspy", lambda: "py-spy")
    posts, ran = [], []
    monkeypatch.setattr(ee, "post_pr_comment", lambda pr, body, commit, log: posts.append((pr, body, commit)))
    monkeypatch.setenv("BNGE_HEAVY_LOCK_PATH", str(tmp_path / "heavy.lock"))
    args = ["--mode", "full", "--pr", "12", "--out", str(out), "--before", str(tmp_path), "--after", str(tmp_path),
            "--baseline", str(base)]

    def first(j, a, log):
        ran.append(j["name"])
        if j["name"] == "b":
            raise KeyboardInterrupt("stopped after a")
        return _ok_result("a")

    monkeypatch.setattr(ee, "run_junction", first)
    with pytest.raises(KeyboardInterrupt):
        ee.main(args)
    assert ran == ["a", "b"] and posts == [], "result written as each junction ends; table only at the end"
    assert (out / "results" / "a.json").is_file() and not (out / "results" / "b.json").exists()
    assert json.loads((out / "full-state.json").read_text(encoding="utf-8"))["commit"] == "commitA"

    ran.clear()
    monkeypatch.setattr(ee, "run_junction", lambda j, a, log: ran.append(j["name"]) or _ok_result(j["name"]))
    rc = ee.main(args)
    assert rc == 0 and ran == ["b"] and len(posts) == 1
    body = posts[0][1]
    assert "| a |" in body and "| b |" in body and posts[0][2] == "commitA"
    assert (out / "results" / "b.json").is_file()

    ran.clear()
    rc = ee.main(args + ["--reuse"])
    assert rc == 0 and ran == ["a", "b"], "--reuse redraws done junctions from their built sides instead of skipping them"
    assert len(posts) == 2 and "| a |" in posts[1][1] and "| b |" in posts[1][1]

    ran.clear()
    monkeypatch.setattr(ee, "tree_commit", lambda path: "commitB")
    with pytest.raises(SystemExit) as ex:
        ee.main(args)
    msg = str(ex.value)
    assert "commitA" in msg and "commitB" in msg and str(out) in msg and ran == []


def test_tree_state_covers_uncommitted_changes_made_to_the_tree(tmp_path):
    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), *args], capture_output=True, text=True)

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    git("config", "user.email", "eval@test")
    git("config", "user.name", "eval")
    (tmp_path / "file.txt").write_text("one", encoding="utf-8")
    (tmp_path / "server").mkdir()
    (tmp_path / "server" / "a.py").write_text("a", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "base")
    clean_commit = git("rev-parse", "--short", "HEAD").stdout.strip()
    clean = ee.tree_state(str(tmp_path))
    assert clean == clean_commit, "a clean tree's key is HEAD alone"
    (tmp_path / "file.txt").write_text("two", encoding="utf-8")
    modified = ee.tree_state(str(tmp_path))
    assert modified != clean and modified.startswith(clean_commit)
    (tmp_path / "file.txt").write_text("one", encoding="utf-8")
    assert ee.tree_state(str(tmp_path)) == clean
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "x.md").write_text("x", encoding="utf-8")
    assert ee.tree_state(str(tmp_path)) == clean, "untracked outside server/ and native/ does not change the key"
    (tmp_path / "server" / "new.py").write_text("new", encoding="utf-8")
    untracked = ee.tree_state(str(tmp_path))
    assert untracked != clean
    (tmp_path / "server" / "new.py").write_text("changed", encoding="utf-8")
    assert ee.tree_state(str(tmp_path)) != untracked, "the untracked file's content is in the key"


def test_fail_fast_exit_uses_all_results_whatever_their_order(tmp_path, monkeypatch):
    out = tmp_path / "out"
    (out / "results").mkdir(parents=True)
    (out / "full-state.json").write_text(json.dumps({"commit": "c"}), encoding="utf-8")
    red_a = _ok_result("a")
    red_a["checks"]["vehicles_hit"] = [0, 1]
    (out / "results" / "a.json").write_text(json.dumps(red_a), encoding="utf-8")
    base = tmp_path / "base.json"
    base.write_text(json.dumps({"junctions": [
        _base_entry("a", checks={"vehicles_hit": [0, 1], "crossings_cut": [0, 0], "overview_crossings_cut": [0, 0]})]}),
        encoding="utf-8")
    monkeypatch.setattr(ee, "load_set", lambda p: [{"name": n, "at": [1.0, 2.0]} for n in ("a", "b")])
    monkeypatch.setattr(ee, "write_report", lambda results, a: "report")
    monkeypatch.setattr(ee, "tree_commit", lambda path: "c")
    monkeypatch.setattr(ee.earth_profile, "pyspy", lambda: "py-spy")
    monkeypatch.setenv("BNGE_HEAVY_LOCK_PATH", str(tmp_path / "heavy.lock"))
    ran = []
    monkeypatch.setattr(ee, "run_junction", lambda j, a, log: ran.append(j["name"]) or _ok_result(j["name"]))
    rc = ee.main(["--mode", "full", "--fail-fast", "--out", str(out), "--before", str(tmp_path),
                  "--after", str(tmp_path), "--baseline", str(base), "--history", str(tmp_path / "h.json")])
    assert ran == ["b"] and rc == 1, "a red junction anywhere in the results still exits 1"


def test_a_build_process_killed_from_outside_is_an_interruption(tmp_path, monkeypatch):
    import threading
    import time
    pidfile = tmp_path / "fake.pid"
    _fake_earth_view(tmp_path, monkeypatch, (
        "import os, time\n"
        f"open({str(pidfile)!r}, 'w').write(str(os.getpid()))\n"
        "time.sleep(60)\n"))
    a = _side_args(tmp_path, 60.0)
    a.profile = False
    a.search_conflict = False
    got = []

    def run():
        try:
            got.append(ee.build_side({"name": "j", "at": [1.0, 2.0]}, "after", "tree", a, lambda m: None,
                                     {"seconds": {}, "timed_out": []}))
        except BaseException as ex:  # noqa: BLE001
            got.append(ex)

    t = threading.Thread(target=run)
    t.start()
    limit = time.time() + 30
    while not pidfile.exists() and time.time() < limit:
        time.sleep(0.05)
    assert pidfile.exists(), "the fake build started"
    pid = int(pidfile.read_text())
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        os.kill(pid, 9)
    t.join(timeout=60)
    assert len(got) == 1 and isinstance(got[0], KeyboardInterrupt), got


def test_a_build_that_crashes_hard_is_a_failed_junction_with_its_exit_code(tmp_path, monkeypatch):
    body = ("import faulthandler\nfaulthandler._read_null()\n" if sys.platform == "win32"
            else "import faulthandler\nfaulthandler._sigsegv()\n")
    _fake_earth_view(tmp_path, monkeypatch, body)
    a = _side_args(tmp_path, 60.0)
    a.profile = False
    a.search_conflict = False
    logs, res = [], {"seconds": {}, "timed_out": []}
    err = ee.build_side({"name": "j", "at": [1.0, 2.0]}, "after", "tree", a, logs.append, res)
    assert err and err.startswith("earth_view exited "), err
    code = int(err.split()[2])
    assert code != 0 and ee.build_crashed(code), "the crash's own exit code is reported and seen as a crash"


def test_a_build_exiting_with_a_message_keeps_the_message_in_its_log(tmp_path, monkeypatch):
    _fake_earth_view(tmp_path, monkeypatch, "import sys\nsys.exit('missing map data')\n")
    a = _side_args(tmp_path, 60.0)
    a.profile = False
    a.search_conflict = False
    logs, res = [], {"seconds": {}, "timed_out": []}
    err = ee.build_side({"name": "j", "at": [1.0, 2.0]}, "after", "tree", a, logs.append, res)
    assert err == "earth_view exited 1 (see after/view.log)"
    log = (tmp_path / "out" / "j" / "after" / "view.log").read_text(encoding="utf-8")
    assert "missing map data" in log, "sys.exit('message') text is kept in view.log"


def test_a_build_that_fails_by_itself_is_still_a_failed_junction(tmp_path, monkeypatch):
    _fake_earth_view(tmp_path, monkeypatch, "import sys\nprint('boom', flush=True)\nsys.exit(1)\n")
    a = _side_args(tmp_path, 60.0)
    a.profile = False
    a.search_conflict = False
    logs, res = [], {"seconds": {}, "timed_out": []}
    err = ee.build_side({"name": "j", "at": [1.0, 2.0]}, "after", "tree", a, logs.append, res)
    assert err and "earth_view exited 1" in err


def test_iteration_a_before_cut_by_the_deadline_is_a_cut(tmp_path, monkeypatch):
    import types
    calls = []

    def build(j, side, tree, a, log, res=None):
        calls.append(side)
        if side == "before":
            if res is not None:
                res["cut"] = "before build stopped by the iteration limit"
            return "timed out at 60 s (a critical zone)"
        return None

    monkeypatch.setattr(ee, "build_side", build)
    monkeypatch.setattr(ee, "eval_picture", lambda j, a, res, log: str(tmp_path / "p.png"))
    a = types.SimpleNamespace(iteration=True, sides=["before", "after"], before="/b", after="/a", out=str(tmp_path),
                              before_tree="/b", image="10x10", views="top", labels=["before", "after"],
                              side_limit=60.0, cache=None)
    res = ee.run_junction({"name": "j", "at": [1.0, 2.0]}, a, lambda m: None)
    assert calls == ["before"], "a cut before side stops the junction; this tree is not built"
    assert ee.junction_outcome(res)[0] == "cut"
