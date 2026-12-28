"""Optional BCD1 updates under a pinned CIP build. The switch pins the index,
the index pins each range and the native decoder checks both cell contents.
The original PMTiles archive remains the fallback for every missing square.
"""
import hashlib
import json
import logging
import os
import re
import struct
import threading
import time

import bnwt
import fast
import overturepick
import pmtiles

log = logging.getLogger("earthd.cip")

PART = 32 << 20
INDEX = 2 << 20
CELL = 8 << 20
MAX_COUNT = 16384
HEX = re.compile("[0-9a-f]{16}")
SHA = re.compile("[0-9a-f]{64}")


def identity(x, y, old, new):
    return struct.pack("<4sHH8s8s", b"BCD1", x, y, bytes.fromhex(old), bytes.fromhex(new))


def valid(pin, release, build):
    return (isinstance(pin, dict) and overturepick.valid(release)
            and overturepick.valid(pin.get("release"))
            and all(isinstance(s, str) and HEX.fullmatch(s) for s in (build, pin.get("build")))
            and pin["build"] != build and isinstance(pin.get("sha256"), str)
            and bool(SHA.fullmatch(pin["sha256"])))


def limited(path, cap):
    with open(path, "rb") as f:
        data = f.read(cap + 1)
    if len(data) > cap:
        raise ValueError("over limit")
    return data


def parse(data, pin, release, build):
    if len(data) > INDEX or hashlib.sha256(data).hexdigest() != pin["sha256"]:
        raise ValueError("CIP delta index digest")
    doc = json.loads(data)
    if not isinstance(doc, dict) or doc.get("identity") != ["BCD1", pin["release"], pin["build"], release, build]:
        raise ValueError("CIP delta index identity")
    rows = doc["cells"]
    if not isinstance(rows, list) or not 0 < len(rows) <= MAX_COUNT:
        raise ValueError("CIP delta index count")
    out = {}
    for x, y, part, offset, size, digest in rows:
        if (any(type(i) is not int for i in (x, y, part, offset, size))
                or not (0 <= x < 16384 and 0 <= y < 16384 and 0 <= part < MAX_COUNT
                        and 0 <= offset and 88 < size <= CELL and offset + size <= PART)
                or not SHA.fullmatch(digest) or (14, x, y) in out):
            raise ValueError("CIP delta index entry")
        out[14, x, y] = (part, offset, size, bytes.fromhex(digest))
    return out


class Updates:
    def __init__(self, reader, pin):
        self.r = reader
        self.pin = dict(pin)
        self.index = None
        self.lock = threading.Lock()
        self.old = os.path.join(reader.root, pin["release"], pin["build"], "cells", "tiles", "14")

    def _load(self, arch, kind):
        with self.lock:
            if self.index is not None:
                return self.index
            sha = self.pin["sha256"]
            self.url = f"{arch.dir_url}/delta1/{sha}"
            path = os.path.join(arch.dir, "delta1", sha + ".json")
            try:
                self.index = parse(limited(path, INDEX), self.pin, self.r.release, self.r.build)
            except (OSError, ValueError, KeyError, TypeError, RecursionError):
                url = self.url + "/index.json"
                local = bnwt._local_path(url)
                data = (limited(local, INDEX) if local else
                        self.r.fetcher.get(url, kind=kind, lane=arch.LANE, max_bytes=INDEX).body)
                self.index = parse(data, self.pin, self.r.release, self.r.build)
                pmtiles._write(path, data)
            return self.index

    def _read(self, arch, part, start, end, kind):
        url = f"{self.url}/p{part}.bin"
        local = bnwt._local_path(url)
        if local:
            with open(local, "rb") as f:
                f.seek(start)
                body = f.read(end-start)
        else:
            r = self.r.fetcher.get(url, headers={"Range": f"bytes={start}-{end-1}"},
                                   lane=arch.LANE, kind=kind, max_bytes=end-start)
            if r.status != 206:
                raise ValueError("CIP delta range ignored")
            body = r.body
        if len(body) != end-start:
            raise ValueError("short CIP delta range")
        return body

    def restore(self, arch, squares, kind, stats):
        trace = os.environ.get("BNGE_CIP_TRACE") == "1"
        bases = {}
        for sq in squares:
            z, x, y = sq
            if z != 14 or not arch.covers_xy(sq) or os.path.exists(arch._tile_path(*sq)):
                continue
            path = os.path.join(self.old, str(x), f"{y}.cip")
            if os.path.isfile(path):
                bases[sq] = path
        if not bases:
            return set()
        try:
            index = self._load(arch, kind)
        except bnwt._NOT_ITS_FAULT:
            raise
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            self.r.stats["delta_index_misses"] += 1
            self.index = {}  # avoid a new request for every cell after a broken publication
            return set()
        todo = sorted((*index[sq], sq) for sq in bases if sq in index)
        done = set()
        i = 0
        while i < len(todo):
            part, start, size, _, _ = todo[i]
            end, j = start + size, i + 1
            while j < len(todo) and todo[j][:2] == (part, end) and end + todo[j][2] - start <= CELL:
                end += todo[j][2]
                j += 1
            try:
                body = self._read(arch, part, start, end, kind)
            except bnwt._NOT_ITS_FAULT:
                raise
            except (OSError, ValueError):
                self.r.stats["delta_misses"] += len(todo) - i
                break
            stats["bytes"] += len(body)
            stats["requests"] += 1
            self.r.stats["delta_bytes"] += len(body)
            for _, at, n, sha, sq in todo[i:j]:
                try:
                    key = identity(sq[1], sq[2], self.pin["build"], self.r.build)
                    base, patch = limited(bases[sq], CELL), body[at-start:at-start+n]
                    if trace:
                        start_cpu = time.thread_time_ns()
                    out = fast._ef.cip_apply_delta(base, patch, key, sha)
                    if trace:
                        log.info("CIP apply x=%d y=%d cpu_us=%d patch=%d stored=%d", sq[1], sq[2],
                                 (time.thread_time_ns() - start_cpu) // 1000, n, len(out))
                    pmtiles._write(arch._tile_path(*sq), out)
                except (OSError, ValueError):
                    self.r.stats["delta_misses"] += 1
                    continue
                done.add(sq)
                stats["tiles"] += 1
                stats["fetched"] += 1
                self.r.stats["delta_cells"] += 1
            i = j
        return done
