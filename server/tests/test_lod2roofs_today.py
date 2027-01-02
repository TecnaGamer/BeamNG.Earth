"""The measured roofs of countries whose new shards (lod2roofs.BUILD_REV) are not switched on: exactly what the code
before PRs #1577 and #1578 read, kept, asked for and drew. The digests below were made by that code (dev b122d9cae,
2026-12-27) running this very file, with every Country.rev 1 (Germany's too, which reads r3 since 2027-01: set back to 1
here); a change of them is a change of the roofs of the countries still on rev 1.
ROOFS moved on purpose on 2027-01-01 (cf76ef24 before): of the 812 entries the 85 with a measured rise but no shape
(roof_survey) and the 15 flat roofs of several levels (LEVELS_M) changed, none else."""
import hashlib
import io
import json
import os
import random
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.environ.get("BNGE_TEST_SERVER") or os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import buildings as bld  # noqa: E402
import geodesy  # noqa: E402
import lod2roofs as lr  # noqa: E402
import netfetch  # noqa: E402
import pagesdata  # noqa: E402

# (Munich, Zurich, Tallinn, Vienna, Basel where two countries' shards meet; and Paris, outside every box)
PLACES = {"muc": (48.137, 11.575), "zrh": (47.376, 8.541), "tll": (59.437, 24.753), "vie": (48.208, 16.372),
          "bsl": (47.561, 7.592), "par": (48.857, 2.352)}
CODES = [0, 1000, 2100, 2200, 3100, 3100, 3100, 3200, 3300, 3400, 3500, 3700, 3900, 4000, 5000, 9999]
ROOFS = "ee8a6a13da70a468d41e8e03f379a205820e09546d31dd30a6b608079b152e84"
REQUESTS = "26a57d7e0e80b30b2e48d5c56f4d1d3201409b6a7ed22ca0ad9119d1d5ccc46d"


class Site:
    """Today's site: each country's folder with a manifest and shards without a ridge; Germany's shard at Basel is a 404."""

    def __init__(self, bodies):
        self.bodies, self.urls = bodies, []

    def get(self, url, kind="demand", **_):
        rel = url.split("/BeamNG.Earth-data/")[-1]
        self.urls.append(rel)
        if rel not in self.bodies:
            raise netfetch.NotFound(url)
        return type("Body", (), {"body": self.bodies[rel], "headers": {}})()


def shard(rows):
    a = np.array(rows, np.float64)
    buf = io.BytesIO()
    np.savez_compressed(buf, lat=np.round(a[:, 0] * 1e6).astype(np.int32), lon=np.round(a[:, 1] * 1e6).astype(np.int32),
                        code=a[:, 2].astype(np.int16), height=a[:, 3].astype(np.uint16), roof=a[:, 4].astype(np.uint16))
    return buf.getvalue()


def site():
    """Records on a 25 m grid round every place, in no order, with many equal heights (a terrace's) in one footprint."""
    rnd = random.Random(1577)
    bodies = {}
    for folder in ("lod2", "lod2-ch", "lod2-ee", "lod2-wien"):
        bodies[f"{folder}/manifest.json"] = b'{"built": "2026-10-20"}'
        by = {}
        for lat, lon in PLACES.values():
            for i in range(500):
                la = lat + (rnd.randrange(-8, 9) * 25 + rnd.uniform(-9, 9)) / 111000.0
                lo = lon + (rnd.randrange(-8, 9) * 25 + rnd.uniform(-9, 9)) / 73000.0
                by.setdefault(lr.tile_of(la, lo), []).append(
                    (la, lo, rnd.choice(CODES), rnd.choice((60, 90, 90, 90, 121)), rnd.choice((0, 25, 31, 48))))
        for (x, y), rows in by.items():
            bodies[f"{folder}/{x}/{y}.npz"] = shard(rows)
    x, y = lr.tile_of(*PLACES["bsl"])
    del bodies[f"lod2/{x}/{y}.npz"]                 # (Basel: Switzerland's shard alone)
    return bodies


def drawn(cache):
    """(what every footprint takes from the records and is drawn as, the site's answers asked for, the files kept)."""
    pagesdata.session_reset()
    f = Site(site())
    src = lr.Source(cache, f)
    out = []
    for name, (lat, lon) in PLACES.items():
        for dlat, dlon in ((0.0, 0.0), (0.002, -0.03)):         # (the same buildings in two anchors' frames)
            frame = geodesy.EnuFrame(lat + dlat, lon + dlon)
            x, y, _ = frame.geodetic_to_enu(np.array([lat]), np.array([lon]), 0.0)
            x, y = float(x[0]), float(y[0])
            rec = src.tile(frame, x - 128.0, y - 128.0, x + 128.0, y + 128.0)
            if rec is None:
                out.append([name, None])
                continue
            for i in range(-4, 5):
                for j in range(-4, 5):
                    hx, hy = (11.0, 7.0) if (i + j) % 2 else (6.5, 12.0)
                    e = np.array([-hx, hx, hx, -hx, -hx]) + x + 25.0 * i
                    n = np.array([-hy, -hy, hy, hy, -hy]) + y + 25.0 * j
                    at = {"class": "house", "roof_shape": None, "height": 7.5 if i % 3 == 0 else None,
                          "height_src": "Microsoft ML Buildings" if j % 2 else None, "seed_id": f"{name}{i}{j}"}
                    at = rec.fill(at, e, n)
                    spec = bld.plan(np.stack([e - x, n - y], 1)[:-1], dict(at), lat=lat, lon=lon)
                    out.append([name, i, j, {k: v if v is None or isinstance(v, str) else round(float(v), 4)
                                             for k, v in sorted(at.items())},
                                None if spec is None else [str(spec.roof), bool(spec.across), round(float(spec.height), 4)]])
    kept = sorted(os.path.relpath(os.path.join(dp, n), cache).replace(os.sep, "/")
                  for dp, _, ns in os.walk(cache) for n in ns if n.endswith(".npz"))
    return out, f.urls, kept


def digest(v):
    return hashlib.sha256(json.dumps(v, sort_keys=True).encode()).hexdigest()


class TodayTest(unittest.TestCase):
    def test_roofs_requests_and_files_are_todays(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(
                lr, "SOURCES", tuple(c._replace(rev=1) for c in lr.SOURCES)):
            out, urls, kept = drawn(d)
        got = [o for o in out if o[1] is not None and (o[3].get("roof_shape") or o[3]["height"] != 7.5)]
        self.assertGreater(len(got), 500)           # (the scene has roofs to compare)
        self.assertEqual((digest(out), digest([urls, kept])), (ROOFS, REQUESTS))


if __name__ == "__main__":
    unittest.main()
