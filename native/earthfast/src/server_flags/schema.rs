//! Ordered earthd options shared with both supervisors. Spec names point to
//! server-supplied defaults and choices, so live settings remain dynamic.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Kind {
    Text,
    Integer,
    Number,
    TextureList,
    Texture,
    Radii,
    Imagery,
    Memory,
    Cap,
    OnOff,
    OneOf(&'static [&'static str]),
    Choices(&'static str),
    IntChoices(&'static str),
    Boolean,
    Switch,
    Verbose,
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum DefaultValue {
    Omit,
    Unset,
    Int(i32),
    Float(f64),
    String(&'static str),
    Spec(&'static str),
    UserDir,
    CacheDir,
    Poles,
    PrefetchKm,
}

pub struct Flag(
    pub &'static str,
    pub Kind,
    pub DefaultValue,
    pub &'static str,
);

use DefaultValue::*;
use Kind::*;

#[rustfmt::skip]
pub static OPTIONS: &[Flag] = &[
    Flag("--port", Integer, Int(47613),
        "TCP port on 127.0.0.1 (0 = any free port)"),
    Flag("--user-dir", Text, UserDir,
        "BeamNG user folder; output goes to <user-dir>/temp/beamngEarth/<sessionId>/"),
    Flag("--cache-dir", Text, CacheDir,
        concat!(
            "download cache root (DEM tiles go to <cache-dir>/dem/; default: the folder chosen on the settings page",
            " or with the app's --cache-dir, else .cache/beamng-earth in the home folder)"
        )),
    Flag("--max-ram-gb", Memory, Unset,
        concat!(
            "the most memory the whole server may hold, in GB (0: Auto, a third of the RAM, 60 %% from 22 GB, 1.5 ",
            "to 24 GB; default: the settings page's Max RAM for BeamNG.Earth, else Auto; budget.py, memwatch.py)"
        )),
    Flag("--workers", Integer, Spec("workers"),
        "far-tile worker threads (keep <= 3: the game needs the cores)"),
    Flag("--far-format", Choices("far_formats"), String("cdae"),
        "far-tile shape format: binary .cdae (default, ~5x faster to load) or Collada .dae"),
    Flag("--lod-k", Number, Unset,
        "far-field LOD: one K for every level (default: K(L1,L2)=3, K(L3+)=2.5)"),
    Flag("--hysteresis", Number, Spec("hysteresis"),
        "a refined tile stays refined until the player is (1 + h) x its switch distance away"),
    Flag("--far-radius", Number, Spec("radius"),
        "far-field radius (m)"),
    Flag("--nice", Integer, Spec("nice"),
        "process niceness increment (0 = leave as is)"),
    Flag("--pin", OnOff, String("on"),
        concat!(
            "Linux and Windows: the server on the last quarter of the physical cores and the game on the rest ",
            "(cpupin.py; default on; BNGE_SERVER_CORES=<n> for n cores)"
        )),
    Flag("--load-boost", OnOff, Unset,
        concat!(
            "Linux or Windows with --pin on: after a teleport, while the player waits for the world, the server may",
            " also use half of the game's cores (at idle priority) until the far field is done or the player moves ",
            "(cpupin.boosted; default: the settings page's Borrow game cores when behind, else on; given, it beats ",
            "the page)"
        )),
    Flag("--sched", OneOf(&["auto", "idle", "normal"]), String("auto"),
        concat!(
            "Linux: idle scheduling (the server runs only on CPU time the game leaves) or normal; auto (default): ",
            "idle unless the server has cores of its own (--pin)"
        )),
    Flag("--imagery", Imagery, Spec("default_chain"),
        concat!(
            "satellite imagery source chain, first with data wins: any of usgs,eox2016 (and the regional sources), ",
            "or 'off' for the v1.2 palette look (default: the regional sources, NAIP, usgs,eox2016; the CDN switch ",
            "adds the project's Sentinel-2 packs, bngs2 / bngs2fine). eox2023 is accepted and left out (CC ",
            "BY-NC-SA)"
        )),
    Flag("--near-visual", Choices("near_visuals"), String("mesh"),
        concat!(
            "mesh: the ground near the player is drawn by 64/128 m tiles and the terrain block is physics only ",
            "(default); terrain: the v1.2 look (the terrain block is drawn); detail: the mesh layout with the ",
            "physics block drawn as the near ground (aerial photo base colour, surface detail textures)"
        )),
    Flag("--cells", IntChoices("cell_counts"), Unset,
        concat!(
            "tile cells per edge: 64 = docs/V1_4_SPEC.md M1 (FORMAT 4, exact level L-1; the default in mesh mode), ",
            "32 = the v1.3.1 layout (FORMAT 3; terrain mode always)"
        )),
    Flag("--block", IntChoices("block_sizes"), Unset,
        concat!(
            "terrain block samples per edge (heightmap.SQUARE apart, 1 m): 1024 = 1 km on a 128 m grid (the ",
            "default), 2048 = 2 km on a 256 m grid (mesh mode only)"
        )),
    Flag("--horizon", Boolean, Unset,
        concat!(
            "docs/V1_4_SPEC.md M1h: the far field out to the line-of-sight horizon (a disc up to 1500 km from the ",
            "eye's height above sea level and the terrain in sight, L10 tiles, per-tile horizon cull; ",
            "hello.horizon, status.radius; mesh mode only; on by default in mesh mode since 2026-10-11, ",
            "--no-horizon for the fixed far radius)"
        )),
    Flag("--tex", TextureList, Unset,
        concat!(
            "texture size (px) per level from the finest, the last value repeating (default: 64 cells ",
            "256,256,256,512; 32 cells from --tex-near / --tex-far)"
        )),
    Flag("--tex-near", Texture, Spec("tex_near"),
        "32 cells: texture size (px) of the two finest levels"),
    Flag("--tex-far", Texture, Spec("tex_far"),
        "32 cells: texture size (px) of the other levels"),
    Flag("--leaf-on", OnOff, String("on"),
        concat!(
            "leaf-off imagery (Maryland's six-inch photos: bare trees, dormant grass) takes the summer mosaic's ",
            "colour in its vegetation (season.py; default on)"
        )),
    Flag("--season", OneOf(&["auto", "spring", "fall", "winter", "off"]), String("auto"),
        concat!(
            "the season in the imagery and the trees' leaves: auto = the World page's date or today (fall colours from ",
            "about October at 40 N, bare winter canopy from late November, the spring flush in April), spring / ",
            "fall / winter = that season in full, off = the summer look (season.py, the mod's seasonlook.lua)"
        )),
    Flag("--tone", Number, Float(1.0),
        "strength of the imagery tone curve (0 = the imagery as downloaded)"),
    Flag("--deshadow", Choices("deshadow_modes"), String("off"),
        concat!(
            "undo the capture sun's shading in the USGS imagery (docs/research/2026-10-10-deshadow-prototype.md): ",
            "lambert = slopes only, full = slopes and cast shadows of the terrain; off = the imagery as served ",
            "(default)"
        )),
    Flag("--colormatch", Choices("colormatch_modes"), Unset,
        concat!(
            "remove the colour seams between NAIP flights in the USGS imagery ",
            "(docs/research/2026-10-10-imagery-colormatch.md): s2 = the seam feather against Sentinel-2 (bngs2, ",
            "else EOX 2016), only near detected survey seams (the default when the imagery chain has USGS, since ",
            "the in-game checks of 2026-10-11); off = the imagery as served"
        )),
    Flag("--retex-rate", Number, Spec("retex_rate"),
        concat!(
            "--colormatch / --deshadow: textures of tiles on screen rendered again (and swapped in the game with ",
            "far_retex) per second at most once a region they were rendered without is ready, nearest first, one at",
            " a time on the tile pool (0 = none: such a tile keeps its texture until it is sent again)"
        )),
    Flag("--near-radii", Radii, Unset,
        concat!(
            "mesh mode: radii in m around the player of the exact level and the next one (L-2, L-1 with 32 cells; ",
            "L-1, L0 with 64; default 150,400)"
        )),
    Flag("--status-interval", Number, Spec("status_interval"),
        concat!(
            "re-send the last status with the current far-tile backlog at most every S seconds while it changes (0 ",
            "= status on events only, as v1.3.1; tools/drive.py runs use 1)"
        )),
    Flag("--lod-px", Number, Spec("sse_tau_px"),
        concat!(
            "screen-space LOD: far tiles split while their split would pop more than this many pixels on the ",
            "player's screen and merge while it would pop less (camera, field of view, resolution; 0: distance rule",
            " only; a mod's lodPx setting overrides it)"
        )),
    Flag("--update-check", OnOff, String("on"),
        "ask GitHub for a newer version after a game connects (updates.py; off: tests)"),
    Flag("--weather", OnOff, String("on"),
        "real weather at the player from Open-Meteo.com (keyless; every 10 min or 25 km)"),
    Flag("--gravity", OnOff, String("on"),
        concat!(
            "real gravity at the player (gravity.py: WGS84 normal + EGM2008 from <cache-dir>/gravity/, every 2 km ",
            "or 200 m of height; normal gravity while EGM2008 downloads, once, 74 MB)"
        )),
    Flag("--bridge-profile", OneOf(&["curve", "legacy"]), String("curve"),
        concat!(
            "bridge decks: curve (grades of 5 %% up to what they must clear, joined by vertical curves, a chain ",
            "solved as one line) or legacy (deck_heights' line, tents, smoothing)"
        )),
    Flag("--telemetry", OnOff, String("off"),
        concat!(
            "anonymous usage reports (telemetry.py: players online, data-source load; default on, ",
            "BNE_TELEMETRY=off; never in --offline)"
        )),
    Flag("--offline", Switch, Omit,
        concat!(
            "no network: serve elevation and imagery from the disk cache only (uncached tiles get the palette, ",
            "uncached terrain fails); the status says 'Offline - using cached data'"
        )),
    Flag("--roads", OnOff, String("on"),
        concat!(
            "Overture roads near the player (roads.py): DecalRoads in the mod (paved asphalt, gravel / dirt tracks)",
            " within ~640 m, in 256 m tiles; off = none"
        )),
    Flag("--airports", OnOff, String("off"),
        concat!(
            "runways graded into the ground and the tiles (OurAirports, airportgrade.py); the data is downloaded ",
            "once (~5 MB) and refreshed weekly"
        )),
    Flag("--sea", OnOff, String("off"),
        concat!(
            "sea and lake water (seacarve.py, seatiles.py): the ground carved under Overture's ocean and lake ",
            "polygons and the mod's WaterBlock tiles that follow the Earth's curve"
        )),
    Flag("--geo-tiles", OnOff, String("on"),
        concat!(
            "content in the global tiles' own frames (geotiles.py: the vegetation, the road tiles' content, the far",
            " buildings, skyline and far bridges), placed by the mod and kept across rebases instead of built again",
            " for each anchor; off: per anchor (A/B)"
        )),
    Flag("--global-far", OnOff, String("on"),
        concat!(
            "far-field levels from 3 (2 km) up as global Web-Mercator tiles in their own frames ",
            "(farfield.select_global): built once, cached for any anchor, kept by the mod across rebases; needs ",
            "--geo-tiles on; off: the anchor's quadtree at every level (A/B)"
        )),
    Flag("--trees", OnOff, String("off"),
        concat!(
            "trees, bushes and rocks near the player (vegetation.py): from the canopy height model and land cover, ",
            "Forest items of stock shapes in the mod"
        )),
    Flag("--road-processes", Integer, Spec("road_processes"),
        concat!(
            "processes building the road tiles (--block-process on); 0 = threads in the server; left at the ",
            "default: 2-4 by the machine's threads and memory (budget.road_processes)"
        )),
    Flag("--download-ahead", OnOff, String("on"),
        "fetch the elevation tiles and map cells 10-60 s ahead of a driving player (AHEAD_S)"),
    Flag("--route-prefetch", OnOff, String("on"),
        concat!(
            "prefetch a planned GPS route's corridor (elevation tiles and road/building map cells) up to ",
            "--route-prefetch-km ahead, at the same low priority as --download-ahead"
        )),
    Flag("--route-prefetch-km", Number, PrefetchKm,
        "how far along a planned GPS route to prefetch (15-25 km is sane; 0 disables it)"),
    Flag("--detail-ring", Number, Spec("detail_ring_m"),
        "detail mode: metres of L-1 tiles around the drawn block (0 = none)"),
    Flag("--background-duty", Number, Spec("cli_duty"),
        concat!(
            "share of the time the background imagery analyses (colour seams, de-shadow) may run (pacer.py): their ",
            "memory traffic slowed the game's rendering up to 2x; 1 = unpaced"
        )),
    Flag("--sidewalks", OnOff, String("on"),
        concat!(
            "raised sidewalks (curbs and slabs, sidewalks.py) with the road tiles; off = the roads without them"
        )),
    Flag("--buildings", OnOff, String("off"),
        concat!(
            "3D buildings from the Overture footprints with the road tiles (buildings.py; needs --roads on): ",
            "heights and roofs predicted where the data has none"
        )),
    Flag("--regional-poles", OneOf(&["off", "poles", "fr-demo", "fr-all", "fr-varied", "europe"]), Poles,
        concat!(
            "regional furniture: off=stock, fr-demo=50/50 poles, fr-all=concrete poles, fr-varied=French kit; ",
            "europe=country-specific European scenery and Quebec/Turkish STOP lettering; worldwide country polygons",
            " at each object, French assets in FR only; poles=only the country's own poles (Europe, Turkey...: ",
            "concrete and wood by country, everything else stock). Default europe since 2026-11-10 (the user's ",
            "call); BNE_REGIONAL_POLES=off for stock"
        )),
    Flag("--gas-stations", OnOff, String("off"),
        concat!(
            "gas stations with refuelling at real stations (gasstations.py; Overture places, needs --roads on): ",
            "West Coast USA's pumps and canopies, the stock refuel prompt"
        )),
    Flag("--traffic", OnOff, String("on"),
        concat!(
            "the AI road graph around the player for BeamNG's own traffic and AI (navgraph.py; needs --roads on): ",
            "the mod hands it to map.reset. On by default since 2026-10-14: whether cars spawn is the player's ",
            "choice in the game (level-start options, radial menu)"
        )),
    Flag("--road-widths", OnOff, String("on"),
        concat!(
            "street widths measured between the buildings that line them (roadwidth.py; Overture buildings); off = ",
            "class defaults"
        )),
    Flag("--grading", OnOff, String("on"),
        concat!(
            "grade the ground under roads (grading.py: smooth along, flat across, 1:2 slopes back to the natural ",
            "ground) in the physics block and the near mesh tiles; needs --roads on"
        )),
    Flag("--block-process", OnOff, String("on"),
        concat!(
            "build the follow / prefetch physics blocks in processes of their own (blockworker.py: one for the ",
            "mod's requests, one for the prefetch; their own cores, off this process's interpreter lock); off = in ",
            "this process's threads"
        )),
    Flag("--surface", OnOff, String("on"),
        concat!(
            "ground models under the physics block from ESA WorldCover land cover and the slope (surface.py: ",
            "asphalt, grass, dusty / loose dirt, rock, snow, mud, dirt), imported as 8 terrain layers with each ",
            "block (the mod's grass grows on them); off = dirt everywhere"
        )),
    Flag("--map-tiles", OnOff, String("on"),
        concat!(
            "serve the in-game world map's tiles (the imagery chain, z/x/y JPEG) over HTTP on 127.0.0.1; its port ",
            "goes in hello.mapPort (needs imagery)"
        )),
    Flag("--companion-feed", OneOf(&["off", "local", "lan"]), String("local"),
        concat!(
            "the player's position, read-only, for programs beside the game (companionfeed.py, docs/ADDONS.md): ",
            "local = this computer only (default), lan = also the local network"
        )),
    Flag("--companion-port", Integer, Int(47615),
        "the companion feed's port"),
    Flag("--map-port", Integer, Int(0),
        "port of the map tile endpoint (default 0: any free port, sent in hello.mapPort)"),
    Flag("--credits", OnOff, String("on"),
        concat!(
            "'credits' messages: the imagery / elevation / weather sources of the tiles within 2 km of the player ",
            "and of the far field, for the mod's on-screen data credits (on change, at most once a second)"
        )),
    Flag("--cache-cap", Cap, Unset,
        concat!(
            "size cap of the download cache in GB (0 = unlimited; default: the last cap set on the mod's settings ",
            "page, else {cap}); least recently used files go, never what this session used within the hour, the ",
            "gravity model or netstats/"
        )),
    Flag("--verbose", Verbose, Omit,
        ""),
];

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn unique_names_and_safe_defaults() {
        let mut names = std::collections::BTreeSet::new();
        for Flag(name, kind, default, _) in OPTIONS {
            assert!(names.insert(name));
            if *name == "--telemetry" {
                assert_eq!(*default, String("off"));
            }
            if *name == "--offline" {
                assert_eq!(*kind, Switch);
            }
            if *kind == OnOff {
                assert!(matches!(default, String("on" | "off") | Unset));
            }
        }
        assert!(names.contains(&"--telemetry") && names.contains(&"--offline"));
    }
}
