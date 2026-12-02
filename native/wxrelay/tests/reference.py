"""Print the independent MRMS reference for scratch copies of .grib2 files."""

import argparse
import hashlib
import io
import json
import struct
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from PIL import Image


def field(path):
    raw = path.read_bytes()
    if raw[:4] != b"GRIB" or raw[7] != 2 or raw[-4:] != b"7777":
        raise ValueError(f"{path.name}: not a GRIB2 message")
    if struct.unpack_from(">Q", raw, 8)[0] != len(raw):
        raise ValueError(f"{path.name}: wrong message length")
    sections = {}
    cursor = 16
    while cursor < len(raw) - 4:
        size, number = struct.unpack_from(">IB", raw, cursor)
        if size < 5 or cursor + size > len(raw) - 4 or number in sections:
            raise ValueError(f"{path.name}: invalid section {number}")
        sections[number] = raw[cursor + 5:cursor + size]
        cursor += size

    year, month, day, hour, minute, second = struct.unpack_from(">H5B", sections[1], 7)
    valid = datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)
    category, parameter = sections[4][4:6]
    depth = sections[5][14]
    reference, binary, decimal = struct.unpack_from(">fHH", sections[5], 6)
    binary = (binary & 0x7fff) * (-1 if binary >> 15 else 1)
    decimal = (decimal & 0x7fff) * (-1 if decimal >> 15 else 1)
    with Image.open(io.BytesIO(sections[7])) as image:
        samples = np.asarray(image)
    pixels = samples.astype(">u2" if depth == 16 else "u1", copy=False)
    result = {
        "file": path.name,
        "nx": samples.shape[1],
        "ny": samples.shape[0],
        "valid_unix": int(valid.timestamp()),
        "discipline": raw[6],
        "category": category,
        "parameter": parameter,
        "packed_sha256": hashlib.sha256(pixels).hexdigest(),
    }
    # This independent check uses the numeric formula for the actual
    # fixture values. The Rust quantizer is integer-only.
    values = (reference + samples.astype(np.float64) * 2.0**binary) / 10.0**decimal
    if (category, parameter) == (10, 0):
        result.update(
            echoes=int(np.count_nonzero(values >= 5)),
            dry_sentinel=int(np.count_nonzero(values == -99)),
            no_coverage=int(np.count_nonzero(values == -999)),
        )
        result["measured"] = samples.size - result["dry_sentinel"] - result["no_coverage"]
    elif (category, parameter) == (3, 44):
        result.update(
            echo_top_negative_counts={
                v: int(np.count_nonzero(values == v)) for v in (-999, -99, -3, -1)
            },
            quantized_255=int(np.count_nonzero((values < 0) & (values != -1))),
            unknown_flags=0,
        )
    elif (category, parameter) == (6, 0):
        unrecognized = ~np.isin(values, (-3, 0, 1, 3, 6, 7, 10, 91, 96))
        result.update(
            quantized_255=int(np.count_nonzero((values == -3) | unrecognized)),
            unknown_flags=int(np.count_nonzero(unrecognized)),
        )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scratch", type=Path)
    for fixture in sorted(parser.parse_args().scratch.glob("*.grib2")):
        print(json.dumps(field(fixture), sort_keys=True))
