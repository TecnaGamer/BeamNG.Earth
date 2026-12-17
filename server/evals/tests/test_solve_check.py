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
