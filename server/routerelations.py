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
    def __init__(self, raw_dir, fetcher=None):
        self.manifest = pagesdata.Manifest(str(raw_dir), fetcher, 'routes',
                                           key=lambda m: m.get('database_sha256') if isinstance(m, dict) else None)
        self.root = Path(self.manifest.dir)
        self.lock = threading.Lock()
        self.active = None
        self.failed = None
        self.retry_at = 0.
        self.warned = False

    def version(self):
        """Last verified build, without starting a network request."""
        active = self.active
        if active is not None:
            return active.digest
        try:
            spec = json.loads((self.root / 'verified.json').read_text(encoding='utf-8'))
            return validate(spec)[0]
        except (OSError, ValueError):
            return None

    def prepare(self):
        """Check for updates and capture the verified index before a tile cache lookup."""
        with self.lock:
            if self.active is not None and not self.active.ready:
                self.active = None
            return self._snapshot()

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

    def _snapshot(self):
        spec = None
        try:
            spec = (self.manifest.current() if self.manifest.fetcher is not None else
                    pagesdata.read_pin(str(self.root))[0])
            digest, size = validate(spec)
            if digest == self.failed and time.monotonic() < self.retry_at:
                return Snapshot(self.active, degraded=True)
            if self.active is not None and digest == self.active.digest:
                return Snapshot(self.active, degraded=False)
            target = (self.root / f'{digest}.sqlite').resolve()
            try:
                self._verify(target, digest, size)
            except (OSError, ValueError, sqlite3.Error):
                if self.manifest.fetcher is None:
                    raise
                mirror = pagesdata.data_url(spec)
                pages = self.manifest.base
                if not _archive_allowed(mirror):
                    mirror = None
                if not _archive_allowed(pages):
                    raise ValueError('Unapproved route membership archive host')
                archive = pagesdata.fetch_data(self.manifest.fetcher, mirror, pages, spec['file'],
                                               max_bytes=size + ARCHIVE_SLACK, lane=netfetch.ROUTE_MEMBERSHIP_LANE)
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
            pagesdata.write_atomic(str(self.root / 'verified.json'), json.dumps(spec).encode('utf-8'))
            self.active = _Index(target, digest)
            self.failed = None
            self.warned = False
            return Snapshot(self.active, degraded=False)
        except CancelledError:
            raise
        except Exception as error:
            self.failed = spec.get('database_sha256') if isinstance(spec, dict) else None
            self.retry_at = time.monotonic() + pagesdata.RETRY_S
            if not self.warned:
                self.warned = True
                log.warning('Weekly route memberships unavailable; cached data/way refs remain: %s', error)
            if self.active is None:
                try:
                    good = json.loads((self.root / 'verified.json').read_text(encoding='utf-8'))
                    digest, size = validate(good)
                    target = (self.root / f'{digest}.sqlite').resolve()
                    self._verify(target, digest, size)
                    self.active = _Index(target, digest)
                except (OSError, ValueError, sqlite3.Error):
                    pass
            return Snapshot(self.active, degraded=True)

    def query(self, way_ids):
        if not (ids := list(way_ids)):
            return {}
        index = self.prepare().index
        return index.query(ids) if index is not None else {}
