"""Weekly route memberships, fetched through pagesdata and verified before use.

Only the local cache contains the manifest and database. Failed updates retain
an already verified database; missing memberships let callers use way refs.
"""
from collections import OrderedDict
from concurrent.futures import CancelledError
from contextlib import closing
from dataclasses import dataclass
import gzip
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import time
from urllib.parse import urlsplit

import netfetch
import pagesdata

log = logging.getLogger('earthd.route_relations')
MAX_DATABASE_BYTES = 256 * 1024 * 1024
# Allow gzip framing and deflate overhead even for incompressible databases.
ARCHIVE_SLACK = 128 * 1024
KNOWN_RECHECK_S = 0.        # (a worker looks for the run's decision at each US sign tile until one is made)
PART_KEEP_S = 24 * 3600.


def _archive_allowed(url):
    try:
        parsed = urlsplit(url)
        return (parsed.scheme == 'https' and parsed.netloc.lower() in netfetch.ROUTE_MEMBERSHIP_HOSTS
                and not parsed.query and not parsed.fragment)
    except ValueError:
        return False


def validate(spec):
    if not isinstance(spec, dict) or spec.get('format') != 1:
        raise ValueError('Unsupported route membership manifest')
    digest = spec.get('database_sha256', '')
    if not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest):
        raise ValueError('Invalid route membership checksum')
    if spec.get('file') != f'route_relations-{digest}.sqlite.gz':
        raise ValueError('Invalid route membership filename')
    size = spec.get('database_bytes')
    if type(size) is not int or not 0 < size <= MAX_DATABASE_BYTES:
        raise ValueError('Invalid route membership size')
    return digest, size


@dataclass(frozen=True)
class Snapshot:
    """Verified index selected once for a tile, with the status of its update."""
    index: "_Index | None"
    degraded: bool

    @property
    def digest(self):
        return self.index.digest if self.index is not None else None


class _Index:
    """Way lookups for one immutable SQLite build, shared by tiles using it."""

    def __init__(self, path, digest):
        self.path, self.digest = path, digest
        self.cache = OrderedDict()
        self.lock = threading.Lock()
        self.ready = True

    def query(self, way_ids):
        ids = sorted(set(map(int, way_ids)))
        if not ids:
            return {}
        with self.lock:
            if not self.ready:
                return {}
            missing = [wid for wid in ids if wid not in self.cache]
            try:
                if missing:
                    with closing(sqlite3.connect(self.path.as_uri() + '?mode=ro&immutable=1', uri=True)) as con:
                        for start in range(0, len(missing), 500):
                            batch = missing[start:start + 500]
                            rows = con.execute('SELECT m.way_id,m.route_id,m.role,r.tags FROM members m '
                                               'JOIN routes r ON r.id=m.route_id WHERE m.way_id IN (' +
                                               ','.join('?' for _ in batch) +
                                               ') ORDER BY m.way_id,m.route_id,m.role', batch)
                            for wid in batch:
                                self.cache[wid] = []
                            for wid, rid, role, tags in rows:
                                self.cache[wid].append(dict(json.loads(tags), role=role, source_relation_id=rid))
                result = {wid: self.cache[wid] for wid in ids if self.cache[wid]}
                for wid in ids:
                    self.cache.move_to_end(wid)
                while len(self.cache) > 10000:
                    self.cache.popitem(last=False)
                return result
            except (OSError, ValueError, sqlite3.Error):
                self.ready = False
                self.cache.clear()
                return {}


class Source:
    """The run's route build (pagesdata.Manifest: decided once per server run, the same in every process).

    The server's main process downloads the database (ensure, at the first sign tile that needs it); the road workers
    only open it (prepare(download=False)), so a slow line never holds one. No manifest (not published, or none this
    run) is an answer, not a failure: Snapshot(None, degraded=False), which the sign tiles' keys name as None."""

    def __init__(self, cache_dir, fetcher=None):
        self.manifest = pagesdata.Manifest(str(cache_dir), fetcher, 'routes',
                                           key=lambda m: m.get('database_sha256') if isinstance(m, dict) else None)
        self.manifest.fault_none = False        # (none is in the sign tiles' keys)
        self.root = Path(self.manifest.dir)
        self.lock = threading.Lock()
        self.active = None
        self.failed = None
        self.retry_at = 0.
        self.warned = False
        self.unreadable = None          # the digest-less manifest already reported
        self.ensure_lock = threading.Lock()
        self.job = None                 # ensure's download thread

    def version(self):
        """The run's build as far as known without a network request, or None."""
        return self.manifest.known(recheck_s=KNOWN_RECHECK_S)

    def prepare(self, download=True):
        """The run's verified index, taken before a tile's cache lookup and used for the whole tile."""
        with self.lock:
            if self.active is not None and not self.active.ready:
                self.active = None
            return self._snapshot(download)

    def ensure(self, wait_s):
        """Start the download (one thread, main process) unless the index is ready or the last try failed less than
        RETRY_S ago; the call that starts it waits wait_s at most, later ones not at all."""
        with self.ensure_lock:
            if self.job is not None and self.job.is_alive():
                return
            if self.job is not None and (self.settled or time.monotonic() < self.retry_at):
                return
            self.job = threading.Thread(target=self.prepare, name='route-memberships', daemon=True)
            self.job.start()
        self.job.join(wait_s)

    @property
    def settled(self):
        """Nothing left to download this run: no usable manifest, or its database is open."""
        if not self.manifest.decided:
            return False
        digest = self._usable()[0]
        return digest is None or (self.ready and self.active.digest == digest)

    def _usable(self):
        """(digest, size, manifest) of the run's manifest; (None, None, None) when there is none, or one this version
        cannot read (a newer format: said once)."""
        spec = self.manifest.manifest
        if spec is None:
            return None, None, None
        try:
            return (*validate(spec), spec)
        except ValueError as error:
            if self.unreadable is not spec:
                self.unreadable = spec
                log.info('Route memberships not used: %s', error)
            return None, None, None

    @property
    def ready(self):
        active = self.active
        return active is not None and active.ready

    def _verify(self, path, digest, size):
        if path.stat().st_size != size:
            raise ValueError('Route membership database size mismatch')
        checksum = hashlib.sha256()
        with path.open('rb') as src:
            while chunk := src.read(1024 * 1024):
                checksum.update(chunk)
        if checksum.hexdigest() != digest:
            raise ValueError('Route membership database checksum mismatch')
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)) as con:
            if con.execute('PRAGMA quick_check').fetchone() != ('ok',):
                raise ValueError('Route membership database integrity check failed')
            row = con.execute('SELECT m.way_id,m.route_id,m.role,r.tags FROM members m '
                              'JOIN routes r ON r.id=m.route_id LIMIT 1').fetchone()
            if row is None:
                raise ValueError('Empty route membership database')

    def _snapshot(self, download):
        if download and self.manifest.fetcher is not None:
            self.manifest.current()
        else:
            self.manifest.known(recheck_s=KNOWN_RECHECK_S)
            if not self.manifest.decided and self.manifest.fetcher is not None:
                return Snapshot(None, degraded=True)        # (the main process has not decided yet)
        digest, size, spec = self._usable()
        if digest is None:
            return Snapshot(None, degraded=False)
        if self.active is not None and digest == self.active.digest:
            return Snapshot(self.active, degraded=False)
        target = (self.root / f'{digest}.sqlite').resolve()
        if not download and not target.is_file():
            return self._last_verified()
        if digest == self.failed and time.monotonic() < self.retry_at:
            return self._last_verified()
        try:
            try:
                self._verify(target, digest, size)
            except (OSError, ValueError, sqlite3.Error):
                if not download or self.manifest.fetcher is None:
                    raise
                self._install(spec, digest, size, target)
            record = json.dumps(spec).encode('utf-8')
            verified = self.root / 'verified.json'
            if not verified.is_file() or verified.read_bytes() != record:
                pagesdata.write_atomic(str(verified), record)
            self.active = _Index(target, digest)
            self.failed = None
            self.warned = False
            return Snapshot(self.active, degraded=False)
        except CancelledError:
            raise
        except Exception as error:
            self.failed = digest
            self.retry_at = time.monotonic() + pagesdata.RETRY_S
            if not self.warned:
                self.warned = True
                log.warning('Weekly route memberships unavailable; cached data/way refs remain: %s', error)
            return self._last_verified()

    def _last_verified(self):
        """An older build's index while the run's is not here: used, but nothing made with it is kept."""
        if self.active is None:
            try:
                good = json.loads((self.root / 'verified.json').read_text(encoding='utf-8'))
                digest, size = validate(good)
                target = (self.root / f'{digest}.sqlite').resolve()
                if digest != self.failed:
                    self._verify(target, digest, size)
                    self.active = _Index(target, digest)
            except (OSError, ValueError, sqlite3.Error):
                pass
        return Snapshot(self.active, degraded=True)

    def _install(self, spec, digest, size, target):
        """The run's database downloaded, checked and put in place atomically."""
        hosts = [host for host in (pagesdata.data_url(spec), self.manifest.base) if host and _archive_allowed(host)]
        if not hosts:
            raise ValueError('Unapproved route membership archive host')
        with netfetch.stale_ok(True):       # (what is made meanwhile is degraded: not kept, no other build faulted)
            archive = pagesdata.fetch_data(self.manifest.fetcher, hosts[0] if len(hosts) > 1 else None, hosts[-1],
                                           spec['file'], max_bytes=size + ARCHIVE_SLACK,
                                           lane=netfetch.ROUTE_MEMBERSHIP_LANE)
        with gzip.GzipFile(fileobj=io.BytesIO(archive)) as src:
            body = src.read(size + 1)
        if len(body) != size or hashlib.sha256(body).hexdigest() != digest:
            raise ValueError('Downloaded route membership checksum/size mismatch')
        self.root.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix='routes-', suffix='.part', dir=self.root)
        temp = Path(name)
        try:
            with os.fdopen(fd, 'wb') as dst:
                dst.write(body)
            self._verify(temp.resolve(), digest, size)
            try:
                os.replace(temp, target)
            except OSError:
                # Another process can hold the installed copy open.
                self._verify(target, digest, size)
        finally:
            temp.unlink(missing_ok=True)
        self._prune(target)

    def _prune(self, target):
        """Remove older weekly databases but the newest one (another server may still read it), and downloads a
        killed process left."""
        def age_order(path):
            try:
                return path.stat().st_mtime
            except OSError:
                return 0.
        old = sorted((p for p in self.root.glob('*.sqlite') if p.name != target.name), key=age_order, reverse=True)
        parts = [p for p in self.root.glob('routes-*.part') if time.time() - age_order(p) > PART_KEEP_S]
        for path in [*old[1:], *parts]:
            try:
                path.unlink()
            except OSError:
                pass            # (open in another process on Windows: the next week's prune)

    def query(self, way_ids):
        if not (ids := list(way_ids)):
            return {}
        index = self.prepare().index
        return index.query(ids) if index is not None else {}
