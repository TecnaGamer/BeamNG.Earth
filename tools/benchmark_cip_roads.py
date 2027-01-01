"""Measure road publication on identical WorldLab inputs without launching the server.

Each recorded road file is staged once then published. Game slot aliases, the
mesh builder, cache storage and verification are outside this measurement.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
from statistics import median
import sys
import tempfile
from unittest import mock

from benchmark_cip_store import measure

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import blockworker  # noqa: E402
import staging  # noqa: E402


def records(capture):
    blobs = {}
    with (capture / "messages.jsonl").open(encoding="utf-8") as stream:
        for line in stream:
            record = json.loads(line)
            kind = record["m"]["type"]
            if kind not in ("roads_tile", "roads_skin") or record["d"] != "in":
                continue
            files = []
            for path, key in (record.get("f") or {}).items():
                name = Path(path).name
                if not re.fullmatch(r"r[gs]_[a-zA-Z0-9_-]+\.(?:json|cdae)", name):
                    continue
                if not key or not re.fullmatch(r"[a-f0-9]{64}\.(?:json|cdae)", key):
                    raise ValueError(f"missing or invalid blob for {name}")
                if key not in blobs:
                    data = (capture / "blobs" / key).read_bytes()
                    if hashlib.sha256(data).hexdigest() != key[:64]:
                        raise ValueError(f"damaged blob for {name}")
                    blobs[key] = data
                files.append((name, blobs[key]))
            if files:
                yield kind, sorted(files, key=lambda pair: pair[0].endswith(".json"))


def replay(folder, deliveries):
    scratch = folder / "scratch"
    out = folder / "BeamNG.drive" / "current" / "temp" / "beamngEarth" / "s1"
    out.mkdir(parents=True)
    scratch.mkdir()
    totals = {}

    def publish(files):
        for name, data in files:
            src = str(scratch / name)
            blockworker._write_bytes(src, data)
            blockworker._publish_road_file(str(out / name), data, src)

    for kind, files in deliveries:
        row = totals.setdefault(kind, {})
        for k, v in measure(lambda: publish(files)).items():
            row[k] = row.get(k, 0) + v
        for name, data in files:
            if (out / name).read_bytes() != data:
                raise ValueError(f"output differs for {name}")
            (scratch / name).unlink(missing_ok=True)
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("--runs", type=int, default=5)
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be positive")
    deliveries = list(records(args.capture))
    if not deliveries:
        parser.error("no recorded road files")
    summary = {}
    for i in range(args.runs):
        for reuse in (False, True) if i % 2 == 0 else (True, False):
            with tempfile.TemporaryDirectory() as tmp, mock.patch.object(staging, "REUSE", reuse):
                result = replay(Path(tmp), deliveries)
                for kind, row in result.items():
                    summary.setdefault(f"{kind}-{int(reuse)}", []).append(row)
    medians = {k: {m: round(median(r[m] for r in rows), 3) for m in rows[0]} for k, rows in summary.items()}
    print(json.dumps(dict(runs=args.runs, verified=True, deliveries=len(deliveries),
                          files=sum(len(f) for _, f in deliveries), medians=medians), indent=2))


if __name__ == "__main__":
    main()
