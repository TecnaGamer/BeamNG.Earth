"""Time one offline world entry using the server's synthetic elevation fixture.

Run in a fresh process for each sample, alternating the two builds on one
otherwise idle machine. Compare tile counts and digests before timings.
The interval covers the connected client's first prepare_anchor through
the first complete far set. No game, GUI, imagery, live provider or launcher.
Peak RSS includes imports, the server and the local test client.
"""
import hashlib
import json
import os
from pathlib import Path
import sys
import time


def peak_kib():
    if sys.platform.startswith("linux"):
        import resource
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return None


def sample():
    root = Path(__file__).resolve().parents[2] / "server"
    sys.path[:0] = [str(root / "tests"), str(root)]
    from test_server import FarState, LAT, LON, ServerHarness, ff, protocol

    case = ServerHarness()
    case.setUp()
    try:
        case.hello()
        far = FarState()
        start = time.monotonic_ns()
        cpu = time.process_time_ns()
        anchor = case.prepare_anchor(1, LAT, LON)
        ready = time.monotonic_ns()
        aid = anchor["anchorId"]
        case.pose(aid, 0, 0)
        case.c.send({"type": "commit_anchor", "anchorId": aid})
        case.c.send({"type": "commit_terrain", "anchorId": aid, "cx": 0, "cy": 0})
        case.pose(aid, 0, 0)
        done, seen = case.stream_until_done(far, aid)
        elapsed = time.monotonic_ns() - start
        used = time.process_time_ns() - cpu
        peak = peak_kib()

        # File verification is outside the timing interval.
        want, _ = ff.select(0.0, 0.0, [ff.Block(0.0, 0.0, case.block).bbox])
        case.assertEqual(far.keys(aid), set(want))
        case.assertEqual(done["count"], len(want))
        case.assertFalse(far.held)
        case.check_tile_msgs(seen, aid)
        tiles = [m for m in seen if m["type"] == "far_tile"]
        case.assertEqual(len(tiles), len(want))
        digest = hashlib.sha256()
        for name in ["heightmap", "ter"]:
            digest.update(hashlib.sha256(Path(case.fs(anchor["terrain"][name])).read_bytes()).digest())
        for m in sorted(tiles, key=lambda t: t["key"]):
            digest.update(m["key"].encode())
            digest.update(hashlib.sha256(Path(case.fs(m["shape"])).read_bytes()).digest())
        return {"anchor_ms": (ready - start) / 1e6, "complete_ms": elapsed / 1e6,
                "cpu_ms": used / 1e6, "peak_kib": peak, "tiles": len(tiles),
                "rust_host": protocol.HOST, "sha256": digest.hexdigest()}
    finally:
        case.tearDown()


if __name__ == "__main__":
    os.environ["BNGE_GPU"] = "0"
    print(json.dumps(sample(), sort_keys=True))
