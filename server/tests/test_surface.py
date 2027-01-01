"""Ground surfaces under the physics block (surface.py; earthd --surface on): the land-cover class ->
material table, the steep-slope rule, the masks (one per material, every sample in exactly one,
rows as the heightmap's), the cached land cover that never waits for the network, and the server
writing the masks next to the heightmap and naming them in the terrain message."""
import os
import sys
import struct
import tempfile
import unittest
import unittest.mock

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import earthd  # noqa: E402
import heightmap  # noqa: E402
import mapcells  # noqa: E402
import maprasters  # noqa: E402
import revisit  # noqa: E402
import roads  # noqa: E402
import surface as sf  # noqa: E402

LAT, LON = 36.5785, -118.2923


class ClassifyTest(unittest.TestCase):
    def test_steep_bush_and_grass_need_one_classification_and_lazy_climate(self):
        """New Zealand's bush, steep slopes and snow in one kernel call; the climate map is loaded only for a class that
        needs it (grass) and a place to look it up; a NaN longitude is outside every box."""
        import climate
        mock = unittest.mock
        native = sf.fast._ef
        classes = np.array([[10, 10, 10, 70], [10, 10, 10, 70]], np.uint8)
        lat = np.full(classes.shape, -41.3)
        lon = np.array([[179.0, 179.01, np.nan, 174.0]] * 2)
        heights = np.array([[0.0, 1.0, 2.0, 3.0]] * 2)
        with mock.patch.object(native, "landcover_classify", wraps=native.landcover_classify) as classify, \
                mock.patch.object(climate, "_load", return_value=np.array([[4]], np.uint8)) as load:
            got = sf.classify(classes, heights, 1.0, lat, lon)
            self.assertEqual(got.tolist(), [[sf.BUSH, sf.ROCK, sf.ROCK, sf.SNOW]] * 2)
            self.assertEqual(classify.call_count, 1)
            classes[:, 0] = 30
            sf.classify(classes, heights, 1.0, lat, None)
            load.assert_not_called()
            got = sf.classify(classes[:, ::-1], heights * 0.0, 1.0, lat, lon[:, ::-1])
            self.assertEqual(got[:, -1].tolist(), [sf.DRYGRASS] * 2)
            load.assert_called_once_with()

    def test_classes_map_to_materials(self):
        classes = np.array([[0, 10, 20, 30], [40, 50, 60, 70], [80, 90, 95, 100]], np.uint8)
        idx = sf.classify(classes, np.zeros(classes.shape), 2.0)
        self.assertEqual(idx.tolist(), [[sf.DIRT, sf.FOREST, sf.DUSTY, sf.GRASS], [sf.CROP, sf.DIRT, sf.LOOSE, sf.SNOW],
                                        [sf.MUD, sf.WET, sf.MUD, sf.GRASS]])

    def test_arid_grassland_is_dry_grass(self):
        """Grassland in Koppen B (arid) is dry grass, elsewhere grass (2026-11-16); without positions, grass."""
        classes = np.full((2, 2), 30, np.uint8)
        lat = np.array([[36.1, 36.1], [52.0, 52.0]])      # Las Vegas valley (BWh), the Netherlands (Cfb)
        lon = np.array([[-115.2, -115.2], [5.0, 5.0]])
        idx = sf.classify(classes, np.zeros(classes.shape), 2.0, lat, lon)
        self.assertEqual(idx.tolist(), [[sf.DRYGRASS, sf.DRYGRASS], [sf.GRASS, sf.GRASS]])
        self.assertEqual(sf.classify(classes, np.zeros(classes.shape), 2.0).tolist(), [[sf.GRASS] * 2] * 2)

    def test_lavender_fields_by_their_tags(self):
        """Farmland tagged crop=lavender (or lavandin) is the lavender layer; other farmland, a lavender-named shop's
        meadow without a crop tag, a park: not (2026-11-19)."""
        import json as js
        feats = type("F", (), {"attrs": {
            "class": np.array(["farmland", "farmland", "meadow", "park", "orchard"]),
            "tags": np.array([js.dumps({"crop": "lavender"}), js.dumps({"crop": "wheat"}),
                              js.dumps({"name": "Lavender meadow"}), js.dumps({"crop": "lavender"}),
                              js.dumps({"crop": "lavandin;olives"})])}})()
        self.assertEqual(sf._lavender(feats).tolist(), [True, False, False, False, True])
        odd = type("F", (), {"attrs": {"class": np.array(["farmland"] * 5), "tags": np.array(
            ['["lavender"]', '"lavender"', "lavender", None, js.dumps({"produce": "lavender"})], object)}})()
        self.assertEqual(sf._lavender(odd).tolist(), [False, False, False, False, True], "tags that are no dict")
        self.assertEqual(sf.MATERIALS[sf.LAVENDER], ("bngEarthGroundLavender", "DIRT"))
        self.assertIn((sf.LAVENDER, sf.CROP), sf.LOOKALIKE)

    def test_new_layers_fold_like_their_kin(self):
        """Forest floor, dry grass, crop soil and sand fold like the land cover they replaced; the look-alike merges
        keep one ground model per pair."""
        for m in (sf.FOREST, sf.DRYGRASS, sf.CROP, sf.SAND, sf.WET):
            self.assertIn(m, sf.FOLD_FROM)
        self.assertIn(sf.WET, sf.VERGE_FROM)     # (no cattails on a road's edge)
        for a, b in sf.LOOKALIKE:
            self.assertEqual(sf.MATERIALS[a][1], sf.MATERIALS[b][1], (sf.MATERIALS[a], sf.MATERIALS[b]))
        self.assertEqual(sf.MATERIALS[sf.DIRT], ("beamngEarthDirt", "DIRT"))

    # MATERIALS as of 899a9f75 (before the layers of 2026-11-16): the indices blockcache kept blocks under
    OLD_MATERIALS = (("bngEarthGroundAsphalt", "ASPHALT_OLD"), ("bngEarthGroundGrass", "GRASS"),
                     ("bngEarthGroundDusty", "DIRT_DUSTY"), ("bngEarthGroundLoose", "DIRT_DUSTY_LOOSE"),
                     ("bngEarthGroundRock", "ROCK"), ("bngEarthGroundSnow", "SNOW"), ("bngEarthGroundMud", "MUD"),
                     ("bngEarthGroundCobble", "COBBLESTONE"), ("bngEarthGroundLawn", "GRASS"),
                     ("bngEarthGroundGolfRough", "GRASS"), ("bngEarthGroundGolfFairway", "GRASS"),
                     ("bngEarthGroundGolfGreen", "GRASS"), ("bngEarthGroundGolfBunker", "SAND"),
                     ("bngEarthGroundPavers", "ASPHALT_OLD"), ("bngEarthGroundBrick", "COBBLESTONE"),
                     ("beamngEarthDirt", "DIRT"))

    def test_persisted_indices_keep_their_materials(self):
        """A block kept before new layers (blockcache: its material index map; a stale generation is shown after an
        update) means the same materials now: every old index names the same material and ground model, in the
        block's .ter (write_ter's material list) and its masks (Codex review 2026-11-16: index 15, dirt, had become
        the forest floor)."""
        self.assertEqual(sf.MATERIALS[:len(self.OLD_MATERIALS)], self.OLD_MATERIALS)
        old = np.arange(64 * 64, dtype=np.int64).reshape(64, 64) % len(self.OLD_MATERIALS)
        idx = old.astype(np.uint8)
        with tempfile.TemporaryDirectory() as d:
            name, used = sf.write_ter(d, "old.ter", np.zeros((64, 64), np.uint16), idx)
            data = open(os.path.join(d, name), "rb").read()
            n = struct.unpack_from("<I", data, 1)[0]
            off = 5 + 2 * n * n
            lay = np.frombuffer(data[off:off + n * n], np.uint8).reshape(n, n)
            o, names = off + n * n + 4, []
            for _ in range(struct.unpack_from("<I", data, off + n * n)[0]):
                names.append(data[o + 1:o + 1 + data[o]].decode())
                o += 1 + data[o]
            self.assertEqual(names[-1], "beamngEarthDirt", "the listing ends with the default dirt")
            kept = lay != heightmap.TER_HOLE            # (write_ter's edge holes)
            self.assertGreater(int(kept.sum()), 60 * 60)
            got = np.array(names, object)[lay[kept]]
            want = np.array([m for m, _ in self.OLD_MATERIALS], object)[old[kept]]
            self.assertTrue((got == want).all(), "every sample its old material")
            masks = sf.write_masks(idx, d, "old")
            for i, (m, _) in enumerate(self.OLD_MATERIALS):
                mk = np.array(Image.open(os.path.join(d, masks[i])))
                self.assertTrue(np.array_equal(mk == 255, old == i), m)

    def test_new_zealands_scrub_is_bush_and_holds_on_steep_ground(self):
        n = 8
        scrub = np.full((n, n), 20, np.uint8)
        x = np.tile(np.arange(n) * 2.0, (n, 1))
        deg = lambda d: x * np.tan(np.radians(d))
        at = lambda lat, lon: (np.full((n, n), lat), np.full((n, n), lon))
        nz, au = at(-35.6, 174.0), at(-33.9, 151.2)
        for d, want in ((0.0, sf.BUSH), (42.0, sf.BUSH), (52.0, sf.ROCK)):
            self.assertTrue((sf.classify(scrub, deg(d), 2.0, *nz) == want).all(), d)
        self.assertTrue((sf.classify(scrub, deg(0.0), 2.0, *au) == sf.DUSTY).all(), "elsewhere as before")
        self.assertTrue((sf.classify(scrub, deg(42.0), 2.0, *au) == sf.ROCK).all())

    def test_unknown_class_is_dirt(self):
        self.assertEqual(sf.classify(np.array([[7, 255]], np.uint8), np.zeros((1, 2)), 2.0).tolist(), [[sf.DIRT, sf.DIRT]])

    def test_steep_ground_is_rock_but_snow_stays(self):
        n = 8
        u = np.tile(np.arange(n) * 2.0 * 1.2, (n, 1))          # slope 1.2 (50 deg) along x
        grass = np.full((n, n), 30, np.uint8)
        self.assertTrue((sf.classify(grass, u, 2.0) == sf.ROCK).all())
        self.assertTrue((sf.classify(np.full((n, n), 70, np.uint8), u, 2.0) == sf.SNOW).all())
        gentle = np.tile(np.arange(n) * 2.0 * 0.5, (n, 1))     # 27 deg: not rock
        self.assertTrue((sf.classify(grass, gentle, 2.0) == sf.GRASS).all())

    def test_town_yards_are_mostly_lawn_in_the_east_less_in_the_dry_west(self):
        def share(lat, lon):
            la, lo = np.meshgrid(np.linspace(lat, lat + 0.02, 200), np.linspace(lon, lon + 0.02, 200))
            idx = sf.classify(np.full(la.shape, 50, np.uint8), np.zeros(la.shape), 2.0, la, lo)
            self.assertTrue(np.isin(idx, (sf.LAWN, sf.DIRT)).all())
            return float((idx == sf.LAWN).mean())
        east, moab = share(39.28, -76.60), share(38.57, -109.56)
        self.assertGreater(east, 0.8, "Baltimore")
        self.assertLess(moab, east - 0.05, "Moab: fewer (the photo decides in detail mode: photo_lawns)")
        grass = np.full((2, 2), 30, np.uint8)
        self.assertTrue((sf.classify(grass, np.zeros((2, 2)), 2.0, np.full((2, 2), 39.3), np.full((2, 2), -76.6)) == sf.GRASS).all())

    def test_shared_blank_masks_survive_repainting_and_link_failure(self):
        from pathlib import Path
        import terraincache
        idx = np.full((32, 32), sf.LAWN, np.uint8)
        with tempfile.TemporaryDirectory() as root, unittest.mock.patch.object(terraincache, "COMPACT_OUTPUT", True):
            folder = Path(root, "BeamNG.drive", "current", "temp", "beamngEarth", "s1")
            folder.mkdir(parents=True)
            with unittest.mock.patch.object(os, "link", side_effect=OSError("no links")) as link:
                plain = sf.write_masks(idx, str(folder), "plain")
                self.assertTrue(link.called)
            linked = sf.write_masks(idx, str(folder), "linked")
            for a, b in zip(plain, linked, strict=True):
                self.assertEqual((folder / a).read_bytes(), (folder / b).read_bytes())
            dirt, snow = (folder / linked[i] for i in (sf.DIRT, sf.SNOW))
            try:
                os.link(snow, folder / "probe")
            except OSError:
                return  # the fallback was checked above
            self.assertTrue(dirt.samefile(snow))
            before = snow.read_bytes()
            sf._changed_masks(str(folder), linked, np.full_like(idx, sf.DIRT), [sf.DIRT])
            self.assertFalse(dirt.samefile(snow))
            self.assertNotEqual(dirt.read_bytes(), before)
            self.assertEqual(snow.read_bytes(), before)

    def test_deferred_terrain_matches_repaint_including_holes(self):
        import terraincache
        from pathlib import Path
        grid = np.arange(1024, dtype=np.uint16).reshape(32, 32)
        idx = np.full(grid.shape, sf.LAWN, np.uint8)
        idx[3:7, :] = sf.SNOW
        idx[9, 3:9] = heightmap.TER_HOLE
        rgb = np.full((64, 64, 3), 105, np.uint8)
        rgb[32:, :, 1] = 200
        for photo in (rgb, None):
            with tempfile.TemporaryDirectory() as d:
                with unittest.mock.patch.object(terraincache, "COMPACT_OUTPUT", True), sf.defer_terrain() as job:
                    names = sf.write_masks(idx, d, "new", True)
                    name, used = sf.write_ter(d, "new.ter", grid, idx)
                self.assertFalse(Path(d, name).exists())
                info = dict(job, ter=name, mats=used, layers=names)
                self.assertTrue(sf.finish_terrain(d, info, photo))
                self.assertNotIn("_terrain", info)
                ref = sf.write_masks(idx, d, "ref", True)
                sf.write_ter(d, "ref.ter", grid, idx)
                if photo is not None:
                    self.assertGreater(sf.photo_lawns(d, "ref.ter", ref, photo), 0)
                for a, b in zip([name] + names, ["ref.ter"] + ref, strict=True):
                    self.assertEqual(Path(d, a).read_bytes(), Path(d, b).read_bytes(), a)

    def test_photo_lawns_only_where_the_photo_is_green(self):
        import tempfile
        n = 16
        idx = np.full((n, n), sf.LAWN, np.uint8)
        idx[:, :4] = sf.ASPHALT
        rgb = np.zeros((64, 64, 3), np.uint8)
        rgb[:] = (190, 188, 180)                    # pale paving ...
        rgb[:32] = (70, 110, 50)                    # ... the north half a lawn
        with tempfile.TemporaryDirectory() as d:
            _, used = sf.write_ter(d, "b.ter", np.zeros((n, n), np.uint16), idx)
            names = sf.write_masks(idx[::-1], d, "b")
            changed = sf.photo_lawns(d, "b.ter", names, rgb)
            with open(os.path.join(d, "b.ter"), "rb") as f:
                lay = _glob(np.frombuffer(f.read()[5 + 2 * n * n:5 + 3 * n * n], np.uint8).reshape(n, n), used)
            inner = lay[1:-1, 4:-1]                 # (the edge ring is holes)
            self.assertTrue((inner[: n // 2 - 1] == sf.DIRT).all(), "south half: paved")
            self.assertTrue((inner[n // 2:] == sf.LAWN).all(), "north half: lawn")
            self.assertTrue((lay[1:-1, 1:4] == sf.ASPHALT).all())
            self.assertGreater(changed, 0)
            lawn_mask = np.array(Image.open(os.path.join(d, names[sf.LAWN])))
            self.assertEqual(lawn_mask[1, 8], 255)
            self.assertEqual(lawn_mask[-2, 8], 0)


def _glob(lay, used):
    """A .ter's layer map (indices into its own list) as MATERIALS indices."""
    lut = np.full(256, 255, np.uint8)
    lut[:len(used)] = used
    return lut[lay]


ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# origin/dev before S3 of PR #1574 (S0's level and mod assets in, no New Zealand surface): the surface every place outside
# New Zealand keeps. Pinned, not origin/dev: once S3 is on dev, dev would compare with itself. A later deliberate change
# of the ground elsewhere moves this pin (or sets BNGE_PARITY_REF).
PARITY_REF = "5efcc20b0"


def _pinned(name):
    """server/<name>.py at PARITY_REF (BNGE_PARITY_REF: another ref) as a module of its own, or None when that commit is
    not here (no git, a git archive, a shallow clone). It executes the Python source `git show` prints from this
    repository's own history (exec, under its own module name; today's modules for its imports). A ref asked for by
    name that cannot be read fails, and so does a pinned module that no longer loads with today's modules."""
    import subprocess
    import types
    explicit = os.environ.get("BNGE_PARITY_REF")
    ref = explicit or PARITY_REF
    try:
        src = subprocess.run(["git", "show", f"{ref}:server/{name}.py"], cwd=ROOT, capture_output=True, text=True,
                             check=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        if explicit:
            raise
        return None
    mod = types.ModuleType(f"{name}_parity_ref")
    mod.__file__ = os.path.join(ROOT, "server", f"{name}.py")
    sys.modules[mod.__name__] = mod
    exec(compile(src, f"{ref}:server/{name}.py", "exec"), mod.__dict__)
    return mod


def _block(lat0, lon0, rows, cols, square=2.0):
    """(lat, lon) of a rows x cols lattice `square` m apart, row 0 at lat0 (north), column 0 at lon0 (west)."""
    r, c = np.mgrid[0:rows, 0:cols].astype(np.float64)
    return lat0 - r * square / sf.M_PER_DEG, lon0 + c * square / (sf.M_PER_DEG * np.cos(np.radians(lat0)))


def _valley(cols, square, step_deg):
    """Heights rising east by one step of step_deg[x] degrees after column x: the slope classify measures at a column
    is the mean of the tangents of the steps either side (the one step at an edge)."""
    return np.concatenate([[0.0], np.cumsum(square * np.tan(np.radians(step_deg)))])[:cols]


def _message(info, materials=None):
    """The block's terrain message as earthd.Connection.terrain_msg makes it (materials None) or as the native call
    makes it with `materials` (PARITY_REF's terrain_msg passed its surface.MATERIALS): a stand-in server, no far cover."""
    import types
    from unittest import mock
    conn = earthd.Connection.__new__(earthd.Connection)
    conn.s = types.SimpleNamespace(vfs_dir="v", layout=types.SimpleNamespace(block=1024), note_base=lambda k, b: None)
    key = ("a1", 0.0, 0.0)
    if materials is not None:
        return earthd.fast._ef.terrain_message(conn, key, dict(info), heightmap.SQUARE, materials)
    with mock.patch.object(earthd.Connection, "far_cover", lambda self, k, i: {}):
        return earthd.Connection.terrain_msg(conn, key, dict(info))


def _mask_files(d):
    """{file name: bytes} of the masks in folder d."""
    out = {}
    for n in sorted(os.listdir(d)):
        with open(os.path.join(d, n), "rb") as f:
            out[n] = f.read()
    return out


class NewZealandBushTest(unittest.TestCase):
    """New Zealand's bush floor (S3 of PR #1574, thrashcardiom): WorldCover tree cover inside NZ_BOX is the bush layer
    (bngEarthGroundBush: no grass, ferns and bush plants, groundcover.lua), and stays bush up to NZ_BUSH_ROCK_DEG."""

    def test_new_zealand_bush_has_no_grass(self):
        """No grass under the trees of New Zealand's bush."""
        classes = np.array([[10, 30], [10, 20]], np.uint8)
        u = np.zeros((2, 2))
        nz = sf.classify(classes, u, 1.0, np.full((2, 2), -35.6), np.full((2, 2), 174.0))
        self.assertEqual(nz.tolist(), [[sf.BUSH, sf.GRASS], [sf.BUSH, sf.BUSH]], "its scrub the bush floor")
        for lat, lon in ((-33.9, 151.2), (52.0, 5.0)):
            got = sf.classify(classes, u, 1.0, np.full((2, 2), lat), np.full((2, 2), lon))
            self.assertEqual(got.tolist(), [[sf.FOREST, sf.GRASS], [sf.FOREST, sf.DUSTY]], "elsewhere as before")
        self.assertEqual(sf.MATERIALS[sf.BUSH], ("bngEarthGroundBush", "DIRT"))
        import vegetation
        if hasattr(vegetation, "NZ_BOX"):       # (S2 of #1574, the bush's trees: one box for both)
            self.assertEqual(sf.NZ_BOX, vegetation.NZ_BOX)

    def test_new_zealands_bush_stays_on_steep_ground(self):
        """Tree cover in New Zealand is bush up to NZ_BUSH_ROCK_DEG, rock past it; other ground and other countries
        are rock from ROCK_SLOPE_DEG as before."""
        n = 8
        x = np.tile(np.arange(n) * 2.0, (n, 1))
        tree, grass = np.full((n, n), 10, np.uint8), np.full((n, n), 30, np.uint8)
        nz = (np.full((n, n), -35.6), np.full((n, n), 174.0))
        au = (np.full((n, n), -33.9), np.full((n, n), 151.2))
        deg = lambda d: x * np.tan(np.radians(d))   # noqa: E731
        for d, want in ((27.0, sf.BUSH), (42.0, sf.BUSH), (49.0, sf.BUSH), (52.0, sf.ROCK), (70.0, sf.ROCK)):
            self.assertTrue((sf.classify(tree, deg(d), 2.0, *nz) == want).all(), d)
        self.assertTrue((sf.classify(grass, deg(42.0), 2.0, *nz) == sf.ROCK).all(), "open ground")
        self.assertTrue((sf.classify(tree, deg(42.0), 2.0, *au) == sf.ROCK).all(), "elsewhere")
        self.assertTrue((sf.classify(tree, deg(27.0), 2.0, *au) == sf.FOREST).all())

    def test_appended_and_handled_like_the_forest_floor(self):
        """BUSH is a new index after the first 20 (blockcache keeps blocks' index maps: the 20 before mean what they meant), and
        every land-cover rule that takes the forest floor takes the bush too."""
        self.assertEqual(sf.BUSH, 20)
        for rule in (sf.VERGE_FROM, sf.SNOW_FROM, sf.FOLD_FROM):
            self.assertIn(sf.FOREST, rule)
            self.assertIn(sf.BUSH, rule)

    def test_the_level_and_the_mod_have_every_layer(self):
        """S0's level TerrainMaterials (with the server's ground models), terrain.lua's looks and groundcover.lua's bush
        layer name what the server lists."""
        import json
        lua = os.path.join(ROOT, "mod", "beamng_earth", "lua", "ge", "extensions", "beamngEarth")
        with open(os.path.join(ROOT, "mod", "beamng_earth", "levels", "beamng_earth", "art", "terrains",
                               "main.materials.json")) as f:
            level = json.load(f)
        with open(os.path.join(lua, "terrain.lua")) as f:
            terrain = f.read()
        with open(os.path.join(lua, "groundcover.lua")) as f:
            groundcover = f.read()
        for name, model in sf.MATERIALS:
            with self.subTest(name):
                self.assertEqual(level.get(name, {}).get("class"), "TerrainMaterial")
                self.assertEqual(level[name].get("groundmodelName"), model)
                self.assertIn(f"  {name} = ", terrain)
        self.assertIn("  bngEarthGroundBush = look(", terrain)
        self.assertIn("M.BUSH = 'bngEarthGroundBush'", groundcover)

    def test_box_edges(self):
        """NZ_BOX's edges are inclusive and lie in the open sea; the islands around it keep the forest floor (the
        Chatham Islands too, east of the antimeridian: left for later, as in S1's buildings)."""
        inside = ((-34.0, 172.7), (-47.6, 167.8), (-41.3, 166.0), (-41.3, 179.0), (-34.43, 172.68), (-47.0, 167.8),
                  (-45.03, 168.66), (-36.85, 174.76), (-41.29, 174.78))
        outside = ((-33.999, 172.7), (-47.601, 167.8), (-41.3, 165.999), (-41.3, 179.001), (-40.0, 179.5),
                   (-40.0, 180.0), (-40.0, -180.0), (-43.95, -176.56), (-29.03, 167.95), (-29.25, -177.9),
                   (-18.14, 178.44), (-54.5, 158.9), (-42.88, 147.33), (19.7, -155.5), (41.3, 174.78),
                   (-41.3, -174.78), (float("nan"), 174.0), (-41.3, float("nan")))
        for points, want in ((inside, sf.BUSH), (outside, sf.FOREST)):
            lat = np.array([[p[0] for p in points]])
            lon = np.array([[p[1] for p in points]])
            got = sf.classify(np.full(lat.shape, 10, np.uint8), np.zeros(lat.shape), 2.0, lat, lon)
            self.assertEqual(got[0].tolist(), [want] * len(points), points)
        # one block over the box's line: each sample by its own position
        lat, lon = _block(-41.3, 178.9995, 4, 40)
        got = sf.classify(np.full(lat.shape, 10, np.uint8), np.zeros(lat.shape), 2.0, lat, lon)
        np.testing.assert_array_equal(got, np.where(lon <= 179.0, sf.BUSH, sf.FOREST))
        self.assertTrue((lon > 179.0).any() and (lon <= 179.0).any())

    def test_a_bush_block_writes_and_sends_its_bush_mask(self):
        """A block with bush samples writes the bush layer's mask (the last of 21) and its terrain message lists it,
        with or without the .ter's own list ("mats"); every listed mask is on disk (terrain.lua drops all layers when
        one is missing)."""
        n = 32
        lat, lon = _block(-41.2830, 174.7600, n, n)
        classes = np.full((n, n), 10, np.uint8)
        classes[: n // 2] = 30
        idx = sf.classify(classes, np.zeros((n, n)), 2.0, lat, lon)
        self.assertEqual(sorted(np.unique(idx).tolist()), [sf.GRASS, sf.BUSH])
        with tempfile.TemporaryDirectory() as d:
            names = sf.write_masks(idx, d, "hm_1_0_0")
            self.assertEqual(names, sf.mask_names("hm_1_0_0")[:sf.BUSH + 1], "none past the last layer used")
            bush = np.array(Image.open(os.path.join(d, names[sf.BUSH])))
            self.assertTrue(((bush == 255) == (idx == sf.BUSH)).all())
            _, used = sf.write_ter(d, "t.ter", np.zeros((n, n), np.uint16), idx)
            info = {"heightmap": "hm_1_0_0.png", "zBase": 0.0, "maxHeight": 64.0, "q": 1 / 1024, "layers": names,
                    "ter": "t.ter"}
            for with_mats in (True, False):
                msg = _message(dict(info, mats=used) if with_mats else info)
                self.assertIn(f"v/{names[sf.BUSH]}", msg["layers"], with_mats)
                self.assertIn(["bngEarthGroundBush", "DIRT"], msg["materials"], with_mats)
                self.assertEqual(len(msg["layers"]), len(msg["materials"]))
                for m in msg["layers"]:
                    self.assertTrue(os.path.exists(os.path.join(d, m[2:])), m)

    def test_wellington_block(self):
        """Golden: a 32 x 32 block at 2 m in Wellington's town belt (the byte guard's corpus has no NZ place). Its heights
        rise east: columns 0-15 at 0 and 30 deg (column 8 measures (tan 0 + tan 30) / 2 = 0.29), 16-23 at 45 deg
        (column 16 measures (tan 30 + tan 45) / 2 = 0.79: past tan 35 = 0.70, under tan 50 = 1.19), 24-31 at 60 deg
        (column 24 measures (tan 45 + tan 60) / 2 = 1.37, past tan 50). Rows 0-7 and 24-31 tree cover, 8-11 grassland,
        12-15 shrubland, 16-21 built-up, 22-23 cropland (WorldCover 10, 30, 20, 50, 40), no water (no sandy shore)."""
        n, sq = 32, 2.0
        lat, lon = _block(-41.2830, 174.7600, n, n, sq)
        u = np.tile(_valley(n, sq, [0.0] * 8 + [30.0] * 8 + [45.0] * 8 + [60.0] * 7), (n, 1))
        classes = np.zeros((n, n), np.uint8)
        trees = (slice(0, 8), slice(24, 32))
        classes[trees[0]] = classes[trees[1]] = 10
        classes[8:12], classes[12:16], classes[16:22], classes[22:24] = 30, 20, 50, 40
        got = sf.classify(classes, u, sq, lat, lon)

        gentle, steep, cliff = slice(0, 16), slice(16, 24), slice(24, 32)
        want = np.full((n, n), sf.ROCK, np.uint8)      # open ground from 35 deg, everything from 50
        for s in trees:
            want[s, gentle] = sf.BUSH        # tree cover in NZ: the bush floor, not the forest floor
            want[s, steep] = sf.BUSH         # 45 deg: rock elsewhere, bush in NZ (under NZ_BUSH_ROCK_DEG)
            want[s, cliff] = sf.ROCK         # 60 deg: rock in NZ too
        want[8:12, gentle] = sf.GRASS        # Wellington's climate (Cfb) is not arid: grass, not dry grass
        want[12:16, gentle] = sf.BUSH        # shrubland in NZ: the bush floor
        want[12:16, steep] = sf.BUSH         # ... and holds to NZ_BUSH_ROCK_DEG, as the bush
        lawn = sf.lawns(lat[16:22, gentle], lon[16:22, gentle])
        want[16:22, gentle] = np.where(lawn, sf.LAWN, sf.DIRT)      # built-up: yards by the world-fixed lawn noise
        want[22:24, gentle] = sf.CROP
        self.assertEqual(got.dtype, np.uint8)
        np.testing.assert_array_equal(got, want)
        self.assertTrue(lawn.any())

        # the same block in Hobart (outside the box): dev's ground, the forest floor and rock from 35 deg
        tas = sf.classify(classes, u, sq, *_block(-42.8830, 147.3300, n, n, sq))
        for s in trees:
            self.assertTrue((tas[s, gentle] == sf.FOREST).all() and (tas[s, 16:] == sf.ROCK).all())

        # the block's .ter lists the bush (in MATERIALS order, the level's dirt last) and its stand-in photo is olive
        import l0roads
        with tempfile.TemporaryDirectory() as d:
            _, used = sf.write_ter(d, "w.ter", np.zeros((n, n), np.uint16), got)
            _, _, names = l0roads.read_ter(os.path.join(d, "w.ter"))
        self.assertEqual(used, [sf.GRASS, sf.ROCK, sf.LAWN, sf.CROP, sf.BUSH, sf.DIRT])
        self.assertEqual(names, [sf.MATERIALS[i][0] for i in used])
        pal = l0roads.ground_palette(names, -41.283, 174.76, True)
        self.assertEqual(pal[-2].tolist(), [62, 70, 42], "the bush floor's stand-in colour: dark olive")
        self.assertEqual(pal[-1].tolist(), [126, 118, 102], "the level's dirt, as before")


class ElsewhereParityTest(unittest.TestCase):
    """Outside New Zealand the ground is what PARITY_REF makes, byte for byte (S3 of PR #1574): the land-cover
    materials, the natural ground, the .ter, the layer fold, the stand-in photo's colours."""
    PLACES = ((-33.87, 151.21), (-37.81, 144.96), (-42.88, 147.33), (-29.03, 167.95), (-33.9, 172.7), (-40.0, 179.5),
              (-43.95, -176.56), (-18.14, 178.44), (-54.5, 158.9), (19.7, -155.5), (40.71, -74.0), (51.5, -0.12),
              (35.68, 139.69), (52.52, 13.4), (36.1, -115.2), (46.0, 7.75), (-41.3, -174.78), (41.3, 174.78))
    # (not 90, the herbaceous wetland: its own layer everywhere, WET)
    CLASSES = np.array([0, 10, 10, 10, 20, 30, 40, 50, 60, 70, 80, 95, 95, 100, 7], np.uint8)

    @classmethod
    def setUpClass(cls):
        cls.dev = _pinned("surface")
        cls.dev_l0 = _pinned("l0roads")
        if cls.dev is None or cls.dev_l0 is None:
            raise unittest.SkipTest(f"commit {PARITY_REF} not here to compare with")

    def block(self, k, lat0, lon0, n=40, sq=2.0):
        """A block of 5 x 5-sample patches of every class (shores, yards, tree cover) on slopes of 0-70 deg."""
        rng = np.random.default_rng(1574 + k)
        classes = np.kron(rng.choice(self.CLASSES, (n // 5, n // 5)), np.ones((5, 5), np.uint8)).astype(np.uint8)
        angles = np.array([0.0, 0.0, 20.0, 34.0, 36.0, 45.0, 49.0, 51.0, 70.0])
        u = _valley(n, sq, rng.choice(angles, n - 1))[None, :] + _valley(n, sq, rng.choice(angles, n - 1))[:, None]
        return classes, u, _block(lat0, lon0, n, n, sq)

    def test_classify_matches(self):
        seen = set()
        for k, (lat0, lon0) in enumerate(self.PLACES):
            classes, u, (lat, lon) = self.block(k, lat0, lon0)
            got = sf.classify(classes, u, 2.0, lat, lon)
            want = self.dev.classify(classes, u, 2.0, lat, lon)
            self.assertEqual(got.dtype, want.dtype)
            np.testing.assert_array_equal(got, want, err_msg=str((lat0, lon0)))
            self.assertFalse((got == sf.BUSH).any())
            seen |= set(np.unique(want[classes == 10]).tolist())
            np.testing.assert_array_equal(sf.classify(classes, u, 2.0), self.dev.classify(classes, u, 2.0))
        self.assertLessEqual({sf.FOREST, sf.ROCK}, seen, "tree cover on gentle and steep ground")

    def test_tables_ter_fold_and_colours_match(self):
        n = len(self.dev.MATERIALS)
        self.assertEqual(sf.MATERIALS[:n], self.dev.MATERIALS, "the persisted indices")
        for name in ("VERGE_FROM", "SNOW_FROM", "FOLD_FROM"):
            self.assertEqual(tuple(m for m in getattr(sf, name) if m not in (sf.BUSH, sf.WET)), getattr(self.dev, name), name)
        self.assertEqual({k: v for k, v in dict(sf.LOOKALIKE).items() if k not in (sf.WET, sf.LAVENDER)},
                         dict(self.dev.LOOKALIKE))
        import l0roads
        self.assertEqual({k: v for k, v in l0roads.GROUND_RGB.items()
                          if k not in ("bngEarthGroundBush", "bngEarthGroundWet")},
                         self.dev_l0.GROUND_RGB)
        names = [m for m, _ in self.dev.MATERIALS]
        for lat, lon, known in ((51.5, -0.12, True), (36.1, -115.2, False), (-33.87, 151.21, False)):
            np.testing.assert_array_equal(l0roads.ground_palette(names, lat, lon, known),
                                          self.dev_l0.ground_palette(names, lat, lon, known))
        rng = np.random.default_rng(1574)
        for k in range(6):
            idx = rng.integers(0, n, (64, 64)).astype(np.uint8)
            idx[rng.random((64, 64)) < 0.6] = sf.GRASS
            land = idx.copy()
            np.testing.assert_array_equal(sf.fold_layers(idx.copy(), land, 1.0),
                                          self.dev.fold_layers(idx.copy(), land, 1.0))
            self.assertEqual(sf.used_materials(idx), self.dev.used_materials(idx))
            with tempfile.TemporaryDirectory() as d:
                a = sf.write_ter(d, "a.ter", np.zeros((64, 64), np.uint16), idx)
                b = self.dev.write_ter(d, "b.ter", np.zeros((64, 64), np.uint16), idx)
                self.assertEqual(a[1], b[1])
                with open(os.path.join(d, "a.ter"), "rb") as fa, open(os.path.join(d, "b.ter"), "rb") as fb:
                    self.assertEqual(fa.read(), fb.read())

    def test_masks_and_message_match(self):
        """A block with no bush writes PARITY_REF's 20 masks, the same bytes, and sends the same terrain message, with
        the .ter's own list ("mats") and without it (the message's fallback lists every mask written)."""
        n = len(self.dev.MATERIALS)
        rng = np.random.default_rng(1574)
        for k in range(4):
            idx = rng.integers(0, n, (64, 64)).astype(np.uint8)
            idx[rng.random((64, 64)) < 0.5] = sf.GRASS
            with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
                got = sf.write_masks(idx, a, "hm_1_0_0", south_first=bool(k % 2))
                want = self.dev.write_masks(idx, b, "hm_1_0_0", south_first=bool(k % 2))
                self.assertEqual(got, want)
                self.assertEqual(_mask_files(a), _mask_files(b))
                _, used = sf.write_ter(a, "t.ter", np.zeros((64, 64), np.uint16), idx)
            info = {"heightmap": "hm_1_0_0.png", "zBase": 0.0, "maxHeight": 64.0, "q": 1 / 1024, "ter": "t.ter"}
            for extra in ({"mats": used}, {}):
                self.assertEqual(_message(dict(info, layers=got, **extra)),
                                 _message(dict(info, layers=want, **extra), self.dev.MATERIALS), extra)

    def test_natural_ground_matches(self):
        """paint_natural (a glacier over loose ground, a meadow and the forest floor; a bare-rock polygon) as
        PARITY_REF paints it, at every place: its surface.py with its natural.py (pinned too: Codex r1 P3 on S3)."""
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from unittest import mock
        import natural
        from test_natural import feats
        dev_natural = _pinned("natural")
        self.assertIsNotNone(dev_natural)
        for lat0, lon0 in self.PLACES:
            lat, lon = np.meshgrid(np.linspace(lat0 + 0.001, lat0, 101), np.linspace(lon0, lon0 + 0.001, 101),
                                   indexing="ij")
            idx = np.full(lat.shape, sf.LOOSE, np.uint8)
            idx[:12, :] = sf.GRASS
            idx[:, 85:] = sf.FOREST

            def box(s, w, n_, e):
                return [(lon0 + w, lat0 + s), (lon0 + w, lat0 + n_), (lon0 + e, lat0 + n_), (lon0 + e, lat0 + s),
                        (lon0 + w, lat0 + s)]
            f = feats(3, [box(0.0006, 0.0006, 0.00099, 0.00099), box(0.0, 0.0002, 0.00099, 0.0004)],
                      ["glacier", "bare_rock"], [{}, {}], [None, None])
            with mock.patch.multiple(natural, GROUND=True, CLIFFS=False):
                got = sf.paint_natural(idx.copy(), lat, lon, [f])
            with mock.patch.multiple(dev_natural, GROUND=True, CLIFFS=False), \
                    mock.patch.dict(sys.modules, {"natural": dev_natural}):     # (its `import natural`)
                want = self.dev.paint_natural(idx.copy(), lat, lon, [f])
            np.testing.assert_array_equal(got, want, err_msg=str((lat0, lon0)))
            self.assertTrue((want == sf.SNOW).any() and (want[:, 85:] == sf.FOREST).all(), (lat0, lon0))


class LateLayersTest(unittest.TestCase):
    """The layers after the first 20 (BUSH, WET, LAVENDER) in a block's masks, .ter and terrain message: every index the
    .ter lists has its mask (a wetland or lavender block without bush had 20 masks and an IndexError in
    terrain_message: its ground never came)."""

    def send(self, idx, n_masks):
        n = idx.shape[0]
        with tempfile.TemporaryDirectory() as d:
            layers = sf.write_masks(idx, d, "hm_1_0_0", south_first=True)
            self.assertEqual(layers, sf.mask_names("hm_1_0_0")[:n_masks])
            self.assertEqual(sorted(os.listdir(d)), sorted(layers))
            _, used = sf.write_ter(d, "t.ter", np.zeros((n, n), np.uint16), idx)
            self.assertTrue(set(np.unique(idx).tolist()) <= set(used))
            info = {"heightmap": "hm_1_0_0.png", "zBase": 0.0, "maxHeight": 64.0, "q": 1 / 1024, "layers": layers,
                    "ter": "t.ter"}
            msg = _message(dict(info, mats=used))
            self.assertEqual(msg["layers"], [f"v/{layers[i]}" for i in used])
            self.assertEqual(msg["materials"], [list(sf.MATERIALS[i]) for i in used])
            for i in np.unique(idx).tolist():
                got = np.array(Image.open(os.path.join(d, layers[i])))
                np.testing.assert_array_equal(got == 255, idx[::-1] == i)
            every = _message(info)              # (no list of the .ter's: every mask written)
            self.assertEqual(every["layers"], [f"v/{m}" for m in layers])
            self.assertEqual(every["materials"], [list(m) for m in sf.MATERIALS[:len(layers)]])

    def test_every_mix_of_the_late_layers_is_sent(self):
        for late in ((), (sf.BUSH,), (sf.WET,), (sf.LAVENDER,), (sf.BUSH, sf.WET), (sf.BUSH, sf.LAVENDER),
                     (sf.WET, sf.LAVENDER), (sf.BUSH, sf.WET, sf.LAVENDER)):
            with self.subTest([sf.MATERIALS[i][0] for i in late]):
                idx = np.full((64, 64), sf.GRASS, np.uint8)
                for k, m in enumerate(late):
                    idx[8 + 16 * k:20 + 16 * k, 10:50] = m
                self.send(idx, max(late, default=sf.BUSH - 1) + 1)

    def test_a_wetland_from_the_land_cover_is_sent(self):
        lat, lon = _block(26.0, -80.6, 64, 64)
        idx = sf.classify(np.full((64, 64), 90, np.uint8), np.zeros((64, 64)), 2.0, lat, lon)
        self.assertEqual(np.unique(idx).tolist(), [sf.WET])
        self.send(idx, sf.WET + 1)

    def test_a_marsh_is_snowed_over(self):
        self.assertIn(sf.WET, sf.SNOW_FROM)
        self.assertNotIn(sf.MUD, sf.SNOW_FROM)


class RollbackTest(unittest.TestCase):
    """Going back to PARITY_REF's code on the same cache (Codex r1 P2 on S3): a terrain block kept with the bush layer
    (MATERIALS index 20) cannot be written by the older code (its write_ter indexes 20 materials), so the older code
    must not take it as a stand-in (BNE_STALE_REVISIT's stale lookup: blockcache.Build.stale_hit asks
    revisit.readable(gen, "block"), the block read format of the generation that kept it)."""

    @classmethod
    def setUpClass(cls):
        cls.dev = _pinned("surface")
        cls.dev_rv = _pinned("revisit")
        if cls.dev is None or cls.dev_rv is None:
            raise unittest.SkipTest(f"commit {PARITY_REF} not here to compare with")

    def nz_block(self, n=64):
        lat, lon = _block(-41.2830, 174.7600, n, n)
        return sf.classify(np.full((n, n), 10, np.uint8), np.zeros((n, n)), 2.0, lat, lon)

    def test_the_older_code_cannot_write_a_bush_block(self):
        """The witness: the older code's .ter of an NZ forest block raises (the reason it must not read one)."""
        idx = self.nz_block()
        self.assertEqual(sf.used_materials(idx), [sf.BUSH])
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(IndexError):
                self.dev.write_ter(d, "nz.ter", np.zeros(idx.shape, np.uint16), idx)

    def test_the_older_code_does_not_read_our_blocks(self):
        import revisit
        ours = {"read": revisit.generation()["read"]}   # (with its isolation epoch: tq557 iso-F)
        self.assertTrue(revisit.readable(ours, "block"))
        self.assertGreater(revisit.READ_FORMAT["block"], self.dev_rv.READ_FORMAT["block"])
        self.assertFalse(self.dev_rv.readable(ours, "block"), "the older code's stale lookup refuses our blocks")
        theirs = {"read": dict(self.dev_rv.READ_FORMAT, mod=revisit.mod_version())}
        self.assertFalse(revisit.readable(theirs, "block"), "and ours theirs (the opt-in stale path: once)")
        for kind in set(revisit.READ_FORMAT) - {"block"}:
            self.assertEqual(revisit.READ_FORMAT[kind], self.dev_rv.READ_FORMAT[kind], kind)


class ReadTerTest(unittest.TestCase):
    def _ter(self, d, name, q, lay, names):
        n = len(q)
        with open(os.path.join(d, name), "wb") as f:
            f.write(struct.pack("<BI", 9, n) + q.astype("<u2").tobytes() + lay.tobytes()
                    + struct.pack("<I", len(names)) + b"".join(bytes([len(s)]) + s.encode() for s in names))

    def test_layers_and_heights(self):
        """The layer map in MATERIALS' indices (an unknown name: DIRT; a repeated one: its last place; an index past
        the list: a hole), the file's own bytes, writable; every step-th height as the engine computes it."""
        order = [m for m, _ in sf.MATERIALS]
        names = [order[3], "no such material", order[0], order[3]]
        n = 32
        q = (np.arange(n * n, dtype=np.uint32) * 2654435761 >> 7).astype(np.uint16).reshape(n, n)
        lay = (np.arange(n * n) % 5).astype(np.uint8).reshape(n, n)
        lay[0, 0] = heightmap.TER_HOLE
        with tempfile.TemporaryDirectory() as d:
            self._ter(d, "a.ter", q, lay, names)
            with open(os.path.join(d, "a.ter"), "rb") as f:
                raw = f.read()
            data, side, off, got, local = sf._read_ter(os.path.join(d, "a.ter"))
            self.assertEqual((type(data), bytes(data), side, off), (bytearray, raw, n, 5 + 2 * n * n))
            want = np.full(256, heightmap.TER_HOLE, np.uint8)
            want[:4] = [3, sf.DIRT, 0, 3]
            np.testing.assert_array_equal(got, want[lay])
            self.assertTrue(got.dtype == np.uint8 and got.flags.writeable)
            back = np.full(256, heightmap.TER_HOLE, np.uint8)
            for i, g in enumerate(want[:4]):
                back[g] = i
            np.testing.assert_array_equal(local, back)
            for step in (1, 5, 16):
                u, side, idx = sf.ter_heights(d, "a.ter", -12.7, 301.3, step)
                np.testing.assert_array_equal(idx, np.arange(0, n, step))
                w = heightmap.heights(q[np.ix_(idx, idx)], -12.7, 301.3)
                self.assertEqual((side, u.dtype, u.tobytes()), (n, w.dtype, w.tobytes()))
            with self.assertRaises(FileNotFoundError):
                sf.ter_heights(d, "none.ter", 0.0, 1.0)


class CompactTerTest(unittest.TestCase):
    def test_the_ter_lists_only_the_materials_used(self):
        # each material a .ter lists costs the swap's first draw ~20 ms (in-game probes 2026-10-18)
        import struct
        import tempfile
        n = 16
        idx = np.full((n, n), sf.GRASS, np.uint8)
        idx[:, :4] = sf.ASPHALT
        idx[:4] = sf.LAWN
        with tempfile.TemporaryDirectory() as d:
            _, used = sf.write_ter(d, "b.ter", np.zeros((n, n), np.uint16), idx)
            self.assertEqual(used, [sf.ASPHALT, sf.GRASS, sf.LAWN, sf.DIRT])      # (a lawn may turn dirt)
            with open(os.path.join(d, "b.ter"), "rb") as f:
                raw = f.read()
            off = 5 + 3 * n * n
            self.assertEqual(struct.unpack_from("<I", raw, off)[0], 4)
            lay = np.frombuffer(raw[5 + 2 * n * n:off], np.uint8).reshape(n, n)
            self.assertEqual(lay[8, 8], 1)
            self.assertTrue((_glob(lay, used)[1:-1, 1:-1] == idx[1:-1, 1:-1]).all())

    def test_no_layers_is_the_single_dirt_layer(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(sf.write_ter(d, "b.ter", np.zeros((8, 8), np.uint16), None), ("b.ter", None))


class LayerFoldTest(unittest.TestCase):
    """Rarely used land-cover layers folded into the ones around them (surface.fold_layers: fewer materials per .ter,
    a cheaper swap; the user, 2026-11-11: "combine the ground layers and reduce them without reducing quality")."""

    def block(self, n=200):
        idx = np.full((n, n), sf.GRASS, np.uint8)
        idx[:, :40] = sf.DIRT
        idx[:, 90:96] = sf.ASPHALT                      # a road (painted)
        return idx

    def land_of(self, idx):
        land = idx.copy()
        land[idx == sf.ASPHALT] = sf.GRASS
        return land

    def test_specks_fold_into_their_neighbours(self):
        idx = self.block()
        idx[10:13, 10:13] = sf.ROCK                     # in the dirt
        idx[50:52, 150:152] = sf.ROCK                   # in the grass
        idx[100:102, 96] = sf.ROCK                      # by the road
        idx[150:152, 100:190] = sf.ROCK                 # a line along a bank (no core)
        st = {}
        out = sf.fold_layers(idx, self.land_of(idx), 1.0, st)
        self.assertFalse((out == sf.ROCK).any())
        self.assertTrue((out[10:13, 10:13] == sf.DIRT).all() and (out[50:52, 150:152] == sf.GRASS).all())
        self.assertTrue((out[100:102, 96] == sf.GRASS).all(), "the land cover beside it, not the road")
        self.assertTrue(((out == idx) | (idx == sf.ROCK)).all(), "nothing else changes")
        self.assertEqual(st["layersFolded"], 1)
        self.assertEqual(sf.used_materials(out), [sf.ASPHALT, sf.GRASS, sf.DIRT])

    def test_kept(self):
        n = 200

        def rock_rows(i):
            for r in range(0, 200, 4):
                i[r:r + 3, 100:103] = sf.ROCK           # 450 thin samples > 1 % of 200²
        cases = {
            "a big patch": lambda i: i.__setitem__((slice(10, 40), slice(100, 130)), sf.ROCK),     # its core 26² m² > 256
            "a road layer": lambda i: i.__setitem__((slice(10, 12), slice(100, 102)), sf.LOOSE),
            "the water bed": lambda i: i.__setitem__((slice(10, 12), slice(100, 102)), sf.MUD),
            "too many samples": rock_rows,
        }
        for what, put in cases.items():
            with self.subTest(what):
                idx = self.block(n)
                put(idx)
                out = sf.fold_layers(idx, self.land_of(idx), 1.0)
                self.assertTrue((out == idx).all())
        idx = self.block(n)
        idx[10:12, 100:102] = sf.LAWN
        land = self.land_of(idx)
        land[10:12, 100:102] = sf.GRASS                 # a mapped lawn painted over the land cover
        self.assertTrue((sf.fold_layers(idx, land, 1.0) == idx).all(), "a painted layer is kept")

    def test_patch_limit_in_square_metres(self):
        idx = self.block()
        idx[10:22, 100:112] = sf.ROCK                   # 12 x 12 samples: a core of 8² at 1 m (r 2), 10² x 4 m² at 2 m (r 1)
        self.assertFalse((sf.fold_layers(idx, self.land_of(idx), 1.0) == sf.ROCK).any())
        self.assertTrue((sf.fold_layers(idx, self.land_of(idx), 2.0) == sf.ROCK).any())

    def test_switch_off(self):
        idx = self.block()
        idx[10:13, 10:13] = sf.ROCK
        old = sf.FOLD_ON
        sf.FOLD_ON = False
        try:
            self.assertIs(sf.fold_layers(idx, self.land_of(idx), 1.0), idx)
        finally:
            sf.FOLD_ON = old

    def test_cap_merges_look_alikes_then_folds_the_least_used(self):
        n = 400
        idx = np.full((n, n), sf.GRASS, np.uint8)
        stripes = [sf.DIRT, sf.ASPHALT, sf.LAWN, sf.MUD, sf.COBBLE, sf.BRICK, sf.PAVERS, sf.GOLF_GREEN,
                   sf.GOLF_FAIRWAY, sf.LOOSE, sf.DUSTY]
        for k, m in enumerate(stripes):
            idx[:, 20 + 30 * k:40 + 30 * k] = m
        land = idx.copy()
        for m in (sf.ASPHALT, sf.COBBLE, sf.BRICK, sf.PAVERS, sf.GOLF_GREEN, sf.GOLF_FAIRWAY):
            land[idx == m] = sf.GRASS
        self.assertEqual(len(sf.used_materials(idx)), 12)
        counts = np.bincount(idx.ravel(), minlength=256)
        painted = np.bincount(idx[idx != land], minlength=256)
        folded, merged = sf.fold_policy(counts, painted, np.zeros(256), n, 1.0)
        self.assertEqual(merged, [(sf.GOLF_GREEN, sf.GOLF_FAIRWAY), (sf.BRICK, sf.COBBLE), (sf.GOLF_FAIRWAY, sf.LAWN)])
        self.assertEqual(folded, [])
        out = sf.fold_layers(idx, land, 1.0)
        self.assertEqual(len(sf.used_materials(out)), sf.LAYER_CAP)
        self.assertTrue((out[idx == sf.GOLF_GREEN] == sf.LAWN).all() and (out[idx == sf.BRICK] == sf.COBBLE).all())
        # no look-alike pairs left: the least used land-cover layer goes, whatever its size
        idx2 = idx.copy()
        idx2[idx2 == sf.BRICK] = sf.ROCK
        idx2[idx2 == sf.GOLF_GREEN] = sf.SNOW
        idx2[idx2 == sf.GOLF_FAIRWAY] = sf.GRASS
        half = idx2[200:]
        half[half == sf.SNOW] = sf.GRASS                # snow the least used land-cover layer
        idx2[:, 380:] = sf.ROCK
        land2 = np.where(np.isin(idx2, [sf.ASPHALT, sf.COBBLE, sf.PAVERS]), sf.GRASS, idx2).astype(np.uint8)
        out2 = sf.fold_layers(idx2, land2, 1.0)
        self.assertLessEqual(len(sf.used_materials(out2)), sf.LAYER_CAP)
        self.assertFalse((out2 == sf.SNOW).any())
        self.assertTrue((out2 == sf.ROCK).any())


class PhotoSnowTest(unittest.TestCase):
    def test_snow_only_where_the_photo_is_white(self):
        # WorldCover "snow and ice" on the Stelvio Pass's summit where the orthophoto has grey-brown scree (#40/#44)
        import tempfile
        n = 16
        idx = np.full((n, n), sf.SNOW, np.uint8)
        rgb = np.zeros((64, 64, 3), np.uint8)
        rgb[:] = (128, 118, 100)                    # scree ...
        rgb[:32] = (235, 238, 242)                  # ... the north half snow
        with tempfile.TemporaryDirectory() as d:
            _, used = sf.write_ter(d, "b.ter", np.zeros((n, n), np.uint16), idx)
            names = sf.write_masks(idx[::-1], d, "b")
            sf.photo_lawns(d, "b.ter", names, rgb)
            with open(os.path.join(d, "b.ter"), "rb") as f:
                lay = _glob(np.frombuffer(f.read()[5 + 2 * n * n:5 + 3 * n * n], np.uint8).reshape(n, n), used)
            inner = lay[1:-1, 1:-1]
            self.assertTrue((inner[: n // 2 - 1] == sf.LOOSE).all(), "south half: scree")
            self.assertTrue((inner[n // 2:] == sf.SNOW).all(), "north half: snow")


class WarpTest(unittest.TestCase):
    """Organic class borders: the land cover is read a few metres off, by smooth world-fixed noise."""

    def grid(self, lat0=LAT, lon0=LON, n=64):
        lat = lat0 + np.arange(n)[:, None] * 2.0 / 111320.0 + np.zeros((1, n))
        lon = lon0 + np.arange(n)[None, :] * 2.0 / (111320.0 * np.cos(np.radians(lat0))) + np.zeros((n, 1))
        return lat, lon

    def offsets(self, lat, lon):
        wl, wo = sf.warp(lat, lon)
        return (wo - lon) * 111320.0 * np.cos(np.radians(lat)), (wl - lat) * 111320.0

    def test_bounded_smooth_and_not_constant(self):
        dx, dy = self.offsets(*self.grid())
        bound = sum(a for _, a in sf.WARP_OCTAVES) + 1e-6
        self.assertTrue((np.abs(dx) <= bound).all() and (np.abs(dy) <= bound).all())
        self.assertLess(np.abs(np.diff(dx, axis=1)).max(), 3.0, "smooth between 2 m samples")
        self.assertGreater(dx.std(), 1.0, "it does move the samples")

    def test_world_fixed_and_deterministic(self):
        lat, lon = self.grid()
        a = sf.warp(lat, lon)
        b = sf.warp(lat[10:20, 10:20], lon[10:20, 10:20])      # another block sharing these points
        self.assertTrue(np.array_equal(a[0][10:20, 10:20], b[0]) and np.array_equal(a[1][10:20, 10:20], b[1]))
        c = sf.warp(lat, lon)
        self.assertTrue(np.array_equal(a[0], c[0]) and np.array_equal(a[1], c[1]))

    def test_straight_border_becomes_irregular(self):
        lat, lon = self.grid(n=128)
        wl, _ = sf.warp(lat, lon)
        north = wl > lat[64, 0]                                 # a straight east-west class border
        rows = [int(np.argmax(north[:, j])) for j in range(128)]
        self.assertGreater(len(set(rows)), 4, "the border wanders instead of staying on one row")


class MaskTest(unittest.TestCase):
    def test_one_mask_per_material_every_sample_in_one(self):
        rng = np.random.default_rng(1)
        idx = rng.integers(0, len(sf.MATERIALS), (16, 16)).astype(np.uint8)
        with tempfile.TemporaryDirectory() as tmp:
            names = sf.write_masks(idx, tmp, "hm_1_0_0")
            self.assertEqual(names, sf.mask_names("hm_1_0_0"))
            masks = [np.array(Image.open(os.path.join(tmp, n))) for n in names]
            self.assertTrue(all(m.dtype == np.uint8 and set(np.unique(m)) <= {0, 255} for m in masks))
            self.assertTrue((sum((m == 255).astype(int) for m in masks) == 1).all())
            for i, m in enumerate(masks):
                self.assertTrue(((m == 255) == (idx == i)).all())
            self.assertFalse([f for f in os.listdir(tmp) if f.endswith(".tmp")])


    def test_a_mask_with_nothing_in_it_is_the_same_file_as_encoded_alone(self):
        """write_masks encodes the empty mask once: every file is still the bytes its own mask encodes to."""
        idx = np.full((64, 64), 3, np.uint8)
        idx[5:9, 7:30] = 6
        with tempfile.TemporaryDirectory() as tmp:
            for i, name in enumerate(sf.write_masks(idx, tmp, "hm_1_0_0")):
                own = os.path.join(tmp, "own.png")
                Image.fromarray(((idx == i) * 255).astype(np.uint8), "L").save(own, format="PNG", compress_level=1)
                with open(own, "rb") as a, open(os.path.join(tmp, name), "rb") as b:
                    self.assertEqual(a.read(), b.read(), name)


class FakeMapData:
    """The parts of mapdata.MapData the Surface uses: path / _load / has / prefetch, in memory."""

    def __init__(self, fill):
        self.fill = fill            # key -> class value (or None: no coverage)
        self.cached = {}
        self.prefetched = []

    def path(self, key, layer):
        return (str(key), layer)

    def _load(self, path):
        return self.cached.get(path)

    def has(self, key, layer):
        return self.path(key, layer) in self.cached

    def cell(self, key, layers, kind="demand"):
        """As MapData.cell for one raster layer: its Raster, None when stored as missing."""
        import types
        import mapdata as mapdatamod
        arrays = dict(self.cached[self.path(key, layers[0])])
        arrays.pop("provenance", None)
        r = None if "missing" in arrays else mapdatamod._raster_from(arrays)
        return types.SimpleNamespace(layers={layers[0]: r})

    def prefetch(self, key, layers):
        self.prefetched.append((key, layers))
        self.store(key)
        return True

    def store(self, key):
        v = self.fill(key)
        path = self.path(key, "landcover")
        if v is None:
            self.cached[path] = {"missing": np.array(1), "provenance": np.array("null")}
            return
        lon0, lat0, lon1, lat1 = key.bounds()
        data = np.full((4, 4), v, np.uint8)
        meta = {"crs": "EPSG:4326", "x0": lon0, "y0": lat1, "dx": (lon1 - lon0) / 4, "dy": (lat1 - lat0) / 4,
                "nodata": 0, "files": ["fake"]}
        import json
        self.cached[path] = {"data": data, "meta": np.array(json.dumps(meta)), "provenance": np.array("null")}


class SurfaceTest(unittest.TestCase):
    def test_not_cached_is_dirt_and_queued_then_cached(self):
        md = FakeMapData(lambda key: 30)
        s = sf.Surface(md)
        self.addCleanup(s.close)
        lat = np.full((3, 3), LAT)
        lon = np.full((3, 3), LON)
        key = mapcells.cell_of(LAT, LON)
        # the first block: nothing cached yet - no data (dirt), never waiting; a fetch is queued
        md._load = lambda path, real=md._load: None if not md.prefetched else real(path)
        classes, complete = s.classes(lat, lon)
        self.assertTrue((classes == 0).all())
        s.pool.shutdown(wait=True)                      # the queued fetch ran
        self.assertIn((key, ("landcover",)), md.prefetched)
        s.pool = sf.ThreadPoolExecutor(1)
        classes, complete = s.classes(lat, lon)
        self.assertTrue((classes == 30).all() and complete)

    def test_no_coverage_is_complete_dirt(self):
        md = FakeMapData(lambda key: None)
        s = sf.Surface(md)
        self.addCleanup(s.close)
        md.store(mapcells.cell_of(LAT, LON))
        classes, complete = s.classes(np.array([LAT]), np.array([LON]))
        self.assertEqual(classes.tolist(), [0])
        self.assertTrue(complete)

    def test_ready_waits_for_the_cells_around(self):
        md = FakeMapData(lambda key: 30)
        s = sf.Surface(md)
        self.addCleanup(s.close)
        self.assertTrue(s.ready(LAT, LON, radius_m=500, timeout_s=10))
        classes, complete = s.classes(np.array([LAT]), np.array([LON]))
        self.assertEqual(classes.tolist(), [30])
        self.assertTrue(complete)

    def test_ready_gives_up_after_the_timeout(self):
        md = FakeMapData(lambda key: 30)
        import threading
        gate = threading.Event()
        real = md.prefetch
        md.prefetch = lambda key, layers: (gate.wait(5), real(key, layers))[1]
        s = sf.Surface(md)
        self.addCleanup(s.close)
        import time
        t0 = time.monotonic()
        self.assertFalse(s.ready(LAT, LON, radius_m=500, timeout_s=0.3))
        self.assertLess(time.monotonic() - t0, 2.0)
        gate.set()

    def test_a_road_tile_waits_for_the_land_cover_under_its_roads(self):
        """Surface.covered: the first read has the town, where it had bare country (Chestnut Street, New Britain)."""
        md = FakeMapData(lambda key: roads.URBAN_CLASS)
        md.has = lambda key, layer: (key, (layer,)) in md.prefetched
        md.layer_arrays = lambda key, layer, kind: md.prefetch(key, (layer,))
        s = sf.Surface(md)
        self.addCleanup(s.close)
        at = np.array([LAT]), np.array([LON])
        with revisit.scope() as f0, s.covered():
            self.assertTrue(s.urban(*at).all())
        self.assertTrue(f0.complete)
        self.assertIsNone(s._wait.left)

    def test_only_the_waiting_counts_against_its_limit(self):
        """A first visit's tile downloads its other map data for seconds before its first land-cover read."""
        import time
        md = FakeMapData(lambda key: roads.URBAN_CLASS)
        md.has = lambda key, layer: (key, (layer,)) in md.prefetched
        md.layer_arrays = lambda key, layer, kind: (time.sleep(0.1), md.prefetch(key, (layer,)))
        s = sf.Surface(md)
        self.addCleanup(s.close)
        with s.covered(2.0):
            clock = time.monotonic
            with unittest.mock.patch.object(sf.time, "monotonic", lambda: clock() + 60.0):
                self.assertTrue(s.urban(np.array([LAT]), np.array([LON])).all())

    def test_the_short_rest_of_a_wait_stops_no_other_tile(self):
        """A tile whose time went to other cells ends its last wait early: the next tile still waits; after a fetch that
        failed none does (COVER_REST_S)."""
        import threading
        md = FakeMapData(lambda key: roads.URBAN_CLASS)
        md.has = lambda key, layer: (key, (layer,)) in md.prefetched
        gate = threading.Event()
        md.layer_arrays = lambda key, layer, kind: gate.wait(5) and md.prefetch(key, (layer,))
        s = sf.Surface(md)
        self.addCleanup(s.close)
        self.addCleanup(gate.set)
        at = np.array([LAT]), np.array([LON])
        with s.covered(2.0):
            s._wait.left = 0.05
            self.assertFalse(s.urban(*at).any())
        self.assertEqual(s._cover_rest, 0.0)
        gate.set()
        s._cover_pool.shutdown()                        # (its fetch ended)
        s._cover_pool = None
        md.prefetched.clear()
        with s.covered(5.0):
            self.assertTrue(s.urban(*at).all())
        self.assertEqual(s._cover_rest, 0.0)
        md.prefetched.clear()
        md.layer_arrays = unittest.mock.Mock(side_effect=OSError("no network"))
        with s.covered(5.0):
            s.urban(*at)
        with s.covered(5.0):
            s.urban(*at)
        self.assertEqual(md.layer_arrays.call_count, 1)

    def test_a_wait_in_vain_ends_and_is_not_repeated(self):
        import threading
        import time
        md = FakeMapData(lambda key: roads.URBAN_CLASS)
        md.has = lambda key, layer: False
        gate, asked = threading.Event(), []
        self.addCleanup(gate.set)
        md.layer_arrays = lambda key, layer, kind: (asked.append(key), gate.wait(5))
        s = sf.Surface(md)
        self.addCleanup(s.close)
        at = np.array([LAT]), np.array([LON])
        t0 = time.monotonic()
        with revisit.scope() as f0, s.covered(0.2):
            self.assertFalse(s.urban(*at).any())
        self.assertFalse(f0.complete)                   # (nothing built from it is kept)
        with s.covered(30.0):                           # (the next tile: COVER_REST_S)
            s.urban(*at)
        self.assertLess(time.monotonic() - t0, 3.0)
        self.assertEqual(len(asked), 1)
        s.urban(*at)                                    # (outside: never)
        self.assertEqual(len(asked), 1)

    def test_a_wait_in_vain_that_ends_a_little_early_is_one(self):
        """Windows ends a wait up to a clock tick early: a few ms seemed left, and every next tile waited in vain again."""
        import concurrent.futures as cf
        import threading
        md = FakeMapData(lambda key: roads.URBAN_CLASS)
        md.has = lambda key, layer: False
        gate, waits, wait = threading.Event(), [], cf.wait
        self.addCleanup(gate.set)
        md.layer_arrays = lambda key, layer, kind: gate.wait(5)
        s = sf.Surface(md)
        self.addCleanup(s.close)
        at = np.array([LAT]), np.array([LON])

        def early(fs, timeout):
            waits.append(timeout)
            return wait(fs, timeout=timeout * 0.5)
        with unittest.mock.patch.object(cf, "wait", early):
            for _tile in range(2):
                with s.covered(0.2):
                    s.urban(*at)
                    s.urban(*at)
        self.assertEqual(waits, [0.2])

    def test_prefetch_queues_the_cells_around_once_per_move(self):
        md = FakeMapData(lambda key: 30)
        s = sf.Surface(md)
        s.prefetch(LAT, LON, radius_m=2000)
        s.pool.shutdown(wait=True)
        n = len(md.prefetched)
        self.assertGreaterEqual(n, 4)
        s.pool = sf.ThreadPoolExecutor(1)
        s.prefetch(LAT + 0.001, LON, radius_m=2000)    # ~110 m: not again
        s.pool.shutdown(wait=True)
        self.assertEqual(len(md.prefetched), n)


class ServerSurfaceTest(unittest.TestCase):
    """earthd with a Surface: the masks are written next to the heightmap (rows as the heightmap's,
    row 0 = north) and the terrain message names them; Server() without one sends no layers."""

    class NorthGrass:
        def classes(self, lat, lon):
            lat = np.asarray(lat)
            return np.where(lat > LAT, 30, 0).astype(np.uint8), True     # (0: no data, the dirt)

        def block_classes(self, frame, cx, cy, lat, lon):
            return self.classes(lat, lon)

        def roads(self, lat, lon):
            return [], True

    class Dem:
        def sample(self, lat, lon, zoom, progress=None):
            return np.full(np.shape(lat), 1500.0)

        def stats_snapshot(self):
            return {}

    def make(self, **kw):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        s = earthd.Server(tmp.name, os.path.join(tmp.name, "cache"), imagery=None, cells=64, block=1024, **kw)
        self.addCleanup(s.hm_pool.shutdown)
        self.addCleanup(s.tile_pool.shutdown)
        s.dem = self.Dem()
        return s

    def test_gas_stations_paint_pads(self):
        # --gas-stations on: the ground's painters get the forecourts (Surface.gas_pads); off: they do not
        import types
        sur = sf.Surface(None)
        self.addCleanup(sur.close)
        s = self.make(surface=sur, mapdata=types.SimpleNamespace(), gas_stations=True)
        self.assertTrue(sur.gas_pads)
        s.keep_fuel_pads([("a", [FuelPadTest.ring(None, LAT, LON)])])      # (a road tile's, earthd.build_roads_tile)
        self.assertEqual(len(s.block_fuel_pads(s.new_anchor(LAT, LON), 0.0, 0.0, 512.0)), 1, "handed to a block")
        off = sf.Surface(None)
        self.addCleanup(off.close)
        self.make(surface=off, mapdata=types.SimpleNamespace())
        self.assertFalse(off.gas_pads)

    def test_block_worker_paints_pads(self):
        import blockworker
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        st = blockworker._State(tmp.name, True, False, False, False, True, airports=False, gas_stations=True)
        self.assertTrue(st.surface.gas_pads)
        old, blockworker._s = getattr(blockworker, "_s", None), st
        try:                            # (the server's pads for the block, taken in: build / base_photo fuel_pads)
            blockworker._take_pads([("a", [FuelPadTest.ring(None, LAT, LON)])])
            self.assertEqual(len(st.surface.fuel_pads(np.array([LAT]), np.array([LON]))), 1)
            blockworker._take_pads([])          # (the server's switch off: nothing handed over, nothing painted)
            self.assertEqual(st.surface.fuel_pads(np.array([LAT]), np.array([LON])), [])
        finally:
            blockworker._s = old
        st.surface.close()
        st = blockworker._State(tmp.name, True, False, False, False, True, airports=False)
        self.assertFalse(st.surface.gas_pads)
        st.surface.close()

    def test_masks_and_message(self):
        s = self.make(surface=self.NorthGrass())
        a = s.new_anchor(LAT, LON)
        info = s.make_heightmap(a, 0.0, 0.0, None)
        self.assertEqual(info["layers"], sf.mask_names(info["heightmap"][:-4])[:sf.BUSH], "no bush: no bush mask")
        self.assertTrue(info["surfaceComplete"])
        grass = np.array(Image.open(os.path.join(s.out_dir, info["layers"][sf.GRASS])))
        dirt = np.array(Image.open(os.path.join(s.out_dir, info["layers"][sf.DIRT])))
        self.assertEqual(grass.shape, (1024, 1024))         # one mask pixel per block sample
        self.assertTrue((grass[:200] == 255).all() and (grass[-200:] == 0).all(), "row 0 is north (grass)")
        self.assertTrue((dirt[-200:] == 255).all())
        conn = earthd.Connection.__new__(earthd.Connection)
        conn.s = s
        msg = conn.terrain_msg((a.id, 0.0, 0.0), info)
        # only the .ter's own materials (grass and dirt), in its order
        self.assertEqual(info["mats"], [sf.GRASS, sf.DIRT])
        self.assertEqual(msg["layers"], [f"{s.vfs_dir}/{info['layers'][i]}" for i in (sf.GRASS, sf.DIRT)])
        # temporary ground says so (the mod keeps a finished block until the edge is near), a finished block does not
        self.assertNotIn("provisional", msg)
        self.assertNotIn("provisional", _message(dict(info, provisional=False)))
        self.assertIs(_message(dict(info, provisional=True))["provisional"], True)
        self.assertEqual(msg["materials"], [list(sf.MATERIALS[i]) for i in (sf.GRASS, sf.DIRT)])

    def test_late_provisional_cannot_replace_graded_files(self):
        import asyncio
        import threading
        from concurrent.futures import ThreadPoolExecutor
        from pathlib import Path

        started, release = threading.Event(), threading.Event()
        provisional = threading.local()

        class Surface(self.NorthGrass):
            def classes(self, lat, lon):
                classes, ready = super().classes(lat, lon)
                return (classes[::-1] if getattr(provisional, "active", False) else classes), ready

        s = self.make(surface=Surface())
        a = s.new_anchor(LAT, LON)
        key = (a.id, 128., 0.)
        s.anchor_q(a)
        sample = s.dem.sample

        def heights(*args):
            z = sample(*args)
            if getattr(provisional, "active", False):
                started.set()
                if not release.wait(30):
                    raise TimeoutError("graded worker never released provisional")
                return z + 1
            return z
        s.dem.sample = heights

        def stand_in():
            provisional.active = True
            return s.make_provisional_follow(a, *key[1:])

        c = earthd.Connection.__new__(earthd.Connection)
        c.s = s

        def files(msg):
            names = [msg["heightmap"], msg["ter"], *msg["layers"]]
            return {n: Path(s.out_dir, os.path.basename(n)).read_bytes() for n in names}

        with ThreadPoolExecutor(1) as pool:
            late = pool.submit(stand_in)
            try:
                self.assertTrue(started.wait(30))
                graded = asyncio.run(s.terrain(a, *key[1:]))
                first = files(c.terrain_msg(key, graded))
            finally:
                release.set()
            stand = files(c.terrain_msg(key, late.result()))
        asyncio.run(s.terrain(a, 256., 0.))
        returned = asyncio.run(s.terrain(a, *key[1:]))
        again = files(c.terrain_msg(key, returned))
        self.assertEqual([n for n in first if first[n] != again[n]], [], "graded files changed on return")
        with Image.open(os.path.join(s.out_dir, returned["heightmap"])) as im:
            png = np.asarray(im)[::-1]
        with open(os.path.join(s.out_dir, returned["ter"]), "rb") as terrain:
            version, size = struct.unpack("<BI", terrain.read(5))
            self.assertEqual((version, size), (heightmap.TER_VERSION, png.shape[0]))
            native = np.frombuffer(terrain.read(size * size * 2), "<u2").reshape(size, size)
            materials = np.frombuffer(terrain.read(size * size), np.uint8).reshape(size, size)
        np.testing.assert_array_equal(native, png)
        solid = materials != heightmap.TER_HOLE  # the terrain cuts holes after the import masks are painted
        for slot, material in enumerate(returned["mats"]):
            with Image.open(os.path.join(s.out_dir, returned["layers"][material])) as mask:
                np.testing.assert_array_equal(np.asarray(mask)[::-1][solid], (materials[solid] == slot) * 255)
        self.assertTrue(first.keys().isdisjoint(stand), "each build owns all its files")

    def test_default_server_sends_no_layers(self):
        s = self.make()
        a = s.new_anchor(LAT, LON)
        info = s.make_heightmap(a, 0.0, 0.0, None)
        self.assertNotIn("layers", info)
        conn = earthd.Connection.__new__(earthd.Connection)
        conn.s = s
        self.assertNotIn("layers", conn.terrain_msg((a.id, 0.0, 0.0), info))

    def test_cli_flag(self):
        # (earthd.main parses with earthargs.build_parser(parser_spec(), home): test_earthargs checks that)
        import earthargs
        ap = earthargs.build_parser(earthd.parser_spec(), "/home/x")
        act = next(a for a in ap._actions if "--surface" in a.option_strings)
        self.assertEqual((act.default, tuple(act.choices)), ("on", ("on", "off")))


class LotTest(unittest.TestCase):
    def test_parking_lot_painted_asphalt(self):
        lat0, lon0 = 40.0, -76.0
        lat = lat0 + np.arange(50)[:, None] * 2e-5 + np.zeros((1, 50))
        lon = lon0 + np.arange(50)[None, :] * 2.6e-5 + np.zeros((50, 1))

        class Lots:
            kind = np.array([3, 3], np.uint8)
            attrs = {"class": np.array(["parking", "fuel"], object)}

            def __len__(self):
                return 2

            def parts(self, i):
                a, b = lon0 + 10 * 2.6e-5, lon0 + 20 * 2.6e-5
                c, d = lat0 + 10 * 2e-5, lat0 + 20 * 2e-5
                return [[np.array([(a, c), (b, c), (b, d), (a, d), (a, c)])]]
        idx = np.full((50, 50), sf.GRASS, np.uint8)
        out = sf.paint_lots(idx, lat, lon, [Lots()])
        self.assertEqual(out[15, 15], sf.ASPHALT)
        self.assertEqual(out[40, 40], sf.GRASS)
        self.assertEqual(int((out == sf.ASPHALT).sum()), int((sf.paint_lots(idx, lat, lon, [Lots()]) == sf.ASPHALT).sum()))

    def test_grass_lot_stays_grass(self):
        lat0, lon0 = 40.0, -76.0
        lat = lat0 + np.arange(50)[:, None] * 2e-5 + np.zeros((1, 50))
        lon = lon0 + np.arange(50)[None, :] * 2.6e-5 + np.zeros((50, 1))

        class Lots:
            kind = np.array([3], np.uint8)
            attrs = {"class": np.array(["parking"], object), "surface": np.array(["grass"], object)}

            def __len__(self):
                return 1

            def parts(self, i):
                a, b = lon0 + 10 * 2.6e-5, lon0 + 20 * 2.6e-5
                c, d = lat0 + 10 * 2e-5, lat0 + 20 * 2e-5
                return [[np.array([(a, c), (b, c), (b, d), (a, d), (a, c)])]]
        idx = np.full((50, 50), sf.GRASS, np.uint8)
        self.assertTrue(np.array_equal(sf.paint_lots(idx, lat, lon, [Lots()]), idx))

    def test_photo_lots_asphalt(self):
        import geodesy
        frame = geodesy.EnuFrame(40.0, -76.0)
        e = np.array([-20.0, 20.0, 20.0, -20.0, -20.0])
        n = np.array([-15.0, -15.0, 15.0, 15.0, -15.0])
        la, lo, _ = frame.enu_to_geodetic(e, n, np.zeros(5))

        class Lots:
            kind = np.array([3], np.uint8)
            attrs = {"class": np.array(["parking"], object)}

            def __len__(self):
                return 1

            def parts(self, i):
                return [[np.stack([lo, la], 1)]]
        rgb = np.full((64, 64, 3), 30, np.uint8)
        out = sf.photo_lots(rgb, frame, -32.0, -32.0, 64.0, [Lots()])
        self.assertGreater(int(out[32, 32, 0]), 60, "the lot painted")
        self.assertEqual(int(out[2, 2, 0]), 30, "the photo kept off it")
        self.assertTrue(np.array_equal(rgb[32, 32], [30, 30, 30]), "the input untouched")
        m = sf.lots_mask(frame, -32.0, -32.0, 64.0, 64, [Lots()])
        self.assertEqual(int(m[32, 32]), 255)
        self.assertEqual(int(m[2, 2]), 0)

    def test_pad_coverage(self):
        """A pad's coverage is the share of each pixel's 2 x 2 sub-pixel centres inside it (earthfast.pad_cover):
        whole pixels 1, a pixel the edge halves 0.5, overlapping pads counted once; photo_pads blends by it."""
        import geodesy
        frame = geodesy.EnuFrame(40.0, -76.0)

        def pad(e0, e1, n0, n1):
            la, lo, _ = frame.enu_to_geodetic(np.array([e0, e1, e1, e0]), np.array([n0, n0, n1, n1]), np.zeros(4))
            return np.asarray(la), np.asarray(lo)
        # a 64 m photo of 64 px over [-32, 32]²: column = e + 32, row = 32 - n
        a = sf._pads_px(frame, -32.0, -32.0, 64.0, 64, 64, [pad(-20.5, 20.0, -15.0, 15.0), pad(0.0, 20.0, -5.0, 5.0)])
        self.assertEqual(a.dtype, np.float32)
        self.assertAlmostEqual(float(a[30, 30]), 1.0, places=6)           # inside both: still 1
        self.assertAlmostEqual(float(a[30, 11]), 0.5, places=6)           # its west edge at column 11.5
        self.assertAlmostEqual(float(a[30, 12]), 1.0, places=6)
        self.assertEqual(float(a[30, 52]), 0.0)                           # east edge at column 52: outside
        self.assertEqual(float(a[2, 2]), 0.0)
        self.assertAlmostEqual(float(a.sum()), 40.5 * 30, places=3)       # the union's area in pixels
        self.assertIsNone(sf._pads_px(frame, -32.0, -32.0, 64.0, 64, 64, [pad(100.0, 120.0, 0.0, 10.0)]))
        # (a photo past the paved samples' luma cap: the flat colour; a pale grey one is a concrete lot's own tone now)
        rgb = np.full((64, 64, 3), 240, np.uint8)
        out = sf.photo_pads(rgb, frame, -32.0, -32.0, 64.0, [pad(-20.5, 20.0, -15.0, 15.0)])
        paved = np.array(sf.PHOTO_ROAD_RGBA["paved"][:3])
        self.assertTrue(np.array_equal(out[30, 30], paved))
        self.assertTrue(np.array_equal(out[30, 11], np.round((240 + paved) / 2)))   # half covered
        self.assertTrue(np.array_equal(out[2, 2], [240, 240, 240]) and np.array_equal(rgb[30, 30], [240, 240, 240]))


    def test_dirt_track_visible_on_pale_ground(self):
        """A dirt track painted into a pale field photo stays clearly darker than it (a farm track near Suchy Dul read
        as nothing at 0.45), yet keeps a trace of the photo: less opaque than gravel's and the asphalt's paint."""
        r, g, b, op = sf.PHOTO_ROAD_RGBA["dirt"]
        pale = 200.0
        blended = [pale * (1 - op) + c * op for c in (r, g, b)]
        self.assertTrue(all(pale - v >= 50.0 for v in blended), blended)
        self.assertLess(op, sf.PHOTO_ROAD_RGBA["paved"][3])
        self.assertTrue(r > b, "an earth brown, not grey")

    def test_square_painted_paving(self):
        """A land-use square (subtype pedestrian) is paving (the Zocalo read as dirt); a park is not."""
        lat0, lon0 = 19.43, -99.13
        lat = lat0 + np.arange(50)[:, None] * 2e-5 + np.zeros((1, 50))
        lon = lon0 + np.arange(50)[None, :] * 2.1e-5 + np.zeros((50, 1))

        class Land:
            kind = np.array([3, 3], np.uint8)
            attrs = {"class": np.array(["plaza", "park"], object), "subtype": np.array(["pedestrian", "park"], object)}

            def __len__(self):
                return 2

            def parts(self, i):
                k = 0 if i == 0 else 25
                a, b = lon0 + (5 + k) * 2.1e-5, lon0 + (20 + k) * 2.1e-5
                c, d = lat0 + 5 * 2e-5, lat0 + 20 * 2e-5
                return [[np.array([(a, c), (b, c), (b, d), (a, d), (a, c)])]]
        idx = np.full((50, 50), sf.DIRT, np.uint8)
        out = sf.paint_lots(idx, lat, lon, [Land()])
        self.assertEqual(out[12, 12], sf.PAVERS, "no surface mapped: flat stone pavers")
        self.assertEqual(out[12, 37], sf.DIRT)

    def _square(self, lat0, lon0, surface, holes=False):
        lat = lat0 + np.arange(50)[:, None] * 2e-5 + np.zeros((1, 50))
        lon = lon0 + np.arange(50)[None, :] * 2.6e-5 + np.zeros((50, 1))

        class Land:
            kind = np.array([3], np.uint8)
            attrs = {"class": np.array(["plaza"], object), "subtype": np.array(["pedestrian"], object),
                     "surface": np.array([surface], object)}

            def __len__(self):
                return 1

            def parts(self, i):
                a, b = lon0 + 5 * 2.6e-5, lon0 + 40 * 2.6e-5
                c, d = lat0 + 5 * 2e-5, lat0 + 40 * 2e-5
                outer = np.array([(a, c), (b, c), (b, d), (a, d), (a, c)])
                if not holes:
                    return [[outer]]
                e, f = lon0 + 18 * 2.6e-5, lon0 + 26 * 2.6e-5
                g, h = lat0 + 18 * 2e-5, lat0 + 26 * 2e-5
                return [[outer, np.array([(e, g), (f, g), (f, h), (e, h), (e, g)])]]
        return lat, lon, [Land()]

    def test_square_by_its_surface(self):
        """The user, 2026-11-11: "paint the plaza and apply a texture to it like the roads": each square's layer by its
        mapped surface, its holes (a fountain, a lawn) left as they were."""
        for lat0, lon0, surf, want in ((48.86, 2.32, "paving_stones", sf.PAVERS), (48.86, 2.32, "sett", sf.COBBLE),
                                       (48.86, 2.32, "asphalt", sf.ASPHALT), (40.71, -74.01, "bricks", sf.BRICK)):
            lat, lon, land = self._square(lat0, lon0, surf, holes=True)
            idx = np.full((50, 50), sf.GRASS, np.uint8)
            out = sf.paint_lots(idx, lat, lon, land)
            self.assertEqual(out[10, 10], want, surf)
            self.assertEqual(out[22, 22], sf.GRASS, "the hole")
            self.assertEqual(out[45, 45], sf.GRASS)
        lat, lon, land = self._square(48.86, 2.32, "sand")
        self.assertEqual(sf.paint_lots(np.full((50, 50), sf.GRASS, np.uint8), lat, lon, land)[10, 10], sf.GRASS,
                         "unpaved: the land cover")

    def test_square_by_its_own_tags(self):
        """surface:colour / paving_stones:material over the photo's vote and the surface rule (plazas.tag_look)."""
        import json
        for tags, want in (({"surface:colour": "red"}, sf.BRICK), ({"paving_stones:material": "concrete"}, sf.PAVERS),
                           ({"colour": "#b04a3a"}, sf.BRICK), ({"colour": "#9a9a9a"}, sf.PAVERS), ({}, sf.PAVERS)):
            lat, lon, land = self._square(48.86, 2.32, "paving_stones")
            land[0].attrs["tags"] = np.array([json.dumps(tags)], object)
            out = sf.paint_lots(np.full((50, 50), sf.DIRT, np.uint8), lat, lon, land,
                                lambda rings: [(plazas_mod().BRICK, 1.2)] * len(rings))
            self.assertEqual(out[10, 10], want, tags)

    def test_us_square_by_the_photo(self):
        """A US square mapped paving_stones: red brick where the photo shows red (us_looks), else grey pavers, also
        without a photo."""
        import plazas
        lat, lon, land = self._square(40.71, -74.01, "paving_stones")
        idx = np.full((50, 50), sf.DIRT, np.uint8)
        self.assertEqual(sf.paint_lots(idx, lat, lon, land)[10, 10], sf.PAVERS, "no photo read: grey")
        red = sf.paint_lots(idx, lat, lon, land, lambda rings: [(plazas.BRICK, plazas.BRICK_REPEAT_M)] * len(rings))
        self.assertEqual(red[10, 10], sf.BRICK)
        grey = sf.paint_lots(idx, lat, lon, land, lambda rings: [plazas.PAVERS] * len(rings))
        self.assertEqual(grey[10, 10], sf.PAVERS)


class IslandFillTest(unittest.TestCase):
    def test_paved_island_left_to_its_photo(self):
        """A roundabout footprint the photo shows paved (Baltimore's Washington Monument circle) is not grassed over;
        a green one is."""
        poly = [(20, 20), (80, 20), (80, 80), (20, 80)]
        paved = np.full((100, 100, 3), (170, 165, 155), np.uint8)
        self.assertTrue(np.array_equal(sf._fill_island_photos(paved, [poly]), paved))
        grass = paved.copy()
        grass[30:70, 30:70] = (70, 120, 50)
        out = sf._fill_island_photos(grass, [poly])
        self.assertGreater(int(out[25, 25, 1]) - int(out[25, 25, 0]), 20, "the island grassed over")


class RoadToneTest(unittest.TestCase):
    """The roads painted in the photo's own pavement tone (earthfast.paint_lines_toned; the user, 2026-11-11: "start
    with 1")."""

    def test_tone_from_the_photo_not_the_cars(self):
        import fast
        rgb = np.full((200, 200, 3), (60, 110, 50), np.uint8)              # grass
        rgb[80:120, :] = (150, 148, 140)                                    # a pale concrete road across
        rgb[95:105, 20:40] = (20, 20, 25)                                   # a black car on it
        rgb[95:105, 120:126] = (250, 250, 250)                              # a marking
        segs = np.array([[0.0, 100.0, 200.0, 100.0]])
        cols = np.array([sf.PHOTO_ROAD_RGBA[k] for k in sf.PHOTO_ROAD_RGBA], np.float32)
        tone = np.array([sf.PHOTO_ROAD_TONE[k] for k in sf.PHOTO_ROAD_RGBA], np.float32)
        paved = np.array([list(sf.PHOTO_ROAD_RGBA).index("paved")], np.uint8)
        out = fast._ef.paint_lines_toned(rgb, segs, np.array([18.0]), paved, cols, tone, 12,
                                         sf.PHOTO_TONE_SAMPLE_LUMA, sf.PHOTO_TONE_SAMPLE_SAT, sf.PHOTO_TONE_GREEN)
        road = out[85:115, 5:195].reshape(-1, 3).astype(float)
        flat = np.array(sf.PHOTO_ROAD_RGBA["paved"][:3])
        self.assertGreater(road.mean(0)[0], flat[0] + 15, "lighter than the flat grey: the photo's concrete")
        self.assertLess(road.std(0).max(), 6.0, "even: no car or marking left in it")
        self.assertTrue((out[20, 20] == rgb[20, 20]).all(), "off the road: the photo")
        lum = road @ [0.299, 0.587, 0.114]
        self.assertLessEqual(lum.max(), sf.PHOTO_ROAD_TONE["paved"][1] + 1.0, "within the kind's range")
        cover = np.zeros((200, 200), np.float32)                            # a lot: paint_cover_toned
        cover[60:140, 60:140] = 1.0
        lot = rgb.copy()
        lot[60:140, 60:140] = (140, 138, 132)
        lot[90:100, 70:80] = (15, 15, 20)                                   # a parked car
        painted = fast._ef.paint_cover_toned(lot, cover, np.array(sf.PHOTO_ROAD_RGBA["paved"], np.float32),
                                             np.array(sf.PHOTO_ROAD_TONE["paved"], np.float32), 12,
                                             sf.PHOTO_TONE_SAMPLE_LUMA, sf.PHOTO_TONE_SAMPLE_SAT, sf.PHOTO_TONE_GREEN)
        inside = painted[65:135, 65:135].reshape(-1, 3).astype(float)
        self.assertGreater(inside.mean(0)[0], flat[0] + 15, "the lot's own pale asphalt")
        self.assertLess(inside.std(0).max(), 6.0, "no car left in it")
        self.assertTrue((painted[20, 20] == lot[20, 20]).all())
        bare = np.full((200, 200, 3), (60, 110, 50), np.uint8)              # no pavement in the photo: the flat colour
        flat_out = fast._ef.paint_lines_toned(bare, segs, np.array([18.0]), paved, cols, tone, 12,
                                              sf.PHOTO_TONE_SAMPLE_LUMA, sf.PHOTO_TONE_SAMPLE_SAT, sf.PHOTO_TONE_GREEN)
        self.assertTrue(np.allclose(flat_out[100, 100], flat, atol=1))

    def test_concrete_keeps_its_light_tone(self):
        """The user, 2026-11-12: "Concrete highways look too dark". A pale neutral pavement (a concrete motorway in
        NAIP: luma 165-200) keeps its shade on a paved road (it was held at the paved cap, 135, or left out of the
        samples past 185: the flat dark grey); a beige one (dry ground under a road drawn off its line) is held at the
        cap as before; a road the map says is concrete takes the photo's tone, its light flat colour without one."""
        import fast
        cols = np.array([sf.PHOTO_ROAD_RGBA[k] for k in sf.PHOTO_ROAD_RGBA], np.float32)
        tone = np.array([sf.PHOTO_ROAD_TONE[k] for k in sf.PHOTO_ROAD_RGBA], np.float32)
        segs = np.array([[0.0, 100.0, 200.0, 100.0]])
        kinds = list(sf.PHOTO_ROAD_RGBA)

        def painted(road_rgb, kind):
            rgb = np.full((200, 200, 3), (60, 110, 50), np.uint8)
            if road_rgb is not None:
                rgb[80:120, :] = road_rgb
            out = fast._ef.paint_lines_toned(rgb, segs, np.array([18.0]), np.array([kinds.index(kind)], np.uint8),
                                             cols, tone, 12, sf.PHOTO_TONE_SAMPLE_LUMA, sf.PHOTO_TONE_SAMPLE_SAT,
                                             sf.PHOTO_TONE_GREEN)
            return float(np.median(out[90:110, 20:180].reshape(-1, 3).astype(float) @ [0.299, 0.587, 0.114]))
        self.assertGreater(painted((190, 188, 180), "paved"), 155.0, "pale concrete keeps its light grey")
        self.assertLess(painted((180, 165, 135), "paved"), 140.0, "a beige tone stays at the paved cap")
        self.assertLess(painted((100, 100, 104), "paved"), 105.0, "dark asphalt as before")
        conc = sf.PHOTO_ROAD_RGBA["concrete"]
        self.assertAlmostEqual(painted(None, "concrete"), 0.299 * conc[0] + 0.587 * conc[1] + 0.114 * conc[2],
                               delta=1.5)
        self.assertLess(painted((96, 96, 100), "concrete"), 125.0, "tagged concrete under a dark overlay: the photo's")

    def test_green_cast_held_to_the_margin(self):
        """tq340: a paved or concrete road in a green-cast aerial (an olive pavement such as (110, 112, 101), seen in
        green-cast aerial imagery) is painted near grey (G - min(R, B) at most the kind's
        margin, PHOTO_ROAD_TONE's tenth column); a neutral or warm asphalt keeps its tone; a dirt road its brown."""
        import fast
        cols = np.array([sf.PHOTO_ROAD_RGBA[k] for k in sf.PHOTO_ROAD_RGBA], np.float32)
        tone = np.array([sf.PHOTO_ROAD_TONE[k] for k in sf.PHOTO_ROAD_RGBA], np.float32)
        self.assertEqual(tone.shape[1], 10)
        segs = np.array([[0.0, 100.0, 200.0, 100.0]])
        kinds = list(sf.PHOTO_ROAD_RGBA)

        def painted(road_rgb, kind):
            rgb = np.full((200, 200, 3), (60, 110, 50), np.uint8)
            rgb[80:120, :] = road_rgb
            out = fast._ef.paint_lines_toned(rgb, segs, np.array([18.0]), np.array([kinds.index(kind)], np.uint8),
                                             cols, tone, 12, sf.PHOTO_TONE_SAMPLE_LUMA, sf.PHOTO_TONE_SAMPLE_SAT,
                                             sf.PHOTO_TONE_GREEN)
            return np.median(out[90:110, 20:180].reshape(-1, 3).astype(float), axis=0)
        for kind in ("paved", "concrete"):
            for road in ((110, 112, 101), (142, 143, 129), (190, 189, 173)):
                r, g, b = painted(road, kind)
                self.assertLessEqual(g - min(r, b), sf.PHOTO_ROAD_TONE[kind][9] + 2.0, f"{kind} {road}: {r, g, b}")
        r, g, b = painted((120, 116, 108), "paved")
        self.assertGreater(r, g, "warm asphalt keeps its warmth")
        r, g, b = painted((112, 98, 76), "dirt")
        self.assertGreater(g - b, 12.0, "dirt keeps its brown")


def plazas_mod():
    import plazas
    return plazas


class PhotoRoadsTest(unittest.TestCase):
    """Roads in the ground (surface.photo_roads, earthfast.paint_lines)."""

    def test_line_width_and_edge(self):
        import fast
        rgb = np.full((40, 40, 3), 200, np.uint8)
        out = fast._ef.paint_lines(rgb, np.array([[5.0, 20.0, 35.0, 20.0]]), np.array([4.0]), np.array([0], np.uint8),
                                   np.array([[0.0, 0.0, 0.0, 1.0]], np.float32))
        col = out[:, 20, 0]
        self.assertEqual(int(np.sum(col < 100)), 8, "eight pixels across a half width of 4")
        self.assertTrue(np.all(col[[10, 30]] == 200), "outside untouched")
        self.assertTrue(np.array_equal(rgb[20, 20], [200, 200, 200]), "the input untouched")

    def test_last_kind_wins(self):
        import fast
        rgb = np.zeros((20, 20, 3), np.uint8)
        segs = np.array([[0.0, 10.0, 20.0, 10.0], [10.0, 0.0, 10.0, 20.0]])
        out = fast._ef.paint_lines(rgb, segs, np.array([3.0, 3.0]), np.array([0, 1], np.uint8),
                                   np.array([[255, 0, 0, 1], [0, 0, 255, 1]], np.float32))
        self.assertEqual(list(out[10, 10]), [0, 0, 255])
        self.assertEqual(list(out[10, 2]), [255, 0, 0])

    def test_road_painted_at_its_width(self):
        import geodesy
        import roads
        import test_roads
        frame = geodesy.EnuFrame(test_roads.LAT, test_roads.LON)
        f = test_roads.features([[(-60, 0), (60, 0)]], ["residential"])
        rgb = np.full((128, 128, 3), 30, np.uint8)
        out = sf.photo_roads(rgb, frame, -64.0, -64.0, 128.0, [f])
        width = roads.road_specs(f)[0].width
        painted = int(np.sum(out[:, 64, 0] > 60))
        self.assertLessEqual(abs(painted - width), 2, f"{painted} px painted across a {width:.1f} m road")
        self.assertEqual(int(out[10, 64, 0]), 30, "the photo kept off the road")
        self.assertTrue(np.array_equal(sf.photo_roads(rgb, frame, -64.0, -64.0, 128.0, []), rgb))

    def test_tagged_concrete_painted_light(self):
        """A road the map says is concrete (concrete:plates too) is painted in concrete's light grey where the photo
        shows no pavement under it, not asphalt's."""
        import geodesy
        import test_roads
        frame = geodesy.EnuFrame(test_roads.LAT, test_roads.LON)
        rgb = np.full((128, 128, 3), (60, 110, 50), np.uint8)
        con = test_roads.features([[(-60, 0), (60, 0)]], ["residential"], surfaces=[(0, "concrete:plates")])
        asp = test_roads.features([[(-60, 0), (60, 0)]], ["residential"])
        lum = [float(sf.photo_roads(rgb, frame, -64.0, -64.0, 128.0, [f])[64, 64].astype(float)
                     @ [0.299, 0.587, 0.114]) for f in (con, asp)]
        self.assertGreater(lum[0], lum[1] + 50, f"concrete {lum[0]:.0f} vs asphalt {lum[1]:.0f}")


class FuelPadTest(unittest.TestCase):
    """Gas station forecourts painted asphalt (the user, 2026-10-23: "some stations spawn on dirt because we do not
    paint ashpat there"): Surface's store of the road tiles' pads (gasstations.tile_sites pads) and the three painters."""

    def ring(self, lat, lon, d=1e-4):
        return np.array([lat - d, lat - d, lat + d, lat + d]), np.array([lon - d, lon + d, lon + d, lon - d])

    def test_off_by_default(self):
        sur = sf.Surface(None)
        self.addCleanup(sur.close)
        sur.add_fuel_pads([("a", [self.ring(40.0, -80.0)])])
        self.assertEqual(sur.fuel_pads(np.array([40.0]), np.array([-80.0])), [])

    def test_store_by_area(self):
        # the road tiles hand their pads over (earthd); the painters ask for those around them, no map data read
        sur = sf.Surface(None)
        self.addCleanup(sur.close)
        sur.gas_pads = True
        sur.add_fuel_pads([("a", [self.ring(40.0, -80.0)]), ("b", [self.ring(41.0, -80.0)])])
        sur.add_fuel_pads([("a", [self.ring(40.0, -80.0)])])            # (again from a re-sent tile: once)
        near = sur.fuel_pads(np.array([39.999, 40.001]), np.array([-80.001, -79.999]))
        self.assertEqual(len(near), 1)
        self.assertEqual(len(sur.fuel_pad_items(np.array([39.0, 42.0]), np.array([-81.0, -79.0]))), 2)
        self.assertEqual(sur.fuel_pads(np.array([10.0]), np.array([10.0])), [])

    def test_store_bounded(self):
        sur = sf.Surface(None)
        self.addCleanup(sur.close)
        sur.gas_pads = True
        sur.add_fuel_pads([(str(k), [self.ring(40.0 + k * 1e-3, -80.0)]) for k in range(sf.FUEL_PAD_STATIONS + 10)])
        self.assertEqual(len(sur.fuel_pad_items(np.array([0.0, 90.0]), np.array([-180.0, 180.0]))),
                         sf.FUEL_PAD_STATIONS)

    def grid(self):
        lat0, lon0 = 40.0, -76.0
        lat = lat0 + np.arange(50)[:, None] * 2e-5 + np.zeros((1, 50))
        lon = lon0 + np.arange(50)[None, :] * 2.6e-5 + np.zeros((50, 1))
        a, b = lon0 + 10 * 2.6e-5, lon0 + 20 * 2.6e-5
        c, d = lat0 + 10 * 2e-5, lat0 + 20 * 2e-5
        return lat, lon, [(np.array([c, c, d, d]), np.array([a, b, b, a]))]

    def test_paint_pads_asphalt(self):
        lat, lon, pads = self.grid()
        idx = np.full((50, 50), sf.DIRT, np.uint8)
        out = sf.paint_pads(idx, lat, lon, pads)
        self.assertEqual(out[15, 15], sf.ASPHALT)
        self.assertEqual(out[40, 40], sf.DIRT)
        self.assertTrue(np.array_equal(sf.paint_pads(idx, lat, lon, []), idx))

    def test_photo_and_mask_pads(self):
        import geodesy
        frame = geodesy.EnuFrame(40.0, -76.0)
        la, lo, _ = frame.enu_to_geodetic(np.array([-20.0, 20.0, 20.0, -20.0]), np.array([-10.0, -10.0, 10.0, 10.0]),
                                          np.zeros(4))
        pads = [(np.asarray(la), np.asarray(lo))]
        rgb = np.full((128, 128, 3), 30, np.uint8)
        out = sf.photo_pads(rgb, frame, -64.0, -64.0, 128.0, pads)
        self.assertGreater(int(out[64, 64, 0]), 60, "the pad painted")
        self.assertEqual(int(out[10, 10, 0]), 30, "the photo kept off it")
        m = sf.pads_mask(frame, -64.0, -64.0, 128.0, 128, pads)
        self.assertEqual(int(m[64, 64]), 255)
        self.assertEqual(int(m[10, 10]), 0)


class FieldTest(unittest.TestCase):
    def test_farmland_is_crop_soil(self):
        lat0, lon0 = 40.0, -76.0
        lat = lat0 + np.arange(50)[:, None] * 2e-5 + np.zeros((1, 50))
        lon = lon0 + np.arange(50)[None, :] * 2.6e-5 + np.zeros((50, 1))
        a, b = lon0 + 10 * 2.6e-5, lon0 + 20 * 2.6e-5
        c, d = lat0 + 10 * 2e-5, lat0 + 20 * 2e-5
        ring = np.array([(a, c), (b, c), (b, d), (a, d), (a, c)])

        class Fields:
            kind = np.array([3, 3], np.uint8)
            attrs = {"class": np.array(["farmland", "parking"], object)}

            def __len__(self):
                return 2

            def parts(self, i):
                return [[ring]]
        idx = np.full((50, 50), sf.GRASS, np.uint8)
        out = sf.paint_fields(idx, lat, lon, [Fields()])
        self.assertEqual(out[15, 15], sf.CROP)
        self.assertEqual(out[40, 40], sf.GRASS)
        self.assertTrue(np.array_equal(idx, np.full((50, 50), sf.GRASS, np.uint8)))

    def test_photo_furrows_run_with_the_long_side(self):
        import geodesy
        frame = geodesy.EnuFrame(40.0, -76.0)
        e = np.array([-30.0, 30.0, 30.0, -30.0, -30.0])
        n = np.array([-10.0, -10.0, 10.0, 10.0, -10.0])
        la, lo, _ = frame.enu_to_geodetic(e, n, np.zeros(5))

        class Field:
            kind = np.array([3], np.uint8)
            ids = np.array(["field-1"])
            attrs = {"class": np.array(["farmland"], object)}

            def __len__(self):
                return 1

            def parts(self, i):
                return [[np.stack([lo, la], 1)]]
        rgb = np.full((80, 80, 3), (40, 140, 50), np.uint8)
        out = sf.photo_fields(rgb, frame, -40.0, -40.0, 80.0, [Field()])
        self.assertTrue(np.array_equal(rgb[0, 0], [40, 140, 50]), "the input untouched, and outside the field")
        # the field is the middle band: rows ~30-50, columns ~10-70 (longer east-west, so furrows run east-west)
        window = out[32:48, 16:64].astype(np.int16)
        base = rgb[32:48, 16:64].astype(np.int16)
        delta = np.abs(window - base).sum(axis=2)
        self.assertGreater(int(delta.sum()), 0, "furrows darken the field")
        self.assertGreater(float(delta.mean(axis=1).std()), float(delta.mean(axis=0).std()) * 2,
                           "the stripes run with the long side")
        self.assertEqual(int(out[2, 2, 1]), 140, "outside the field the photo is unchanged")
        soil = np.abs(window.astype(np.int16) - np.array(sf.FARM_SOIL)).sum(axis=2)
        green = np.array([40, 140, 50], np.int16)
        self.assertGreater(int((soil < 80).sum()), 0, "the furrows stay bare soil")
        self.assertGreater(int(np.all(window == green, axis=2).sum()), 0, "the photo stays between the furrows")

    def test_dirt_road_is_not_striped(self):
        import geodesy
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import test_roads
        frame = geodesy.EnuFrame(test_roads.LAT, test_roads.LON)
        e = np.array([-30.0, 30.0, 30.0, -30.0, -30.0])
        n = np.array([-10.0, -10.0, 10.0, 10.0, -10.0])
        la, lo, _ = frame.enu_to_geodetic(e, n, np.zeros(5))

        class Field:
            kind = np.array([3], np.uint8)
            ids = np.array(["field-1"])
            attrs = {"class": np.array(["farmland"], object)}

            def __len__(self):
                return 1

            def parts(self, i):
                return [[np.stack([lo, la], 1)]]
        road = test_roads.features([[(0.0, -25.0), (0.0, 25.0)]], ["track"])
        rgb = np.full((80, 80, 3), (40, 140, 50), np.uint8)
        out = sf.photo_fields(rgb, frame, -40.0, -40.0, 80.0, [Field()], [road])
        self.assertTrue(np.array_equal(out[30:50, 35:45], rgb[30:50, 35:45]),
                        "furrows stop short of the dirt road")
        off = np.abs(out[30:50, 8:24].astype(np.int16) - rgb[30:50, 8:24].astype(np.int16)).sum()
        self.assertGreater(int(off), 0, "the field beside the road still has rows")
        self.assertTrue(np.array_equal(rgb, np.full((80, 80, 3), (40, 140, 50), np.uint8)))


class GolfSurfaceTest(unittest.TestCase):
    """Greens, fairways, rough and bunkers (Overture land_use class, subtype golf)."""

    def grid(self):
        lat0, lon0 = 40.0, -76.0
        lat = lat0 + np.arange(50)[:, None] * 2e-5 + np.zeros((1, 50))
        lon = lon0 + np.arange(50)[None, :] * 2.6e-5 + np.zeros((50, 1))
        return lat0, lon0, lat, lon

    def ring(self, lon0, lat0, c0, c1, r0, r1):
        a, b = lon0 + c0 * 2.6e-5, lon0 + c1 * 2.6e-5
        c, d = lat0 + r0 * 2e-5, lat0 + r1 * 2e-5
        return np.array([(a, c), (b, c), (b, d), (a, d), (a, c)])

    def test_layers_cover_in_order_and_skip_other_bunkers(self):
        lat0, lon0, lat, lon = self.grid()
        rings = [
            self.ring(lon0, lat0, 5, 40, 5, 40),     # rough
            self.ring(lon0, lat0, 10, 30, 10, 30),   # fairway
            self.ring(lon0, lat0, 18, 26, 18, 26),   # green
            self.ring(lon0, lat0, 20, 23, 20, 23),   # bunker
            self.ring(lon0, lat0, 42, 48, 42, 48),   # military bunker
        ]

        class Land:
            kind = np.array([3, 3, 3, 3, 3], np.uint8)
            attrs = {
                "class": np.array(["rough", "fairway", "green", "bunker", "bunker"], object),
                "subtype": np.array(["golf", "golf", "golf", "golf", "military"], object),
            }

            def __len__(self):
                return 5

            def parts(self, i):
                return [[rings[i]]]
        idx = np.full((50, 50), sf.GRASS, np.uint8)
        out = sf.paint_golf(idx, lat, lon, [Land()])
        self.assertEqual(out[8, 8], sf.GOLF_ROUGH)
        self.assertEqual(out[14, 14], sf.GOLF_FAIRWAY)
        self.assertEqual(out[18, 18], sf.GOLF_GREEN)   # (pixel centres: the bunker ring paints rows 19-22)
        self.assertEqual(out[21, 21], sf.GOLF_BUNKER)
        self.assertEqual(out[45, 45], sf.GRASS, "a bunker that is not a golf bunker stays grass")
        self.assertEqual(out[2, 2], sf.GRASS)
        self.assertTrue(np.array_equal(idx, np.full((50, 50), sf.GRASS, np.uint8)))

    def test_tee_is_fairway_and_a_course_outline_is_not(self):
        lat0, lon0, lat, lon = self.grid()
        rings = [self.ring(lon0, lat0, 8, 16, 8, 16), self.ring(lon0, lat0, 20, 40, 20, 40)]

        class Land:
            kind = np.array([3, 3], np.uint8)
            attrs = {"class": np.array(["tee", "golf_course"], object),
                     "subtype": np.array(["golf", "golf"], object)}

            def __len__(self):
                return 2

            def parts(self, i):
                return [[rings[i]]]
        out = sf.paint_golf(np.full((50, 50), sf.GRASS, np.uint8), lat, lon, [Land()])
        self.assertEqual(out[12, 12], sf.GOLF_FAIRWAY)
        self.assertEqual(out[30, 30], sf.GRASS)

    def test_photo_tints_the_green_and_leaves_the_rest(self):
        import geodesy
        frame = geodesy.EnuFrame(40.0, -76.0)
        e = np.array([-15.0, 15.0, 15.0, -15.0, -15.0])
        n = np.array([-10.0, -10.0, 10.0, 10.0, -10.0])
        la, lo, _ = frame.enu_to_geodetic(e, n, np.zeros(5))

        class Green:
            kind = np.array([3], np.uint8)
            attrs = {"class": np.array(["green"], object), "subtype": np.array(["golf"], object)}

            def __len__(self):
                return 1

            def parts(self, i):
                return [[np.stack([lo, la], 1)]]
        rgb = np.full((80, 80, 3), 40, np.uint8)
        out = sf.photo_golf(rgb, frame, -40.0, -40.0, 80.0, [Green()])
        colour = np.array(sf.GOLF_PHOTO[2][1][:3], np.float32)
        op = float(sf.GOLF_PHOTO[2][1][3])
        expect = np.round(40 * (1.0 - op) + colour * op).astype(np.uint8)
        self.assertTrue(np.array_equal(out[40, 40], expect))
        self.assertTrue(np.array_equal(out[2, 2], [40, 40, 40]))
        self.assertTrue(np.array_equal(rgb[40, 40], [40, 40, 40]))

    def test_mixed_cells_use_one_affine_grid_and_keep_layer_order(self):
        from unittest import mock
        lat0, lon0, lat, lon = self.grid()
        ring = self.ring(lon0, lat0, 5, 25, 5, 25)
        calls = []

        class Cell:
            kind = np.array([3, 3, 2], np.uint8)

            def __init__(self, labels):
                self.attrs = {"class": np.array(labels), "subtype": np.array([" GOLF ", "", "golf"])}

            def __len__(self):
                return 3

            def parts(self, i):
                calls.append(self.attrs["class"][i])
                return [[], [ring, ring]]

        a = Cell(["BUN\u212aER", "green", "tee"])
        b = Cell([" Tee ", "rough", "bunker"])
        idx = np.full(lat.shape, sf.GRASS, np.uint8)
        with mock.patch.object(sf, "grid_affine_coef", wraps=sf.grid_affine_coef) as coef, \
                mock.patch.object(sf, "_paint", wraps=sf._paint) as paint:
            painted = sf.paint_golf(idx, lat, lon, [None, a, b])
        # one grid for the four golf layers together, then one each for the pitches' turf and courts
        self.assertEqual(paint.call_args_list[0].args[5], tuple(m for _, m in sf.GOLF_LAYERS))
        self.assertEqual((paint.call_count, coef.call_count), (3, 3))
        self.assertEqual(calls, ["rough", " Tee ", "green", "BUN\u212aER"])
        self.assertEqual(painted[15, 15], sf.GOLF_BUNKER)
        self.assertTrue((idx == sf.GRASS).all())
        self.assertIs(sf.paint_golf(idx, lat + 1., lon, [a, b]), idx)

    def test_lot_exclusions_and_case_sensitive_plazas(self):
        from types import SimpleNamespace

        class Lots(SimpleNamespace):
            def __len__(self):
                return 6

        attrs = {"class": np.array(["parking", "parking", "plaza", "plaza", "substation", "farmland"]),
                 "surface": np.array([" GRAVEL ", None, "", "", "", ""], object),
                 "subtype": np.array(["", "", "pedestrian", "Pedestrian", "", ""])}
        cell = Lots(attrs=attrs)
        for select, row in ((sf._parking, 1), (sf._plazas, 2), (sf._yards, 4), (sf._farmland, 5)):
            mask = select(cell)
            self.assertEqual(mask.dtype, np.bool_)
            self.assertEqual(np.flatnonzero(mask).tolist(), [row])
        del attrs["subtype"]
        self.assertIsNone(sf._plazas(cell))

    def test_earlier_polygon_extension_requests_rebuild(self):
        from unittest import mock
        with mock.patch.object(sf.fast._ef, "SURFACE_POLYGON_ABI", 0):
            with self.assertRaisesRegex(sf.fast.NativeMissing, "SURFACE_POLYGON_ABI 1: rebuild"):
                sf._golf_rings([], sf.GOLF_GREEN_CLASSES)


class RasterSampleTest(unittest.TestCase):
    def test_all_inside_as_with_some_outside(self):
        import genground
        from maprasters import Raster
        rng = np.random.default_rng(6)
        r = Raster(rng.integers(0, 200, (90, 70)).astype(np.uint8), "EPSG:3857", 1000.0, 5000.0, 2.5, 2.0, nodata=255)
        x, y = rng.uniform(1000.0, 1000.0 + 174.0, (40, 30)), rng.uniform(5000.0 - 179.0, 5000.0, (40, 30))
        got = r.sample(x, y)
        far = r.sample(np.append(x.ravel(), -1e9), np.append(y.ravel(), 0.0))      # (one outside: point by point)
        self.assertEqual((got.dtype, got.shape, int(far[-1])), (np.uint8, x.shape, 255))
        np.testing.assert_array_equal(got.ravel(), far[:-1])
        self.assertTrue((r.sample(np.array([np.nan, 1001.0]), np.array([4999.0, 4999.0])) == [255, r.data[0, 0]]).all())
        self.assertEqual(r.sample(np.zeros(0), np.zeros(0)).shape, (0,))
        np.testing.assert_array_equal(genground.canopy_grid(x, y, [None, r]), got)
        x[0, 0] = 0.0
        part = genground.canopy_grid(x, y, [r])
        self.assertEqual(part[0, 0], genground.CANOPY_NODATA)
        np.testing.assert_array_equal(part.ravel()[1:], got.ravel()[1:])


if __name__ == "__main__":
    unittest.main()
