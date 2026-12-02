#!/usr/bin/env python3
"""Bake BSTZ-v1 from a pinned TZif directory and a cell-centre zone index.

The centre raster is 1440 × 720 little-endian u16, NW origin, row-major. IDs
index the input zone list (one IANA name per line, sorted by name). Each ID
denotes the zone at (90 - (cj + .5)/4, -180 + (ci + .5)/4). The caller supplies
the frozen centre raster, including its convention for zones outside polygons.
The TZif digest hashes, in zone-list order, ASCII name + NUL + raw file SHA-256.
Generate the pin from the chosen tzdata release independently of the build.
"""
import argparse
import hashlib
import io
import json
import re
import struct
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

UTC = timezone.utc
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def hour(text):
    return (datetime.strptime(text, "%Y%m%d%H").replace(tzinfo=UTC) - EPOCH) // timedelta(hours=1)


def bake(names, root, raster, version, pin, first, last):
    if names != sorted(set(names)) or not 1 <= len(names) <= 65536:
        raise ValueError("zone names must be sorted, unique, and nonempty")
    if len(raster) != 1440 * 720 * 2 or any(z >= len(names) for (z,) in struct.iter_unpack("<H", raster)):
        raise ValueError("invalid u16 cell-centre zone index")
    if not 0 < first <= last or last - first > 24 * 366:
        raise ValueError("invalid BSTZ coverage")
    digest = hashlib.sha256()
    zones = []
    for name in names:
        if not re.fullmatch(r"[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*", name):
            raise ValueError(f"invalid IANA zone name {name!r}")
        data = (root / name).read_bytes()
        digest.update(name.encode("ascii") + b"\0" + hashlib.sha256(data).digest())
        zones.append(ZoneInfo.from_file(io.BytesIO(data), key=name))
    if digest.hexdigest() != pin:
        raise ValueError("TZif inventory SHA-256 mismatch")
    entries = []
    for name, zone in zip(names, zones):
        periods = []
        for valid in range(first, last + 1):
            instant = EPOCH + timedelta(hours=valid)
            seconds = int(instant.astimezone(zone).utcoffset().total_seconds())
            if not periods or periods[-1][1] != seconds:
                periods.append([valid, seconds])
        entries.append([name, periods])
    return {
        "format": "BSTZ-v1",
        "first": first,
        "last": last,
        "raster_sha256": hashlib.sha256(raster).hexdigest(),
        "tzdata": version,
        "tzif_sha256": pin,
        "zones": entries,
    }


def write_atomic(path, data):
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=f".{path.name}.") as directory:
        tmp = Path(directory) / path.name
        tmp.write_bytes(data)
        tmp.replace(path)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--zone-list", type=Path, required=True)
    p.add_argument("--centres", type=Path, required=True)
    p.add_argument("--tzif-root", type=Path, required=True)
    p.add_argument("--tzdata-version", required=True)
    p.add_argument("--tzif-sha256", required=True)
    p.add_argument("--first", type=hour, required=True)
    p.add_argument("--last", type=hour, required=True, help="inclusive")
    p.add_argument("--out", type=Path, required=True, help="writes this JSON path and its sibling .u16")
    args = p.parse_args()
    raster = args.centres.read_bytes()
    table = bake(args.zone_list.read_text().splitlines(), args.tzif_root, raster, args.tzdata_version,
                 args.tzif_sha256, args.first, args.last)
    data = (json.dumps(table, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")
    write_atomic(args.out.with_suffix(".u16"), raster)
    write_atomic(args.out, data)
    print(hashlib.sha256(data).hexdigest())


if __name__ == "__main__":
    main()
