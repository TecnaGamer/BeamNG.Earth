"""tq187: an endpoint session (revisit.ENDPOINT_ENV). A start whose Mapterhorn archive binding is definitively absent
(archives.json 404) reads the live tile endpoint as complete tiles instead of faulting every build for good. What it
builds is keyed apart as a build switch, and it never writes the release-keyed mirror or lidar answers' root."""
import json
import math
import os
import sys
import tempfile
import time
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
    return mock.patch.multiple(revisit, _endpoint=[(on, None)], _switches=[], _code=[])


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


class ArchivesOffTest(unittest.TestCase):
    def test_endpoint_session_asks_no_archive_or_mirror(self):
        # (tq187 review: a mirror's 412 faulted builds the endpoint answered, and a binding published mid-session would
        # have changed the source halfway: no Archives at all in an endpoint session)
        import types
        made = []
        ef = types.SimpleNamespace(VERSION=10 ** 6)
        with tempfile.TemporaryDirectory() as root, mock.patch.object(demmod, "ARCHIVES", True), \
                mock.patch.object(demmod.fast, "AVAILABLE", True), mock.patch.object(demmod.fast, "_ef", ef), \
                mock.patch.object(demmod.mtarchive, "Archives", side_effect=lambda *a: made.append(a) or object()):
            with _session(False):
                self.assertIsNotNone(demmod.Dem(root, fetcher=FakeFetcher()).archives)
            n = len(made)
            with _session(True):
                self.assertIsNone(demmod.Dem(root, fetcher=FakeFetcher()).archives)
            self.assertEqual(len(made), n)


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


class SessionLocalTest(unittest.TestCase):
    """tq187 review #4: the endpoint has no verifiable release, so each start's items are keyed by its own token."""

    def keys(self, value):
        env = {k: v for k, v in os.environ.items() if k != revisit.ENDPOINT_ENV}
        env[revisit.ENDPOINT_ENV] = value
        import roadz
        rz = roadz.RoadZ.__new__(roadz.RoadZ)
        rz.dir = "/x"
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.multiple(revisit, _endpoint=[], _switches=[], _code=[]):
            self.assertTrue(revisit.endpoint_session())
            return (revisit.code_key(), revisit.switches_key(), revisit.plans_switches_key(), rz.lidar_root(),
                    demmod.provenance_id())

    def test_each_start_keys_apart(self):
        a, b = revisit.new_endpoint_session_value(), revisit.new_endpoint_session_value()
        self.assertNotEqual(a, b)
        ka, kb, kon = self.keys(a), self.keys(b), self.keys("on")
        for x, y, z in zip(ka, kb, kon):
            self.assertNotEqual(x, y)
            self.assertNotEqual(x, z)
        self.assertEqual(ka, self.keys(a))          # (one start's processes agree)

    def test_explicit_on_mints_this_starts_token(self):
        """Round 2 #4: BNE_MT_ENDPOINT=on given by hand is per start too; a token the start finds is replaced too
        (tq334 D2, W11: an item kept under an old token never meets this start's ledger)."""
        firsts = []
        for _ in range(2):
            with mock.patch.dict(os.environ, {revisit.ENDPOINT_ENV: "on"}):
                self.assertTrue(revisit.mint_endpoint_token())
                v = os.environ[revisit.ENDPOINT_ENV]
                self.assertRegex(v, revisit._ENDPOINT_TOKEN)
                self.assertTrue(revisit.mint_endpoint_token())      # (a found token replaced: D2)
                self.assertRegex(os.environ[revisit.ENDPOINT_ENV], revisit._ENDPOINT_TOKEN)
                self.assertNotEqual(os.environ[revisit.ENDPOINT_ENV], v)
                firsts.append(v)
        self.assertNotEqual(*firsts)
        with mock.patch.dict(os.environ, {revisit.ENDPOINT_ENV: "off"}):
            self.assertFalse(revisit.mint_endpoint_token())
        import inspect
        import earthd
        self.assertIn("revisitmod.mint_endpoint_token()", inspect.getsource(earthd))


class ShortHeightsTest(unittest.TestCase):
    """tq187 review #2 / #3: what is derived from short heights (a stand-in's faults) is never kept."""

    def test_lake_cells_keyed_by_provenance_and_short_not_kept(self):
        import seacarve
        from test_seacarve import LakeMapData, LakeDem, LAKE_LAT, LAKE_LON

        class ShortDem(LakeDem):
            def sample(self, *a, **k):
                revisit.fault(here=True)
                return super().sample(*a, **k)
        with tempfile.TemporaryDirectory() as d:
            with _session(False):
                pinned = seacarve.SeaCarver(LakeMapData(), d, dem=LakeDem())._path(1, 2)
            with _session(True):
                self.assertNotEqual(seacarve.SeaCarver(LakeMapData(), d, dem=LakeDem())._path(1, 2), pinned)
                sc = seacarve.SeaCarver(LakeMapData(), d, dem=ShortDem())
                sc.depth(np.array([LAKE_LAT + 0.0002]), np.array([LAKE_LON + 0.0002]))
                self.assertEqual([p for p in Path(d).rglob("*.npz")], [])
                sc = seacarve.SeaCarver(LakeMapData(), d, dem=LakeDem())
                sc.depth(np.array([LAKE_LAT + 0.0002]), np.array([LAKE_LON + 0.0002]))
                self.assertNotEqual([p for p in Path(d).rglob("*.npz")], [])

    def test_background_short_heights_fault_every_reader(self):
        """Round 2 #2: a cell built short in another thread (land_raster's background build, a prefetch) makes each
        later reader short too, not only its builder."""
        import seacarve
        import threading
        from test_seacarve import LakeMapData, LakeDem, LAKE_LAT, LAKE_LON

        class ShortDem(LakeDem):
            def sample(self, *a, **k):
                revisit.fault(here=True)
                return super().sample(*a, **k)
        lat, lon = np.array([LAKE_LAT + 0.0002]), np.array([LAKE_LON + 0.0002])
        with tempfile.TemporaryDirectory() as d, _session(True), \
                mock.patch.object(seacarve.SeaCarver, "_full_bg", lambda self, x, y: None):
            sc = seacarve.SeaCarver(LakeMapData(), d, dem=ShortDem())
            t = threading.Thread(target=sc.depth, args=(lat, lon))
            t.start()
            t.join()
            for read in (lambda: sc.water(lat, lon), lambda: sc.water(lat, lon, wait=False),
                         lambda: sc.outline_at(lat, lon)):
                f0 = revisit.thread_faults()
                read()
                self.assertGreater(revisit.thread_faults(), f0)

    def test_short_lidar_fit_not_kept(self):
        import mapcells
        import roadz
        rz = roadz.RoadZ.__new__(roadz.RoadZ)
        import threading
        from collections import OrderedDict
        rz._lock, rz._mem, rz._cell_locks, rz.stats = threading.Lock(), OrderedDict(), {}, {"cells": 0, "seconds": 0.0}
        lines = roadz.Lines.build([], corrected=True)
        saved = []
        key = mapcells.CellKey(14, 1, 2)
        with tempfile.TemporaryDirectory() as d:
            rz.dir = d
            with _session(False), mock.patch.object(rz, "_path", return_value=os.path.join(d, "c.npz")), \
                    mock.patch.object(roadz.Lines, "save", lambda self, p: saved.append(p)), \
                    mock.patch.object(rz, "_cip_fill", return_value=False, create=True):
                with mock.patch.object(rz, "_lidar", side_effect=lambda k: (revisit.fault(here=True), lines)[1]):
                    self.assertIs(rz.lines("lidar", key), lines)
                self.assertEqual(saved, [])
                self.assertEqual(len(rz._mem), 0)
                with mock.patch.object(rz, "_lidar", return_value=lines), \
                        mock.patch.object(roadz, "SHORT_FIT_TTL_S", 0.0):   # (past the short fit's memo, final #2)
                    self.assertIs(rz.lines("lidar", key), lines)
                self.assertEqual(len(saved), 1)
                self.assertEqual(len(rz._mem), 1)


    def _short_rz(self, d):
        import roadz
        import threading
        from collections import OrderedDict
        rz = roadz.RoadZ.__new__(roadz.RoadZ)
        rz._lock, rz._mem, rz._cell_locks, rz.stats = threading.Lock(), OrderedDict(), {}, {"cells": 0, "seconds": 0.0}
        rz._enu, rz._off, rz._dropped, rz.dir = OrderedDict(), {}, set(), d
        return rz

    def test_short_fit_gaps_not_an_answer(self):
        """Round 2 #3: gap_answers' build thread takes a short fit for no answer (the rule, a lidar fault in the
        planner's thread), never its gaps."""
        import mapcells
        import roadz
        key = mapcells.CellKey(14, 1, 2)
        with tempfile.TemporaryDirectory() as d:
            rz = self._short_rz(d)
            lines = roadz.Lines.build([], corrected=True)
            lines.gaps = [("w1", (0.0, 0.0), (0.001, 0.001))]
            with _session(True), mock.patch.object(rz, "_path", return_value=None), \
                    mock.patch.object(rz, "lidar_sources", return_value=["lidar"], create=True), \
                    mock.patch.object(rz, "_decision", return_value=None, create=True), \
                    mock.patch.object(roadz, "prefetched", return_value=False), \
                    mock.patch.object(rz, "_lidar", side_effect=lambda k: (revisit.fault(here=True), lines)[1]):
                f0 = revisit.thread_lidar_faults()
                got = rz.gap_answers([key])
                self.assertIsNone(got[key])
                self.assertGreater(revisit.thread_lidar_faults(), f0)

    def test_short_fit_records_no_decision_and_is_measured_again(self):
        """tq187 final review #1: a short fit faults this call to the rule but records no session decision (nor _off),
        so the cell is measured again and takes its gaps once its heights are whole."""
        import mapcells
        import roadz
        key = mapcells.CellKey(14, 1, 2)
        with tempfile.TemporaryDirectory() as d:
            rz = self._short_rz(d)
            lines = roadz.Lines.build([], corrected=True)
            lines.gaps = [("w1", (0.0, 0.0), (0.001, 0.001))]
            dec = os.path.join(d, "lidar_14_1_2.json")
            calls = []

            def lidar(k):
                calls.append(k)
                if len(calls) == 1:
                    revisit.fault(here=True)
                got = roadz.Lines.build([], corrected=True)     # (each measurement its own, as _lidar's)
                got.gaps = list(lines.gaps)
                return got
            with _session(True), mock.patch.object(rz, "_path", return_value=None), \
                    mock.patch.object(rz, "lidar_sources", return_value=["lidar"], create=True), \
                    mock.patch.object(rz, "_decision", return_value=dec, create=True), \
                    mock.patch.object(roadz, "prefetched", return_value=False), \
                    mock.patch.object(roadz, "SHORT_FIT_TTL_S", 0.0, create=True), \
                    mock.patch.object(rz, "_lidar", side_effect=lidar):
                self.assertIsNone(rz.gap_answers([key])[key])
                self.assertFalse(os.path.exists(dec))
                self.assertNotIn(("gapans", "lidar", str(key)), rz._off)
                self.assertEqual(rz.gap_answers([key])[key], lines.gaps)
                self.assertTrue(os.path.exists(dec))
                self.assertEqual(len(calls), 2)

    def test_short_fit_taken_again_briefly_with_its_faults(self):
        """tq187 final review #2: a short fit is taken again for SHORT_FIT_TTL_S (its faults replayed in the reader's
        thread), not measured on every call; measured anew after it."""
        import mapcells
        import roadz
        import threading
        key = mapcells.CellKey(14, 1, 2)
        calls = []

        def lidar(k):
            calls.append(k)
            revisit.fault(here=True)
            return roadz.Lines.build([], corrected=True)
        with tempfile.TemporaryDirectory() as d:
            rz = self._short_rz(d)
            with _session(True), mock.patch.object(rz, "_path", return_value=None), \
                    mock.patch.object(rz, "_lidar", side_effect=lidar):
                first = rz.lines("lidar", key)
                self.assertTrue(first.short)
                got = []

                def read():         # (another thread: the replayed fault is the reader's)
                    f0 = revisit.thread_faults()
                    got.append((rz.lines("lidar", key), revisit.thread_faults() - f0))
                t = threading.Thread(target=read)
                t.start()
                t.join()
                self.assertIs(got[0][0], first)
                self.assertGreater(got[0][1], 0)
                self.assertEqual(len(calls), 1)
                with mock.patch.object(roadz, "SHORT_FIT_TTL_S", 0.0):
                    self.assertIsNot(rz.lines("lidar", key), first)
                self.assertEqual(len(calls), 2)

    def test_short_datum_offset_not_kept(self):
        """tq187 final review #3: a cell's datum offset read on short DEM heights is this call's alone (not in _off)."""
        import roadz
        lonlat = np.stack([np.linspace(8.0, 8.001, 20), np.full(20, 47.0)], 1)
        ln = roadz.Lines.build([(lonlat, np.full(20, 102.0), 0, "", "")], corrected=True)
        with tempfile.TemporaryDirectory() as d:
            rz = self._short_rz(d)
            with mock.patch.object(rz, "_dem_raw",
                                   side_effect=lambda la, lo: (revisit.fault(here=True), np.full(len(la), 100.0))[1]):
                self.assertAlmostEqual(rz._cell_offset("lidar", "14/1/2", ln), 2.0)
            self.assertNotIn(("lidar", "14/1/2"), rz._off)
            with mock.patch.object(rz, "_dem_raw", side_effect=lambda la, lo: np.full(len(la), 99.0)):
                self.assertAlmostEqual(rz._cell_offset("lidar", "14/1/2", ln), 3.0)
            self.assertEqual(rz._off[("lidar", "14/1/2")], 3.0)

    def test_prefetch_counts_a_short_fit_as_failed(self):
        """tq187 final review #1: the server's prefetch never marks a cell done on a short fit (retried later)."""
        import mapcells
        import roadz
        key = mapcells.CellKey(14, 1, 2)
        with tempfile.TemporaryDirectory() as d:
            rz = self._short_rz(d)
            rz.lidar = True
            ln = roadz.Lines.build([], corrected=True)
            with mock.patch.object(roadz, "sources_at", return_value=["lidar"]), \
                    mock.patch.object(rz, "lines", return_value=ln):
                self.assertEqual(rz._pf_read(key), (True, False))
                ln.short = True
                self.assertEqual(rz._pf_read(key), (False, False))

    def test_endpoint_reads_no_pinned_fit(self):
        """Round 2 #3 / #15: an endpoint session reads no pinned (or legacy, unverified) lidar fit: not the pinned root's
        files, not a CIP build's (made on the pinned heights)."""
        import cip
        import roadz

        class R:
            def one(self, key, name):
                return {"z": np.zeros(1)} if name.startswith("z:") and not name.endswith(".gaps") else None
        with _session(False):
            self.assertIsNotNone(cip.roadz_files(R(), "lidar", "14/1/2"))
            with tempfile.TemporaryDirectory() as d:
                rz = roadz.RoadZ.__new__(roadz.RoadZ)
                rz.dir = d
                pinned = rz.lidar_root()
                with _session(True):
                    self.assertIsNone(cip.roadz_files(R(), "lidar", "14/1/2"))
                    self.assertNotEqual(rz.lidar_root(), pinned)

    def test_short_fit_segments_not_memoised(self):
        import roadz
        import geodesy
        with tempfile.TemporaryDirectory() as d:
            rz = self._short_rz(d)
            ln = roadz.Lines.build([], corrected=True)
            ln.short = True
            frame = geodesy.EnuFrame(47.0, 8.0, 0.0)
            rz._segments(frame, "lidar", "14/1/2", ln)
            self.assertEqual(len(rz._enu), 0)


class _Fetcher:
    def __init__(self, result):
        self.result, self.calls = result, []

    def get(self, url, *, kind="demand", headers=None, max_bytes=None):
        self.calls.append(url)
        if isinstance(self.result, Exception):
            raise self.result
        if max_bytes is not None and len(self.result) > max_bytes:     # (as netfetch.Fetcher.get)
            raise netfetch.TooLarge(f"{url}: body past {max_bytes} bytes", url, netfetch.host_of(url))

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

    def test_production_cdn_html_page_is_an_endpoint_session(self):
        # (tq187 review: the production CDN answers a missing file with HTTP 200 and an HTML page; the CDN host's
        # binary policy makes that an error before any parse, which the start took for a passing failure. Through the
        # production fetcher and policies, BINDINGS_URL unset: the CDN's own address)
        from test_netfetch import FakeTransport
        tr = FakeTransport(script={r"archives\.json": [(200, {"content-type": "text/html"},
                                                         b"<!DOCTYPE html><html><body>app</body></html>", 0.0)]})
        f = netfetch.Fetcher(transport=tr, sleep=lambda s: None)
        with tempfile.TemporaryDirectory() as root, mock.patch.object(mtarchive, "BINDINGS_URL", None), \
                mock.patch.object(netfetch.Fetcher, "_failed") as failed:
            self.assertTrue(mtarchive.endpoint_session(root, f))
        failed.assert_not_called()      # (no failure of the CDN host's breaker: a missing file; tq187 final review)
        self.assertEqual(len(tr.calls), 1)
        self.assertIn("/dem/mapterhorn/archives.json", tr.calls[0][1])
        tr = FakeTransport(script={r"archives\.json": [(503, {}, b"", 0.0)]})
        f = netfetch.Fetcher(transport=tr, sleep=lambda s: None)
        with tempfile.TemporaryDirectory() as root, mock.patch.object(mtarchive, "BINDINGS_URL", None):
            self.assertFalse(mtarchive.endpoint_session(root, f))       # (a host in trouble: pinned, as before)

    def test_archives_off_is_an_endpoint_session(self):
        with mock.patch.object(mtarchive, "ON", False):
            self.assertTrue(self.decide(BINDING)[0])


BREZICE = (45.89028, 15.56291)      # (tq204's start: Mapterhorn's archive 6-34-22)
LABRADOR = (54.2, -64.7)            # (inside archive 6-20-20 alone; Codex r205g: (40, -67) is zoom-6 tile 20/24, no archive)


def _list(names, release=None):
    return json.dumps({"version": release or demmod.pinned_release(), "items": [
        {"name": n, "md5sum": f"{i + 1:032x}", "size": 1000 + i, "min_zoom": 13, "max_zoom": 16}
        for i, n in enumerate(names)]}).encode()


def _binding(names, all_names):
    return json.dumps({"format": 1, "archives": {
        n: {"md5": f"{all_names.index(n) + 1:032x}", "size": 1000 + all_names.index(n),
            "mirrors": {mtarchive.HOSTS[0]: f'"tag-{n}"'}} for n in names}}).encode()


# Windows py3.12: time.time() ticks every 15.6 ms, so a copy read in the tick it was written can be -2.4e-07 s old,
# which the start's 0 <= age refuses (asked again): the fixtures' copies are back-dated
def _backdate(p, s):
    t = time.time() - s
    os.utime(p, (t, t))


class StartPlaceTest(unittest.TestCase):
    """tq205b: the start's place chooses the session's mode: an archive it needs with no readable copy makes the whole
    start an endpoint session (tq187's, unchanged); once per start, never again."""
    NAMES = ["6-34-22.pmtiles", "6-33-22.pmtiles", "6-34-21.pmtiles", "6-20-20.pmtiles"]

    def setUp(self):
        if not (demmod.fast.AVAILABLE and demmod.fast._ef is not None):
            self.skipTest("native earthfast")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "dem")     # (Dem's folder in a cache: cache.Cache(self.tmp.name))
        os.makedirs(self.root)
        self.addCleanup(mtarchive.stop_keeper)              # (a run's snapshots kept alive: none past the test)
        p = mock.patch.object(mtarchive, "BINDINGS_URL", "https://cdn.example/archives.json")
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.dict(demmod._list_too_large, clear=True)    # (its once-per-process warning: per test here)
        p.start()
        self.addCleanup(p.stop)

    def disk(self, bound, listed=None, age=0.0):
        listed = self.NAMES if listed is None else listed
        lp = Path(self.root, "mapterhorn", demmod.release_dir(demmod.pinned_release()), "download_urls.json")
        lp.parent.mkdir(parents=True, exist_ok=True)
        lp.write_bytes(_list(listed))
        _backdate(lp, 1.0)
        bp = Path(self.root, "mtarchive", mtarchive.NAMESPACE, "bindings.json")
        bp.parent.mkdir(parents=True, exist_ok=True)
        bp.write_bytes(_binding(bound, self.NAMES))
        _backdate(bp, max(age, 1.0))
        return bp

    def decide(self, start=BREZICE, result=AssertionError("asked the network"), offline=False):
        f = _Fetcher(result)
        got = demmod.start_endpoint_session(self.root, f, offline, start)
        return got, f.calls

    def test_start_tile_is_the_tq204_archive(self):
        self.assertIn((34, 22), demmod.start_tiles(*BREZICE))

    def test_unbound_start_archive_is_an_endpoint_session(self):
        self.disk(["6-20-20.pmtiles"])                  # (a binding exists, of another region: tq204's case)
        (ep, why), calls = self.decide()
        self.assertTrue(ep)
        self.assertIn("6-34-22.pmtiles", why)
        self.assertEqual(calls, [])                     # (both files on disk and fresh: no request at the start)

    def test_bound_start_archive_is_pinned(self):
        self.disk(["6-34-22.pmtiles", "6-33-22.pmtiles", "6-34-21.pmtiles"])
        self.assertEqual(self.decide(), ((False, None), []))

    def test_only_the_start_reach_counts_not_the_next_archives(self):
        # (Brezice sits well inside 6-34-22: its unbound neighbours, hundreds of km on, do not take its pinned cache)
        self.disk(["6-34-22.pmtiles"])
        tiles = demmod.start_tiles(*BREZICE)
        self.assertEqual(tiles, {(34, 22)})
        self.assertEqual(self.decide()[0], (False, None))
        # (a start within START_REACH_M of the archive's edge needs the neighbour too: 6-33-22 ends at 11.25 E)
        edge = (45.9, 11.25 + 0.1)
        self.assertEqual(demmod.start_tiles(*edge), {(34, 22), (33, 22)})
        (ep, why), _ = self.decide(edge)
        self.assertTrue(ep)
        self.assertIn("6-33-22.pmtiles", why)
        self.assertNotIn("6-34-22.pmtiles", why)

    def test_reach_is_a_distance_not_a_rounded_square(self):
        """Codex tq205b r1: the reach a true distance from the start point (the old rounded tile square reached ~27 km
        across 11.25 E at 45.9 N); just inside it and just past it either side of an edge, across the antimeridian."""
        import geodesy
        self.assertEqual(demmod.start_tiles(45.9, 11.60), {(34, 22)})     # (27 km from 6-33-22: beyond the reach)
        reach = mtarchive.START_REACH_M
        per_deg = geodesy.haversine_m(45.9, 11.25, 45.9, 12.25)
        inside, beyond = 11.25 + (reach - 200.0) / per_deg, 11.25 + (reach + 200.0) / per_deg
        self.assertEqual(demmod.start_tiles(45.9, inside), {(34, 22), (33, 22)})
        self.assertEqual(demmod.start_tiles(45.9, beyond), {(34, 22)})
        # (north-south: 6-34-22's top edge, and a corner neighbour only when its corner is within the reach)
        top = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * 22 / 64))))
        per_lat = geodesy.haversine_m(top, 14.0, top + 1.0, 14.0)
        self.assertEqual(demmod.start_tiles(top - (reach - 200.0) / per_lat, 14.0), {(34, 22), (34, 21)})
        self.assertEqual(demmod.start_tiles(top - (reach + 200.0) / per_lat, 14.0), {(34, 22)})
        near_corner = demmod.start_tiles(top - 0.05, 11.25 + 0.05)
        self.assertEqual(near_corner, {(34, 22), (33, 22), (34, 21), (33, 21)})
        # (across the antimeridian: tile 0 is 0.1 degree east of a start at 179.9 E)
        self.assertEqual(demmod.start_tiles(10.0, 179.9), {(63, 30), (0, 30)})
        self.assertEqual(demmod.start_tiles(10.0, 175.0), {(63, 30)})

    def test_no_archive_under_the_start_is_pinned(self):
        # (no lidar there: the deeper zooms are nobody's; a binding of another region, one fixture: Codex r205h nit,
        # an empty binding written first and overwritten before the choice)
        bp = self.disk(["6-20-20.pmtiles"], listed=["6-20-20.pmtiles"])
        self.assertTrue(mtarchive.bindings_of(bp.read_bytes()))
        self.assertEqual(self.decide(), ((False, None), []))

    def test_bound_copies_all_marked_bad_are_unreadable(self):
        self.disk(["6-34-22.pmtiles"])
        d = Path(self.root, "mtarchive", mtarchive.NAMESPACE, f"{1:032x}")
        d.mkdir(parents=True)
        meta = {"name": "6-34-22.pmtiles", "size": 1000, "etag": {}, "bad": ['0:"tag-6-34-22.pmtiles"']}
        (d / "meta.json").write_text(json.dumps(meta))
        self.assertTrue(self.decide()[0][0])            # (a 412 an earlier run met: the pinned loop again otherwise)
        meta["bad"] = ['0:"an older tag"']
        (d / "meta.json").write_text(json.dumps(meta))
        self.assertFalse(self.decide()[0][0])

    def test_unbound_one_part_copy_proven_before_is_readable(self):
        self.disk(["6-20-20.pmtiles"])
        d = Path(self.root, "mtarchive", mtarchive.NAMESPACE, f"{1:032x}")
        d.mkdir(parents=True)
        tag = f'"{1:032x}"'
        (d / "meta.json").write_text(json.dumps({"name": "6-34-22.pmtiles", "size": 1000, "etag": {"1": tag},
                                                 "bad": [f"0:{tag}"]}))
        self.assertFalse(self.decide()[0][0])

    def test_readable_reads_one_snapshot_of_meta_json(self):
        """Codex tq205b r1: the "bad" marks and the "etag" proofs from one read of meta.json: a writer replacing it
        between two reads (no proof yet, then a proof and its copy marked bad) never makes an unproven copy readable."""
        import builtins
        import io
        self.disk(["6-20-20.pmtiles"])
        d = Path(self.root, "mtarchive", mtarchive.NAMESPACE, f"{1:032x}")
        d.mkdir(parents=True)
        tag = f'"{1:032x}"'
        (d / "meta.json").write_text("{}")
        snaps = [{"name": "6-34-22.pmtiles", "size": 1000, "etag": {}, "bad": []},
                 {"name": "6-34-22.pmtiles", "size": 1000, "etag": {"1": tag}, "bad": [f"1:{tag}"]}]
        reads, real = [], builtins.open

        def opener(path, *a, **kw):
            if str(path).endswith("meta.json"):
                reads.append(path)
                return io.StringIO(json.dumps(snaps[min(len(reads), len(snaps)) - 1]))
            return real(path, *a, **kw)
        items = mtarchive.archives_of(json.loads(_list(self.NAMES)))
        it = next(v for v in items.values() if v["name"] == "6-34-22.pmtiles")
        bindings = mtarchive.bindings_of(_binding(["6-20-20.pmtiles"], self.NAMES))
        with mock.patch.object(mtarchive, "open", opener, create=True):
            self.assertFalse(mtarchive.readable(self.root, it, bindings))
        self.assertEqual(len(reads), 1)

    def test_bound_fixture_place_is_in_its_archive(self):
        self.assertEqual(demmod.start_tiles(*LABRADOR), {(20, 20)})

    def test_empty_binding_is_one_mode_on_every_launch(self):
        """Codex r205h P1-2: an empty binding binds no archive anywhere: an endpoint session on every launch, whatever
        copy was on disk before. A stale binding on disk and a fresh {} had stayed pinned (no archive in the start's
        reach, or a one-part copy proven before), the next launch then chose endpoint by the absence check."""
        empty = json.dumps({"format": 1, "archives": {}}).encode()

        def one_part_proof():
            d = Path(self.root, "mtarchive", mtarchive.NAMESPACE, f"{1:032x}")
            d.mkdir(parents=True, exist_ok=True)
            (d / "meta.json").write_text(json.dumps({"name": "6-34-22.pmtiles", "size": 1000,
                                                     "etag": {"0": f'"{1:032x}"'}, "bad": []}))
        for case, listed, setup in (("no archive in reach", ["6-20-20.pmtiles"], lambda: None),
                                    ("one-part copy proven", self.NAMES, one_part_proof)):
            setup()
            bp = self.disk(["6-20-20.pmtiles"], listed=listed, age=mtarchive.BIND_MAX_AGE_S + 60.0)
            (ep, why), calls = self.decide(result=empty)
            self.assertEqual(len(calls), 1, case)
            self.assertEqual(bp.read_bytes(), empty, case)
            (ep2, why2), calls2 = self.decide()                 # (the next launch: the same server answer, on disk)
            self.assertEqual(calls2, [], case)
            self.assertTrue(ep, case)
            self.assertEqual((ep, why), (ep2, why2), case)
            self.assertIn("no binding", why, case)

    def test_old_file_list_is_read_again_at_the_start_as_a_worker_would(self):
        """The start keeps a copy only while a worker would (COVERAGE_MAX_AGE_S), else reads it again and writes it: a
        list lacking the start's archive, past its age, read again (the archive listed now)."""
        lp = Path(self.root, "mapterhorn", demmod.release_dir(demmod.pinned_release()), "download_urls.json")
        self.disk(["6-20-20.pmtiles"], listed=["6-20-20.pmtiles"])
        t = lp.stat().st_mtime - demmod.COVERAGE_MAX_AGE_S - 60.0
        os.utime(lp, (t, t))
        (ep, why), calls = self.decide(result=_list(self.NAMES))
        self.assertEqual(len(calls), 1)
        self.assertTrue(ep, "the start used the older list")
        self.assertIn("6-34-22.pmtiles", why)
        self.assertEqual(lp.read_bytes(), _list(self.NAMES))
        # (its refresh failing: the older list kept, as Dem._coverage keeps it)
        self.disk(["6-20-20.pmtiles"], listed=["6-20-20.pmtiles"])
        os.utime(lp, (t, t))
        self.assertEqual(self.decide(result=netfetch.HostUnavailable("down"))[0], (False, None))

    def test_start_age_reads_bytes_and_mtime_from_one_open_file(self):
        """Codex r205h P1-1: a stale copy's age from the file it read (fstat), never a later stat of the path, which a
        replacement meanwhile would make fresh (old bytes paired with a new mtime: no refresh)."""
        bp = self.disk(["6-20-20.pmtiles"], age=mtarchive.BIND_MAX_AGE_S + 60.0)
        new = _binding(["6-34-22.pmtiles", "6-20-20.pmtiles"], self.NAMES)
        with mock.patch.object(os.path, "getmtime", lambda p: time.time()):
            (ep, _why), calls = self.decide(result=new)
        self.assertEqual(len(calls), 1)
        self.assertFalse(ep)
        self.assertEqual(bp.read_bytes(), new)

    def snap_decide(self, result, start=BREZICE):
        env = {mtarchive.START_BINDINGS_ENV: "an older run's", mtarchive.START_LIST_ENV: "an older run's"}
        f = _Fetcher(result)
        got = demmod.start_endpoint_session(self.root, f, False, start, env=env)
        return got, f.calls, env

    def test_workers_read_the_starts_snapshot_for_the_whole_run(self):
        """Codex r205h P1-1: the binding and the file list the start's choice read (here older copies whose refresh
        failed at the start) are the run's snapshot: a worker reads those exact bytes, never refreshes them (not when
        they age, not when another process replaces the files on disk) and never asks the network, so it cannot find
        newer metadata than the choice used."""
        bp = self.disk(["6-34-22.pmtiles", "6-20-20.pmtiles"], age=mtarchive.BIND_MAX_AGE_S + 60.0)
        lp = Path(self.root, "mapterhorn", demmod.release_dir(demmod.pinned_release()), "download_urls.json")
        t = lp.stat().st_mtime - demmod.COVERAGE_MAX_AGE_S - 60.0
        os.utime(lp, (t, t))
        old_b, old_l = bp.read_bytes(), lp.read_bytes()
        with self.assertLogs(demmod.log, "INFO") as logs:
            (ep, _why), calls, env = self.snap_decide(netfetch.HostUnavailable("down"))
        self.assertFalse(ep)
        self.assertTrue(calls)
        self.assertTrue(any("binding and the file list on disk" in m and "next start" in m for m in logs.output))
        self.assertEqual(Path(env[mtarchive.START_BINDINGS_ENV]).read_bytes(), old_b)
        self.assertEqual(Path(env[mtarchive.START_LIST_ENV]).read_bytes(), old_l)
        # (meanwhile another process writes newer copies, the start archive unbound and the list grown)
        bp.write_bytes(json.dumps({"format": 1, "archives": {}}).encode())
        lp.write_bytes(_list(self.NAMES + ["6-1-1.pmtiles"]))

        class NoNetwork(FakeFetcher):
            def get(self, url, *a, **kw):
                raise AssertionError(f"a worker asked the network: {url}")
        later = time.monotonic() + 10 * mtarchive.BIND_MAX_AGE_S
        with mock.patch.dict(os.environ, env), \
                mock.patch.dict(demmod._coverage, release=None, index=None, archives=None, doc=None, at=-1e18,
                                failed=False):
            arcs = mtarchive.Archives(self.root, NoNetwork(), lambda: None)
            self.addCleanup(arcs.pool.shutdown)
            self.assertEqual(arcs.bindings(), mtarchive.bindings_of(old_b))
            with mock.patch.object(time, "monotonic", lambda: later):
                self.assertEqual(arcs.bindings(), mtarchive.bindings_of(old_b))
            reader = demmod.Dem(self.root, fetcher=NoNetwork())
            want = mtarchive.archives_of(json.loads(old_l))
            self.assertEqual(reader._coverage("archives"), want)
            demmod._coverage["at"] = -1e18          # (aged past COVERAGE_MAX_AGE_S: still the snapshot)
            self.assertEqual(reader._coverage("archives"), want)
            # (the unbound-place warning's offline reads: the same snapshot)
            self.assertEqual(mtarchive.start_bindings(self.root, None, offline=True), mtarchive.bindings_of(old_b))
            self.assertEqual(demmod.start_archive_items(self.root, None, offline=True), want)
        # (no start place: the list is not read, so it is not frozen; the binding is)
        self.disk(["6-34-22.pmtiles", "6-20-20.pmtiles"])
        (ep, _why), _calls, env = self.snap_decide(AssertionError("asked"), start=None)
        self.assertNotIn(mtarchive.START_LIST_ENV, env)
        self.assertIn(mtarchive.START_BINDINGS_ENV, env)

    def test_snapshot_not_written_leaves_the_choice_unknown(self):
        """Codex r205h P1-1: a snapshot the start cannot write is none (its workers read as before), and a place's
        choice that would rest on it is unknown, a pinned session: never one resting on data the workers cannot see."""
        self.disk(["6-20-20.pmtiles"])                  # (Brezice unbound: an endpoint session with its snapshot)
        (ep, _why), calls, env = self.snap_decide(AssertionError("asked"))
        self.assertTrue(ep)
        self.assertEqual(calls, [])
        self.assertEqual(set(env), {mtarchive.START_BINDINGS_ENV, mtarchive.START_LIST_ENV})
        for p in Path(self.root, "mtarchive", mtarchive.NAMESPACE, "start").iterdir():
            p.unlink()
        with mock.patch.object(mtarchive, "_write", lambda path, data: False):
            (ep, why), calls, env = self.snap_decide(AssertionError("asked"))
        self.assertEqual((ep, why), (False, None))
        self.assertEqual(env, {})                       # (an older run's paths gone too)

    def test_start_metadata_reads_share_one_deadline(self):
        """Codex r205g #3: the start's reads (here no file list on disk: the CDN's list, slow and failing, then
        Mapterhorn's, hanging) share START_DEADLINE_S: past it the start is a pinned session (unknown), logged. A
        controlled clock (Codex r205h nit): both reads see the same absolute deadline, the start's clock plus
        START_DEADLINE_S."""
        self.disk(["6-34-22.pmtiles"])
        Path(self.root, "mapterhorn", demmod.release_dir(demmod.pinned_release()), "download_urls.json").unlink()
        clock = [1000.0]
        deadlines = []

        class Slow:
            def get(self, url, *, kind="demand", headers=None, max_bytes=None):
                window = netfetch._window.get()
                if window is None:
                    raise AssertionError("a start read with no deadline")
                deadlines.append(window.deadline)
                if len(deadlines) == 1:         # (the CDN: slow, then down)
                    clock[0] += 0.3
                    window.remaining()
                    raise netfetch.HostUnavailable("down")
                clock[0] += 1.0                 # (Mapterhorn: never answers; the window ends it)
                window.remaining()
                raise AssertionError("past the deadline and not cancelled")
        bdata = Path(self.root, "mtarchive", mtarchive.NAMESPACE, "bindings.json").read_bytes()
        env = {mtarchive.START_BINDINGS_ENV: "an older run's", mtarchive.START_LIST_ENV: "an older run's"}
        with mock.patch.object(demmod, "START_DEADLINE_S", 0.5), mock.patch.object(time, "monotonic", lambda: clock[0]), \
                self.assertLogs(demmod.log, "WARNING") as logs:
            got = demmod.start_endpoint_session(self.root, Slow(), False, BREZICE, env=env)
        self.assertEqual(got, (False, None))
        self.assertEqual(deadlines, [1000.5, 1000.5])   # (one budget: Mapterhorn had what the CDN left)
        self.assertTrue(any("not read within" in m for m in logs.output))
        self.assertIsNone(netfetch._window.get())       # (the window ends with the start's choice)
        # (Codex r205i P1-2: the binding's snapshot, saved before the list's read ran out of time, is published: the
        # workers read the binding the start read; no list was had, so none is named, an older run's neither)
        self.assertEqual(set(env), {mtarchive.START_BINDINGS_ENV})
        self.assertEqual(Path(env[mtarchive.START_BINDINGS_ENV]).read_bytes(), bdata)

    def test_deadline_cutting_refreshes_short_keeps_the_older_copies(self):
        """Codex r205i P1-2: a refresh the start's deadline cuts short is one more failed refresh: the older binding
        and file list on disk are kept (stale-if-error), are this run's snapshots, published, and the choice rests
        on them as for any other failure (here the start archive unbound in the older binding: endpoint)."""
        bp = self.disk(["6-20-20.pmtiles"], age=mtarchive.BIND_MAX_AGE_S + 60.0)
        lp = Path(self.root, "mapterhorn", demmod.release_dir(demmod.pinned_release()), "download_urls.json")
        t = lp.stat().st_mtime - demmod.COVERAGE_MAX_AGE_S - 60.0
        os.utime(lp, (t, t))
        old_b, old_l = bp.read_bytes(), lp.read_bytes()
        clock = [1000.0]
        calls = []

        class Hang:
            def get(self, url, *, kind="demand", headers=None, max_bytes=None):
                calls.append(url)
                window = netfetch._window.get()
                clock[0] += 1.0                 # (never answers; the window ends it)
                window.remaining()
                raise AssertionError("past the deadline and not cancelled")
        env = {}
        with mock.patch.object(demmod, "START_DEADLINE_S", 0.5), mock.patch.object(time, "monotonic", lambda: clock[0]):
            (ep, why) = demmod.start_endpoint_session(self.root, Hang(), False, BREZICE, env=env)
        self.assertTrue(calls)
        self.assertTrue(ep, "the choice rests on the older copies")
        self.assertIn("6-34-22.pmtiles", why)
        self.assertEqual(Path(env[mtarchive.START_BINDINGS_ENV]).read_bytes(), old_b)
        self.assertEqual(Path(env[mtarchive.START_LIST_ENV]).read_bytes(), old_l)
        # (no older copy of the binding: unknown, a pinned session, nothing published)
        bp.unlink()
        env = {}
        clock[0] = 2000.0
        with mock.patch.object(demmod, "START_DEADLINE_S", 0.5), mock.patch.object(time, "monotonic", lambda: clock[0]):
            self.assertEqual(demmod.start_endpoint_session(self.root, Hang(), False, BREZICE, env=env), (False, None))
        self.assertEqual(env, {})

    def test_snapshots_outlive_cache_eviction_clear_and_another_launchs_prune(self):
        """Codex r205i P1-1: the run's snapshots live as long as the run: the cache never evicts nor clears them
        (cache.RUN_KEEP), and another launch's prune (SNAPSHOT_KEEP_S) never removes the files of a running server,
        whose main process touches them (keep_snapshots) and writes one again if it is gone."""
        import cache as cachemod
        self.disk(["6-20-20.pmtiles"])
        (ep, _why), _calls, env = self.snap_decide(AssertionError("asked"))
        self.assertTrue(ep)
        mtarchive.stop_keeper()                 # (no thread races the explicit passes below)
        paths = [env[mtarchive.START_BINDINGS_ENV], env[mtarchive.START_LIST_ENV]]
        data = [Path(p).read_bytes() for p in paths]
        mtarchive.keep_snapshots(dict(zip(paths, data)), thread=False)
        long_ago = time.time() - 40 * 86400.0
        for p in paths:
            os.utime(p, (long_ago, long_ago))
        # (the cache: an old, unused file under a tiny cap, then "Clear cache" with nothing used lately)
        now = [time.time() + 7200]
        c = cachemod.Cache(self.tmp.name, 0.000001, now=lambda: now[0], start=False)
        c.scan()
        keys = [os.path.relpath(p, self.tmp.name).replace(os.sep, "/") for p in paths]
        self.assertTrue(all(k in c._entries for k in keys), "tracked (counted) like any file")
        c.evict()
        now[0] += 2 * cachemod.CLEAR_KEEP_S
        c.clear()
        self.assertEqual([Path(p).read_bytes() for p in paths], data, "evicted or cleared")
        # (another launch sharing the cache prunes untouched snapshots: the running server's main process touched its
        # own meanwhile, so they stay)
        self.assertEqual(mtarchive.keep_snapshots_once(), [])
        self.assertLess(time.time() - os.path.getmtime(paths[0]), mtarchive.SNAPSHOT_KEEP_S)
        other = mtarchive.write_snapshot(self.root, "binding", b'{"format": 1, "archives": {}}',
                                         mtarchive.launch_token())
        self.assertNotIn(other, paths)
        self.assertEqual([Path(p).read_bytes() for p in paths], data, "pruned under a running server")
        # (a snapshot a run no longer keeps, untouched that long, goes; one of a live run removed by hand meanwhile is
        # written again by its keeper)
        mtarchive.keep_snapshots({}, thread=False)
        os.utime(paths[0], (long_ago, long_ago))
        mtarchive.write_snapshot(self.root, "binding", b'{"format": 1, "archives": {}}', mtarchive.launch_token())
        self.assertFalse(os.path.exists(paths[0]))
        mtarchive.keep_snapshots(dict(zip(paths, data)), thread=False)
        self.assertEqual(mtarchive.keep_snapshots_once(), [paths[0]])
        self.assertEqual(Path(paths[0]).read_bytes(), data[0])

    def test_launches_never_share_a_snapshot_file(self):
        """Codex r205j P1: two launches with the same bytes write files of their own, so one launch's prune of an old
        file can never take a file another launch has adopted (no byte-identical reuse), and a live launch's own,
        touched, is never old enough to be pruned."""
        data = b'{"format": 1, "archives": {}}'
        dead = mtarchive.write_snapshot(self.root, "binding", data, mtarchive.launch_token())
        long_ago = time.time() - 40 * 86400.0
        os.utime(dead, (long_ago, long_ago))        # (an ended launch's, untouched for 40 days)
        b = mtarchive.write_snapshot(self.root, "binding", data, mtarchive.launch_token())
        self.assertNotEqual(b, dead, "launch B adopted an old file of the same bytes")
        self.assertFalse(os.path.exists(dead), "B's prune took the ended launch's file")
        os.utime(b, (long_ago + 86400.0, long_ago + 86400.0))      # (B older still than the keep, but alive:)
        mtarchive.keep_snapshots({b: data}, thread=False)
        mtarchive.keep_snapshots_once()                             # (... its keeper touched it)
        a = mtarchive.write_snapshot(self.root, "binding", data, mtarchive.launch_token())
        self.assertNotEqual(a, b)
        self.assertEqual(Path(b).read_bytes(), data, "launch A's prune took live launch B's file")

    def test_keeper_writes_again_a_file_gone_between_read_and_touch(self):
        """Codex r205j P1: a snapshot that vanishes at the keeper's touch is written again in the same pass (its
        error not swallowed until the next one)."""
        data = b'{"format": 1, "archives": {}}'
        path = mtarchive.write_snapshot(self.root, "binding", data, mtarchive.launch_token())
        mtarchive.keep_snapshots({path: data}, thread=False)
        real = os.utime

        def vanish(p, *a, **kw):
            if p == path and os.path.exists(p):
                os.remove(p)
            return real(p, *a, **kw)
        with mock.patch.object(os, "utime", vanish), self.assertLogs(mtarchive.log, "WARNING"):
            self.assertEqual(mtarchive.keep_snapshots_once(), [path])
        self.assertEqual(Path(path).read_bytes(), data)

    def test_keeper_thread_start_failure_is_tried_again(self):
        """Codex r205j nit: a keeper thread that cannot start leaves nothing registered, so the next call starts one;
        stop_keeper stops it."""
        import threading
        with mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("can't start new thread")), \
                self.assertLogs(mtarchive.log, "WARNING"):
            mtarchive.keep_snapshots({"x": b"y"})
        self.assertEqual(mtarchive._keeper, [])
        mtarchive.keep_snapshots({"x": b"y"})
        self.assertEqual(len(mtarchive._keeper), 1)
        t = mtarchive._keeper[0][0]
        mtarchive.stop_keeper()
        self.assertFalse(t.is_alive())
        self.assertEqual((mtarchive._keeper, mtarchive._KEPT), ([], {}))

    def test_run_keep_names_the_snapshot_folder(self):
        import cache as cachemod
        folder = os.path.dirname(mtarchive.write_snapshot(self.root, "binding", b"{}", mtarchive.launch_token()))
        rel = os.path.relpath(folder, self.tmp.name).replace(os.sep, "/") + "/"
        self.assertIn(rel, cachemod.RUN_KEEP)

    def test_malformed_meta_json_one_rule_for_readable_and_region(self):
        """Codex r205g #4: a meta.json of the right size missing "bad" (or with "etag" of another shape) is no record,
        for readable() and Region alike: no KeyError in Region.__init__, and both agree."""
        items = mtarchive.archives_of(json.loads(_list(self.NAMES)))
        it = next(v for v in items.values() if v["name"] == "6-34-22.pmtiles")
        d = Path(self.root, "mtarchive", mtarchive.NAMESPACE, it["md5"])
        d.mkdir(parents=True)
        arcs = mock.Mock(root=str(Path(self.root, "mtarchive", mtarchive.NAMESPACE)))
        tag = f'"{it["md5"]}"'
        for meta in ({"name": it["name"], "size": it["size"], "etag": {}},
                     {"name": it["name"], "size": it["size"], "etag": {"1": tag}},
                     {"name": it["name"], "size": it["size"], "etag": [], "bad": []},
                     {"name": it["name"], "size": it["size"], "etag": {"1": tag}, "bad": [1]}):
            (d / "meta.json").write_text(json.dumps(meta))
            for names in (["6-34-22.pmtiles"], ["6-20-20.pmtiles"]):
                bindings = mtarchive.bindings_of(_binding(names, self.NAMES))
                bound, tied = mtarchive.bound_of(it, bindings)
                region = mtarchive.Region(arcs, it["name"], it["md5"], it["size"], bound)
                self.assertEqual(mtarchive.readable(self.root, it, bindings), tied and not region.dead(), meta)
                self.assertEqual(region._bad, set())

    def test_unknowns_keep_the_pinned_session(self):
        self.disk(["6-20-20.pmtiles"])
        self.assertEqual(self.decide(start=None), ((False, None), []))      # (a random start, a first run)
        self.assertEqual(self.decide(offline=True), ((False, None), []))
        # (no file list on disk and none to be read now)
        Path(self.root, "mapterhorn", demmod.release_dir(demmod.pinned_release()), "download_urls.json").unlink()
        (ep, _why), calls = self.decide(result=netfetch.HostUnavailable("down"))
        self.assertFalse(ep)
        self.assertTrue(calls)
        with mock.patch.object(demmod, "ARCHIVES", False):
            self.assertFalse(self.decide()[0][0])

    def test_file_list_read_at_the_start_is_written_for_dem(self):
        self.disk(["6-20-20.pmtiles"])
        lp = Path(self.root, "mapterhorn", demmod.release_dir(demmod.pinned_release()), "download_urls.json")
        lp.unlink()
        (ep, _why), calls = self.decide(result=_list(self.NAMES))
        self.assertTrue(ep)
        self.assertEqual(lp.read_bytes(), _list(self.NAMES))

    def test_old_binding_is_read_again_at_the_start(self):
        # (an endpoint session makes no Archives, so nothing else refreshes the binding: an archive bound since the
        # copy on disk was read must end the endpoint sessions at the next start)
        bp = self.disk(["6-20-20.pmtiles"], age=mtarchive.BIND_MAX_AGE_S + 60.0)
        new = _binding(["6-34-22.pmtiles", "6-20-20.pmtiles"], self.NAMES)
        (ep, _why), calls = self.decide(result=new)
        self.assertFalse(ep)
        self.assertEqual(len(calls), 1)
        self.assertEqual(bp.read_bytes(), new)
        self.assertEqual(self.decide(), ((False, None), []))                # (fresh now: no request)

    def test_old_binding_kept_when_its_refresh_fails(self):
        bp = self.disk(["6-34-22.pmtiles"], age=mtarchive.BIND_MAX_AGE_S + 60.0)
        old = bp.read_bytes()
        (ep, _why), calls = self.decide(result=netfetch.HostUnavailable("down"))
        self.assertFalse(ep)
        self.assertEqual(bp.read_bytes(), old)
        bp2 = self.disk(["6-20-20.pmtiles"], age=mtarchive.BIND_MAX_AGE_S + 60.0)
        self.assertTrue(self.decide(result=netfetch.NotFound("404", status=404))[0][0])
        self.assertTrue(bp2.exists())

    def test_oversized_binding_is_a_failed_refresh_never_saved(self):
        """Codex r205k P2-1: a binding past BINDINGS_MAX_BYTES, from the net or a local override file, is a failed
        read: an older copy kept and never replaced; without one, unknown (a pinned session). Never a withdrawal, even
        when the oversized document is a valid empty binding."""
        big_empty = json.dumps({"format": 1, "archives": {}}).encode() + b" " * mtarchive.BINDINGS_MAX_BYTES
        self.assertEqual(mtarchive.bindings_of(big_empty), {})             # (valid but for its size)
        bp = self.disk(["6-34-22.pmtiles"], age=mtarchive.BIND_MAX_AGE_S + 60.0)
        old = bp.read_bytes()
        (ep, _why), calls = self.decide(result=big_empty)
        self.assertEqual(len(calls), 1)
        self.assertFalse(ep)
        self.assertEqual(bp.read_bytes(), old)
        bp.unlink()
        self.assertEqual(self.decide(result=big_empty)[0], (False, None))
        self.assertFalse(bp.exists(), "never saved")
        local = Path(self.tmp.name, "archives.json")
        local.write_bytes(big_empty)
        bp = self.disk(["6-34-22.pmtiles"], age=mtarchive.BIND_MAX_AGE_S + 60.0)
        with mock.patch.object(mtarchive, "BINDINGS_URL", str(local)):
            self.assertEqual(self.decide(), ((False, None), []))
        self.assertEqual(bp.read_bytes(), old)

    def test_oversized_binding_through_the_production_fetcher(self):
        """The cap reaches netfetch.Fetcher (TooLarge): the CDN's oversized answer keeps the older copy."""
        from test_netfetch import FakeTransport
        big_empty = json.dumps({"format": 1, "archives": {}}).encode() + b" " * mtarchive.BINDINGS_MAX_BYTES
        tr = FakeTransport(script={r"archives\.json": [(200, {"content-type": "application/json"}, big_empty, 0.0)]})
        f = netfetch.Fetcher(transport=tr, sleep=lambda s: None)
        bp = self.disk(["6-34-22.pmtiles"], age=mtarchive.BIND_MAX_AGE_S + 60.0)
        old = bp.read_bytes()
        with self.assertRaises(netfetch.TooLarge), netfetch.stale_ok():
            mtarchive._bindings_body(f)
        self.assertEqual(demmod.start_endpoint_session(self.root, f, False, BREZICE), (False, None))
        self.assertEqual(bp.read_bytes(), old)

    def test_oversized_file_list_is_a_failed_refresh_never_saved(self):
        """Codex r205k P2-1: a file list past LIST_MAX_BYTES (the CDN's and Mapterhorn's) is a failed read: the older
        list kept and not replaced."""
        lp = Path(self.root, "mapterhorn", demmod.release_dir(demmod.pinned_release()), "download_urls.json")
        self.disk(["6-20-20.pmtiles"], listed=["6-20-20.pmtiles"])
        t = lp.stat().st_mtime - demmod.COVERAGE_MAX_AGE_S - 60.0
        os.utime(lp, (t, t))
        big = _list(self.NAMES) + b" " * mtarchive.LIST_MAX_BYTES
        self.assertTrue(demmod.read_file_list(big, demmod.pinned_release())[1])      # (valid but for its size)
        (ep, _why), calls = self.decide(result=big)
        self.assertEqual(len(calls), 2)                 # (the CDN's list, then Mapterhorn's: both refused)
        self.assertFalse(ep, "the older list: no archive listed under the start")
        self.assertEqual(lp.read_bytes(), _list(["6-20-20.pmtiles"]))

    def test_malformed_list_zoom_is_a_failed_refresh_and_the_snapshot_published(self):
        """Codex r205m P2-2: a refreshed file list whose zoom the native coverage parser cannot take (max_zoom 1e999:
        int(inf), OverflowError) is a failed read like any malformed one: the CDN -> live fallback, then the older
        list kept and not replaced, the start's choice made from it and its snapshot published to the workers (no
        exception out of the start: its outer handler had chosen pinned with the saved snapshot never published)."""
        lp = Path(self.root, "mapterhorn", demmod.release_dir(demmod.pinned_release()), "download_urls.json")
        good = json.loads(_list(self.NAMES))
        for raw in ("1e999", "-1e999", "16.0", "7.5", '"16"', "true", "null", "[]", "31", "-1", "1" + "0" * 30):
            body = json.dumps(dict(good, items=[dict(good["items"][0], max_zoom="Z")] + good["items"][1:]))
            body = body.replace('"Z"', raw).encode()
            with self.assertRaises(ValueError, msg=raw):
                demmod.read_file_list(body, demmod.pinned_release())
            self.disk(["6-20-20.pmtiles"], listed=["6-20-20.pmtiles"])
            old = lp.read_bytes()
            t = lp.stat().st_mtime - demmod.COVERAGE_MAX_AGE_S - 60.0
            os.utime(lp, (t, t))
            (ep, _why), calls, env = self.snap_decide(body)
            self.assertEqual(len(calls), 2, raw)        # (the CDN's list, then Mapterhorn's: both malformed)
            self.assertFalse(ep, "the older list: no archive listed under the start")
            self.assertEqual(lp.read_bytes(), old, "never saved")
            self.assertEqual(Path(env[mtarchive.START_LIST_ENV]).read_bytes(), old, "the older list published")
            mtarchive.stop_keeper()

    def test_file_list_refused_for_its_size_is_warned_once(self):
        """Codex r205l P2-1: a file list refused for its size, with no older copy, leaves the session without regional
        archives: the start says so in one warning naming the size (not again from the unbound-place question), and
        so does the unbound-place question for a copy on disk past the cap."""
        self.disk(["6-34-22.pmtiles"])
        lp = Path(self.root, "mapterhorn", demmod.release_dir(demmod.pinned_release()), "download_urls.json")
        lp.unlink()
        big = _list(self.NAMES) + b" " * mtarchive.LIST_MAX_BYTES
        with mock.patch.dict(demmod._list_too_large, clear=True), self.assertLogs("earthd.dem", "WARNING") as logs:
            (ep, why), calls = self.decide(result=big)
            self.assertEqual(len(calls), 2)                 # (the CDN's list, then Mapterhorn's: both refused)
            self.assertEqual((ep, why), (False, None))
            self.assertFalse(lp.exists())
            demmod.warn_list_too_large()                    # (once per process)
        sized = [r.getMessage() for r in logs.records if "rejected for its size" in r.getMessage()]
        self.assertEqual(len(sized), 1, sized)
        self.assertIn(str(mtarchive.LIST_MAX_BYTES), sized[0])
        lp.write_bytes(big)
        with mock.patch.dict(demmod._list_too_large, clear=True), mock.patch.dict(os.environ), \
                mock.patch.multiple(revisit, _endpoint=[], _switches=[], _code=[]), \
                mock.patch.dict(demmod._coverage, index=None, archives=None, doc=None, at=-1e18, failed=False), \
                self.assertLogs("earthd.dem", "WARNING") as logs:
            os.environ.pop(revisit.ENDPOINT_ENV, None)
            reader = demmod.Dem(self.root, fetcher=FakeFetcher())
            self.assertIsNotNone(reader.archives)
            self.assertEqual(demmod.unreadable_at(reader, *BREZICE), [])
            self.assertEqual(demmod.unreadable_at(reader, *BREZICE), [])
        sized = [r.getMessage() for r in logs.records if "rejected for its size" in r.getMessage()]
        self.assertEqual(len(sized), 1, sized)
        self.assertIn("on disk", sized[0])

    def test_oversized_copies_on_disk_and_snapshots_are_not_read(self):
        """Codex r205k P2-1: a cached binding or file list past its cap is no copy (read again; here the host is down:
        unknown, pinned), and a run snapshot past its cap is none (read as before)."""
        bp = self.disk(["6-34-22.pmtiles"])
        bp.write_bytes(bp.read_bytes() + b" " * mtarchive.BINDINGS_MAX_BYTES)
        (ep, _why), calls = self.decide(result=netfetch.HostUnavailable("down"))
        self.assertEqual(calls, ["https://cdn.example/archives.json"])
        self.assertFalse(ep)
        self.disk(["6-34-22.pmtiles"])
        lp = Path(self.root, "mapterhorn", demmod.release_dir(demmod.pinned_release()), "download_urls.json")
        lp.write_bytes(_list(self.NAMES) + b" " * mtarchive.LIST_MAX_BYTES)
        (ep, _why), calls = self.decide(result=netfetch.HostUnavailable("down"))
        self.assertEqual(len(calls), 2)                 # (the list asked again: CDN, Mapterhorn)
        self.assertFalse(ep)
        for env, cap in ((mtarchive.START_BINDINGS_ENV, mtarchive.BINDINGS_MAX_BYTES),
                         (mtarchive.START_LIST_ENV, mtarchive.LIST_MAX_BYTES)):
            snap = Path(self.tmp.name, f"snap-{env}.json")
            snap.write_bytes(b"{" + b" " * cap)          # (cap + 1: the first byte refused; Codex r205l nit)
            with mock.patch.dict(os.environ, {env: str(snap)}):
                self.assertIsNone(mtarchive.run_snapshot(env), env)
            snap.write_bytes(b"{}" + b" " * (cap - 2))
            with mock.patch.dict(os.environ, {env: str(snap)}):
                self.assertEqual(len(mtarchive.run_snapshot(env)), cap, env)

    def test_binding_with_no_valid_entry_is_a_failed_refresh_not_a_withdrawal(self):
        """Codex r205k P2-2: a nonempty binding whose every entry bindings_of drops (an unsupported mirror on each, a
        bad MD5) is a bad document: the older binding kept (one warning), never replaced; without one, unknown (a
        pinned session). Only an empty "archives" withdraws."""
        entry = {"md5": f"{1:032x}", "size": 1000, "mirrors": {mtarchive.HOSTS[0]: '"tag"'}}
        bad = [{"6-34-22.pmtiles": dict(entry, mirrors={"evil.example.org": '"tag"'}),
                "6-20-20.pmtiles": dict(entry, mirrors={"other.example.org": '"tag"'})},
               {"6-34-22.pmtiles": dict(entry, md5="not-an-md5")},
               # (Codex r205l P2-2: an ETag with a line break or a control character, a size of 1e999)
               {"6-34-22.pmtiles": dict(entry, mirrors={mtarchive.HOSTS[0]: '"tag"\r\nX-Evil: 1'})},
               {"6-34-22.pmtiles": dict(entry, mirrors={mtarchive.HOSTS[0]: '"t\x01ag"'})},
               {"6-34-22.pmtiles": dict(entry, size="SIZE")},
               # (Codex r205m P2-1: no strong ETag on any mirror: weak, a bare token, "*")
               {"6-34-22.pmtiles": dict(entry, mirrors={mtarchive.HOSTS[0]: 'W/"tag"', mtarchive.HOSTS[1]: "*"})},
               {"6-34-22.pmtiles": dict(entry, mirrors={mtarchive.HOSTS[0]: "tag"})}]
        for archives in bad:
            body = json.dumps({"format": 1, "archives": archives}).replace('"SIZE"', "1e999").encode()
            with self.assertRaises(mtarchive.NoValidEntry):
                mtarchive.bindings_of(body)
            bp = self.disk(["6-34-22.pmtiles"], age=mtarchive.BIND_MAX_AGE_S + 60.0)
            old = bp.read_bytes()
            with self.assertLogs("earthd.dem", "WARNING") as logs:
                (ep, _why), calls = self.decide(result=body)
            self.assertEqual(len([r for r in logs.records if "unusable" in r.getMessage()]), 1)
            self.assertEqual(len(calls), 1)
            self.assertFalse(ep, "the older binding: the start's archive bound")
            self.assertEqual(bp.read_bytes(), old)
            bp.unlink()
            self.assertEqual(self.decide(result=body)[0], (False, None))
            self.assertFalse(bp.exists(), "never saved")
        # (an explicit empty binding still withdraws, the older copy replaced)
        empty = json.dumps({"archives": {}, "format": 1}).encode()
        bp = self.disk(["6-34-22.pmtiles"], age=mtarchive.BIND_MAX_AGE_S + 60.0)
        (ep, why), _calls = self.decide(result=empty)
        self.assertTrue(ep)
        self.assertIn("no binding", why)
        self.assertEqual(bp.read_bytes(), empty)

    def test_earthd_run_chooses_the_mode_before_the_server_starts(self):
        """Codex tq205b r1: earthd.run()'s wiring, driven for real (main()'s parser, run(), the start's choice, the
        player's files): the place is startplace's (the car's last position in the user folder), the binding and the
        file list the disk's; an endpoint start's token is in the environment when main_async begins (which warms the
        caches and makes every worker pool), a bound start and a start with no place have none. Fakes: main_async /
        asyncio.run, the CDN switches, logging; every network read refused."""
        import earthd
        import xproc
        # (run's _local_locks holds <cache>/xproc-servers/<host>-<pid>.live open for the process's life: Windows
        # cannot delete an open file)
        self.addCleanup(xproc.forget_server)
        cache = Path(self.tmp.name, "cache")
        self.root = str(cache / "dem")
        user = Path(self.tmp.name, "user")
        snaps = []
        lastpos = user / "settings" / "beamngEarth_lastpos.json"
        lastpos.parent.mkdir(parents=True)
        asked = []

        def no_network(_self, url, *a, **kw):
            asked.append(url)
            raise netfetch.HostUnavailable("no network in this test")

        def start(place):
            if place is None:
                lastpos.unlink(missing_ok=True)
            else:
                lastpos.write_text(json.dumps({"lat": place[0], "lon": place[1]}))
            seen, decided = [], []
            real = demmod.start_endpoint_session

            def decide(*a, **kw):
                got = real(*a, **kw)
                decided.append((a, got))
                return got

            def main_async(args, *rest):
                seen.append((args.cache_dir, os.environ.get(revisit.ENDPOINT_ENV), list(decided)))
                snaps.append({k: os.environ.get(k) for k in (mtarchive.START_BINDINGS_ENV, mtarchive.START_LIST_ENV)})

                async def nothing():
                    return None
                return nothing()
            env = {k: v for k, v in os.environ.items() if k != revisit.ENDPOINT_ENV}
            env.update(BNGE_DEM_CDN="off", BNGE_DECISIONS="off", BNGE_LIDARZ="off")
            env[mtarchive.START_BINDINGS_ENV] = "an older run's"    # (never inherited: this start's own or none)
            argv = ["earthd.py", "--nice", "0", "--pin", "off", "--sched", "normal", "--user-dir", str(user),
                    "--cache-dir", str(cache)]
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(sys, "argv", argv), \
                    mock.patch.object(earthd.serverlog, "configure"), mock.patch.object(earthd.serverlog, "shutdown"), \
                    mock.patch.object(earthd, "main_async", main_async), \
                    mock.patch.object(earthd, "BELOW_GAME", earthd.BELOW_GAME), \
                    mock.patch.object(netfetch.Fetcher, "get", no_network), \
                    mock.patch("cdn.chain", lambda chain, *a, **kw: chain), \
                    mock.patch.object(demmod, "start_endpoint_session", decide), \
                    mock.patch.multiple(revisit, _endpoint=[], _switches=[], _code=[]):
                earthd.main()
            self.assertEqual(len(seen), 1)
            return seen[0]

        self.disk(["6-20-20.pmtiles"])                  # (tq204: a binding of another region, Brezice unbound)
        where, token, decided = start(BREZICE)
        self.assertEqual(where, str(cache))
        self.assertTrue(token)                          # (set before main_async: its warm-up and pools inherit it)
        (args, (ep, why)), = decided
        self.assertEqual(args[0], str(cache / "dem"))
        self.assertEqual(args[3][:2], BREZICE)          # (startplace.start_point's place: where the car was last)
        self.assertTrue(ep)
        self.assertIn("6-34-22.pmtiles", why)
        self.disk(["6-34-22.pmtiles", "6-20-20.pmtiles"])   # (bound now: pinned, no token)
        _where, token, decided = start(BREZICE)
        self.assertIsNone(token)
        # (the binding and list it read are the run's snapshot, in the environment the workers inherit: Codex r205h)
        bp = Path(self.root, "mtarchive", mtarchive.NAMESPACE, "bindings.json")
        self.assertEqual(Path(snaps[-1][mtarchive.START_BINDINGS_ENV]).read_bytes(), bp.read_bytes())
        self.assertTrue(Path(snaps[-1][mtarchive.START_LIST_ENV]).is_file())
        self.assertEqual(decided[0][1], (False, None))
        self.disk(["6-20-20.pmtiles"])
        _where, token, decided = start(None)            # (no place known: pinned)
        self.assertIsNone(token)
        self.assertIsNone(snaps[-1][mtarchive.START_LIST_ENV])
        self.assertNotEqual(snaps[-1][mtarchive.START_BINDINGS_ENV], "an older run's")
        self.assertIsNone(decided[0][0][3])
        self.assertFalse([u for u in asked if "archives.json" in u or "download_urls" in u])

    def test_absent_binding_is_still_an_endpoint_session(self):
        ep, why = demmod.start_endpoint_session(self.root, _Fetcher(netfetch.NotFound("404", status=404)), False, None)
        self.assertTrue(ep)
        self.assertIn("no binding", why)

    def test_mode_is_chosen_once_and_never_changes_in_the_run(self):
        """The choice only sets ENDPOINT_ENV before the first read; the process then holds it for good: a binding that
        gains the archive, a place in another archive, the variable itself changing: nothing moves the reader or the
        keys (revisit's frozen state, tq187)."""
        self.disk(["6-20-20.pmtiles"])
        with mock.patch.dict(os.environ), mock.patch.multiple(revisit, _endpoint=[], _switches=[], _code=[]):
            os.environ.pop(revisit.ENDPOINT_ENV, None)
            (ep, _why), _ = self.decide()
            self.assertTrue(ep)
            os.environ[revisit.ENDPOINT_ENV] = revisit.new_endpoint_session_value()     # (earthd.run)
            self.assertTrue(revisit.endpoint_session())
            token, key = revisit.endpoint_token(), revisit.switches_key()
            reader = demmod.Dem(self.root, fetcher=FakeFetcher())
            self.assertIsNone(reader.archives)
            # (mid-run: the binding gains the archive; a later choice would say pinned, but nothing asks again)
            self.disk(self.NAMES)
            self.assertFalse(self.decide()[0][0])
            os.environ.pop(revisit.ENDPOINT_ENV)
            self.assertTrue(revisit.endpoint_session())
            self.assertEqual((revisit.endpoint_token(), revisit.switches_key()), (token, key))
            self.assertIsNone(demmod.Dem(self.root, fetcher=FakeFetcher()).archives)
            self.assertEqual(demmod.unreadable_at(reader, *BREZICE), [])
        # (and a pinned start stays pinned when it reaches an unbound place: only a log line, earthd unbound_place)
        with mock.patch.dict(os.environ), mock.patch.multiple(revisit, _endpoint=[], _switches=[], _code=[]), \
                mock.patch.dict(demmod._coverage, index=None, archives=None, doc=None, at=-1e18, failed=False):
            os.environ.pop(revisit.ENDPOINT_ENV, None)
            self.disk(["6-20-20.pmtiles"])
            self.assertFalse(self.decide(start=LABRADOR)[0][0])
            key = revisit.switches_key()
            self.assertFalse(revisit.endpoint_session())
            reader = demmod.Dem(self.root, fetcher=FakeFetcher())
            self.assertIsNotNone(reader.archives)
            # (nothing read in this process yet, as the parent: the start's copies on disk answer, no network;
            # Codex r205c P1: the warning no longer needs the parent's memo)
            self.assertEqual(demmod.unreadable_at(reader, *BREZICE), ["6-34-22.pmtiles"])
            self.assertIsNotNone(reader._archive_items())
            reader.archives.bindings()
            self.assertEqual(demmod.unreadable_at(reader, *BREZICE), ["6-34-22.pmtiles"])
            self.assertEqual(demmod.unreadable_at(reader, *LABRADOR), [])     # (a bound place: nothing to warn of)
        # (no file list and no binding on disk, nothing in memory: unknown, no warning, no network)
        with tempfile.TemporaryDirectory() as empty, mock.patch.dict(os.environ), \
                mock.patch.multiple(revisit, _endpoint=[], _switches=[], _code=[]), \
                mock.patch.dict(demmod._coverage, index=None, archives=None, doc=None, at=-1e18, failed=False):
            os.environ.pop(revisit.ENDPOINT_ENV, None)
            reader = demmod.Dem(empty, fetcher=FakeFetcher())
            self.assertEqual(demmod.unreadable_at(reader, *BREZICE), [])
            self.assertFalse(revisit.endpoint_session())
            self.assertEqual(revisit.switches_key(), key)


if __name__ == "__main__":
    unittest.main()
