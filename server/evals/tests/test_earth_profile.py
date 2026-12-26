import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import earth_eval as ee  # noqa: E402
import earth_profile as ep  # noqa: E402


def _raw(tmp_path, tree):
    """A py-spy raw profile of two stacks in our tree's code under numpy, and one in a library's alone."""
    t = str(tree)
    lib = r"C:\Python\Lib\site-packages\numpy\core\x.py"
    lines = [
        f'process 1:"python earth_view.py";main ({t}\\server\\evals\\earth_view.py:10);solve ({t}\\server\\grade3d\\solve.py:5);'
        f'solve ({t}\\server\\grade3d\\solve.py:9);dot ({lib}:3) 30',
        f'process 1:"python earth_view.py";main ({t}\\server\\evals\\earth_view.py:10);ground ({t}\\server\\grading.py:77) 10',
        f'process 1:"python earth_view.py";thread (5);run ({lib}:1) 5',
    ]
    p = tmp_path / "after" / ep.RAW
    p.parent.mkdir(parents=True)
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(p)


def test_a_profile_counts_each_function_once_a_sample_and_our_deepest_frame(tmp_path):
    tree = tmp_path / "tree"
    p = ep.read(_raw(tmp_path, tree), str(tree))
    assert p["samples"] == 45
    assert p["inclusive"]["main (server/evals/earth_view.py)"] == 40
    assert p["inclusive"]["solve (server/grade3d/solve.py)"] == 30, "a recursive function counted once a sample"
    assert not any("numpy" in k for k in p["inclusive"]), "inclusive lists our functions only"
    assert p["self"]["dot (numpy/core/x.py)"] == 30 and p["self"]["run (numpy/core/x.py)"] == 5
    assert p["deepest"]["solve (server/grade3d/solve.py:9)"] == 30 and p["deepest"]["ground (server/grading.py:77)"] == 10


def test_the_summary_and_the_rollup_name_the_time_and_the_junctions_over_the_gate(tmp_path):
    tree = tmp_path / "tree"
    out = tmp_path / "run"
    raw = _raw(out / "slow", tree)
    txt = ep.write_summary("slow", raw, str(tree), 130.0)
    s = open(txt, encoding="utf-8").read()
    assert "130.0 s wall, 4.5 s sampled" in s and "solve (server/grade3d/solve.py)" in s
    results = [{"name": "slow", "seconds": {"after": 130.0}}, {"name": "quick", "seconds": {"after": 20.0}},
               {"name": "lost", "seconds": {"after": 30.0}, "profile_error": "py-spy wrote no profile"}]
    md = open(ep.rollup(str(out), results, str(tree), 120.0), encoding="utf-8").read()
    over = md.split("## Over 120 s")[1].split("##")[0]
    assert "**slow**: 130 s" in over and "quick" not in over
    assert "| lost | 30 | - | py-spy wrote no profile |" in md
    assert "| 4 | 88.9 | `main (server/evals/earth_view.py)` | slow 4 |" in md


def test_an_eval_stops_without_py_spy(tmp_path, monkeypatch):
    monkeypatch.setattr(ep.shutil, "which", lambda name: None)
    with pytest.raises(SystemExit, match="py-spy"):
        ee.main(["--before", str(tmp_path), "--after", str(tmp_path), "--out", str(tmp_path / "o")])


def _profile_namespace(tmp_path):
    import types
    return types.SimpleNamespace(out=str(tmp_path / "out"), image="10x10", views="top", reuse=False,
                                 no_buildings=False, cache=None, before_from=None, side_limit=60.0,
                                 before="b", after="a", profile=True, fail_fast=False, search_conflict=False,
                                 deadline=None, labels=["b", "a"])


def _fake_view(tmp_path, monkeypatch, body="import time\ntime.sleep(0.1)\n"):
    here = tmp_path / "here"
    here.mkdir()
    (here / "earth_view.py").write_text(body, encoding="utf-8")
    monkeypatch.setattr(ee, "HERE", str(here))
    monkeypatch.setenv("BNGE_HEAVY_LOCK_PATH", str(tmp_path / "heavy.lock"))


def test_build_seconds_are_read_before_py_spy_finish(tmp_path, monkeypatch):
    calls = []

    class Timing(list):
        def append(self, v):
            calls.append("time")
            super().append(v)

    monkeypatch.setattr(ep, "start", lambda pid, raw: object())
    monkeypatch.setattr(ep, "finish", lambda spy, raw: calls.append("finish") or None)
    timing = Timing()
    rc, _line, timed, spy_err = ee.run_watched(
        [sys.executable, "-c", "print('ok')"], str(tmp_path / "view.log"), dict(os.environ), str(tmp_path),
        None, None, str(tmp_path / "profile.raw"), timing=timing)
    assert rc == 0 and not timed and spy_err is None and timing
    assert calls == ["time", "finish"], "the build time is taken before py-spy's finish is called"


def test_a_py_spy_failure_during_build_is_noted_not_fatal(tmp_path, monkeypatch):
    _fake_view(tmp_path, monkeypatch)
    monkeypatch.setattr(ep, "start", lambda pid, raw: (_ for _ in ()).throw(SystemExit("py-spy broke")))
    logs, res = [], {"seconds": {}, "timed_out": []}
    assert ee.build_side({"name": "j", "at": [1.0, 2.0]}, "after", str(tmp_path), _profile_namespace(tmp_path),
                         logs.append, res) is None
    assert "py-spy broke" in res["profile_error"], res
    assert any("NO PROFILE" in m for m in logs)


def test_the_report_row_links_the_profile_or_notes_its_failure(tmp_path):
    import types
    (tmp_path / "x" / "after").mkdir(parents=True)
    (tmp_path / "x" / "after" / ep.TXT).write_text("profile\n", encoding="utf-8")
    a = types.SimpleNamespace(out=str(tmp_path), before="b", after="a", side_limit=None)
    ee.write_report([{"name": "x", "error": "boom"},
                     {"name": "y", "error": "boom2", "profile_error": "py-spy missing"}], a)
    md = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "[x/after/profile.txt](x/after/profile.txt)" in md
    assert "no profile: py-spy missing" in md


def test_an_after_side_built_leaves_its_profile_and_summary(tmp_path, monkeypatch):
    here = tmp_path / "here"
    here.mkdir()
    (here / "earth_view.py").write_text("import time\nt = time.time()\nwhile time.time() - t < 2.0:\n    sum(range(1000))\n",
                                        encoding="utf-8")
    monkeypatch.setattr(ee, "HERE", str(here))
    monkeypatch.setenv("BNGE_HEAVY_LOCK_PATH", str(tmp_path / "heavy.lock"))
    import types
    a = types.SimpleNamespace(out=str(tmp_path / "out"), image="10x10", views="top", reuse=False, no_buildings=False,
                              cache=None, before_from=None, side_limit=60.0, before="b", after="a")
    logs, res = [], {}
    assert ee.build_side({"name": "j", "at": [1.0, 2.0]}, "after", str(tmp_path), a, logs.append, res) is None
    side = tmp_path / "out" / "j" / "after"
    assert "profile_error" not in res, res
    assert (side / ep.RAW).stat().st_size > 0 and "s sampled" in (side / ep.TXT).read_text(encoding="utf-8")
    assert any("profile" in m for m in logs)
