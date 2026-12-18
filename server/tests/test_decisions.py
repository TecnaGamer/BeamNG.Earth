"""decisions.py / earthfast decisions.rs / tools/build_decisions.py: the shared decision archives. A block gives its
items back byte for byte (the npz transform is lossless and exact), is accepted only with a trusted key's signature,
its own block and version key and an intact body; a player's server finds a cell's plans and facts in a block served
over HTTP, plans the same heights from them without reading any map data, keeps them in its revisit cache under its
own keys, and falls back to planning on every miss: another version, no archive (404), a block not built, a damaged or
foreign-signed block. The version key follows the formats and the map data's versions, and no per-computer setting
(the telemetry's folder) is a build switch."""
import hashlib
import http.server
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import decisions  # noqa: E402
import fast  # noqa: E402
import grading  # noqa: E402
import plancache  # noqa: E402
import revisit  # noqa: E402
import roads  # noqa: E402
import roadsurf  # noqa: E402
from test_grading import FakeMD  # noqa: E402
from test_roads import features, FRAME  # noqa: E402

HAVE = getattr(fast._ef, "VERSION", 0) >= decisions.NATIVE
SEED = bytes(range(32))
OTHER_SEED = bytes(range(1, 33))
VERSIONS = {"pipeline": 9, "overture": "2026-test", "rails": "r1", "lanes": "l1", "stations": "s1", "osmtags": "o1"}


class VersionedMD(FakeMD):
    def __init__(self, feats, versions=None):
        super().__init__(feats)
        self._v = dict(VERSIONS if versions is None else versions)

    def versions(self):
        return dict(self._v)


class Handler(http.server.BaseHTTPRequestHandler):
    root = None
    hits = []
    log_message = lambda *a: None  # noqa: E731

    def do_GET(self):
        Handler.hits.append(self.path)
        path = os.path.join(self.root, self.path.lstrip("/"))
        if not os.path.isfile(path):
            self.send_error(404)
            return
        body = Path(path).read_bytes()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def npz(arrays):
    buf = io.BytesIO()
    np.savez(buf, **arrays)
    return buf.getvalue()


OFF = {"rails": None, "lanes": None}       # (both weekly datasets off: every slice the same)


def publish(root, versions, items, seed=SEED, blocks=None, sources=None, ids=None, markers=(), raw_ways=None):
    """items {(z, x, y) cell: {base key: (bytes, npz)}} into signed blocks (each key with its ring's digest from
    sources' shards and the cells' way ids, the ring's w/ items as the builder writes them: dec_ways_record, a cell of
    markers the join-free marker) and a manifest under root, as the builder lays them out. raw_ways {cell: bytes}: a
    w/ item's bytes as given (a malformed record). Returns the vkey."""
    sources = OFF if sources is None else sources
    ids = ids or {}
    raw_ways = raw_ways or {}
    vk, vkb = decisions.vkey(versions)
    by = {}

    def sl(c):
        if c in markers:
            return decisions.slice_digest(sources, c, [], joinfree=True)
        return decisions.slice_digest(sources, c, ids.get(c, []))

    def rec(c):
        if c in raw_ways:
            return raw_ways[c]
        if c in markers:
            return fast._ef.dec_ways_record(True, [], 0, 0)
        return fast._ef.dec_ways_record(True, list(ids.get(c, [])), 0, 1)
    for cell, its in items.items():
        for key, (data, is_npz) in its.items():
            r = decisions.RING_PLANS if key.startswith("p/") else decisions.RING_FACTS
            rc = decisions.ring(cell, r)
            d = decisions.dep_digest([(c, sl(c)) for c in rc])
            b = by.setdefault(decisions.block_of(cell), {})
            b[f"{key}@{d}"] = (data, is_npz)
            for c in rc:
                b[decisions.ways_key(c)] = (rec(c), False)
    names = {}
    for (bx, bby), its in by.items():
        body = fast._ef.dec_pack_block(decisions.BLOCK_Z, bx, bby, vkb, [(k, v[0], v[1]) for k, v in its.items()], seed)
        h = hashlib.sha256(body).hexdigest()[:decisions.HASH_HEX]
        decisions._write(os.path.join(root, f"d{decisions.FORMAT}", vk, "12", str(bx), f"{bby}.{h}.bngd"), body)
        names[(bx, bby)] = h
    man = {"format": decisions.FORMAT, "vkey": vk, "doc": decisions.vkey_doc(versions),
           "blocks": sorted([list(b) + [names.get(tuple(b), "0" * decisions.HASH_HEX)]
                             for b in (blocks if blocks is not None else by)])}
    decisions._write(os.path.join(root, f"d{decisions.FORMAT}", vk, "manifest.bngm"),
                     fast._ef.dec_make_manifest(json.dumps(man).encode(), seed))
    return vk


@unittest.skipUnless(HAVE, f"earthfast {decisions.NATIVE} not built")
class CodecTest(unittest.TestCase):
    def test_npz_transform_round_trip(self):
        rng = np.random.default_rng(1)
        data = npz({"p": rng.normal(size=(300, 2)) * 1000.0, "z": rng.normal(size=300), "n": np.arange(9),
                    "meta": np.frombuffer(b'{"a": 1}', np.uint8), "e": np.zeros((0, 2)), "one": np.ones(1)})
        t = fast._ef.dec_npz_transform(data, True)
        self.assertNotEqual(t, data)
        self.assertEqual(len(t), len(data))
        self.assertEqual(fast._ef.dec_npz_transform(t, False), data)

    def test_block_items_and_checks(self):
        vk, vkb = decisions.vkey(VERSIONS)
        p = npz({"p": np.cumsum(np.full((500, 2), 0.37), axis=0) + 4.0e5})
        items = [("p/w1s1/14_1_2", p, True), ("f/roads/specs/[true]/14/1/2", b'[{"a": 1}]' * 50, False)]
        b = fast._ef.dec_pack_block(12, 0, 0, vkb, items, SEED)
        pub = fast._ef.dec_public_key(SEED)
        self.assertEqual(fast._ef.dec_verify_block(b, 12, 0, 0, vkb, [pub]), 2)
        self.assertEqual(fast._ef.dec_block_item(b, "p/w1s1/14_1_2"), p)
        self.assertEqual(fast._ef.dec_block_item(b, "f/roads/specs/[true]/14/1/2"), b'[{"a": 1}]' * 50)
        self.assertIsNone(fast._ef.dec_block_item(b, "p/w0s0/14_1_2"))
        self.assertLess(len(b), len(p) + 600, "packed")
        for bad, why in ((lambda: fast._ef.dec_verify_block(b, 12, 0, 1, vkb, [pub]), "another block"),
                         (lambda: fast._ef.dec_verify_block(b, 12, 0, 0, bytes(32), [pub]), "another version"),
                         (lambda: fast._ef.dec_verify_block(b, 12, 0, 0, vkb, [fast._ef.dec_public_key(OTHER_SEED)]),
                          "another builder's key"),
                         (lambda: fast._ef.dec_verify_block(b, 12, 0, 0, vkb), "the test key is not the project's"),
                         (lambda: fast._ef.dec_verify_block(b[:-1] + bytes([b[-1] ^ 1]), 12, 0, 0, vkb, [pub]),
                          "a changed byte")):
            with self.assertRaises(ValueError, msg=why):
                bad()
        # the project's builder key only (made on the mini PC, 2026-11-13, with the user's go)
        self.assertEqual([bytes(k).hex() for k in fast._ef.dec_trusted_keys()],
                         ["33255e3e9e9182e0edcf1d528f347b520ae6fd17e7eb9f145349fc2b97aee57e"])

    def test_manifest(self):
        m = fast._ef.dec_make_manifest(b'{"blocks": []}', SEED)
        self.assertEqual(fast._ef.dec_open_manifest(m, [fast._ef.dec_public_key(SEED)]), b'{"blocks": []}')
        with self.assertRaises(ValueError):
            fast._ef.dec_open_manifest(m, [fast._ef.dec_public_key(OTHER_SEED)])
        with self.assertRaises(ValueError):
            fast._ef.dec_open_manifest(m[:-2] + b"xx", [fast._ef.dec_public_key(SEED)])


class KeyTest(unittest.TestCase):
    def test_version_key(self):
        a = decisions.vkey(VERSIONS)
        self.assertEqual(a, decisions.vkey(json.dumps(VERSIONS, sort_keys=True)), "a cell id's JSON: the same")
        self.assertEqual(a, decisions.vkey(dict(VERSIONS, rails=None)), "a weekly build not known yet: the same")
        self.assertEqual(a, decisions.vkey(dict(VERSIONS, lanes="l2", stations="s2")),
                         "a weekly build is no part of it (each item's ring digest is)")
        self.assertNotEqual(a, decisions.vkey(dict(VERSIONS, overture="2026-other")))
        with mock.patch.object(plancache, "PLANS_FORMAT", plancache.PLANS_FORMAT + 1):
            self.assertNotEqual(a[0], decisions.vkey(VERSIONS)[0], "a plans format bump")
        with mock.patch.object(roads, "FACTS_FORMAT", roads.FACTS_FORMAT + 1):
            self.assertNotEqual(a[0], decisions.vkey(VERSIONS)[0], "a facts format bump")

    def test_per_computer_settings_are_not_switches(self):
        revisit._switches.clear()
        base = revisit.switches_key()
        try:
            with mock.patch.dict(os.environ, {"BNE_NETSTATS_PROC": "/home/someone/.cache/x/netstats/proc",
                                              "BNE_LIDAR_GAPS_WAIT": "120"}):
                revisit._switches.clear()
                self.assertEqual(revisit.switches_key(), base)
            flip = "on" if os.environ.get("BNE_ROADSURF", "").lower() == "off" else "off"    # (the gate runs with off)
            with mock.patch.dict(os.environ, {"BNE_ROADSURF": flip}):
                revisit._switches.clear()
                self.assertNotEqual(revisit.switches_key(), base, "a real switch still counts")
        finally:
            revisit._switches.clear()

    def test_pins(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        self.assertIsNone(decisions.pinned_keys(d, ["decisions/d1/v/12/1/1.bngd"]))
        decisions.pin(d, "v", (10, 20, 11, 21))
        got = decisions.pinned_keys(d, ["decisions/d1/v/12/10/21.bngd", "decisions/d1/v/12/12/21.bngd",
                                        "decisions/d1/w/12/10/21.bngd", "decisions/d1/v/manifest.bngm",
                                        "decisions/pins.json", "mapdata/x"])
        self.assertEqual(got, [True, False, False, True, True, False])



class FakeShards:
    """A weekly dataset's Shards stand-in: one shard for every cell."""

    def __init__(self, shard, built="b1"):
        self.sh, self.built = shard, built
        self.lock = threading.Lock()
        self.shards = {}

    def known(self):
        return self.built

    def cip_pin(self, network=True):
        return None, None               # (no CIP)

    def cip_read(self, key):
        return False

    def join_record(self, key):
        return 0, None                  # (no join seen here: R11's ledger empty)

    def of_cell_route(self, key, route=None):
        return self.of_cell(key), "weekly"

    def of_cell(self, key):
        self.shards[(key.x >> (key.z - 7), key.y >> (key.z - 7))] = self.sh
        return self.sh


class CellShards(FakeShards):
    """A builder's shards: each cell's own (its CIP slice read back, railtags.shard_of_slice)."""

    def __init__(self, by_cell):
        super().__init__(None)
        self.by = by_cell

    def of_cell(self, key):
        return self.by.get((key.z, key.x, key.y))


CELL = (14, 4706, 6245)             # (Fells Point)
FAR = (14, 4712, 6245)              # (6 cells east: in no ring of CELL's)


def lane_shard(lanes_101="2", node=True):
    import mapcells
    w, s_, e, n = mapcells.CellKey(*CELL).bounds()
    return {"ways": {"101": {"lanes": lanes_101}, "102": {"lanes": "1"}, "999": {"lanes": "4"}},
            "rules": {"priority_road": {"designated": [101]}},
            "nodes": [[7, (w + e) / 2, (s_ + n) / 2, {"traffic_sign": "DE:306"}]] if node else []}


@unittest.skipUnless(HAVE, f"earthfast {decisions.NATIVE} not built")
class WeeklySliceTest(unittest.TestCase):
    """A cell's slice of the weekly rail / lane shards (decisions.slice_digest): what its ways read of them."""

    def digest(self, shard, ids=("101", "102"), cell=CELL):
        return decisions.slice_digest({"rails": None, "lanes": FakeShards(shard)}, cell, list(ids))

    def test_slice_follows_the_cells_ways_only(self):
        import railtags
        base = self.digest(lane_shard())
        self.assertEqual(base, self.digest(lane_shard()), "the same tags, the same digest")
        self.assertNotEqual(base, self.digest(lane_shard(lanes_101="3")), "a way of the cell retagged")
        other = lane_shard()
        other["ways"]["999"] = {"lanes": "5"}
        self.assertEqual(base, self.digest(other), "a way the cell does not have retagged: the same")
        self.assertNotEqual(base, self.digest(lane_shard(node=False)), "a sign node in the cell gone")
        self.assertEqual(self.digest(lane_shard(node=False), cell=FAR), self.digest(lane_shard(), cell=FAR),
                         "a node outside the cell: no part of its slice")
        rules = lane_shard()
        rules["rules"] = {"priority_road": {"designated": [102]}}
        self.assertNotEqual(base, self.digest(rules), "a road rule moved to another of its ways")
        packed = lane_shard()           # (a shard as railtags.Shards.shard keeps it: Ways, Rules; or read from its
        packed["ways"] = railtags.Ways.of(packed["ways"])           # index file)
        packed["rules"] = railtags.Rules(packed["rules"])
        self.assertEqual(base, self.digest(packed))
        self.assertIsNone(decisions.slice_digest({"rails": None, "lanes": FakeShards(None)}, CELL, ["101"]),
                          "a shard not to be had: no digest")
        self.assertNotEqual(decisions.slice_digest(OFF, CELL, ["101"]), base, "lanes off")

    def test_preserved_tag_only_with_the_lifecycle_switch(self):
        """railway:preserved (railtags.LIFECYCLE_TAGS, read by BNE_RAIL_LIFECYCLE only): a shard built with it
        slices as one without it while the switch is off (no decision goes stale); with it on, the tag counts."""
        import railtags

        def rails(preserved):
            t = {"railway": "disused", "usage": "tourism"}
            if preserved:
                t["railway:preserved"] = "yes"
            return {"ways": {"101": t, "102": {"railway": "rail"}}, "nodes": []}

        def dig(shard):
            return decisions.slice_digest({"rails": FakeShards(shard), "lanes": None}, CELL, ["101", "102"])
        old, new = rails(False), rails(True)
        with mock.patch.object(railtags, "LIFECYCLE_ON", False):
            self.assertEqual(dig(old), dig(new), "off: the new tag changes no digest")
            self.assertEqual(new["ways"]["101"]["railway:preserved"], "yes", "the shard itself untouched")
        with mock.patch.object(railtags, "LIFECYCLE_ON", True):
            self.assertNotEqual(dig(old), dig(new), "on: it does")
            on_old = dig(old)
        with mock.patch.object(railtags, "LIFECYCLE_ON", False):
            self.assertEqual(on_old, dig(old), "an old shard: the same either way")

    def test_ids_of_a_roads_layer(self):
        class F:
            def __len__(self):
                return 3

        class Table:
            value = np.array(["w102@3", "w103@1", "n5@1"])

            def __len__(self):
                return 3
        f = F()
        f.attrs = {"src_record": np.array(["w101@2", "w102@3", "r9@1"])}
        f.rules = {"src_ways": Table()}
        self.assertEqual(decisions.ids_of(f), ["101", "102", "103"])
        self.assertEqual(decisions.ids_of(None), [])

    def test_ring(self):
        self.assertEqual(len(decisions.ring(CELL, 2)), 25)
        self.assertIn((14, 0, 5), decisions.ring((14, (1 << 14) - 1, 5), 1), "x wraps")
        self.assertEqual(len(decisions.ring((14, 3, 0), 1)), 6, "no row past the pole")


@unittest.skipUnless(HAVE, f"earthfast {decisions.NATIVE} not built")
class SharedPlansTest(unittest.TestCase):
    """A builder's plans served over HTTP: a player's server reads them instead of planning."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.shutdown)
        Handler.root, Handler.hits = os.path.join(self.dir, "cdn"), []
        env = {plancache.RUN_ENV: "build", decisions.ENV: "on",
               "BNGE_DECISIONS_URL": f"http://127.0.0.1:{self.srv.server_address[1]}",
               "BNGE_DECISIONS_PUBKEY": fast._ef.dec_public_key(SEED).hex()}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        decisions._STORES.clear()
        self.addCleanup(decisions._STORES.clear)
        w = mock.patch.object(decisions, "weekly_sources", lambda: OFF)
        w.start()
        self.addCleanup(w.stop)
        old = revisit.CACHE_DIR
        self.addCleanup(setattr, revisit, "CACHE_DIR", old)
        # (the photo's road-surface verdicts of this test's own folders only: none)
        revisit.CACHE_DIR = os.path.join(self.dir, "builder")
        roadsurf._entries.clear()
        roadsurf._digests.clear()
        self.addCleanup(roadsurf._digests.clear)
        self.addCleanup(roadsurf._entries.clear)
        self.f = features([[(-300, 20), (300, 20)], [(0, -300), (0, 300)]], ["residential", "secondary"])
        self.la, self.lo, _ = FRAME.enu_to_geodetic(np.linspace(-200, 200, 50), np.linspace(-30, 60, 50), 0.0)

    def grader(self, cache, md):
        g = grading.Grader(FRAME, md, lambda la, lo: 10.0 + 0.01 * np.asarray(la) * 0)
        g.shared = plancache.for_grader(cache, g, None, None)
        return g

    def build(self):
        """The builder's run: (heights, {cell: {key: (npz bytes, True)}}) from its run folder."""
        cache = os.path.join(self.dir, "builder")
        z = self.grader(cache, VersionedMD(self.f)).apply(self.la, self.lo, np.zeros(50))
        run = os.path.join(cache, "plans", "build", plancache.FRAMES)
        items = {}
        for sig in os.listdir(run):
            for n in os.listdir(os.path.join(run, sig)):
                if n.endswith(".npz"):
                    cell = tuple(int(v) for v in n[:-4].split("_"))
                    # (the run folder: the signature and the versions' digest, plancache.PlanCache)
                    items.setdefault(cell, {})[decisions.plans_key(sig.split(".v", 1)[0], cell)] = (
                        Path(run, sig, n).read_bytes(), True)
        self.assertTrue(items)
        return z, items

    def player(self, name, md):
        os.environ[plancache.RUN_ENV] = name
        cache = os.path.join(self.dir, name)
        revisit.CACHE_DIR = cache
        return cache, self.grader(cache, md)

    def test_plans_never_from_the_archive(self):
        """tq557 D3 S1: a block holding every cell's plans: the player plans them all here (same heights), nothing
        downloaded for them."""
        za, items = self.build()
        publish(Handler.root, VERSIONS, items)
        Handler.hits = []
        md = VersionedMD(self.f)
        cache, g = self.player("player", md)
        zb = g.apply(self.la, self.lo, np.zeros(50))
        self.assertGreater(md.calls, 0, "planned here: map data read")
        self.assertTrue(np.array_equal(za, zb))
        self.assertEqual(Handler.hits, [], "nothing asked of the archive")
        self.assertFalse(os.path.exists(os.path.join(cache, decisions.SUBDIR)))

    def test_misses_fall_back_to_planning(self):
        za, items = self.build()
        cases = {
            "another version": lambda: publish(Handler.root, dict(VERSIONS, overture="2026-other"), items),
            "no archive at all": lambda: None,
            "a block not built": lambda: publish(Handler.root, VERSIONS, {}, blocks=[]),
            "another builder's key": lambda: publish(Handler.root, VERSIONS, items, seed=OTHER_SEED),
        }
        for name, setup in cases.items():
            with self.subTest(name):
                shutil.rmtree(Handler.root, True)
                decisions._STORES.clear()
                setup()
                md = VersionedMD(self.f)
                _cache, g = self.player(name.replace(" ", "_"), md)
                zb = g.apply(self.la, self.lo, np.zeros(50))
                self.assertGreater(md.calls, 0, "planned here")
                self.assertTrue(np.array_equal(za, zb))

    def weekly_items(self):
        """Facts of CELL and FAR published with lane_shard()'s tags (their rings' way ids: 101 and 102 in CELL)."""
        data = json.dumps([{"kind": "x"}]).encode()
        items = {c: {decisions.facts_key("roads", "specs", [True, False], f"{c[0]}/{c[1]}/{c[2]}"): (data, False)}
                 for c in (CELL, FAR)}
        ids = {CELL: ["101", "102"], FAR: ["555"]}
        publish(Handler.root, VERSIONS, items, sources={"rails": None, "lanes": FakeShards(lane_shard())}, ids=ids)
        return data

    def facts_of(self, store, cell):
        return store.item(VERSIONS, cell, decisions.facts_key("roads", "specs", [True, False],
                                                               f"{cell[0]}/{cell[1]}/{cell[2]}"), decisions.RING_FACTS)

    def test_a_weekly_build_misses_only_the_cells_it_changed(self):
        data = self.weekly_items()
        same = decisions.Store(os.path.join(self.dir, "same"),
                               sources={"rails": None, "lanes": FakeShards(lane_shard(), built="b1")})
        self.assertEqual((self.facts_of(same, CELL), self.facts_of(same, FAR)), (data, data))
        later = decisions.Store(os.path.join(self.dir, "later"),       # (next week's build: way 101 retagged)
                                sources={"rails": None, "lanes": FakeShards(lane_shard(lanes_101="3"), built="b2")})
        self.assertIsNone(self.facts_of(later, CELL), "its own way's tags changed: planned here")
        self.assertEqual(later.stats["stale"], 1)
        self.assertEqual(self.facts_of(later, FAR), data, "a cell whose ring did not change: still from the archive")

    def test_block_names_are_their_content(self):
        self.weekly_items()
        vk = decisions.vkey(VERSIONS)[0]
        files = list(Path(Handler.root, f"d{decisions.FORMAT}", vk, "12").rglob("*.bngd"))
        self.assertTrue(files)
        for p in files:
            self.assertEqual(p.name.split(".")[1], hashlib.sha256(p.read_bytes()).hexdigest()[:decisions.HASH_HEX])
        # (another signed block under a listed name: rejected, as a cache serving a stale file under a new name)
        bx, by = decisions.block_of(CELL)
        p = [f for f in files if f.parent.name == str(bx) and f.name.startswith(f"{by}.")][0]
        other = [f for f in files if f != p][0]
        p.write_bytes(other.read_bytes())
        st = decisions.Store(os.path.join(self.dir, "swapped"),
                             sources={"rails": None, "lanes": FakeShards(lane_shard())})
        self.assertIsNone(self.facts_of(st, CELL))
        self.assertEqual(st.stats["bad"], 1)

    def test_damaged_block_rejected(self):
        za, items = self.build()
        vk = publish(Handler.root, VERSIONS, items)
        for p in Path(Handler.root, f"d{decisions.FORMAT}", vk, "12").rglob("*.bngd"):
            b = bytearray(p.read_bytes())
            b[-3] ^= 0x40
            p.write_bytes(bytes(b))
        md = VersionedMD(self.f)
        cache, g = self.player("damaged", md)
        self.assertTrue(np.array_equal(za, g.apply(self.la, self.lo, np.zeros(50))))
        self.assertGreater(md.calls, 0)
        # (the store asked directly: players never ask it for plans, tq557 D3 S1)
        st = decisions.store_for(cache)
        cell, keys = next(iter(items.items()))
        self.assertIsNone(st.item(VERSIONS, cell, next(iter(keys)), decisions.RING_PLANS))
        self.assertGreater(st.stats["bad"], 0)
        self.assertFalse(list(Path(cache, decisions.SUBDIR).rglob("*.bngd")), "never kept")

    def test_off_by_default(self):
        _za, items = self.build()
        publish(Handler.root, VERSIONS, items)
        Handler.hits = []
        with mock.patch.dict(os.environ, {decisions.ENV: "off"}):
            md = VersionedMD(self.f)
            _cache, g = self.player("off", md)
            g.apply(self.la, self.lo, np.zeros(50))
            self.assertGreater(md.calls, 0)
            self.assertEqual(Handler.hits, [])

    def test_facts_not_from_the_archive(self):
        """tq557 D3 S1 / S6: scope "none": a block holding the layer's facts gives nothing, and nothing is kept."""
        cell = "14/4686/6270"
        cid = (cell, "roads", json.dumps(VERSIONS, sort_keys=True))
        extra = (True, False)
        data = json.dumps([{"kind": "x"}]).encode()
        publish(Handler.root, VERSIONS, {(14, 4686, 6270): {decisions.facts_key("roads", "specs", list(extra), cell):
                                                             (data, False)}})
        cache = os.path.join(self.dir, "factsplayer")
        revisit.CACHE_DIR = cache
        Handler.hits = []

        class F:
            pass
        f = F()
        f.__dict__["_bnge_cell"] = cid
        self.assertIsNone(roads._facts_baked(f, "specs", extra))
        self.assertIsNone(roads._facts_baked(f, "ranges", None))
        self.assertIsNone(revisit.load(cache, "cellfacts", roads._facts_key(f, "specs", extra)), "nothing kept")
        self.assertEqual(Handler.hits, [], "nothing asked of the archive")


HAVE_RULE2 = getattr(fast._ef, "VERSION", 0) >= decisions.SLICE_NATIVE and hasattr(fast._ef, "DEC_SLICE_RULE")
PIN = "l-pin"                       # (the lane build the CIP build pinned)
NEXT = (14, 4707, 6245)             # (CELL's east neighbour: the two facts rings overlap)
MARK = (14, 4706, 6244)             # (a cell without ways in both rings: its w/ item the join-free marker)


class FakeReader:
    """A CIP reader stand-in: the data builds its build pinned; loaded False: its build index not read yet."""

    def __init__(self, builds, loaded=True):
        self.builds, self.loaded = builds, loaded

    def data_builds(self):
        if not self.loaded:
            raise AssertionError("the build index opened (a network read) by a nonfetching question")
        return dict(self.builds)

    def loaded_data_builds(self):
        return dict(self.builds) if self.loaded else None


class OsmSrc:
    """decisions' view of the OSM road tags (mapdata._OsmTagsSource): its build (layercake / none / None: mutable or
    unknown) and the cell's digest."""

    def __init__(self, build, d="0123456789abcdef0123456789abcdef"):
        self.b, self.d = build, d

    def known(self):
        return self.b

    def build(self, network=True):
        return self.b

    def cell_slice(self, key, fetch=True):
        return self.d


def facts_item(cell):
    return decisions.facts_key("roads", "specs", [True, False], f"{cell[0]}/{cell[1]}/{cell[2]}")


@unittest.skipUnless(HAVE_RULE2, f"earthfast {decisions.SLICE_NATIVE} (slice rule 2) not built")
class DepRouteTest(unittest.TestCase):
    """Slice rule 2 on the client (tq557 PLAN-v6 1.3, 4.5): a w/ record is a list or the join-free marker (anything
    else: a miss); only a marker cell's digest is memoized; a list cell's slice is read every time through the route
    its join used (CIP or the weekly shard); fetch=False reads memory only and memoizes nothing; a mutable or unknown
    OSM source never hits."""

    def setUp(self):
        import cip
        import mapcells
        import railtags
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.shutdown)
        Handler.root, Handler.hits = os.path.join(self.dir, "cdn"), []
        env = {decisions.ENV: "on", "BNGE_DECISIONS_URL": f"http://127.0.0.1:{self.srv.server_address[1]}",
               "BNGE_DECISIONS_PUBKEY": fast._ef.dec_public_key(SEED).hex()}
        for p in (mock.patch.dict(os.environ, env),):
            p.start()
            self.addCleanup(p.stop)
        self.reader = FakeReader({"lanes": PIN})
        self.cip, self.cip_reads = {}, []

        def side_json(r, name, key):
            self.cip_reads.append((key.z, key.x, key.y))
            return self.cip.get(str(key))
        for p in (mock.patch.object(cip, "any_reader", lambda: self.reader),
                  mock.patch.object(cip, "side_json", side_json)):
            p.start()
            self.addCleanup(p.stop)
        self.lt = railtags.LaneTags(None, None)
        self.lt.built = "l-weekly"          # (the weekly build in use moved past the pin)
        p = mock.patch.object(self.lt.manifest, "build", side_effect=lambda: self.lt.manifest.built)
        p.start()
        self.addCleanup(p.stop)
        self.ids = {CELL: ["101", "102"]}
        cells = (set(decisions.ring(CELL, decisions.RING_FACTS)) | set(decisions.ring(NEXT, decisions.RING_FACTS)))
        builder = {}
        for c in sorted(cells - {MARK}):
            sl = railtags.cell_slice(lane_shard(), mapcells.CellKey(*c), self.ids.get(c, []))
            self.cip[str(mapcells.CellKey(*c))] = sl
            builder[c] = railtags.shard_of_slice(sl)
        self.data = json.dumps([{"kind": "x"}]).encode()
        publish(Handler.root, VERSIONS, {c: {facts_item(c): (self.data, False)} for c in (CELL, NEXT)},
                sources={"rails": None, "lanes": CellShards(builder)}, ids=self.ids, markers={MARK})
        self.store = decisions.Store(os.path.join(self.dir, "player"), sources={"rails": None, "lanes": self.lt})
        self.weekly = (CELL[1] >> 7, CELL[2] >> 7)     # (every cell here in this z7 shard)

    def facts_of(self, cell, store=None, versions=VERSIONS):
        return (store or self.store).item(versions, cell, facts_item(cell), decisions.RING_FACTS)

    def fetch_block(self, store=None, versions=VERSIONS):
        vv = decisions.vkey(versions)
        self.assertIsNotNone((store or self.store).block(vv[0], vv[1], *decisions.block_of(CELL)))

    def test_dep_cip_then_weekly_empty_misses(self):
        self.assertEqual((self.facts_of(CELL), self.facts_of(NEXT)), (self.data, self.data), "CIP slices: hits")
        self.lt.shards.clear()              # (the memory shed: the shards and the cells' CIP marks gone)
        self.cip.clear()                    # (CIP unreachable now)
        self.lt.built = PIN                 # (the weekly build is the pinned one: its shard is a route) ...
        self.lt.shards[self.weekly] = {}    # (... cached empty)
        self.assertEqual((self.facts_of(CELL), self.facts_of(NEXT)), (None, None),
                         "the content changed: no digest kept from the CIP reads")

    def test_dep_weekly_fetch_false_then_cip_demand(self):
        self.fetch_block()
        self.lt.shards[self.weekly] = lane_shard(lanes_101="3")     # (the moved-on weekly build's shard in memory)
        self.assertFalse(self.store.has_item(VERSIONS, CELL, facts_item(CELL), decisions.RING_FACTS))
        self.assertEqual(self.store._slices, {}, "fetch=False memoizes nothing")
        self.assertEqual(self.cip_reads, [], "fetch=False reads no CIP slice")
        self.assertEqual(self.facts_of(CELL), self.data, "a demand read through CIP: the CIP digest, a hit")

    def test_dep_route_follows_join_route(self):
        self.lt.built = PIN
        self.lt.shards[self.weekly] = {}    # (the cell joined from the weekly shard, cached empty: no CIP mark)
        self.assertIsNone(self.facts_of(CELL), "the weekly route its join used, not CIP's slice")
        self.assertNotIn(CELL, self.cip_reads)
        self.assertNotIn(("cipcell",) + CELL, self.lt.shards, "no CIP mark set by the dependency read")
        self.lt.shards.clear()              # (the layer gone; CIP read first now: the join's route is CIP's)
        self.assertEqual(self.facts_of(CELL), self.data)

    # --- R11 (Codex impl r1 P1-D): the route a decoded layer's join took is not what t.shards says later ---------
    def ring_through_cip(self, but=()):
        """The other ring cells' joins, through CIP (their marks set)."""
        import mapcells
        for c in decisions.ring(CELL, decisions.RING_FACTS):
            if c != MARK and c not in but:
                self.assertIsNotNone(self.lt.of_cell(mapcells.CellKey(*c)))

    def joined_weekly_empty(self, lt):
        """CELL's roads joined by lt while CIP cannot supply the cell: from the weekly shard, cached empty, of the
        pinned build. The layer (its lanes join stamped, as mapdata._lanes does) and CIP's slice of the cell."""
        import mapcells
        import mapdata
        key = mapcells.CellKey(*CELL)
        lt.built = PIN
        lt.shards[self.weekly] = {}
        sl = self.cip.pop(str(key))
        f = features([[(0.0, 0.0), (30.0, 0.0)]], ["residential"])
        md = mapdata.MapData.__new__(mapdata.MapData)
        md.lane_tags = lt
        md._lanes(key, "roads", f)
        self.assertEqual(f.__dict__.get("_lanes_built"), PIN, "joined (from the empty weekly shard)")
        self.assertNotIn(("cipcell",) + CELL, lt.shards)
        return f, sl

    def test_r11_neighbour_read_after_weekly_join_misses(self):
        import mapcells
        key = mapcells.CellKey(*CELL)
        self.ring_through_cip(but=(CELL,))
        f, sl = self.joined_weekly_empty(self.lt)
        self.assertIsNone(self.facts_of(CELL), "the weekly route its join used: the empty slice, a miss")
        self.cip[str(key)] = sl             # (CIP has the cell again: a neighbour's lane_context joins its own copy)
        other = features([[(0.0, 0.0), (30.0, 0.0)]], ["residential"])
        self.assertIsNot(self.lt.join(other, key), False)
        self.assertIn(("cipcell",) + CELL, self.lt.shards, "the neighbour's read set the cell's CIP mark")
        self.assertIsNone(self.facts_of(CELL), "the layer in memory was joined from the weekly shard: no hit by "
                          "the CIP digest")
        self.assertIsNone(self.facts_of(NEXT), "CELL is in NEXT's ring too")
        self.assertFalse(self.store.has_item(VERSIONS, CELL, facts_item(CELL), decisions.RING_FACTS))
        self.lt.clear_memory()              # (the shards shed; the layer may still be held)
        self.assertIsNone(self.facts_of(CELL), "two routes joined this cell in this process: ambiguous for good")

    def test_r11_one_route_joined_still_hits(self):
        import mapcells
        key = mapcells.CellKey(*CELL)
        self.ring_through_cip()
        for _ in range(2):                  # (its decode and a neighbour's read: both CIP)
            self.assertIsNot(self.lt.join(features([[(0.0, 0.0), (30.0, 0.0)]], ["residential"]), key), False)
        self.assertEqual(self.facts_of(CELL), self.data)
        self.assertTrue(self.store.has_item(VERSIONS, CELL, facts_item(CELL), decisions.RING_FACTS))

    def test_r11_disk_restored_layer_misses(self):
        """A layer joined from the cached-empty weekly shard, kept by roadlayercache, restored by a later process
        under the same builds with CIP reachable: its join's route is not known there, so no archive hit."""
        import mapcells
        import mapdata
        import railtags
        import roadlayercache
        key = mapcells.CellKey(*CELL)
        f, sl = self.joined_weekly_empty(self.lt)
        d = os.path.join(self.dir, "dec", "c.dec")
        self.assertGreater(roadlayercache.store(d, "k", f, []), 0)
        self.cip[str(key)] = sl             # (the later process: CIP reachable, nothing joined, nothing in memory)
        lt2 = railtags.LaneTags(None, None)
        lt2.built = PIN
        p = mock.patch.object(lt2.manifest, "build", side_effect=lambda: lt2.manifest.built)
        p.start()
        self.addCleanup(p.stop)
        store2 = decisions.Store(os.path.join(self.dir, "player2"), sources={"rails": None, "lanes": lt2})
        md = mapdata.MapData.__new__(mapdata.MapData)
        md.lane_tags, md.rail_tags = lt2, None
        md._dec_dir = lambda k, layer: d
        md._dec_stamp = lambda layer, cell: None
        g = md._dec_load(key, "roads", "k")
        self.assertIsNotNone(g)
        self.assertEqual(g.__dict__.get("_lanes_built"), PIN)
        self.assertIsNone(self.facts_of(CELL, store2), "restored from disk: the route of its join unknown, no hit")
        self.assertIsNone(self.facts_of(NEXT, store2), "CELL is in NEXT's ring too")
        self.assertFalse(store2.has_item(VERSIONS, CELL, facts_item(CELL), decisions.RING_FACTS))
        far = (14, CELL[1] + 40, CELL[2])
        self.assertFalse(lt2.route_unknown(mapcells.CellKey(*far)), "only the restored cell")

    # --- R11 round 2 (Codex impl r2 P1-D): a restore without a pin; the same route answering twice ---------------
    def lane_tags(self, root=None):
        """A LaneTags of the pinned build (its manifest's build too; root: its cache folder) whose shard reads may
        go to the network (a fetcher set: version() answers with CIP off too)."""
        import railtags
        lt = railtags.LaneTags(root, None)
        lt.fetcher = mock.Mock()
        lt.built = PIN
        p = mock.patch.object(lt.manifest, "build", side_effect=lambda: lt.manifest.built)
        p.start()
        self.addCleanup(p.stop)
        return lt

    def misses(self, reason):
        return decisions.route_misses()[reason]

    def restored_under(self, reader):
        """CELL joined here from the cached-empty weekly shard (CIP lacked the cell), kept by roadlayercache; a
        later process with CIP reader reader (None: CIP off) and the pinned build's weekly shard populated, its
        slice the archive's: (facts before the restore, after it, NEXT's after, has_item after)."""
        import cip
        import mapcells
        import mapdata
        import railtags
        import roadlayercache
        key = mapcells.CellKey(*CELL)
        f, _sl = self.joined_weekly_empty(self.lt)
        d = os.path.join(self.dir, "dec", "c.dec")
        self.assertGreater(roadlayercache.store(d, "k", f, []), 0)
        lt2 = self.lane_tags()
        lt2.shards[self.weekly] = lane_shard()
        store2 = decisions.Store(os.path.join(self.dir, "player2"), sources={"rails": None, "lanes": lt2})
        md = mapdata.MapData.__new__(mapdata.MapData)
        md.lane_tags, md.rail_tags = lt2, None
        md._dec_dir = lambda k, layer: d
        md._dec_stamp = lambda layer, cell: None
        with mock.patch.object(cip, "any_reader", lambda: reader), mock.patch.object(railtags, "ON", True):
            before = self.facts_of(CELL, store2)
            n0 = self.misses("restored")
            g = md._dec_load(key, "roads", "k")
            self.assertIsNotNone(g)
            self.assertEqual(g.__dict__.get("_lanes_built"), PIN)
            got = (before, self.facts_of(CELL, store2), self.facts_of(NEXT, store2),
                   store2.has_item(VERSIONS, CELL, facts_item(CELL), decisions.RING_FACTS))
            self.assertGreater(self.misses("restored"), n0, "counted as a restored miss")
        return got

    def test_r11r2_restored_with_cip_off_misses(self):
        self.assertEqual(self.restored_under(None), (self.data, None, None, False),
                         "CIP off in the later process: the restored layer's join route is still unknown")

    def test_r11r2_restored_with_unreadable_index_misses(self):
        from types import SimpleNamespace
        r = SimpleNamespace(data_builds=lambda: None, loaded_data_builds=lambda: None)
        self.assertEqual(self.restored_under(r), (self.data, None, None, False),
                         "CIP on, its build index unreadable (no pin): the restore still counts")

    def test_r11r2_restored_with_index_without_pin_misses(self):
        self.assertEqual(self.restored_under(FakeReader({"rails": "r-pin"})), (self.data, None, None, False),
                         "a loaded index that pins no lane build: the restore still counts")

    def test_r11r2_same_route_answers_twice_misses(self):
        """Two cold reads of one weekly shard at once: the first's NotFound installs {}, a layer joins it, the
        second's populated answer replaces it. Its route is still "weekly", but not the content the layer read."""
        import gzip
        import mapcells
        import mapdata
        import netfetch
        key = mapcells.CellKey(*CELL)
        lt = self.lane_tags(os.path.join(self.dir, "c"))
        store = decisions.Store(os.path.join(self.dir, "p"), sources={"rails": None, "lanes": lt})
        self.cip.pop(str(key))              # (CIP lacks the cell: its joins read the weekly shard)
        body = gzip.compress(json.dumps(lane_shard()).encode())
        main = threading.current_thread()
        entered, gate = threading.Event(), threading.Event()

        def get(rel, kind="demand"):
            if threading.current_thread() is not main:
                entered.set()
                gate.wait(10)
                return body
            raise netfetch.NotFound(rel)
        lt.get = get
        th = threading.Thread(target=lt.shard, args=self.weekly)
        th.start()
        self.assertTrue(entered.wait(10), "the second read past the memory lookup, at the network")
        f = features([[(0.0, 0.0), (30.0, 0.0)]], ["residential"])
        md = mapdata.MapData.__new__(mapdata.MapData)
        md.lane_tags = lt
        md._lanes(key, "roads", f)          # (the first read: NotFound, {} installed and joined)
        self.assertEqual(f.__dict__.get("_lanes_built"), PIN)
        self.assertEqual(lt.shards[self.weekly], {})
        gate.set()
        th.join(10)
        self.assertIn("ways", lt.shards[self.weekly], "the second read's populated answer replaced it")
        n0 = self.misses("changed")
        self.assertIsNone(self.facts_of(CELL, store), "the layer held read {}: no hit by the populated digest")
        self.assertIsNone(self.facts_of(NEXT, store), "CELL is in NEXT's ring too")
        self.assertGreater(self.misses("changed"), n0, "counted as a changed-content miss")
        lt.clear_memory()                   # (shed: read back from disk, the second's file; still not the layer's)
        self.assertIsNone(self.facts_of(CELL, store))

    def test_r11r2_weekly_join_reread_same_file_still_hits(self):
        """Not over-conservative: a layer joined from a weekly shard keeps its hits when the shard is shed and read
        back from the same file on disk (the sidecar this process wrote), and in a later process reading that file."""
        import gzip
        import mapcells
        import mapdata
        key = mapcells.CellKey(*CELL)
        root = os.path.join(self.dir, "c")
        body = gzip.compress(json.dumps(lane_shard()).encode())
        self.cip.pop(str(key))
        for i in range(2):                  # (this process, then a later one on the same cache folder)
            lt = self.lane_tags(root)
            lt.get = lambda rel, kind="demand": body
            store = decisions.Store(os.path.join(self.dir, f"p{i}"), sources={"rails": None, "lanes": lt})
            f = features([[(0.0, 0.0), (30.0, 0.0)]], ["residential"])
            md = mapdata.MapData.__new__(mapdata.MapData)
            md.lane_tags = lt
            md._lanes(key, "roads", f)
            self.assertEqual(f.__dict__.get("_lanes_built"), PIN)
            self.assertEqual(self.facts_of(CELL, store), self.data, "joined from the weekly shard: its digest")
            lt.clear_memory()
            self.assertEqual(self.facts_of(CELL, store), self.data, "read back from the same file: still a hit")
            self.assertEqual(lt.join_routes(key), lt.ROUTE_WEEKLY)

    def test_r11r2_ledger_overflow_refuses_and_counts(self):
        import mapcells
        self.assertEqual(self.facts_of(CELL), self.data, "before: a hit")
        self.lt.ROUTES_MAX = 4
        for i in range(5):                  # (far cells joined: past the cap)
            self.lt.note_join(mapcells.CellKey(14, CELL[1] + 40 + i, CELL[2]), "cip")
        n0 = self.misses("overflow")
        self.assertIsNone(self.facts_of(CELL), "the ledger overflowed: no cell's joins known any more, no hit")
        self.assertFalse(self.store.has_item(VERSIONS, CELL, facts_item(CELL), decisions.RING_FACTS))
        self.assertGreater(self.misses("overflow"), n0, "counted as an overflow miss")
        self.lt.note_join(mapcells.CellKey(*CELL), "cip")
        self.assertIsNone(self.facts_of(CELL), "for the process's life")

    def test_r11r2_mixed_routes_counted(self):
        import mapcells
        key = mapcells.CellKey(*CELL)
        self.lt.note_join(key, "cip")
        self.lt.note_join(key, "weekly")
        n0 = self.misses("mixed")
        self.assertIsNone(self.facts_of(CELL))
        self.assertGreater(self.misses("mixed"), n0)

    # --- R11 round 3 (Codex impl r3 P1-D.1, P1-D.3, P2): the route from the ledger; content tokens; best-effort ----
    def test_r11r3_pin_appears_between_route_decisions_misses(self):
        """A layer joined from the empty weekly shard (its ledger: weekly only) while the lookup's first pin query
        finds none and of_cell_route's finds the pin (the index readable meanwhile): the route is the ledger's, never
        the CIP slice by of_cell's order."""
        import mapcells
        import mapdata
        key = mapcells.CellKey(*CELL)
        self.lt.built = PIN
        with self.lt.lock:                  # (the pinned build's shard, read empty: an identified answer)
            self.lt._install(self.weekly, {}, ("t", "empty"), PIN)
        sl = self.cip.pop(str(key))
        f = features([[(0.0, 0.0), (30.0, 0.0)]], ["residential"])
        md = mapdata.MapData.__new__(mapdata.MapData)
        md.lane_tags = self.lt
        md._lanes(key, "roads", f)
        self.assertEqual(f.__dict__.get("_lanes_built"), PIN)
        self.assertEqual(self.lt.join_record(key), (self.lt.ROUTE_WEEKLY, ("t", "empty")), "weekly only, identified")
        self.cip[str(key)] = sl             # (CIP has the cell's populated slice: the archive's digest)
        real = self.lt.cip_pin
        asked = []

        def pin(network=True):
            if sys._getframe(1).f_code.co_name == "_routed_shard":
                asked.append("absent")
                return None, None           # (the lookup's first question: the index not readable)
            asked.append("present")
            return real(network)
        self.lt.cip_pin = pin
        self.cip_reads.clear()
        self.assertIsNone(self.facts_of(CELL), "the layer held read the empty weekly shard: no hit by CIP's slice")
        self.assertIn("absent", asked)
        self.assertNotIn(CELL, self.cip_reads, "the CIP slice of a weekly-joined cell not read")
        self.assertIsNone(self.facts_of(NEXT), "CELL is in NEXT's ring too")
        self.assertEqual(self.lt.join_record(key)[0], self.lt.ROUTE_WEEKLY, "the weekly join still held")

    def test_r11r3_inplace_rewrite_same_metadata_misses(self):
        """The weekly answer's token is its content's: a sidecar rewritten in place (same inode, same length, its
        mtime put back) with the archive's content after a shed is not the answer the held layer read."""
        import gzip
        import mapcells
        import mapdata
        import railtags
        key = mapcells.CellKey(*CELL)
        self.cip.pop(str(key))
        root = os.path.join(self.dir, "c")
        lt = self.lane_tags(root)
        lt.get = lambda rel, kind="demand": gzip.compress(json.dumps(lane_shard(lanes_101="3")).encode())
        store = decisions.Store(os.path.join(self.dir, "p"), sources={"rails": None, "lanes": lt})
        f = features([[(0.0, 0.0), (30.0, 0.0)]], ["residential"])
        md = mapdata.MapData.__new__(mapdata.MapData)
        md.lane_tags = lt
        md._lanes(key, "roads", f)
        self.assertEqual(f.__dict__.get("_lanes_built"), PIN)
        self.assertIsNone(self.facts_of(CELL, store), "joined from other tags than the archive's: a miss")
        side = [str(p) for p in Path(root).rglob("*" + railtags.IDX_SUFFIX)]
        self.assertEqual(len(side), 1)
        side = side[0]
        other = self.lane_tags(os.path.join(self.dir, "o"))
        other.get = lambda rel, kind="demand": gzip.compress(json.dumps(lane_shard()).encode())
        other.shard(*self.weekly)
        good = Path(next(Path(self.dir, "o").rglob("*" + railtags.IDX_SUFFIX))).read_bytes()
        st = os.stat(side)
        self.assertEqual(len(good), st.st_size, "equal length (one digit of one tag)")
        with open(side, "r+b") as fh:       # (in place: the inode kept)
            fh.write(good)
            fh.truncate()
        os.utime(side, ns=(st.st_atime_ns, st.st_mtime_ns))
        st2 = os.stat(side)
        self.assertEqual((st2.st_dev, st2.st_ino, st2.st_size, st2.st_mtime_ns),
                         (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns), "every metadata field the same")
        lt.clear_memory()
        n0 = self.misses("changed")
        self.assertIsNone(self.facts_of(CELL, store), "the file's content is not what the held layer read")
        self.assertGreater(self.misses("changed"), n0, "counted as a changed-content miss")

    def test_r11r3_token_failure_keeps_shard_and_join(self):
        """Token bookkeeping is best effort (witness off): a token that cannot be had keeps the shard read from disk
        or just downloaded, no network read, the same join; the cell's ledger unknown (no archive hit)."""
        import gzip
        import mapcells
        import mapdata
        import railtags
        import joinwit
        self.assertFalse(joinwit.ON)
        key = mapcells.CellKey(*CELL)
        self.cip.pop(str(key))
        body = gzip.compress(json.dumps(lane_shard()).encode())
        n = [0]

        def joined(root, fail):
            lt = self.lane_tags(root)
            calls = []
            lt.get = lambda rel, kind="demand": (calls.append(rel), body)[1]
            n[0] += 1
            store = decisions.Store(os.path.join(self.dir, "p", str(n[0])), sources={"rails": None, "lanes": lt})
            f = features([[(0.0, 0.0), (30.0, 0.0)]], ["residential"])
            f.attrs["src_record"] = np.array(["w101@1"])
            md = mapdata.MapData.__new__(mapdata.MapData)
            md.lane_tags = lt
            p = mock.patch.object(railtags, self.TOKEN_HOOK, side_effect=OSError("token")) if fail else None
            if p:
                p.start()
            try:
                md._lanes(key, "roads", f)
            finally:
                if p:
                    p.stop()
            attrs = {k: [None if v is None else str(v) for v in np.asarray(f.attrs[k], object)]
                     for k in sorted(f.attrs) if k.startswith("osm_")}
            return (f.__dict__.get("_lanes_built"), attrs, calls, self.facts_of(CELL, store),
                    lt.join_record(key)[0] & lt.ROUTE_CHANGED)
        want = joined(os.path.join(self.dir, "ctl"), False)
        self.assertEqual(want[0], PIN)
        self.assertTrue(want[1], "the control join set lane columns")
        self.assertEqual((want[3], want[4]), (self.data, 0), "no failure: a hit")
        root = os.path.join(self.dir, "t")
        got = joined(root, True)            # (downloaded: written, kept, joined)
        self.assertEqual(got[:3], want[:3], "the join as without the error")
        self.assertEqual((got[3], bool(got[4])), (None, True), "its token unknown: no archive hit")
        gz = list(Path(root).rglob("*.json.gz"))
        self.assertEqual(len(gz), 1, "the downloaded shard kept on disk")
        for p in Path(root).rglob("*" + railtags.IDX_SUFFIX):
            p.unlink()                      # (the gz file read back)
        got = joined(root, True)
        self.assertEqual(got[:2], want[:2])
        self.assertEqual(got[2], [], "read from disk: no network read")
        self.assertEqual((got[3], bool(got[4])), (None, True))
        joined(root, False)                 # (the sidecar written again)
        self.assertTrue(list(Path(root).rglob("*" + railtags.IDX_SUFFIX)))
        got = joined(root, True)            # (the sidecar read back)
        self.assertEqual(got[:2], want[:2])
        self.assertEqual(got[2], [], "read from disk: no network read")
        self.assertEqual((got[3], bool(got[4])), (None, True))

    TOKEN_HOOK = "_content_token"     # (the token alone fails: the read of the bytes did not)

    def test_marker_cell_memo_kept(self):
        self.assertEqual(self.facts_of(CELL), self.data)
        self.assertEqual({k[2] for k in self.store._slices}, {MARK}, "only the marker cell memoized")
        seen = []
        real = decisions.slice_digest

        def spy(sources, cell, ids, fetch=True, joinfree=False):
            seen.append(tuple(cell))
            return real(sources, cell, ids, fetch, joinfree=joinfree)
        with mock.patch.object(decisions, "slice_digest", spy):
            self.assertEqual(self.facts_of(CELL), self.data)
        self.assertNotIn(MARK, seen, "the marker's digest from the memo")
        self.assertIn(CELL, seen, "a list cell's slice read again")

    def test_has_item_cold_opens_no_manifest(self):
        self.fetch_block()
        self.reader.loaded = False          # (CIP on, its build index not read yet: the pin unknown offline)
        self.assertEqual(self.lt.cip_pin(network=False), (self.reader, None))
        self.assertFalse(self.store.has_item(VERSIONS, CELL, facts_item(CELL), decisions.RING_FACTS))
        self.assertEqual(self.store._slices, {})

    def test_reader_loaded_data_builds(self):
        import types

        import cip
        r = cip.Reader.__new__(cip.Reader)
        r._lock, r._arch = threading.Lock(), {}
        self.assertIsNone(r.loaded_data_builds(), "no archive: unknown")
        r._arch[cip.ARCHIVE] = types.SimpleNamespace(meta=None)
        self.assertIsNone(r.loaded_data_builds(), "its index not read: unknown")
        r._arch[cip.ARCHIVE].meta = {"inputs": {"data": {"lanes": "x"}}}
        self.assertEqual(r.loaded_data_builds(), {"lanes": "x"})
        r._arch[cip.ARCHIVE].meta = {}
        self.assertEqual(r.loaded_data_builds(), {}, "read, nothing pinned: CIP does not slice it")

    def test_marker_ring_hits(self):
        v = dict(VERSIONS, overture="markers")
        ring = decisions.ring(CELL, decisions.RING_FACTS)
        publish(Handler.root, v, {CELL: {facts_item(CELL): (self.data, False)}},
                markers=set(ring) - {CELL}, ids={CELL: ["101"]})
        st = decisions.Store(os.path.join(self.dir, "markers"), sources=OFF)
        self.assertEqual(self.facts_of(CELL, st, v), self.data)

    def test_bad_ways_item_misses(self):
        for name, raw in (("spaced list", b'["101", "102"]'), ("spaced marker", b'{"noways": true}'),
                          ("not json", b"\xff"), ("a number", b"5"), ("other dict", b'{"noways":false}')):
            with self.subTest(name):
                v = dict(VERSIONS, overture=f"bad-{name}")
                publish(Handler.root, v, {CELL: {facts_item(CELL): (self.data, False)}}, ids=self.ids,
                        raw_ways={NEXT: raw})
                st = decisions.Store(os.path.join(self.dir, f"bad{len(name)}"), sources=OFF)
                self.assertIsNone(self.facts_of(CELL, st, v))
        v = dict(VERSIONS, overture="good")
        publish(Handler.root, v, {CELL: {facts_item(CELL): (self.data, False)}}, ids=self.ids)
        self.assertEqual(self.facts_of(CELL, decisions.Store(os.path.join(self.dir, "good"), sources=OFF), v),
                         self.data, "control: the builder's own bytes")

    def test_layercake_client_no_archive_hit(self):
        v = dict(VERSIONS, overture="osm")
        publish(Handler.root, v, {CELL: {facts_item(CELL): (self.data, False)}}, ids=self.ids,
                sources={"rails": None, "lanes": None, "osmtags": OsmSrc("o-build")}, markers={MARK})
        for build, want in (("o-build", self.data), ("layercake", None), ("none", None), (None, None)):
            with self.subTest(build):
                st = decisions.Store(os.path.join(self.dir, f"osm{build}"),
                                     sources={"rails": None, "lanes": None, "osmtags": OsmSrc(build)})
                self.assertEqual(self.facts_of(CELL, st, v), want)
                if want is None:
                    self.assertEqual(st._slices, {}, "refused before any memo")


@unittest.skipUnless(HAVE_RULE2, f"earthfast {decisions.SLICE_NATIVE} (slice rule 2) not built")
class SliceRuleKeyTest(unittest.TestCase):
    def test_slice_rule_in_vkey(self):
        doc = decisions.vkey_doc(VERSIONS)
        self.assertEqual(doc["slice_rule"], fast._ef.DEC_SLICE_RULE)
        self.assertEqual(doc["slice_rule"], 2)
        self.assertEqual(doc["dec"], 2, "decisions.FORMAT stays 2")
        old = dict(doc)
        del old["slice_rule"]
        self.assertNotEqual(hashlib.sha256(decisions.canonical(old)).hexdigest()[:32], decisions.vkey(VERSIONS)[0],
                            "a rule-2 archive never mixes with a rule-1 one")

    VKEY_RULE2 = "f2527037db973eff93a4785778ba1603"      # (the frozen 1.11.4 doc + slice_rule 2; tq557, pinned once)

    def test_vkey_doc_live_default_env(self):
        """PLAN-v6 8 / 9: in a fresh interpreter with a default player's environment (build_decisions.player_env,
        nothing else set), the live vkey doc of 1.11.4's versions is the frozen 1.11.4 doc with only slice_rule 2
        added, and its vkey is the pinned literal; the frozen doc without slice_rule still hashes to 981b95."""
        import subprocess
        from test_decslice import DOC_1114, VKEY_1114
        self.assertEqual(hashlib.sha256(decisions.canonical(DOC_1114)).hexdigest()[:32], VKEY_1114)
        self.assertEqual(VKEY_1114, "981b95b5dc851af80bcc21b5b4fdb8d1")
        rule2 = dict(DOC_1114, slice_rule=2)
        self.assertEqual(hashlib.sha256(decisions.canonical(rule2)).hexdigest()[:32], self.VKEY_RULE2)
        here = Path(__file__).resolve()
        code = ("import json, sys\nsys.path[:0] = [%r, %r]\nimport build_decisions as bd\nbd.player_env()\n"
                "import decisions\nv = json.loads(sys.argv[1])\n"
                "print(json.dumps([decisions.vkey_doc(v), decisions.vkey(v)[0]]))"
                % (str(here.parents[2] / "tools"), str(here.parents[1])))
        env = {k: v for k, v in os.environ.items() if not k.startswith(("BNE_", "BNGE_"))}
        p = subprocess.run([sys.executable, "-I", "-c", code, json.dumps(DOC_1114["versions"])], env=env,
                           capture_output=True, text=True, timeout=300)
        self.assertEqual(p.returncode, 0, p.stderr[-3000:])
        doc, vk = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(doc, rule2, "the live doc moved from 1.11.4's by more than slice_rule (a moved golden: stop)")
        self.assertEqual(vk, self.VKEY_RULE2)

    def test_vkey_doc_requires_native_first(self):
        import types
        with mock.patch.object(fast, "_ef", types.SimpleNamespace(VERSION=decisions.SLICE_NATIVE - 1)):
            with self.assertRaises(fast.NativeMissing):
                decisions.vkey_doc(VERSIONS)
            with self.assertRaises(fast.NativeMissing):
                decisions.vkey_doc(None)


class OsmDigestTest(unittest.TestCase):
    """mapdata.osm_join_digest (PLAN-v6 1.2): the tags in their order (the join keeps the first of two equal
    candidates), each tag set's fields canonical, the extra ways in order, the geometry by way id."""

    def test_osm_digest_follows_tag_order(self):
        import mapdata
        import osmtags
        from test_roads import LAT, LON, M_LAT, M_LON
        bbox = {"bx0": float(LON - 10 / M_LON), "by0": float(LAT - 5 / M_LAT), "bx1": float(LON + 110 / M_LON),
                "by1": float(LAT + 5 / M_LAT)}

        def a9():
            return dict(bbox, name="Main", lanes=6)

        def a10():
            return dict(bbox, name="Main", lanes=2)

        def joined(tags):
            f = features([[(0, 0), (100, 0)]], ["primary"])
            f.attrs["src_record"] = np.array(["r7@1"])
            f.attrs["name"] = np.array(["Main"])
            osmtags.join(f, tags)
            return float(f.attrs["osm_lanes"][0])
        a, b = {9: a9(), 10: a10()}, {10: a10(), 9: a9()}
        da, db = mapdata.osm_join_digest(a, [], {}), mapdata.osm_join_digest(b, [], {})
        la, lb = joined(a), joined(b)
        self.assertNotEqual(la, lb, "sanity: the join's answer follows the order")
        self.assertEqual({la, lb}, {6.0, 2.0})
        self.assertNotEqual(da, db, "so does the digest")

    def test_osm_digest_canonical_where_order_is_not_read(self):
        import mapdata
        t1 = {9: {"lanes": 2, "name": "A"}, 4: {"oneway": "yes"}}
        t2 = {9: {"name": "A", "lanes": 2}, 4: {"oneway": "yes"}}
        geom = {5: [[1.0, 2.0]], 3: [[0.5, 0.5]]}
        d = mapdata.osm_join_digest(t1, [{"b": 1, "a": 2}], geom)
        self.assertEqual(d, mapdata.osm_join_digest(t2, [{"a": 2, "b": 1}], dict(sorted(geom.items()))))
        self.assertEqual(len(d), 32)
        self.assertNotEqual(d, mapdata.osm_join_digest(t1, [{"a": 2, "b": 1}, {"c": 3}], geom), "ways count")
        self.assertNotEqual(d, mapdata.osm_join_digest(t1, [{"b": 1, "a": 2}], {}), "geometry")


@unittest.skipUnless(HAVE, f"earthfast {decisions.NATIVE} not built")
class StaleManifestTest(unittest.TestCase):
    """A version's manifest (or its "none built" marker) past its time to live is used when its refresh fails
    (offline, an HTTP error, a malformed answer): no build faulted (revisit.fault), asked again after NET_RETRY_S, then
    twice as long; an answer replaces the copy. Without any copy a failure is a missing input, as before. lidarz.Store
    is a decisions.Store (the same code)."""

    def test_stale_manifest_if_error(self):
        import time
        import netfetch
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        p = mock.patch.dict(os.environ, {"BNGE_DECISIONS_PUBKEY": fast._ef.dec_public_key(SEED).hex()})
        p.start()
        self.addCleanup(p.stop)
        vk = publish(os.path.join(d, "cdn"), VERSIONS, {}, blocks=[(1, 2)])
        body = Path(d, "cdn", f"d{decisions.FORMAT}", vk, "manifest.bngm").read_bytes()

        class Site:
            def __init__(self):
                self.calls, self.answer = [], netfetch.Offline

            def get(self, url, kind="demand", lane=None):
                self.calls.append(url)
                if isinstance(self.answer, type):
                    raise self.answer(f"down: {url}", url, "cdn")
                return mock.Mock(body=self.answer)
        want = {(1, 2): "0" * decisions.HASH_HEX}
        for answer in (netfetch.Offline, netfetch.FetchFailed, b"not a manifest"):
            site = Site()
            site.answer = answer
            store = decisions.Store(os.path.join(d, "cache"), fetcher=site, base="http://cdn.invalid")
            path = os.path.join(store._dir(vk), store.MANIFEST)
            decisions._write(path, body)
            old = time.time() - decisions.MANIFEST_TTL_S - 60
            os.utime(path, (old, old))
            f0 = revisit.faults()
            with revisit.scope() as b:
                self.assertEqual(store.manifest(vk), want, "the stale copy")
                self.assertEqual(store.manifest(vk), want)
            self.assertEqual(len(site.calls), 1, "asked once")
            self.assertTrue(b.complete, f"{answer}: no build short ({b.why_not()})")
            self.assertEqual(revisit.faults(), f0)
            self.assertAlmostEqual(store._man[vk][1] - time.monotonic(), decisions.NET_RETRY_S, delta=5)
        store._man[vk] = (want, 0.0)            # (its time passed)
        site.answer = netfetch.Offline
        self.assertEqual(store.manifest(vk), want)
        self.assertEqual(len(site.calls), 2, "asked again")
        self.assertAlmostEqual(store._man[vk][1] - time.monotonic(), 2 * decisions.NET_RETRY_S, delta=5,
                               msg="then after twice as long")
        store._man[vk] = (want, 0.0)
        site.answer = body
        self.assertEqual(store.manifest(vk), want)
        self.assertLess(time.time() - os.path.getmtime(path), 60, "the answer kept")
        self.assertEqual(store._man_backoff[vk].failures, 0)
        # a stale "none built" answer: kept the same way
        os.remove(path)
        absent = path + ".absent"
        decisions._write(absent, b"")
        os.utime(absent, (old, old))
        store._man.clear()
        site.answer = netfetch.Offline
        f0 = revisit.faults()
        with revisit.scope() as b:
            self.assertIsNone(store.manifest(vk))
        self.assertTrue(b.complete)
        self.assertEqual(revisit.faults(), f0)
        # nothing on disk: a missing input, as before
        os.remove(absent)
        store._man.clear()
        with revisit.scope() as b:
            self.assertIsNone(store.manifest(vk))
        self.assertFalse(b.complete, "no copy: short, as before")
        self.assertAlmostEqual(store._man[vk][1] - time.monotonic(), decisions.NET_RETRY_S, delta=5)


def _fresh_ns():
    """A new process's namespace (tq557 D3 S7): the memo of revisit.namespace() forgotten."""
    getattr(revisit, "_NS_MEMO", {}).clear()


class _Layer:
    """A roads layer stand-in: only its cell id (roads._fact_cell) is read by the facts' keys."""

    def __init__(self, cell):
        self.__dict__["_bnge_cell"] = (f"{cell[0]}/{cell[1]}/{cell[2]}", "roads", json.dumps(VERSIONS, sort_keys=True))


class NamespaceScopeNoneTest(unittest.TestCase):
    """tq557 D3 commit 1 (S1 scope "none", S6, S7): the archive serves nothing (no plans ever, no facts in scope
    "none"), nothing it answers is stored under any key, and the revisit cache has one namespace per archive state:
    an archive-off run never reads what an archive-on run kept, nor (on a cache that had it on) the entries of before.
    The archive's answers are Store.item / has_item patched: what a matching block would give."""
    EXTRA = (True, False)
    OTHER = (14, 4707, 6245)

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        env = {k: v for k, v in os.environ.items() if k not in (decisions.ENV, "BNGE_DEC_NS")}
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)
        old = revisit.CACHE_DIR
        self.addCleanup(setattr, revisit, "CACHE_DIR", old)
        revisit.CACHE_DIR = self.dir
        roadsurf._entries.clear()
        roadsurf._digests.clear()
        self.addCleanup(roadsurf._digests.clear)
        self.addCleanup(roadsurf._entries.clear)
        decisions._STORES.clear()
        self.addCleanup(decisions._STORES.clear)
        _fresh_ns()
        self.addCleanup(_fresh_ns)
        self.asked = []

        def item(st, versions, cell, key, ring, fetch=True):
            self.asked.append(key)
            return b"ARCHIVE-PLANS" if key.startswith("p/") else json.dumps([{"kind": "archive"}]).encode()
        for p in (mock.patch.object(decisions.Store, "item", item),
                  mock.patch.object(decisions.Store, "has_item", lambda *a, **k: True)):
            p.start()
            self.addCleanup(p.stop)

    def run_as(self, on):
        """A new process of a run with the archive on / off (its namespace decided again)."""
        os.environ[decisions.ENV] = "on" if on else "off"
        decisions._STORES.clear()
        decisions.reset_stats()
        _fresh_ns()

    def pc(self):
        p = plancache.PlanCache(os.path.join(self.dir, "plans", "r"), "w1s1")
        p.persist = (self.dir, (plancache.FRAMES, "w1s1", VERSIONS))
        return p

    def test_on_off_restart_ignores_archive_entries(self):
        """T1: an archive-on run's answers (an archive plan and fact asked for) and its own products (a plan and a fact
        made there): none of them read by the archive-off run after it."""
        self.run_as(True)
        f, g = _Layer(CELL), _Layer(self.OTHER)
        self.pc()._baked(CELL)
        roads._facts_baked(f, "specs", self.EXTRA)
        pc = self.pc()
        self.assertTrue(revisit.store(self.dir, "plans", pc._revisit_key(self.OTHER), {"plans.npz": b"LOCAL"}))
        self.assertTrue(roads._facts_store(g, "specs", self.EXTRA, [{"kind": "local"}]))
        self.assertIsNotNone(self.pc()._kept(self.OTHER), "the on run reads its own products")
        for seen in (False, True):
            with self.subTest(decisions_folder=seen):
                if seen:
                    os.makedirs(os.path.join(self.dir, decisions.SUBDIR), exist_ok=True)
                self.run_as(False)
                pc = self.pc()
                self.assertIsNone(pc._kept(CELL), "the archive's plans")
                self.assertIsNone(pc._kept(self.OTHER), "the on run's plans")
                self.assertIsNone(roads._facts_load(f, "specs", self.EXTRA), "the archive's facts")
                self.assertIsNone(roads._facts_load(g, "specs", self.EXTRA), "the on run's facts")
                self.assertEqual(self.asked, [] if not seen else self.asked, "nothing asked of the archive when off")

    def test_pre_d2_entry_not_read_and_not_deleted(self):
        """T3: an entry under the keys of before on a cache that has had the archive on (its decisions/ folder):
        not read with the archive off; still there (read again once the folder is gone)."""
        self.run_as(False)
        f = _Layer(CELL)
        self.assertTrue(roads._facts_store(f, "specs", self.EXTRA, [{"kind": "old"}]))
        self.assertEqual(roads._facts_load(f, "specs", self.EXTRA), [{"kind": "old"}])
        os.makedirs(os.path.join(self.dir, decisions.SUBDIR))
        _fresh_ns()
        self.assertIsNone(roads._facts_load(f, "specs", self.EXTRA), "a cache that had the archive on")
        shutil.rmtree(os.path.join(self.dir, decisions.SUBDIR))
        _fresh_ns()
        self.assertEqual(roads._facts_load(f, "specs", self.EXTRA), [{"kind": "old"}], "never deleted")

    def test_plans_never_from_archive(self):
        """T4: a block holding the cell's plans: decisions.plans None, has_plans False, the plan cache finds nothing,
        counted plans_local; no revisit entry written."""
        self.run_as(True)
        self.assertIsNone(decisions.plans(self.dir, "w1s1", CELL, VERSIONS))
        self.assertFalse(decisions.has_plans(self.dir, "w1s1", CELL, VERSIONS))
        pc = self.pc()
        self.assertIsNone(pc._baked(CELL))
        self.assertIsNone(pc.load(CELL))
        self.assertFalse(pc.has(CELL))
        self.assertEqual(decisions.stats()["ineligible"]["plans_local"], 1, "the one question asked of decisions")
        self.assertIsNone(revisit.load(self.dir, "plans", pc._revisit_key(CELL)))
        self.assertFalse([k for k in self.asked if k.startswith("p/")], "no plans item ever looked up")

    def test_facts_not_served_in_scope_none(self):
        """Scope "none": no facts from the archive either, and nothing kept."""
        self.run_as(True)
        f = _Layer(CELL)
        self.assertEqual(decisions.SCOPE, "none")
        self.assertIsNone(decisions.facts(self.dir, f.__dict__["_bnge_cell"], "specs", list(self.EXTRA)))
        self.assertIsNone(roads._facts_baked(f, "specs", self.EXTRA))
        self.assertIsNone(revisit.load(self.dir, "cellfacts", roads._facts_key(f, "specs", self.EXTRA)))
        self.assertEqual(self.asked, [])

    def test_archive_off_creates_no_decisions_folder(self):
        """T5 (guard): a start's namespace and prune, a planned cell's questions, a layer's facts: no decisions/."""
        self.run_as(False)
        ns = getattr(revisit, "namespace", tuple)     # (a guard: the code before D3 has none)
        ns()
        decisions.prune(self.dir)
        pc = self.pc()
        self.assertIsNone(pc.load(CELL))
        self.assertFalse(pc.has(CELL))
        self.assertIsNone(decisions.plans(self.dir, "w1s1", CELL, VERSIONS))
        self.assertIsNone(roads._facts_load(_Layer(CELL), "specs", self.EXTRA))
        self.assertIsNone(decisions.prefetch_near(self.dir, VERSIONS, 39.28, -76.6) or None)
        self.assertFalse(os.path.exists(os.path.join(self.dir, decisions.SUBDIR)))
        self.assertEqual(ns(), ())

    def test_dec_namespace_not_shared_by_mpshare(self):
        """T6: plans kept in an archive-on run are not offered to a BeamMP session; an off run's are (control)."""
        import mpshare
        for on, calls in ((True, 0), (False, 1)):
            with self.subTest(on=on):
                self.run_as(on)
                with mock.patch.object(mpshare, "active", lambda c: True), \
                        mock.patch.object(mpshare, "note_built") as nb:
                    self.assertTrue(self.pc().store(CELL, [], [], [], [], persist=True))
                self.assertEqual(nb.call_count, calls)


if __name__ == "__main__":
    unittest.main()


RAIL_BODY = {"ways": {"11": {"railway": "rail", "gauge": "1435"}}, "nodes": []}


class EvidenceTest(unittest.TestCase):
    """tq557 D3 commit 2 (S3, S8): each roads layer carries the evidence of its weekly joins, per dataset on, written
    while it is decoded (feats._bnge_joinev {"rails": [...], "lanes": [...]}, entries appended): ("none",) nothing of the
    dataset to join, ("skipped", why) applicable but not joined, ("joined", route, answer id of the answer read). A layer
    restored from roadlayercache has none. The evidence changes no byte of anything made or kept (T11)."""

    def setUp(self):
        import cip
        import railtags
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        for p in (mock.patch.object(railtags, "ON", True), mock.patch.object(cip, "any_reader", lambda: None)):
            p.start()
            self.addCleanup(p.stop)
        self.n = 0

    def tags(self, cls, shard, build=PIN):
        """A fresh cls (LaneTags / RailTags) of weekly build build whose network answer is shard (None: unreachable)."""
        import gzip
        self.n += 1
        t = cls(os.path.join(self.dir, f"c{self.n}"), None)
        t.fetcher = mock.Mock()
        t.built = build
        p = mock.patch.object(t.manifest, "build", side_effect=lambda: t.manifest.built)
        p.start()
        self.addCleanup(p.stop)

        def get(rel, kind="demand"):
            if shard is None:
                raise OSError("unreachable")
            return gzip.compress(json.dumps(shard).encode())
        t.get = get
        return t

    def md(self, lanes=None, rails=None):
        import mapdata
        md = mapdata.MapData.__new__(mapdata.MapData)
        md.lane_tags, md.rail_tags = lanes, rails
        return md

    @staticmethod
    def road():
        f = features([[(0.0, 0.0), (30.0, 0.0)]], ["residential"])
        f.attrs["src_record"] = np.array(["w101@1"])
        return f

    @staticmethod
    def mixed():
        f = features([[(0.0, 0.0), (30.0, 0.0)], [(0.0, 10.0), (30.0, 10.0)]], ["residential", "standard_gauge"],
                     subtypes=["road", "rail"])
        f.attrs["src_record"] = np.array(["w101@1", "w11@1"])
        return f

    @staticmethod
    def ev(f):
        return f.__dict__.get("_bnge_joinev")

    def test_evidence_states(self):
        import lanesections
        import mapcells
        import railtags
        key = mapcells.CellKey(*CELL)
        lt, rt = self.tags(railtags.LaneTags, lane_shard()), self.tags(railtags.RailTags, RAIL_BODY)
        md = self.md(lt, rt)
        # (no row of the dataset's subtype: proven unnecessary)
        f = self.road()
        md._rails(key, "roads", f)
        self.assertEqual(self.ev(f), {"rails": [("none",)]})
        rail = features([[(0.0, 0.0), (30.0, 0.0)]], ["standard_gauge"], subtypes=["rail"])
        md._lanes(key, "roads", rail)
        self.assertEqual(self.ev(rail), {"lanes": [("none",)]})
        # (no build known: not joined)
        f = self.road()
        md._lanes(key, "roads", f, built=None)
        self.assertEqual(self.ev(f), {"lanes": [("skipped", "nobuild")]})
        # (the shard unreachable: the join's False)
        f = self.road()
        self.md(self.tags(railtags.LaneTags, None))._lanes(key, "roads", f)
        self.assertIsNone(f.__dict__.get("_lanes_built"))
        self.assertEqual(self.ev(f), {"lanes": [("skipped", "unreachable")]})
        # (the join raised)
        f = self.road()
        bad = self.tags(railtags.LaneTags, lane_shard())
        bad.join = mock.Mock(side_effect=RuntimeError("join"))
        self.md(bad)._lanes(key, "roads", f)
        self.assertEqual(self.ev(f), {"lanes": [("skipped", "error")]})
        # (joined: the route and the identity of the answer the join read)
        f = self.mixed()
        md._rails(key, "roads", f)
        md._lanes(key, "roads", f)
        self.assertEqual(f.__dict__.get("_lanes_built"), PIN)
        sl, sr = lt.of_cell(key), rt.of_cell(key)
        al, ar = lt.answer_id(key, sl, "weekly"), rt.answer_id(key, sr, "weekly")
        self.assertIsNotNone(al)
        self.assertIsNotNone(ar)
        self.assertEqual(self.ev(f), {"lanes": [("joined", "weekly", al)], "rails": [("joined", "weekly", ar)]})
        md._lanes(key, "roads", f)          # (the same build again: no join, no entry)
        self.assertEqual(len(self.ev(f)["lanes"]), 1)
        # (a dataset off: no entry for it)
        f = self.road()
        self.md(lt, None)._rails(key, "roads", f)
        self.assertIsNone(self.ev(f))
        # (the lane-section split's new layer keeps the joins' state, the evidence with it)
        self.assertIn("_bnge_joinev", lanesections.KEPT)
        # (a layer restored from roadlayercache: no evidence)
        import roadlayercache
        f = self.mixed()
        md._rails(key, "roads", f)
        md._lanes(key, "roads", f)
        self.assertTrue(self.ev(f))
        d = os.path.join(self.dir, "dec", "c.dec")
        self.assertGreater(roadlayercache.store(d, "k", f, []), 0)
        md2 = self.md(self.tags(railtags.LaneTags, lane_shard()), self.tags(railtags.RailTags, RAIL_BODY))
        md2._dec_dir = lambda k, layer: d
        md2._dec_stamp = lambda layer, cell: None
        g = md2._dec_load(key, "roads", "k")
        self.assertIsNotNone(g)
        self.assertEqual(g.__dict__.get("_lanes_built"), PIN)
        self.assertIsNone(self.ev(g), "restored: no evidence of its joins")

    @unittest.skipUnless(HAVE, f"earthfast {decisions.NATIVE} not built")
    def test_evidence_changes_no_bytes(self):
        """The roadlayercache file, the layer's arrays and the builder's join witness lines are the same with the
        evidence code path and with it a no-op."""
        import joinwit
        import mapcells
        import railtags
        import roadlayercache
        key = mapcells.CellKey(*CELL)

        def run(noop):
            wd = tempfile.mkdtemp(dir=self.dir)
            joinwit._reset()
            with mock.patch.object(joinwit, "DIR", wd), mock.patch.object(joinwit, "ON", True), \
                    mock.patch.object(railtags, "_joinev", (lambda *a, **k: None) if noop else railtags._joinev):
                md = self.md(self.tags(railtags.LaneTags, lane_shard()), self.tags(railtags.RailTags, RAIL_BODY))
                f = self.mixed()
                ctx = joinwit.begin(key, full=True)
                md._rails(key, "roads", f)
                md._lanes(key, "roads", f)
                joinwit.end(ctx, True)
                joinwit.close_file()
            joinwit._reset()
            self.assertEqual(self.ev(f) is None, noop)
            d = os.path.join(wd, "c.dec")
            self.assertGreater(roadlayercache.store(d, "k", f, []), 0)
            kept = {p.name: p.read_bytes() for p in sorted(Path(d).iterdir())}
            self.assertTrue(kept)
            wit = []
            for p in sorted(Path(wd, "wit").glob("*.jsonl")):
                wit += p.read_text(encoding="utf-8").splitlines()
            attrs = {k: [None if v is None else str(v) for v in np.asarray(f.attrs[k], object)] for k in sorted(f.attrs)}
            state = {k: repr(f.__dict__.get(k)) for k in ("_lanes_built", "_rails_built", "_rail_nodes", "_sign_nodes")}
            return kept, wit, attrs, state, decisions.ids_of(f)
        with_ev, without = run(False), run(True)
        self.assertTrue(with_ev[1], "the witness wrote its lines")
        for a, b, what in zip(with_ev, without, ("roadlayercache file", "witness lines", "attrs", "join state", "ids")):
            self.assertEqual(a, b, what)
