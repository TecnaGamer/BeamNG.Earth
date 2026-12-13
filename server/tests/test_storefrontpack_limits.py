"""Small valid assets exercise the limits without allocating large models."""
import io
import json
from multiprocessing import get_context
from pathlib import Path
import struct
import tempfile
import time
import threading
import unittest
from unittest.mock import patch
import zipfile

from PIL import Image
from test_threedmr import _textured_glb
import storefrontpack as packs
import threedmr


def _sample(two_materials=False, two_instances=False):
    parts = [((-5, 0, -5), (5, 2, 5), "PNG", (20, 40, 80))]
    if two_materials:
        parts.append(((-2, 2, -2), (2, 4, 2), "PNG", (80, 40, 20)))
    doc, payload = threedmr._parse_glb(_textured_glb(parts))
    if two_instances:
        doc["nodes"].append({"mesh": 0, "translation": [0, 0, 15]})
        doc["scenes"][0]["nodes"].append(1)
    data = json.dumps(doc).encode()
    data += b" " * (-len(data) % 4)
    return (struct.pack("<4sII", b"glTF", 2, 28 + len(data) + len(payload))
            + struct.pack("<I4s", len(data), b"JSON") + data
            + struct.pack("<I4s", len(payload), b"BIN\0") + payload)


def _import_same_archive(archive, root, start, ready, results):
    import os
    from unittest.mock import patch

    original = packs._validate_staged
    def record_validation(stage, files):
        # A file per validator keeps counting valid even if two processes enter concurrently.
        (root/f"validator-{os.getpid()}").touch()
        time.sleep(.3)
        original(stage, files)

    ready.put(True)
    if not start.wait(20):
        raise RuntimeError("test start not signalled")
    with patch.object(packs, "_validate_staged", side_effect=record_validation):
        results.put(packs._load(archive, root).digest)


class PackLimitsTest(unittest.TestCase):
    def test_compact_ordinary_instances_are_counted_separately(self):
        data = _sample(two_instances=True)
        packs.validate_glb(data)
        for setting, cap in (("_MAX_NODE_VISITS", 1), ("_MAX_PRIMITIVES", 1),
                             ("_MAX_VERTICES", 15), ("_MAX_TRIANGLES", 23)):
            with self.subTest(setting=setting), patch.object(packs, setting, cap):
                with self.assertRaises(ValueError):
                    packs.validate_glb(data)

    def test_total_decoded_texture_budget(self):
        data = _sample(two_materials=True)
        packs.validate_glb(data)
        with patch.object(packs, "_MAX_TEXTURE_PIXELS", 127):
            with self.assertRaisesRegex(ValueError, "texture budget"):
                packs.validate_glb(data)

    def test_import_worker_validates_a_normal_staged_asset(self):
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp)
            (stage/"sample.glb").write_bytes(_sample())
            packs._validate_staged(stage, ["sample.glb"])

    def test_simultaneous_cold_import_validates_only_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root/"pack.zip"
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("sample.glb", _sample())
                z.writestr("pack.json", json.dumps({"version": 1, "chains": {}, "sites": []}))
            ctx = get_context("spawn")
            start, ready, results = ctx.Event(), ctx.Queue(), ctx.Queue()
            workers = [ctx.Process(target=_import_same_archive, args=(archive, root, start, ready, results))
                       for _ in range(2)]
            try:
                for worker in workers:
                    worker.start()
                self.assertTrue(ready.get(timeout=20))
                self.assertTrue(ready.get(timeout=20))
                start.set()
                self.assertEqual(results.get(timeout=30), results.get(timeout=30))
                self.assertEqual(len(list(root.glob("validator-*"))), 1)
                self.assertEqual(len(list((root/"threedmr_cache").glob("pack_v2_*/sample.glb"))), 1)
            finally:
                for worker in workers:
                    if worker.pid is not None:
                        worker.join(timeout=5)
                        if worker.is_alive():
                            worker.terminate()
                            worker.join(timeout=5)
                ready.close()
                results.close()
            self.assertEqual([worker.exitcode for worker in workers], [0, 0])

    def test_contended_wait_yields_scheduler_slot_and_cancels(self):
        from contextlib import contextmanager
        import pools
        import v2host
        import xproc

        yielded = threading.Event()
        cancelled = threading.Event()
        resumed = threading.Event()
        outcomes = []

        @contextmanager
        def blocked():
            yielded.set()
            try:
                yield
            finally:
                resumed.set()

        def follower(cache):
            xproc.set_thread_cancel(cancelled.is_set)
            try:
                with packs._import_lock(cache, "fixture", wait=2):
                    outcomes.append("unexpected import")
            except pools.Abandoned:
                outcomes.append("cancelled")

        with tempfile.TemporaryDirectory() as tmp, patch.object(v2host, "blocked", blocked):
            cache = Path(tmp)
            with packs._import_lock(cache, "fixture"):
                thread = threading.Thread(target=follower, args=(cache,))
                thread.start()
                try:
                    self.assertTrue(yielded.wait(2))
                finally:
                    cancelled.set()
                    thread.join(3)
                self.assertFalse(thread.is_alive())
                self.assertTrue(resumed.is_set())
                self.assertEqual(outcomes, ["cancelled"])
            # A cancelled waiter didn't remove the shared file or retain the lock.
            self.assertTrue((cache/"pack_v2_fixture.lock").is_file())
            with packs._import_lock(cache, "fixture", wait=.2):
                pass

    def test_live_decoder_applies_budget_before_expansion(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"threedmr_cache/pack_test/sample.glb"
            path.parent.mkdir(parents=True)
            path.write_bytes(_sample())
            row = {"file": "pack_test/sample.glb"}
            with patch.object(packs, "_MAX_VERTICES", 7), patch.object(threedmr, "gltf_mesh") as decode:
                with self.assertRaises(threedmr.UnsupportedModelError):
                    threedmr.load_local_model(tmp, row)
                decode.assert_not_called()

    def test_sign_dimensions_checked_before_resampling(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"small.png"
            Image.new("RGB", (9, 8)).save(path)
            with patch.object(packs, "_MAX_TEXTURE_DIMENSION", 8):
                with self.assertRaises(ValueError):
                    packs._sign(path)