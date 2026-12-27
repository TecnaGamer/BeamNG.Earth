"""lanesections.split's new layer keeps the join state the roads layer carried (tq483): the rail / lane tag builds
joined and the joined nodes (_rail_nodes, _sign_nodes). Without the nodes a split cell lost its level crossings,
catenary masts and German sign nodes.

Every key roadlayercache.STATE keeps is decided here, so a new one has to be decided too."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from test_lanesections import FRAME, merged  # noqa: E402  (first: it puts the server on the path)
import lanesections  # noqa: E402
import roadlayercache as rc  # noqa: E402

# Carried over by split: each describes the data joined into the layer, which the split's sections inherit unchanged
# (the builds the sections' tag columns came from; nodes are points from the shards, not the lines).
KEPT = ("_lanes_built", "_rails_built", "_osm_built", "_rail_nodes", "_sign_nodes")
# Not carried over:
DROPPED = {
    # (the slip roads' joints made from the unsplit layer's features and lines while it was split, kept on the source
    # by _joint_specs; the new layer's features are its sections, and split never runs on it again: PROFILE)
    "_lane_section_joints",
    # (a counter of the source object's memos; the new layer has none of them. At 0 it never equals an unsplit layer's
    # of the same cell, >= 1 after its joins, in the memos keyed by cell and revision: roadsys._Cells.table,
    # paintlist._cell_key)
    "_road_revision",
}


def joined():
    """A merged highway whose lane count changes (split cuts it) with the state the decode's joins leave on it."""
    f = merged()
    f.__dict__["_osm_built"] = "W1"
    f.__dict__["_lanes_built"] = "L1"
    f.__dict__["_rails_built"] = "R1"
    f.__dict__["_rail_nodes"] = [(0.001, 0.0, {"railway": "level_crossing"}),
                                 (0.003, 0.0, {"power": "catenary_mast"})]
    f.__dict__["_sign_nodes"] = [(0.002, 0.0, {"traffic_sign": "DE:205"})]
    f.__dict__["_road_revision"] = 3
    return f


class SplitKeepsBuilt(unittest.TestCase):
    def test_every_kept_state_key_is_decided(self):
        self.assertEqual(set(KEPT) | DROPPED, set(rc.STATE))
        self.assertFalse(set(KEPT) & DROPPED)

    def test_split_keeps_the_join_state(self):
        f = joined()
        g = lanesections.split(f, FRAME)
        self.assertIsNot(g, f, "the fixture must be split")
        self.assertIn(lanesections.PROFILE, g.attrs)
        for k in KEPT:
            with self.subTest(state=k):
                self.assertTrue(k in g.__dict__, f"{k} dropped by split")
                self.assertEqual(g.__dict__[k], f.__dict__[k])

    def test_split_keeps_the_nodes_for_their_readers(self):
        import railtags
        g = lanesections.split(joined(), FRAME)
        self.assertEqual([t.get("railway") for _lo, _la, t in g.__dict__.get("_rail_nodes", ())],
                         ["level_crossing", None])
        self.assertEqual([t["traffic_sign"] for _lo, _la, t in railtags.sign_nodes(g)], ["DE:205"])

    def test_split_drops_what_describes_the_source(self):
        f = joined()
        g = lanesections.split(f, FRAME)
        self.assertTrue("_lane_section_joints" in f.__dict__, "split made the source's joints")
        for k in sorted(DROPPED):
            self.assertFalse(k in g.__dict__, f"{k} carried over")

    def test_a_split_cell_is_kept_but_no_product_of_it(self):
        """The decode of a split cell goes to roadlayercache, with its neighbours' stamps, and comes back as it was;
        a product with a read list of its own (roadsurf3's lane graphs) is not made from it: those neighbours are not
        on its list."""
        import tempfile
        from unittest import mock
        import mapcells
        import mapdata
        f = joined()
        g = lanesections.split(f, FRAME)
        key, near = mapcells.CellKey(14, 100, 200), "14/101/200"
        md = mapdata.MapData.__new__(mapdata.MapData)
        md.rail_tags = md.lane_tags = None
        md.osm_tags_build = lambda: "W1"
        stamps = {str(key): "1 1", near: "2 2"}
        md._dec_stamp = lambda layer, cell: stamps.get(cell)
        md._mirror_note = lambda n: None
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(rc, "ASYNC", False):
            d = os.path.join(tmp, "200.dec")
            md._dec_dir = lambda key, layer: d
            md._dec_store(key, "roads", "k", g, [(near, False)], {"osm_tags": "W1"})
            self.assertFalse(rc.has(d, "k"), "kept on a neighbour not read whole")
            md._dec_store(key, "roads", "k", g, [(near, True)], {"osm_tags": "W1"}, {near: "1 9"})
            self.assertFalse(rc.has(d, "k"), "kept though its neighbour's file was written again after it was read")
            md._dec_store(key, "roads", "k", g, [(near, True)], {"osm_tags": "W2"})
            self.assertFalse(rc.has(d, "k"), "kept under another build's key")
            md._dec_store(key, "roads", "k", g, [(near, True)], {"osm_tags": "W1"}, {near: "2 2"})
            back = md._dec_load(key, "roads", "k")
            self.assertIsNotNone(back, "a split cell not kept")
            self.assertEqual(list(back.attrs), list(g.attrs))
            for name in g.attrs:
                a, b = g.attrs[name], back.attrs[name]
                self.assertEqual((a.dtype, repr(a.tolist())), (b.dtype, repr(b.tolist())), name)
            self.assertEqual((g.lonlat.tobytes(), g.en.tobytes()), (back.lonlat.tobytes(), back.en.tobytes()))
            self.assertEqual(back.__dict__["_osm_built"], "W1")
            stamps[near] = "3 3"
            self.assertIsNone(md._dec_load(key, "roads", "k"), "its neighbour's file changed")
            md._dec_store(key, "roads", "k", g, [(near, True)], {"osm_tags": "W1"})
            self.assertIsNotNone(md._dec_load(key, "roads", "k"), "not kept again with the neighbour's new file")
        for layer in (g, back):
            self.assertFalse(md.roads_complete(key, layer))
        self.assertTrue(md.roads_complete(key, f), "an unsplit layer's products are kept as before")

    def test_absent_state_stays_absent(self):
        f = merged()
        for k in KEPT:
            f.__dict__.pop(k, None)
        g = lanesections.split(f, FRAME)
        self.assertIsNot(g, f)
        for k in KEPT:
            self.assertFalse(k in g.__dict__, k)


if __name__ == "__main__":
    unittest.main()
