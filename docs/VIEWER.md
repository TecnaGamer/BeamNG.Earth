# Viewer

The standalone viewer and its map search.

## BeamNG.Earth viewer (`native/viewer`)

A browser view of exactly what earthd sends the game: the far field with its imagery, the physics
block's heightmap, the road meshes, sidewalks, buildings, decks and far buildings. It also overlays
the OSM ways and Overture connectors and has a fly camera and a minimap that teleports on click.

## How it gets the same bytes

The viewer does not generate anything. It is one more client of earthd (protocol 4,
`server/README.md`), like the mod:

- `bnge-viewer` (Rust) bridges the page's WebSocket `/ws` to an earthd connection (one per page).
  Messages pass through unchanged.
- The page plays the mod's part: `hello` (with `geoTiles`, `roadGeo`, `farGeo` and `globalFar`, as
  the mod), `prepare_anchor` / `commit_anchor`, `prepare_terrain` / `commit_terrain`, and poses at 2 Hz.
  earthd builds for it what it builds for the game and writes the files into the game's temp folder.
- `/data/<session>/<file>` serves those files byte for byte (`tests/parity.mjs` checks the SHA-256
  against the files on disk). The page decodes them itself: `.cdae` (`web/cdae.js`, a port of
  `server/cdae.py`'s reader), DDS (three.js), and the 16-bit heightmap PNG (`web/png16.js`).
- Placement is the mod's: `web/geodesy.js` is a line-for-line port of `geodesy.lua` and `geotile.lua`.
  Global far tiles, road geotiles and far geotiles are placed rigidly at their pivots, and anchor
  tiles sit in their anchor's world.
- Pooled shape slots (`slot_<n>.cdae`, `server/matslots.py`) are reported gone in the next pose as
  soon as their file has been read, so the viewer never holds a slot the game might need.

Not drawn: vegetation, gas station props.

## Materials

Every shape's material names get the game's own materials (`web/materials.js`, `web/textures.js`):

- **Definitions:** `/api/material?name=&near=` (`src/game.rs`) reads every `*.materials.json` in the mod and in the
  game's content zips (`art_shapes.zip`, the level zips, `assets/materials/*.zip`, `assets/meshes.zip`; the engine's
  trailing commas allowed), and gives a name the definition the engine would: the mod's first (its level's), else
  the one in the shape's folder or the nearest folder above it, else the common `/art/` and `/assets/` ones.
- **Textures:** `/game/<path>` resolves a material's texture path as the engine does: the mod folder, then the zips,
  following `.link` redirects (the level zips' links into `content/assets`) and finding a named `.png` as its
  `.dds`. The page decodes the DDS files as GPU-compressed textures: BC7 colour maps, BC5 normal maps, BC4 data maps
  and DXT1/3/5, from their mipmaps (at most 1024 px: the 2048 and 4096 px levels are left out to save GPU memory).
  three.js r170 does not upload BC4, so each BC4 block is sent as a BC5 block with red and green the same.
- **Shading:** three.js's PBR material from the definition's first stage: base colour factor and map, vertex
  colours (`vertColor`: the buildings' facade tint), normal, roughness, metallic and ambient occlusion maps and
  factors, the opacity map with `alphaTest` / `alphaRef` (with alpha-to-coverage) or `translucent` (its blend op and
  z write), emissive, `doubleSided`, and `...MapUseUV` (the second UV set). The data maps are read from red, the
  normal's z is rebuilt from its two channels, and green is negated: the game's normal maps are OpenGL-style (green
  up the image), while the viewer's v runs down it. The sky's light is reflected from an environment map, so metals
  are not black.
- **Not used:** the definitions' further stages (layers), detail maps, palette and instance colours, and the
  engine's own LOD and impostors (the shapes' finest detail is drawn at every distance, so alpha-tested leaves thin
  out from about 100 m).

The **Game materials** switch turns all of this off, back to flat colours by kind (`RULES`). It also applies to the
names a definition or texture has not arrived for yet, or has none. The info panel counts the materials and
textures, by format.

As the mod does after every earthd `hello`, the viewer sends `gas_stations: on` and
`highway_signs: on`, so earthd builds the same road tiles for it as for the game.

## Highway signs

Sign tiles (`roads_tile` with key `s<tx>_<ty>`, `server/signstream.py`) are drawn on their own
layer, "Highway signs". Each has up to four render-only shapes in the anchor's world: `exits` (the
green guide panels with their exit tabs), `mileposts`, `merges` and `speeds`. They use pooled slots
like the other shapes. earthd builds them only where it finds a US state, except the speed limits,
which it builds everywhere.

### Known earthd bug: sign tiles stop after a late job for an old anchor

Seen while testing the viewer: the layer panel shows "Highway signs … unavailable", and earthd logs
a `KeyError: <anchor id>` from a sign worker. From then on that connection gets no more sign tiles.

The cause is in `server/blockworker.py`, `BlockWorker.anchor()`. It keeps state for only the
`ANCHORS_KEPT = 2` highest anchor ids. When a job asks for an anchor it doesn't have, it creates it,
then deletes every anchor except the two highest (`sorted(self.chunks)[:-ANCHORS_KEPT]`). If the
requested anchor is older than those two, it deletes the anchor it just made. The next line,
`return self.graders[aid], self.chunks[aid]`, then raises `KeyError`.

This happens when a job for an older anchor arrives after two newer anchors exist:

- several viewer pages, or quick teleports, create anchors in rapid succession;
- the game and the viewer are connected at once. They share one anchor counter, so each client's
  anchors push the other's out.

Workaround: restart earthd. Fix (server code, not applied): don't delete the anchor being requested,
for example `for old in sorted(a for a in self.chunks if a != aid)[:-ANCHORS_KEPT]:`.

## Props (street furniture and guard rails)

The road tiles' `props` and `guardrails` rows (street lights, poles, hydrants, benches, bins, doors,
fences, signals, stop and speed signs, substations, rail crossings, guard rails, jersey and cable
barriers) are drawn as the mod's `trees.lua` makes them (`web/props.js`):

- **Shapes:** each group maps to the game's own shapes (`CATALOG`). The variant is picked by the
  row's height and rank (`pick`), and scaled to that height.
- **Placement:**
  - A geotile's rows go through its placement at the content's mean pivot (`roads.lua` `rowPivot`), and the
    placement's turn is added to the yaw. Guard rails use the basis in their row.
  - An anchor tile's rows sit in the anchor's world.
- **Visibility:** the same rules as the mod at its "normal" quality and distance: the rank rings and
  per-tile cap at the box distance from the camera, the per-group distance caps (`GROUP_MAX_M`), and
  the lamps' glow off as in daytime.
- **Where the shapes come from:** `/game/<path>.cdae` (`src/game.rs`) serves the compiled shape the
  game loads, unchanged. It looks in the engine's compiled cache (`<user-dir>/temp/<path>`), then the
  mod folder, then the game's content zips (`content/art_shapes.zip`, `content/levels/*.zip`; each
  `.dae` there ships with its `.cdae`). The game install is found from the launcher's `gameDir` or
  Steam's library folders (`--game-dir` to set it).
- **Node trees:** stock shapes have them (each object under a node with a rotation and translation),
  and the decoder applies them.
- **Markers:** the mod's own shapes ship as `.dae` only. Until the game has compiled one (it does so
  when it first loads it), that prop is drawn as a magenta marker of the item's height.

Click a prop to see its group, shape, height, scale, yaw, rank and tile. The layer panel has two
switches: "Street furniture (props)" for the `props` rows, and "Guard rails and barriers" for the
`guardrails` rows (guard rails, jersey and cable barriers).

## Night lighting

The game lights the night from its own time of day (`nightlights.lua`, switched by the stock environment's
day / night). The viewer has a **Night** switch instead, or its time of day (below), and does what the mod does
after dusk (`web/lighting.js`):

- **Windows and lamp lenses:** the mod's night materials (`NIGHT_MATERIALS`, as `nightlights.lua` `M.MATERIALS`) get
  their glow colour: the buildings' facades, offices, shopfronts and skyline through their night emissive maps (from
  the mod folder), and the lamp lenses. The game's nits become three.js's emissive intensity over 200 (the windows'
  brightness: full), so the ratios between them are kept; the lenses are at full.
- **Far glow:** the `lampglow` group (each street lamp's glow, and the far and skyline tiles' street lamps,
  `lamps` in `bldfar_tile` / `bldsky_tile`, while the tile shows) is on at night only, as `trees.lua` / `roads.lua`
  have it. Its shape's finest detail level is a speck, so the viewer draws its levels itself: the balls of
  `tools/build_lamp_glow.py`, switched at the same distances, scaled to the screen's pixels per radian as the
  engine's detail sizes are.
- **Street lamp lights:** a pool of spot lights (no shadows), every 0.25 s moved to the lamps nearest the camera
  (`nightlights.lua` `nearest`: within 60 m all round, out to 900 m within 65° of the heading), at each lens, pointing
  down and tilted 12° toward the road, with the mod's range and cone angles. The pool is smaller than the mod's
  (48 / 128 / 256): each spot light costs every lit pixel in a browser's forward renderer, so the panel offers
  0 to 64, 32 by default. The brightness is chosen by eye (the engine's has no physical unit).
- **Sky and ground:** the daylight is turned down to a dim blue moonlight, and the sky goes dark.

Not lit: the gas stations' pump islands (the viewer does not draw gas station props) and the tunnels' lights
(`ambience.lua`).

## Time of day and shadows

Both are optional switches in the layer panel (`web/sky.js`, the controls in `web/daylight_ui.js`, remembered in
the browser):

- **Time of day:** a date, a time slider and a "Now" button. The sun stands where it does from the camera's place at
  that instant: NOAA's solar position algorithm (Meeus), with atmospheric refraction. The slider is the local mean
  solar time at the camera's longitude (12:00 is the sun's mean noon there; its UTC is shown) because the viewer
  has no time zone data. The line under it shows the sun's elevation and azimuth. The sunlight's colour and
  strength, the sky's colour and the ambient light follow the sun's elevation, through sunset and twilight. Night
  (see above) comes on once the sun is 4° under the horizon (between sunset and civil dusk, about when street lights
  come on); the Night switch then follows it. Under the horizon the directional light is a dim moonlight.
  Off: the fixed day light, or the night by the Night switch.
- **Shadows:** the sun's (or the fixed day light's), in one shadow map (4096²) over a box around the ground ahead of
  the camera, 240 m across near the ground, growing with the height to 3 km. Every mesh casts and receives them
  except the lamps' glow balls, which only receive. No shadows once the sun is down.

## OSM overlay

`/api/osm?z=14&x=&y=` reads the cell straight from earthd's map-data mirror
(`<cache>/mapdata-mirror/v2/overture/<release>/roads.<n>/14/x/y/{ok,pack.bin}`, `src/osm.rs`; it
only reads, and never fetches). Where the mirror has no valid copy (on Windows a folder can be left with a
`pack.bin` and no `ok` marker), it reads the compressed cache's `.npz`, as earthd does. It returns every road way with its tags (Overture class and the OSM
`src_record` way id, lanes, width, maxspeed, surface...) and rules, plus the connectors. A cell not
in the mirror yet shows as "not cached": earthd builds it when it plans roads there.
`tests/osm_golden.py` compares the output with `mapdata._unpack`.

## Place search and location

As in the mod, the viewer sends earthd the messages the in-game map and status bar send (`web/geocode.js`):

- **Search box:** `geocode {id, q, lat, lon}` → `geocode_result`. It searches 300 ms after the last key
  once there are 3+ characters, biased toward the camera, with recent places listed first. A typed
  `lat, lon` (also `36.5 N, 118.2 W`) goes there on Enter. The arrow keys choose a result.
- **Location line:** `where {id, lat, lon, online}` → `where_result`. The street comes from earthd's
  map data; the town, region and country come from Photon's reverse lookup (position rounded to
  ~1 km), with `statusbar.lua`'s timing. The "Place names online" switch is the mod's
  `placeNamesOnline`.

earthd's geocoder is Photon (`server/geocode.py`), not Nominatim. At the time of writing Photon
answers HTTP 403 to earthd's `BeamNG.Earth/...` User-Agent (GitHub #602), and the search box says so.

**Debug switch:** "Geocode in the viewer" makes the page ask Photon itself. It sends the same URLs
and parses the answers as `geocode.py` does (a line-for-line port, checked against it). It sends one
request at a time, at most one a second, and caches the answers. The street still comes from earthd.
A line under the search box, and the browser console, show each request's URL, HTTP status, time
and result count; the browser's network tab has the full answers. Names are in English (earthd picks
the language from the country under the camera).

## Run

1. Start earthd as usual (`scripts/run_server.bat` / `scripts/run_server.sh`, or `python3 server/earthd.py ...`).
   The game does not need to run, and it may: the viewer is a separate connection.
2. `run_viewer.bat` / `run_viewer.sh` (builds with cargo the first time), or:

   ```sh
   cd native/viewer && cargo run --release -- [--earthd 127.0.0.1:47613] [--port 47700] [--user-dir DIR] [--cache-dir DIR]
   ```

   `--user-dir` defaults to `start.py`'s `.beamng_earth.json`. `--cache-dir` defaults to the
   launcher's choice, else `~/.cache/beamng-earth`.
3. Open http://127.0.0.1:47700/ and click the minimap, or type `lat, lon`. `#lat,lon` in the URL
   teleports on load, and the last place is remembered. Press `/` to search.

If earthd isn't running, the page says so and offers **Start the world server**. That button
(`POST /api/earthd/start`, `src/launch.rs`) runs `scripts/run_server.bat` in a window of its own (Linux: a
terminal when one is found, else the background with `earthd-viewer.log`; macOS: Terminal), and the
page connects as soon as earthd answers. Closing that window stops the server. The button is only
offered for an earthd on this computer, and the endpoint refuses requests from any other page
(Origin check).

Controls: drag to look, WASD to move, E / Space up, Q / C down, Shift x5, Ctrl x0.2, wheel for
speed. Click an OSM way or node, or any shape, to inspect it.

The minimap's widen button (or `M`) turns it into a strip across the bottom of the window, a third
of its height. Drag the strip's top edge to resize it (15 to 80%; arrow keys when the edge has the
focus, double-click for a third again). The choice and the height are remembered in the browser.

## Checks

```sh
cd native/viewer && cargo test --release
node native/viewer/tests/parity.mjs 34.0002 -118.041          # earthd and the viewer running
.venv/Scripts/python native/viewer/tests/osm_golden.py 2819 6545
```

## Map category search

The search box offers Race tracks, Rally / gravel, Off-road, Peaks and Forests in one click. More opens the other
reviewed categories, each with a small inline SVG icon. A chip requests the full search once; it does not trigger
an additional autocomplete request. The backend combines nearby places with notable worldwide suggestions, so
there is no separate scope toggle. Typed `race tracks near Paris` or `peaks in Switzerland` still works.

Results carry a Category places, Name match, Address or Saved / recent label. Each row includes its kind, miles
from the unrounded player position (or named origin if no player position is available), and country when the source supplies it. Countries
are not guessed, and no reverse-geocoding request is added. Optional structured fields (`result_type`,
`distance_mi`, `country`) travel through the existing Lua result message unchanged. Older server results still
show their description, coordinates and a player-relative distance when coordinates are available.

Hover, keyboard selection or controller focus shows an amber map marker. A destination outside the current view
appears at the edge with an Outside view label; previewing does not pan the map or change the GPS destination.
Keyboard Up/Down wraps through the list; Enter or click keeps the existing set-GPS action. Controller A activates
a focused result; the hint says “A sets GPS, then X teleports”. X keeps the existing quick-teleport behavior, and Y keeps autodrive. The search hint states this
layout. Category buttons and results are native focusable buttons; no gamepad bindings have been reassigned.

Searching places and Searching wider states are distinct, including when earlier results remain visible. Empty,
offline/error and timeout states give a next step. Chips and hints are shown only while the search field/palette has focus or the query has text.
An empty, unfocused search has no palette. Credits remain outside the scrollable results; existing result
attribution stays visible whenever results are visible, even without focus or text. A new query immediately invalidates older callbacks, and map unmount cancels search debounce,
result polling and hover-preload timers. Preview projection uses a computed property with no added frame loop.

Offline checks:

```sh
node mod/tests/test_mapsearch.mjs
node mod/tests/test_mapmath.mjs
node mod/tests/test_mapstations.mjs
node server/tests/test_mapmath.mjs
cd server/tests
python3 -m unittest test_geocode test_geocode_categories test_netfetch.PolicyTest test_netfetch.RolesTest test_determinism.NoPlatformMathsTest test_ui_lua_calls
```

`test_mapsearch.mjs` exercises presentation and the search handlers extracted from EarthMap.vue with mocked Lua,
Vue refs and timers. It covers single-request chips, navigation, preview selection, stale responses, empty/error
states, widening during autocomplete, GPS activation and cleanup. It also syntax-checks the complete setup script.
It does not replace an in-game controller or Vue integration test; the game's Vue toolchain is not in this checkout.

`node mod/tests/preview_mapsearch.mjs /tmp/beamng-search-preview` generates five local HTML fixtures (results,
searching wider, empty, idle and focused). They use the actual search template/styles and a small fixture-only template adapter,
with fictional nearby destinations and no network resources. Open the files in a browser to inspect them.
Chromium headless capture was attempted in the managed environment but could not start: Crashpad's `setsockopt`
was denied by the sandbox. No in-game run or screenshots were taken.

## Category source review (2026-11-14)

All OSM selectors now require `name`, and blank or missing names are dropped in parsing. Line/area categories use
15 km (about 9.3 mi); race tracks, peaks, airports and dams use 50 km (about 31 mi). Small `in` regions retain the
radius restriction as well as their approximate bounds. `out center tags 200` and `[timeout:5]` remain. Overpass
has its own 4-second HTTP timeout and still trips its breaker on failure; Wikidata's timeout remains 7 seconds.

Wikidata now follows `P31/P279*` with the existing notability threshold and LIMIT 24, on Enter only and cached.
Reviewed motorsport roots (links checked outside tests):

- [Q2338524](https://www.wikidata.org/wiki/Q2338524): motorsport racing track.
- [Q926439](https://www.wikidata.org/wiki/Q926439): street circuit.
- [Q1232319](https://www.wikidata.org/wiki/Q1232319): kart circuit.
- [Q357121](https://www.wikidata.org/wiki/Q357121): dragstrip.
- [Q3924399](https://www.wikidata.org/wiki/Q3924399): linked as the Wikidata item by
  [Special stage (rallying)](https://en.wikipedia.org/wiki/Special_stage_(rallying)). Its item page could not be
  fetched, so its current hierarchy and instance coverage remain uncertain. Only coordinate-bearing instances
  qualify; it is not an assumption that a rally event's headquarters identifies a drivable stage.

The broad [Q1777138 race track](https://www.wikidata.org/wiki/Q1777138) root is deliberately omitted: it covers
non-motor racing too. The general race-track category instead uses the four confirmed motorsport roots above;
karting, drag and rally each have their own root. All four motorsport category queries explicitly exclude
[Q1248784 airport](https://www.wikidata.org/wiki/Q1248784) and
[Q644371 international airport](https://www.wikidata.org/wiki/Q644371), including subclasses.

The remaining existing roots were checked against their item labels and kept: mountain
[Q8502](https://www.wikidata.org/wiki/Q8502), mountain pass
[Q133056](https://www.wikidata.org/wiki/Q133056), forest [Q4421](https://www.wikidata.org/wiki/Q4421), lake
[Q23397](https://www.wikidata.org/wiki/Q23397), beach [Q40080](https://www.wikidata.org/wiki/Q40080), desert
[Q8514](https://www.wikidata.org/wiki/Q8514), airport [Q1248784](https://www.wikidata.org/wiki/Q1248784), bridge
[Q12280](https://www.wikidata.org/wiki/Q12280), tunnel [Q44377](https://www.wikidata.org/wiki/Q44377), dam
[Q12323](https://www.wikidata.org/wiki/Q12323), canyon [Q150784](https://www.wikidata.org/wiki/Q150784).
Subclass traversal allows typed forests, bridges, tunnels, etc. Geographic families still do not guarantee a
road entrance, vehicle access, or that a tunnel is a road tunnel. No unverified Q-ids were added for off-road,
rock crawling, motocross or scenic drives; these remain OSM-only for category discovery.
