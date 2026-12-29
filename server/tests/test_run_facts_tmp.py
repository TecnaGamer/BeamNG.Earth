"""tq456 slice A (tq451 adjudication F7, r2 S4): the run file of a layer's level ranges (roads._run_facts_store) is
written by every process of the run that made them (owner or not, xproc.once's (None, False)). staging.tmp_for gives
`<path>.tmp` outside the game's staging folder, so two writers shared one temp file: the second truncated it while the
first renamed it in, and a reader (roads._run_facts_load) saw half a document. Each writer now has a temp of its own
beside the file, renamed in the same way; the file's bytes are unchanged.

test_interleaved_writers_never_show_a_partial_file failed on dev f0f09aa04 (the reader saw writer B's half)."""
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import roads  # noqa: E402
import staging  # noqa: E402

WAIT_S = 5.0


def doc(tag, n=3):
    """A run file's document of n features (as _cell_ranges writes it), tagged so the writers' differ."""
    rows = [[[0.0, 0.25, "bridge"], [0.25, 1.0, tag]] for _ in range(n)]
    return {"raw": rows, "lvl": rows, "rule": False}


class RunFactsTmp(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=os.environ.get("BNGE_TEST_TMP"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "plans", "run", "facts", "0123456789abcdef0123.json")

    def test_interleaved_writers_never_show_a_partial_file(self):
        """A writes its whole document; B starts writing its own; A renames its temp in; a reader reads the file: it
        is one whole document (A's), never B's half. B finishes and renames in: B's whole document."""
        b_half, read_done, a_closed = threading.Event(), threading.Event(), threading.Event()
        a_id = []
        tmps = []
        real_replace = staging.replace

        def half_open(file, mode="r", **kw):
            """open(); what writer B writes stops half way until the reader has read."""
            f = open(file, mode, **kw)
            if "w" in mode and threading.get_ident() not in a_id:
                write = f.write

                def halves(text):
                    write(text[:len(text) // 2])
                    f.flush()
                    b_half.set()
                    self.assertTrue(read_done.wait(WAIT_S), "the reader read")
                    write(text[len(text) // 2:])
                f = mock.MagicMock(wraps=f)
                f.__enter__.return_value = SimpleNamespace(write=halves)
                f.__exit__.side_effect = lambda *a: f.close()
            return f

        def replace(tmp, path):
            tmps.append(tmp)
            if threading.get_ident() in a_id:     # (A's temp written and closed: B begins; A renames once B is
                a_closed.set()                      # half way)
                self.assertTrue(b_half.wait(WAIT_S), "B began writing before A's rename")
            return real_replace(tmp, path)

        def writer_a():
            a_id.append(threading.get_ident())
            roads._run_facts_store(self.path, doc("ground"))

        def writer_b():
            roads._run_facts_store(self.path, doc("tunnel"))

        with mock.patch.object(roads, "open", half_open, create=True), mock.patch.object(staging, "replace", replace):
            ta = threading.Thread(target=writer_a)
            ta.start()
            self.assertTrue(a_closed.wait(WAIT_S))
            tb = threading.Thread(target=writer_b)
            tb.start()
            ta.join(WAIT_S * 2)
            try:
                with open(self.path, encoding="utf-8") as f:
                    seen = f.read()
            finally:
                read_done.set()
                tb.join(WAIT_S * 2)
        self.assertFalse(ta.is_alive() or tb.is_alive())
        try:
            got = json.loads(seen)
        except ValueError:
            self.fail(f"the reader saw a partial document: {seen!r}")
        self.assertEqual(got, doc("ground"), "A's whole document")
        self.assertEqual(roads._run_facts_load(self.path, 3), doc("tunnel"), "then B's whole document")
        self.assertEqual(len(tmps), 2)
        self.assertNotEqual(tmps[0], tmps[1], "each writer its own temp file")
        for t in tmps:
            self.assertEqual(os.path.dirname(t), os.path.dirname(self.path), "beside the file (same filesystem)")
        self.assertEqual(sorted(os.listdir(os.path.dirname(self.path))), [os.path.basename(self.path)],
                         "no temp file left")

    def test_concurrent_writers_and_reader_see_whole_documents(self):
        """Four threads rewriting the file while a reader reads it: every read is a whole document of one writer."""
        docs = [doc(f"w{i}", n=200) for i in range(4)]
        stop = threading.Event()
        bad = []

        def write(d):
            for _ in range(40):
                roads._run_facts_store(self.path, d)

        def read():
            while not stop.is_set():
                try:
                    with open(self.path, encoding="utf-8") as f:
                        text = f.read()
                except OSError:
                    continue
                try:
                    if json.loads(text) not in docs:
                        bad.append(text[:80])
                except ValueError:
                    bad.append(text[:80])
        r = threading.Thread(target=read)
        r.start()
        ws = [threading.Thread(target=write, args=(d,)) for d in docs]
        for w in ws:
            w.start()
        for w in ws:
            w.join()
        stop.set()
        r.join()
        self.assertEqual(bad, [], "a read saw a partial or mixed document")
        self.assertIn(roads._run_facts_load(self.path, 200), docs)

    def test_temp_names_differ_per_call_and_thread(self):
        names = {roads._run_facts_tmp(self.path) for _ in range(3)}
        out = []
        t = threading.Thread(target=lambda: out.append(roads._run_facts_tmp(self.path)))
        t.start()
        t.join()
        names.add(out[0])
        self.assertEqual(len(names), 4)
        for n in names:
            self.assertTrue(n.startswith(self.path + ".") and n.endswith(".tmp"), n)

    def test_bytes_unchanged(self):
        """The file holds json.dump's bytes of the document, as before."""
        d = doc("ground")
        roads._run_facts_store(self.path, d)
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(f.read(), json.dumps(d))

    def test_failed_write_leaves_no_temp(self):
        def boom(tmp, path):
            raise OSError("held")
        with mock.patch.object(staging, "replace", boom):
            roads._run_facts_store(self.path, doc("ground"))
        self.assertFalse(os.path.exists(self.path))
        self.assertEqual(os.listdir(os.path.dirname(self.path)), [], "this writer's temp removed")


if __name__ == "__main__":
    unittest.main()
