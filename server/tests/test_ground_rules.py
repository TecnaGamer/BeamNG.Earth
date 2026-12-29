"""The ground rules fingerprint (blockcache.ground_rules): every server setting that changes the ground or the road
geometry on it (--grading, --road-widths, --surface, --sea, --airports, the tunnel lids, roads in the ground) is in the
key of every kept item that stands on that ground: a terrain block, a road geotile's content, a block photo. None of
them is a BNE_* switch, so the revisit code key does not hold them: a road geotile kept with --grading on was a hit
with it off, on terrain that had changed (the review of 2026-11-13)."""
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import blockcache  # noqa: E402
import blockworker  # noqa: E402
import geotiles  # noqa: E402
import roads  # noqa: E402

BASE = dict(md=None, grading=True, widths=object(), surface=None, sea=object(), airports=None, lids=object(),
            cache_dir=None)
# one setting changed at a time: what the server's command line turns on or off
CHANGES = {"--grading off": dict(grading=False), "--road-widths off": dict(widths=None),
           "--surface on": dict(surface=types.SimpleNamespace(gas_pads=False, bus_pads=False, extra_pads=None)),
           "--sea off": dict(sea=None),
           "--airports on": dict(airports=types.SimpleNamespace(db=types.SimpleNamespace(snapshot="oa-1"))),
           "tunnel lids off": dict(lids=None)}


def _keys(**change):
    """(content key, its skin key and a fixed content's skin key where the skins are kept, the rules) under BASE with
    change."""
    tile = geotiles.geobox(38600, 49258).key
    with mock.patch.object(blockworker, "_s", types.SimpleNamespace(**dict(BASE, **change))):
        ck = blockworker._geo_content_key(tile, 15, True, False, True, True, 0.0, None, "US")
        skin = blockworker._skin_key
        return (ck, skin(ck, 40.758, -73.9855, 15, True, 0.04, 1 / 512),
                skin("c" * 40, 40.758, -73.9855, 15, True, 0.04, 1 / 512),
                blockworker._ground_rules())


class GroundRulesTest(unittest.TestCase):
    def test_the_same_settings_are_the_same_keys(self):
        self.assertEqual(_keys(), _keys())

    def test_each_setting_changed_is_another_content_and_skin_key(self):
        base = _keys()
        seen = {base[3]}
        for name, change in CHANGES.items():
            got = _keys(**change)
            self.assertNotEqual(got[3], base[3], f"{name}: other ground rules")
            self.assertNotEqual(got[0], base[0], f"{name}: the road geotile's content must miss")
            self.assertNotEqual(got[1], base[1], f"{name}: its skin must miss")
            self.assertNotEqual(got[2], base[2], f"{name}: a skin of the same content must miss")
            self.assertNotIn(got[3], seen, f"{name}: its own fingerprint")
            seen.add(got[3])

    def test_roads_in_the_ground_and_the_airports_snapshot(self):
        base = _keys()
        with mock.patch.object(roads, "ROADS_IN_GROUND", not roads.ROADS_IN_GROUND):
            self.assertNotEqual(_keys()[0], base[0])
        a = _keys(airports=types.SimpleNamespace(db=types.SimpleNamespace(snapshot="oa-1")))
        b = _keys(airports=types.SimpleNamespace(db=types.SimpleNamespace(snapshot="oa-2")))
        self.assertNotEqual(a[0], b[0], "another OurAirports snapshot: other runway grading")

    def test_the_pad_switches_are_not_ground_rules(self):
        # (they come on with a session's first pads: the blocks' own keys hold the pads themselves)
        s1 = types.SimpleNamespace(gas_pads=False, bus_pads=False, extra_pads=None)
        s2 = types.SimpleNamespace(gas_pads=True, bus_pads=True, extra_pads=object())
        self.assertEqual(_keys(surface=s1)[3], _keys(surface=s2)[3])
        self.assertNotEqual(blockcache.settings(True, None, None, s1, None, None, None),
                            blockcache.settings(True, None, None, s2, None, None, None))

    def test_the_server_and_its_road_processes_make_the_same_fingerprint(self):
        import earthd
        for name, change in [("base", {})] + list(CHANGES.items()):
            st = dict(BASE, **change)
            server = types.SimpleNamespace(grading=st["grading"], mapdata=st["md"], road_widths=st["widths"],
                                           surface=st["surface"], sea=st["sea"], airports=st["airports"],
                                           lids=st["lids"])
            self.assertEqual(earthd.Server.ground_rules(server), _keys(**change)[3], name)

    def test_the_blocks_settings_begin_with_the_ground_rules(self):
        s = blockcache.settings(True, None, object(), None, object(), None, object())
        self.assertEqual(blockcache.ground_rules(True, None, object(), None, object(), None, object()), s[:9])

    def test_the_other_kept_kinds_hold_the_rules(self):
        import earthd
        import revisit
        source = types.SimpleNamespace(version=lambda *_args: "1", prepare_routes=lambda *_args: None)
        md = types.SimpleNamespace(highway_signs=source, versions=lambda: {})
        anchor = types.SimpleNamespace(lat=0., lon=0., zooms=[15])
        photo = types.SimpleNamespace(chain=[], leaf_on=True, season_mode="fixed")
        server = types.SimpleNamespace(imagery=photo, layout=types.SimpleNamespace(block=512), base_px=512,
                                       tex_modes={}, tone=0, buildings=False, mapdata=md, surface=None,
                                       sea=None, airports=None, lids=None, road_widths=None)
        class CacheRead(Exception):
            pass
        args = (1, 0., 0., 15, 0, 0, "", "")
        keys = []
        with mock.patch.object(revisit, "ON", True):
            for grading in (False, True):
                state = types.SimpleNamespace(**dict(BASE, md=md, cache_dir="fixture", grading=grading, dem=None))
                server.grading = grading
                base = earthd.Server.base_revisit_key(server, anchor, 0., 0.)
                self.assertIsNotNone(base)
                stored = [base]
                with mock.patch.object(blockworker, "_s", state), mock.patch.object(revisit, "load", side_effect=CacheRead) as load:
                    for fn, kind in ((blockworker.veg_geo, "vegg"), (blockworker.signs_tile, "signs")):
                        with self.assertRaises(CacheRead):
                            fn(*args)
                        directory, actual_kind, key = load.call_args.args
                        self.assertEqual((directory, actual_kind), ("fixture", kind))
                        stored.append(key)
                keys.append(stored)
        for kind, a, b in zip(("photo", "vegetation", "signs"), *keys):
            self.assertNotEqual(a, b, kind)


    def test_belgiums_sign_tiles_hold_the_border_data(self):
        """Belgium's speed signs post the limits by law of its regions, which ask the border data (navgraph._be_kmh): a
        tile made before the data came is not taken for one made with it. Elsewhere the key does not ask it."""
        import germany
        import revisit
        md = types.SimpleNamespace(highway_signs=types.SimpleNamespace(version=lambda: "1"), versions=lambda: {})
        state = types.SimpleNamespace(**dict(BASE, md=md, cache_dir="fixture", dem=None))

        class CacheRead(Exception):
            pass
        keys = {}
        with mock.patch.object(revisit, "ON", True), mock.patch.object(blockworker, "_s", state), \
                mock.patch.object(revisit, "load", side_effect=CacheRead) as load:
            for country in ("BE", "FR"):
                for sig in ("one", "one:absent"):
                    with mock.patch.object(germany, "signature", lambda s=sig: s), self.assertRaises(CacheRead):
                        blockworker.signs_tile(1, 0., 0., 15, 0, 0, "", "", country=country)
                    keys[country, sig] = load.call_args.args[2]
        self.assertNotEqual(keys["BE", "one"], keys["BE", "one:absent"])
        self.assertEqual(keys["FR", "one"], keys["FR", "one:absent"])

    def test_the_trees_geotiles_hold_their_cells_key(self):
        # (Codex r384-vegkey P1: the vegg key had the map data's versions and the rules, not what else moves the cell's
        # trees: the build switches, the DEM; none: not kept)
        import revisit
        import vegetation
        md = types.SimpleNamespace(versions=lambda: {})
        state = types.SimpleNamespace(**dict(BASE, md=md, cache_dir="fixture", dem=None))
        args = (1, 0., 0., 15, 0, 0, "", "")

        class CacheRead(Exception):
            pass
        keys = []
        with mock.patch.object(revisit, "ON", True), mock.patch.object(blockworker, "_s", state), \
                mock.patch.object(revisit, "load", side_effect=CacheRead) as load:
            for ident in ("f1", "f2"):
                with mock.patch.object(vegetation.Vegetation, "cell_ident", lambda self, i=ident: i):
                    with self.assertRaises(CacheRead):
                        blockworker.veg_geo(*args)
                keys.append(load.call_args.args[2])
            self.assertEqual(len(set(keys)), 2)
            built = []
            with mock.patch.object(vegetation.Vegetation, "cell_ident", lambda self: None), \
                    mock.patch.object(blockworker, "_veg_geo", lambda *a: built.append(a)):
                blockworker.veg_geo(*args)
            self.assertEqual(len(built), 1, "its cell not kept: built, not looked up")
            self.assertEqual(load.call_count, 2)

    def _veg_geo_run(self, stored, rs_now, folder_after="f1", items=object()):
        """(built, stored) of one blockworker.veg_geo: revisit.load answers stored, rs_tag answers rs_now, the folder
        is folder_after once the build ran, peek answers items."""
        import tempfile
        import revisit
        import vegetation
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        md = types.SimpleNamespace(versions=lambda: {})
        state = types.SimpleNamespace(**dict(BASE, md=md, cache_dir=tmp.name, dem=None))
        folder = ["f1"]
        built, kept = [], []

        def build(aid, lat, lon, zoom, gx, gy, out_dir, vfs_dir, flat):
            built.append(gx)
            folder[0] = folder_after
            with open(os.path.join(out_dir, "veg_t.json"), "wb") as fh:
                fh.write(b"[]")
            return f"{vfs_dir}/veg_t.json", 3, (0, 0, 1, 1), [0.0, 0.0]
        with mock.patch.object(revisit, "ON", True), mock.patch.object(blockworker, "_s", state), \
                mock.patch.object(revisit, "load", lambda *a: stored), \
                mock.patch.object(revisit, "store", lambda *a: kept.append(a)), \
                mock.patch.object(geotiles, "key", lambda gx, gy: "t"), \
                mock.patch.object(vegetation.Vegetation, "cell_ident", lambda self: folder[0]), \
                mock.patch.object(vegetation.Vegetation, "peek", lambda self, k: items), \
                mock.patch.object(vegetation.Vegetation, "rs_of", staticmethod(lambda it: (["15/1/2"], "rsnow"))), \
                mock.patch.object(vegetation, "rs_tag", lambda cells: rs_now), \
                mock.patch.object(blockworker, "_veg_geo", build):
            blockworker.veg_geo(1, 0., 0., 15, 0, 0, tmp.name, "v")
        return built, kept

    def test_a_kept_trees_geotile_is_rebuilt_when_its_verdicts_moved(self):
        # (Codex r384-vegkey r2 P1: the aerial's road surface verdicts of its roads' home cells, any distance away, are
        # checked on the stored geotile as on the cell's file)
        stored = ({"veg.json": b"[]"},
                  {"n": 3, "frame": [0, 0, 1, 1], "pivot": [0.0, 0.0], "rs": [["15/1/2"], "rsold"]})
        built, _ = self._veg_geo_run(stored, "rsold")
        self.assertEqual(built, [], "the same verdicts: the kept one")
        built, kept = self._veg_geo_run(stored, "rsnew")
        self.assertEqual(len(built), 1, "a verdict learned since: built again")
        self.assertEqual(kept[0][4]["rs"], [["15/1/2"], "rsnow"], "kept with the verdicts its cell was built with")

    def test_a_trees_geotile_not_kept_when_its_cells_folder_moved_in_the_build(self):
        # (Codex r384-vegkey r2 P1: the OSM tags' manifest learned during the build moves the cell's folder)
        built, kept = self._veg_geo_run(None, "", folder_after="f2")
        self.assertEqual((len(built), kept), (1, []))
        built, kept = self._veg_geo_run(None, "", items=None)
        self.assertEqual((len(built), kept), (1, []), "its cell not in memory: not kept")
        built, kept = self._veg_geo_run(None, "")
        self.assertEqual((len(built), len(kept)), (1, 1), "whole and unmoved: kept")


if __name__ == "__main__":
    unittest.main()
