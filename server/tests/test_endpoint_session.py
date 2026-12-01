"""tq187: an endpoint session (revisit.ENDPOINT_ENV). A start whose Mapterhorn archive binding is definitively absent
(archives.json 404) reads the live tile endpoint as complete tiles instead of faulting every build for good. What it
builds is keyed apart as a build switch, and it never writes the release-keyed mirror or lidar answers' root."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dem as demmod  # noqa: E402
import mtarchive  # noqa: E402
import netfetch  # noqa: E402
import revisit  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_dem import FakeFetcher  # noqa: E402


def _session(on):
    """revisit's frozen endpoint session set to on (and the key caches made again)."""
    return mock.patch.multiple(revisit, _endpoint=[on], _switches=[], _code=[])


class StandinTest(unittest.TestCase):
    def test_endpoint_session_standin_is_complete_and_kept_nowhere(self):
        src = demmod.MAPTERHORN
        with tempfile.TemporaryDirectory() as root, _session(True):
            reader = demmod.Dem(root, fetcher=FakeFetcher())
            for _ in range(2):
                with revisit.scope() as build:
                    self.assertEqual(reader._download(src, 11, 1, 3), b"png")
                self.assertTrue(build.complete, build.why_not())
            self.assertTrue(reader._local.partial)          # (never mirrored)
            self.assertFalse(Path(reader._path(src, 11, 1, 3)).exists())
            for kind in ("predownload", "background", "prefetch"):  # (a guess still never reads the endpoint)
                with self.assertRaises(demmod.Unpinned):
                    reader._download(src, 11, 1, 3, kind=kind)

    def test_pinned_session_standin_still_faults(self):
        with tempfile.TemporaryDirectory() as root, _session(False):
            reader = demmod.Dem(root, fetcher=FakeFetcher())
            with revisit.scope() as build:
                reader._download(demmod.MAPTERHORN, 11, 1, 3)
            self.assertFalse(build.complete)

    def test_endpoint_session_writes_no_mirror(self):
        key = (12, 920, 1822)
        with tempfile.TemporaryDirectory() as root:
            reader = demmod.Dem(root, fetcher=FakeFetcher())
            tile = np.zeros((demmod.TILE, demmod.TILE), np.float32)

            def make(k):
                reader.served[k] = demmod.MAPTERHORN["name"]
                return tile
            with mock.patch.object(reader, "_make_tile", side_effect=make), \
                    mock.patch.object(reader, "_mirror_put", side_effect=AssertionError("mirrored")) as put:
                with _session(True):
                    self.assertIs(reader._load_tile(key), tile)
                self.assertFalse(put.called)
                self.assertFalse(Path(reader._mirror_path(key) + ".claim").exists())
                with _session(False), mock.patch.object(reader, "_mirror_claim", return_value=True):
                    with self.assertRaises(AssertionError):     # (a pinned session's complete tile is mirrored)
                        reader._load_tile(key)


class KeysTest(unittest.TestCase):
    def test_switch_moves_every_key_and_is_frozen(self):
        env = {k: v for k, v in os.environ.items() if k != revisit.ENDPOINT_ENV}
        with mock.patch.dict(os.environ, env, clear=True):
            with _session(False):
                off = (revisit.code_key(), revisit.switches_key(), revisit.plans_switches_key())
            os.environ[revisit.ENDPOINT_ENV] = "on"
            with mock.patch.multiple(revisit, _endpoint=[], _switches=[], _code=[]):
                self.assertTrue(revisit.endpoint_session())
                on = (revisit.code_key(), revisit.switches_key(), revisit.plans_switches_key())
                os.environ[revisit.ENDPOINT_ENV] = "off"    # (later changes: the process keeps its first answer)
                self.assertTrue(revisit.endpoint_session())
                self.assertTrue(revisit.keyed_env(revisit.ENDPOINT_ENV))
        for a, b in zip(off, on):
            self.assertNotEqual(a, b)

    def test_lidar_answers_root_kept_apart(self):
        import roadz
        rz = roadz.RoadZ.__new__(roadz.RoadZ)
        rz.dir = "/x"
        with _session(False):
            pinned = rz.lidar_root()
        with _session(True):
            self.assertEqual(rz.lidar_root(), pinned + "-ep")


class _Fetcher:
    def __init__(self, result):
        self.result, self.calls = result, []

    def get(self, url, *, kind="demand", headers=None):
        self.calls.append(url)
        if isinstance(self.result, Exception):
            raise self.result

        class R:
            body = self.result
        return R()


BINDING = json.dumps({"format": 1, "archives": {"6-34-22.pmtiles": {
    "md5": "0" * 32, "size": 10, "mirrors": {mtarchive.HOSTS[0]: '"etag"'}}}}).encode()


class DecideTest(unittest.TestCase):
    def decide(self, result, offline=False, disk=None):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root, "mtarchive", mtarchive.NAMESPACE, "bindings.json")
            if disk is not None:
                path.parent.mkdir(parents=True)
                path.write_bytes(disk)
            f = _Fetcher(result)
            with mock.patch.object(mtarchive, "BINDINGS_URL", "https://cdn.example/archives.json"):
                got = mtarchive.endpoint_session(root, f, offline)
            return got, f.calls, path.read_bytes() if path.exists() else None

    def test_404_or_invalid_binding_is_an_endpoint_session(self):
        self.assertTrue(self.decide(netfetch.NotFound("404", status=404))[0])
        self.assertTrue(self.decide(b"<html>")[0])
        self.assertTrue(self.decide(json.dumps({"format": 1, "archives": {}}).encode())[0])

    def test_binding_read_or_on_disk_is_pinned(self):
        got, calls, disk = self.decide(BINDING)
        self.assertFalse(got)
        self.assertEqual(disk, BINDING)             # (written for Archives.bindings)
        got, calls, _ = self.decide(AssertionError("asked"), disk=BINDING)
        self.assertFalse(got)
        self.assertEqual(calls, [])

    def test_passing_failure_or_offline_keeps_the_pinned_keys(self):
        self.assertFalse(self.decide(netfetch.HostUnavailable("down"))[0])
        self.assertFalse(self.decide(netfetch.NotFound("404"), offline=True)[0])

    def test_archives_off_is_an_endpoint_session(self):
        with mock.patch.object(mtarchive, "ON", False):
            self.assertTrue(self.decide(BINDING)[0])


if __name__ == "__main__":
    unittest.main()
