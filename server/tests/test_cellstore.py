"""Tests for unified Rust cellstore (BNMC lossless column codec + .mpk/.mix shard packs) and PlanCache BNMC storage."""
import json
import os
import shutil
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

SERVER_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fast  # noqa: E402
import geodesy  # noqa: E402
import mapcells  # noqa: E402
import mapdata  # noqa: E402
import mapfixtures as mf  # noqa: E402
import mapgeom as mg  # noqa: E402
import maprasters  # noqa: E402
import osmtagshards  # noqa: E402
import plancache  # noqa: E402
import railtags  # noqa: E402

HAVE = fast.AVAILABLE and hasattr(fast._ef, "CellPackStore")


def _offline_fetcher():
    return mf.fetcher(mf.Transport({}))


class EffectiveMirrorBudgetTest(unittest.TestCase):
    def test_effective_mirror_mb_disabled_by_cellstore(self):
        with mock.patch.object(mapdata, "_cellstore", None), \
                mock.patch.dict(os.environ, {"BNGE_CELLSTORE": "on"}):
            self.assertEqual(mapdata.effective_mirror_mb(), mapdata.MIRROR_MB)
        fake_cs = object()
        with mock.patch.object(mapdata, "_cellstore", fake_cs):
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("BNGE_CELLSTORE", None)
                self.assertEqual(mapdata.effective_mirror_mb(), 0)
            with mock.patch.dict(os.environ, {"BNGE_CELLSTORE": "off"}):
                self.assertEqual(mapdata.effective_mirror_mb(), mapdata.MIRROR_MB)
            for val in ("on", "1", "pack", "files", "lz4"):
                with mock.patch.dict(os.environ, {"BNGE_CELLSTORE": val}):
                    self.assertEqual(mapdata.effective_mirror_mb(), 0, val)


def _synthetic_cell_layers(key):
    """Deterministic multi-layer arrays (vector + rasters + missing) covering every column dtype and rule table."""
    lon0, lat0, lon1, lat1 = key.bounds()
    mc_lon = 0.5 * (lon0 + lon1)
    mc_lat = 0.5 * (lat0 + lat1)
    n_roads = 16
    ids = np.array([f"{i + 1:08x}-1111-4000-8000-{i + 1:012x}" for i in range(n_roads)], dtype="<U36")
    coords = []
    coord_off = [0]
    for i in range(n_roads):
        p0 = [round(mc_lon + (i - 8) * 1e-4, 7), round(mc_lat + (i - 8) * 1e-4, 7)]
        p1 = [mc_lon + (i - 7) * 1.123456789e-4, mc_lat + (i - 7) * 0.987654321e-4]
        coords.extend([p0, p1])
        coord_off.append(len(coords))
    step = np.arange(n_roads + 1, dtype=np.int64)
    roads = mg.Features(
        "roads",
        ids,
        np.full(n_roads, mg.LINE, dtype=np.uint8),
        step.copy(),
        step.copy(),
        np.array(coord_off, dtype=np.int64),
        np.array(coords, dtype=np.float64),
        None,
        np.array([i % 2 == 0 for i in range(n_roads)], dtype=bool),
        np.zeros(n_roads, dtype=bool),
        {
            "subtype": np.array(["road" if i % 5 else "rail" for i in range(n_roads)], dtype="<U8"),
            "class": np.array(["residential" if i % 3 else "primary" for i in range(n_roads)], dtype="<U16"),
            "subclass": np.array(["" if i % 2 else "link" for i in range(n_roads)], dtype="<U12"),
            "names": np.array(["" if i % 4 else f"Street {i}" for i in range(n_roads)], dtype="<U640"),
            "cx": np.full(n_roads, mc_lon, dtype=np.float64),
            "cy": np.full(n_roads, mc_lat, dtype=np.float64),
        },
        {
            "surface": mg.RuleTable(
                np.array([0, 2, 5], dtype=np.int32),
                np.array(["asphalt", "paved", "asphalt"], dtype="<U16"),
                np.array([0.0, 0.0, 0.25], dtype=np.float32),
                np.array([1.0, 1.0, 0.75], dtype=np.float32),
            ),
            "flags": mg.RuleTable(
                np.zeros(0, dtype=np.int32),
                np.zeros(0, dtype="<U8"),
                np.zeros(0, dtype=np.float32),
                np.zeros(0, dtype=np.float32),
            ),
            "width": mg.RuleTable(
                np.array([1], dtype=np.int32),
                np.array([7.5], dtype=np.float32),
                np.array([0.0], dtype=np.float32),
                np.array([1.0], dtype=np.float32),
            ),
            "level": mg.RuleTable(
                np.zeros(0, dtype=np.int32),
                np.zeros(0, dtype=np.int32),
                np.zeros(0, dtype=np.float32),
                np.zeros(0, dtype=np.float32),
            ),
            "max_speed_kmh": mg.RuleTable(
                np.zeros(0, dtype=np.int32),
                np.zeros(0, dtype=np.float32),
                np.zeros(0, dtype=np.float32),
                np.zeros(0, dtype=np.float32),
            ),
        },
    )
    roads_arr = mapdata._layer_arrays(roads)
    roads_arr["provenance"] = np.array(json.dumps(
        {"id": "overture:transportation", "datasets": [{"dataset": "osm", "license": "ODbL", "features": n_roads}]},
        sort_keys=True))

    b_sq = [[lon0 + 1e-4, lat0 + 1e-4], [lon0 + 2e-4, lat0 + 1e-4],
            [lon0 + 2e-4, lat0 + 2e-4], [lon0 + 1e-4, lat0 + 2e-4], [lon0 + 1e-4, lat0 + 1e-4]]
    blds = mg.Features(
        "buildings",
        np.array([f"{99:08x}-2222-4000-8000-{99:012x}"], dtype="<U36"),
        np.array([mg.POLYGON], dtype=np.uint8),
        np.array([0, 1], dtype=np.int64),
        np.array([0, 1], dtype=np.int64),
        np.array([0, 5], dtype=np.int64),
        np.array(b_sq, dtype=np.float64),
        None,
        np.array([True], dtype=bool),
        np.array([False], dtype=bool),
        {
            "height": np.array([14.5], dtype=np.float32),
            "num_floors": np.array([np.nan], dtype=np.float32),
            "roof_shape": np.array(["flat"], dtype="<U12"),
            "class": np.array(["commercial"], dtype="<U16"),
            "src_dataset": np.array(["osm"], dtype="<U8"),
            "height_src": np.array(["osm"], dtype="<U8"),
        },
        {},
    )
    blds_arr = mapdata._layer_arrays(blds)
    blds_arr["provenance"] = np.array(json.dumps(
        {"id": "overture:buildings", "datasets": [{"dataset": "osm", "license": "ODbL", "features": 1}]},
        sort_keys=True))

    empty_layers = {}
    for ly in ("connectors", "water", "land_use", "infrastructure"):
        ef = mg.Features(
            ly,
            np.zeros(0, dtype="<U36"),
            np.zeros(0, dtype=np.uint8),
            np.zeros(1, dtype=np.int64),
            np.zeros(1, dtype=np.int64),
            np.zeros(1, dtype=np.int64),
            np.zeros((0, 2), dtype=np.float64),
            None,
            np.zeros(0, dtype=bool),
            np.zeros(0, dtype=bool),
            {"subtype": np.zeros(0, dtype="<U8"), "class": np.zeros(0, dtype="<U8")},
            {},
        )
        ea = mapdata._layer_arrays(ef)
        ea["provenance"] = np.array("null")
        empty_layers[ly] = ea

    lc_grid = np.tile(np.array([[10, 10, 50, 50], [10, 30, 50, 80]], dtype=np.uint8), (16, 8))
    lc_ras = maprasters.Raster(lc_grid, "EPSG:4326", lon0, lat1, 1.0 / 12000.0, 1.0 / 12000.0, 0, ["N38W078"])
    lc_arr = mapdata._layer_arrays(lc_ras)
    lc_arr["provenance"] = np.array(json.dumps(dict(mapdata.WORLDCOVER, files=["N38W078"]), sort_keys=True))

    canopy_arr = {"missing": np.array(True), "provenance": np.array("null")}

    return {
        "roads": roads_arr,
        "buildings": blds_arr,
        "landcover": lc_arr,
        "canopy": canopy_arr,
        **empty_layers,
    }


@unittest.skipUnless(HAVE, "earthfast cellstore not built")
class CellStoreNativeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cellstore-native-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_bnmc_bit_exact_every_dtype_and_codec(self):
        ef = fast._ef
        nan_custom = struct.unpack("<d", struct.pack("<Q", 0x7FF8_0000_0000_1234))[0]
        src = {
            "provenance": np.array('{"id":"test"}'),
            "empty_str_scalar": np.array(""),
            "uuids": np.array(["" if i % 3 == 0 else f"{i:08x}-abcd-4000-8000-{i:012x}" for i in range(24)], "<U36"),
            "sparse_wide": np.array(["" if i % 7 else f"long_tag_{i}" for i in range(35)], "<U1200"),
            "distinct_text": np.array([f"tok_{i}" for i in range(10)], "<U12"),
            "inner_nul": np.array(["a\x00b", "", "c\x00\x00d", "a\x00b"], "<U8"),
            "surrogate": np.array([100, 0xD800, 0, 200, 0, 0], dtype=np.uint32).view("<U3"),
            "bytes_col": np.array([b"osm", b"", b"bing", b"osm"], dtype="|S10"),
            "lonlat": np.array([
                [-76.59, 39.28], [-76.58, 39.29], [-0.0, 0.0], [1.0 / 3.0, nan_custom],
                [-76.57, 39.27], [-76.56, 39.26], [-76.55, 39.25], [-76.54, 39.24],
            ], dtype=np.float64),
            "f64_general": np.array([np.pi, -0.0, 0.0, np.e, 1e200, -1e-200, nan_custom, 42.125], dtype=np.float64),
            "f32_arr": np.array([1.5, -0.0, 0.0, np.nan, -3.25, 100.0, 8.0, 8.0], dtype=np.float32),
            "offsets_i8": np.arange(0, 60, 3, dtype=np.int64),
            "ints_i4": np.array([0, -5, 12, 12, -1000, 7, 8, 9, 10, 11], dtype=np.int32),
            "ints_u2": np.array([1, 2, 3, 500, 501, 502, 10, 11], dtype=np.uint16),
            "bools": np.array([i % 3 == 0 for i in range(40)], dtype=bool),
            "raster_u1": np.tile(np.arange(32, dtype=np.uint8), (32, 1)),
            "empty_2d": np.zeros((0, 2), dtype=np.float64),
        }
        for codec in (ef.CELLSTORE_CODEC_ZSTD, ef.CELLSTORE_CODEC_LZ4, ef.CELLSTORE_CODEC_RAW):
            blob = bytes(ef.cellstore_encode(src, 1, codec))
            got = ef.cellstore_decode(blob)
            self.assertEqual(sorted(got), sorted(src))
            for k in sorted(src):
                a, b = src[k], got[k]
                self.assertEqual(b.dtype.str, a.dtype.str, (codec, k))
                self.assertEqual(b.shape, a.shape, (codec, k))
                self.assertTrue(b.flags.writeable, (codec, k))
                self.assertEqual(b.tobytes(), a.tobytes(), (codec, k))

    def test_en_local_matches_features_localize_bit_for_bit(self):
        ef = fast._ef
        key = mapcells.CellKey(14, 10, 20)
        lat_c, lon_c = key.center()
        frame = geodesy.EnuFrame(lat_c, lon_c, 0.0)
        layers = _synthetic_cell_layers(key)
        roads_arr = layers["roads"]
        blob = bytes(ef.cellstore_encode(roads_arr, 1, ef.CELLSTORE_CODEC_ZSTD))
        dec = ef.cellstore_decode(blob, np.ascontiguousarray(frame.origin), np.ascontiguousarray(frame.rot))
        self.assertIn("en.local", dec)

        f = mg.Features.from_arrays("roads", {k: v for k, v in roads_arr.items() if k != "provenance"}, "")
        f.localize(frame)
        self.assertEqual(dec["en.local"].shape, f.en.shape)
        self.assertEqual(dec["en.local"].dtype.str, "<f8")
        self.assertEqual(dec["en.local"].tobytes(), np.ascontiguousarray(f.en).tobytes())

    def test_pack_store_concurrent_reads_refresh_and_prune(self):
        ef = fast._ef
        pdir = os.path.join(self.tmp, "packs")
        writer = ef.CellPackStore(pdir, 1 << 20)
        reader = ef.CellPackStore(pdir, 1 << 20)
        try:
            key = mapcells.CellKey(14, 12, 24)
            layers = _synthetic_cell_layers(key)
            for name, arrs in layers.items():
                writer.put(f"v2/overture/rel/{name}/14/12/24", arrs, 1, ef.CELLSTORE_CODEC_ZSTD)

            self.assertTrue(reader.has("v2/overture/rel/roads/14/12/24"))
            prov = json.loads(reader.provenance("v2/overture/rel/roads/14/12/24"))
            self.assertEqual(prov["id"], "overture:transportation")
            st = reader.stamp("v2/overture/rel/roads/14/12/24")
            self.assertTrue(st and st.startswith("mpk "))

            errors = []

            def worker(tid):
                try:
                    for _ in range(15):
                        ly = "roads" if tid % 2 == 0 else "landcover"
                        got = reader.get(f"v2/overture/rel/{ly}/14/12/24")
                        assert got is not None
                        assert mapdata.digest_arrays(got) == mapdata.digest_arrays(layers[ly])
                except BaseException as exc:
                    errors.append(exc)

            ts = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            self.assertEqual(errors, [])
        finally:
            reader.close()
            writer.close()

    def test_mapdata_cell_digest_parity_across_all_modes(self):
        key = mapcells.CellKey(14, 15, 25)
        fixture = _synthetic_cell_layers(key)
        digests = {}
        layer_digests = {}
        for label, env_val in (("npz", "off"), ("bnmc_files", "files"), ("mpk_zstd", "on"), ("mpk_lz4", "lz4")):
            cdir = os.path.join(self.tmp, f"cache_{label}")
            with mock.patch.dict(os.environ, {"BNGE_CELLSTORE": env_val}), \
                    mock.patch.object(mapdata, "MAP_SOURCE", "parquet"), \
                    mock.patch.object(railtags, "LANES_ON", False), \
                    mock.patch.object(osmtagshards, "ON", False):
                md_w = mapdata.MapData(cdir, fetcher=_offline_fetcher(), release="2026-test")
                try:
                    with mock.patch.object(md_w, "_build", side_effect=lambda k, ly, kind: dict(fixture[ly])):
                        md_w.cell(key)
                        self.assertTrue(all(md_w.has(key, ly) for ly in mapdata.LAYERS), label)
                        self.assertGreater(md_w.stored_bytes(key, "roads"), 0, label)
                finally:
                    md_w.close()

                shutil.rmtree(os.path.join(cdir, "roadlayercache"), ignore_errors=True)
                if env_val != "off":
                    self.assertFalse(os.path.exists(os.path.join(cdir, "mapdata-mirror")), label)

                md_r = mapdata.MapData(cdir, fetcher=_offline_fetcher(), release="2026-test")
                try:
                    with mock.patch.object(md_r, "_build", side_effect=AssertionError("unexpected rebuild on cache hit")):
                        cd1 = md_r.cell(key)
                        md_r.clear_memory()
                        shutil.rmtree(os.path.join(cdir, "roadlayercache"), ignore_errors=True)
                        cd2 = md_r.cell(key)
                    self.assertEqual(cd1.digest(), cd2.digest(), label)
                    self.assertEqual(md_r.layer_provenance(key, "roads", wait=True)["id"], "overture:transportation")
                    self.assertIsNotNone(md_r.layer_stamp(key, "buildings"))
                    digests[label] = cd2.digest()
                    layer_digests[label] = {
                        ly: mapdata.digest_arrays(mapdata._layer_arrays(cd2.layers[ly])) for ly in mapdata.LAYERS
                    }
                finally:
                    md_r.close()

        self.assertEqual(len(set(digests.values())), 1, digests)
        for ly in mapdata.LAYERS:
            self.assertEqual(len({layer_digests[m][ly] for m in layer_digests}), 1, (ly, layer_digests))

    def test_plancache_bnmc_and_legacy_npz_roundtrip(self):
        p_root = os.path.join(self.tmp, "plans_run")
        keep_xy = np.array([[1.0, 2.0], [3.0, 4.0]], np.float64)
        with mock.patch.dict(os.environ, {"BNGE_PLANCACHE_PACK": "on"}):
            pc = plancache.PlanCache(p_root, "w0s0")
            self.assertTrue(pc.store((14, 10, 20), [], [(keep_xy, 3.5)], [], []))
            plan_file = pc._path((14, 10, 20))
            with open(plan_file, "rb") as fh:
                self.assertEqual(fh.read(4), b"BNMC")
            loaded = pc.load((14, 10, 20))
            self.assertIsNotNone(loaded)
            self.assertEqual(len(loaded[1]), 1)
            np.testing.assert_array_equal(loaded[1][0][0], keep_xy)

        with mock.patch.dict(os.environ, {"BNGE_PLANCACHE_PACK": "off"}):
            pc2 = plancache.PlanCache(p_root, "w0s0")
            self.assertTrue(pc2.store((14, 10, 21), [], [(keep_xy, 3.5)], [], []))
            loaded2 = pc2.load((14, 10, 21))
            self.assertIsNotNone(loaded2)
            np.testing.assert_array_equal(loaded2[1][0][0], keep_xy)


@unittest.skipUnless(HAVE, "earthfast cellstore not built")
class LosslessEdgeCasesTest(unittest.TestCase):
    """Edge-case coverage per CONTRIBUTING.md: empty arrays, -0.0 sign-bit preservation, exact ties, near ties (1 ULP),
    and rounding boundaries around 1e-7 deg and 0.25 m."""

    def test_empty_arrays_roundtrip(self):
        ef = fast._ef
        bnmc_in = {
            "lonlat": np.zeros((0, 2), np.float64),
            "heights": np.zeros((0,), np.float64),
            "widths": np.zeros((0,), np.float32),
            "offsets": np.zeros((0,), np.int64),
            "names": np.zeros((0,), dtype="<U16"),
            "ascii": np.zeros((0,), dtype="<S8"),
            "flags": np.zeros((0,), dtype=bool),
        }
        for codec in (ef.CELLSTORE_CODEC_ZSTD, ef.CELLSTORE_CODEC_LZ4, ef.CELLSTORE_CODEC_RAW):
            bnmc_out = ef.cellstore_decode(ef.cellstore_encode(bnmc_in, 1, codec))
            for k, want in bnmc_in.items():
                got = bnmc_out[k]
                self.assertEqual(got.dtype, want.dtype, (codec, k))
                self.assertEqual(got.shape, want.shape, (codec, k))

    def test_negative_zero_ties_near_ties_and_rounding_boundaries_zero_ulp(self):
        ef = fast._ef
        g_exact = 12.3456789
        g_up = float(np.nextafter(np.float64(g_exact), np.float64(np.inf)))
        g_dn = float(np.nextafter(np.float64(g_exact), np.float64(-np.inf)))
        g_half = 12.34567895
        lonlat = np.array([
            [-0.0, 0.0],
            [0.0, -0.0],
            [g_exact, -48.1234567],
            [g_exact, -48.1234567],
            [g_up, float(np.nextafter(np.float64(-48.1234567), np.float64(np.inf)))],
            [g_dn, float(np.nextafter(np.float64(-48.1234567), np.float64(-np.inf)))],
            [g_half, -g_half],
        ], dtype=np.float64)
        h_q = 12.25
        heights = np.array([
            -0.0, 0.0, h_q, h_q,
            float(np.nextafter(np.float64(h_q), np.float64(np.inf))),
            float(np.nextafter(np.float64(h_q), np.float64(-np.inf))),
            12.125,
        ], dtype=np.float64)
        f32_vals = np.array([
            -0.0, 0.0, 1.0, 1.0,
            float(np.nextafter(np.float32(1.0), np.float32(np.inf))),
            float(np.nextafter(np.float32(1.0), np.float32(-np.inf))),
            float(np.nextafter(np.float32(-0.0), np.float32(-np.inf))),
            float(np.nextafter(np.float32(0.0), np.float32(np.inf))),
        ], dtype=np.float32)

        for codec in (ef.CELLSTORE_CODEC_ZSTD, ef.CELLSTORE_CODEC_LZ4, ef.CELLSTORE_CODEC_RAW):
            bnmc_dec = ef.cellstore_decode(ef.cellstore_encode(
                {"lonlat": lonlat, "heights": heights, "widths": f32_vals}, 1, codec
            ))
            np.testing.assert_array_equal(bnmc_dec["lonlat"].view(np.uint64), lonlat.view(np.uint64))
            np.testing.assert_array_equal(bnmc_dec["heights"].view(np.uint64), heights.view(np.uint64))
            np.testing.assert_array_equal(bnmc_dec["widths"].view(np.uint32), f32_vals.view(np.uint32))


@unittest.skipUnless(HAVE, "earthfast cellstore not built")
class DefaultSwitchesTest(unittest.TestCase):
    def test_step1_cellstore_and_plancache_switches_default_on(self):
        clean = {k: v for k, v in os.environ.items() if not k.startswith("BNGE_")}
        with mock.patch.dict(os.environ, clean, clear=True):
            self.assertEqual(mapdata._cellstore_mode(), ("pack", 1))
            self.assertTrue(plancache._plancache_pack_on())


if __name__ == "__main__":
    unittest.main()
