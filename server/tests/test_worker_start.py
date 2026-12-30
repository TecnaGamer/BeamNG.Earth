"""What the worker processes no longer do at their start: hash every source again, run the server's script again."""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import revisit

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_shared_source_id_is_the_made_one(monkeypatch):
    monkeypatch.delenv(revisit.SOURCE_ENV, raising=False)
    made = revisit.source_id(HERE)
    assert revisit.known_source_id(HERE) == made
    revisit.share_source_id()
    stamp, _, sid = os.environ[revisit.SOURCE_ENV].partition(":")
    assert sid == made and stamp == revisit._source_stamp(HERE)
    monkeypatch.setattr(revisit, "source_id", lambda here: "made again")
    assert revisit.known_source_id(HERE) == made


def test_other_files_or_damaged_value_make_it_again(monkeypatch, tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n")
    stamp = revisit._source_stamp(str(tmp_path))
    monkeypatch.setenv(revisit.SOURCE_ENV, f"{stamp}:{'0' * 40}")
    assert revisit.known_source_id(str(tmp_path)) == "0" * 40
    (tmp_path / "a.py").write_text("x = 12\n")
    assert revisit.known_source_id(str(tmp_path)) == revisit.source_id(str(tmp_path)) != "0" * 40
    for v in ("", ":", stamp, f"{stamp}:short"):
        monkeypatch.setenv(revisit.SOURCE_ENV, v)
        assert revisit.known_source_id(str(tmp_path)) == revisit.source_id(str(tmp_path))


SCRIPT = """
import os, sys
sys.path.insert(0, {here!r})
print("script run in", "parent" if __name__ == "__main__" else "child", flush=True)
if __name__ == "__main__":
    import multiprocessing, pools
    from concurrent.futures import ProcessPoolExecutor
    if sys.argv[1] == "skip":
        pools.skip_main_reimport(); pools.skip_main_reimport()
    with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn")) as ex:
        print("answer", ex.submit(os.path.basename, "a/b").result(), flush=True)
"""


def test_workers_do_not_run_the_script_again(tmp_path):
    p = tmp_path / "script.py"
    p.write_text(SCRIPT.format(here=HERE))
    for how, runs in (("skip", 0), ("plain", 1)):
        out = subprocess.run([sys.executable, str(p), how], capture_output=True, text=True, timeout=90).stdout
        assert out.count("in child") == runs and "answer b" in out, out
