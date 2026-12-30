"""Data credits for what is around the player (docs/DEVTOOLS.md "Data credits overlay").

The mod draws a small line of text in a screen corner naming the sources that built the world the
player sees right now (CC BY and similar licences ask for visible attribution). The server knows
them per tile:

  - imagery: the sources whose texels a tile's texture took (Imagery.render's per-source counts;
    "none" = the fallback colour and "deshadow" = a relit share are not sources; "colormatch" =
    texels whose colours the seam feather corrected names its S2 references, as hello.attribution
    does with --colormatch s2). Capture dates
    are not in the tiles (USGS ImageryOnly carries none; EOX's year is the layer's own, part of
    its credit);
  - elevation: the provider of every DEM tile under the tile's footprint at its DEM zoom
    (dem.Dem.served: Mapterhorn or the AWS Terrain Tiles fallback). Mapterhorn's underlying
    dataset (USGS 3DEP, swissALTI3D, ...) is not in the tiles it serves, so the credit names
    Mapterhorn with its attribution page;
  - weather: Open-Meteo once a weather message went to the mod (weather.CREDIT).

Credits.message() splits the shown tiles (the connection's `shown`, previous anchors' tiles
included) into those within NEAR_M of the player and the rest (a source already near stays near
while one of its tiles is within NEAR_M + NEAR_HYST_M: a player rocking across the radius does not
flip it every check), and builds the 'credits' message, once some tile's sources are known (the
weather alone would replace the mod's full attribution line with one name):
`near` (the line the overlay shows first), `far` (the sources only the far field uses, short),
`ids` / `farIds` (source ids, for tests and tools). Tracker sends it only when it changed, after
at most one check per INTERVAL_S (pokes from poses and swaps), and again on a hello.

Off unless the server has a Credits object (earthd --credits on, the command line's default;
Server() has none, so the golden message streams of test_cli_default / test_v131_default are
unchanged).
"""
import logging
import math
import time

import numpy as np
import fast
import dnp

import colormatch as colormatchmod
import dem as demmod
import polardem
import weather as weathermod

log = logging.getLogger("earthd.credits")

VERSION = 1
NEAR_M = 2000.0                 # m from the player: tiles this close are "near"
NEAR_HYST_M = 200.0             # ... and a near source stays near until its tiles are this much further
INTERVAL_S = 1.0                # at most one check (and so one message) per second
MAX_DEM_KEYS = 64               # DEM tiles looked up per far tile (a footprint needs 1-4)

# Overlay wording per source id, word for word the attribution CREDITS.md lists (test_credits checks
# it): EOX's is their prescribed attribution (docs/research/2026-10-10-rate-limits.md, imagery.SOURCES
# without the licence name); the others as in imagery.SOURCES / earthd.ELEVATION_CREDIT. The full
# credits stay in hello.attribution (the settings page) and CREDITS.md.
IMAGERY = {
    "md6in": "State of Maryland, MD iMAP / DoIT",
    "naipusda": "USDA NAIP",
    "naip": "USDA NAIP via USGS The National Map; Map services and data available from U.S. Geological Survey, National Geospatial Program",
    "usgs": "USGS The National Map; Map services and data available from U.S. Geological Survey, National Geospatial Program",       # (USGS's requested credit line)
    "eox2016": "EOxCloudless https://cloudless.eox.at by EOX IT Services GmbH "
               "(Contains modified Copernicus Sentinel data 2016 & 2017)",
}
IMAGERY.update({n: v[1] for n, v in __import__("imagery_regional").REGIONAL.items()})   # their own wording
IMAGERY["bcortho"] = __import__("bcortho").ATTRIBUTION
IMAGERY["nzortho"] = __import__("nzortho").ATTRIBUTION
# (the project's own tile host, cdn.py: ESA WorldCover's Sentinel-2 composite, CC BY 4.0's required notice)
IMAGERY["bngs2"] = "Contains modified Copernicus Sentinel data 2021 (ESA WorldCover Sentinel-2 composite, CC BY 4.0)"
IMAGERY["bngaer"] = "BeamNG.Earth aerial packs: USDA NAIP (public domain) and open national orthophotos"
ELEVATION = {
    demmod.MAPTERHORN["name"]: "Mapterhorn (https://mapterhorn.com/attribution)",     # (z0-12 from the project's tile host: still Mapterhorn's)
    demmod.AWS["name"]: "AWS Terrain Tiles / Mapzen",
    "lidarbc": "Contains information licensed under the Open Government Licence - British Columbia (LidarBC)",
    "hrdem": "Contains information licensed under the Open Government Licence - Canada "
             "(Natural Resources Canada, HRDEM - CanElevation Series)",
    "hkdtm": "2020 LiDAR terrain model of the Civil Engineering and Development Department, (c) Government of the Hong "
             "Kong SAR, from DATA.GOV.HK and the CSDI Portal, data changed",
    "o3i": "open3dEarth terrain files",      # (their own sources: o3iground._credit, when a run uses some)
    polardem.SOURCE: "Produced using Copernicus WorldDEM-30 (c) DLR e.V. 2010-2014 and (c) Airbus Defence and Space GmbH "
                     "2014-2018 provided under COPERNICUS by the European Union and ESA; all rights reserved",
}
WEATHER_ID = "wx:open-meteo"
IMS_ID = "wx:noaa-ims"

# The overlay's short names (the user, 2026-10-18: "trim down the amount of text we use to credit a single source").
# The full wordings above stay the attribution of record: hello.attribution (the settings page) and CREDITS.md.
SHORT = {
    "img:md6in": "MD iMAP", "img:naipusda": "USDA NAIP", "img:naip": "USDA NAIP", "img:usgs": "USGS",
    "img:eox2016": "EOX Sentinel-2 cloudless 2016 (Copernicus)",
    "img:ct2023": "CT ECO", "img:ma2025": "MassGIS", "img:dc2025": "DC OCTO", "img:indiana": "Indiana IGIO",
    "img:ohio": "Ohio OGRIP", "img:ncarolina": "NC OneMap", "img:penn": "PEMA / PASDA", "img:virginia": "VGIN",
    "img:newyork": "NYS ITS", "img:newjersey": "NJ OGIS", "img:delaware": "Delaware FirstMap", "img:vermont": "VCGI",
    "img:swiss": "swisstopo", "img:france": "IGN France", "img:spain": "PNOA IGN Spain", "img:netherlands": "PDOK",
    "img:luxembourg": "geoportail.lu", "img:austria": "basemap.at", "img:it_bolzano": "Consorzio dei Comuni (South Tyrol)",
    "img:it_pcn": "Geoportale Nazionale", "img:czechia": "CUZK", "img:estonia": "Maa-amet",
    "img:flanders": "Digitaal Vlaanderen", "img:de_bayern": "LDBV Bayern", "img:de_nrw": "Geobasis NRW",
    "img:de_bw": "LGL BW", "img:de_nds": "LGLN", "img:de_berlin": "Geoportal Berlin", "img:de_hessen": "HVBG Hessen",
    "img:de_hamburg": "LGV Hamburg", "img:de_bremen": "GeoInformation Bremen", "img:de_sh": "GeoBasis-DE/LVermGeo SH",
    "img:de_mv": "GeoBasis-DE/M-V", "img:de_bb": "GeoBasis-DE/LGB", "img:de_st": "GeoBasis-DE/LVermGeo ST",
    "img:de_sn": "GeoSN", "img:de_th": "GDI-Th", "img:de_saarland": "GeoBasis DE/LVGL-SL",
    "img:de_rp": "GeoBasis-DE/LVermGeoRP",
    "img:japan": "GSI Japan", "img:hongkong": "LandsD Hong Kong",
    "img:au_nsw": "Spatial Services NSW", "img:au_tas": "theLIST Tasmania",
    "img:ontario": "Ontario GEO", "img:bcortho": "LidarBC photos", "img:nzortho": "LINZ aerial photos",
    "img:bngs2": "ESA WorldCover Sentinel-2 2021 (Copernicus)",
    f"dem:{demmod.MAPTERHORN['name']}": "Mapterhorn", f"dem:{demmod.AWS['name']}": "AWS Terrain Tiles / Mapzen",
    f"dem:{polardem.SOURCE}": "Copernicus DEM (DLR, Airbus)",
    "dem:hrdem": "NRCan HRDEM (OGL-Canada)", "dem:lidarbc": "LidarBC (OGL-BC)",
    "dem:hkdtm": "HK Gov CEDD LiDAR (DATA.GOV.HK, CSDI)", "dem:o3i": "open3dEarth terrain files",
    WEATHER_ID: "Open-Meteo",
    IMS_ID: "NOAA IMS",
}
# Every other source that built what is near the player (the user, 2026-10-18: "show all sources", not only those
# that ask for credit): the map data's datasets (the cells' provenance), land cover, canopy, sea depth, bridge types,
# airports, gravity. id -> short name.
FEATURES = {
    "map:Overture": "Overture Maps", "map:OpenStreetMap": "OpenStreetMap", "map:Microsoft ML Buildings": "Microsoft",
    "map:LINZ": "LINZ (Land Information New Zealand)", "map:TomTom": "TomTom", "map:Esri Community Maps": "Esri", "map:Google Open Buildings": "Google",
    "map:USGS Lidar": "USGS Lidar", "map:doi:10.5281/zenodo.8174931": "Shi et al. (East Asia buildings)",
    "land:esa-worldcover": "ESA WorldCover", "canopy:meta-wri-chm": "Meta & WRI",
    "canopy:lidarbc-chm": "LidarBC (OGL-BC)",
    "sea:noaa": "NOAA NCEI", "bridge:nbi": "FHWA NBI", "bridge:wikidata": "Wikidata",
    "model:3dmr": "3D Model Repository (3dmr.eu)",
    "roof:lod2-de": "German states' LoD2 roofs (GeoBasis-DE)",
    "roof:lod2-ch": "swisstopo (swissBUILDINGS3D)",
    "roof:lod2-ee": "Estonian Land and Spatial Development Board",
    "roof:lod2-wien": "Stadt Wien (data.wien.gv.at)",
    "roof:lidar-nz": "LINZ and councils (lidar, aerial photos, building outlines)",
    "roof:3dbag": "3DBAG (tudelft3d, 3DGI)",
    "bld:bdtopo-fr": "IGN BD TOPO",
    "veg:haie-fr": "IGN BD TOPO", "veg:rpg-fr": "IGN RPG",
    "bld:landsd-hk": "HK Gov LandsD (CSDI)",
    "bld:nyc-3d": "NYC 3-D Building Model (OTI)",
    "bld:spain-es": "IGN Spain (es-atlas)",
    "roadz:hk": "HK Gov TD and CEDD (DATA.GOV.HK, CSDI)",
    "lamps:hk": "HK Gov HyD (DATA.GOV.HK, CSDI)",
    "air:ourairports": "OurAirports", "grav:egm2008": "NGA EGM2008", "climate:beck-kg": "Beck et al. (Koppen-Geiger)",
    # (PR #1545's species maps. The canopy uses the forest type map.)
    "eco:resolve": "RESOLVE (Dinerstein et al. 2017)",
    "genus:forestpaths": "ForestPaths European Tree Genus Map",
    "leaf:lc100": "Copernicus Land Cover 100 m",
    # (winterpacks.py: the winter looks' packs; the consumer names them where it used them)
    "land:esa-cci-lc": "ESA Land Cover CCI", "land:jrc-gsw": "EC JRC/Google (Global Surface Water)",
}
# Full attributions for sources with specific credit wording (hello.attribution / CREDITS.md).
LONG = {
    # (a modified product: the forest types counted into two shares; the LC100 manual's wording for that)
    "leaf:lc100": "Contains modified Copernicus Service information 2020 (Copernicus Global Land Service Land Cover "
                  "100 m, collection 3, epoch 2019, Forest Type layer; Buchhorn et al., doi:10.5281/zenodo.3939050)",
    "eco:resolve": "Ecoregions: Dinerstein, E., et al. An Ecoregion-Based Approach to Protecting Half the Terrestrial "
                   "Realm. BioScience 67(6), 534-545 (2017), CC BY 4.0, rasterized",
    "genus:forestpaths": "Tree genera: De Keersmaecker, W., et al. (2025). European Tree Genus Map 2020 (Early Access "
                         "Release). Zenodo. https://doi.org/10.5281/zenodo.13341104, CC BY 4.0, counted per 0.05 degrees",
    "lamps:hk": "Street lamp positions in Hong Kong: Lamp Post Location Data of the Highways Department, (c) Government "
                "of the Hong Kong SAR, from DATA.GOV.HK and the CSDI Portal, data changed",
    IMS_ID: "U.S. National Ice Center. 2008. IMS Daily Northern Hemisphere Snow and Ice Analysis "
            "(G02156, Version 1). NSIDC. DOI 10.7265/N52R3PMC. Subset: daily 1 km snow cover.",
    "roadz:hk": "Road and bridge heights in Hong Kong: Road Network of the Transport Department and 2020 LiDAR of the "
                "Civil Engineering and Development Department, (c) Government of the Hong Kong SAR, from DATA.GOV.HK "
                "and the CSDI Portal, data changed",
    "roof:3dbag": "Roof shapes and heights in the Netherlands: \u00a9 3DBAG by tudelft3d and 3DGI (CC BY 4.0), "
                  "data changed",
    "bld:bdtopo-fr": "Buildings the map lacks, building heights, storeys, materials and use: IGN, BD TOPO (Licence "
                     "Ouverte / Etalab 2.0), data changed",
    "veg:haie-fr": "Hedgerows in France: IGN, BD TOPO (Licence Ouverte / Etalab 2.0), data changed",
    "veg:rpg-fr": "Vineyards, olive groves and orchards in France: IGN / ASP, Registre Parcellaire Graphique 2024 "
                  "(Licence Ouverte / Etalab 2.0), data changed",
    "bld:landsd-hk": "Building heights and storeys in Hong Kong: Building layer of the Lands Department, (c) "
                     "Government of the Hong Kong SAR, from the CSDI Portal, data changed",
    "bld:nyc-3d": "NYC Office of Technology and Innovation, 3-D Building Model (2014); NYC Building Footprints",
    "bld:spain-es": "Building styles in Spain by province: (c) Instituto Geografico Nacional (CC BY 4.0, as TopoJSON by "
                    "es-atlas), data changed",
    "roof:lod2-de": "Roof shapes and heights: changed data from the German states' LoD2 building models: "
                    "Datenquelle: LGL, www.lgl-bw.de, dl-de/by-2-0; Bayerische Vermessungsverwaltung - "
                    "www.geodaten.bayern.de (CC BY 4.0); Geoportal Berlin (dl-de/zero-2.0); GeoBasis-DE / LGB "
                    "(dl-de/by-2-0); Landesamt GeoInformation Bremen (CC BY 4.0); Freie und Hansestadt Hamburg, LGV "
                    "(dl-de/by-2-0); HVBG Hessen (dl-de/by-2-0); (c) GeoBasis-DE/LGLN (CC BY 4.0); (c) GeoBasis-DE/M-V "
                    "(CC BY 4.0); Geobasis NRW (dl-de/zero-2.0); (c) GeoBasis-DE / LVermGeoRP, dl-de/by-2-0, "
                    "www.lvermgeo.rlp.de; Landesamt fur Geobasisinformation Sachsen (GeoSN), dl-de/by-2-0; "
                    "(c) GeoBasis-DE / LVermGeo ST (dl-de/by-2-0); data changed",
    "roof:lod2-ch": "Roof shapes and heights in Switzerland and Liechtenstein: © swisstopo, swissBUILDINGS3D 3.0 "
                    "Beta (open use, source required); roof shapes read from the models' faces, data changed",
    "roof:lod2-ee": "Building 3D model data: Republic of Estonia Land and Spatial Development Board 2026 (open data "
                    "licence, https://geoportaal.maaruum.ee/opendata-licence); roof shapes read from the models' "
                    "faces, data changed",
    "land:esa-cci-lc": "Evergreen share of the trees: ESA Land Cover CCI project team; Defourny, P. (2019): ESA Land "
                       "Cover Climate Change Initiative (Land_Cover_cci): Global Land Cover Maps, Version 2.0.7. "
                       "Centre for Environmental Data Analysis; with thanks to the ESA Climate Change Initiative and "
                       "the Land Cover CCI project, data changed",
    "land:jrc-gsw": "Water share: Source: EC JRC/Google. Pekel, J.-F., Cottam, A., Gorelick, N., Belward, A. S. (2016): "
                    "High-resolution mapping of global surface water and its long-term changes. Nature 540, 418-422 "
                    "(Copernicus Programme), data changed",
    "map:LINZ": "Farm fences and shelter belts in New Zealand: Source: Land Information New Zealand (LINZ), Topo50 "
                "(CC BY 4.0), data changed",
    "roof:lod2-wien": "Roof shapes and heights in Vienna: Datenquelle: Stadt Wien - data.wien.gv.at (Generalisiertes "
                      "Dachmodell LOD2.1, CC BY 4.0), data changed",
    "roof:lidar-nz": "Roof shapes, heights and colours in New Zealand: LiDAR 1m DSM and DEM, aerial photos and NZ Building "
                     "Outlines, Toit\u016b Te Whenua Land Information New Zealand and the councils that commissioned the "
                     "surveys (CC BY 4.0, https://creativecommons.org/licenses/by/4.0/), measured from the surface models, "
                     "data changed",
}
SHORT.update(FEATURES)
# Both canopy sources include the Meta/WRI credit. Show the forest type alongside it once.
SHORT["canopy:meta-wri-chm"] += (" (Forest type: " + FEATURES["leaf:lc100"] + "; Ecoregions: " + FEATURES["eco:resolve"]
                                 + "; Tree genera: " + FEATURES["genus:forestpaths"] + ")")
GROUPS = [("img", "Imagery", "Far imagery"), ("dem", "Elevation", "Far elevation"), ("map", "Map", "Far map"),
          ("land", "Land cover", "Far land cover"), ("canopy", "Trees", "Far trees"),
          ("veg", "Hedges and fields", "Far hedges and fields"), ("sea", "Sea depth", "Far sea"),
          ("bridge", "Bridges", "Far bridges"), ("model", "3D models", "Far 3D models"),
          ("roof", "Roofs", "Far roofs"), ("bld", "Buildings", "Far buildings"),
          ("roadz", "Road heights", "Far road heights"),
          ("lamps", "Street lamps", "Far street lamps"),
          ("air", "Airports", "Far airports"), ("wx", "Weather", "Far weather"),
          ("grav", "Gravity", "Far gravity"), ("climate", "Climate", "Far climate")]
# Display order of the ids (unknown ones follow, by name)
ORDER = ([f"img:{n}" for n in IMAGERY] + [f"dem:{n}" for n in ELEVATION] + list(FEATURES) + [WEATHER_ID, IMS_ID])


# Imagery.render's counts that are no source: the fallback colour, the relit and colour-matched shares, the leaf-off
# imagery's share (a count of other sources' texels; it showed as "leafon" in the overlay, 2026-10-18)
NOT_SOURCES = ("none", "polar", "deshadow", "colormatch", "leafon")


_native = fast.native(557, "data credits")
ordered = _native.credit_ordered
line = _native.credit_line
feature_ids = _native.credit_features


def full_label(i):
    """The source's full attribution wording (CREDITS.md)."""
    kind, _, name = i.partition(":")
    if kind == "img":
        return IMAGERY.get(name, name)
    if kind == "dem":
        return ELEVATION.get(name, name)
    if i == WEATHER_ID:
        return weathermod.CREDIT
    return LONG.get(i) or FEATURES.get(i, name)


def label(i):
    """The overlay's short name of a source id."""
    return SHORT.get(i) or full_label(i)


def dem_keys(frame, bbox, zoom):
    """The (z, x, y) DEM tiles (dem.TILE px Web-Mercator grid) under an ENU footprint of `frame`,
    from a 3 x 3 grid of points on it (the footprint's edges bow on large tiles); at most
    MAX_DEM_KEYS, none beyond the Mercator limit."""
    x0, y0, x1, y1 = bbox
    E, N = np.meshgrid(np.linspace(x0, x1, 3), np.linspace(y0, y1, 3))
    lat, lon, _ = frame.enu_to_geodetic(E, N, 0.0)
    lat, lon = np.ravel(lat), np.ravel(lon)
    if np.abs(lat).max() > demmod.MAX_LAT:
        return []
    n = 2 ** zoom
    fx = (lon / 360.0 + 0.5) * n
    fx = fx - n * np.round((fx - fx[0]) / n)                # unwrap across the antimeridian
    fy = (0.5 - dnp.arcsinh(dnp.tan(np.radians(lat))) / (2 * np.pi)) * n
    tx0, tx1 = int(math.floor(fx.min())), int(math.floor(fx.max()))
    ty0, ty1 = max(0, int(math.floor(fy.min()))), min(n - 1, int(math.floor(fy.max())))
    if (tx1 - tx0 + 1) * (ty1 - ty0 + 1) > MAX_DEM_KEYS:
        return []
    return [(zoom, tx % n, ty) for ty in range(ty0, ty1 + 1) for tx in range(tx0, tx1 + 1)]


def tile_sources(frame, bbox, dem, zoom, used):
    """Source ids of one built tile: 'img:<source>' for every imagery source with texels in
    `used` (Imagery.render's counts; None = no imagery), 'dem:<provider>' for every DEM tile
    under the footprint at `zoom` whose provider the Dem recorded (dem.served; a DEM without it,
    e.g. a test's synthetic one, gives none)."""
    used = used or {}
    ids = {f"img:{name}" for name, n in used.items() if name not in NOT_SOURCES and n > 0}
    if used.get("colormatch", 0) > 0:       # --colormatch: the S2 layers the correction came from
        ids |= {f"img:{name}" for name in colormatchmod.REFS}
    import o3iground
    served = getattr(dem, "served", None)
    if served is not None and zoom is not None:
        for k in dem_keys(frame, bbox, zoom):
            p = served.get(k)
            if p:
                ids.add(f"dem:{p}")
            if k in getattr(dem, "hrdem_served", ()):
                ids.add("dem:hrdem")
            if k in getattr(dem, "lidarbc_served", ()):
                ids.add("dem:lidarbc")
            if k in getattr(dem, "hkdtm_served", ()):
                ids.add("dem:hkdtm")
            if o3iground.meets(k):
                ids.add("dem:o3i")
    if callable(getattr(dem, "polar", None)) and polar_covered(frame, bbox, dem.polar()):
        ids.add(f"dem:{polardem.SOURCE}")
    return frozenset(ids)


def polar_covered(frame, bbox, polar):
    """Whether an ENU footprint of `frame` reaches past the Web-Mercator limit onto a polar DEM file (Antarctica;
    the Arctic Ocean has none), from a 5 x 5 grid of points on it."""
    x0, y0, x1, y1 = bbox
    E, N = np.meshgrid(np.linspace(x0, x1, 5), np.linspace(y0, y1, 5))
    lat, lon, _ = frame.enu_to_geodetic(E, N, 0.0)
    cap = np.abs(lat) > demmod.MAX_LAT
    if not cap.any():
        return False
    try:
        return polar.covers(lat[cap], lon[cap])
    except (OSError, ValueError):
        return False


class Credits:
    """The server's credits setting (earthd --credits on): the near radius and its hysteresis, the
    throttle and the clock (injectable for tests)."""

    def __init__(self, near_m=NEAR_M, interval=INTERVAL_S, clock=time.monotonic, hyst_m=NEAR_HYST_M):
        self.near_m, self.interval, self.clock, self.hyst_m = near_m, interval, clock, hyst_m

    def message(self, conn, near_before=()):
        """The 'credits' message for a connection's shown tiles around its player, or None before
        anything is known (no anchor, no tile built; built tiles without sources, the polar ice, still send
        one). near_before: the ids near in the
        last message (they stay near within the hysteresis band)."""
        return _native.credit_message(conn, self.near_m, self.hyst_m, near_before)


class Tracker:
    """Per connection: the last credits message sent (re-sent on hello) and the throttle (one
    check per Credits.interval; a poke during the wait is folded into the scheduled check)."""

    def __init__(self):
        self.msg = None
        self.last_check = -math.inf
        self.timer = None
        self.checks = 0

    def poke(self, conn):
        """Something the credits depend on may have changed (a pose, a swap): check once the
        interval since the last check has passed."""
        _native.credit_poke(self, conn)

    def check(self, conn):
        _native.credit_check(self, conn)

    def close(self):
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
