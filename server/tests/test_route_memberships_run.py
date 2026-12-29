"""The route memberships over a server run: no data is a silent answer asked once, road workers never download, and what
is made without the run's build is not kept."""
import logging
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import highwaysigns
import netfetch
import revisit
import routerelations
import routerepeaters
from test_route_memberships import Fetcher, dataset


class Absent:
    """The data site without the dataset (404), or not reachable."""
    def __init__(self, error):
        self.error, self.calls = error, []

    def get(self, url, **kwargs):
        self.calls.append(url)
        raise self.error


def not_found():
    return netfetch.NotFound('404', 'https://tecnagamer.github.io/x', 'tecnagamer.github.io')


class RunTest(unittest.TestCase):
    def test_absent_data_is_silent_asked_once_and_final(self):
        for error in (not_found(), OSError('offline')):
            with self.subTest(error=type(error).__name__), tempfile.TemporaryDirectory() as tmp:
                fetch = Absent(error)
                source = routerelations.Source(tmp, fetch)
                with self.assertNoLogs('earthd', logging.WARNING), revisit.scope() as build:
                    for _ in range(5):
                        source.ensure(5.)
                        self.assertEqual(source.prepare(download=False), routerelations.Snapshot(None, False))
                        self.assertEqual(source.prepare(), routerelations.Snapshot(None, False))
                        self.assertEqual(source.query([10]), {})
                self.assertEqual(len(fetch.calls), 1)
                self.assertTrue(build.kept_until()[0])

    def test_a_manifest_of_a_newer_format_is_no_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec, body = dataset(tmp)
            fetch = Fetcher(dict(spec, format=2), body)
            source = routerelations.Source(tmp, fetch)
            with self.assertNoLogs('earthd', logging.WARNING):
                for _ in range(3):
                    source.ensure(5.)
                    self.assertEqual(source.prepare(), routerelations.Snapshot(None, False))
            self.assertEqual(len(fetch.calls), 1)

    def test_a_road_worker_only_opens_what_the_main_process_fetched(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec, body = dataset(tmp)
            fetch = Fetcher(spec, body)
            main, worker = routerelations.Source(tmp, fetch), routerelations.Source(tmp, fetch)
            self.assertTrue(worker.prepare(download=False).degraded)
            self.assertEqual(fetch.calls, [])
            main.ensure(10.)
            calls = len(fetch.calls)
            snapshot = worker.prepare(download=False)
            self.assertEqual((snapshot.digest, snapshot.degraded), (spec['database_sha256'], False))
            main.ensure(10.)
            self.assertEqual(len(fetch.calls), calls)

    def test_a_slow_download_holds_one_tile_for_the_wait_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec, body = dataset(tmp)
            go = threading.Event()

            class Slow(Fetcher):
                def get(self, url, **kwargs):
                    if not url.endswith('manifest.json'):
                        go.wait(30.)
                    return super().get(url, **kwargs)
            source = routerelations.Source(tmp, Slow(spec, body))
            t0 = time.monotonic()
            for _ in range(20):
                source.ensure(.2)
            self.assertLess(time.monotonic() - t0, 3.)
            go.set()
            source.job.join(10.)
            self.assertFalse(source.prepare(download=False).degraded)

    def test_a_failed_download_is_not_started_again_before_its_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec, body = dataset(tmp)
            fetch = Fetcher(spec, b'broken')
            source = routerelations.Source(tmp, fetch)
            for _ in range(5):
                source.ensure(10.)
            self.assertEqual(len(fetch.archive_requests), 1)
            fetch.archive, source.retry_at = body, 0.
            source.ensure(10.)
            self.assertFalse(source.prepare(download=False).degraded)

    def test_older_databases_are_pruned_but_the_last_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec, body = dataset(tmp)
            source = routerelations.Source(tmp, Fetcher(spec, body))
            source.root.mkdir(parents=True)
            import os
            for age, name in enumerate(('a', 'b', 'c'), 1):
                path = source.root / f'{name * 64}.sqlite'
                path.write_bytes(b'old')
                os.utime(path, (time.time() - age * 7 * 86400,) * 2)
            self.assertFalse(source.prepare().degraded)
            self.assertEqual({p.stem for p in source.root.glob('*.sqlite')}, {spec['database_sha256'], 'a' * 64})


class CandidateTest(unittest.TestCase):
    def query(self, source, snapshot, times=3):
        with mock.patch.object(source.tags, 'version', return_value=('v1', None)), \
                mock.patch.object(routerepeaters, 'read_routes', return_value=[]) as read:
            for _ in range(times):
                source.query(-105.05, 41.04, -105.04, 41.05, snapshot=snapshot)
        return read.call_count

    def test_candidates_without_weekly_data_are_kept_for_that_state_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = routerepeaters.Source(tmp, None)
            self.assertEqual(self.query(source, routerelations.Snapshot(None, False)), 1)
            self.assertEqual(self.query(source, routerelations.Snapshot(None, True)), 0)
        with tempfile.TemporaryDirectory() as tmp:
            source = routerepeaters.Source(tmp, None)
            self.assertEqual(self.query(source, routerelations.Snapshot(None, True)), 3)

    def test_saved_candidates_are_of_the_same_build_and_mark_the_tile_short(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = routerepeaters.Source(tmp, None)
            none = routerelations.Snapshot(None, False)
            other = routerelations.Snapshot(SimpleNamespace(digest='x', ready=True, query=lambda ids: {}), False)
            self.query(source, none)
            source.cache.clear()
            with mock.patch.object(source, '_online_cell', side_effect=OSError('offline')), \
                    self.assertLogs('earthd.route_repeaters', logging.WARNING):
                for _ in range(2):          # (the second within the retry time: from the file at once)
                    with revisit.scope() as build:
                        source.query(-105.05, 41.04, -105.04, 41.05, snapshot=none)
                    self.assertFalse(build.kept_until()[0])
                with self.assertRaises(OSError):
                    source.query(-105.05, 41.04, -105.04, 41.05, snapshot=other)


class KeyTest(unittest.TestCase):
    def test_only_a_us_tiles_key_holds_the_route_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            md = SimpleNamespace(cache_dir=tmp, raw_dir=tmp, fetcher=None, cell=lambda *a, **k: None)
            source = highwaysigns.Source(md, tags=SimpleNamespace(version=lambda: 'week 1'))
            plain = source.version()
            self.assertNotIn('d1', repr(plain))
            keys = {repr(source.version(routerelations.Snapshot(index, False)))
                    for index in (None, SimpleNamespace(digest='d1'), SimpleNamespace(digest='d2'))}
            self.assertEqual(len(keys | {repr(plain)}), 4)
            self.assertIs(source.repeaters.relations, source.streamed.relations)

    def test_the_pin_is_in_the_cache_folder_of_the_other_weekly_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            md = SimpleNamespace(cache_dir=tmp, raw_dir=str(Path(tmp) / 'mapdata' / 'raw'), fetcher=None,
                                 cell=lambda *a, **k: None)
            source = highwaysigns.Source(md, tags=SimpleNamespace(version=lambda: None))
            self.assertEqual(source.streamed.relations.root, Path(tmp) / 'pagesdata' / 'routes')

    def test_sign_tiles_without_weekly_data_are_kept_and_made_once(self):
        import blockworker
        import signstream
        with tempfile.TemporaryDirectory() as tmp:
            fetch = Absent(not_found())
            md = SimpleNamespace(cache_dir=tmp, raw_dir=tmp, fetcher=fetch, cell=lambda *a, **k: None, versions=lambda: {})
            md.highway_signs = highwaysigns.Source(md, tags=SimpleNamespace(version=lambda: 'week 1'))
            built = []

            def build(aid, lat, lon, zoom, tx, ty, out_dir, vfs_dir, *_args, route_snapshot):
                built.append(route_snapshot)
                return signstream.write_tile(out_dir, vfs_dir, aid, tx, ty, ())
            frame = blockworker.geodesy.EnuFrame(41., -105.)
            with mock.patch.object(blockworker, '_s', SimpleNamespace(md=md, cache_dir=tmp)), \
                    mock.patch.object(revisit, 'ON', True), mock.patch.object(revisit, 'SKIP', set()), \
                    mock.patch.object(blockworker, '_signs_tile', side_effect=build):
                for _ in range(3):
                    md.highway_signs.fetch_routes(frame, 0, 0, 5.)
                    blockworker.signs_tile(1, 41., -105., 15, 0, 0, tmp, '/temp/test')
            self.assertEqual(built, [routerelations.Snapshot(None, False)])
            self.assertEqual(len(fetch.calls), 1)

    def test_the_main_process_fetches_before_the_job_and_only_in_the_us(self):
        import earthd
        from geodesy import EnuFrame
        with tempfile.TemporaryDirectory() as tmp:
            md = SimpleNamespace(cache_dir=tmp, raw_dir=tmp, fetcher=None, cell=lambda *a, **k: None)
            source = highwaysigns.Source(md, tags=SimpleNamespace(version=lambda: None))
            order = []
            source.streamed.relations.ensure = lambda wait_s: order.append('fetch')
            for lat, lon, want in ((41., -105., ['fetch', 'job']), (52.5, 13.4, ['job'])):
                order.clear()
                server = SimpleNamespace(anchors={1: SimpleNamespace(frame=EnuFrame(lat, lon))}, sign_pool=object(),
                                         mapdata=SimpleNamespace(highway_signs=source))
                with mock.patch.object(earthd.Server, 'is_abandoned', return_value=False), \
                        mock.patch.object(earthd.Server, '_signs_in_pool', side_effect=lambda *a: order.append('job')):
                    earthd.Server.build_signs_tile(server, 1, 0, 0)
                self.assertEqual(order, want)


if __name__ == '__main__':
    unittest.main()
