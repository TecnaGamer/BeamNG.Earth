"""Data credits (server/credits.py, docs/DEVTOOLS.md "Data credits overlay"): which sources are
reported for which tiles (imagery per texture, the DEM provider per footprint, weather), the near /
far split around the player, the wording against the sources' own credits, change-only sending with
the one-per-second throttle, the re-send on hello, and the default server without any of it. No
network: synthetic DEM and imagery, fake weather fetches."""
import asyncio
import gc
import io
import json
import math
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import credits  # noqa: E402
import dem as demmod  # noqa: E402
import earthd  # noqa: E402
import farfield as ff  # noqa: E402
import genground  # noqa: E402
import geodesy  # noqa: E402
import imagery  # noqa: E402
import imagery_regional  # noqa: E402
import standins  # noqa: E402
import netfetch  # noqa: E402
import polardem  # noqa: E402
import test_server  # noqa: E402
import test_weather  # noqa: E402
import weather  # noqa: E402

LAT, LON = test_server.LAT, test_server.LON


def lon_of_tile_x(x, z):
    return (x / 2 ** z) * 360 - 180


class ServedDem(test_server.FakeDem):
    """The synthetic DEM, with providers like dem.Dem.served: Mapterhorn west of `split_lon`,
    the AWS fallback east of it (by DEM tile)."""

    def __init__(self, split_lon=LON + 0.02):
        self.split_lon = split_lon
        self.served = self

    def get(self, key):
        z, x, y = key
        return demmod.MAPTERHORN["name"] if lon_of_tile_x(x + 0.5, z) < self.split_lon else demmod.AWS["name"]


class WordingTest(unittest.TestCase):
    def test_imagery_credits_are_the_sources_own(self):
        for name, text in credits.IMAGERY.items():
            self.assertTrue(imagery.SOURCES[name].attribution.startswith(text), name)
        # EOX: their prescribed June 2026 wording, with the layer's data year
        self.assertIn("Copernicus Sentinel data 2016 & 2017)", credits.IMAGERY["eox2016"])
        self.assertNotIn("eox2023", credits.IMAGERY, "EOX 2023 (CC BY-NC-SA) is not a source")
        # (a source sharing another's tiles, bngs2fine, is credited as that one: imagery.store_of)
        self.assertEqual(set(credits.IMAGERY), {n for n, s in imagery.SOURCES.items()
                                                if not s.store and n != standins.ALT})

    def test_elevation_and_weather(self):
        self.assertEqual(set(credits.ELEVATION), {demmod.MAPTERHORN["name"], demmod.AWS["name"], polardem.SOURCE,
                                                  "lidarbc", "hrdem", "hkdtm"})
        # the open government licences' required wording ("Contains information licensed under ...")
        self.assertIn("Open Government Licence - British Columbia", credits.ELEVATION["lidarbc"])
        self.assertIn("Open Government Licence - Canada", credits.ELEVATION["hrdem"])
        self.assertIn("(c) Government of the Hong Kong SAR, from DATA.GOV.HK and the CSDI Portal",
                      credits.ELEVATION["hkdtm"])
        self.assertIn("mapterhorn.com/attribution", credits.ELEVATION["mapterhorn"])
        # the Copernicus DEM's required wording (its licence)
        self.assertIn("provided under COPERNICUS by the European Union and ESA", credits.ELEVATION[polardem.SOURCE])
        self.assertEqual(credits.full_label(credits.WEATHER_ID), weather.CREDIT)
        self.assertEqual(credits.label(credits.WEATHER_ID), "Open-Meteo")
        self.assertIn("Mapterhorn", earthd.ELEVATION_CREDIT)

    def test_line(self):
        ids = {"dem:aws-terrarium", "img:eox2016", "wx:open-meteo", "img:usgs", "dem:mapterhorn"}
        self.assertEqual(credits.ordered(ids), ["img:usgs", "img:eox2016", "dem:mapterhorn", "dem:aws-terrarium",
                                                "wx:open-meteo"])
        text = credits.line(ids)
        # short names (the user, 2026-10-18); the full wordings stay in the settings page and CREDITS.md
        self.assertEqual(text, "Imagery: USGS, EOX Sentinel-2 cloudless 2016 (Copernicus)"
                         " | Elevation: Mapterhorn, AWS Terrain Tiles / Mapzen | Weather: Open-Meteo")
        self.assertEqual(credits.line({"img:eox2016"}, far=True),
                         "Far imagery: EOX Sentinel-2 cloudless 2016 (Copernicus)")
        self.assertEqual(credits.line({"dem:mapterhorn"}, far=True), "Far elevation: Mapterhorn")
        # one name once (two NAIP services), every source kind in its group
        self.assertEqual(credits.line({"img:naip", "img:naipusda", "map:OpenStreetMap", "map:Overture",
                                       "map:Microsoft ML Buildings", "land:esa-worldcover", "sea:noaa",
                                       "grav:egm2008"}),
                         "Imagery: USDA NAIP | Map: Overture Maps, OpenStreetMap, Microsoft | Land cover: ESA WorldCover"
                         " | Sea depth: NOAA NCEI | Gravity: NGA EGM2008")
        self.assertEqual(credits.line(set()), "")
        # a source outside the catalogue (a custom chain) is named, after the known ones
        self.assertEqual(credits.ordered({"img:zz", "img:usgs"}), ["img:usgs", "img:zz"])
        self.assertEqual(credits.line({"img:zz"}), "Imagery: zz")

    def test_wording_matches_credits_md(self):
        """The overlay names every source with the attribution CREDITS.md lists for it (and the
        settings page's line, earthd.ELEVATION_CREDIT, uses): word for word, so the licences'
        required wording is not paraphrased on screen."""
        text = (Path(__file__).resolve().parents[2] / "CREDITS.md").read_text()
        for i in ("img:usgs", "dem:mapterhorn"):
            kind = "Imagery: " if i.startswith("img:") else "Elevation: "
            self.assertIn(f'"{kind}{credits.full_label(i)}"', text, i)
        self.assertIn(f'"{credits.IMAGERY["eox2016"]}"', text)
        self.assertIn(f'"{credits.full_label("dem:aws-terrarium")}"', text)
        self.assertIn(f'"{weather.CREDIT}"', text)
        self.assertIn(f'"{credits.full_label(credits.IMS_ID)}"', text)
        for name in (demmod.MAPTERHORN["name"], demmod.AWS["name"]):
            self.assertIn(credits.ELEVATION[name], earthd.ELEVATION_CREDIT, name)

    def test_local_snow_credit(self):
        server = earthd.Server.__new__(earthd.Server)
        server.imagery = None
        server.weather = object()
        server.snow = types.SimpleNamespace(field=None)
        citation = credits.full_label(credits.IMS_ID)
        self.assertIn("DOI 10.7265/N52R3PMC", citation)
        self.assertEqual(credits.label(credits.IMS_ID), "NOAA IMS")
        self.assertNotIn(citation, server.attribution())
        server.snow.field = object()
        expected = "; ".join((weather.CREDIT, citation, earthd.ELEVATION_CREDIT))
        self.assertEqual(server.attribution_rest(), expected)
        self.assertEqual(server.attribution(), expected)

    def test_forest_type_credit(self):
        server = earthd.Server.__new__(earthd.Server)
        server.weather = server.snow = server.veg = None
        citation = credits.full_label("leaf:lc100")
        self.assertNotIn(citation, server.attribution_rest())
        server.veg = object()
        self.assertIn(citation, server.attribution_rest())

    # Every imagery provider credited before the credit pass (2026-12-14): the pass changes wordings, never the list
    # (and the ten German states of #1542)
    PROVIDERS = {"au_nsw", "au_tas", "austria", "bcortho", "bngaer", "bngs2", "ct2023", "czechia", "dc2025",
                 "de_bayern", "de_bb", "de_berlin", "de_bremen", "de_bw", "de_hamburg", "de_hessen", "de_mv", "de_nds",
                 "de_nrw", "de_rp", "de_saarland", "de_sh", "de_sn", "de_st", "de_th", "delaware", "eox2016", "estonia",
                 "flanders", "france", "hongkong", "indiana", "it_bolzano", "it_pcn", "japan", "luxembourg", "ma2025",
                 "md6in", "naip", "naipusda", "ncarolina", "netherlands", "newjersey", "newyork", "ohio", "ontario",
                 "penn", "poland", "pt_dgt2018", "pt_dgt2021", "spain", "swiss", "usgs", "vermont", "virginia"}
    # What each licence asks the credit to carry (~/bnge-aiops/handoffs/tq-provider-terms.md, 2026-12-14): the
    # modification note (CC BY 4.0 3(a)(1)(B), dl-de/by-2-0 clause 3, Hesse's HVGG section 18, GSI's processed note,
    # CUZK's description of the changes, Bavaria's "whether changes were made"), the years / dates and the forms
    REQUIRED = {
        "dc2025": ["(CC BY 4.0)", "data changed"],
        "pt_dgt2021": ["2021", "(CC BY 4.0)", "data changed"],
        "pt_dgt2018": ["2018", "(CC BY 4.0)", "data changed"],
        "spain": ["Obra derivada de PNOA", "CC-BY 4.0 scne.es", "2026", "data changed"],
        "netherlands": ["Beeldmateriaal.nl / PDOK", "data changed"],     # (its licence field unread: not required)
        "austria": ["Datenquelle: basemap.at", "(CC BY 4.0)", "data changed"],
        "it_bolzano": ["Consorzio dei Comuni", "2024", "CC BY 4.0", "data changed"],
        # (the changes described true for both uses: the map re-encodes the tiles, the terrain reprojects and grades them)
        "czechia": ["CUZK, 2026", "CC BY 4.0",
                    "data changed (re-encoded for the map; reprojected and processed for terrain)"],
        "estonia": ["Land and Spatial Development Board", "2026", "opendata-licence", "data changed"],
        "de_bayern": ["Bayerische Vermessungsverwaltung - www.geodaten.bayern.de", "CC BY 4.0", "data changed"],
        "de_bw": ["LGL-BW (2026) dl-de/by-2-0, www.lgl-bw.de", "data changed"],
        "de_nds": ["LGLN (2026) CC BY 4.0", "data changed"],
        "de_hessen": ["HVBG Hessen", "HVGG", "data changed"],
        # (the ten states of #1542: CC BY 4.0 and dl-de/by-2-0 both ask for the change note; RP's own form for it)
        "de_hamburg": ["LGV", "DOP 2024", "dl-de/by-2-0", "data changed"],
        "de_bremen": ["Landesamt GeoInformation Bremen", "CC BY 4.0", "data changed"],
        "de_sh": ["LVermGeo SH", "CC BY 4.0", "data changed"],
        "de_mv": ["GeoBasis-DE/M-V 2025", "CC BY 4.0", "data changed"],
        "de_bb": ["GeoBasis-DE/LGB", "dl-de/by-2-0", "data changed"],
        "de_st": ["LVermGeo ST", "dl-de/by-2-0", "data changed"],
        "de_sn": ["GeoSN", "dl-de/by-2-0", "data changed"],
        "de_th": ["GDI-Th", "CC BY 4.0", "data changed"],
        "de_saarland": ["LVGL-SL (2026)", "dl-de/by-2-0", "data changed"],
        "de_rp": ["LVermGeoRP (2026)", "dl-de/by-2-0", "[Daten bearbeitet]"],
        "japan": ["Made by processing", "Geospatial Information Authority of Japan", "(c) Axelspace"],
        "hongkong": ["Aerial Photograph from Lands Department"],
        # (licence not confirmed: the service's own text, quoted, or none claimed; tq-credits-open-licences.md)
        "au_tas": ["Creative Commons BY-NC-ND 3.0 AU (c) State of Tasmania"],
        "au_nsw": ["Spatial Services NSW", "Creative Commons Attribution", "data changed"],
        "it_pcn": ["Geoportale Nazionale", "AGEA", "data changed"],
        "bcortho": ["LidarBC", "Province of British Columbia", "data changed"],
    }
    # ... and what the credits must not claim (the wrong records, the licences we cannot back)
    FORBIDDEN = {
        "de_nds": ["dl-de/by"], "it_bolzano": ["Autonome Provinz"], "au_nsw": ["CC BY 4.0"],
        "it_pcn": ["CC BY"], "bcortho": ["Open Government Licence", "OGL"], "de_hessen": ["dl-de/zero"],
    }

    def test_credit_pass_keeps_every_provider(self):
        self.assertEqual(set(credits.IMAGERY), self.PROVIDERS)

    def test_credits_carry_what_the_licences_ask(self):
        for name, parts in self.REQUIRED.items():
            for part in parts:
                self.assertIn(part, credits.IMAGERY[name], name)
        for name, parts in self.FORBIDDEN.items():
            for part in parts:
                self.assertNotIn(part, credits.IMAGERY[name], name)
                self.assertNotIn(part, credits.label(f"img:{name}"), name)

    def test_imagery_credits_match_credits_md(self):
        """Each imagery credit the settings page shows (hello.attribution: the chain's own wordings) is quoted word
        for word in a CREDITS.md row, which names its --imagery source."""
        text = (Path(__file__).resolve().parents[2] / "CREDITS.md").read_text()
        for name in [*imagery_regional.REGIONAL, "bcortho"]:
            if name in imagery.DEFAULT_CHAIN:       # (BNE_BCORTHO=0 leaves bcortho out of the chain, not the docs)
                self.assertIn(imagery.SOURCES[name].attribution, imagery.ATTRIBUTION, name)
            self.assertIn(f'"{credits.IMAGERY[name]}"', text, name)
            self.assertIn(f'source "{name}"', text, name)

    def test_ascii_only(self):
        """The game's UI font lacks most non-ASCII glyphs (the settings page found it): the overlay
        text is plain ASCII."""
        for text in list(credits.IMAGERY.values()) + list(credits.ELEVATION.values()) + [weather.CREDIT]:
            text.encode("ascii")


class DemKeysTest(unittest.TestCase):
    def test_keys_cover_what_sample_reads(self):
        """dem_keys(footprint, zoom) are the DEM tiles Dem.sample reads for points on the footprint."""
        frame = geodesy.EnuFrame(LAT, LON)
        dem = demmod.Dem(tempfile.mkdtemp())
        read = set()

        def tiles(keys, progress=None):
            keys = list(keys)
            read.update(keys)
            return {k: np.zeros((demmod.TILE, demmod.TILE), np.float32) for k in keys}
        dem.tiles = tiles
        for key, zoom in (("-1_3_-5", 15), ("2_0_-1", 12), ("6_0_0", 8), ("9_-1_0", 5)):
            t = ff.tile_of(key)
            read.clear()
            xs = np.linspace(t.bbox[0], t.bbox[2], 9)
            E, N = np.meshgrid(xs, np.linspace(t.bbox[1], t.bbox[3], 9))
            lat, lon, _ = frame.enu_to_geodetic(E, N, 0.0)
            dem.sample(lat, lon, zoom)
            keys = credits.dem_keys(frame, t.bbox, zoom)
            self.assertTrue(keys, key)
            self.assertLessEqual(set(keys), read, key)
            # sample also reads the neighbour a pixel beyond the edge; nothing further
            self.assertLessEqual(len(read), 4 * len(keys), key)
        dem.pool.shutdown()

    def test_limits(self):
        frame = geodesy.EnuFrame(LAT, LON)
        self.assertEqual(credits.dem_keys(frame, ff.tile_of("9_0_0").bbox, 15), [])     # too many: none
        polar = geodesy.EnuFrame(89.9, 0.0)
        self.assertEqual(credits.dem_keys(polar, (-500.0, -500.0, 500.0, 500.0), 10), [])
        # across the antimeridian: tiles on both sides, wrapped
        frame = geodesy.EnuFrame(10.0, 179.999)
        keys = credits.dem_keys(frame, (-2000.0, -10.0, 2000.0, 10.0), 10)
        self.assertEqual(sorted({x for _, x, _ in keys}), [0, 1023])


class DemServedTest(unittest.TestCase):
    """dem.Dem.served: the provider of every tile it loaded."""

    def test_served(self):
        tmp = tempfile.TemporaryDirectory()
        dem = demmod.Dem(tmp.name)
        dem.archives = None             # (the stand-in _download below is every download here: no archive index)

        def png(size):
            b = io.BytesIO()
            Image.new("RGB", (size, size), (128, 10, 0)).save(b, "PNG")
            return b.getvalue()

        def download(src, z, x, y):
            if src is demmod.MAPTERHORN:
                return png(512) if x == 1 else None
            return png(256) if x // 2 == 2 else None        # AWS z+1 children of x == 2
        dem._download = download
        got = dem.tiles([(12, 1, 7), (12, 2, 7), (12, 3, 7)])
        self.assertEqual(dem.served, {(12, 1, 7): "mapterhorn", (12, 2, 7): "aws-terrarium", (12, 3, 7): None})
        self.assertEqual(float(got[(12, 1, 7)][0, 0]), 128 * 256 + 10 - 32768)
        dem.pool.shutdown()
        del dem, got
        gc.collect()  # the decoded mirror's mappings closed: Windows deletes no mapped file
        tmp.cleanup()

    def test_served_through_the_failover(self):
        """netfetch: a Mapterhorn tile that cannot be asked (open circuit, errors) comes from AWS,
        and Dem.served names AWS for it (None where AWS has nothing; no entry when neither answered)."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        dem = demmod.Dem(tmp.name, fetcher=netfetch.Fetcher(offline=True))
        self.addCleanup(dem.pool.shutdown)
        buf = io.BytesIO()
        Image.new("RGB", (256, 256), (128, 10, 0)).save(buf, "PNG")

        def download(src, z, x, y):
            if src is demmod.MAPTERHORN:
                raise netfetch.HostUnavailable("open circuit (test)")
            if x // 2 == 4:                                     # AWS down there too
                raise netfetch.FetchFailed("down (test)")
            return buf.getvalue() if x // 2 == 2 else None      # AWS z+1 children of x == 2
        dem._download = download
        got = dem.tiles([(12, 2, 7), (12, 3, 7)])
        self.assertEqual(dem.served, {(12, 2, 7): "aws-terrarium", (12, 3, 7): None})
        self.assertEqual(float(got[(12, 2, 7)][0, 0]), 128 * 256 + 10 - 32768)
        with self.assertRaises(demmod.DemUnavailable):
            dem.tiles([(12, 4, 7)])
        self.assertNotIn((12, 4, 7), dem.served)
        self.assertEqual(dem.stats_snapshot()["mapterhorn:failover"], 3)


class TileSourcesTest(unittest.TestCase):
    def test_tile_sources(self):
        frame = geodesy.EnuFrame(LAT, LON)
        t = ff.tile_of("-1_3_-5")
        dem = ServedDem(split_lon=-1000)            # AWS everywhere
        ids = credits.tile_sources(frame, t.bbox, dem, 15, {"usgs": 60000, "eox2016": 12, "none": 5, "deshadow": 9})
        self.assertEqual(ids, {"img:usgs", "img:eox2016", "dem:aws-terrarium"})
        self.assertEqual(credits.tile_sources(frame, t.bbox, dem, 15, None), {"dem:aws-terrarium"})
        self.assertEqual(credits.tile_sources(frame, t.bbox, test_server.FakeDem(), 15, {"eox2016": 1}),
                         {"img:eox2016"})                # a DEM without providers: imagery only
        self.assertEqual(credits.tile_sources(frame, t.bbox, dem, 15, {"usgs": 0, "none": 70000}),
                         {"dem:aws-terrarium"})
        # --colormatch: texels the seam feather corrected name its S2 references (not a source itself)
        self.assertEqual(credits.tile_sources(frame, t.bbox, dem, 15, {"usgs": 65536, "colormatch": 65536}),
                         {"img:usgs", "img:bngs2", "img:eox2016", "dem:aws-terrarium"})
        self.assertEqual(credits.tile_sources(frame, t.bbox, dem, 15, {"usgs": 65536, "colormatch": 0}),
                         {"img:usgs", "dem:aws-terrarium"})


class ServerTileCreditsTest(unittest.TestCase):
    """Server.make_tile records each tile's sources with --credits on, nothing without."""

    def make(self, cred):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        s = earthd.Server(tmp.name, os.path.join(tmp.name, "cache"), imagery=None, near_visual="mesh", cells=64,
                          credits=cred)
        s.imagery = test_server.FakeImagery(os.path.join(tmp.name, "cache", "imagery"))
        s.dem = ServedDem()
        self.addCleanup(s.imagery.close)
        self.addCleanup(s.tile_pool.shutdown)
        self.addCleanup(s.hm_pool.shutdown)
        a = s.new_anchor(LAT, LON)
        return s, a

    def test_make_tile(self):
        s, a = self.make(credits.Credits())
        # FakeImagery: USGS only where its z10 coverage probe tile's centre is east of LON, i.e. from
        # ~15 km east of the origin; DEM (ServedDem): Mapterhorn west of LON + 0.02 (~1.8 km east)
        west = s.make_tile(a, ff.tile_of("-1_-8_0"))
        east = s.make_tile(a, ff.tile_of("-1_8_0"))
        far_east = s.make_tile(a, ff.tile_of("-1_20_0"))
        usgs = s.make_tile(a, ff.tile_of("-1_160_0"))           # 20 km east
        self.assertEqual(west.credits, {"img:eox2016", "dem:mapterhorn"})
        self.assertEqual(east.credits, {"img:eox2016", "dem:mapterhorn"})
        self.assertEqual(far_east.credits, {"img:eox2016", "dem:aws-terrarium"})
        self.assertEqual(usgs.credits, {"img:usgs", "dem:aws-terrarium"})
        coarse = s.make_tile(a, ff.tile_of("9_0_0"))        # 256 m texels, z9: USGS starts at z10
        self.assertIn("img:eox2016", coarse.credits)
        self.assertNotIn("img:usgs", coarse.credits)

    @mock.patch.object(genground, "ON", False)      # (the 1 m photos' credits: BNE_GEN_GROUND=off)
    def test_palette_tile_has_no_imagery_credit(self):
        s, a = self.make(credits.Credits())

        class Broken(test_server.FakeImagery):
            def render(self, *a, **kw):
                raise imagery.ImageryError("offline")
        s.imagery.close()
        s.imagery = Broken(os.path.join(s.out_dir, "broken"))
        self.addCleanup(s.imagery.close)
        info = s.make_tile(a, ff.tile_of("-1_8_0"))
        # (a palette texture in a material of its own, stale, so far_retex gives it the photos once imagery is back:
        # PR #1260; before, a palette tile had no material)
        self.assertIsNotNone(info.material)
        self.assertTrue(info.stale)
        self.assertEqual(info.credits, {"dem:mapterhorn"})      # no imagery: elevation only

    @mock.patch.object(genground, "ON", False)      # (the 1 m photos' credits: BNE_GEN_GROUND=off)
    def test_retexture_updates_the_sources(self):
        """--colormatch: a stale tile's texture rendered again takes the new render's sources (the
        corrected texture names the S2 references; the DEM part stays)."""
        s, a = self.make(credits.Credits())
        t = ff.tile_of("-1_160_0")
        prev = s.make_tile(a, t)
        self.assertEqual(prev.credits, {"img:usgs", "dem:aws-terrarium"})

        class Corrected(test_server.FakeImagery):
            def render(self, *args, **kw):
                rgb, used = super().render(*args, **kw)
                return rgb, dict(used, colormatch=used["usgs"])
        s.imagery.close()
        s.imagery = Corrected(os.path.join(s.out_dir, "corrected"))
        self.addCleanup(s.imagery.close)
        info = s.retexture(a, t, prev)
        self.assertEqual(info.rev, 1)
        self.assertEqual(info.credits, {"img:usgs", "img:bngs2", "img:eox2016", "dem:aws-terrarium"})

    def test_off_by_default(self):
        import inspect
        self.assertIsNone(inspect.signature(earthd.Server).parameters["credits"].default)
        s, a = self.make(None)
        self.assertEqual(s.make_tile(a, ff.tile_of("-1_8_0")).credits, frozenset())


def conn_stub(shown, tiles, focus=(0.0, 0.0), weather_msg=None, cred=None):
    server = types.SimpleNamespace(tiles=tiles, credits=cred)
    return types.SimpleNamespace(s=server, active=1, focus=focus, shown=shown,
                                 weather=types.SimpleNamespace(msg=weather_msg), sent=[],
                                 send=None, loop=None)


class MessageTest(unittest.TestCase):
    def info(self, *ids):
        return types.SimpleNamespace(credits=frozenset(ids))

    def test_mapillary_credit_follows_published_polish_signs(self):
        c = conn_stub({(1, "a"): (0, 0, 10, 10)}, {(1, "a"): self.info("dem:mapterhorn")})
        c.roads = mock.Mock()
        for token in ("", "sample"):
            with mock.patch("plmapillary.token", return_value=token):
                for published in ({"tile": (("pl_d_1", 0, 0, 0, 0),)}, {}):
                    c.roads.published_polish_signs.return_value = published
                    msg = credits.Credits().message(c)
                    self.assertEqual("Mapillary (mapillary.com)" in msg["near"], bool(token and published))
                    self.assertEqual("OpenStreetMap contributors" in msg["near"], bool(published))
                    self.assertIn("Mapterhorn", msg["near"])

    def test_near_far_split(self):
        tiles = {(1, "a"): self.info("img:usgs", "dem:mapterhorn"),
                 (1, "b"): self.info("img:bngs2", "dem:mapterhorn"),
                 (1, "c"): self.info("img:eox2016", "dem:aws-terrarium"),
                 (0, "d"): self.info("img:eox2016"),             # a previous anchor's tile, still shown
                 (1, "e"): self.info()}                           # a palette tile on the synthetic DEM
        shown = {(1, "a"): (-64, -64, 64, 64), (1, "b"): (1900, 0, 2100, 100),   # 1.9 km: near
                 (1, "c"): (2100, 0, 2400, 100), (0, "d"): (-50000, -50000, -40000, -40000),
                 (1, "e"): (0, 0, 10, 10), (1, "gone"): (0, 0, 1, 1)}           # evicted record: skipped
        c = conn_stub(shown, tiles)
        m = credits.Credits().message(c)
        self.assertEqual(m["ids"], ["img:usgs", "img:bngs2", "dem:mapterhorn"])
        self.assertEqual(m["farIds"], ["img:eox2016", "dem:aws-terrarium"])     # near sources not repeated
        self.assertEqual(m["near"], "Imagery: USGS, ESA WorldCover Sentinel-2 2021 (Copernicus) | Elevation: Mapterhorn")
        self.assertEqual(m["far"], "Far imagery: EOX Sentinel-2 cloudless 2016 (Copernicus)"
                         " | Far elevation: AWS Terrain Tiles / Mapzen")
        self.assertEqual((m["type"], m["v"]), ("credits", credits.VERSION))
        json.dumps(m)
        # the player moves east: b and c near, a still within 2 km
        c.focus = (2000.0, 0.0)
        m = credits.Credits().message(c)
        self.assertEqual(m["ids"], ["img:usgs", "img:eox2016", "img:bngs2", "dem:mapterhorn", "dem:aws-terrarium"])
        self.assertEqual(m["farIds"], [])
        # a smaller radius: only the tile under the player
        c.focus = (0.0, 0.0)
        m = credits.Credits(near_m=100).message(c)
        self.assertEqual(m["ids"], ["img:usgs", "dem:mapterhorn"])

    def test_weather_and_nothing(self):
        c = conn_stub({}, {})
        self.assertIsNone(credits.Credits().message(c))         # nothing known yet: no message
        # the weather alone (it usually arrives before the first tiles are shown, and again before
        # them after a server restart, while the old session's tiles are still on screen): no
        # message, so the mod keeps the full attribution line instead of naming only Open-Meteo
        c.weather.msg = {"type": "weather"}
        self.assertIsNone(credits.Credits().message(c))
        c.shown[(1, "a")] = (0, 0, 10, 10)
        c.s.tiles[(1, "a")] = self.info("dem:mapterhorn")
        m = credits.Credits().message(c)
        self.assertEqual((m["near"], m["far"], m["ids"], m["farIds"]),
                         ("Elevation: Mapterhorn | Weather: Open-Meteo", "",
                          ["dem:mapterhorn", "wx:open-meteo"], []))
        c.active = None
        self.assertIsNone(credits.Credits().message(c))

    def test_no_flapping_at_the_near_radius(self):
        """A tile just beyond the near radius and a player rocking back and forth across it (a
        parked car's jitter, a slow U-turn): its source joins the near line once and stays there
        until its tiles are NEAR_HYST_M beyond the radius, instead of one message per check."""
        now = [100.0]
        cred = credits.Credits(clock=lambda: now[0])
        tiles = {(1, "a"): self.info("img:usgs"), (1, "b"): self.info("img:eox2016")}
        c = conn_stub({(1, "a"): (0, 0, 10, 10), (1, "b"): (2010.5, 0, 2100, 100)}, tiles, cred=cred)
        c.loop = FakeLoop()
        c.send = c.sent.append
        t = credits.Tracker()
        for i in range(10):
            c.focus = (10.0 + (i % 2), 0.0)                   # b at 2000.5 / 1999.5 m
            now[0] += 1.0
            t.poke(c)
            c.loop.run()
        self.assertEqual([m["farIds"] for m in c.sent], [["img:eox2016"], []])
        # well beyond the radius + the hysteresis: far again
        c.focus = (10.0 - credits.NEAR_HYST_M - 1, 0.0)
        now[0] += 1.0
        t.poke(c)
        c.loop.run()
        self.assertEqual(c.sent[-1]["farIds"], ["img:eox2016"])
        self.assertEqual(len(c.sent), 3)


class FakeLoop:
    def __init__(self):
        self.calls = []

    def call_later(self, delay, fn, *args):
        h = types.SimpleNamespace(delay=delay, fn=fn, args=args, cancelled=False)
        h.cancel = lambda: setattr(h, "cancelled", True)
        self.calls.append(h)
        return h

    def run(self):
        """Run the earliest pending call; returns its delay."""
        h = self.calls.pop(0)
        h.fn(*h.args)
        return h.delay


class TrackerTest(unittest.TestCase):
    """Change-only sending, at most one check per interval, re-send state for hello."""

    def setUp(self):
        self.now = 100.0
        self.cred = credits.Credits(clock=lambda: self.now)
        self.tiles = {(1, "a"): types.SimpleNamespace(credits=frozenset({"img:usgs"}))}
        self.c = conn_stub({(1, "a"): (0, 0, 10, 10)}, self.tiles, cred=self.cred)
        self.c.loop = FakeLoop()
        self.c.send = self.c.sent.append
        self.t = credits.Tracker()

    def test_change_only_and_throttle(self):
        t, c, loop = self.t, self.c, self.c.loop
        t.poke(c)
        t.poke(c)                                   # folded into the scheduled check
        self.assertEqual([h.delay for h in loop.calls], [0.0])
        loop.run()
        self.assertEqual([m["ids"] for m in c.sent], [["img:usgs"]])
        self.assertIs(t.msg, c.sent[-1])
        # nothing changed: checks go on (one per interval), nothing is sent
        self.now += 0.3
        t.poke(c)
        self.assertAlmostEqual(loop.calls[0].delay, 0.7)
        for _ in range(5):
            t.poke(c)
        self.assertEqual(len(loop.calls), 1)
        self.now += 0.7
        loop.run()
        self.assertEqual(len(c.sent), 1)
        # a change: sent at the next check, never sooner than the interval after the last one
        c.shown[(1, "b")] = (5000, 0, 5100, 100)
        self.tiles[(1, "b")] = types.SimpleNamespace(credits=frozenset({"img:eox2016"}))
        self.now += 0.1
        t.poke(c)
        self.assertAlmostEqual(loop.calls[0].delay, 0.9)
        self.now += 0.9
        loop.run()
        self.assertEqual(len(c.sent), 2)
        self.assertEqual(c.sent[-1]["farIds"], ["img:eox2016"])
        # a long pause: checked at once
        self.now += 10
        t.poke(c)
        self.assertEqual(loop.calls[0].delay, 0.0)
        loop.run()
        self.assertEqual((len(c.sent), t.checks), (2, 4))

    def test_off_and_close(self):
        t, c = self.t, self.c
        c.s.credits = None
        t.poke(c)
        self.assertEqual(c.loop.calls, [])
        c.s.credits = self.cred
        t.poke(c)
        h = c.loop.calls[0]
        t.close()
        self.assertTrue(h.cancelled)
        self.assertIsNone(t.timer)

    def test_error_keeps_the_connection(self):
        t, c = self.t, self.c
        self.cred.message = lambda conn: 1 / 0
        t.poke(c)
        with self.assertLogs("earthd.credits", "ERROR"):
            c.loop.run()
        self.assertEqual(c.sent, [])


class SessionCreditsTest(test_server.ServerHarness):
    """A real in-process session (mesh, 64 cells, synthetic imagery and DEM with providers, fake
    weather): credits messages arrive once tiles are shown, only on change, at most one per
    interval, and again on a hello."""
    near_visual = "mesh"
    with_imagery = True
    cells = 64
    INTERVAL = 0.25

    def setUp(self):
        super().setUp()
        self.server.dem = ServedDem(split_lon=LON + 0.3)       # AWS from ~27 km east
        self.server.credits = credits.Credits(interval=self.INTERVAL)
        self.server.weather = weather.Service(fetch=test_weather.FakeFetch())

    def credits_msgs(self, msgs):
        return [m for m in msgs if m["type"] == "credits"]

    def test_session(self):
        c = self.c
        self.hello()
        a = self.prepare_anchor(1, LAT, LON)
        aid = a["anchorId"]
        c.send({"type": "commit_anchor", "anchorId": aid})
        self.pose(aid, 0, 0)
        _, seen = c.until(lambda m: m["type"] == "far_done", 120)
        self.pose(aid, 0, 0)
        seen += c.drain(3 * self.INTERVAL)
        got = self.credits_msgs(seen)
        self.assertTrue(got)
        last = got[-1]
        # near the player: EOX 2023 (FakeImagery's USGS starts ~15 km east), Mapterhorn (AWS from
        # ~27 km east), the weather from the fake fetch
        self.assertEqual(last["ids"], ["img:eox2016", "dem:mapterhorn", "wx:open-meteo"])
        # the far field (80 km): USGS and AWS east of their limits
        self.assertEqual(last["farIds"], ["img:usgs", "dem:aws-terrarium"])
        self.assertEqual(last["near"], "Imagery: EOX Sentinel-2 cloudless 2016 (Copernicus) | Elevation: Mapterhorn"
                         " | Weather: Open-Meteo")
        self.assertEqual(last["far"], "Far imagery: USGS | Far elevation: AWS Terrain Tiles / Mapzen")
        # only on change: every message differs from the one before
        for prev, m in zip(got, got[1:]):
            self.assertNotEqual(prev, m)
        # the throttle: no two messages closer than the interval (receive times, so a little slack)
        conn = self.conn()
        # poses at the same place: no new message
        checks = conn.credits.checks
        for _ in range(4):
            self.pose(aid, 0, 0)
        quiet = c.drain(3 * self.INTERVAL)
        self.assertEqual(self.credits_msgs(quiet), [])
        self.assertGreater(conn.credits.checks, checks)
        # re-sent on hello
        c.send({"type": "hello", "protocol": 4, "format": self.MOD_FORMAT, "modVersion": "0.4.0"})
        m, before = c.until(lambda m: m["type"] == "credits", 10)
        self.assertEqual(m, last)
        self.assertEqual([x["type"] for x in before if x["type"] == "hello"], ["hello"])
        # the player 50 km east: only AWS under the near tiles once the far field there is in
        self.pose(aid, 50000, 0)
        # (300 s: the whole far field of a new place, built beside the gate's other test servers; it ran out at 120 s
        # in three parallel gates of 2026-11-08 and passed alone each time)
        _, moving = c.until(lambda m: m["type"] == "far_done", 300)
        self.pose(aid, 50000, 0)
        later = self.credits_msgs(moving + c.drain(3 * self.INTERVAL))
        self.assertTrue(later)
        self.assertEqual(later[-1]["ids"], ["img:usgs", "dem:aws-terrarium", "wx:open-meteo"])
        self.assertEqual(later[-1]["farIds"], ["img:eox2016", "dem:mapterhorn"])

    def test_throttle_in_session(self):
        """Many swaps and poses: at most one credits check per interval (server clock), the pokes in between folded into
        the scheduled check, and every message sent by a check: messages at least one interval apart."""
        # (by the throttle's own decisions, not by how many messages a stretch of wall time saw: under the gates'
        # SCHED_IDLE load the tiles of 3 s of poses were shown too late for a second message, gates 291 and 294)
        clock = self.server.credits.clock
        checks, pokes, sent, in_check = [], [], [], []
        poke, check, conn_send = credits.Tracker.poke, credits.Tracker.check, earthd.Connection.send

        def poke_w(tr, conn):
            pokes.append(tr.timer is not None or clock() - tr.last_check < self.INTERVAL)   # early: to be folded
            poke(tr, conn)

        def check_w(tr, conn):
            in_check.append(True)
            try:
                check(tr, conn)
            finally:
                in_check.pop()
            checks.append(tr.last_check)

        def send(conn, msg):
            if msg.get("type") == "credits":
                sent.append((clock(), bool(in_check)))
            conn_send(conn, msg)
        credits.Tracker.poke, credits.Tracker.check, earthd.Connection.send = poke_w, check_w, send
        self.addCleanup(setattr, credits.Tracker, "poke", poke)
        self.addCleanup(setattr, credits.Tracker, "check", check)
        self.addCleanup(setattr, earthd.Connection, "send", conn_send)
        c = self.c
        self.hello()
        aid = self.prepare_anchor(1, LAT, LON)["anchorId"]
        c.send({"type": "commit_anchor", "anchorId": aid})
        end = time.monotonic() + 120                # (a hang guard only)
        i = 0
        # 10 poses a second, the tiles swapping under the car, until the throttle has folded pokes into a few checks
        while i < 30 or not (len(checks) >= 4 and sum(pokes) >= 8 and sent):
            self.assertLess(time.monotonic(), end, (len(checks), sum(pokes), len(sent)))
            self.pose(aid, i * 60.0, 0, vx=600)
            c.drain(0.1)
            i += 1
        c.drain(3 * self.INTERVAL)
        self.assertTrue(all(by_check for _, by_check in sent), "credits sent outside a throttled check")
        gaps = [b - a for a, b in zip(checks, checks[1:])]
        self.assertGreaterEqual(min(gaps), self.INTERVAL * 0.95, gaps)
        gaps = [b - a for (a, _), (b, _) in zip(sent, sent[1:])]
        self.assertGreaterEqual(min(gaps, default=self.INTERVAL), self.INTERVAL * 0.95, gaps)


class DefaultServerTest(test_server.ServerHarness):
    """Without --credits (Server()'s default) a session never sends a credits message."""
    near_visual = "mesh"
    with_imagery = True
    cells = 64

    def test_no_credits(self):
        self.hello()
        aid = self.prepare_anchor(1, LAT, LON)["anchorId"]
        self.c.send({"type": "commit_anchor", "anchorId": aid})
        self.pose(aid, 0, 0)
        _, seen = self.c.until(lambda m: m["type"] == "far_done", 120)
        self.pose(aid, 0, 0)
        seen += self.c.drain(0.5)
        self.assertFalse([m for m in seen if m["type"] == "credits"])
        self.assertIsNone(self.conn().credits.msg)


class MapCreditsHelloTest(test_server.ServerHarness):
    """hello.imageryCredits (the world map's credits by area) come from the map's own chain (earthd.map_imagery), not the
    ground's: with the generated ground on the ground's chain is Sentinel-2 alone while the map draws the whole chain
    (Codex r1 finding 6 on #1613: the map showed regional photos and credited only Sentinel-2). hello.attribution (the
    ground's credit line) is unchanged."""
    near_visual = "mesh"
    with_imagery = True
    cells = 64

    def hello_msg(self):
        self.c.send({"type": "hello", "protocol": 4, "format": self.MOD_FORMAT, "modVersion": "0.4.0"})
        m, _ = self.c.until(lambda m: m["type"] == "hello", timeout=10)
        return m

    def setUp(self):
        super().setUp()
        # the generated ground's chain (genground.chain of the default chain: Sentinel-2 alone), as --ground generated
        # sets it (earthd main)
        self.server.imagery.close()
        self.server.imagery = test_server.FakeImagery(os.path.join(self.tmp.name, "cache", "imagery"),
                                                      chain=genground.chain(imagery.DEFAULT_CHAIN))

    def test_map_chain_credits(self):
        self.assertNotIn("flanders", [s_.name for s_ in self.server.imagery.chain])
        ground = self.server.imagery.credits_by_area()
        line = self.server.attribution()
        flanders = imagery.SOURCES["flanders"]
        self.assertNotIn(flanders.attribution, [c[0] for c in ground], "the ground's chain has no regional source")
        m = self.hello_msg()
        self.assertEqual(m["imageryCredits"], ground, "no map tiles: the ground's chain")
        net = netfetch.Fetcher(offline=True)
        mim = imagery.Imagery(os.path.join(self.tmp.name, "cache", "imagery"), ["flanders", "bngs2", "eox2016"],
                              fetcher=net)
        self.addCleanup(mim.close)
        self.server.map_tiles = types.SimpleNamespace(imagery=mim)
        m = self.hello_msg()
        got = {c[0]: c[1:] for c in m["imageryCredits"]}
        self.assertIn(flanders.attribution, got, "the map's regional source is credited")
        s_, w_, n_, e_ = flanders.bounds
        self.assertEqual(got[flanders.attribution], [w_, s_, e_, n_], "with its box")
        self.assertEqual(m["imageryCredits"], mim.credits_by_area())
        self.assertEqual(m["attribution"], line, "the ground's credit line unchanged")
        self.assertNotIn(flanders.attribution, m["attribution"])


if __name__ == "__main__":
    unittest.main()


class FeatureSourcesTest(unittest.TestCase):
    """Every source that built what is near the player, not only the tiles' imagery and elevation (the user,
    2026-10-18: "show all sources")."""

    def test_feature_ids(self):
        import types
        import geodesy

        class MD:
            def layer_provenance(self, key, layer):
                return {"roads": {"id": "overture:transportation", "datasets": [
                            {"dataset": "OpenStreetMap", "features": 9}, {"dataset": "TomTom", "features": 0}]},
                        "buildings": {"id": "overture:buildings", "datasets": [
                            {"dataset": "Microsoft ML Buildings", "features": 3}]},
                        "landcover": {"id": "esa-worldcover"}, "canopy": {"id": "meta-wri-chm"}}.get(layer)

        frame = geodesy.EnuFrame(39.2834, -76.5934)
        s = types.SimpleNamespace(anchors={1: types.SimpleNamespace(frame=frame)}, mapdata=MD(), surface=object(),
                                  veg=object(), airports=None)
        conn = types.SimpleNamespace(s=s, active=1, focus=(0.0, 0.0),
                                     roads=types.SimpleNamespace(aid=1, sent={(0, 0)}),
                                     veg=types.SimpleNamespace(aid=1, sent={(0, 0)}),
                                     sea_sent=(1, ([{"t": 1}], [])), gravity=types.SimpleNamespace(msg={"source": "egm2008"}))
        ids = credits.feature_ids(conn)
        self.assertTrue({"map:Overture", "map:OpenStreetMap", "map:Microsoft ML Buildings", "land:esa-worldcover",
                         "canopy:meta-wri-chm", "sea:noaa", "grav:egm2008"} <= ids, ids)
        self.assertNotIn("map:TomTom", ids)                 # (no features of it here)
        self.assertIn("Forest type: Copernicus Land Cover 100 m", credits.line(ids))
        # no road tiles shown yet: no map data credited; no trees shown: no canopy
        conn.roads.sent, conn.veg.sent = set(), set()
        ids = credits.feature_ids(conn)
        self.assertFalse({i for i in ids if i.startswith(("map:", "canopy:", "bridge:"))}, ids)
        self.assertIn("land:esa-worldcover", ids)

    def test_3dmr_model_near(self):
        # a 3dmr.eu model the cache knows within FEATURE_NEAR_M of the player, with road tiles shown: the library is
        # named ("3D models: 3D Model Repository (3dmr.eu)", the attribution its CC BY 4.0 models ask for); not with
        # the models off (BNE_3DMR=off), nor once the player is away from it
        import geodesy
        import threedmr
        from unittest import mock

        lat, lon = 48.85809, 2.29469
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "threedmr_cache"))
            with open(os.path.join(root, "threedmr_cache", "info_4.json"), "w") as f:
                json.dump({"id": 4, "lat": lat + 0.005, "lon": lon, "title": "Eiffel Tower", "desc": ""}, f)
            s = types.SimpleNamespace(anchors={1: types.SimpleNamespace(frame=geodesy.EnuFrame(lat, lon))},
                                      mapdata=object(), surface=None, veg=None, airports=None, root=root)
            conn = types.SimpleNamespace(s=s, active=1, focus=(0.0, 0.0), roads=types.SimpleNamespace(aid=1, sent={1}),
                                         veg=None, sea_sent=None, gravity=None)
            with mock.patch("threedmr._urllib_fetch", side_effect=AssertionError("no request")), \
                    mock.patch.object(threedmr, "position_override", return_value=None):
                self.assertIn("model:3dmr", credits.feature_ids(conn))
                self.assertEqual(credits.line({"model:3dmr"}), "3D models: 3D Model Repository (3dmr.eu)")
                with mock.patch.dict(os.environ, {"BNE_3DMR": "off"}):
                    self.assertNotIn("model:3dmr", credits.feature_ids(conn))
                conn.focus = (0.0, -5000.0)
                self.assertNotIn("model:3dmr", credits.feature_ids(conn))
        text = (Path(__file__).resolve().parents[2] / "CREDITS.md").read_text()
        self.assertIn(f'"3D models: {credits.full_label("model:3dmr")}"', text)

    def test_position_index_tracks_add_remove_and_incomplete_files(self):
        import threedmr
        from unittest import mock

        with tempfile.TemporaryDirectory() as root, mock.patch.object(threedmr, "enabled", return_value=True):
            folder = Path(root, "threedmr_cache")
            folder.mkdir()
            p = folder / "info_56789.json"

            # Reproduce a filesystem tick shared by several directory and file changes.
            stamp = folder.stat().st_mtime_ns

            def write_info(text):
                p.write_text(text)
                os.utime(p, ns=(stamp, stamp))
                os.utime(folder, ns=(stamp, stamp))

            def locate(path, cache, model_id):
                return tuple(json.loads(Path(path).read_text()))

            with mock.patch.object(threedmr, "_credit_position", side_effect=locate) as resolve:
                self.assertFalse(threedmr.credited_near(39, -76, 50, root))
                write_info("[")
                self.assertFalse(threedmr.credited_near(39, -76, 50, root))
                write_info("[39, -76]")
                self.assertTrue(threedmr.credited_near(39, -76, 0, root))
                n = resolve.call_count
                self.assertFalse(threedmr.credited_near(41, -76, 50, root))
                self.assertEqual(resolve.call_count, n)
                (folder / "info_56790.json").write_text("[42, -76]")
                os.utime(folder, ns=(stamp, stamp))
                self.assertTrue(threedmr.credited_near(42, -76, 0, root))
                self.assertEqual(resolve.call_count, n + 1)
                write_info("[41, -76]")
                self.assertFalse(threedmr.credited_near(39, -76, 0, root))
                self.assertTrue(threedmr.credited_near(41, -76, 0, root))
                self.assertEqual(resolve.call_count, n + 2)
                write_info("[")
                self.assertFalse(threedmr.credited_near(41, -76, 0, root))
                write_info("[39, -76]")
                self.assertTrue(threedmr.credited_near(39, -76, 0, root))
                p.unlink()
                os.utime(folder, ns=(stamp, stamp))
                self.assertFalse(threedmr.credited_near(39, -76, 50, root))
                self.assertTrue(threedmr.credited_near(42, -76, 0, root))

    def test_hong_kong_lamps_near(self):
        # the Highways Department's lamp records on disk within FEATURE_NEAR_M of the player (an empty cell is none), with
        # road tiles shown: the department is named, as CREDITS.md words it; never a download
        import geodesy
        import hklamps
        import mapcells
        import numpy as np
        from unittest import mock

        lat, lon = 22.3000, 114.1700
        with tempfile.TemporaryDirectory() as root:
            key = mapcells.cells_for_bbox(lat, lon, lat, lon)[0]
            md = types.SimpleNamespace(cache_dir=root, hklamps=hklamps.Source(root, None))
            s = types.SimpleNamespace(anchors={1: types.SimpleNamespace(frame=geodesy.EnuFrame(lat, lon))},
                                      mapdata=md, surface=None, veg=None, airports=None)
            conn = types.SimpleNamespace(s=s, active=1, focus=(0.0, 0.0), roads=types.SimpleNamespace(aid=1, sent={1}),
                                         veg=None, sea_sent=None, gravity=None)
            self.assertNotIn("lamps:hk", credits.feature_ids(conn))
            path = md.hklamps.path(key)
            os.makedirs(os.path.dirname(path))
            np.savez_compressed(path, empty=np.zeros(0))
            self.assertNotIn("lamps:hk", credits.feature_ids(conn))
            lon_s = lon + np.arange(30) * 1e-4
            np.savez_compressed(path, lon=lon_s, lat=np.full(30, lat), no=np.array([f"AA{k:04d}" for k in range(30)]))
            self.assertIn("lamps:hk", credits.feature_ids(conn))
            self.assertEqual(credits.line({"lamps:hk"}), "Street lamps: HK Gov HyD (DATA.GOV.HK, CSDI)")
            with mock.patch.object(hklamps, "ON", False):
                self.assertNotIn("lamps:hk", credits.feature_ids(conn))
        text = (Path(__file__).resolve().parents[2] / "CREDITS.md").read_text()
        self.assertIn(f'"{credits.line({"lamps:hk"})}"', text)
        self.assertIn(credits.full_label("lamps:hk"), text)

    def test_leaf_off_share_is_no_source(self):
        ids = credits.tile_sources(None, (0, 0, 1, 1), None, None, {"usgs": 5, "leafon": 5})
        self.assertEqual(ids, frozenset({"img:usgs"}))

    def test_short_names_ascii(self):
        for text in credits.SHORT.values():
            self.assertTrue(text.isascii(), text)
