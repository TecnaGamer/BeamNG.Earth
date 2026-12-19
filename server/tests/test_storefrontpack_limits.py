"""Small valid assets exercise the limits without allocating large models."""
import io
import json
from multiprocessing import get_context
import os
from pathlib import Path
import stat
import struct
import sys
import tempfile
import time
import threading
import types
import unittest
from unittest.mock import Mock, patch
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


def _repack(doc, payload):
    data = json.dumps(doc).encode()
    data += b" " * (-len(data) % 4)
    return (struct.pack("<4sII", b"glTF", 2, 28 + len(data) + len(payload))
            + struct.pack("<I4s", len(data), b"JSON") + data
            + struct.pack("<I4s", len(payload), b"BIN\0") + payload)


def _shared_image_sample():
    """Two materials that use the same stored image."""
    doc, payload = threedmr._parse_glb(_sample(two_materials=True))
    doc["materials"][1]["pbrMetallicRoughness"]["baseColorTexture"]["index"] = 0
    return _repack(doc, payload), doc["bufferViews"][doc["images"][0]["bufferView"]]["byteLength"]


def _manifest():
    return json.dumps({"version": 1, "chains": {}, "sites": []})


def _write_pack(archive, files=None, manifest=None):
    with zipfile.ZipFile(archive, "w") as z:
        for name, content in (files if files is not None else {"sample.glb": _sample()}).items():
            z.writestr(name, content)
        z.writestr("pack.json", _manifest() if manifest is None else manifest)


def _report_limits(queue, archive, stage, digest):
    """Run the import worker's entry point, then report the limits it left on this process."""
    import resource
    receiver, sender = get_context("spawn").Pipe(duplex=False)
    packs._import_worker(archive, stage, digest, sender)
    queue.put((receiver.recv(), {name: resource.getrlimit(getattr(resource, name))
                                 for name in ("RLIMIT_CPU", "RLIMIT_AS", "RLIMIT_FSIZE")}))


def _die(path, stage, digest, result):
    import os
    os._exit(3)


def _stall(path, stage, digest, result):
    """An import worker that never answers; it leaves its pid where the test can look for it."""
    import os
    Path(os.environ["STOREFRONT_TEST_PIDFILE"]).write_text(str(os.getpid()))
    time.sleep(60)


def _swap_after_hash(path, stage, digest, result):
    """The real import worker, except that the archive is replaced the moment the worker has read and hashed it."""
    original = packs._copy_archive

    def copy_then_swap(source, copy, expected):
        original(source, copy, expected)
        _write_pack(source, {"other.glb": _sample()})

    packs._copy_archive = copy_then_swap
    packs._import_worker(path, stage, digest, result)


def _import_same_archive(archive, root, start, ready, results):
    import os
    from unittest.mock import patch

    original = packs._import_staged
    def record_validation(path, stage, digest):
        # A file per validator keeps counting valid even if two processes enter concurrently.
        (root/f"validator-{os.getpid()}").touch()
        time.sleep(.3)
        original(path, stage, digest)

    ready.put(True)
    if not start.wait(20):
        raise RuntimeError("test start not signalled")
    with patch.object(packs, "_import_staged", side_effect=record_validation):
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

    def graph_sample(self, nodes, roots=(0,)):
        doc, payload = threedmr._parse_glb(_sample())
        doc["nodes"], doc["scenes"][0]["nodes"] = nodes, list(roots)
        return _repack(doc, payload)

    def test_shared_node_graphs_are_refused_before_the_decoder_expands_them(self):
        depth = 40       # every node lists the next one twice: 2**40 paths to the mesh
        diamond = [{"children": [1]}] + [{"children": [k + 1, k + 1]} for k in range(1, depth)] + [{"mesh": 0}]
        wide = [{"children": [1] * 5000}, {"mesh": 0}]
        cycle = [{"children": [1]}, {"children": [0], "mesh": 0}]
        chain = [{"children": [k + 1]} for k in range(packs._MAX_DEPTH + 1)] + [{"mesh": 0}]
        for name, nodes in (("diamond", diamond), ("wide", wide), ("cycle", cycle), ("deep chain", chain)):
            with self.subTest(graph=name), patch.object(threedmr, "gltf_mesh", side_effect=AssertionError("expanded")):
                started = time.monotonic()
                with self.assertRaisesRegex(ValueError, "scene graph"):
                    packs.validate_glb(self.graph_sample(nodes))
                self.assertLess(time.monotonic() - started, 2)

    def test_a_shared_node_within_the_budget_is_accepted(self):
        packs.validate_glb(self.graph_sample([{"children": [1, 1, 1]}, {"mesh": 0}]))

    def test_total_decoded_texture_budget(self):
        data = _sample(two_materials=True)
        packs.validate_glb(data)
        with patch.object(packs, "_MAX_TEXTURE_PIXELS", 127):
            with self.assertRaisesRegex(ValueError, "texture budget"):
                packs.validate_glb(data)

    def test_encoded_texture_bytes_count_every_use_of_a_shared_image(self):
        data, length = _shared_image_sample()
        packs.validate_glb(data)
        with patch.object(packs, "_MAX_TEXTURE_BYTES", length * 3 // 2):
            with self.assertRaisesRegex(ValueError, "encoded texture budget"):
                packs.validate_glb(data)
            packs.validate_glb(_sample())

    def test_encoded_budget_is_checked_before_any_image_is_decoded(self):
        data, length = _shared_image_sample()
        with patch.object(packs, "_MAX_TEXTURE_BYTES", length), \
                patch("PIL.Image.open", side_effect=AssertionError("decoded")):
            with self.assertRaisesRegex(ValueError, "encoded texture budget"):
                packs.validate_glb(data)

    def test_a_shared_image_is_opened_once_but_its_pixels_count_for_each_use(self):
        data, _ = _shared_image_sample()
        opened = []
        real = Image.open

        def spy(*args, **kwargs):
            opened.append(1)
            return real(*args, **kwargs)

        with patch("PIL.Image.open", spy):
            packs.validate_glb(data)
        self.assertEqual(len(opened), 1)
        with patch.object(packs, "_MAX_TEXTURE_PIXELS", 127):       # one 8x8-ish use passes, two do not
            with self.assertRaisesRegex(ValueError, "decoded texture budget"):
                packs.validate_glb(data)

    def test_cached_model_load_applies_the_texture_byte_budget_before_expansion(self):
        data, length = _shared_image_sample()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"threedmr_cache/pack_test/sample.glb"
            path.parent.mkdir(parents=True)
            path.write_bytes(data)
            with patch.object(packs, "_MAX_TEXTURE_BYTES", length), patch.object(threedmr, "gltf_mesh") as decode:
                with self.assertRaises(threedmr.UnsupportedModelError):
                    threedmr.load_local_model(tmp, {"file": "pack_test/sample.glb"})
                decode.assert_not_called()

    def test_import_worker_unpacks_and_validates_a_normal_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive, stage = Path(tmp)/"pack.zip", Path(tmp)/"stage"
            stage.mkdir()
            manifest = json.dumps({"version": 1, "chains": {}, "sites": []}).encode()
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("sample.glb", _sample())
                z.writestr("pack.json", manifest)
            packs._import_staged(archive, stage, packs._sha256_of(archive))
            self.assertEqual((stage/"sample.glb").read_bytes(), _sample())
            self.assertEqual((stage/"pack.json").read_bytes(), manifest)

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
                self.assertEqual(len(list((root/"threedmr_cache").glob("pack_v3_*/sample.glb"))), 1)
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
            self.assertTrue((cache/"pack_v3_fixture.lock").is_file())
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


class PackImportIsolationTest(unittest.TestCase):
    """The server process never opens the archive as a zip: the import worker does, and only its result is published."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.archive = self.root/"pack.zip"

    def published(self):
        cache = self.root/"threedmr_cache"
        return sorted(p.name for p in cache.iterdir()) if cache.is_dir() else []

    def test_server_process_never_parses_the_archive(self):
        _write_pack(self.archive)
        with patch.object(packs.zipfile, "ZipFile", side_effect=AssertionError("parsed in the server")):
            pack = packs._load(self.archive, self.root)
        self.assertEqual((pack.folder/"sample.glb").read_bytes(), _sample())
        self.assertEqual(json.loads((pack.folder/"pack.json").read_bytes()), json.loads(_manifest()))

    def test_oversized_file_is_refused_before_hashing_or_import(self):
        _write_pack(self.archive)
        with patch.object(packs, "_MAX_SIZE", 64), patch.object(packs, "_import_staged", side_effect=AssertionError), \
                patch.object(packs.hashlib, "sha256", side_effect=AssertionError("hashed")):
            with self.assertRaisesRegex(ValueError, "256 MiB"):
                packs._load(self.archive, self.root)
        self.assertEqual(self.published(), [])

    def test_hostile_archives_fail_in_the_worker_and_publish_nothing(self):
        def corrupt():
            self.archive.write_bytes(b"PK\x03\x04 not really a zip" * 100)

        def parent_directory_name():
            _write_pack(self.archive, {"../evil.glb": b"x"})

        def reserved_device_name():
            _write_pack(self.archive, {"CON.png": b"x"})

        def symlink_entry():
            with zipfile.ZipFile(self.archive, "w") as z:
                link = zipfile.ZipInfo("link.glb")
                link.create_system = 3
                link.external_attr = (stat.S_IFLNK | 0o777) << 16
                z.writestr(link, "/etc/passwd")
                z.writestr("pack.json", _manifest())

        def many_entries():
            _write_pack(self.archive, {f"{i}.png": b"" for i in range(6001)})

        def declared_size_past_the_limit():
            with zipfile.ZipFile(self.archive, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
                with z.open("big.glb", "w", force_zip64=True) as out:
                    chunk = bytes(1 << 20)
                    for _ in range(257):
                        out.write(chunk)
                z.writestr("pack.json", _manifest())

        def oversized_manifest():
            _write_pack(self.archive, manifest=" " * ((4 << 20) + 1))

        def missing_manifest():
            with zipfile.ZipFile(self.archive, "w") as z:
                z.writestr("sample.glb", _sample())

        for name, build, message in (("corrupt", corrupt, "BadZipFile"),
                                     ("parent directory", parent_directory_name, "Invalid storefront pack contents"),
                                     ("reserved name", reserved_device_name, "Invalid storefront pack contents"),
                                     ("symlink", symlink_entry, "Invalid storefront pack contents"),
                                     ("entries", many_entries, "Invalid storefront pack contents"),
                                     ("declared size", declared_size_past_the_limit, "Invalid storefront pack contents"),
                                     ("manifest", oversized_manifest, "Oversized storefront manifest"),
                                     ("no manifest", missing_manifest, "no pack.json")):
            with self.subTest(case=name):
                build()
                with patch.object(packs.zipfile, "ZipFile", side_effect=AssertionError("parsed in the server")):
                    with self.assertRaisesRegex(ValueError, message):
                        packs._load(self.archive, self.root)
                self.assertEqual([n for n in self.published() if not n.endswith(".lock")], [])

    def test_archive_replaced_between_hash_and_import_is_not_published(self):
        _write_pack(self.archive)
        original = packs._import_staged

        def swap_then_import(path, stage, digest):
            _write_pack(path, {"other.glb": _sample()})
            original(path, stage, digest)

        with patch.object(packs, "_import_staged", side_effect=swap_then_import):
            with self.assertRaisesRegex(ValueError, "changed during import"):
                packs._load(self.archive, self.root)
        self.assertEqual([n for n in self.published() if not n.endswith(".lock")], [])

    def test_worker_that_dies_is_a_failed_import(self):
        _write_pack(self.archive)
        with patch.object(packs, "_import_worker", _die):
            with self.assertRaisesRegex(ValueError, "stopped early"):
                packs._load(self.archive, self.root)
        self.assertEqual([n for n in self.published() if not n.endswith(".lock")], [])

    def test_published_folder_is_reused_without_a_worker(self):
        _write_pack(self.archive)
        first = packs._load(self.archive, self.root)
        with patch.object(packs, "_import_staged", side_effect=AssertionError("imported again")), \
                patch.object(packs.zipfile, "ZipFile", side_effect=AssertionError("parsed in the server")):
            second = packs._load(self.archive, self.root)
        self.assertEqual((first.digest, first.folder), (second.digest, second.folder))
        self.assertEqual(first.folder.name, "pack_v3_" + first.digest)

    def test_archive_replaced_after_the_workers_hash_cannot_reach_the_parser(self):
        _write_pack(self.archive)
        digest = packs._sha256_of(self.archive)
        with patch.object(packs, "_import_worker", _swap_after_hash):
            pack = packs._load(self.archive, self.root)
        self.assertEqual(pack.digest, digest)
        self.assertEqual(sorted(p.name for p in pack.folder.iterdir()), ["pack.json", "sample.glb"])
        self.assertEqual((pack.folder/"sample.glb").read_bytes(), _sample())
        # the replacement is on disk, and a later load of it is its own pack
        self.assertNotEqual(packs._sha256_of(self.archive), digest)

    def test_import_that_outruns_the_deadline_is_killed(self):
        _write_pack(self.archive)
        pidfile = self.root/"worker.pid"
        with patch.dict(os.environ, STOREFRONT_TEST_PIDFILE=str(pidfile)), \
                patch.object(packs, "_import_worker", _stall), patch.object(packs, "_PACK_IMPORT_SECONDS", 2):
            started = time.monotonic()
            with self.assertRaisesRegex(ValueError, "timed out"):
                packs._load(self.archive, self.root)
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual([n for n in self.published() if not n.endswith(".lock")], [])
        pid = int(pidfile.read_text())
        if sys.platform != "win32":
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)

    def test_directory_check_runs_before_zipfile_builds_its_entry_list(self):
        stage = self.root/"stage"
        stage.mkdir()
        digest = None
        for name, build in (("count", lambda: _write_pack(self.archive, {f"{i}.png": b"" for i in range(6001)})),
                            ("declared count too small", self.archive_with_lied_count)):
            with self.subTest(case=name):
                build()
                digest = packs._sha256_of(self.archive)
                with patch.object(packs.zipfile, "ZipFile", side_effect=AssertionError("entry list built")):
                    with self.assertRaisesRegex(ValueError, "Invalid storefront pack contents"):
                        packs._extract_and_validate(self.archive, stage, digest)

    def archive_with_lied_count(self):
        """40,000 entries, but the end record says there is one: zipfile reads what the directory's size covers."""
        _write_pack(self.archive, {f"{i}.png": b"" for i in range(40000)})
        blob = bytearray(self.archive.read_bytes())
        at = blob.rfind(b"PK\x05\x06")
        struct.pack_into("<HH", blob, at + 8, 1, 1)
        self.archive.write_bytes(blob)

    def zip64_archive(self, entries):
        """A small valid archive whose end record defers to a ZIP64 record that claims `entries` entries."""
        _write_pack(self.archive)
        blob = bytearray(self.archive.read_bytes())
        at = blob.rfind(b"PK\x05\x06")
        total, size, offset = struct.unpack_from("<HLL", blob, at + 10)
        record = struct.pack("<4sQ2H2L4Q", b"PK\x06\x06", 44, 45, 45, 0, 0, entries, entries, size, offset)
        locator = struct.pack("<4sLQL", b"PK\x06\x07", 0, at, 1)
        struct.pack_into("<HHLL", blob, at + 8, 0xFFFF, 0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF)
        blob[at:at] = record + locator
        return blob, total

    def test_zip64_end_record_is_read_for_the_entry_count(self):
        for entries, accepted in ((2, True), (6001, False)):
            with self.subTest(entries=entries):
                blob, _ = self.zip64_archive(entries)
                with io.BytesIO(blob) as stream:
                    if accepted:
                        packs._check_directory(stream)
                    else:
                        with self.assertRaisesRegex(ValueError, "Invalid storefront pack contents"):
                            packs._check_directory(stream)

    def test_directory_check_accepts_an_archive_with_a_comment_and_rejects_a_non_zip(self):
        with zipfile.ZipFile(self.archive, "w") as z:
            z.writestr("pack.json", _manifest())
            z.comment = b"c" * 4000
        with self.archive.open("rb") as stream:
            packs._check_directory(stream)
        with io.BytesIO(b"definitely not a zip file" * 40) as stream:
            with self.assertRaisesRegex(ValueError, "BadZipFile"):
                packs._check_directory(stream)

    def test_resource_limit_failures_are_logged(self):
        with self.assertLogs("earthd.storefronts", "WARNING") as logged:
            with patch("resource.setrlimit", side_effect=OSError("denied")) if sys.platform != "win32" else patch.dict(
                    sys.modules, {"resource": types.SimpleNamespace(RLIMIT_CPU=0, RLIMIT_AS=1, RLIMIT_FSIZE=2,
                                                                    setrlimit=Mock(side_effect=OSError("denied")))}):
                packs._limit_resources()
        self.assertEqual(len(logged.records), 3)
        self.assertIn("RLIMIT_CPU", logged.output[0])
        self.assertIn("denied", logged.output[0])

    def test_missing_resource_module_is_logged(self):
        with self.assertLogs("earthd.storefronts", "INFO") as logged, patch.dict(sys.modules, {"resource": None}):
            packs._limit_resources()
        self.assertIn("no resource limits", logged.output[0])

    @unittest.skipIf(sys.platform == "win32", "setrlimit is POSIX only")
    def test_import_worker_limits_cpu_memory_and_file_size(self):
        _write_pack(self.archive)
        stage = self.root/"stage"
        stage.mkdir()
        ctx = get_context("spawn")
        queue = ctx.Queue()
        worker = ctx.Process(target=_report_limits, args=(queue, self.archive, stage, packs._sha256_of(self.archive)))
        worker.start()
        try:
            status, limits = queue.get(timeout=30)
        finally:
            worker.join(10)
        self.assertEqual(status, (True, ""))
        self.assertEqual(limits["RLIMIT_CPU"], (packs._PACK_IMPORT_SECONDS,) * 2)
        self.assertEqual(limits["RLIMIT_FSIZE"], (packs._MAX_SIZE,) * 2)
        self.assertEqual(limits["RLIMIT_AS"], (packs._WORKER_MEMORY,) * 2)
