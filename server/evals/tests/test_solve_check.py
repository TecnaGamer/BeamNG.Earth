"""server/evals/solve_check.py: the merge check's own logic (the junction set as earth_eval reads it, a failure's place,
what is new against a former run); no Earth build.

    python -m pytest tests
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import solve_check as sc  # noqa: E402

ROOM = ("NotSolved: grade3d: the room between roads beside each other not solved (#319): The HiGHS status code was not "
        "recognized. (HiGHS Status 15: model_status is Unknown)")
BLOCK = ("NotSolved: grade3d: block (2, -6) of region (519, 349) at 49.42248, 2.68841 has no answer: its laws and clearances "
         "cannot hold together with the map's joins (57 paths, 64897 rows, LP {'wall_s': 0.83})")


def test_the_junctions_are_the_eval_s_points_with_its_anchors(tmp_path):
    p = tmp_path / "j.json"
    p.write_text(json.dumps({"junctions": [
        {"name": "a", "at": [49.371, 8.6861]},
        {"name": "b", "at": [35.4, 139.6], "anchor": [35.41, 139.62], "aid": 7},
        {"name": "c", "anchor": [1.0, 2.0], "xy": [10, 20]}]}), encoding="utf-8")
    got = sc.junctions(str(p))
    assert got == [("a", (49.37, 8.69), (49.371, 8.6861), 9), ("b", (35.41, 139.62), (35.4, 139.6), 7)]
    assert [g[0] for g in sc.junctions(str(p), {"b"})] == ["b"]


def test_the_repository_s_set_reads():
    js = sc.junctions(os.path.join(os.path.dirname(__file__), "..", "junctions.json"))
    assert len(js) >= 20 and len({j[0] for j in js}) == len(js)


def test_a_failure_s_place_is_its_block_or_its_kind():
    assert sc.failure_key(BLOCK) == "block 2,-6 of region 519,349"
    assert sc.failure_key(BLOCK.replace("0.83", "1.20")) == sc.failure_key(BLOCK)
    assert sc.failure_key(ROOM) == sc.failure_key(ROOM.replace("15", "4"))
    assert sc.failure_key(ROOM) != sc.failure_key(BLOCK)


def test_failed_blocks_are_read_from_the_field_or_the_failure_text():
    assert sc.failed_blocks({"failed_blocks": ["block 8,-7 of region 519,349"]}) == ["block 8,-7 of region 519,349"]
    assert sc.failed_blocks({"failures": [BLOCK]}) == ["block 2,-6 of region 519,349"]
    assert sc.failed_blocks({"label": "failed (fails on main too): " + BLOCK}) == ["block 2,-6 of region 519,349"]
    assert sc.failed_blocks({"label": "failed early: no block here"}) == []
    assert sc.failed_blocks(None) == []


def test_blocks_are_ordered_failed_first_then_site_then_the_rest_stably():
    tasks = [("q", 0), ("site", 1), ("failed", 2), ("site2", 3), ("r", 4)]
    got = sc.order_blocks(tasks, {"failed"}, {"site", "site2"})
    assert [k for k, _ in got] == ["failed", "site", "site2", "q", "r"]
    assert {k for k, _ in got} == {k for k, _ in tasks} and len(got) == len(tasks)


def _stub_tree(tmp_path, blocks, site=(), block_cfg=None):
    """A temp Earth tree holding a copy of solve_check.py and stub blockworker/geodesy/mapcells/grade3d.region
    (stub blocks from stub.json; calls recorded in calls.txt), to run the real child process with no Earth build."""
    import shutil as _shutil
    root = tmp_path / "tree"
    server = root / "server"
    (server / "evals").mkdir(parents=True)
    (server / "grade3d").mkdir()
    (server / "tests").mkdir()
    here = os.path.join(os.path.dirname(__file__), "..", "solve_check.py")
    _shutil.copy(here, server / "evals" / "solve_check.py")
    (server / "grade3d" / "__init__.py").write_text("", encoding="utf-8")
    (server / "blockworker.py").write_text('''
class _Frame:
    def geodetic_to_enu(self, la, lo, h):
        return 0.0, 0.0, 0.0
class _Planner:
    def __init__(self):
        self.region = (519, 349)
        self.frame = _Frame()
class _Store:
    def planner_of_cell(self, cell):
        return _Planner()
class _State:
    def __init__(self, *a, **k):
        self.plan_store = _Store()
    def anchor(self, *a):
        pass
def _state(*a, **k):
    return _State()
_s = None
''', encoding="utf-8")
    (server / "geodesy.py").write_text('''
class EnuFrame:
    def __init__(self, *a):
        pass
    def geodetic_to_enu(self, la, lo, h):
        return 0.0, 0.0, 0.0
''', encoding="utf-8")
    (server / "mapcells.py").write_text("def cells_for_frame_box(ev, box):\n    return ['cell1']\n", encoding="utf-8")
    (server / "tests" / "runguard.py").write_text("def crash_name(rc):\n    return None\n", encoding="utf-8")
    (server / "stub.json").write_text(json.dumps({"blocks": list(blocks), "site_blocks": list(site),
                                                  "block": block_cfg or {}}), encoding="utf-8")
    (server / "grade3d" / "region.py").write_text('''
import json, os, threading, time
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKERS = 6
_LOCK = threading.Lock()
class _Panic(BaseException):
    pass
def _cfg():
    with open(os.path.join(_ROOT, "stub.json"), encoding="utf-8") as f:
        return json.load(f)
def cell_box(pl, home):
    return (0.0, 0.0), (1500.0, 1500.0)
def blocks_over(lo, hi):
    return [tuple(b) for b in _cfg().get("site_blocks", [])]
def cell_prepare(pl, cell):
    return (None, None, [tuple(b) for b in _cfg()["blocks"]])
def block(pl, bx, by):
    key = "%d,%d" % (bx, by)
    with _LOCK:
        with open(os.path.join(_ROOT, "calls.txt"), "a", encoding="utf-8") as f:
            f.write(key + "\\n")
    info = _cfg().get("block", {}).get(key, {})
    if info.get("print"):
        print(info["print"], flush=True)
    if info.get("sleep"):
        time.sleep(info["sleep"])
    if info.get("panic"):
        raise _Panic(info["panic"])
    if info.get("fail"):
        raise RuntimeError(info["fail"])
''', encoding="utf-8")
    return server


def _load_stub(server, tag):
    import importlib.util
    path = server / "evals" / "solve_check.py"
    spec = importlib.util.spec_from_file_location("stub_solve_check_" + tag, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_real_child_ignores_a_stale_failed_block(tmp_path):
    server = _stub_tree(tmp_path, [(1, 1), (2, 2), (3, 3)], site=[(2, 2)])
    stub = _load_stub(server, "stale")
    got = stub.run([("j", (0.0, 0.0), (0.0, 0.0), 9, ["block 99,99 of region 519,349"], True)],
                   str(tmp_path), 30.0, None, lambda m: None)
    assert got["j"]["status"] == "ok", got
    calls = (server / "calls.txt").read_text(encoding="utf-8").split()
    assert calls[0] == "2,2" and sorted(calls) == ["1,1", "2,2", "3,3"], \
        "only the needed blocks, site first; the stale id ignored"
    assert "99,99" not in calls


def test_real_child_a_panic_is_a_failed_block_in_both_modes(tmp_path):
    for tag, stop in (("standalone", False), ("stop", True)):
        d = tmp_path / tag
        server = _stub_tree(d, [(1, 1), (2, 2)], block_cfg={"1,1": {"panic": "rust panic detail"}})
        stub = _load_stub(server, tag)
        spec = ["block 1,1 of region 519,349"] if stop else None
        item = (("j", (0.0, 0.0), (0.0, 0.0), 9, spec, True) if stop else ("j", (0.0, 0.0), (0.0, 0.0), 9))
        t = __import__("time").time()
        got = stub.run([item], str(d), 30.0, None, lambda m: None)
        assert __import__("time").time() - t < 10.0, "a panic did not hang to the timeout"
        r = got["j"]
        assert r["status"] == "failed" and any("rust panic detail" in f for f in r["failures"]), r
        calls = (server / "calls.txt").read_text(encoding="utf-8").split()
        if stop:
            assert calls == ["1,1"], "iteration mode stops at the panic"
        else:
            assert sorted(calls) == ["1,1", "2,2"], "standalone goes on to the other block"


def test_real_child_result_channel_never_mixes_with_worker_prints(tmp_path):
    server = _stub_tree(tmp_path, [(1, 1), (2, 2), (3, 3), (4, 4), (5, 5), (6, 6)],
                        block_cfg={"1,1": {"fail": "boom"},
                                   "2,2": {"print": "WORKER PRINT " * 20},
                                   "3,3": {"print": "WORKER PRINT " * 20},
                                   "4,4": {"print": "WORKER PRINT " * 20},
                                   "5,5": {"print": "WORKER PRINT " * 20},
                                   "6,6": {"print": "WORKER PRINT " * 20}})
    stub = _load_stub(server, "race")
    for _ in range(10):
        got = stub.run([("j", (0.0, 0.0), (0.0, 0.0), 9, ["block 1,1 of region 519,349"], True)],
                       str(tmp_path), 30.0, None, lambda m: None)
        assert got["j"]["status"] == "failed" and "boom" in " ".join(got["j"]["failures"]), got


def test_run_passes_the_failed_blocks_first_to_the_child(tmp_path, monkeypatch):
    calls = []

    class P:
        returncode = 0
        stdout = "SOLVE_CHECK " + json.dumps({"status": "failed", "failures": [BLOCK], "seconds": 1.0,
                                              "failed_blocks": ["block 2,-6 of region 519,349"],
                                              "blocks": [{"block": "block 2,-6 of region 519,349", "seconds": 0.5,
                                                          "status": "failed"}]}) + "\n"
        stderr = ""

    result = {"status": "failed", "failures": [BLOCK], "seconds": 1.0,
              "failed_blocks": ["block 2,-6 of region 519,349"],
              "blocks": [{"block": "block 2,-6 of region 519,349", "seconds": 0.5, "status": "failed"}]}

    def fake_run(cmd, **kw):
        calls.append(cmd)
        with open(cmd[cmd.index("--result") + 1], "w", encoding="utf-8") as f:
            json.dump(result, f)
        return P()

    monkeypatch.setattr(sc.subprocess, "run", fake_run)
    got = sc.run([("j", (1.0, 2.0), (1.0, 2.0), 9, ["block 2,-6 of region 519,349"], True)],
                 str(tmp_path), 60.0, None)
    assert "--first" in calls[0] and calls[0][calls[0].index("--first") + 1] == "block 2,-6 of region 519,349"
    assert "--stop-first" in calls[0]
    assert got["j"]["failed_blocks"] == ["block 2,-6 of region 519,349"]
    calls.clear()
    sc.run([("j", (1.0, 2.0), (1.0, 2.0), 9)], str(tmp_path), 60.0, None)
    assert "--stop-first" not in calls[0] and "--first" not in calls[0], "standalone solves every block"


def test_only_a_failure_the_former_run_did_not_have_is_new():
    before = {"a5": {"status": "failed", "failures": [ROOM]}, "comp": {"status": "ok", "failures": []},
              "slow": {"status": "ok", "failures": []}}
    now = {"a5": {"status": "failed", "failures": [ROOM]}, "comp": {"status": "failed", "failures": [BLOCK]},
           "slow": {"status": "timeout", "failures": ["no result in 1800 s"]}, "fresh": {"status": "ok", "failures": []}}
    assert sc.new_failures(now, before) == {"comp": ["block 2,-6 of region 519,349"], "slow": ["timeout"]}
    # (a failure fixed is not new; nothing failing is nothing new)
    assert sc.new_failures(before, now) == {}


def _lp(cost, A, hi, col_hi):
    import numpy as np
    import scipy.sparse as sp
    from types import SimpleNamespace
    return SimpleNamespace(cost=np.asarray(cost, np.float64), A=sp.csr_matrix(A), lo=np.full(len(hi), -np.inf),
                           hi=np.asarray(hi, np.float64), col_lo=np.array([0.0, -np.inf]),
                           col_hi=np.asarray(col_hi, np.float64))


def test_a_program_s_key_is_its_every_entry_and_the_solver_s_code():
    import numpy as np
    import scipy.sparse as sp
    A = np.array([[1.0, 0.0], [0.5, -2.0]])
    lp = _lp([1.0, 2.0], A, [1.0, 3.0], [np.inf, 5.0])
    k = sc.program_key((lp,), {}, "v1")
    assert sc.program_key((_lp([1.0, 2.0], sp.coo_matrix(A), [1.0, 3.0], [np.inf, 5.0]),), {}, "v1") == k
    assert sc.program_key((_lp([1.0, 2.0], A, [1.0, 3.0000001], [np.inf, 5.0]),), {}, "v1") != k
    assert sc.program_key((_lp([1.0, 2.0], A, [1.0, 3.0], [np.inf, 6.0]),), {}, "v1") != k
    assert sc.program_key((lp, {"solver": "ipm"}), {}, "v1") != k
    assert sc.program_key((lp,), {}, "v2") != k


def test_an_unchanged_program_gets_its_kept_answer_without_solving(tmp_path):
    import types
    import numpy as np
    calls = []

    def highs(lp, options=None):
        calls.append(1)
        return {"x": np.asarray(lp.cost) * 2, "status": "Optimal"}

    def _run(lp, options):
        return None
    solve = types.SimpleNamespace(highs=highs, _run=_run)
    stats = dict(programs=0, kept=0, highs_s=0.0)
    sc.keep_answers(solve, str(tmp_path), stats)
    A = np.eye(2)
    a = solve.highs(_lp([1.0, 2.0], A, [1.0, 1.0], [np.inf, np.inf]))
    again = types.SimpleNamespace(highs=highs, _run=_run)      # (a later run: a new process, the same folder)
    sc.keep_answers(again, str(tmp_path), stats)
    b = again.highs(_lp([1.0, 2.0], A, [1.0, 1.0], [np.inf, np.inf]))
    again.highs(_lp([1.0, 3.0], A, [1.0, 1.0], [np.inf, np.inf]))
    assert len(calls) == 2 and stats["programs"] == 3 and stats["kept"] == 1
    assert np.array_equal(a["x"], b["x"]) and b["status"] == "Optimal"
