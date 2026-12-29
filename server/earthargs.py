"""earthd's command line: its one option table (build_parser), shared by earthd.main and both supervisors (launcher.py,
start.py: launcher.server_command), so the folder a start serves, its port and whether earthd takes its options at all
come from the same parser earthd runs (tq259 round 7, design review r259g F5: a shadow table of names and arities took
"--port bad --user-dir B", which earthd refuses).

Light: the standard library only. The option table's data (choices, defaults, the converters of --imagery and
--cache-cap) is a Spec: earthd passes its own modules' values (earthd.parser_spec), the supervisors LIGHT, copies of
them that test_earthargs compares with earthd's on every run; the converters below are earthd's own, moved here."""
import argparse
import os
import sys
from types import SimpleNamespace


def parse_tex_px(text):
    """--tex-near / --tex-far: a power of two from 16 to 2048 (render() maps the texture in
    MESH_CELLS equal cells, and the DXT1 mip chain halves it down to 1 x 1)."""
    px = int(text)
    if px < 16 or px > 2048 or px & (px - 1):
        raise argparse.ArgumentTypeError("texture size must be a power of two from 16 to 2048")
    return px


def parse_tex_list(text):
    """--tex: texture px per level from the finest, the last value repeating: '256,256,256,512'."""
    return tuple(parse_tex_px(v) for v in text.split(","))


def parse_radii(text):
    """'150,400' -> (150.0, 400.0): the radii of the exact level and the next one (32 cells: L-2,
    L-1; 64 cells: L-1, L0)."""
    r2, r1 = (float(v) for v in text.split(","))
    if not 0 <= r2 <= r1:
        raise argparse.ArgumentTypeError("need 0 <= exact-level radius <= next-level radius")
    return r2, r1


# The supervisors' copies of earthd's values (test_earthargs: equal to earthd.parser_spec()'s, or the test fails)
IMAGERY_SOURCES = (
    'usgs', 'eox2016', 'naip', 'naipusda', 'md6in', 'bngs2', 'bngs2fine', 'bngaer', 'ct2023', 'ma2025',
    'dc2025', 'indiana', 'ohio', 'ncarolina', 'penn', 'virginia', 'newyork', 'newjersey', 'delaware', 'vermont',
    'swiss', 'france', 'pt_dgt2021', 'pt_dgt2018', 'spain', 'netherlands', 'luxembourg', 'austria',
    'it_bolzano', 'it_pcn', 'poland', 'czechia', 'estonia', 'flanders', 'de_bayern', 'de_nrw', 'de_bw',
    'de_hamburg', 'de_bremen', 'de_nds', 'de_berlin', 'de_hessen', 'de_sh', 'de_mv', 'de_bb', 'de_st', 'de_sn',
    'de_th', 'de_saarland', 'de_rp', 'japan', 'hongkong', 'au_nsw', 'au_tas', 'ontario', 'bcortho', 'nzortho')
IMAGERY_RETIRED = ("eox2023",)
MAX_CAP_GB = 1e6            # cache.MAX_CAP_GB


def light_parse_chain(text):
    """imagery.parse_chain over IMAGERY_SOURCES (no imagery import)."""
    if text.strip().lower() == "off":
        return None
    chain = tuple(s.strip().lower() for s in text.split(",") if s.strip() and s.strip().lower() not in IMAGERY_RETIRED)
    bad = [s for s in chain if s not in IMAGERY_SOURCES]
    if bad or not chain:
        raise ValueError(f"unknown imagery source(s) {bad or text!r}; choose from {', '.join(IMAGERY_SOURCES)} or off")
    return chain


def light_parse_cache_cap(text):
    """earthd.parse_cache_cap with cache.cap_bytes' range check (no cache import)."""
    try:
        gb = float(text)
        if not 0 <= gb <= MAX_CAP_GB:
            raise ValueError(f"cache cap {gb!r} GB: a number from 0 to {MAX_CAP_GB:g} (0 = unlimited)")
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None
    return float(text)


LIGHT = SimpleNamespace(
    block_sizes=(1024, 2048), colormatch_modes=("off", "s2"), deshadow_modes=("off", "lambert", "full"),
    cell_counts=(32, 64), far_formats=("cdae", "dae"), near_visuals=("mesh", "terrain", "detail"),
    detail_ring_m=128.0, hysteresis=0.25, radius=80000.0, sse_tau_px=0.0, default_chain=None, nice=10,
    cli_duty=0.25, retex_rate=8.0, road_processes=2, route_ahead_max_m=3000.0, cache_dir=None, status_interval=0.0,
    tex_far=256, tex_near=256, workers=3, default_cap_gb=20.0, mesh_layout=("mesh", "detail"), terrain_block=2048,
    parse_chain=light_parse_chain, parse_cache_cap=light_parse_cache_cap)
# (default_chain and cache_dir: earthd's depend on its environment and the settings page; a supervisor's parse never
# uses either default, and argparse converts only string defaults)


UPLOADS_ENV = "BNGEARTH_UPLOADS"     # "on"/"off": earthd's reports_allowed for this start, published before any worker


def reports_allowed(telemetry, offline, env):
    """earthd's rule for whether a server sends anything to the project's servers at all (usage reports, on-demand
    aerial build requests): --telemetry on, not --offline, no CI, BNE_TELEMETRY not off in env (its environment). The
    welcome page's choice still gates every report. One copy for earthd (telemetry_on, UPLOADS_ENV), its workers
    (aerialpacks.consent reads UPLOADS_ENV) and the supervisors' Telemetry line (tq259 round 8, Codex r259j #8)."""
    return telemetry == "on" and not offline and not env.get("CI") \
        and env.get("BNE_TELEMETRY", "on").lower() not in ("off", "0", "false", "no")


def layout_problem(args, spec):
    """earthd's refusal text for options the terrain layout cannot take (--cells 64, a --block other than its frozen
    one, --horizon without --near-visual mesh/detail), else None. Pure, on earthd's parsed options raw (None = not
    given) or resolved (earthd.resolve_*: terrain mode resolves to 32 cells, its block, no horizon), so earthd.run and
    the supervisors' parse (launcher.server_profile) refuse the same commands with the same text before anything is
    fetched, cleared or installed (tq259 round 8, Codex r259j #3)."""
    if args.near_visual in spec.mesh_layout:
        return None
    if args.cells is not None and args.cells != 32:
        return "--cells 64 needs --near-visual mesh (terrain mode is frozen at the v1.3.1 layout)"
    if args.block is not None and args.block != spec.terrain_block:
        return f"--block {args.block} needs --near-visual mesh (terrain mode is frozen at its layout)"
    if args.horizon:
        return "--horizon needs --near-visual mesh (terrain mode is frozen at the v1.3.1 layout)"
    return None


def build_parser(spec, home=None, parser_class=argparse.ArgumentParser):
    """earthd's ArgumentParser over spec (earthd.parser_spec() or LIGHT)."""
    home = os.path.expanduser("~") if home is None else home
    ap = parser_class(description="BeamNG.Earth companion server")
    ap.add_argument("--port", type=int, default=47613, help="TCP port on 127.0.0.1 (0 = any free port)")
    ap.add_argument("--user-dir", default=(os.path.join(os.environ.get("LOCALAPPDATA", home), "BeamNG", "BeamNG.drive",
                                                     "current") if sys.platform == "win32"
                                        else os.path.join(home, ".local/share/BeamNG/BeamNG.drive/current")),
                    help="BeamNG user folder; output goes to <user-dir>/temp/beamngEarth/<sessionId>/")
    ap.add_argument("--cache-dir", default=spec.cache_dir or os.path.join(home, ".cache/beamng-earth"),
                    help="download cache root (DEM tiles go to <cache-dir>/dem/; default: the folder chosen on the "
                         "settings page or with the app's --cache-dir, else .cache/beamng-earth in the home folder)")
    ap.add_argument("--max-ram-gb", type=float, default=None, metavar="GB",
                    help="the most memory the whole server may hold, in GB (0: Auto, a third of the RAM, 60 %% from 22 GB, 1.5 to 24 GB; "
                         "default: the settings page's Max RAM for BeamNG.Earth, else Auto; budget.py, memwatch.py)")
    ap.add_argument("--workers", type=int, default=spec.workers, help="far-tile worker threads (keep <= 3: the game needs the cores)")
    ap.add_argument("--far-format", choices=spec.far_formats, default="cdae",
                    help="far-tile shape format: binary .cdae (default, ~5x faster to load) or Collada .dae")
    ap.add_argument("--lod-k", type=float, default=None,
                    help="far-field LOD: one K for every level (default: K(L1,L2)=3, K(L3+)=2.5)")
    ap.add_argument("--hysteresis", type=float, default=spec.hysteresis,
                    help="a refined tile stays refined until the player is (1 + h) x its switch distance away")
    ap.add_argument("--far-radius", type=float, default=spec.radius, help="far-field radius (m)")
    ap.add_argument("--nice", type=int, default=spec.nice, help="process niceness increment (0 = leave as is)")
    ap.add_argument("--pin", choices=("on", "off"), default="on",
                    help="Linux and Windows: the server on the last quarter of the physical cores and the game on "
                         "the rest (cpupin.py; default on; BNGE_SERVER_CORES=<n> for n cores)")
    ap.add_argument("--load-boost", choices=("on", "off"), default=None,
                    help="Linux or Windows with --pin on: after a teleport, while the player waits for the world, the server may "
                         "also use half of the game's cores (at idle priority) until the far field is done or the "
                         "player moves (cpupin.boosted; default: the settings page's Borrow game cores when behind, "
                         "else on; given, it beats the page)")
    ap.add_argument("--sched", choices=("auto", "idle", "normal"), default="auto",
                    help="Linux: idle scheduling (the server runs only on CPU time the game leaves) or normal; auto "
                         "(default): idle unless the server has cores of its own (--pin)")
    ap.add_argument("--imagery", type=spec.parse_chain, default=spec.default_chain,
                    help="satellite imagery source chain, first with data wins: any of usgs,eox2016 (and the "
                         "regional sources), or 'off' for the v1.2 palette look (default: the regional sources, NAIP, "
                         "usgs,eox2016; the CDN switch adds the project's Sentinel-2 packs, bngs2 / bngs2fine). "
                         "eox2023 is accepted and left out (CC BY-NC-SA)")
    ap.add_argument("--near-visual", choices=spec.near_visuals, default="mesh",
                    help="mesh: the ground near the player is drawn by 64/128 m tiles and the terrain block is "
                         "physics only (default); terrain: the v1.2 look (the terrain block is drawn); detail: the "
                         "mesh layout with the physics block drawn as the near ground (aerial photo base colour, "
                         "surface detail textures)")
    ap.add_argument("--cells", type=int, choices=spec.cell_counts, default=None,
                    help="tile cells per edge: 64 = docs/V1_4_SPEC.md M1 (FORMAT 4, exact level L-1; the "
                         "default in mesh mode), 32 = the v1.3.1 layout (FORMAT 3; terrain mode always)")
    ap.add_argument("--block", type=int, choices=spec.block_sizes, default=None,
                    help="terrain block samples per edge (heightmap.SQUARE apart, 1 m): 1024 = 1 km on a 128 m grid "
                         "(the default), 2048 = 2 km on a 256 m grid (mesh mode only)")
    ap.add_argument("--horizon", action=argparse.BooleanOptionalAction, default=None,
                    help="docs/V1_4_SPEC.md M1h: the far field out to the line-of-sight horizon (a disc up to "
                         "1500 km from the eye's height above sea level and the terrain in sight, L10 tiles, "
                         "per-tile horizon cull; hello.horizon, status.radius; mesh mode only; on by default in "
                         "mesh mode since 2026-10-11, --no-horizon for the fixed far radius)")
    ap.add_argument("--tex", type=parse_tex_list, default=None,
                    help="texture size (px) per level from the finest, the last value repeating "
                         "(default: 64 cells 256,256,256,512; 32 cells from --tex-near / --tex-far)")
    ap.add_argument("--tex-near", type=parse_tex_px, default=spec.tex_near,
                    help="32 cells: texture size (px) of the two finest levels")
    ap.add_argument("--tex-far", type=parse_tex_px, default=spec.tex_far, help="32 cells: texture size (px) of the other levels")
    ap.add_argument("--leaf-on", choices=("on", "off"), default="on",
                    help="leaf-off imagery (Maryland's six-inch photos: bare trees, dormant grass) takes the summer "
                         "mosaic's colour in its vegetation (season.py; default on)")
    ap.add_argument("--season", choices=("auto", "spring", "fall", "winter", "off"), default="auto",
                    help="the season in the imagery and the trees' leaves: auto = the World page's date or today (fall "
                         "colours from about October at 40 N, bare winter canopy from late November, the spring "
                         "flush in April), spring / fall / winter = that season in full, off = the summer look "
                         "(season.py, the mod's seasonlook.lua)")
    ap.add_argument("--tone", type=float, default=1.0,
                    help="strength of the imagery tone curve (0 = the imagery as downloaded)")
    ap.add_argument("--deshadow", choices=spec.deshadow_modes, default="off",
                    help="undo the capture sun's shading in the USGS imagery (docs/research/"
                         "2026-10-10-deshadow-prototype.md): lambert = slopes only, full = slopes and cast "
                         "shadows of the terrain; off = the imagery as served (default)")
    ap.add_argument("--colormatch", choices=spec.colormatch_modes, default=None,
                    help="remove the colour seams between NAIP flights in the USGS imagery (docs/research/"
                         "2026-10-10-imagery-colormatch.md): s2 = the seam feather against Sentinel-2 (bngs2, else EOX 2016), "
                         "only near detected survey seams (the default when the imagery chain has USGS, since "
                         "the in-game checks of 2026-10-11); off = the imagery as served")
    ap.add_argument("--retex-rate", type=float, default=spec.retex_rate,
                    help="--colormatch / --deshadow: textures of tiles on screen rendered again (and swapped in the "
                         "game with far_retex) per second at most once a region they were rendered without is ready, "
                         "nearest first, one at a time on the tile pool (0 = none: such a tile keeps its texture until "
                         "it is sent again)")
    ap.add_argument("--near-radii", type=parse_radii, default=None,
                    help="mesh mode: radii in m around the player of the exact level and the next one "
                         "(L-2, L-1 with 32 cells; L-1, L0 with 64; default 150,400)")
    ap.add_argument("--status-interval", type=float, default=spec.status_interval,
                    help="re-send the last status with the current far-tile backlog at most every S seconds "
                         "while it changes (0 = status on events only, as v1.3.1; tools/drive.py runs use 1)")
    ap.add_argument("--lod-px", type=float, default=spec.sse_tau_px,
                    help="screen-space LOD: far tiles split while their split would pop more than this many pixels "
                         "on the player's screen and merge while it would pop less (camera, field of view, "
                         "resolution; 0: distance rule only; a mod's lodPx setting overrides it)")
    ap.add_argument("--update-check", choices=("on", "off"), default="on",
                    help="ask GitHub for a newer version after a game connects (updates.py; off: tests)")
    ap.add_argument("--weather", choices=("on", "off"), default="on",
                    help="real weather at the player from Open-Meteo.com (keyless; every 10 min or 25 km)")
    ap.add_argument("--gravity", choices=("on", "off"), default="on",
                    help="real gravity at the player (gravity.py: WGS84 normal + EGM2008 from <cache-dir>/gravity/, "
                         "every 2 km or 200 m of height; normal gravity while EGM2008 downloads, once, 74 MB)")
    ap.add_argument("--bridge-profile", choices=("curve", "legacy"), default="curve",
                    help="bridge decks: curve (grades of 5 %% up to what they must clear, joined by vertical curves, "
                         "a chain solved as one line) or legacy (deck_heights' line, tents, smoothing)")
    ap.add_argument("--telemetry", choices=("on", "off"),
                    default="off",      # (the launcher turns it on for players: tests and direct runs never report)
                    help="anonymous usage reports (telemetry.py: players online, data-source load; default on, "
                         "BNE_TELEMETRY=off; never in --offline)")
    ap.add_argument("--offline", action="store_true",
                    help="no network: serve elevation and imagery from the disk cache only (uncached tiles get "
                         "the palette, uncached terrain fails); the status says 'Offline - using cached data'")
    ap.add_argument("--roads", choices=("on", "off"), default="on",
                    help="Overture roads near the player (roads.py): DecalRoads in the mod (paved asphalt, "
                         "gravel / dirt tracks) within ~640 m, in 256 m tiles; off = none")
    ap.add_argument("--airports", choices=("on", "off"), default="off",
                    help="runways graded into the ground and the tiles (OurAirports, airportgrade.py); "
                         "the data is downloaded once (~5 MB) and refreshed weekly")
    ap.add_argument("--sea", choices=("on", "off"), default="off",
                    help="sea and lake water (seacarve.py, seatiles.py): the ground carved under Overture's ocean "
                         "and lake polygons and the mod's WaterBlock tiles that follow the Earth's curve")
    ap.add_argument("--geo-tiles", choices=("on", "off"), default="on",
                    help="content in the global tiles' own frames (geotiles.py: the vegetation, the road tiles' content, "
                         "the far buildings, skyline and far bridges), placed by the mod and kept across rebases "
                         "instead of built again for each anchor; off: per anchor (A/B)")
    ap.add_argument("--global-far", choices=("on", "off"), default="on",
                    help="far-field levels from 3 (2 km) up as global Web-Mercator tiles in their own frames "
                         "(farfield.select_global): built once, cached for any anchor, kept by the mod across rebases; "
                         "needs --geo-tiles on; off: the anchor's quadtree at every level (A/B)")
    ap.add_argument("--trees", choices=("on", "off"), default="off",
                    help="trees, bushes and rocks near the player (vegetation.py): from the canopy height model and "
                         "land cover, Forest items of stock shapes in the mod")
    ap.add_argument("--road-processes", type=int, default=spec.road_processes,
                    help="processes building the road tiles (--block-process on); 0 = threads in the server; left at "
                    "the default: 2-4 by the machine's threads and memory (budget.road_processes)")
    ap.add_argument("--download-ahead", choices=("on", "off"), default="on",
                    help="fetch the elevation tiles and map cells 10-60 s ahead of a driving player (AHEAD_S)")
    ap.add_argument("--route-prefetch", choices=("on", "off"), default="on",
                    help="prefetch a planned GPS route's corridor (elevation tiles and road/building map cells) up "
                         "to --route-prefetch-km ahead, at the same low priority as --download-ahead")
    ap.add_argument("--route-prefetch-km", type=float, default=spec.route_ahead_max_m / 1000.0,
                    help="how far along a planned GPS route to prefetch (15-25 km is sane; 0 disables it)")
    ap.add_argument("--detail-ring", type=float, default=spec.detail_ring_m,
                    help="detail mode: metres of L-1 tiles around the drawn block (0 = none)")
    ap.add_argument("--background-duty", type=float, default=spec.cli_duty,
                    help="share of the time the background imagery analyses (colour seams, de-shadow) may run "
                         "(pacer.py): their memory traffic slowed the game's rendering up to 2x; 1 = unpaced")
    ap.add_argument("--sidewalks", choices=("on", "off"), default="on",
                    help="raised sidewalks (curbs and slabs, sidewalks.py) with the road tiles; off = the roads "
                         "without them")
    ap.add_argument("--buildings", choices=("on", "off"), default="off",
                    help="3D buildings from the Overture footprints with the road tiles (buildings.py; needs --roads "
                         "on): heights and roofs predicted where the data has none")
    ap.add_argument("--regional-poles", choices=("off", "poles", "fr-demo", "fr-all", "fr-varied", "europe"),
                    default=os.environ.get("BNE_REGIONAL_POLES", "europe"),
                    help="regional furniture: off=stock, fr-demo=50/50 poles, fr-all=concrete poles, "
                         "fr-varied=French kit; europe=country-specific European scenery and Quebec/Turkish STOP lettering; "
                         "worldwide country polygons at each object, French assets in FR only; poles=only the country's own poles "
                         "(Europe, Turkey...: concrete and wood by country, everything else stock). Default europe "
                         "since 2026-11-10 (the user's call); BNE_REGIONAL_POLES=off for stock")
    ap.add_argument("--gas-stations", choices=("on", "off"), default="off",
                    help="gas stations with refuelling at real stations (gasstations.py; Overture places, needs "
                         "--roads on): West Coast USA's pumps and canopies, the stock refuel prompt")
    ap.add_argument("--traffic", choices=("on", "off"), default="on",
                    help="the AI road graph around the player for BeamNG's own traffic and AI (navgraph.py; needs "
                         "--roads on): the mod hands it to map.reset. On by default since 2026-10-14: whether cars "
                         "spawn is the player's choice in the game (level-start options, radial menu)")
    ap.add_argument("--road-widths", choices=("on", "off"), default="on",
                    help="street widths measured between the buildings that line them (roadwidth.py; Overture "
                         "buildings); off = class defaults")
    ap.add_argument("--grading", choices=("on", "off"), default="on",
                    help="grade the ground under roads (grading.py: smooth along, flat across, 1:2 slopes back "
                         "to the natural ground) in the physics block and the near mesh tiles; needs --roads on")
    ap.add_argument("--block-process", choices=("on", "off"), default="on",
                    help="build the follow / prefetch physics blocks in processes of their own (blockworker.py: one "
                         "for the mod's requests, one for the prefetch; their own cores, off this process's "
                         "interpreter lock); off = in this process's threads")
    ap.add_argument("--surface", choices=("on", "off"), default="on",
                    help="ground models under the physics block from ESA WorldCover land cover and the slope "
                         "(surface.py: asphalt, grass, dusty / loose dirt, rock, snow, mud, dirt), imported as 8 "
                         "terrain layers with each block (the mod's grass grows on them); off = dirt everywhere")
    ap.add_argument("--map-tiles", choices=("on", "off"), default="on",
                    help="serve the in-game world map's tiles (the imagery chain, z/x/y JPEG) over HTTP on "
                         "127.0.0.1; its port goes in hello.mapPort (needs imagery)")
    ap.add_argument("--companion-feed", choices=("off", "local", "lan"), default="local",
                    help="the player's position, read-only, for programs beside the game (companionfeed.py, "
                         "docs/ADDONS.md): local = this computer only (default), lan = also the local network")
    ap.add_argument("--companion-port", type=int, default=47615, help="the companion feed's port")
    ap.add_argument("--map-port", type=int, default=0,
                    help="port of the map tile endpoint (default 0: any free port, sent in hello.mapPort)")
    ap.add_argument("--credits", choices=("on", "off"), default="on",
                    help="'credits' messages: the imagery / elevation / weather sources of the tiles within 2 km "
                         "of the player and of the far field, for the mod's on-screen data credits (on change, "
                         "at most once a second)")
    ap.add_argument("--cache-cap", type=spec.parse_cache_cap, default=None, metavar="GB",
                    help="size cap of the download cache in GB (0 = unlimited; default: the last cap set on the "
                         f"mod's settings page, else {spec.default_cap_gb:g}); least recently used files go, "
                         "never what this session used within the hour, the gravity model or netstats/")
    ap.add_argument("-v", "--verbose", action="store_true")
    return ap
