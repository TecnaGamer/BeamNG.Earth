# Add-ons

Add-ons are mods and tools other people make for BeamNG.Earth. The in-game **Add-ons** settings page lists a short,
curated set of them, shows each one's README and changelog from its own GitHub page, and installs, updates, turns off
and on and removes the ones that are game mods. Other mods talk to BeamNG.Earth through its modding API
(`beamngEarth_api`); programs beside the game read the player's position from the companion feed.

The first two add-ons:

- **Worldwide Trucking Career: Dangerous Contracts** (MadMerick01/BeamNG-Worldwide-Trucking-Career-Dangerous-Contracts):
  a game mod (a zip in the mods folder), released as `worldwide-trucking-dangerous-contracts.zip`, tags `build-NNN`,
  several builds a day.
- **BeamNG.Earth Live GPS** (Leopri2008/BeamNG.Earth-LiveGPS): a Python program beside the game plus an Android app,
  not a game mod. The page shows it with its README, changelog and download buttons.

Both licences forbid redistribution: BeamNG.Earth never bundles or mirrors their files. The player's own BeamNG.Earth
app downloads each from its author's GitHub releases.

## How it works

```
Add-ons page (EarthAddons.vue, earthAddonsStore.js)
   | bngApi.engineLua: beamngEarth_settings.uiAddon*  (the game's UI browser cannot fetch anything itself)
   v
addons.lua (the mod)  --- addons_list / addon_detail / addon_install / addon_applied --->  addons.py (the server)
                      <-- addons / addon_detail / addon_status / addon_apply -----------       |
   |                                                                                          | api.github.com:
   | core_modmanager (the game's own mod manager):                                            |   releases, README
   |   new: FS:renameFile(<file>.bnge-tmp -> <file>), its file watcher mounts it              | github.com:
   |   update: updateZipMod(<file>, <file>.bnge-tmp)                                          |   the release file
   |   on / off / remove: activateMod / deactivateMod / deleteMod                             v
   v                                                                              <user>/mods/<file>.bnge-tmp
<user>/mods/<file>.zip                                                            (checked: size, SHA-256, a zip)
```

### The registry

`server/data/addons.json`, bundled with the app (format 1). Only its repos can be installed: there is no "paste any
URL". Since 1.9.0 the list players see is the online copy, `addons.json` in the BeamNG.Earth-data repo
(`addons.REGISTRY_URL`, read through raw.githubusercontent.com), so add-ons are added and taken off without a release;
an edit there reaches players within a few hours. The bundled list stands in when the online one can't be read or has
no valid entry (an empty `addons` list takes every add-on off). Treat an edit there like a release: only repos whose
authors agreed and whose files were checked. Per add-on:

| field | meaning |
|---|---|
| `id` | short name, `[a-z0-9-]` |
| `name`, `author`, `summary`, `licence`, `note` | what the page shows (`note`: optional) |
| `repo` | `owner/name` on GitHub: the only place its files and text come from |
| `kind` | `beamng-mod` (a zip for the mods folder), `companion` (a program beside the game), `link` (text and downloads only) |
| `asset` | a regular expression for the release file's name |
| `modFile` | (`beamng-mod`) the zip's name in the mods folder |
| `oldFiles` | (`beamng-mod`) older names of the same mod, removed when it is installed |
| `uiApps` | (`beamng-mod`) its UI apps, named in the "installed" message |
| `links` | extra downloads `[{label, asset}]` (Live GPS's APK and script) |
| `trust` | `latest` (any release of the author's) or `reviewed` (only files listed in `reviewed`) |
| `reviewed` | `[{tag, sha256}]`: files BeamNG.Earth has looked through (a badge on the page) |
| `feedOrigins` | local web pages of the add-on that may read the companion feed (`http://127.0.0.1:<port>`) |
| `minEarth` | the oldest BeamNG.Earth version it works with |

### GitHub, frugally

Without a token GitHub allows 60 API requests an hour per address. The page asks one request per add-on for its
releases (`/releases?per_page=8`) when the list opens, and one more for its README when the player opens it. Each
answer is kept on disk (`<cache>/addons/`) for an hour, then asked again with `If-None-Match` (a 304 is the same
answer); when GitHub does not answer, the copy on disk is shown. The requests go through netfetch's api.github.com
policy in a lane of their own (`addons`), so they never use up the update check's daily budget. **Check for updates**
asks again at once.

### The text: README and release notes

GitHub Markdown is turned into HTML on the server by the Rust kernel `md_html` (`native/earthfast/src/mdhtml.rs`,
pulldown-cmark): every tag in the output is written by us from the parser's events and every piece of text is
escaped, so raw HTML in a README (`<img>`, `<details>`, `<script>`, event attributes) never reaches the page; a lone
`<br>` stays a line break. Links have no `href`: each is `<a class="md-link" data-i="k">`, `k` an index into the list
of absolute https URLs sent with it; `javascript:`, `data:`, `http:`, `mailto:` and in-page links stay plain text.
Relative links resolve against the README's place on GitHub. Images are not loaded: each is a link "[Image: alt]".
Release notes are cut at their first `<details>` line (Trucking folds every earlier build's notes into one; the page
lists the releases one by one instead).

A click on a link asks the server to open it in the browser (`open_page`); the server opens only a URL that was in
an add-on's text or is a page of a registry repo, besides BeamNG.Earth's own links (`addons.Addons.openable`,
`updates.open_page(allow=...)`).

### Installing a game mod

Replacing a mod's files under a running game broke its UI apps (2026-10-24), so the server never touches the mods
folder's real files:

1. **Install / Update** the first time for an add-on shows a notice: who made it, that BeamNG.Earth did not make it
   (and whether it reviewed that version), that it runs like any mod with the same access, where it comes from, and
   which older copies are removed. The agreement is kept per add-on and author (`/settings/beamngEarth_addons.json`);
   a new author in the registry asks again. The server refuses an install without it too. Install and Update carry the card's
   `offer`, the SHA-256 of the file on show: if GitHub offers another file by then, nothing is downloaded and the list is
   sent again. A program that runs beside the game and was added from GitHub also needs a Yes in a window outside the
   game: see "Permission to run a program".
2. The server picks the newest release that is not a pre-release and has the file (with `trust: reviewed`: a reviewed
   file only), downloads it to `<mods>/<modFile>.bnge-part`, checks its size and the SHA-256 digest GitHub publishes
   for the asset, that it is a readable zip with no absolute or `..` names and the game's folders at its top, then
   renames it to `<modFile>.bnge-tmp`. The game's mod manager only looks at `*.zip`: it ignores both names.
3. The mod hands it over when `core_modmanager.isReady()` (at most 60 s): a new add-on is renamed into place with
   `FS:renameFile` and the game's own file watcher mounts and turns it on (if it has not after 3 s, the mod asks
   `core_modmanager.workOffChangedMod`); an update goes through `core_modmanager.updateZipMod(file, file.bnge-tmp)`,
   the call the game's own download command uses. A mod that was turned off is turned off again. A file in the folder
   that the mod manager does not know (copied by hand while the game ran) is replaced directly instead, because
   `updateZipMod` fails on those.
4. The mod tells the server (`addon_applied`), which logs it and sends the list again. **Turn off**, **Turn on** and
   **Remove** are `deactivateMod`, `activateMod` and `deleteMod`, as on the game's own mods page. Remove names the
   install that was on show when it was pressed (the card's `removal`): if another one is there by then, it stays and
   the page says so.

Never while a BeamMP server is joined (BeamMP turns mods off and on itself). After an update the game has the new
files at once, but the add-on's Lua code that was already loaded keeps running until BeamNG.drive starts again; the
page says so. Leftover `.bnge-part` / `.bnge-tmp` files older than a day are removed when the server starts.

What is installed is found from the file itself: its SHA-256 compared with the release files' digests gives the
version ("unknown" for a copy installed by hand that matches none of the last releases).

### Trust model (the user's decision)

The code supports two policies per add-on, and the badge:

- **A, latest** (`trust: latest`, the default now): the author's newest release, shown as third-party and not
  reviewed. Trucking ships several builds a day; this keeps up with them.
- **B, reviewed only** (`trust: reviewed`): only files whose SHA-256 is in `reviewed`. Safe, but every update waits
  for a review and a registry change.
- **C, latest with a badge**: `trust: latest` plus `reviewed` entries: the newest release installs, a reviewed one
  shows "Reviewed by BeamNG.Earth" (on the card and in the notice).
- **D**: where the page lives: in game only for now; the launcher window could show the same list later.

## For add-on authors

To be listed: a public GitHub repo with releases; the file to install attached to each release under a stable name
(GitHub publishes a SHA-256 digest for every release asset; the page refuses a file without one); for a game mod, the
game's folders (`lua/`, `ui/`, `scripts/`, `vehicles/` ...) at the zip's top, not inside a folder. Release notes in
the release body (Markdown); a README with the description. Tell us your old file names if you renamed the zip.

Later (phase 4) an add-on can describe itself with `beamng-earth-addon.json` at its repo's root (kind, asset name,
mod file, old names, UI apps, compatible BeamNG.Earth versions, a companion's command and port); the registry entry
then only names the repo and whether it is listed.

## Modding API v1: `beamngEarth_api`

A GE Lua extension (`lua/ge/extensions/beamngEarth/api.lua`) for other mods, instead of reading BeamNG.Earth's
internals (`beamngEarth_core._state()`, `require('beamngEarth/gps')` ...), which change between versions. Names and
fields change only with a new major version; additions bring a new minor version and a `has()` name.

```lua
local api = rawget(_G, 'beamngEarth_api')     -- nil: BeamNG.Earth not installed, or older than the API
if api and api.version() == 1 then
  if api.ready() then
    local p = api.pose()
    print(p.lat, p.lon, p.heading, p.speed)
  end
end
```

| function | returns |
|---|---|
| `version()` | `major, minor` (1, 16) |
| `has(name)` | `'pose'`, `'place'`, `'teleport'`, `'gps'`, `'notify'`, `'events'`, `'options'` (1.1), `'gpsRoute'` (1.2), `'inTunnel'`, `'weather'` (1.3), `'places'`, `'buildings'` (1.4), `'speedLimit'` (1.5), `'routeGeometry'`, `'transform'` (1.6), `'routeSteps'`, `'rebase'` (1.7), `'cachedPlaces'` (1.8), `'contentChanged'`, `'loadedBuildings'`, `'towns'`, `'collisionReady'` (1.12), `'groundHeight'`, `'frameChange'` (1.13), `'placeDetails'` (1.14), `'shapes'` (1.15), `'placePhotos'` (1.16) (`placeDetails` and `placePhotos` are true only once the connected app says it answers them, its hello's `apiCaps`) |
| `earthVersion()` | the app's version (`"1.8.2-beta"`) once connected, else nil |
| `connected()` | the BeamNG.Earth app connected |
| `inWorld()` | the BeamNG.Earth level loaded |
| `ready()` | the world loaded round the player, no teleport under way (a rebase does not count) |
| `pose()` | `{lat, lon, alt, heading, speed, ve, vn, vu, camera, x, y, z, anchorLat, anchorLon}` or nil |
| `position()` | `lat, lon` or nil |
| `place()` | `{street, place, region, country}` (each optional) as the status bar shows it, or nil |
| `teleport(lat, lon, name)` | true once taken (as the map's Go), else `false, why` |
| `gpsSet(lat, lon, name)`, `gpsClear()`, `gps()` | the GPS destination: `gps()` is `{lat, lon, name, remaining, eta, planning, waypoints, legs, queue}` or nil. `queue` is true when the stops were set on the maps (driven to one after another): `remaining`, `eta`, `off` and `gpsRoute()` are then to `waypoints[1]`, the next stop, not to `lat, lon` (the last one); false for a `gpsSetRoute` route |
| `gpsRoute()` | 1.6: the planned route as the map draws it: `{version, points = {{lat, lon}, ...}, dist (m), dur (s), elev = {{distM, elevM}, ...}, legs, steps}`, or nil without one. `steps` from 1.7: see "Route maneuvers" below. `version` changes with every new plan (a replan after a wrong turn too); `gps()` also has `off` (m off the route) and `routeVersion` from 1.6. A copy: keep it as long as you like |
| `toGame(lat, lon, h)`, `toGeo(x, y, z)` | 1.6: lat / lon (h m over the WGS84 ellipsoid, default 0) to the game's `x, y, z`, and back to `lat, lon, h`, in the current anchor's frame as `pose()` gives them; nil before the world is there. Game coordinates change at every rebase (`onBeamNGEarthRebased` from 1.7 says when): convert again rather than keep them |
| `rebasing()` | 1.7: true between a rebase's two frames (the vehicles are in the new frame already, `toGame` / `toGeo` and `pose()` still in the old one): leave positions alone until `onBeamNGEarthRebased` |
| `gpsSetRoute(points)` | 1.2: the GPS through waypoints, `points` `{{lat, lon, name?}, ...}`, the last one the destination, at most 11; one route through them all, each waypoint passed in order (within 40 m). `gps().waypoints` is the ones still ahead, `gps().legs` the planned route's `{dist m, dur s}` per leg. True, or `false, why` |
| `notify(text, seconds)` | a short message on screen |
| `inTunnel()`, `inTunnel(x, y, z)` | 1.3: the player (1 m over its position), or a point in game coordinates, under a roof: a tunnel, a covered arch, a parking structure (the rule the tunnel sound uses). `true` / `false`, nil before the world is there |
| `weather()` | 1.3: `{rain, snow, code, tempC, windMs, gustMs, visibilityM, rainMmH, snowCmH}`: `rain` / `snow` 0..1 as hard as it falls where the camera is (none above the cloud base), `code` the WMO weather code, the rest from the latest report (nil where not known); nil before the first report |
| `speedLimit()` | 1.5: the posted speed limit of the road the player is on: `{ms, mapped, unit}` (`ms` in m/s; `mapped` true for the map's own limit, false for the road class's default, nil where not known; `unit` `'mph'` or `'kmh'`, the country's signs). Not the AI's target speed, which is lower in bends. nil off the road, before the world is there or on another level |
| `places(lat, lon, opts, callback)` | 1.4: Overture's places of every kind round a point, nearest first (see "Places" below). Returns the request's id, or `nil, why` |
| `buildings(lat, lon, opts, callback)` | 1.4: the same with the buildings' footprints too (`result.buildings`) |
| `loadedBuildings(x, y, radius, limit)` | 1.12: the buildings made round a point now, at once (see "The streamed world" below) |
| `towns(lat, lon, opts, callback)` | 1.12: the towns, villages and cities round a point (see "The streamed world") |
| `collisionReady(x, y, radius)` | 1.12: the colliders round a point (sidewalks, kerbs, decks, buildings) made and in effect |
| `groundHeight(x, y)` | 1.13: the ground's height at a point anywhere the world is drawn, and whether it is the terrain block's or the far field's (see "The ground" below) |
| `fromOldFrame(x, y, z)`, `fromOldFrameDir(dx, dy, dz)` | 1.13: a point (a direction) kept in the game coordinates of the frame before the last `onBeamNGEarthRebased`, in today's (see "Things in the world across a rebase or a teleport") |
| `placeDetails(places, callback)` | 1.14: the address, phones, websites, socials, brand and category path of up to 20 places a `places` answer gave (see "Place details" below). Returns the request's id, or `nil, why` |
| `registerShapes(owner, groups)`, `unregisterShapes(owner)` | 1.15: your shapes for vegetation and street-furniture groups (see "Shapes" below). True, or `false, why` |
| `placePhotos(places, opts, callback)` | 1.16: a photo of each of up to 8 places as a JPEG file the UI can show, with its credit; off until the player allows it (see "Place photos" below). Returns the request's id, or nil and why. |
| `placePhotosAllowed()` | 1.16: whether the player allows place photos |
| `on(event, fn)`, `off(handle)` | listeners for the events below |

### Route maneuvers (1.7)

With `api.has('routeSteps')`, `api.gpsRoute().steps` is the planned route's maneuvers from OSRM, in travel order.
It is nil when the companion did not supply them (an older app), and an empty table when supplied but none were
usable. The steps and their nested tables are copies. A successful replan replaces them and changes `version`;
a failed replan keeps the current route's steps. A new destination or `gpsClear()` drops the old route.

Each step has:

| field | meaning |
|---|---|
| `type`, `modifier` | OSRM maneuver type (`'depart'`, `'turn'`, `'roundabout'`, `'arrive'`, etc.) and optional turn modifier (`'right'`, `'slight left'`, etc.). Unknown types may be added by OSRM; treat them as turns using `modifier` |
| `name` | the road's name, empty string where not known |
| `location` | `{lat, lon}` of the maneuver, degrees (independent of the simplified overview's vertices) |
| `distance`, `duration` | metres/seconds **from** this maneuver to the next, not the distance remaining to this maneuver |
| `offset`, `leg` | metres from the planned route's start and one-based leg index. Each waypoint ends a leg; its arrival and the next departure are both retained |
| `exit` | optional roundabout/rotary exit number |
| `bearingBefore`, `bearingAfter` | optional direction of travel before/after the maneuver, compass degrees |
| `ref`, `destinations`, `rotary_name`, `driving_side` | optional OSRM road reference, destination text, rotary name and `'left'`/`'right'` driving side |
| `exits`, `mode` | optional: the numbers of a motorway exit (`'12A'`, several with `;`); `'ferry'` where the step is on a ferry |
| `lanes` | optional `{ {valid = bool, indications = {'straight', 'right', ...}}, ... }`, left to right in travel direction, at the maneuver's own intersection |

These fields describe the whole planned trip, including stops already passed. They are not a live instruction
index. Poll `api.gps().routeVersion` and fetch a new `gpsRoute()` snapshot only when it changes, rather than copying
a long trip every frame. See [OSRM's route steps](https://project-osrm.org/docs/v5.24.0/api/#routestep-object) for maneuver semantics.

The session `navgraph_*.json` also keeps tunnel-only minimap stretches in `lines`; each entry is
`[x1, y1, x2, y2, drivability, postedSpeedMs]`. The sixth field is the legal road speed in m/s (including the
class default when no mapped limit is available). It does not change the AI graph or the physical streaming area.

`pose()`: lat / lon in WGS84 degrees; `alt` m over the WGS84 ellipsoid; `heading` degrees clockwise from true north
(the car's direction; nil with no car); `speed` m/s; `ve`, `vn`, `vu` m/s east, north, up (true north, not the
world's frame: they differ by up to a degree or so far from the world's origin); `camera` true when there is no car
and the free camera stands in; `x, y, z` the game's coordinates (metres east, north, up of the origin
`anchorLat, anchorLon`, which moves as the player travels: never keep game coordinates across a rebase).

Events, as game hooks (any extension defining the function gets it) and as `api.on` listeners:

| hook | `on` name | info |
|---|---|---|
| `onBeamNGEarthWorldReady` | `worldReady` | `{lat, lon}`: after the level loads and after each teleport |
| `onBeamNGEarthTeleported` | `teleported` | `{lat, lon}`: a teleport finished, the player is set down |
| `onBeamNGEarthRouteArrived` | `routeArrived` | `{lat, lon, name}`: the GPS destination reached |
| `onBeamNGEarthWaypointReached` | `waypointReached` | `{lat, lon, name, left}`: a GPS waypoint passed (1.2), `left` still ahead |
| `onBeamNGEarthContentChanged` | `contentChanged` | `{kinds, x0, y0, x1, y1, lat0, lon0, lat1, lon1, changes}` (1.12): the streamed world changed; at most once every 3 s (see "The streamed world") |
| `onBeamNGEarthRebased` | `rebased` | `{lat, lon, oldLat, oldLon, anchorId, purpose, distance}` (1.7): the world's origin moved to `lat, lon` from `oldLat, oldLon` (nil at the first one), in the frame that moved the world. `purpose` is `'rebase'` (driving on), `'teleport'`, or another of the mod's own moves. `distance` (1.13) is the straight-line (chord) distance in metres between the two origins, through the earth for a long teleport, not the distance along the ground. Every game coordinate an add-on kept is stale: move it with `fromOldFrame` (1.13), or convert again with `toGame` |
| `onBeamNGEarthShapesCatalog` | `shapesCatalog` | `{}` (1.15): the vegetation module loaded, the first time or afresh (a code reload): register your shapes here |

### Shapes (1.15)

The app's tiles name a group for every tree, bush, rock and piece of street furniture (`deciduous`, `eucalyptus`, `shrub`, `bench`, ...), and the mod draws each group with the shapes of its catalog, the variant nearest the item's height, scaled to it. `registerShapes` gives groups your shapes instead: a region's tree species, or a group the mod draws nothing for yet (a newer app's).

```lua
local api = rawget(_G, 'beamngEarth_api')
local function register()
  api.registerShapes('my_flora', {
    street_brushbox = { shapes = { { '/art/shapes/my_flora/brushbox_a.dae', 12.0 }, { '/art/shapes/my_flora/brushbox_b.dae', 18.0 } },
                        maxM = 900 },                 -- drawn out to 900 m
    garden_hedge = { shapes = { { '/art/shapes/my_flora/hedge_2m.dae', 2.0 } }, maxM = 250, noCollide = true },
  })
end
function M.onBeamNGEarthShapesCatalog() register() end
```

- `shapes`: `{ { shape path, its height in m }, ... }`: one or more variants, each a shape of its own (LODs as the mod's own shapes have them, `<name><pixelsize>`). Keep the variants few: each shape's first item in a session costs a load.
- A shape path is the file's full path in the game's file system, ending in `.dae` or `.cdae` (a compiled shape), without `..`; any other path refuses the registration (`false, why`), like a height that is not a positive number.
- A shape file that is not there when you register is skipped, not raised: the call still returns `true`, with the skipped paths as a second value, and the log says which. A group none of whose files are there keeps the shapes it had (the one under it, or the catalog's own).
- `maxM`: the draw distance (optional: the group's own, if the catalog has the group).
- `noCollide`: true for items the car drives through (optional: the group's own; otherwise items near the player collide).
- The latest registration of a group wins; `unregisterShapes` puts back the one under it, another add-on's or the catalog's own. Registering again under the same owner replaces your earlier registration.
- Tiles already shown keep the shapes they picked; tiles that arrive after take yours. Register from `onBeamNGEarthShapesCatalog` (it comes before the world's tiles, and again after a code reload, when the api also applies your kept registration itself). An add-on loaded later, when the event has been, calls `registerShapes` right away.

### Places (1.4)

For add-ons that need real places: a career's jobs at real businesses, a mission's pick-up and drop-off. The app
answers from the map cells it has (the places the 3D map's labels come from, every kind of them, not only the map's
icon groups); nothing is downloaded ahead of the world for it.

```lua
if api.has('places') then
  api.places(lat, lon, { radius = 2000, categories = { 'gas_station', 'car_*', 'group:food' } }, function(r)
    for _, p in ipairs(r.places) do print(p.name, p.category, p.lat, p.lon, p.open) end
    if r.next and not r.pending then --[[ the next page: opts.cursor = r.next ]] end
  end)
end
```

`opts` (all optional):

| field | |
|---|---|
| `radius` | metres, default 1000, at most 3000 (at most 25000 with `cachedOnly`) |
| `categories` | Overture `basic_category` values (`'gas_station'`, `'car_dealer'`), prefixes ending in `*` (`'car_*'`), or the 3D map's icon groups (`'group:food'`, `food` / `shop` / `lodging` / `culture` / `park` / `transit` / `education` / `health` / `fuel`); none: every kind. A place's taxonomy value counts as well as its category |
| `limit` | rows a page, default 50, at most 200 |
| `cursor` | a result's `next`: the following page |
| `minConfidence` | 0..1: only places Overture is at least this sure of (the 3D map shows 0.75 and up) |
| `buildings` | true: the footprints too (as `buildings()`) |
| `cachedOnly` | 1.8: only the map cells the app already has, so `radius` may go to 25000. It asks for no cell it does not already have on disk and no second answer comes; a radius over 3000 must name `categories`. See "A wide search over what is cached" below |

The callback gets a result for each answer: `{places, buildings, complete, pending, next, truncated, error}`.

- `places`: `{id, name, category, lat, lon, confidence, open}` each, nearest first; named places only. `id` is
  Overture's GERS id; `open` is Overture's `operating_status`
  (`'open'`, `'temporarily_closed'`, `'permanently_closed'`, `''` not known); `confidence` 0..1 or nil.
- `buildings` (asked only): `{id, lat, lon, height, levels, name, class, outline}` each, nearest first, within 500 m
  and at most 100; `height` m and `levels` nil where not mapped; `outline` the footprint's outer ring
  `{{lat, lon}, ...}` (closed, at most 200 points).
- `complete`: every map cell round the point was read. The first answer comes at once from the cells on disk; when
  some were missing, the app fetches them in the background and answers once more (`pending` true until then, at
  most about 2 minutes). The second answer is the asked page built again over every cell, the first answer's rows
  included: replace them with it rather than appending. With `cachedOnly` there is no second answer and no download
  is asked for, so a false `complete` is the final word.
- `next`: the next page's cursor, nil on the last. Pages follow the order (distance, id), so asking for the next
  page after more cells came neither repeats nor skips a row of the pages before (a nearer place come since is not
  in them).
- `truncated` (1.8): true when the box of map cells round the point held more than the app's cell cap (2048), so
  the reach was shortened to one that fits and cells inside the `radius` you asked for were left unread. `complete`
  is false with it. A radius whose box fits is never shortened and never reports this, however close to the cap it
  comes — the app counts the box rather than estimating it. The wire leaves the field out when it is false and
  `api.lua` fills in `false`, so an add-on always sees a boolean. Far north a map cell covers less ground, so the
  cap bites at a shorter reach: 25 km fits whole up to about 62 degrees, and 4.5 km is left at the Web-Mercator
  limit.
- `error`: why there are none (`'bad coordinates'`, no map data, `'timed out'`: no answer in 150 s, `'a radius over
  3000 m needs categories'`).

### A wide search over what is cached (1.8)

`cachedOnly = true` reads the map cells the app has on disk and asks for no others: it queues no background job of
its own, there is no second answer and `pending` is always false. Because it costs only what is already there,
`radius` may go to 25000 m, which is far past the 3000 m an ordinary request is held to. It finds only places the
player has already been near, so it suits an add-on that wants the few sparse places of a whole region (a career's
car dealers, a mission's truck stops) rather than one that needs every place round a point.

It is not a promise that nothing is downloaded. The app asks for no cell it does not already have, but a cell whose
stored layer turns out to be damaged is a miss like any other and is rebuilt from its sources, which may download.

```lua
if api.has('cachedPlaces') then
  api.places(lat, lon, { radius = 25000, cachedOnly = true, categories = { 'car_dealer' } }, function(r)
    -- r.pending is always false; r.complete says every cell in reach was on disk, r.truncated that the reach was cut
    for _, p in ipairs(r.places) do print(p.name, p.lat, p.lon) end
  end)
end
```

- A radius over 3000 m must name `categories`: a wide search is for sparse kinds, not for a region's places of every
  kind (`error` `'a radius over 3000 m needs categories'`). It holds down the rows the answer builds, not the cells
  the app reads: every cell in reach is read whatever the categories are, so a narrow list is the courteous thing
  rather than a cheaper one.
- `complete` false is the final answer here, not a promise of a better one: the missing cells are not asked for.
- The cell cap is 2048 map cells. The app counts the box first: a radius whose box fits is read whole, and only a
  box over the cap has its reach cut back to fit, with `truncated` saying so. The cut is concentric round the point
  and the same on every page, so paging by `next` stays right across it.
- `buildings` keeps its own 500 m reach and count of 100 whatever `radius` and `cachedOnly` say.

### The streamed world (1.12)

For mods that scan the level the way they scan a stock map: a stock level has its buildings, roads and lamps from
the moment it loads, so a mod that walks `scenetree.findClassObjects('TSStatic')` once at the level's start knows
them all. BeamNG.Earth's level has none then. Its world is streamed round the player and changes as they drive,
so a scan at the start finds nothing, and one made later goes stale as tiles come and go. 1.12 says when to look
again and has the data so a mod need not walk the scene at all.

What the scene holds, the stock way:

- Each road tile's buildings are one or more TSStatic meshes (`bld_<anchor>_<x>_<y>.cdae`, up to `_4`) in the
  SimGroup `Buildings` under `MissionGroup`, as West Coast's are. One TSStatic is a whole tile's buildings (up to
  about 300 m across), not one building. `loadedBuildings` lists the single ones in it.
- Roads and sidewalks are meshes (TSStatic `road_*`, `walks_*`, `deck_*`, `tunnel_*`, in `bngEarthRoads`), with
  few DecalRoads. The road graph is the game's own (`map.getMap()`), applied with `map.reset` as the player
  drives. `onNavgraphReloaded` is fired only when that graph really changes. A new graph with the same nodes is
  not applied again.
- Street lamps are the game's SpotLights, and traffic signals are `core_trafficSignals`' own.
- The level's `police.vehGroup.json` and info.json's `region` and `country` follow the region the player is in
  (northAmerica, europe, asiaPacific, and the USA, Germany, Italy, France or Japan as the game's traffic knows
  them). They are rewritten only when the region changes, and only at a loading moment: the level's start, a
  teleport, the 3D map open, or the car stopped for a few seconds. A border crossed while driving waits for one.
  Outside those regions the police file is removed and the game's own selection applies.

`onBeamNGEarthContentChanged(info)` comes at most once every 3 s (`api.CONTENT_GAP_S`), only in BeamNG.Earth's
level, and only after something changed. Everything that changed since the last one is merged into it:

- `kinds`: a table with `buildings = true` (drawn building meshes made or deleted), `roads` (road, sidewalk,
  deck or tunnel meshes), `collision` (colliders put in effect: sidewalks, kerbs and buildings are solid there
  now), `graph` (the road graph applied to the game's map) and `town` (the status bar's town changed). Only the
  kinds that changed are present.
- `x0, y0, x1, y1`: the box round what changed, in game coordinates. `lat0, lon0, lat1, lon1` is the same box in
  degrees. Both are nil when the box is not known: a rebase came between (the old box is in a frame that is gone),
  or only the town changed.
- `changes`: how many changes were merged into this one.

```lua
local M = {}
local api = nil
local function rescan(x, y)
  for _, b in ipairs(api.loadedBuildings(x, y, 400) or {}) do
    -- b.x, b.y, b.z (ground), b.top, b.height, b.sizeX, b.sizeY, b.dist
  end
end
function M.onBeamNGEarthContentChanged(info)
  api = rawget(_G, 'beamngEarth_api')
  if not (api and api.has('loadedBuildings')) then return end
  if info.kinds.buildings or info.kinds.collision then rescan() end   -- (nil, nil: round the player)
end
return M
```

`loadedBuildings(x, y, radius, limit)` (`has('loadedBuildings')`) returns the buildings made now round `x, y` in
game coordinates (nil for both: round the player), within `radius` m (default 300, at most 2000), nearest first, at
most `limit` (default 200, at most 2000). It answers at once from what is loaded, with no request to the app. Each
building is `{x, y, z, top, height, sizeX, sizeY, dist}`:

- `x, y`: the centre of its footprint's box.
- `z`: its lowest ground. `top`: its roof. `height`: `top - z`.
- `sizeX, sizeY`: the footprint's box along the game's x and y.
- `dist`: metres from the point to the box (0 inside).

It has no outline or kind: `buildings(lat, lon, ...)` has the map's footprints with their class. Open parking
decks, bridges and the landmark frames you can drive through are left out. It walks the loaded tiles round the point
(a few ms for 2 km of a city), so call it after `onBeamNGEarthContentChanged`, not every frame. Coordinates change at
a rebase, so do not keep them across one.

`towns(lat, lon, opts, callback)` (`has('towns')`) looks up the towns, villages and cities round a point in the
app's own copy of Overture's divisions, the same data as the status bar's town and the 3D map's town labels. The
options are `radius` (m, default 20000, at most 150000) and `limit` (default 50, at most 400). `callback(result)` is
called once with:

- `towns`: `{{name, lat, lon, class, population, dist}, ...}`, the largest first (towns with a class ahead of a
  city's districts, then by population). `class` is `'megacity'`, `'city'`, `'town'`, `'village'`, `'hamlet'`, or
  `''` for a district. `population` is 0 where it is not mapped. `dist` is in metres.
- `complete`: every map region round the point was on disk. The app reads only regions it already has for this.
  The status bar fetches the player's own region, so the player's surroundings are always there.
- `error`: `'bad coordinates'`, `'timed out'` (no answer in 150 s), and so on.

The call returns the request's id, or `nil, why`.

`collisionReady(x, y, radius)` (`has('collisionReady')`) returns true when the road tiles' colliders round `x, y`
(nil for both: the player), within `radius` m (default 0), are made and in the physics. These are the sidewalks
and kerbs, bridge decks, tunnels and buildings. It returns false while they are not, and nil off BeamNG.Earth's
level. Colliders are made near the car, so far parts of the road graph often have none yet. Something that probes
the ground with `castRayStatic` or `be:getSurfaceHeightBelow` (a raised sidewalk beside a graph edge, for example)
should not keep a miss where this is false, and should probe again after an `onBeamNGEarthContentChanged` with
`kinds.collision`. The terrain's own ground is not part of it: it is always there under the road graph's nodes.

### The ground (1.13)

A stock level's TerrainBlock covers the whole map, so `core_terrain.getTerrainHeight` and `be:getSurfaceHeightBelow`
answer the ground wherever a mod looks. BeamNG.Earth has one terrain block, about 1 km across, that follows the player;
past it the land is drawn by far tiles with no collision. There the stock queries go wrong (measured in game at
Boulder, Colorado, where the land is 1,550 to 2,950 m up within 24 km):

| call | on the block (about 500 m round the player) | past it |
|---|---|---|
| `be:getSurfaceHeightBelow(p)`, `castRayStatic` (stock) | right (terrain, and the colliders of roads, sidewalks, decks and buildings near the car) | 0: the physics has a flat surface at z = 0 there, whatever the land's height (from below it, a miss: -1e20 / the full length) |
| `be:getSurfaceHeightBelow(p)` on BeamNG.Earth's level, 1.13 | right (unchanged) | the land's height where the physics answered 0 for a point over the land (0 until it is known); `castRayStatic` unchanged |
| `core_terrain.getTerrainHeight(p)` (stock) | right | the block's floor (its lowest ground) for every point |
| `core_terrain.getTerrainHeight(p)` on BeamNG.Earth's level, 1.13 | right (unchanged) | the land's height, as `groundHeight` (the block's floor only until it is known) |
| `api.groundHeight(x, y)` | right | the land's height |

`groundHeight(x, y)` (`has('groundHeight')`) returns `z, kind`, in game coordinates of the current frame:

- `kind` is `'terrain'` on the terrain block: what vehicles drive on, the same answer as `getTerrainHeight` there.
- `'land'` past it: the land's height as the far field draws it (the app's elevation data at the resolution of the
  distance from the origin, the far field's own scale; under water the ground under it). Nothing collides there.
- `nil` off BeamNG.Earth's level, while it is not known yet, where there is no elevation data, or when a mod asks
  for too many new points at once.

It is the bare ground: buildings, bridges, roads and trees are not counted (`getSurfaceHeightBelow` stands on those
where they collide). Past the block the app is asked for the corners of a 16 m lattice round the point, and the
answer is blended between them, so a moving point gets a smooth height and the same point the same answer. A point
asked for the first time answers nil (and `getTerrainHeight` the stock answer) until the app has answered, usually a
frame or a few later; ask again then. Once known, a call costs a table lookup; the corners are kept until the origin
moves. A corner with no height (no elevation data there, or the app could not read it) is not asked again for 30 s.
About 2,000 new corners a second are asked at most, and 8,192 wait to be sent at most; past that a call answers nil
without asking, so a mod that wants a whole map at once gets it over a few seconds.

```lua
-- a storm's ground: ask every frame until it is known, keep the last answer meanwhile
local function updateGround(storm)
  local api = rawget(_G, 'beamngEarth_api')
  if not (api and api.has('groundHeight')) then return end
  local z, kind = api.groundHeight(storm.x, storm.y)
  if z then storm.z, storm.solid = z, kind == 'terrain' end   -- nil: not known yet, ask again next frame
end
```
 The game pays nothing for the heights: they come from the
app, not from rays through the drawn scene (those cost up to 50 ms the first time they cross a mesh). It costs
nothing until something calls it.

While BeamNG.Earth's level is loaded, the stock `core_terrain.getTerrainHeight` and `be:getSurfaceHeightBelow` answer
the same past the block, so mods written for stock maps find the ground without knowing about BeamNG.Earth.
`getSurfaceHeightBelow` keeps its own answer everywhere it is not that plane's 0: on the block, on colliders, for a
point under the land, from below z = 0. The land there is still not solid: something dropped on it falls to the
plane, so a mod that spawns vehicles or props far from the car should check `kind == 'terrain'` or
`collisionReady(x, y, r)` first. The engine's own `TerrainBlock:getHeight` (`core_terrain.getTerrain():getHeight(p)`)
and `castRayStatic` are unchanged.

### Things in the world across a rebase or a teleport (1.13)

Game coordinates are metres from the world's origin, and the origin moves: every few km while the player drives
(`purpose` `'rebase'`) and at every teleport. BeamNG.Earth moves its own world and every vehicle with it, in the frame
of `onBeamNGEarthRebased`. What an add-on keeps in game coordinates itself (a storm, a marker, a route, a spawn
point) does not move: unless the add-on moves it, it ends up the rebase's distance away from where it was, and after a
teleport it comes along with the player.

```lua
function M.onBeamNGEarthRebased(info)
  local api = rawget(_G, 'beamngEarth_api')
  if not (api and api.has('frameChange')) then return end
  for _, thing in ipairs(myThings) do
    thing.x, thing.y, thing.z = api.fromOldFrame(thing.x, thing.y, thing.z)
    thing.vx, thing.vy = api.fromOldFrameDir(thing.vx, thing.vy, 0)
  end
end
```

- `fromOldFrame(x, y, z)` is the same real place (latitude, longitude, height) in the new frame. It is exact while
  driving, and within a few tenths of a metre for a teleport of 500 km. It is nil before the level's second origin.
- `fromOldFrameDir` turns a direction (a velocity, a heading's vector) the way the frame turned. That is about 0.01
  degree for 1 km driven, so headings barely change while driving.
- A teleport takes the player somewhere else, but the world stays where it is. Something that belongs to the world
  (weather, a storm, a parked prop) keeps its real place. After a teleport farther than your range (`info.distance`
  more than your mod's reach, or any `purpose == 'teleport'` of more than a few km), drop it rather than move it:
  `fromOldFrame` would put it hundreds of km away in the new frame, where nothing is drawn and the game's float
  coordinates lose precision. Never move it along with the player. Something that belongs to the player (a follow
  camera, a trailer target) moves with the player instead.
- Between a rebase's two frames (`rebasing()` true) the vehicles are already moved and the event has not come: leave
  kept positions alone until it comes.
- Vehicles are BeamNG.Earth's to move: never move one in `onBeamNGEarthRebased`.

Prop "vehicles" (a model whose `info.json` says `"Type": "Prop"`: cones, barriers, a mod's debris) are moved as
vehicles are, but since 1.13 they are not treated as player cars. A player car far away gets colliders made round it,
and past 2.5 km it is saved and taken out until the player comes back. A prop gets neither: it stays where its mod
left it, with collision only where the player's own car has it.

### Place details (1.14)

For a card about one place: a drive-by info mode showing the business the player passes, a job board's employer.
`places` keeps its rows small (the map's own readers need only names and categories); `placeDetails` reads the rest
back from Overture's place tile on disk, the one the map cell was built from, for the few places an add-on shows.
(Contributed by evengineer1ng, #1566.)

```lua
if api.has('placeDetails') then
  api.places(lat, lon, { radius = 150, limit = 10 }, function(r)
    if r.pending then return end
    api.placeDetails(r.places, function(d)
      for _, p in ipairs(d.details) do print(p.name, p.address.freeform, p.phones[1], p.websites[1]) end
    end)
  end)
end
```

`places` is a list of rows from a `places` answer (or of `{id, lat, lon}`), at most 20 (`api.DETAILS_MAX`). The
callback hears once: `{details, missing, error}`. The call returns `nil, 'Companion server not connected'` when the
request could not be sent (no callback follows), and `nil, 'the app is older than this mod'` beside a BeamNG.Earth app
that does not answer it: `has('placeDetails')` is true only once the connected app's hello lists it (`apiCaps`, an
optional hello field; the protocol stays 4), so ask `has()` after the app connected, not only at load.

- `details`: in the order asked, each `{id, name, category, taxonomy, hierarchy, brand, address, phones, websites,
  socials, emails, open, confidence, sources}`. `taxonomy` is Overture's most specific category (`barber`, where
  `category` is the broader `personal_or_beauty_service`) and `hierarchy` its path from the top
  (`{'lifestyle_services', 'personal_or_beauty_service', 'barber'}`); `brand` `{name, wikidata}`; `address`
  `{freeform, locality, postcode, region, country}` (`''` where not known); `phones`, `websites`, `socials`, `emails`
  at most 4 each (links only `http(s)`); `sources` `{dataset, license}` each, for your credits.
- `missing`: the ids not found in a place tile on disk. Nothing is downloaded for this call: a place the player has
  not been near (one that was read lately may still answer from memory after its file is gone), or a world whose map cells came from the parquet copies (`BNGE_MAP_SOURCE=parquet`), has none; a
  place of a map cell the app has as a baked or compact copy, without Overture's place tile beside it, is missing too.
- `sources`' `license` may be `''` (Overture's list does not always name one).
- One answer, at once (a tile decodes in ~30 ms, and the app keeps the last 24): no `pending`, no paging. An answer
  that never comes is heard after `api.DETAILS_TIMEOUT_S` (30 s) with `error` `'timed out'`.
- The text is Overture's as it is: cleaned of control characters and capped at 200 characters, but not checked.
  Show it as text, never as markup, and let the player open a link rather than opening it for them. Every value is
  a string (or a list of strings), `confidence` a number or nil.

### Place photos (1.16)

`placePhotos` gets a photo of each place an add-on shows: the app looks it up, downloads it, shrinks it to at most
640 x 420 and writes it as a JPEG under the game's `/temp/beamngEarth/photos/`, so a UI app shows it by its path
(the game's UI browser may not fetch anything from the internet itself).

**Off until the player allows it.** Each lookup sends the place's position to Wikimedia Commons, and to
Mapillary with a token (the name is not sent: the app compares it with the titles Commons answers with, on the player's
computer), so photos only come once the player turns on **Settings > Interface > Photos of places for
add-ons** (`addonPhotos`, off by default). Until then `placePhotos` returns `nil, api.PHOTOS_OFF` (a sentence naming
that setting) and nothing is sent; `api.placePhotosAllowed()` says whether it is on, so an add-on can tell the player
where to turn it on. `has('placePhotos')` does not depend on the setting, only on the connected app. The app reads the
player's saved setting itself too, when a request arrives and before every request to a photo service: a message sent
past this API, or a batch still running when the player turns photos off, ends with `error` `PHOTOS_OFF`. (An add-on is
game Lua with the player's rights: this keeps honest add-ons and mistakes within the player's choice, it is no sandbox.)

Two sources:

- **Wikimedia Commons**: a file within 120 m whose title names the place (half the name's words, and not only the
  kind of place: "church" alone never matches; names in any script). `fx` is 0.5, `zoom` 1.
- **Mapillary** street-level photos, only with `opts.mapillaryToken`, the **player's own** client token (from their
  Mapillary account's developer page; never ship one in an add-on): the photo taken from the road that faces the place
  best. `fx` (0-1) says where across the picture the place should be (phone positions are often 5-10 m off: lean a crop
  that way, no more than `zoom`). The app sends the token to Mapillary's API in a request header and nowhere else, and
  keeps it in no file or log. While the app records its game connection for debugging (`BNGE_HOST_RECORD`) the mod does
  not pass the token on, so only Commons answers.

```lua
if api.has('placePhotos') and api.placePhotosAllowed() then
  api.placePhotos({ { id = row.id, lat = row.lat, lon = row.lon, name = row.name } },
    { mapillaryToken = myPlayersToken }, function(r)
      for _, p in ipairs(r.photos) do
        -- p.file '/temp/beamngEarth/photos/<name>.jpg'; p.by, p.year, p.source, p.sourceUrl, p.licence, p.licenceUrl
      end
    end)
end
```

- `photos`: `{id, file, source, by, year, licence, licenceUrl, sourceUrl, modified, fx, zoom}` each. **Show the credit
  with the photo**: `by`, `source` and `licence`, with `sourceUrl` (and `licenceUrl` where there is one) as links.
  Mapillary's terms also ask for its logo and a link back. The licences are the photographers' (CC BY, CC BY-SA, CC0 or public
  domain on Commons, CC BY-SA on Mapillary); `modified` is true because the app made the picture smaller, which CC BY
  and CC BY-SA ask you to say. All of it is text from outside: show it as text, never as markup.
- `missing`: the places with no photo to be had now. A photo is kept 30 days and "none" 7 days, by position, name and
  whether a token was given; a source that did not answer is asked again next time. A file you were just given stays
  for at least 10 minutes: do not store its path.
- One answer, after the downloads (a few seconds the first time, then from disk). The app stops asking after 45 s
  (`error` `'timed out'`, with the photos it has); an answer that never comes is heard after `api.PHOTOS_TIMEOUT_S`.
- Limits: 8 places a request, and for each add-on (its Lua file) 2 requests waiting and 60 places in 10 minutes
  (`api.PHOTOS_PENDING`, `PHOTOS_WINDOW_PLACES`, `PHOTOS_WINDOW_S`): past them `nil` and a reason starting `busy`. The
  app takes 6 batches at once from all add-ons; one more is answered with an `error` starting `busy`.

Version numbers 1.9 and 1.10 are held for the open pull request #1249. 1.11 was held for #1566; its place details
came as 1.14, after 1.12 and 1.13, so 1.11 stays unused. So those additions are 1.12, the ground and frame calls
1.13, place details 1.14, the shapes 1.15 and place photos 1.16. Check `has()` rather than the number.

Next for v1.x (proposals): `session` events (BeamMP join / leave), the player's own settings that matter to
add-ons (units), an add-on panel inside the Add-ons page, and road information at the player (the road's name and
class from BeamNG.Earth's map data).

## Companion feed

`server/companionfeed.py`, on by default for this computer only (`--companion-feed local`; `lan` also answers the
local network, `off` turns it off; port `--companion-port`, 47615). Read-only, GET only:

| path | answer |
|---|---|
| `/v1/info` | `{"api": 1, "app": "<version>"}` |
| `/v1/pose` | `{"ok", "lat", "lon", "speed", "ve", "vn", "bearing", "anchorId", "t", "age"}` or `{"ok": false}` |
| `/v1/stream` | server-sent events: one `data: <pose>` per pose (about two a second), a keep-alive comment every 15 s |

`bearing` is the velocity's direction (null below 0.5 m/s); `ve`, `vn` are in the world's frame. Only requests that
name this computer in their Host header are answered in `local` mode (a web site whose name points at 127.0.0.1
cannot read it), and web pages of other origins can read the answers only when a registry entry lists their origin
(`feedOrigins`). It replaces Live GPS's relay: no `-bngeport` launch option, nothing between the game and the world
server.

## Proposals for the first two authors (drafts for the user to pass on)

**MadMerick01 (Trucking):**

1. Use `beamngEarth_api` in `earthAdapter.lua` when it is there (version 1), and keep the current sources as the
   fallback for older Earth versions. A local copy of the adapter changed this way (about 60 lines: `sampleApi`, and
   `placeNames` / `setDestination` / `teleport` through `api.place` / `api.gpsSet` / `api.teleport`) passes a test
   against the real `api.lua`; `tools/check_earth_versions.py` would then only need to check `api.version()`.
2. `onBeamNGEarthRouteArrived` and `onBeamNGEarthTeleported` could replace polling for arrival and for the end of a
   teleport ("earth_starting").
3. Keep the asset name `worldwide-trucking-dangerous-contracts.zip` stable (the page finds it by name) and tell us if
   it changes; the old names `earth-freight-sim.zip` / `earth_freight.zip` are removed on install, as the README asks.
4. Release notes: the folded `<details>` part is cut by the page (each build is shown on its own); a short first
   section per build reads best there.
5. The Street View page opens a local `127.0.0.1` address through a file in the settings folder and
   `Engine.Platform.openFile`, because `openWebBrowser` refuses it. That works; if they want, the companion server's
   `open_page` could open add-on pages too (it opens only listed addresses).

**Leopri2008 (Live GPS):**

1. Read the position from the companion feed (`http://127.0.0.1:47615/v1/stream` or `/v1/pose`) instead of the
   relay: no `-bngeport 47614` launch option, and the script is no longer in the game's connection to the world
   server (when the relay stops, the world stops loading today). The pose has the same fields it reads now (`lat`,
   `lon`, `speed`, the frame velocity `ve`/`vn`, `anchorId`).
2. A packaged program in the releases (a Windows .exe, a Linux AppImage), so players without Python can use it and
   the Add-ons page can start and stop it later (phase 3).
3. Security of its own HTTP server: it listens on every address (0.0.0.0:47700) with `Access-Control-Allow-Origin: *`,
   and `POST /reset`, `/fog/edit`, `/fog/reset` take no token: any web page open in the player's browser can reset
   their trip and fog of the world (a cross-site request), and anyone on the network can read the position. A
   Host / Origin check like the feed's and a token for the POSTs would close that. Nothing malicious was found in
   v1.3.
4. Asset names: the script's name changes per release (`bne_live_coords.v1.3.py`, `bne_live_coords-v1.2.py`); one
   stable name (or a stable pattern) makes it easy to offer the right file.

## Status and phases

- Phase 1 (done in code, not yet tried in game): registry, GitHub fetch and cache, list and detail pages with the
  README and changelog.
- Phase 2 (done in code, not yet tried in game): install / update / turn off / on / remove for game mods, the notice,
  the checks.
- Phase 0 (API v1): `beamngEarth_api` and the companion feed implemented with tests; the proposals above to send.
- Phase 3: companions (Live GPS) started and stopped from the page once it ships a packaged program; `link` add-ons.
- Phase 4: `beamng-earth-addon.json` manifests in the add-ons' repos; the registry online in the BeamNG.Earth-data repo (done in 1.9.0).

## Changes apply without restarting the game

The game's mod manager runs a mod's `modScript.lua` files when it mounts or turns on a mod, but an extension that is
already loaded stays loaded: turning a mod off or removing it unloads nothing, and after an update `extensions.load`
of the old (still loaded) extension does nothing. So with every hand-over the server sends the mod's code as it reads
it from the zip (`addonrun.mod_code`: its own GE extensions `lua/ge/extensions/a/b.lua` -> `a_b`, their module names,
whether it has `ui/` files), and the mod (`addons.lua`):

- before an **update**, **Turn off** or **Remove**: unloads those of its extensions that are loaded and forgets its
  required modules (`package.loaded`), so the new version's code is what runs (or none);
- on **Install**, **Update** and **Turn on**: the mod manager runs its modScripts, which load the new code;
- when it has UI files: reloads the UI a moment later (`reloadUI`), so its apps appear or go.

BeamNG.Earth's own extensions are never unloaded. A mod's files that replace the game's own (`lua/ge/extensions/core/...`:
found from the game's folder, `BNGEARTH_GAME_DIR`) are not unloaded live: the page asks for a restart for those, and
for vehicle Lua says it applies when the vehicle is spawned again.

## Programs beside the game (companions)

A `companion` entry with `run` options is installed and run from the page:

| run field | meaning |
|---|---|
| `args` | arguments (`--feed`) |
| `page` | its own web page on this computer (`http://127.0.0.1:<port>/...`): the **Open its page** button |
| `port` | the port it serves |
| `lan` | it serves the player's Wi-Fi too (a phone): the page shows the address to type there |

Install copies the release's Python file (checked against GitHub's SHA-256) into `<data>/addons/<id>/`. **Start** runs
it with BeamNG.Earth's own Python (`BeamNG.Earth --run-addon FILE ARGS`; the dev tree: `python3 launcher.py
--run-addon ...`), so players need no Python, with the companion feed's address in `BNE_FEED`; it ends with the server,
and its output goes to `run.log` beside it. Its environment is the server's, without the variables meant for the
server's own workers only (`childenv.WORKER_ONLY`: the DEM answer ledger's key). **Starts with BeamNG.Earth** starts
it when the server starts. A companion
entry without `run` is downloads only.

### Permission to run a program

| where the entry comes from | asked |
|---|---|
| BeamNG.Earth's own list (online or bundled) | no |
| the local list, written by hand or by a setup program | no |
| Add from GitHub (`added: true` in the local list) | once per repository |

The question is a window of the system's, outside the game (`apppaths.confirm`: a small form on Windows, a text box
in zenity or kdialog on Linux), before the download, at **Start**, or when the app starts for a program that starts with
it. It names the repository and the file; no answer within 75 seconds counts as no. To allow it on Windows, tick the
box, then press **Allow** (the window takes input from 3 seconds after it opens). On Linux, type the word `allow` and
press Enter; anything else, or an empty box, is a No (on a Steam Deck in Desktop Mode, Steam + X opens the keyboard).
A Yes covers that repository's later installs, updates and starts, and is kept in `<data>/approvals.json`
(`apppaths.Approvals`).
**Remove** stops the program, forgets the Yes, then deletes the files; when the Yes cannot be taken back (a full disk),
the files stay and the page says to press Remove again. So it does when a file cannot be deleted (on Windows, one that
another program has open): the program then stays listed as installed. Only the program's own folder is deleted: links
in it go, not what they point to. A **Remove** pressed while the question is open wins over its
answer: no Yes is kept and nothing starts. Pressed during an **Install** or **Update** (GitHub being read, the
download), it ends that too: no question opens after it and no file is put in place, also when the Yes could not be
taken back (the copy installed before stays, stopped). Taking an added entry off the list ends its question and its
install in the same way and keeps no Yes; when that cannot be saved, the entry stays on the list. Files still in the
program's folder then (its own data, when its program file is missing or `installed.json` is damaged) stay, without
`installed.json`: added again, it is not installed and is asked about as if new. After a No the
same question comes again only once BeamNG.Earth itself was closed and started again, and that program's **Starts with
BeamNG.Earth** is turned off if the No was given at the app's start; a question left unanswered can be asked once more.
The notice's agreement in the game (`consent`) is separate and does not count as this permission.

Where no window can be shown (Steam's Game Mode, a desktop without zenity and kdialog), start BeamNG.Earth once in
Desktop Mode and press the button there, or start it once with `--allow-addon OWNER/NAME`. A permission given once
holds there too.

Each install records the file's source in the add-on's `installed.json` (`source`: repository, SHA-256, `added`), and
every start (`addonrun.Runner.start`, its `allow` check) compares the file on disk with it and with the entry's
repository. A copy without a matching record (installed by an older version, changed since, or its entry replaced by
another repository's) gets one when its SHA-256 is that of the entry's local file or of one of its repository's last
releases; otherwise it does not start until **Update**, which the page offers for a changed file of the latest release
too (the add-on's own data stays). While GitHub cannot be reached for that check, the copy stays off and **Start** says
so; it is checked again at the next **Start**, or when the app starts for a program that starts with it. When GitHub has
no such repository any more, **Start** says that instead.

For authors: `uiAddonInstall(id, true)` and `uiAddonManage(id, 'start')` work as before. While the window waits the
add-on's status stays `progress` (with a text that says so), for up to about 80 seconds more than the download takes; a
No arrives as `error` with a readable text.

## The local list (try an add-on first)

`<data>/addons/local.json` (Linux: `~/.cache/beamng-earth/addons/local.json`; Windows:
`%LOCALAPPDATA%\beamng-earth\addons\local.json`), the registry's format, each entry with `local: {file, tag}`
(an absolute path on this computer). Shown with a **Local** badge; an entry with a registry id takes that one's place
(a changed copy tried before its author releases it); its file is installed with its own SHA-256, and GitHub's releases
still make its changelog. Only that file can add local entries. The file must be outside the game's user folder.

Example: Live GPS with its `--feed` mode (reads the position from the companion feed instead of the relay, so no
`-bngeport` launch option):

```json
{"format": 1, "addons": [{"id": "live-gps", "name": "BeamNG.Earth Live GPS", "author": "Leopri2008",
  "repo": "Leopri2008/BeamNG.Earth-LiveGPS", "kind": "companion", "summary": "...", "licence": "...",
  "asset": "^bne_live_coords.*\\.py$",
  "local": {"file": "/path/to/bne_live_coords.py", "tag": "v1.3-feed"},
  "run": {"args": ["--feed"], "page": "http://127.0.0.1:47700/map", "port": 47700, "lan": true}}]}
```

## Options (an add-on's own settings)

An add-on declares its options and the page's **Options** tab shows them. The declaration comes from its list entry
(`options`), else from a `beamngEarth_addon.json` the author ships (a game mod: at its zip's top; a repository
added from GitHub: at its root):

```json
{"options": [
  {"key": "port", "label": "Port", "type": "int", "default": 47700, "min": 1024, "max": 65535, "arg": "--port",
   "help": "The port its live map and the phone app use."},
  {"key": "units", "label": "Units", "type": "choice", "choices": ["km/h", "mph"], "env": "BNE_UNITS"},
  {"key": "fog", "label": "Fog of the world", "type": "bool", "default": true, "arg": "--fog"}
],
 "run": {"args": ["--feed"], "page": "http://127.0.0.1:{port}/map", "lan": true}}
```

| field | meaning |
|---|---|
| `key` | `[a-z][A-Za-z0-9_]*`, at most 16 options |
| `type` | `int` (with `min` / `max`), `bool`, `text` (200 characters; with `arg`, not one that begins with `-`), `choice` (with `choices`) |
| `label`, `help` | what the tab shows |
| `default` | its value until the player changes it (checked like any value) |
| `arg` | a program beside the game gets `arg value` (a bool: `arg` alone when on) |
| `env` | ... and / or this environment variable (names starting with `BNE_` only) |

The values are kept in `<data>/addons/<id>/options.json`; each saved value is checked against its option. A running
program is restarted with them when they are saved; its `run.page` may name them (`{port}`), so **Open its page** and
the Wi-Fi address follow. A game mod reads them with `beamngEarth_api.addonOptions(id)` (`{key = value}`, the
defaults until saved; API 1.1, `has('options')`) and hears of a change through `onBeamNGEarthAddonOptions(info)`
(`info.id`, `info.values`) or `api.on('addonOptions', fn)`.
