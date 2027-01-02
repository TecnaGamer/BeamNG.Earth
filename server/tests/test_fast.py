"""fast: the Rust kernels (earthfast) against independent references (Pillow, the JSON encoder, plain sums), and
fast.require. The Python twins they replaced are gone (the user, 2026-10-21: "we dont need 2 versions of the same
thing"); each module's own tests check its results."""
import ast
import os
import sys
import types
import unittest
from unittest import mock
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fast  # noqa: E402


class RequireTest(unittest.TestCase):
    def test_shipped_kernel_meets_server_calls(self):
        server = Path(fast.__file__).parent
        # (the server's own startup guard: version, far lease and species interfaces; fast.require alone passed a
        # species-less 702, Codex slice B r1 P2)
        fast.require_far_lease("server startup")
        for path in sorted(server.glob("*.py")):
            src = path.read_text(encoding="utf-8")
            if "fast" not in src:
                continue
            tree = ast.parse(src)
            modules = {"fast"}
            functions = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    modules.update(alias.asname or alias.name for alias in node.names if alias.name == "fast")
                if isinstance(node, ast.ImportFrom) and node.module == "fast":
                    functions.update(alias.asname or alias.name for alias in node.names if alias.name in ("require", "native"))
            for call in ast.walk(tree):
                if not isinstance(call, ast.Call) or not call.args:
                    continue
                fn = call.func
                direct = isinstance(fn, ast.Name) and fn.id in functions
                qualified = (isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name)
                             and fn.value.id in modules and fn.attr in ("require", "native"))
                if (direct or qualified) and isinstance(call.args[0], ast.Constant) and type(call.args[0].value) is int:
                    required = call.args[0].value
                    if required > min(fast.MIN_VERSION, fast._ef.VERSION):
                        with self.subTest(file=path.name, line=call.lineno):
                            self.fail(f"call requires {required}, startup minimum {fast.MIN_VERSION}, loaded {fast._ef.VERSION}")

    def test_startup_rejects_incomplete_673(self):
        for fields in ({}, {"road_swap_snapshot": lambda: None}, {"ROAD_SWAP_SNAPSHOT_VERSION": 2}):
            module = types.SimpleNamespace(VERSION=fast.MIN_VERSION, **fields)
            with self.subTest(fields=sorted(fields)), mock.patch.object(fast, "_ef", module), \
                    self.assertRaisesRegex(fast.NativeMissing, "road_swap_snapshot"):
                fast.require(fast.MIN_VERSION, "the world server")

    def test_startup_wants_750_and_the_species_interface(self):
        """F2 (Codex on PR #1545): species.rs rode the 702 rebuild (shared with tq334's ledger), and a version number
        alone cannot tell a binary with the species kernels from one without, so the startup guard also names
        SPECIES_ABI: an older or species-less module refuses at start, not at the first conifer lookup. 703 (tq567 /
        tq557: the decision digests, decisions.SLICE_NATIVE) was the startup minimum of the isolation release, 704 (rail_seg_hits, PR #1718) the next
        one, 710 (the road train with its drives' and pictures' fixes, 2026-12-27; 708 and 709 were never released) the one after, 711 (that day's reviewed branches together) and 712 (the winter road kernels) never shipped alone, nor did 716 with both, 717 (the lanes of 2026-12-28 with it) came next, 718 (Rust wave 3) never
        shipped alone, 726 (it with the joined lanes, PRs #2309 and #2310) came next, then 728 (the fourth tunnel batch,
        PR #2313; 727 was never released), 729 (the bridge landing with PR #2319), 734 (PR #2224), 735 (the lanes
        through roads, PR #2373, with tq 781), 736 (with the tunnel batch of
        PR #2389, never shipped), 737 (the Rust waves 6 to 10, PR #2381), 738 (the launcher and
        add-on ports), 739 (the outside contributors' batch), 740 (the
        ninth bridge batch, shipped with 742), 742 (the highway signs' ports, PRs #2411 to #2419, and
        the terrain shadow fit, PR #2422), 743 (STOCK_ASSETS_ABI 2, PROVISIONAL_ABI 1 and SCHED_ABI 1,
        PRs #2434, #2436 and #2437; FAR_RESTORE_ABI, FAR_DELTA_ABI, FAR_SIGHT_ABI and FAR_PUMP_ABI 1, PRs #2438,
        #2441, #2442 and #2447; BRIDGE_LANE_ABI, DECK_SPANS_ABI and BRIDGE_STEPS_ABI 1, PRs #2449, #2450 and #2452)
        744 (WARM_POLICY_ABI, TEXTURE_GUTTER_ABI, SKIRT_UV_ABI and ROCK_MASK_ABI 1, PRs #2482 and #2485 to #2487)
        745 (TUNNEL_SHAPE_ABI 2, the fifth tunnel batch, PR #2389)
        746 (the traffic models, the offline worker, the late ground and the terrain grids, PRs #2509 to #2522)
        747 (the geotiles, the local road weather and the hourly snow records, PRs #2523 to #2532)
        748 (the sixth tunnel batch and the ramps' lanes at a bridge's end, PRs #2536 and #2543) next,
        750 (lake ice, tq728: S1 tables of 8 columns; 713, 733, 743 and 790 on its branch) next,
        751 (MODEL_BRIDGE_ABI 1, PR #1615; the mapped trees' species, PR #1608; four more settings) next,
        752 (TUNNEL_SHAPE_ABI 3, the seventh tunnel batch, PR #2578) next,
        and 753 (TUNNEL_SHAPE_ABI 4, bridges past an underpass) is it now."""
        def ef(**kw):
            kw.setdefault("SNOWLOOK_ABI", 4)
            kw.update((name, lambda *_a: None) for name in fast.LATE_KERNELS)
            return types.SimpleNamespace(road_swap_snapshot=lambda: None, ROAD_SWAP_SNAPSHOT_VERSION=2,
                                         FAR_LEASE_ABI=1, **kw)
        self.assertEqual(fast.MIN_VERSION, 753)
        self.assertEqual(fast.ROAD_ABIS["MODEL_BRIDGE_ABI"], 1)
        self.assertEqual(getattr(fast, "SPECIES_ABI", None), 1)
        for module, ok in ((ef(VERSION=753, SPECIES_ABI=1), True), (ef(VERSION=753), False),
                           (ef(VERSION=753, SPECIES_ABI=2), False), (ef(VERSION=752, SPECIES_ABI=1), False),
                           (ef(VERSION=700), False)):
            with self.subTest(module=module), mock.patch.object(fast, "_ef", module):
                if ok:
                    fast.require_far_lease("the world server")
                else:
                    with self.assertRaisesRegex(fast.NativeMissing, "species interface"):
                        fast.require_far_lease("the world server")

    def test_startup_wants_the_footbridge_landings(self):
        """PR #1605's review: the road train's 710 lacks footlanding.rs, and its number passed the startup guard, so the
        first tile with a drawn walkway bridge failed with an AttributeError. fast.LATE_KERNELS names the two."""
        import footbridges
        def kernel(*_a):
            return None
        for have, ok in ((dict(foot_landing_points=kernel, foot_landing=kernel), True), ({}, False),
                         (dict(foot_landing_points=kernel), False)):
            module = types.SimpleNamespace(road_swap_snapshot=lambda: None, ROAD_SWAP_SNAPSHOT_VERSION=2,
                                           VERSION=fast.MIN_VERSION, FAR_LEASE_ABI=1, SPECIES_ABI=1,
                                           SNOWLOOK_ABI=fast.SNOWLOOK_ABI, **have)
            with self.subTest(have=sorted(have)), mock.patch.object(fast, "_ef", module):
                if ok:
                    fast.require_far_lease("the world server")
                    continue
                with self.assertRaisesRegex(fast.NativeMissing, "lacks .*foot_landing"):
                    fast.require_far_lease("the world server")
                with self.assertRaises(fast.NativeMissing):
                    footbridges._edges(None, None, None, None, 1., (0, 0, 1, 1), (), None)

    def test_startup_tells_two_modules_of_one_number_apart(self):
        """The lake ice branch built three modules of one number (713): SnowLook takes no ground round a lake, takes it as a
        function, takes its heights. With another's one every snow texture would be a TypeError, and quietly a photo without
        snow."""
        for abi, ok in ((fast.SNOWLOOK_ABI, True), (None, False), (1, False), (3, False)):
            module = types.SimpleNamespace(**{name: (lambda *_a: None) for name in fast.LATE_KERNELS},
                                           road_swap_snapshot=lambda: None, ROAD_SWAP_SNAPSHOT_VERSION=2, VERSION=fast.MIN_VERSION,
                                           FAR_LEASE_ABI=fast.FAR_LEASE_ABI, SPECIES_ABI=fast.SPECIES_ABI, SNOWLOOK_ABI=abi)
            with self.subTest(abi=abi), mock.patch.object(fast, "_ef", module):
                if ok:
                    fast.require_far_lease("the world server")
                else:
                    with self.assertRaisesRegex(fast.NativeMissing, "snow look interface"):
                        fast.require_far_lease("the world server")

    def test_shipped_binary_checks_use_the_startup_guard(self):
        """Codex slice B r1 P2: the checked-in binary's preflight (quality.yml runs test_shipped_kernel_meets_server_calls
        before rebuilding) and the quality gate checked fast.require only: a species-less 702 passed them, though the
        server refuses it at start (require_far_lease). Both use the startup guard now."""
        stale = types.SimpleNamespace(VERSION=fast.MIN_VERSION, FAR_LEASE_ABI=fast.FAR_LEASE_ABI,
                                      road_swap_snapshot=lambda: None, ROAD_SWAP_SNAPSHOT_VERSION=2)
        with mock.patch.object(fast, "_ef", stale), self.assertRaisesRegex(fast.NativeMissing, "species interface"):
            self.test_shipped_kernel_meets_server_calls()
        gate = (Path(fast.__file__).parents[1] / "tools" / "quality_gate.py").read_text(encoding="utf-8")
        self.assertIn('fast.require_far_lease("quality gate")', gate)
        self.assertIn('"test_species"', gate, "the gate runs the species kernels' goldens")

    def test_lib_rs_names_species_abi_and_753(self):
        import re
        src = Path(fast.__file__).parents[1] / "native" / "earthfast" / "src"
        self.assertEqual(re.findall(r'm\.add\("VERSION", (\d+)\)', (src / "lib.rs").read_text(encoding="utf-8")),
                         ["753"])
        self.assertEqual(re.findall(r'm\.add\("SPECIES_ABI", (\d+)\)', (src / "species.rs").read_text(encoding="utf-8")),
                         [str(getattr(fast, "SPECIES_ABI", None))])
        self.assertEqual(re.findall(r'pub const ABI: u32 = (\d+);', (src / "snowlook.rs").read_text(encoding="utf-8")),
                         [str(getattr(fast, "SNOWLOOK_ABI", None))])

    def test_an_older_tunnel_kernel_is_refused(self):
        """An older module has the same tunnel_sections_buried with other floors: refused by TUNNEL_SHAPE_ABI with the
        rebuild message, before any call (never an AttributeError)."""
        import re
        lib = (Path(fast.__file__).parents[1] / "native" / "earthfast" / "src" / "lib.rs").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r'm\.add\("TUNNEL_SHAPE_ABI", (\d+)\)', lib), [str(fast.ROAD_ABIS["TUNNEL_SHAPE_ABI"])])
        for module in (None, types.SimpleNamespace(VERSION=9999), types.SimpleNamespace(VERSION=9999, TUNNEL_SHAPE_ABI=1)):
            with mock.patch.object(fast, "_ef", module), self.assertRaises(fast.NativeMissing) as got:
                fast.require_abi("TUNNEL_SHAPE_ABI", 4, "tunnel_sill")
            self.assertIn(fast.REBUILD, str(got.exception))
        with mock.patch.object(fast, "_ef", types.SimpleNamespace(TUNNEL_SHAPE_ABI=4)):
            fast.require_abi("TUNNEL_SHAPE_ABI", 4, "tunnel_sill")

    def test_road_interfaces_by_name(self):
        """A module of another branch with the same VERSION is refused at the server's start, not cell by cell."""
        old = types.SimpleNamespace(VERSION=fast.MIN_VERSION, SNAP_JUNCTIONS_ABI=2)
        with mock.patch.object(fast, "_ef", old), self.assertRaisesRegex(fast.NativeMissing, "OSM_WAY_LANES_ABI 1.*none"):
            fast.road_api()
        old.OSM_WAY_LANES_ABI = 1
        for name in ("UNDERPASS_ABI", "WIDTH_REJECTED_ABI"):    # (roads through a lowered junction; ramps' widths)
            with mock.patch.object(fast, "_ef", old), self.assertRaisesRegex(fast.NativeMissing, f"{name} 2.*none"):
                fast.road_api()
            setattr(old, name, 1)                               # (a module before the bridges' ends, and ramps alone)
            with mock.patch.object(fast, "_ef", old), self.assertRaisesRegex(fast.NativeMissing, f"{name} 2.*1"):
                fast.road_api()
            setattr(old, name, 2)
        for lane in (None, 4.0):        # (the Autobahn signs of a module before the 3.7 m lanes, GitHub #1785)
            if lane:
                old.AUTOBAHN_LANE_M = lane
            with mock.patch.object(fast, "_ef", old), \
                    self.assertRaisesRegex(fast.NativeMissing, f"AUTOBAHN_LANE_M 3.7.*{lane or 'none'}"):
                fast.road_api()
        old.AUTOBAHN_LANE_M = 3.7
        for shape in (None, 0):         # (the tunnel floors of a module before the fourth tunnel batch, GitHub #1059)
            if shape is not None:
                old.TUNNEL_SHAPE_ABI = shape
            with mock.patch.object(fast, "_ef", old), \
                    self.assertRaisesRegex(fast.NativeMissing, f"TUNNEL_SHAPE_ABI {fast.ROAD_ABIS['TUNNEL_SHAPE_ABI']}.*{'none' if shape is None else shape}"):
                fast.road_api()
        old.TUNNEL_SHAPE_ABI = 4
        for name, want in (("BRIDGE_ENDS_ABI", 3), ("RAIL_DECKS_ABI", 1)):  # (a module before the eighth bridge batch)
            for have in (None, *range(want)):
                if have is not None:
                    setattr(old, name, have)
                with mock.patch.object(fast, "_ef", old), \
                        self.assertRaisesRegex(fast.NativeMissing, f"{name} {want}.*{'none' if have is None else have}"):
                    fast.road_api()
            setattr(old, name, want)
        with mock.patch.object(fast, "_ef", old), \
                self.assertRaisesRegex(fast.NativeMissing, "ROADEND_CIRCLES_ABI 1.*none"):
            fast.road_api()
        old.ROADEND_CIRCLES_ABI = 1
        with mock.patch.object(fast, "_ef", old), \
                self.assertRaisesRegex(fast.NativeMissing, "MODEL_BRIDGE_ABI 1.*none"):     # (a module before 751)
            fast.road_api()
        old.MODEL_BRIDGE_ABI = 1
        with mock.patch.object(fast, "_ef", old):
            fast.road_api()
        with mock.patch.object(fast, "_ef", None), self.assertRaises(fast.NativeMissing):
            fast.road_api()
        earthd = (Path(fast.__file__).parent / "earthd.py").read_text(encoding="utf-8")
        self.assertIn("        fast.road_api()\n", earthd)

    def test_require(self):
        saved = fast._ef
        try:
            fast._ef = None
            with self.assertRaises(fast.NativeMissing):
                fast.require(0, "x")
            fast._ef = types.SimpleNamespace(VERSION=3)
            fast.require(3, "x")
            with self.assertRaises(fast.NativeMissing):
                fast.require(4, "x")
        finally:
            fast._ef = saved


@unittest.skipUnless(fast.AVAILABLE, "no earthfast binary for this platform (tools/build_native.py)")
class FastTest(unittest.TestCase):
    def test_srgb_monotonic(self):
        # the Rust sRGB step (mip_levels) reads bytes from thresholds: exact only if the formula never decreases
        self.assertTrue(fast._ef.srgb_monotonic())

    def test_any_within(self):
        rng = np.random.default_rng(14)
        for trial in range(80):
            road = np.cumsum(rng.normal(0, 12, (int(rng.integers(2, 7)), 2)), 0) + rng.normal(0, 20, 2)
            pts = rng.normal(0, 30, (int(rng.integers(1, 20)), 2))
            h = float(rng.uniform(1, 10))
            a, b = road[:-1], road[1:]
            ab = b - a
            t = np.clip(((pts[:, None] - a[None]) * ab[None]).sum(2) / np.maximum((ab * ab).sum(1), 1e-12), 0, 1)
            d = np.hypot(*(pts[:, None] - (a[None] + t[..., None] * ab[None])).transpose(2, 0, 1))
            self.assertEqual(fast._ef.any_within(pts, road, h), bool((d < h).any()), trial)

    def test_veg_rows_json_matches_python(self):
        import json
        import tempfile
        import vegetation as veg
        rng = np.random.default_rng(67)
        n = 3000
        cols = [rng.integers(0, 40, n), rng.uniform(-200, 200, n), rng.uniform(-200, 200, n), rng.uniform(-50, 3000, n),
                rng.uniform(-180, 180, n), rng.uniform(0.5, 2, n), rng.uniform(1, 40, n), rng.uniform(0, 1, n)]
        cols[1][:300] = rng.integers(-100, 100, 300) + 0.005         # ties
        cols[7][:300] = rng.uniform(0, 0.0004, 300)                   # tiny ranks
        cols[2][:50] = -0.001                                         # -0.0
        rows = [[int(g), round(float(a), 2), round(float(b), 2), round(float(c), 2), round(float(y), 1),
                 round(float(s), 3), round(float(h), 1), round(float(r), 4)] for g, a, b, c, y, s, h, r in zip(*cols)]
        js = veg.JsonRows(fast._ef.veg_rows_json(*(np.ascontiguousarray(c, np.int64 if i == 0 else np.float64)
                                                   for i, c in enumerate(cols))))
        js.n = n
        js.used = veg._sparse_used(cols[0])     # (as _tile_rows: New Zealand's and the natural groups its rows use)
        with tempfile.TemporaryDirectory() as tmp:
            a = veg.write_tile(tmp, "/v", 1, 0, 0, rows)
            with open(os.path.join(tmp, "veg_1_0_0.json")) as fh:
                want = fh.read()
            b = veg.write_tile(tmp, "/v", 1, 0, 0, js)
            with open(os.path.join(tmp, "veg_1_0_0.json")) as fh:
                got = fh.read()
        self.assertEqual(a, b)
        # (the JSON rows carry the tile's ambience too: none here)
        self.assertEqual(got, want.replace('"items":', '"audio":[],"biome":[0,0],"items":', 1))
        self.assertEqual(len(json.loads(got)["items"]), n)
        # flat (hello.vegFlat): the Rust text flattened as text is the same file as the Python rows' flattened list, the
        # same numbers as the rows, in their order
        with tempfile.TemporaryDirectory() as tmp:
            fa = veg.write_tile(tmp, "/v", 1, 0, 0, rows, flat=True)
            with open(os.path.join(tmp, "veg_1_0_0.flat.json")) as fh:
                flat_want = fh.read()
            fb = veg.write_tile(tmp, "/v", 1, 0, 0, js, flat=True)
            with open(os.path.join(tmp, "veg_1_0_0.flat.json")) as fh:
                flat_got = fh.read()
        self.assertEqual(fa, ("/v/veg_1_0_0.flat.json", n))
        self.assertEqual(fb, fa)
        # (the same tile but for its sound, which only tile_items' JsonRows carry: audio and biome, ambience.lua)
        self.assertEqual({k: v for k, v in json.loads(flat_got).items() if k not in ("audio", "biome")},
                         json.loads(flat_want))
        doc = json.loads(flat_got)
        self.assertEqual((doc["groups"], doc["stride"]), (veg.tile_groups(cols[0]), veg.FLAT_STRIDE))
        self.assertEqual(doc["flat"], [v for r in json.loads(got)["items"] for v in r])


    def test_mesh_warp_matches_pillow(self):
        from PIL import Image
        rng = np.random.default_rng(47)
        for t in range(12):
            H, W = int(rng.integers(256, 700)), int(rng.integers(256, 700))
            img = rng.integers(0, 256, (H, W, 4), dtype=np.uint8)
            if t % 2:
                img[..., 3] = rng.choice(np.array([0, 254, 255], np.uint8), (H, W))
            px = int(rng.choice([64, 128, 256])); cells = min(16, px); cw = px // cells
            k = np.arange(cells + 1) / cells
            X, Y = np.meshgrid(k, k)
            qx = X * W * rng.uniform(0.3, 1.2) + rng.uniform(-50, 200) + 20 * np.sin(Y * 3)
            qy = Y * H * rng.uniform(0.3, 1.2) + rng.uniform(-50, 200) + 15 * np.cos(X * 2)
            mesh = [((c * cw, r * cw, (c + 1) * cw, (r + 1) * cw),
                     (qx[r, c], qy[r, c], qx[r + 1, c], qy[r + 1, c], qx[r + 1, c + 1], qy[r + 1, c + 1],
                      qx[r, c + 1], qy[r, c + 1])) for r in range(cells) for c in range(cells)]
            want = np.asarray(Image.fromarray(img, "RGBA").transform((px, px), Image.MESH, mesh,
                                                                     resample=Image.BILINEAR))
            got = fast._ef.mesh_warp(img, np.ascontiguousarray(qx), np.ascontiguousarray(qy), cells, cw, px)
            np.testing.assert_array_equal(got, want, err_msg=str(t))


    def test_points_and_distances(self):
        sq = np.array([[0, 0], [10, 0], [10, 10], [0, 10]], float)
        pts = np.array([[5, 5], [15, 5], [-1, -1], [9.9, 0.1]], float)
        self.assertEqual(list(fast._ef.points_inside(sq, pts)), [True, False, False, True])
        d = fast._ef.polyline_dist(np.array([[0, 0], [10, 0]], float), np.array([[5, 3], [12, 0], [-3, 4]], float))
        self.assertTrue(np.allclose(d, [3, 2, 5]))




class GpuDefaultTest(unittest.TestCase):
    def test_same_on_every_platform(self):
        # the GPU wherever there is one, Windows too (the user, 2026-11-01); BNGE_GPU=0 turns it off everywhere
        import fast
        for plat in ("win32", "linux"):
            with mock.patch.object(fast.sys, "platform", plat), mock.patch.object(fast, "_GPU", None), \
                    mock.patch.dict(fast.os.environ, {"BNGE_GPU": "0"}, clear=False):
                self.assertIsNone(fast.gpu(), plat)
            with mock.patch.object(fast.sys, "platform", plat), mock.patch.object(fast, "_GPU", None), \
                    mock.patch.object(fast._ef, "gpu_name", lambda: "Test GPU (Vulkan)"), \
                    mock.patch.dict(fast.os.environ, {}, clear=False):
                fast.os.environ.pop("BNGE_GPU", None)
                self.assertEqual(fast.gpu(), "Test GPU (Vulkan)", plat)


if __name__ == "__main__":
    unittest.main()
