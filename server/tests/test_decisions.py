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

DEFAULT_SCOPE = decisions.SCOPE     # (the shipped scope: tests of the island lookup set "island" themselves)


def island_scope(test):
    """Test-only override: decisions.SCOPE "island" for test (the shipped default serves nothing, tq557 iso-A)."""
    p = mock.patch.object(decisions, "SCOPE", "island")
    p.start()
    test.addCleanup(p.stop)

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

    def of_cell_route(self, key, route=None):
        return self.of_cell(key), "weekly"

    def of_cell(self, key):
        self.shards[(key.x >> (key.z - 7), key.y >> (key.z - 7))] = self.sh
        return self.sh

    def answer_id(self, key, sh, via):
        """(route, build, content digest16): client-check verifies identified answers only (Codex r4 P2-5)."""
        if sh is None:
            return None
        doc = json.dumps(sh, sort_keys=True, default=repr).encode("utf-8")
        return via, self.built, hashlib.sha256(doc).digest()[:16]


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
        run = plancache.frames_dir(os.path.join(cache, "plans", "build"))     # (r10/iso1: tq557 iso-F)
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
        """tq557 D3 S2 / S5 / S6: a block holding the layer's facts, the cell's ring not an island (list neighbours)
        and the layer without join evidence: nothing given, and nothing kept."""
        cell = "14/4686/6270"
        cid = (cell, "roads", json.dumps(VERSIONS, sort_keys=True))
        extra = (True, False)
        data = json.dumps([{"kind": "x"}]).encode()
        publish(Handler.root, VERSIONS, {(14, 4686, 6270): {decisions.facts_key("roads", "specs", list(extra), cell):
                                                             (data, False)}})
        cache = os.path.join(self.dir, "factsplayer")
        revisit.CACHE_DIR = cache
        Handler.hits = []
        decisions.reset_stats()
        self.addCleanup(decisions.reset_stats)
        island_scope(self)       # (the island checks: the shipped scope "none" asks nothing at all)

        class F:
            pass
        f = F()
        f.__dict__["_bnge_cell"] = cid
        self.assertIsNone(roads._facts_baked(f, "specs", extra))
        self.assertIsNone(roads._facts_baked(f, "ranges", None))
        self.assertIsNone(revisit.load(cache, "cellfacts", roads._facts_key(f, "specs", extra)), "nothing kept")
        self.assertEqual(decisions.stats()["ineligible"]["not_island"], 2, "not an island: both lookups")
        self.assertEqual(decisions.stats()["hits"], 0)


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

    def test_marker_cell_memo_kept(self):
        self.assertEqual(self.facts_of(CELL), self.data)
        self.assertEqual({k[2] for k in self.store._slices}, {MARK}, "only the marker cell memoized")
        seen = []
        real = decisions.slice_digest

        def spy(sources, cell, ids, fetch=True, joinfree=False, pick=None):
            seen.append(tuple(cell))
            return real(sources, cell, ids, fetch, joinfree=joinfree, pick=pick)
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
    VKEY_LIVE = "2d9761edfcad66c9ba265ebcdf065c24"      # (the same with PLANS_FORMAT 194 and FACTS_FORMAT 70)

    def test_vkey_doc_live_default_env(self):
        """PLAN-v6 8 / 9: in a fresh interpreter with a default player's environment (build_decisions.player_env,
        nothing else set), the live vkey doc of 1.11.4's versions is the frozen 1.11.4 doc with only slice_rule 2
        added and the plans' and the facts' formats moved, and its vkey is the pinned literal; the frozen doc without
        slice_rule still hashes to 981b95."""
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
        # (PLANS_FORMAT 194 and FACTS_FORMAT 70, bridges past an underpass; 193 and 69, the seventh tunnel batch; 192, a short lid at a tunnel's end; 191 and FACTS_FORMAT 68, one tunnel network from every map cell and the fifth tunnel batch; 190, the ninth bridge batch; 189 and FACTS_FORMAT 67, the outside contributors' batch: PRs #1595 and #1799; before it FACTS_FORMAT 64 and PLANS_FORMAT 187: a merged road's own lanes, GitHub #1768, motorway lanes 3.7 m wide,
        # GitHub #1785, the fourth tunnel batch (185), the eighth bridge batch (186), and roads through a lowered junction and ramps' mapped widths; the archives made before them are
        # not read)
        self.assertEqual((rule2["plans"], rule2["facts"]), ("114.35", 35))
        live = dict(rule2, plans="194.70", facts=70)
        self.assertEqual(doc, live, "the live doc moved from 1.11.4's by more than slice_rule and the two formats "
                                    "(a moved golden: stop)")
        self.assertEqual(vk, self.VKEY_LIVE)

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
        island_scope(self)       # (the archive-on run's answers below: scope "island", the test override)

        def item(st, versions, cell, key, ring, fetch=True):
            self.asked.append(key)
            return b"ARCHIVE-PLANS" if key.startswith("p/") else json.dumps([{"kind": "archive"}]).encode()
        def facts_item(st, versions, cell, key, feats, fetch=True):
            return item(st, versions, cell, key, decisions.RING_FACTS, fetch)
        for p in (mock.patch.object(decisions.Store, "item", item),
                  mock.patch.object(decisions.Store, "facts_item", facts_item),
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
        self.assertEqual(len(self.asked), 1, "the on run asked the archive for the fact (scope island)")
        self.asked.clear()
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

    def test_island_epoch1_products_not_read_by_none_epoch2(self):
        """tq557 iso-C (Codex r5 P1-1): a cache from the ISLAND-capable build (fc0e80793: DEC_EPOCH 1, scope island)
        whose archive-on run kept a plan and a fact (products that may stand on archive answers), and, archive off on
        that cache, a decseen run's: the isolation-only build (scope none, DEC_EPOCH 2) restarted on it, archive on
        and off, reads none of them; nothing deleted (the old build reads them again)."""
        old = 1                                 # (fc0e80793's DEC_EPOCH)
        self.assertGreater(revisit.DEC_EPOCH, old, "the isolation-only release advances the epoch")
        f, g = _Layer(CELL), _Layer(self.OTHER)
        with mock.patch.object(revisit, "DEC_EPOCH", old):
            self.run_as(True)
            self.assertEqual(revisit.namespace(), ("dec", old))
            self.assertEqual(json.loads(roads._facts_baked(f, "specs", self.EXTRA)), [{"kind": "archive"}],
                             "the old build's island hit")
            self.assertTrue(revisit.store(self.dir, "plans", self.pc()._revisit_key(CELL), {"plans.npz": b"ON1"}))
            self.assertTrue(roads._facts_store(f, "specs", self.EXTRA, [{"kind": "measured-on1"}]))
            os.makedirs(os.path.join(self.dir, decisions.SUBDIR), exist_ok=True)
            self.run_as(False)
            self.assertEqual(revisit.namespace(), ("decseen", old))
            self.assertTrue(revisit.store(self.dir, "plans", self.pc()._revisit_key(self.OTHER), {"plans.npz": b"S1"}))
            self.assertTrue(roads._facts_store(g, "specs", self.EXTRA, [{"kind": "seen1"}]))
        files = sorted(str(p) for p in Path(self.dir).rglob("*") if p.is_file())
        with mock.patch.object(decisions, "SCOPE", DEFAULT_SCOPE):
            for on in (True, False):
                with self.subTest(archive_on=on):
                    self.run_as(on)
                    self.assertEqual(revisit.namespace(), ("dec" if on else "decseen", revisit.DEC_EPOCH))
                    pc = self.pc()
                    for cell, lay in ((CELL, f), (self.OTHER, g)):
                        self.assertIsNone(pc._kept(cell), "an epoch-1 plan")
                        self.assertIsNone(roads._facts_load(lay, "specs", self.EXTRA), "an epoch-1 fact")
        self.assertEqual(sorted(str(p) for p in Path(self.dir).rglob("*") if p.is_file()), files, "nothing deleted")
        with mock.patch.object(revisit, "DEC_EPOCH", old):
            self.run_as(True)
            self.assertEqual(roads._facts_load(f, "specs", self.EXTRA), [{"kind": "measured-on1"}], "left untouched")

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
        self.assertEqual(decisions.stats()["ineligible"]["plans_local"], 2,
                         "each plan cache question (PlanCache._baked: _baked, load), not decisions.plans")
        self.assertIsNone(revisit.load(self.dir, "plans", pc._revisit_key(CELL)))
        self.assertFalse([k for k in self.asked if k.startswith("p/")], "no plans item ever looked up")

    def test_facts_not_served_in_scope_none(self):
        """Scope "none": no facts from the archive either, and nothing kept. Scope "island" (D3-3): the archive's
        answer (Store.facts_item's) goes to the asking layer alone, nothing kept under any key."""
        self.run_as(True)
        f = _Layer(CELL)
        self.assertEqual(DEFAULT_SCOPE, "none", "shipped: the archive serves nothing (tq557 iso-A)")
        with mock.patch.object(decisions, "SCOPE", DEFAULT_SCOPE):
            self.assertIsNone(decisions.facts(self.dir, f, f.__dict__["_bnge_cell"], "specs", list(self.EXTRA)))
            self.assertIsNone(roads._facts_baked(f, "specs", self.EXTRA))
        self.assertEqual(self.asked, [])
        self.assertEqual(decisions.stats()["ineligible"]["none"], 2)
        self.assertEqual(json.loads(roads._facts_baked(f, "specs", self.EXTRA)), [{"kind": "archive"}])
        self.assertIsNone(revisit.load(self.dir, "cellfacts", roads._facts_key(f, "specs", self.EXTRA)))
        self.assertEqual(len(self.asked), 1)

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


ISLAND_CID = (f"{CELL[0]}/{CELL[1]}/{CELL[2]}", "roads", json.dumps(VERSIONS, sort_keys=True))
ISLAND_EXTRA = (True, False)
RANGES = {"raw": [[], []], "lvl": [[], []]}


@unittest.skipUnless(HAVE_RULE2, f"earthfast {decisions.SLICE_NATIVE} (slice rule 2) not built")
class IslandLookupTest(unittest.TestCase):
    """tq557 D3 commit 3 (S2, S5; T12-T20): the player's facts lookup. A cell's facts come from the archive only when
    its ring is an island (every other ring cell's w/ record the join-free marker) and the asking layer's own join
    evidence vouches for the answers its joins read (route, answer id, build; the OSM build; the lane-section context
    inside the ring); the item is keyed by the slices of exactly those answers. Every other case: None, counted."""

    tags = EvidenceTest.tags
    md = EvidenceTest.md

    def setUp(self):
        import cip
        import railtags
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.shutdown)
        Handler.root, Handler.hits = os.path.join(self.dir, "cdn"), []
        env = {decisions.ENV: "on", "BNGE_DECISIONS_URL": f"http://127.0.0.1:{self.srv.server_address[1]}",
               "BNGE_DECISIONS_PUBKEY": fast._ef.dec_public_key(SEED).hex()}
        self.reader, self.cip, self.cip_reads = None, {}, []

        def side_json(r, name, key):
            self.cip_reads.append((key.z, key.x, key.y))
            return self.cip.get(str(key))
        for p in (mock.patch.dict(os.environ, env), mock.patch.object(railtags, "ON", True),
                  mock.patch.object(cip, "any_reader", lambda: self.reader),
                  mock.patch.object(cip, "side_json", side_json),
                  mock.patch.object(decisions, "weekly_sources", lambda: self.sources)):
            p.start()
            self.addCleanup(p.stop)
        self.n = 0
        self.lt = self.tags(railtags.LaneTags, lane_shard(), VERSIONS["lanes"])
        self.rt = self.tags(railtags.RailTags, RAIL_BODY, VERSIONS["rails"])
        self.sources = {"rails": self.rt, "lanes": self.lt}
        old = revisit.CACHE_DIR
        self.addCleanup(setattr, revisit, "CACHE_DIR", old)
        revisit.CACHE_DIR = os.path.join(self.dir, "player")
        roadsurf._entries.clear()
        roadsurf._digests.clear()
        self.addCleanup(roadsurf._digests.clear)
        self.addCleanup(roadsurf._entries.clear)
        decisions._STORES.clear()
        self.addCleanup(decisions._STORES.clear)
        decisions.reset_stats()
        self.addCleanup(decisions.reset_stats)
        _fresh_ns()
        self.addCleanup(_fresh_ns)
        self.data = json.dumps([{"kind": "x"}]).encode()
        self.key = __import__("mapcells").CellKey(*CELL)
        island_scope(self)

    def layer(self, lt=None, rt=None):
        """CELL's roads layer (a road w101, a rail w11) joined by the player's tags, as the decode stamps it."""
        f = EvidenceTest.mixed()
        md = self.md(lt or self.lt, rt or self.rt)
        md._rails(self.key, "roads", f)
        md._lanes(self.key, "roads", f)
        f.__dict__["_bnge_cell"] = ISLAND_CID
        f.__dict__["_bnge_ctx"] = ()
        return f

    def publish(self, f, list_cells=(), osm=None, items=None):
        """The builder's block: CELL's specs facts (items: other {key: bytes}) keyed by its ring's slices from the
        builder's own shards (each list cell's CIP slice read back), list_cells' w/ records lists (ids ["555"]), the
        other ring cells join-free markers."""
        import mapcells
        import railtags
        ids = {CELL: decisions.ids_of(f)}
        for c in list_cells:
            ids[c] = ["555"]
        lanes, rails = {}, {}
        for c, its in ids.items():
            k = mapcells.CellKey(*c)
            lanes[c] = railtags.shard_of_slice(railtags.cell_slice(lane_shard(), k, its))
            rails[c] = railtags.shard_of_slice(railtags.cell_slice(RAIL_BODY, k, its))
        sources = {"rails": CellShards(rails), "lanes": CellShards(lanes)}
        if osm is not None:
            sources["osmtags"] = osm
        markers = set(decisions.ring(CELL, decisions.RING_FACTS)) - {CELL} - set(list_cells)
        its = items or {decisions.facts_key("roads", "specs", list(ISLAND_EXTRA), ISLAND_CID[0]): self.data}
        publish(Handler.root, VERSIONS, {CELL: {k: (v, False) for k, v in its.items()}}, sources=sources, ids=ids,
                markers=markers)

    def facts(self, f, kind="specs", extra=ISLAND_EXTRA):
        return decisions.facts(revisit.CACHE_DIR, f, ISLAND_CID, kind, extra)

    def miss(self, why):
        return decisions.stats()["miss"].get(why, 0)

    def test_non_island_fact_misses(self):
        """T12: one list neighbour, a matching item: None, counted ineligible.not_island; the builder's lookup (the
        default pick) finds the item."""
        f = self.layer()
        self.publish(f, list_cells=(NEXT,))
        self.assertIsNone(self.facts(f))
        st = decisions.stats()
        self.assertEqual((st["ineligible"]["not_island"], st["eligible"], st["hits"]), (1, 0, 0))
        key = decisions.facts_key("roads", "specs", list(ISLAND_EXTRA), ISLAND_CID[0])
        self.assertEqual(decisions.store_for(revisit.CACHE_DIR).item(ISLAND_CID[2], CELL, key, decisions.RING_FACTS),
                         self.data, "control: the item is there")

    def test_island_fact_hits_for_evidenced_layer(self):
        """T13."""
        f = self.layer()
        self.assertEqual({n: [e[:2] for e in v] for n, v in f.__dict__["_bnge_joinev"].items()},
                         {"rails": [("joined", "weekly")], "lanes": [("joined", "weekly")]})
        self.publish(f)
        self.assertEqual(self.facts(f), self.data)
        self.assertEqual(roads._facts_load(f, "specs", ISLAND_EXTRA), json.loads(self.data))
        st = decisions.stats()
        self.assertEqual((st["eligible"], st["hits"], st["miss"]), (2, 2, {}))
        self.assertIsNone(revisit.load(revisit.CACHE_DIR, "cellfacts", roads._facts_key(f, "specs", ISLAND_EXTRA)),
                          "the hit kept by no one")

    def test_pin_recovery_held_layer(self):
        """T14 (P1-C): a layer decoded with CIP unreadable and no weekly build (lanes skipped nobuild) is held; CIP
        comes back with the cell's lane data: a fresh layer joined through CIP hits, the held one misses (skipped),
        with no layer read."""
        import railtags
        from types import SimpleNamespace
        self.reader = SimpleNamespace(data_builds=lambda: None, loaded_data_builds=lambda: None)
        held = EvidenceTest.mixed()
        md = self.md(self.lt, self.rt)
        md._rails(self.key, "roads", held)
        md._lanes(self.key, "roads", held, built=None)
        held.__dict__.update(_bnge_cell=ISLAND_CID, _bnge_ctx=())
        self.assertEqual(held.__dict__["_bnge_joinev"]["lanes"], [("skipped", "nobuild")])
        self.reader = FakeReader({"lanes": VERSIONS["lanes"]})
        self.cip[str(self.key)] = railtags.cell_slice(lane_shard(), self.key, decisions.ids_of(held))
        fresh = self.layer()
        self.assertEqual(fresh.__dict__["_bnge_joinev"]["lanes"][0][:2], ("joined", "cip"))
        self.publish(fresh)
        self.assertEqual(self.facts(fresh), self.data, "control: joined through CIP, a hit")
        with mock.patch("mapdata.MapData.cell", side_effect=AssertionError("a layer read")):
            self.assertIsNone(self.facts(held))
        self.assertEqual(self.miss("skipped"), 1)

    def test_second_layer_of_cell_sees_nothing(self):
        """T15: L1's ranges from the archive (no cellfacts entry, no _FACTS_MEM entry of its cell); L2 of the same
        cell restored from roadlayercache: noev, None."""
        import mapdata
        import roadlayercache
        l1 = self.layer()
        rk = decisions.facts_key("roads", "ranges", None, ISLAND_CID[0])
        self.publish(l1, items={rk: json.dumps(RANGES).encode()})
        self.assertEqual(roads._facts_load(l1, "ranges", None), RANGES)
        self.assertIsNone(revisit.load(revisit.CACHE_DIR, "cellfacts", roads._facts_key(l1, "ranges", None)))
        self.assertFalse([k for k in roads._FACTS_MEM if ISLAND_CID[2] in repr(k) and ISLAND_CID[0] in repr(k)])
        d = os.path.join(self.dir, "dec", "c.dec")
        self.assertGreater(roadlayercache.store(d, "k", l1, []), 0)
        md = self.md(self.lt, self.rt)
        md._dec_dir = lambda k, layer: d
        md._dec_stamp = lambda layer, cell: None
        l2 = mapdata.MapData._dec_load(md, self.key, "roads", "k")
        self.assertIsNotNone(l2)
        l2.__dict__["_bnge_cell"] = ISLAND_CID
        self.assertIsNone(roads._facts_load(l2, "ranges", None))
        self.assertEqual(self.miss("noev"), 1)

    def test_answer_changed_after_join(self):
        """T17: the weekly file rewritten after clear_memory (its sidecar gone): changed; a CIP pin appearing after a
        weekly join: the lookup stays on the weekly route (a hit, no CIP slice read); the manifest's build not the pin:
        route."""
        import gzip
        f = self.layer()
        self.publish(f)
        self.reader = FakeReader({"lanes": VERSIONS["lanes"]})
        self.cip[str(self.key)] = {"ways": {}}
        self.cip_reads.clear()
        self.assertEqual(self.facts(f), self.data, "the pin appeared: still the weekly answer the layer read")
        self.assertEqual(self.cip_reads, [], "no CIP slice read")
        self.reader = FakeReader({"lanes": "l-other"})
        self.assertIsNone(self.facts(f))
        self.assertEqual(self.miss("route"), 1)
        self.reader = None
        self.lt.clear_memory()
        import railtags
        mine = [p for p in Path(self.dir).rglob("*.json.gz")
                if p.read_bytes() and json.loads(gzip.decompress(p.read_bytes())).get("ways", {}).get("101")]
        self.assertTrue(mine, "the lane shard kept on disk")
        for p in mine:
            p.write_bytes(gzip.compress(json.dumps(lane_shard(lanes_101="3")).encode()))
        for p in Path(self.dir).rglob("*" + railtags.IDX_SUFFIX):
            p.unlink()
        self.assertIsNone(self.facts(f))
        self.assertEqual(self.miss("changed"), 1)

    def test_ctx_owner_outside_ring_misses(self):
        """T18: the lane-section context read outside ring(C, 1), not whole, or not kept: ctx. The OSM road tags'
        build: joined with the build Store.dep uses, else osm."""
        f = self.layer()
        self.publish(f)
        self.assertEqual(self.facts(f), self.data)
        for ctx in ((("14/4720/6245", True),), ((f"14/{NEXT[1]}/{NEXT[2]}", False),), None):
            if ctx is None:
                del f.__dict__["_bnge_ctx"]
            else:
                f.__dict__["_bnge_ctx"] = ctx
            self.assertIsNone(self.facts(f), ctx)
        self.assertEqual(self.miss("ctx"), 3)
        f.__dict__["_bnge_ctx"] = ((f"14/{NEXT[1]}/{NEXT[2]}", True),)
        self.assertEqual(self.facts(f), self.data, "a neighbour's whole context: a hit")

    def test_osm_build_evidence(self):
        """T18 (OSM): the layer's "osm" evidence and _osm_built must be the OSM build the digests use."""
        import railtags
        osm = OsmSrc(VERSIONS["osmtags"])
        self.sources = {"rails": self.rt, "lanes": self.lt, "osmtags": osm}
        f = self.layer()
        self.publish(f, osm=osm)
        self.assertIsNone(self.facts(f), "no OSM join evidence")
        railtags._joinev(f, "osm", ("joined", VERSIONS["osmtags"]))
        f.__dict__["_osm_built"] = VERSIONS["osmtags"]
        self.assertEqual(self.facts(f), self.data)
        f.__dict__["_osm_built"] = "o2"
        self.assertIsNone(self.facts(f))
        f.__dict__["_osm_built"] = VERSIONS["osmtags"]
        osm.b = "layercake"
        self.assertIsNone(self.facts(f))
        self.assertEqual(self.miss("osm"), 3)

    def test_fallback_copy_has_no_evidence(self):
        """roadsys' fallback copy of a layer (inputs incomplete) carries no evidence or context: noev."""
        import roadsys
        f = self.layer()
        self.publish(f)

        class Reads:
            inputs_complete = False

        class Scope:
            def __enter__(self):
                return Reads()

            def __exit__(self, *a):
                return False
        with mock.patch.object(revisit, "scope", Scope), mock.patch.object(revisit, "fault"):
            g = roadsys._road_layer(lambda k: f, CELL, {})
        self.assertNotIn("_bnge_joinev", g.__dict__)
        self.assertNotIn("_bnge_ctx", g.__dict__)
        self.assertIn("_bnge_joinev", f.__dict__, "the original kept")
        g.__dict__["_bnge_joinev"] = f.__dict__["_bnge_joinev"]
        g.__dict__["_bnge_ctx"] = ()
        self.assertIsNone(decisions.store_for(revisit.CACHE_DIR).facts_item(
            ISLAND_CID[2], CELL, decisions.facts_key("roads", "specs", list(ISLAND_EXTRA), ISLAND_CID[0]), g))
        self.assertEqual(self.miss("noev"), 1)

    def test_default_scope_serves_nothing(self):
        """tq557 iso-A (a): the shipped SCOPE ("none"): an island cell, an evidenced layer, a matching item: no lookup
        serves (decisions.facts, Store.facts_item, roads' facts), each question counted ineligible.none, no block
        asked for; with "island" (the test override) the same lookup hits."""
        self.assertEqual(DEFAULT_SCOPE, "none")
        f = self.layer()
        self.publish(f)
        key = decisions.facts_key("roads", "specs", list(ISLAND_EXTRA), ISLAND_CID[0])
        with mock.patch.object(decisions, "SCOPE", DEFAULT_SCOPE):
            self.assertIsNone(self.facts(f))
            self.assertIsNone(decisions.store_for(revisit.CACHE_DIR).facts_item(ISLAND_CID[2], CELL, key, f))
            self.assertIsNone(roads._facts_load(f, "specs", ISLAND_EXTRA))
        st = decisions.stats()
        self.assertEqual((st["ineligible"].get("none"), st["eligible"], st["hits"], st["miss"]), (3, 0, 0, {}))
        self.assertEqual(Handler.hits, [], "no block fetched")
        self.assertEqual(self.facts(f), self.data, "control: scope island")

    def test_damaged_item_left_on_disk(self):
        """tq557 iso-A (d, Codex r4 P2-7): a block whose facts item does not decompress: the lookup misses (counted
        miss.damaged), the block's file stays on disk (the lookup never deletes), the in-memory block forgotten."""
        f = self.layer()
        self.publish(f)
        self.assertEqual(self.facts(f), self.data)
        st = decisions.store_for(revisit.CACHE_DIR)
        files = sorted(str(p) for p in Path(revisit.CACHE_DIR).rglob("*") if p.is_file())
        self.assertTrue([p for p in files if decisions.SUBDIR in p], "the block is on disk")
        real = fast._ef

        class Damaged:
            def __getattr__(self, n):
                return getattr(real, n)

            def dec_block_item(self, blob, k):
                if k.startswith("f/"):
                    raise ValueError("damaged item")
                return real.dec_block_item(blob, k)
        with mock.patch.object(fast, "_ef", Damaged()):
            self.assertIsNone(self.facts(f))
        self.assertEqual(sorted(str(p) for p in Path(revisit.CACHE_DIR).rglob("*") if p.is_file()), files,
                         "nothing deleted")
        self.assertEqual(self.miss("damaged"), 1)
        self.assertEqual(len(st._mem), 0, "the in-memory block forgotten")
        self.assertEqual(self.facts(f), self.data, "read again from the file kept")

    def test_measured_specs_from_archive_specs_stay_in_dec_namespace(self):
        """T19: specs measured from the archive's specs, stored by the on process: in the archive-on namespace only
        (an archive-off process never loads them)."""
        f = self.layer()
        self.publish(f)
        self.assertEqual(roads._facts_load(f, "specs", ISLAND_EXTRA), json.loads(self.data))
        measured = (True, False, roads.MEASURED_SPECS)
        self.assertTrue(roads._facts_store(f, "specs", measured, [{"kind": "measured"}]))
        self.assertEqual(roads._facts_load(f, "specs", measured), [{"kind": "measured"}], "the on process's own")
        os.environ[decisions.ENV] = "off"
        _fresh_ns()
        self.assertIsNone(roads._facts_load(f, "specs", measured), "an off process cannot load them")
        self.assertIsNone(roads._facts_load(f, "specs", ISLAND_EXTRA))

    def test_restored_layer_causes_no_decode(self):
        """T20: a lookup for a layer without evidence (restored) reads no layer and decodes nothing; the answer the
        same with the archive on and off."""
        import mapdata
        f = self.layer()
        self.publish(f)
        del f.__dict__["_bnge_joinev"]
        d0 = mapdata.decode_stats()
        on = roads._facts_load(f, "specs", ISLAND_EXTRA)
        d_on = mapdata.decode_stats()
        os.environ[decisions.ENV] = "off"
        _fresh_ns()
        off = roads._facts_load(f, "specs", ISLAND_EXTRA)
        d_off = mapdata.decode_stats()
        self.assertEqual((on, off), (None, None))
        self.assertEqual((d_on, d_off), (d0, d0), "no decode, no restore, on or off")
        self.assertEqual(self.miss("noev"), 1)


@unittest.skipUnless(HAVE_RULE2, f"earthfast {decisions.SLICE_NATIVE} (slice rule 2) not built")
class IslandClosureTest(unittest.TestCase):
    """T16 (guard for DESIGN-D3 section 0): an island cell's facts read nothing outside ring(C, 1): made twice with the
    cells at distance 2 changed between (roads, rails, lane tags), they are equal, with the tunnels' grade separation
    off and on; no layer outside ring(C, 1) is asked."""

    def test_island_closure(self):
        import gradesep
        import mapcells
        from test_halo_reads import KEY, Md, east_edge, hooked
        from test_roads import rules
        e = east_edge()
        cell = (KEY.z, KEY.x, KEY.y)
        near = {tuple(c) for c in decisions.ring(cell, 1)}
        far = [c for c in decisions.ring(cell, 2) if tuple(c) not in near]
        self.assertEqual(len(far), 16)

        def layer():
            lines = [[(-300, 60), (-260, 60)],          # (a short tunnel)
                     [(-300, 0), (300, 0)],             # (a one-way motorway: a counted road)
                     [(-100, 0), (-40, -40)],           # (a link)
                     [(0, -100), (e - 1.0, -100)]]      # (a feature ending at the cell's east edge)
            f = features(lines, ["secondary", "motorway", "motorway_link", "residential"], ids=["t", "m", "l", "r"],
                         flags=[(0, "is_tunnel", 0.0, 1.0)])
            f.rules["oneway"] = rules([(1, 1.0), (2, 1.0)], "float")
            return f

        def far_layer(variant):
            lines = [[(-300, 0), (300, 0)], [(0, -300), (0, 300)]]
            if variant:
                f = features(lines, ["motorway", "standard_gauge"], ids=["m", "x"], subtypes=["road", "rail"],
                             flags=[(0, "is_tunnel", 0.0, 0.5)])
                f.rules["oneway"] = rules([(0, 1.0)], "float")
                f.attrs["osm_lanes"] = np.array(["4", None], object)
            else:
                f = features(lines, ["residential", "residential"], ids=["m", "x"])
            return f

        def run(variant, tunnels):
            md = Md()
            for c in far:
                k = mapcells.CellKey(*c)
                md.layers[k] = hooked(far_layer(variant), md, k)
            f = hooked(layer(), md)
            with mock.patch.object(gradesep, "TUNNELS", tunnels):
                out = ([roads.level_ranges(f, i) for i in range(len(f))], roads.road_specs(f), roads.lane_flow(f))
            return repr(out), {tuple(k) for k in md.asked}
        for tunnels in (False, True):
            with self.subTest(tunnels=tunnels):
                a, asked_a = run(False, tunnels)
                b, asked_b = run(True, tunnels)
                self.assertEqual(a, b, "C's facts the same whatever the cells at distance 2 hold")
                self.assertTrue(asked_a | asked_b, "the counted road read its neighbours")
                self.assertLessEqual(asked_a | asked_b, near, "no layer asked outside ring(C, 1)")


@unittest.skipUnless(HAVE_RULE2, f"earthfast {decisions.SLICE_NATIVE} (slice rule 2) not built")
class VerifyIdentityTest(unittest.TestCase):
    """tq557 D3 commit 4 (S9, T21): client-check's Store (verify=True) keeps {(dataset, cell): answer id} over its
    whole walk; a cell's answer replaced between two overlapping lookups fails it (IdentityChanged), where a plain
    Store only misses. The builder runs with the archive off: its CIP slices identified all the same
    (railtags.TOKENS_ALWAYS, set by client_check)."""
    setUp = DepRouteTest.setUp
    facts_of = DepRouteTest.facts_of

    def reread(self, cell, slice_=None):
        """CELL's CIP slice out of memory (read again at the next lookup), its content slice_ when given."""
        import mapcells
        k = mapcells.CellKey(*cell)
        self.lt.shards.pop(("cip", str(k)), None)
        self.lt.shards.pop(("cipcell", k.z, k.x, k.y), None)
        if slice_ is not None:
            self.cip[str(k)] = slice_

    def test_client_check_identity_map(self):
        """T21."""
        import mapcells
        import railtags
        self.assertIn(CELL, {tuple(c) for c in decisions.ring(NEXT, decisions.RING_FACTS)})
        os.environ[decisions.ENV] = "off"
        p = mock.patch.object(railtags, "TOKENS_ALWAYS", True)
        p.start()
        self.addCleanup(p.stop)
        st = decisions.Store(os.path.join(self.dir, "cc"), sources={"rails": None, "lanes": self.lt}, verify=True)
        self.assertEqual(self.facts_of(CELL, st), self.data)
        self.assertIn(("lanes", CELL), st.verified())
        self.assertIsNotNone(st.verified()[("lanes", CELL)], "identified with the archive off")
        self.reread(CELL)                   # (the same content read again: the same identity)
        self.assertEqual(self.facts_of(NEXT, st), self.data)
        other = railtags.cell_slice(lane_shard(lanes_101="3"), mapcells.CellKey(*CELL), self.ids[CELL])
        self.reread(CELL, other)            # (replaced between two overlapping lookups)
        with self.assertRaises(decisions.IdentityChanged) as cm:
            self.facts_of(NEXT, st)
        self.assertIn("lanes", str(cm.exception))
        plain = decisions.Store(os.path.join(self.dir, "plain"), sources={"rails": None, "lanes": self.lt})
        self.assertIsNone(plain.verified())
        self.assertIsNone(self.facts_of(NEXT, plain), "a player's Store: a silent miss")

    def verifying(self, tokens=True):
        import railtags
        os.environ[decisions.ENV] = "off"
        p = mock.patch.object(railtags, "TOKENS_ALWAYS", tokens)
        p.start()
        self.addCleanup(p.stop)
        return decisions.Store(os.path.join(self.dir, "cc"), sources={"rails": None, "lanes": self.lt}, verify=True)

    def test_verify_unavailable_then_recovers_fails(self):
        """Codex r4 P2-5: CELL's answer X recorded; the next verification probe finds it unavailable, a second probe
        would recover answer Y (another identity, the same slice of CELL's ways): verification fails, it never digests
        an answer it did not verify."""
        import mapcells
        st = self.verifying()
        self.assertEqual(self.facts_of(CELL, st), self.data)
        k = mapcells.CellKey(*CELL)
        y = railtags_cell_slice(k, self.ids[CELL] + ["999"])      # (way 999 not CELL's: its slice the same)
        seq = [None, y]
        cip = self.cip

        class Seq(dict):
            def get(self, name, default=None):
                if name == str(k) and seq:
                    return seq.pop(0)
                return cip.get(name, default)
        self.reread(CELL)
        self.cip = Seq(cip)
        with self.assertRaises(decisions.IdentityChanged) as cm:
            self.facts_of(NEXT, st)
        self.assertIn("unavailable", str(cm.exception))

    def test_verify_unidentified_fails(self):
        """Codex r4 P2-5: an answer read without an identity (tokens off) is not verified: a failure, not a pass."""
        st = self.verifying(tokens=False)
        with self.assertRaises(decisions.IdentityChanged) as cm:
            self.facts_of(CELL, st)
        self.assertIn("unidentified", str(cm.exception))

    def test_verify_gens_evicted_rereads(self):
        """Codex r5 P2-2: an identity dropped past GENS_MAX takes its decoded answer out of memory with it, so a
        revisit of the unchanged cell reads it again and is identified again: verification passes. An answer still
        in memory without an identity (truly unidentified) still fails."""
        import mapcells
        import railtags
        st = self.verifying()
        self.assertEqual(self.facts_of(CELL, st), self.data)
        k = ("cip", str(mapcells.CellKey(*CELL)))
        far = mapcells.CellKey(*FAR)
        self.cip[str(far)] = railtags_cell_slice(far, [])
        with mock.patch.object(railtags, "GENS_MAX", 1):
            self.assertIsNotNone(self.lt.of_cell_route(far)[0])
            self.assertNotIn(k, self.lt._gens, "CELL's identity dropped")
            self.assertNotIn(k, self.lt.shards, "and its answer with it")
            self.assertEqual(self.facts_of(NEXT, st), self.data, "the unchanged cell read again: verified")
        self.assertEqual(self.facts_of(NEXT, st), self.data)
        self.assertIn(k, self.lt._gens)
        with self.lt.lock:
            del self.lt._gens[k]            # (resident, no identity)
        self.assertIn(k, self.lt.shards)
        with self.assertRaises(decisions.IdentityChanged) as cm:
            self.facts_of(NEXT, st)
        self.assertIn("unidentified", str(cm.exception))

    def test_verify_gens_evicted_changed_content_fails(self):
        """tq557 iso-D (Codex r6 test gap): an identity dropped past GENS_MAX takes its decoded answer with it; the
        cell's content is then replaced. The walk's next lookup reads the NEW content and identifies it (not the old
        identity carried over): it differs from what the walk saw, so it fails. A new walk (a fresh verifying Store)
        identifies the new content and does not fail: the archived facts were made from the old content, so its
        dependency no longer matches them, a plain miss (as a player's)."""
        import mapcells
        import railtags
        st = self.verifying()
        self.assertEqual(self.facts_of(CELL, st), self.data)
        before = st.verified()[("lanes", CELL)]
        self.assertIsNotNone(before)
        k = ("cip", str(mapcells.CellKey(*CELL)))
        far = mapcells.CellKey(*FAR)
        self.cip[str(far)] = railtags_cell_slice(far, [])
        with mock.patch.object(railtags, "GENS_MAX", 1):
            self.assertIsNotNone(self.lt.of_cell_route(far)[0])
            self.assertNotIn(k, self.lt._gens, "CELL's identity dropped")
            self.assertNotIn(k, self.lt.shards, "and its answer with it")
            self.cip[str(mapcells.CellKey(*CELL))] = railtags.cell_slice(
                lane_shard(lanes_101="3"), mapcells.CellKey(*CELL), self.ids[CELL])     # (replaced meanwhile)
            with self.assertRaises(decisions.IdentityChanged) as cm:
                self.facts_of(NEXT, st)
            self.assertIn("lanes", str(cm.exception))
        self.assertIn(k, self.lt._gens, "the new content identified")
        fresh = decisions.Store(os.path.join(self.dir, "cc2"), sources={"rails": None, "lanes": self.lt}, verify=True)
        self.assertIsNone(self.facts_of(CELL, fresh), "a new walk: no failure; the old content's facts not given")
        after = fresh.verified()[("lanes", CELL)]
        self.assertIsNotNone(after)
        self.assertNotEqual(after, before, "the new content's identity, not the old one")

    def test_verify_fetch_false_fails(self):
        """A verifying Store never digests a memory-only (fetch=False) answer it did not verify."""
        st = self.verifying()
        self.assertEqual(self.facts_of(CELL, st), self.data)
        with self.assertRaises(decisions.IdentityChanged):
            st.has_item(VERSIONS, NEXT, facts_item(NEXT), decisions.RING_FACTS)


def railtags_cell_slice(key, ids):
    import railtags
    return railtags.cell_slice(lane_shard(), key, ids)


@unittest.skipUnless(HAVE_RULE2, f"earthfast {decisions.SLICE_NATIVE} (slice rule 2) not built")
class CipTokenLazyTest(unittest.TestCase):
    """tq557 D3-4: a CIP slice's token (json.dumps + sha256 of the slice, S8) is made only where something reads it: the
    archive on (a player's lookups) or client-check (railtags.TOKENS_ALWAYS); counted and timed (token_stats) either
    way. The answer the join reads is the same object either way."""
    setUp = DepRouteTest.setUp

    def answer(self):
        import mapcells
        import railtags
        k = mapcells.CellKey(*CELL)
        self.lt.shards.pop(("cip", str(k)), None)
        self.lt.shards.pop(("cipcell", k.z, k.x, k.y), None)
        n0 = railtags.token_stats()["cip"]
        sh, via = self.lt.of_cell_route(k)
        self.assertEqual(via, "cip")
        return sh, self.lt.answer_id(k, sh, via), railtags.token_stats()["cip"] - n0

    def test_cip_token_only_when_read(self):
        import railtags
        os.environ[decisions.ENV] = "off"
        sh_off, aid_off, n_off = self.answer()
        self.assertEqual((aid_off, n_off), (None, 0), "archive off: no token made")
        os.environ[decisions.ENV] = "on"
        sh_on, aid_on, n_on = self.answer()
        self.assertEqual(n_on, 1)
        self.assertIsNotNone(aid_on)
        self.assertEqual({k: v for k, v in sh_off.items() if k != "rules"},
                         {k: v for k, v in sh_on.items() if k != "rules"}, "the same answer either way")
        os.environ[decisions.ENV] = "off"
        with mock.patch.object(railtags, "TOKENS_ALWAYS", True):
            _, aid_cc, n_cc = self.answer()
        self.assertEqual((aid_cc, n_cc), (aid_on, 1), "client-check: identified, the same identity")
        st = railtags.token_stats()
        self.assertGreaterEqual(st["cip_s"], 0.0)


class DecStatsTest(unittest.TestCase):
    """tq557 D3 S10 (T23): the three counter groups (decisions.stats(), roads.facts_made(), mapdata.decode_stats())
    and the CIP tokens' (railtags.token_stats()), one JSON line (decisions.stats_doc()) logged at exit with
    BNGE_DEC_STATS=1 and at 1, 2, 4, ... counted questions; nothing logged without it."""

    def setUp(self):
        decisions.reset_stats()
        self.addCleanup(decisions.reset_stats)

    def test_groups(self):
        import mapdata
        import railtags
        doc = decisions.stats_doc()
        self.assertEqual(set(doc["decisions"]), {"eligible", "hits", "miss", "ineligible", "blocks", "bytes"})
        self.assertEqual(set(doc["decisions"]["ineligible"]), {"none", "not_island", "plans_local", "hk"})
        self.assertEqual(set(doc["facts_made"]), {"ranges", "specs"})
        self.assertEqual(set(doc["decode"]), {"decodes", "restores", "repeat_decodes"})
        self.assertEqual(set(doc["tokens"]), {"cip", "cip_s"})
        self.assertIn("cpu_s", doc)
        json.dumps(doc)
        for on, repeats in ((False, 0), (True, 1)):     # (the cells seen kept only with BNGE_DEC_STATS=1)
            with mock.patch.object(decisions, "STATS_ON", on):
                mapdata._DECODED.clear()
                d0 = mapdata.decode_stats()
                mapdata._note_decode("14/1/2", "roads", restored=False)
                mapdata._note_decode("14/1/2", "roads", restored=True)
                mapdata._note_decode("14/1/2", "roads", restored=False)
                mapdata._note_decode("14/1/3", "roads", restored=False)
                d1 = mapdata.decode_stats()
            self.assertEqual({k: d1[k] - d0[k] for k in d1}, {"decodes": 3, "restores": 1, "repeat_decodes": repeats})
        mapdata._DECODED.clear()
        self.assertEqual(set(railtags.token_stats()), {"cip", "cip_s"})

    def test_facts_made_counts_specs(self):
        n0 = roads.facts_made()
        roads.road_specs(EvidenceTest.road())
        n1 = roads.facts_made()
        self.assertEqual(n1["specs"] - n0["specs"], 1)

    def test_hk_and_plans_local_counted(self):
        """plans_local: each plan cache question with the archive on (PlanCache._baked: planned here, as no archive
        gives plans); hk: a Hong Kong cell's facts never asked."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        p = plancache.PlanCache(os.path.join(d, "plans", "r"), "w1s1")
        p.persist = (d, (plancache.FRAMES, "w1s1", VERSIONS))
        with mock.patch.dict(os.environ, {decisions.ENV: "off"}):
            self.assertIsNone(p._baked(CELL))
        self.assertEqual(decisions.stats()["ineligible"]["plans_local"], 0, "archive off: not counted")
        with mock.patch.dict(os.environ, {decisions.ENV: "on"}):
            self.assertIsNone(p._baked(CELL))
            self.assertIsNone(decisions.plans(d, "w1s1", CELL, VERSIONS))
        self.assertEqual(decisions.stats()["ineligible"]["plans_local"], 1, "the plan cache's question only")
        import roadz
        old = revisit.CACHE_DIR
        self.addCleanup(setattr, revisit, "CACHE_DIR", old)
        revisit.CACHE_DIR = d
        with mock.patch.dict(os.environ, {decisions.ENV: "on"}), mock.patch.object(roadz, "hk_cell", lambda c: True):
            self.assertIsNone(roads._facts_baked(_Layer(CELL), "specs", (True, False)))
        self.assertEqual(decisions.stats()["ineligible"]["hk"], 1)

    def test_log_powers_of_two_and_exit_line(self):
        with mock.patch.object(decisions, "STATS_ON", False), mock.patch.object(decisions.log, "warning") as w:
            for _ in range(4):
                decisions.note_ineligible("hk")
        self.assertEqual(w.call_count, 0, "off: nothing logged")
        decisions.reset_stats()
        with mock.patch.object(decisions, "STATS_ON", True), self.assertLogs(decisions.log, "INFO") as cm:
            for _ in range(5):
                decisions.note_ineligible("hk")
            decisions._stats_log()
        lines = [r.getMessage() for r in cm.records]
        self.assertEqual(len(lines), 4, lines)          # (at 1, 2, 4; then the exit line)
        doc = json.loads(lines[-1].split(" ", 1)[1])
        self.assertEqual(doc["decisions"]["ineligible"]["hk"], 5)

    def test_exit_line_only_with_env(self):
        import subprocess
        here = str(Path(__file__).resolve().parents[1])
        code = "import decisions; decisions.note_ineligible('hk')"
        for on in (True, False):
            env = {k: v for k, v in os.environ.items() if k != "BNGE_DEC_STATS"}
            if on:
                env["BNGE_DEC_STATS"] = "1"
            r = subprocess.run([sys.executable, "-c", code], cwd=here, env=env, capture_output=True, text=True,
                               timeout=60)
            got = [ln for ln in r.stderr.splitlines() if ln.startswith("decstats ")]
            self.assertEqual(len(got), 1 if on else 0, r.stderr)
            if on:
                self.assertEqual(json.loads(got[0].split(" ", 1)[1])["decisions"]["ineligible"]["hk"], 1)
