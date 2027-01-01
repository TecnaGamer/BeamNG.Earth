"""cip.py / earthfast cip.rs / tools/build_cip.py: architecture v2's compact per-cell inputs. The codec gives every
array back bit for bit (dtype, shape, bytes, order: unicode with inner NULs and UUID columns, coordinates off the 1e-7
grid and on the cell's edges, float32-exact doubles, offsets, bools, 0-d records, empty arrays) and blobs as they are;
cells are deterministic bytes; a build's archive is read from a folder through the BNWT container; a build made by
other code is refused; MapData takes a layer's cell file from its CIP cell (the same arrays the sources gave) and falls
back to the sources for a cell or a section the build lacks; a weekly shard's cell slice joins exactly as the shard."""
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cip  # noqa: E402
import fast  # noqa: E402
import mapcells  # noqa: E402
import mapgeom as mg  # noqa: E402
import railtags  # noqa: E402

HAVE = getattr(fast._ef, "VERSION", 0) >= cip.NATIVE
KEY = mapcells.CellKey(14, 4705, 6244)


def sample_arrays(key=KEY):
    lon0, lat0, lon1, lat1 = key.bounds()
    ll = np.array([[lon0, lat0], [-76.5934567, 39.2834567], [1.0 / 3.0, lat1], [lon1, 39.28]], np.float64)
    return {
        "ids": mg.text_column(["0a1b2c3d-0000-4000-8000-00000000000a", "", "x\x00y", "ünï"]),
        "kind": np.array([1, 2, 3, 2], np.uint8),
        "part_off": np.arange(5, dtype=np.int64),
        "lonlat": ll,
        "own": np.array([True, False, True, True]),
        "attr.cx": np.array([0.1, np.nan, -0.0, 1e300]),
        "attr.width": np.array([3.5, 7.0, 0.25, 2.0]),
        "attr.f4": np.array([0.1, 2.0, np.nan, 1.0], np.float32),
        "attr.neg": np.array([-5, 7, -1, 2 ** 40], np.int64),
        "rule.connectors.value": mg.text_column(["0a1b2c3d-0000-4000-8000-00000000000a"] * 3 + [""]),
        "grid": np.arange(12, dtype=np.uint8).reshape(3, 4),
        "empty": np.zeros(0, np.int32),
        "provenance": np.array(json.dumps({"a": 1})),
    }


@unittest.skipUnless(HAVE, "needs earthfast with cip")
class Codec(unittest.TestCase):
    def test_round_trip_bit_identical(self):
        a = sample_arrays()
        cell = cip.encode_cell(KEY, {"m:roads.9": a, "z:lidar.gaps": b"[]", "f:osmfuel": b'[{"id": 1}]'})
        back = cip.decode_cell(KEY, cell)
        self.assertEqual(set(back), {"m:roads.9", "z:lidar.gaps", "f:osmfuel"})
        self.assertEqual(list(back["m:roads.9"]), list(a))
        for k, v in a.items():
            w = back["m:roads.9"][k]
            self.assertEqual((v.dtype, v.shape), (w.dtype, w.shape), k)
            self.assertEqual(v.tobytes(), w.tobytes(), k)
        self.assertEqual(back["z:lidar.gaps"], b"[]")
        only = cip.decode_cell(KEY, cell, ["f:osmfuel"])
        self.assertEqual(list(only), ["f:osmfuel"])

    def test_context_codings(self):
        """Connector references coded against the cell's connectors (which come first), bbox centres made again from
        the geometry: both give the arrays back exactly, also when the roads alone are decoded."""
        lon0, lat0, lon1, lat1 = KEY.bounds()
        ids = [f"{i:08x}-0000-4000-8000-{i:012x}" for i in range(1, 6)]
        conn = {"ids": mg.text_column(ids), "attr.cx": np.array([0.5] * 5)}
        f = mg.build("roads", mg.text_column(ids[:3]), [
            (mg.LINE, [[np.array([[lon0, lat0], [-76.59, 39.284]])]]),
            (mg.LINE, [[np.array([[-76.591, 39.2841], [-76.5912, 39.2849], [-76.59, 39.2843]])]]),
            (mg.POINT, [[np.array([[-76.5901, 39.28456]])]])])
        roads = f.to_arrays("")
        ll, co = roads["lonlat"], roads["coord_off"]
        cx = np.array([(ll[co[i]:co[i + 1], 0].min() + ll[co[i]:co[i + 1], 0].max()) / 2 for i in range(3)])
        cx[1] = 1.25                                        # (an exception)
        roads["attr.cx"] = cx
        roads["rule.connectors.value"] = mg.text_column([ids[0], ids[4], "", "ffffffff-0000-4000-8000-0000000000ff"])
        cell = cip.encode_cell(KEY, {"m:roads.9": roads, "m:connectors": conn})
        for names in (None, ["m:roads.9"]):
            back = cip.decode_cell(KEY, cell, names)["m:roads.9"]
            for k, v in roads.items():
                self.assertEqual(np.asarray(v).tobytes(), back[k].tobytes(), k)
                self.assertEqual(np.asarray(v).dtype, back[k].dtype, k)

    def test_deterministic_and_cell_free(self):
        a = sample_arrays()
        b1 = cip.encode_cell(KEY, {"m:x": a})
        self.assertEqual(b1, cip.encode_cell(KEY, {"m:x": dict(a)}))
        # (a section made of its cell's edges only: the same bytes in another cell)
        other = mapcells.CellKey(14, 4706, 6244)

        def edges(k):
            w, s, e, n = k.bounds()
            return {"lonlat": np.array([[e, s], [e, n], [w, n], [w, s], [e, s]])}
        self.assertEqual(cip.encode_cell(KEY, {"m:water": edges(KEY)}), cip.encode_cell(other, {"m:water": edges(other)}))
        back = cip.decode_cell(other, cip.encode_cell(KEY, {"m:water": edges(KEY)}))
        self.assertEqual(back["m:water"]["lonlat"].tobytes(), edges(other)["lonlat"].tobytes())

    def test_damaged_and_order(self):
        cell = cip.encode_cell(KEY, {"m:places": {"a": np.zeros(3)}, "m:roads.9": {"a": np.ones(2)}})
        self.assertEqual([s[0] for s in cip.cell_sections(cell)], ["m:roads.9", "m:places"])   # (cip.ORDER)
        with self.assertRaises(ValueError):
            cip.decode_cell(KEY, cell[:-5])
        with self.assertRaises(ValueError):
            cip.decode_cell(KEY, b"BNWT" + cell[4:])


def shard():
    ways = {"100": {"lanes": "2", "turn:lanes": "left|through"}, "101": {"lanes": "3"}, "205": {"lanes": "2"},
            "999": {"lanes": "4"}}
    return {"ways": railtags.Ways(ways),
            "nodes": [[1, -76.590, 39.285, {"railway": "level_crossing"}], [2, 10.0, 10.0, {}],
                      [3, -76.5869, 39.2860, {"x": 1}]],
            "rules": railtags.Rules({"priority_road": {"designated": [100, 1, 104], "yes_unposted": [999]},
                                     "zone:maxspeed": {"DE:30": [205]}})}


@unittest.skipUnless(HAVE, "needs earthfast with cip")
class Slices(unittest.TestCase):
    def test_slice_reads_back_as_the_shard_for_its_ids(self):
        sh = shard()
        ids = ["100", "101", "205", "7"]
        sl = json.loads(json.dumps(railtags.cell_slice(sh, KEY, ids)))
        got = railtags.shard_of_slice(sl)
        self.assertIsInstance(got["ways"], railtags.Ways)
        for i in ids:
            self.assertEqual(got["ways"].get(i), sh["ways"].get(i))
        self.assertIsNone(got["ways"].get("999"))
        for c in railtags.RULE_COLUMNS:
            self.assertEqual(got["rules"].get_many(c, ids), sh["rules"].get_many(c, ids))
        lon0, lat0, lon1, lat1 = KEY.bounds()
        want = [nd for nd in sh["nodes"] if lon0 - railtags.PAD <= nd[1] <= lon1 + railtags.PAD
                and lat0 - railtags.PAD <= nd[2] <= lat1 + railtags.PAD]
        self.assertEqual(got["nodes"], want)


@unittest.skipUnless(HAVE, "needs earthfast with cip")
class Archive(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="test_cip_")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _build(self, cells, inputs=None):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "build_bnwt", str(Path(__file__).resolve().parents[2] / "tools" / "build_bnwt.py"))
        bb = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bb)
        release = "2026-10-21.0"
        inputs = inputs or {"code": cip.code_inputs(release), "data": {"rails": "r1", "lanes": "l1"}}
        build = cip.build_id(inputs)
        out = os.path.join(self.tmp, "out", f"cip{cip.FORMAT}", release, build)
        os.makedirs(out)
        meta = {"format": "cip", "version": cip.FORMAT, "release": release, "build": build}
        keys = sorted(cells, key=lambda k: fast._ef.pmt_tile_id(14, k.x, k.y))
        rects = [(k.x, k.y, k.x, k.y) for k in keys]
        pw = bb.PartWriter(out, cip.ARCHIVE, meta, rects, 1 << 20)
        for k in keys:
            pw.add(fast._ef.pmt_tile_id(14, k.x, k.y), cip.encode_cell(k, cells[k]), False)
        parts = pw.finish()
        with open(os.path.join(out, "cells.index.json"), "w") as f:
            json.dump(dict(meta, archive=cip.ARCHIVE, inputs=inputs, coverage=[list(r) for r in rects], parts=parts),
                      f)
        with open(os.path.join(self.tmp, "out", f"cip{cip.FORMAT}", release, "latest.json"), "w") as f:
            json.dump({"build": build}, f)
        return release, build

    def test_reader_from_a_folder(self):
        import netfetch
        a = sample_arrays()
        release, build = self._build({KEY: {"m:roads.9": a, "t:rail": b'{"ways": []}'}})
        r = cip.Reader(os.path.join(self.tmp, "cache", "mapdata", "raw"), netfetch.Fetcher(offline=True), release,
                       base=os.path.join(self.tmp, "out"))
        self.assertEqual(r.data_builds(), {"rails": "r1", "lanes": "l1"})
        self.assertEqual(r.build, build)
        got = cip.layer_arrays(r, KEY, "roads.9")
        self.assertEqual(list(got), list(a))
        self.assertEqual(got["lonlat"].tobytes(), a["lonlat"].tobytes())
        self.assertIsNone(cip.layer_arrays(r, KEY, "places"))                     # (a section it lacks)
        self.assertIsNone(cip.layer_arrays(r, mapcells.CellKey(14, 1, 1), "roads.9"))   # (outside its coverage)
        self.assertEqual(cip.side_json(r, "t:rail", KEY), {"ways": []})

    def _reader(self, cells):
        import netfetch
        release, _ = self._build(cells)
        return cip.Reader(os.path.join(self.tmp, "cache", "mapdata", "raw"), netfetch.Fetcher(offline=True), release,
                          base=os.path.join(self.tmp, "out"))

    def _counted(self, r):
        self.assertEqual(r._dec_bytes, sum(r._dec_sizes.values()))
        self.assertEqual(set(r._dec), set(r._dec_sizes))
        for k, v in r._dec.items():
            self.assertEqual(r._dec_sizes[k], len(v) if isinstance(v, bytes) else sum(a.nbytes for a in v.values()))

    def test_a_section_is_counted_once(self):
        """Four ask for one section, the first caller's decode fails: the others each decode it (no one else is told),
        one is kept and counted once (_dec_bytes grew by the section's size per caller for the life of the process, so
        the cache let sections go early)."""
        import netfetch
        r = self._reader({KEY: {"m:roads.9": sample_arrays(), "t:rail": b"{}"}})
        self.assertIsNotNone(r.names(KEY))
        first_in, waiting, done = threading.Event(), threading.Event(), []
        real, calls = r._cell_bytes, []
        both = threading.Barrier(3)

        def cell_bytes(key, kind):
            calls.append(1)
            if len(calls) == 1:
                first_in.set()
                waiting.wait(20)
                raise netfetch.FetchError("the first caller's")
            both.wait(20)                   # (the three decode at the same time)
            return real(key, kind)

        class Decode(cip._Decode):          # (the first goes on once the three wait)
            n = 0

            def wait(self, timeout=None):
                Decode.n += 1
                if Decode.n == 3:
                    waiting.set()
                return super().wait(timeout)
        with mock.patch.object(r, "_cell_bytes", cell_bytes), mock.patch.object(cip, "_Decode", Decode):
            ts = [threading.Thread(target=lambda: done.append(r.one(KEY, "m:roads.9"))) for _ in range(4)]
            ts[0].start()
            self.assertTrue(first_in.wait(20))
            for t in ts[1:]:
                t.start()
            for t in ts:
                t.join(30)
        self.assertEqual((len(calls), len(done)), (4, 4))
        got = [d for d in done if d is not None]
        self.assertEqual(len(got), 3)
        self.assertTrue(all(d is got[0] for d in got), "the one kept, for all")
        self._counted(r)
        self.assertEqual(len(r._dec), 1)
        self.assertGreater(r._dec_bytes, 0)
        self.assertEqual(r._decoding, {})

    def test_a_waiter_takes_the_section_it_waited_for(self):
        """The section is out of the cache again when the waiter wakes (a small DECODED_MB): it takes the first
        caller's, no second decode."""
        r = self._reader({KEY: {"m:roads.9": sample_arrays()}})
        r.names(KEY)
        inside, waiting, out = threading.Event(), threading.Event(), {}
        real = cip.decode_cell

        def decode(*a):
            inside.set()
            waiting.wait(20)
            return real(*a)

        class Decode(cip._Decode):
            def wait(self, timeout=None):
                waiting.set()
                got = super().wait(timeout)
                r.clear_memory()
                return got
        with mock.patch.object(cip, "decode_cell", side_effect=decode) as dec, mock.patch.object(cip, "_Decode", Decode):
            a = threading.Thread(target=lambda: out.update(a=r.one(KEY, "m:roads.9")))
            a.start()
            self.assertTrue(inside.wait(20))
            b = threading.Thread(target=lambda: out.update(b=r.one(KEY, "m:roads.9")))
            b.start()
            a.join(30)
            b.join(30)
        self.assertEqual(dec.call_count, 1)
        self.assertIsNotNone(out["a"])
        self.assertIs(out["a"], out["b"])
        self._counted(r)

    def test_the_caps(self):
        """DECODED_MB of sections, TILES_MB of the cells' files (never more than the readers' MEM_TILES_MB), the last one
        always kept."""
        import pmtiles
        keys = [mapcells.CellKey(14, 4700 + i, 6244) for i in range(6)]
        r = self._reader({k: {"m:roads.9": sample_arrays(k)} for k in keys})
        self.assertIsNotNone(r.one(keys[0], "m:roads.9"))
        n, b = r._dec_bytes, r._mem_bytes
        with mock.patch.object(cip, "DECODED_MB", 2.5 * n / 1e6), mock.patch.object(cip, "TILES_MB", 3.5 * b / 1e6):
            for k in keys:
                r.one(k, "m:roads.9")
                self._counted(r)
            self.assertEqual([k for k, _n in r._dec], [str(k) for k in keys[-2:]])
            self.assertLessEqual(r._mem_bytes, 3.5 * b)
            self.assertEqual(r._mem_bytes, sum(len(v) for v in r._mem.values()))
            self.assertGreaterEqual(len(r._mem), 2)
        with mock.patch.object(cip, "DECODED_MB", 0), mock.patch.object(pmtiles, "MEM_TILES_MB", 0):
            for k in keys:
                self.assertIsNotNone(r.one(k, "m:roads.9"))
            self.assertEqual((len(r._dec), len(r._mem)), (1, 1))
            self._counted(r)

    def test_clear_memory(self):
        r = self._reader({KEY: {"m:roads.9": sample_arrays(), "t:rail": b'{"ways": []}'}})
        was, rail = cip.layer_arrays(r, KEY, "roads.9"), r.one(KEY, "t:rail")
        self.assertTrue(r._dec and r._mem)
        r.clear_memory()
        self.assertEqual((dict(r._dec), r._dec_sizes, r._dec_bytes, dict(r._mem), r._mem_bytes), ({}, {}, 0, {}, 0))
        got = cip.layer_arrays(r, KEY, "roads.9")
        self.assertEqual(list(got), list(was))
        for k in was:
            self.assertIsNot(got[k], was[k])
            self.assertEqual((got[k].dtype, got[k].shape, got[k].tobytes()),
                             (was[k].dtype, was[k].shape, was[k].tobytes()), k)
        self.assertEqual(r.one(KEY, "t:rail"), rail)
        self._counted(r)

    def test_text_columns_kept_small(self):
        """The TEXT_COLS of a section are TextCols once read, every array of it the same bytes as decoded, none holding on
        to the section's buffer; what the map data and the builder write of them is the array's."""
        import mapdata
        import mapgeom
        n = 400
        tags = np.array(["", "", '{"barrier": "fence"}', '{"note": "%s"}' % ("n" * 300)] * (n // 4))
        arrs = {"ids": np.array([f"{i:08x}" for i in range(n)]), "kind": np.ones(n, np.uint8),
                "lonlat": np.arange(2.0 * n).reshape(n, 2), "empty": np.zeros((0, 2)), "attr.tags": tags,
                "attr.class": np.array(["fence", "bench"] * (n // 2)), "attr.name": np.array(["", "a"] * (n // 2)),
                "provenance": np.array('{"source": "x"}')}
        r = self._reader({KEY: {"m:infrastructure": arrs, "m:water": arrs, "m:roads.9": arrs}})
        got = cip.layer_arrays(r, KEY, "infrastructure")
        self.assertEqual([k for k, v in got.items() if isinstance(v, mapgeom.TextCol)], ["attr.tags"])     # (names: small)
        for layer in ("water", "roads.9"):
            self.assertTrue(all(isinstance(v, np.ndarray) for v in cip.layer_arrays(r, KEY, layer).values()), layer)
        self.assertEqual(list(got), list(arrs))
        for k, v in arrs.items():
            self.assertEqual((got[k].dtype, got[k].shape, np.asarray(got[k]).tobytes()), (v.dtype, v.shape, v.tobytes()), k)
            self.assertFalse(np.asarray(got[k]).flags.writeable, k)
            if k != "attr.tags":
                self.assertIsNone(got[k].base, k)
        self._counted(r)
        self.assertEqual(r._dec_sizes[(str(KEY), "m:infrastructure")], sum(v.nbytes for v in arrs.values()))
        self.assertEqual(mapdata._nbytes(got), mapdata._nbytes(arrs))
        self.assertEqual(cip.arrays_section(got), cip.arrays_section(arrs))
        path = os.path.join(self.tmp, "a.npz")
        mapdata._savez_deflated(path, got, 1)
        with np.load(path, allow_pickle=False) as z:
            self.assertEqual(z["attr.tags"].tobytes(), tags.tobytes())

    def test_the_licence_texts_go_with_the_places(self):
        """build_cip's last step writes the texts the places ask for beside ATTRIBUTION.txt, and only with places; the
        build's id is its inputs' alone and the index names no texts."""
        tools = Path(__file__).resolve().parents[2] / "tools"
        with mock.patch.dict(os.environ), mock.patch.object(sys, "path", [str(tools), *sys.path]):
            import build_bnwt
            import build_cip
        self.assertEqual(len(build_bnwt.PLACES_TEXTS), 3)
        inputs = {"code": cip.code_inputs("R"), "data": {}}
        build = cip.build_id(inputs)
        for layers, texts in ((build_cip.WORLD_LAYERS, build_bnwt.PLACES_TEXTS), (None, build_bnwt.PLACES_TEXTS),
                              (("roads", "landcover"), ())):
            with self.subTest(layers=layers):
                out = os.path.join(tempfile.mkdtemp(dir=self.tmp), build)
                os.makedirs(out)
                index = build_cip.write_index(out, {"format": "cip", "version": cip.FORMAT, "release": "R",
                                                    "build": build}, inputs, [(0, 0, 1, 1)], [], 0, 0, self.tmp, None, layers)
                self.assertEqual(sorted(os.listdir(out)), sorted(["ATTRIBUTION.txt", "cells.index.json", *texts]))
                att = Path(out, "ATTRIBUTION.txt").read_text(encoding="utf-8")
                self.assertEqual("beside this file" in att, bool(texts))
                for n in texts:
                    self.assertEqual(Path(out, n).read_bytes().decode("utf-8"),
                                     (tools.parent / "docs" / "licenses" / n).read_text(encoding="utf-8"))
                    self.assertIn(n, att)
                self.assertEqual(cip.build_id(index["inputs"]), build)
                self.assertEqual(set(index) - {"layers"}, {"format", "version", "release", "build", "archive", "inputs",
                                                           "coverage", "parts", "cells", "contents"})

    def test_a_cell_is_read_alone_when_the_batch_it_was_in_failed(self):
        import netfetch
        a = sample_arrays()
        release, _build = self._build({KEY: {"m:roads.9": a}})
        r = cip.Reader(os.path.join(self.tmp, "cache", "mapdata", "raw"), netfetch.Fetcher(offline=True), release,
                       base=os.path.join(self.tmp, "out"))
        real, asked = r.fetch_squares, []

        def fetch(arch, squares, kind, *more):
            asked.append(list(squares))
            if len(asked) > 1:              # (the first: another thread's batch waited for, which was refused)
                return real(arch, squares, kind, *more)
        with mock.patch.object(r, "fetch_squares", fetch):
            self.assertEqual(cip.layer_arrays(r, KEY, "roads.9")["lonlat"].tobytes(), a["lonlat"].tobytes())
        self.assertEqual(asked, [[(14, KEY.x, KEY.y)]] * 2)

    def test_builder_packs_lidar_from_roadz_path(self):
        import netfetch
        import roads
        import roadz
        tools = Path(__file__).resolve().parents[2] / "tools"
        with mock.patch.dict(os.environ), mock.patch.object(sys, "path", [str(tools), *sys.path]):
            import build_cip

        rz = roadz.RoadZ(self.tmp, None)
        md = SimpleNamespace(osm_fuel_path=lambda key: os.path.join(self.tmp, "fuel.json"))
        builder = SimpleNamespace(cache=self.tmp, md=md, layers=(), only=None, online=False, lidar="have")
        modes = ((True, "lidar", 33), (False, "lidar-nogaps", 44))
        gaps = b'[["way", [1, 2], [3, 4]]]'
        lonlat = np.array([KEY.bounds()[:2], KEY.center()[::-1]])
        with mock.patch.object(roadz, "DE_ON", False):
            for with_gaps, _, height in modes:
                with mock.patch.object(roads, "LIDAR_GAPS_ON", with_gaps):
                    path = rz._path("lidar", KEY)
                    lines = roadz.Lines.build([(lonlat, [height, height + 1], 1, "", "")], corrected=True)
                    lines.save(path)
                    Path(path + ".gaps.json").write_bytes(gaps if with_gaps else b"[]")
            with mock.patch.object(roadz, "PROVIDER", rz):
                sections, lacks = build_cip.Builder.cell(builder, KEY)
            self.assertEqual(lacks, [])
            self.assertEqual(set(sections), {"z:lidar", "z:lidar.gaps", "z:lidar-nogaps", "z:lidar-nogaps.gaps"})

            for with_gaps, src, height in modes:
                with self.subTest(src=src), mock.patch.object(roads, "LIDAR_GAPS_ON", with_gaps):
                    release, build = self._build({KEY: sections})
                    client_cache = os.path.join(self.tmp, src)
                    reader = cip.Reader(client_cache, netfetch.Fetcher(offline=True), release,
                                        base=os.path.join(self.tmp, "out"), build=build)
                    self.addCleanup(reader.close)
                    direct = roadz.RoadZ(client_cache, None, SimpleNamespace(cip=reader))
                    direct_path = direct._path("lidar", KEY)
                    with (mock.patch.object(cip, "DIRECT", True),
                          mock.patch.object(direct, "lidar_sources", return_value=["lidar"]),
                          mock.patch.object(direct, "_lidar", side_effect=AssertionError),
                          mock.patch.object(np, "savez", side_effect=AssertionError),
                          mock.patch.object(reader, "fetch_squares", wraps=reader.fetch_squares) as fetch):
                        self.assertFalse(direct.lidar_on_disk(KEY))
                        fetch.assert_not_called()
                        raw = direct.lines("lidar", KEY)
                        self.assertTrue(direct.lidar_on_disk(KEY))
                        self.assertFalse(Path(direct_path).exists())
                        self.assertFalse(Path(direct_path + ".gaps.json").exists())
                        self.assertIs(raw, direct.lines("lidar", KEY))
                        reader.clear_memory()
                        again = roadz.RoadZ(client_cache, None, SimpleNamespace(cip=reader))
                        with mock.patch.object(reader, "fetch_squares", side_effect=AssertionError):
                            self.assertEqual(again.lines("lidar", KEY).gaps, raw.gaps)
                        with mock.patch("revisit.endpoint_session", return_value=True):
                            self.assertFalse(direct.lidar_on_disk(KEY))
                            self.assertIsNone(cip.roadz_sections(reader, src, KEY))
                    client = roadz.RoadZ(client_cache, None)
                    path = client._path("lidar", KEY)
                    with (mock.patch.object(cip, "DIRECT", False),
                          mock.patch.object(cip, "any_reader", return_value=reader),
                          mock.patch.object(client, "_lidar", return_value=None) as measure):
                        got = client.lines("lidar", KEY)
                    measure.assert_not_called()
                    self.assertEqual(got.z.tolist(), [height, height + 1])
                    self.assertEqual(got.gaps, raw.gaps)
                    for field in ("lonlat", "z", "off", "level", "ref", "name"):
                        self.assertEqual(getattr(got, field).tobytes(), getattr(raw, field).tobytes())
                    self.assertEqual(Path(path + ".gaps.json").read_bytes(), gaps if with_gaps else b"[]")

    def test_damaged_and_short_cells_read_as_each_section_alone(self):
        """one() and many() of a cell cut short or with a byte changed give, section by section, what that section
        decoded alone gives, and None where that raises."""
        import random
        import mapdata
        import netfetch
        cell = {"m:" + mapdata.MapData.layer_name(n): dict(mg.empty(n).to_arrays(""), provenance="{}")
                for n in ("water", "land_use")}
        cell["t:rail"] = bytes(random.Random(1).randbytes(300))
        release, build = self._build({KEY: cell})
        reader = cip.Reader(os.path.join(self.tmp, "short"), netfetch.Fetcher(offline=True), release,
                            base=os.path.join(self.tmp, "out"), build=build)
        self.addCleanup(reader.close)
        whole, names = cip.encode_cell(KEY, cell), [*cell, "absent"]

        def plain(v):
            return v if v is None or isinstance(v, bytes) else {
                k: (np.asarray(a).dtype.str, np.shape(a), np.asarray(a).tobytes()) for k, a in v.items()}

        def alone(data, name):
            try:
                if not data or name not in {s[0] for s in cip.cell_sections(data)}:
                    return None
                return plain(cip.decode_cell(KEY, data, [name])[name])
            except ValueError:
                return None
        rng = random.Random(2544)
        cases = [whole] + [whole[:n] for n in range(0, len(whole), max(1, len(whole) // 150))] + [whole[:-1]]
        for _ in range(150):
            at = rng.randrange(len(whole))
            cases.append(whole[:at] + bytes([whole[at] ^ rng.randrange(1, 256)]) + whole[at + 1:])
        seen = set()
        with mock.patch.object(cip.log, "warning"):
            for i, data in enumerate(cases):
                want = {n: alone(data, n) for n in names}
                seen.add(sum(v is not None for v in want.values()))
                with self.subTest(case=i), mock.patch.object(reader, "_cell_bytes", return_value=data):
                    reader.clear_memory()
                    reader._heads.clear()
                    self.assertEqual({n: plain(reader.one(KEY, n)) for n in names}, want)
                    reader.clear_memory()
                    reader._heads.clear()
                    got = reader.many(KEY, names)
                    self.assertEqual({n: plain(got.get(n)) for n in names}, want)
                    self.assertFalse(reader._decoding)
        self.assertTrue({0, 3} <= seen and seen & {1, 2}, seen)      # (whole, unreadable and partly readable cells)

    def test_mapdata_reads_the_build(self):
        """MapData._build gives a layer's cell file arrays from the build (no source asked), has() sees a fetched cell's
        section, and a layer the build does not hold is left to its source."""
        import mapdata
        import netfetch
        a = sample_arrays()
        lc = {"data": np.arange(16, dtype=np.uint8).reshape(4, 4), "meta": np.array("{}"), "provenance": np.array("null")}
        release, _ = self._build({KEY: {f"m:{mapdata.MapData.layer_name('roads')}": a, "m:landcover": lc}})
        r = cip.Reader(os.path.join(self.tmp, "cache", "mapdata", "raw"), netfetch.Fetcher(offline=True), release,
                       base=os.path.join(self.tmp, "out"))
        st = type("M", (), {})()
        st.cip = r
        st.layer_name = mapdata.MapData.layer_name
        st.path = lambda key, layer: os.path.join(self.tmp, "none.npz")
        self.assertFalse(mapdata.MapData.has(st, KEY, "roads"))           # (not fetched yet)
        got = mapdata.MapData._build(st, KEY, "roads", "demand")
        self.assertEqual(list(got), list(a))
        for k in a:
            self.assertEqual(got[k].tobytes(), a[k].tobytes(), k)
        self.assertTrue(mapdata.MapData.has(st, KEY, "roads"))
        self.assertEqual(mapdata.MapData._build(st, KEY, "landcover", "demand")["data"].tobytes(), lc["data"].tobytes())
        self.assertFalse(mapdata.MapData.has(st, KEY, "places"))

    def test_other_code_is_refused(self):
        import netfetch
        code = dict(cip.code_inputs("2026-10-21.0"), pipeline=-1)
        release, _ = self._build({KEY: {"m:roads.9": sample_arrays()}}, {"code": code, "data": {}})
        r = cip.Reader(os.path.join(self.tmp, "cache", "mapdata", "raw"), netfetch.Fetcher(offline=True), release,
                       base=os.path.join(self.tmp, "out"))
        self.assertIsNone(cip.layer_arrays(r, KEY, "roads.9"))
        self.assertEqual(r.data_builds(), {})

    def test_a_build_with_tags_baked_in_is_refused(self):
        """A build of the code before roads 10 (CONTENT 1: its m:roads.9 sections hold the OSM road tags of its own
        week, as the planet build started at b56aa907): refused whole, every section read from the sources, so its
        tags never mix with the run's own build's (mapdata joins those at the decode)."""
        import mapdata
        import netfetch
        old = dict(cip.code_inputs("2026-10-21.0"), cip=[cip.FORMAT, 1], layer_versions={"roads": 9})
        self.assertNotEqual(old, cip.code_inputs("2026-10-21.0"))
        release, _ = self._build({KEY: {"m:roads.9": sample_arrays(), "t:rail": b'{"ways": []}'}},
                                 {"code": old, "data": {"rails": "r1", "lanes": "l1", "osmtags": "o-older"}})
        r = cip.Reader(os.path.join(self.tmp, "cache", "mapdata", "raw"), netfetch.Fetcher(offline=True), release,
                       base=os.path.join(self.tmp, "out"))
        self.assertIsNone(cip.layer_arrays(r, KEY, "roads.9"))
        self.assertIsNone(cip.layer_arrays(r, KEY, mapdata.MapData.layer_name("roads")))
        self.assertIsNone(cip.side_json(r, "t:rail", KEY))
        self.assertEqual(r.data_builds(), {}, "no weekly pin of it either")


if __name__ == "__main__":
    unittest.main()
