-- BeamNG.Earth settings: GE extension 'beamngEarth_settings' and the module the other parts read
-- (docs/DEVTOOLS.md "Pause-menu integration"). The pause menu has a "BeamNG.Earth" tab with a button
-- per settings page (ui/ui-vue/mods/beamngEarth/index.js, EarthSettingsPage.vue); the pages read and
-- writes everything here through the bridge (bngApi.engineLua, as the user's taa_standalone mod):
--   beamngEarth_settings.uiState()             -> { settings, schema, status, dev }
--   beamngEarth_settings.uiSet(key, value)     -> { ok, value, error } (validated, saved, applied)
--   beamngEarth_settings.uiReset()             every setting back to its default
--   beamngEarth_settings.uiDevSet(name, on)    beamngEarth_settings.uiDevPreset(name)  (dev tools)
--   beamngEarth_settings.uiCacheClear()         -> { ok, error } (the server's download cache)
--   beamngEarth_settings.uiPathSet(what, pick, path) -> { ok, error } (the cache folder, the BeamMP launcher)
--   beamngEarth_settings.setPageExists(true)   (index.js, once the button is registered)
--   beamngEarth_settings.uiPlaces() / uiPlaceAddHere(name) / uiPlaceAdd(name, "lat, lon") /
--     uiPlaceRename(id, name) / uiPlaceDelete(id) / uiPlaceGo(id) / uiPlaceGoText("lat, lon") /
--     uiPlaceGoRecent(i, lat, lon)  -> { ok, error, places, recent, cannotGo, here, warning }  (places.lua;
--     saved in places.FILE, apart from the settings)
-- Values persist in FILE (jsonReadFile / jsonWriteFile, as taa_standalone). Every default is
-- today's behaviour, so a missing or broken file changes nothing. The dev overlays themselves are
-- per session (DEVTOOLS.md "State persists per session only"); only their parameters persist here.
--
-- The imgui window (ui.lua) becomes a compact status HUD once the page exists, hidden at level
-- start unless `hudVisible` is on (the page itself is the place for settings then). Whether the
-- page exists: index.js reports it, and the pause menu's registry is asked too (load order of the
-- UI and the Lua extensions does not matter). Without the page the window stays as before.

local M = {}

local rebase = require('beamngEarth/rebase')
local ui = require('beamngEarth/ui')
local net = require('beamngEarth/net')
local credits = require('beamngEarth/credits')
local places = require('beamngEarth/places')

M.FILE = '/settings/beamngEarth.json'
M.VERSION = 5     -- 2: town signs on by default (a version-1 file's townSigns = false was the old default: on)
                  -- 3: road signs off by default, a real switch (a version-2 file's roadSigns = true was the hidden default)
                  -- 4: the generated ground by default (groundSource; a version-3 file's expGenGround = false was the
                  --    Experimental switch's default, not a choice of the photos: server srvrestart.GROUND_SOURCE_SINCE)
                  -- 5: road signs, guard rails at drops, rock faces and the weather switches but New puddles (server)
                  --    on by default, also the Weather page's New puddle look (M.DEFAULT_ON, M.CLIENT_DEFAULT_ON; a version-4-or-
                  --    older file's false was the old default: server experimental.DEFAULT_ON / DEFAULT_ON_SINCE)
-- The Experimental switches on by default, each with the version that made it so (tq279, the user 2026-12-04; server
-- experimental.DEFAULT_ON_SINCE, the same table): a file older than that had it off as the old default, so M.load turns
-- it on there once; a false saved in a file of that version or newer is the player's choice and stays. A switch made
-- default-on later gets its own (higher) version here, so the earlier ones' saved offs stay (Codex r277 #8)
M.DEFAULT_ON = { roadSigns = 5, expDropRails = 5, expCliffWalls = 5,
  expWinter = 5, expWetRoads = 5, expLeafCycle = 5, expLocalSnow = 5, expLocalRoadState = 5 }
-- (the weather switches joined version 5, the user 2026-12-04: "Turn all on for 1.11"; New puddles (server),
-- expPuddlesV2, stays off: a keyed build switch, on by default it would move the decision archives' key. Not server
-- switches but on by default from the same version, with the same migration: the Weather page's New puddle look)
M.CLIENT_DEFAULT_ON = { weatherPuddleLook = 5 }
-- The Experimental switches that need another (server experimental.NEEDS, FEATURES' third field; server
-- tests/test_srvrestart.py checks the two): with the needed one off (Winter; Road signs for the Dutch signs) they are not
-- in effect, their own choice kept for when it is on again; the page hides their rows and the restart status compares
-- the values in effect (Codex r279-weather P2).
M.NEEDS = { expNlRoadSigns = 'roadSigns', expLeafCycle = 'expWinter', expLocalSnow = 'expWinter',
  expLocalRoadState = 'expWinter' }
-- Pure: a copy of values with each M.NEEDS switch as in effect (off while the switch it needs is off): what the world
-- server reports at its start (srvrestart.view: experimental.effective), so the two compare alike.
function M.effectiveValues(values)
  local out = {}
  for k, v in pairs(values or {}) do out[k] = v end
  for k, need in pairs(M.NEEDS) do
    if out[k] ~= nil and out[need] == false then out[k] = false end
  end
  return out
end
M.BUTTON_ID = 'beamngEarth-settings' -- index.js: the pause tab's first page button (earthSettingsStore.js pageId)
M.LEVEL_ID = 'beamng_earth'

-- key -> { kind = 'number'|'bool'|'enum', default, min, max, values, label }. Order = ORDER.
M.SCHEMA = {
  -- the quality presets (M.PRESETS; the user, 2026-10-28: "proper quality presets", picked from the hardware on the
  -- first run: M.detectQuality); 'custom' once a knob is changed away from every preset
  quality = { kind = 'enum', default = 'auto', values = { 'auto', 'low', 'medium', 'high', 'ultra', 'extreme', 'custom' },
    label = 'Quality' },
  -- tree density (trees.lua QUALITY_LEVELS: ranks and tile caps) and draw distance (DISTANCES: the rings and the
  -- server's tree tile reach), split 2026-10-28 (the user: "give player much more control in the graphics settings")
  trees = { kind = 'enum', default = 'normal', values = { 'lowest', 'low', 'medium', 'normal', 'high', 'ultra', 'extreme' },
    label = 'Tree density' },
  treeDistance = { kind = 'enum', default = 'normal', values = { 'nearest', 'near', 'medium', 'normal', 'far', 'farther', 'max' },
    label = 'Tree draw distance' },
  streetLampBrightness = { kind = 'number', default = 100, min = 0, max = 100, debounceSave = true, label = 'Street lamp brightness (%)' },
  streetLampGlow = { kind = 'number', default = 100, min = 0, max = 100, debounceSave = true, label = 'Street lamp glow (%)' },
  streetLampBeam = { kind = 'number', default = 100, min = 50, max = 150, debounceSave = true, label = 'Street lamp beam width (%)' },
  -- the small props' draw distance (trees.setPropDistance: shrubs, doors, street furniture, signs, lamps and poles
  -- shown farther out; tq383 stage 1): opt-in, set by settings.set or a prepared file only. Not in a preset, not on
  -- the settings page (earthSettingsStore.js has its own list), the file's version unchanged; 'normal' is the old code
  propDistance = { kind = 'enum', default = 'normal', values = { 'normal', 'far', 'farther' },
    label = 'Prop draw distance' },
  -- Draw-only strips over the block's outer ring of holes (rimskirt.lua), budgeted by the governor. Opt-in, in no
  -- quality preset: not yet judged in a game with every quality level
  rimSkirt = { kind = 'bool', default = false, label = 'Fill terrain gaps' },
  nightLights = { kind = 'enum', default = 'normal', values = { 'few', 'normal', 'many' }, label = 'Street lamp lights' },
  -- the road surface's wear (server roadwear.py, the message road_wear): off; basic (a concrete road's joints, grassy
  -- edges on country roads); full (also crack lines, patches, potholes, oil spots, autumn leaves; the tyre polish, crack
  -- networks and manholes only with the server's BNE_WEAR_STRIPS=on). Part of the
  -- road mesh: no objects of their own
  roadDetail = { kind = 'enum', default = 'full', values = { 'off', 'basic', 'full' }, label = 'Road surface detail' },
  distantTraffic = { kind = 'bool', default = false, label = 'Distant traffic lights' },    -- (off by default: its fps cost, PR #641)
  distantTrafficWithoutTraffic = { kind = 'bool', default = false, label = 'Distant lights without traffic' },
  distantTrafficQuality = { kind = 'enum', default = 'high', values = { 'low', 'medium', 'high' },
    label = 'Distant traffic quality' },
  -- the far field's terrain detail: the server's K table times M.TERRAIN_DETAIL (the 'graphics' message's lodScale)
  terrainDetail = { kind = 'enum', default = 'normal', values = { 'low', 'normal', 'high', 'ultra', 'extreme' },
    label = 'Terrain detail' },
  -- the far field's screen-space LOD (the 'graphics' message's lodPx; server farfield.View): the largest jump of the
  -- distant ground allowed on screen when a piece switches detail, in pixels of this screen and field of view. 0: off
  -- (the distance rule above alone); with it on, smooth ground stays coarser and rough ground finer to keep under it
  lodPx = { kind = 'number', default = 0, min = 0, max = 8, label = 'Terrain pixel error (px, 0: off)' },
  -- how far the far buildings, the skyline and the far bridges reach (M.BUILDING_DISTANCE: buildingScale)
  buildingDistance = { kind = 'enum', default = 'normal', values = { 'near', 'normal', 'far', 'max' },
    label = 'Building draw distance' },
  -- the drawn terrain block's aerial photo (px over the 1 km block; terrain.setPhotoSize, the server's photoPx):
  -- from the next level load
  groundPhoto = { kind = 'enum', default = '2048', values = { '1024', '2048', '4096' }, label = 'Ground photo resolution' },
  -- Cliff-only startup controls; available only after the server opts in with BNE_CLIFFS.
  naturalCliffs = { kind = 'bool', default = true, label = 'Natural cliffs' },
  cliffRoadCuts = { kind = 'bool', default = true, label = 'Road-cut cliffs' },
  cliffTextures = { kind = 'enum', default = 'bundled', values = { 'bundled', '4k' }, label = 'Cliff textures' },
  cliffDetail = { kind = 'enum', default = 'normal', values = { 'low', 'medium', 'normal', 'high', 'extreme' }, label = 'Cliff detail' },
  -- the physics ground's grid (m between the terrain block's samples; GitHub #943): '2' the lighter ground of the Low and
  -- Medium presets (512² samples a km, a quarter of the data at each block swap), '1' the stock maps' resolution. The
  -- server reads it when it starts (launcher.start_server: BNGE_GROUND_SQUARE), so it holds from the next start
  groundGrid = { kind = 'enum', default = '1', values = { '2', '1' }, label = 'Ground grid (m)' },   -- (least to most)
  -- where the ground's colour comes from (the user, 2026-11-27: "Also I want to make generated ground default"; server
  -- genground.py): 'generated' from 10 m satellite colour and the map, no 1 m photo downloads (the default; the
  -- Experimental "Generated ground" before), 'photos' the 1 m aerial photos (BNE_GEN_GROUND=off). The server reads it
  -- when it starts (launcher.start_server, srvrestart.apply_ground_source), so it holds from the next start
  groundSource = { kind = 'enum', default = 'generated', values = { 'generated', 'photos' }, label = 'Ground' },
  -- the drawn terrain block's own sun shadows (terrain.lua setCastShadows; the user, 2026-11-16, "a visible border
  -- between the collision ground and the no collision ground. noticeable in mountain areas": the far tiles past its edge
  -- cast theirs, the block did not, so a ridge's shadow stopped at the block's edge and its shaded slopes were lit). Each
  -- block move redraws the sun's cached shadow map (~6-14 ms once): off on the Low and Medium presets
  terrainShadows = { kind = 'bool', default = true, label = 'Ground shadows' },
  -- the grass's reach (groundcover.lua DISTANCE)
  grassDistance = { kind = 'enum', default = 'normal', values = { 'near', 'normal', 'far' }, label = 'Grass draw distance' },
  -- the engine's shape detail in our level (enginepref.lua: $pref::TS::detailAdjust; 'game': the game's Mesh Quality)
  objectDetail = { kind = 'enum', default = 'game', values = { 'game', 'low', 'normal', 'high', 'ultra', 'extreme' },
    label = 'Object detail' },
  -- not on the page: what the first run's detection found ("Steam Deck: Medium")
  qualityDetected = { kind = 'string', default = '', maxLen = 120, label = 'Detected hardware' },
  rebaseDistance = { kind = 'number', default = rebase.DEFAULT_DISTANCE, min = rebase.MIN_DISTANCE,
    max = rebase.MAX_DISTANCE, label = 'Rebase distance (m)' },
  viewDistanceMode = { kind = 'enum', default = 'horizon', values = { 'fixed', 'horizon' }, label = 'View distance' },
  viewDistanceKm = { kind = 'number', default = 100, min = 1, max = 1000, label = 'Fixed view distance (km)' },   -- (1 km: players asked for under 20, 2026-11-14)
  hazeStrength = { kind = 'number', default = 0, min = 0, max = 1, label = 'Distance haze (placeholder)' },
  skyMode = { kind = 'enum', default = 'real', values = { 'real', 'manual' }, label = 'Sky' },
  seasonDate = { kind = 'string', default = 'real', label = 'Season date' },
  clouds = { kind = 'bool', default = true, label = 'Clouds' },
  -- the Weather page (weather.lua; the weather plan 2026-11-24, phase A): Real, a preset or Off ('manual': the game's
  -- own controls, as before), the preset, its intensity, the change speed, the drops on screen, the rain visibility, the
  -- parts of the real weather kept and the fog cap
  weatherMode = { kind = 'enum', default = 'real', values = { 'real', 'preset', 'manual' }, label = 'Weather' },
  weatherPreset = { kind = 'enum', default = 'rain', values = { 'clear', 'fewclouds', 'cloudy', 'overcast', 'drizzle',
    'rain', 'heavyrain', 'storm', 'fog', 'lightsnow', 'snow', 'blizzard', 'sleet', 'freezingrain', 'hail' },
    label = 'Weather preset' },
  weatherIntensity = { kind = 'number', default = 1, min = 0, max = 1.5, label = 'Weather intensity' },
  weatherChange = { kind = 'enum', default = '60', values = { '0', '30', '60', '120' }, label = 'Weather changes take (s)' },
  weatherPrecip = { kind = 'bool', default = true, label = 'Show rain and snow' },
  rainVisibility = { kind = 'number', default = 1.3, min = 0.5, max = 2.5, label = 'Rain visibility' },
  -- weather phase B: the storm light (darker under a storm deck), lightning and thunder, the rain streaks, the wet look
  weatherStormLight = { kind = 'bool', default = true, label = 'Storm light' },
  weatherLightning = { kind = 'bool', default = true, label = 'Lightning and thunder' },
  weatherStreaks = { kind = 'bool', default = false, label = 'Rain streaks' },
  weatherWetLook = { kind = 'bool', default = true, label = 'Wet look' },
  -- the grip follows the weather shown (wet, damp roads) and aquaplaning in its puddles and heavy rain (the user,
  -- 2026-11-26: "yes, plus deep-water aquaplaning")
  weatherWetGrip = { kind = 'bool', default = true, label = 'Wet road grip' },
  -- the puddle plan R1 (~/bnge-tests/puddles/PLAN_FINAL.md, D10: off until the in-game review; on by default since version 5,
  -- M.CLIENT_DEFAULT_ON, the user 2026-12-04): puddles that look like
  -- water (the sky mirrored) and fill by how much it rained (wetstate.lua's one wet state, also the wet look's and the
  -- grip's), no rain film under cover
  weatherPuddleLook = { kind = 'bool', default = true, label = 'New puddle look' },
  -- the weather sounds: the mod's pre-recorded files, or played live by the world server (native/weathersynth;
  -- liveaudio.lua), which falls back to the files by itself when the live sound fails (the user, 2026-11-25)
  weatherSoundSource = { kind = 'enum', default = 'prerecorded', values = { 'prerecorded', 'live' }, label = 'Weather sounds' },
  -- the thunder: generated (the physical model, method B; the user's pick, 2026-11-25) or recorded (CC0 field
  -- recordings layered, the grain bank; the user: "also keep and update the recording mix method and add a setting
  -- switch between the 2"), for the files and for the live sound
  weatherThunderSound = { kind = 'enum', default = 'generated', values = { 'generated', 'recorded' }, label = 'Thunder sound' },
  -- the rain: generated (the physical model's loops) or recorded (CC0 field recordings mixed by weathersynth's texture
  -- renderer; the user, 2026-11-26: "use a similar method ... for the other weather sound effects"), files and live
  weatherRainSound = { kind = 'enum', default = 'generated', values = { 'generated', 'recorded' }, label = 'Rain sound' },
  -- the wind: generated (windsynth.rs) or recorded (CC0 field recordings; the user, 2026-11-26: "Let people switch
  -- between recorded and generated"), thunder's default
  weatherWindSound = { kind = 'enum', default = 'generated', values = { 'generated', 'recorded' }, label = 'Wind sound' },
  realClouds = { kind = 'bool', default = true, label = 'Real clouds' },
  realFog = { kind = 'bool', default = true, label = 'Real fog' },
  realWind = { kind = 'bool', default = true, label = 'Real wind' },
  realPrecip = { kind = 'bool', default = true, label = 'Real rain and snow' },
  fogLimit = { kind = 'enum', default = '0', values = { '0', '200', '500', '1600' }, label = 'Thickest fog (m, 0: real)' },
  realGravity = { kind = 'bool', default = true, label = 'Real gravity' },
  -- the station finder's prompt when the fuel or charge runs low (finder.lua; the user, 2026-11-09)
  lowFuelPrompt = { kind = 'bool', default = true, label = 'Low fuel prompt' },
  -- (the map's cruise buttons, uiGpsSpeedOffset; in mph whatever the unit shown)
  autodriveSpeedOffsetMph = { kind = 'number', default = 0, min = -100, max = 100,
    label = 'Autodrive speed offset (mph)' },
  -- grass and shrubs on the surface layers (groundcover.lua; needs the server's --surface on)
  groundCover = { kind = 'bool', default = true, label = 'Grass and shrubs' },
  groundCoverDensity = { kind = 'enum', default = 'normal', values = { 'low', 'normal', 'high' }, label = 'Grass density' },
  -- the vegetation tiles' rocks and boulders (trees.lua groups rock, desert_rock; GitHub #5, after PR #321)
  rocks = { kind = 'bool', default = true, label = 'Rocks' },
  -- power plants (plantstream.lua, plumes.lua; devo343's Earth Power Plants built in, 2026-11-27): the plants' steam
  -- plumes, their generic buildings where the map has none, their aviation lights; plumeDetail: the plumes' per-frame
  -- budget (the quality presets set it)
  -- (on by default: the user, 2026-11-28, after the Deck A/B: +0.03 ms average, +0.5 ms p95 at medium detail)
  powerPlants = { kind = 'bool', default = true, label = 'Power plants' },
  plumeDetail = { kind = 'enum', default = 'high', values = { 'low', 'medium', 'high' }, label = 'Steam plume detail' },
  -- roads near the player (roads.lua; the server's --roads on)
  roads = { kind = 'bool', default = true, label = 'Roads' },
  -- exit, overhead and merge signs and Interstate mile markers along highways (roads.lua sign tiles; server
  -- signstream.py, from cody196's PR #363), and the German Autobahn signs (server deautobahn.py); needs Roads
  highwaySigns = { kind = 'bool', default = true, label = 'Highway signs' },
  -- the paved roads painted into the ground photos in a colour of the player's (server roadappearance.py reads it at its
  -- start; antslake, PR #1669): 'original' paints as before
  roadAppearance = { kind = 'enum', default = 'original', values = { 'original', 'darkGray', 'charcoal', 'almostBlack', 'custom' }, label = 'Road appearance' },
  roadColor = { kind = 'hex', default = '#555555', label = 'Custom road color' },
  roadStrength = { kind = 'number', min = 0, max = 100, default = 100, label = 'Road color strength' },
  -- the 3D models of landmarks from the open library 3dmr.eu (server threedmr.py; cpupin.player_settings reads it from
  -- this file when the server starts): off leaves the procedural buildings there, the player's own local models stay
  models3dmr = { kind = 'bool', default = true, label = '3D models from 3dmr.eu' },
  directionSigns = { kind = 'bool', default = true, label = 'Direction signs' },
  -- the town entry and exit signs where a road enters a town's built-up land, each country's own (server townentry.py;
  -- the message town_signs; BNE_TOWNSIGNS=on / off forces it)
  townSigns = { kind = 'bool', default = true, label = 'Town signs' },
  -- the traffic's amount by the place (navgraph.lua M.ADAPTIVE, server traffic.py; PR #728 / #773, ProxyFirewall202):
  -- more cars in cities, fewer in the country, never more than the player's own amount
  adaptiveTraffic = { kind = 'bool', default = false, label = 'Adaptive traffic amount' },
  -- the traffic's driver styles (trafficstyles.lua; the add-on Traffic Driver Styles, built in): OFF by default; on, it
  -- turns BeamNG.Earth's own speeding and multi-lane overtaking off while it drives the traffic (speeding.lua, overtake.lua)
  trafficStyles = { kind = 'bool', default = false, label = 'Traffic driver styles' },
  -- wheel ruts, drifts, ice and bare spots on winter roads, felt by each tyre (wintergrip.lua; the add-on Winter Road
  -- Grip, built in): OFF by default, and nothing to do without Winter
  winterGrip = { kind = 'bool', default = false, label = 'Winter road details' },
  -- visual cars on the roads round the player, the nearest ones physical AI cars (ghosttraffic.lua, ghosts/; PR #2335):
  -- OFF by default, and not loaded then
  ghostTraffic = { kind = 'bool', default = false, label = 'Hybrid road traffic' },
  ghostTrafficSource = { kind = 'enum', default = 'stock', values = { 'stock', 'agent', 'mixed' }, label = 'Traffic vehicles' },
  ghostTrafficAmount = { kind = 'number', default = 72, min = 8, max = 240, debounceSave = true, label = 'Total traffic limit' },
  ghostTrafficRadius = { kind = 'number', default = 320, min = 150, max = 500, debounceSave = true, label = 'Traffic radius (m)' },
  ghostTrafficPhysics = { kind = 'number', default = 6, min = 0, max = 16, debounceSave = true, label = 'Physical car limit' },
  ghostTrafficDistance = { kind = 'number', default = 100, min = 40, max = 150, debounceSave = true, label = 'Physics distance (m)' },
  ghostTrafficBeams = { kind = 'number', default = 6, min = 0, max = 16, debounceSave = true, label = 'Headlight beams' },
  ghostTrafficLiving = { kind = 'bool', default = false, label = 'Living Cities' },
  ghostTrafficParked = { kind = 'number', default = 20, min = 0, max = 60, debounceSave = true, label = 'Parked cars' },
  ghostTrafficWheels = { kind = 'number', default = 6, min = 0, max = 16, debounceSave = true, label = 'Wheel animation' },
  stationBuses = { kind = 'bool', default = true, label = 'Buses at bus stations' },
  -- the live air traffic (airtraffic.lua, server airtraffic.py; devo343's Live Air Traffic add-on, built in): OFF by
  -- default, and on only once its consent text was accepted (airTrafficConsent >= airtraffic.CONSENT_VERSION: the
  -- page asks first). Routes (adsbdb.com) have their own switch, also off.
  airTraffic = { kind = 'bool', default = false, label = 'Live air traffic' },
  airTrafficConsent = { kind = 'number', default = 0, min = 0, max = 1000, label = 'Live air traffic consent (version)' },
  airTrafficRoutes = { kind = 'bool', default = false, label = 'Flight routes' },
  airTrafficRangeNm = { kind = 'number', default = 60, min = 10, max = 150, label = 'Air traffic search radius (NM)' },
  airTrafficLabels = { kind = 'enum', default = 'off', values = { 'full', 'flight', 'type', 'off' }, label = 'Aircraft labels' },
  airTrafficContrails = { kind = 'bool', default = true, label = 'Contrails' },
  airTrafficSounds = { kind = 'bool', default = true, label = 'Aircraft sounds' },
  airTrafficVolume = { kind = 'number', default = 100, min = 0, max = 200, label = 'Aircraft sound volume (%)' },
  airTrafficGround = { kind = 'bool', default = true, label = 'Aircraft on the ground' },
  airTrafficSizeBoost = { kind = 'bool', default = true, label = 'Enlarge distant aircraft' },
  airTrafficMaxModels = { kind = 'number', default = 0, min = 0, max = 100, label = 'Most aircraft models (0: by the quality preset)' },
  airTrafficMap = { kind = 'bool', default = true, label = 'Aircraft on the maps' },
  -- anonymous usage statistics (server telemetry.py: players online, data-source load; the server reads this file
  -- before every report, cpupin.player_settings, so the switch holds from the next report on, even at its start)
  telemetry = { kind = 'bool', default = true, label = 'Anonymous usage statistics' },
  -- ... its parts (TELEMETRY.md): performance, system and error data; the per-map-service request counts. Nothing at all
  -- is sent before the welcome page's choice (telemetryChoice: the consent version the player answered)
  telemetryPerf = { kind = 'bool', default = true, label = 'Performance data' },
  telemetryNet = { kind = 'bool', default = true, label = 'Network load' },
  telemetryChoice = { kind = 'number', default = 0, min = 0, max = 1000, label = 'Telemetry choice made (version)' },
  -- what the map key opens (map3d.lua; the user, 2026-11-07: "keep the 2d map and let players choose between the 2")
  mapStyle = { kind = 'enum', default = '2d', values = { '2d', '3d' }, label = 'Map style' },
  -- the 2D map pauses the game while it is open, as the game's own big map does (the user, 2026-11-28, report 5: "2d map
  -- should pause the game"); never in a BeamMP session (it would stop every car on the player's screen: simhold.lua)
  mapPause = { kind = 'bool', default = true, label = 'Pause the game while the map is open' },
  -- ordinary road signs (server roadsigns.py): one of the Experimental switches below since 2026-11-15, on by default
  -- since version 5 (M.DEFAULT_ON): the server's BNE_ROADSIGNS=on, set from this file when it starts; off again at
  -- once through the message road_signs)
  roadSigns = { kind = 'bool', default = true, label = 'Road signs' },
  -- the Experimental page (the user, 2026-11-15: "add the toggles for the features that can only be enabled via
  -- environment variables"): each the server's BNE_* build switches (server/experimental.py FEATURES), off by
  -- default but for M.DEFAULT_ON (experimental.DEFAULT_ON_SINCE); the app's launcher (start.py for a source install) reads them from this file and starts the server with
  -- them, so a change holds from the next start of BeamNG.Earth. Nothing here applies them in the game itself
  expNlRoadSigns = { kind = 'bool', default = false, label = 'Dutch road signs' },
  expEuScenery = { kind = 'bool', default = false, label = 'French and European road scenery' },
  standalonePaths = { kind = 'bool', default = false, label = 'Standalone paths and residential driveways' },
  localPois = { kind = 'bool', default = false, label = 'Trail and roadside landmarks' },
  expStorefronts = { kind = 'bool', default = false, label = 'Storefronts' },
  expPitches = { kind = 'bool', default = false, label = 'Sports pitch markings' },
  expDropRails = { kind = 'bool', default = true, label = 'Guard rails at drops' },
  expEntranceFlares = { kind = 'bool', default = false, label = 'Widened entrances' },
  expPriorityStops = { kind = 'bool', default = false, label = 'Right of way by road class' },
  expRoadBumps = { kind = 'bool', default = false, label = 'Bumpy road surfaces' },
  expRoughDirt = { kind = 'bool', default = false, label = 'Rough dirt roads' },
  expRuralBank = { kind = 'bool', default = false, label = 'Banked country roads' },
  expWearStrips = { kind = 'bool', default = false, label = 'Tyre polish, crack networks and manholes' },
  expGradeGuard = { kind = 'bool', default = false, label = 'Road steepness limit' },
  expTerrainBumps = { kind = 'bool', default = false, label = 'Rougher land off the roads' },
  expRoadFollow = { kind = 'bool', default = false, label = 'Roads follow the land' },
  expCliffWalls = { kind = 'bool', default = true, label = 'Rock faces in deep road cuts' },
  expTunnelLids = { kind = 'bool', default = false, label = 'Ground over shallow tunnels' },
  expAiTunnels = { kind = 'bool', default = false, label = 'Traffic through tunnels' },
  expRailCollide = { kind = 'bool', default = false, label = 'Solid railway rails' },
  expCatenary = { kind = 'bool', default = false, label = 'Overhead railway wires' },
  expRailCrossings = { kind = 'bool', default = false, label = 'Grouped level crossings' },
  expRailTunnels = { kind = 'bool', default = false, label = 'Railway tunnels' },
  expRailCurves = { kind = 'bool', default = false, label = 'Rounded railway curves' },
  expWatertight = { kind = 'bool', default = false, label = 'Closed 3D models' },
  expRoadRevamp = { kind = 'bool', default = false, label = 'Revamped roads' },
  -- roads without humps and bridges high enough over what is under them (server smoothroads.py; not with the revamped roads)
  smoothRoads = { kind = 'bool', default = false, label = 'Smooth roads' },
  expSurfaceOverlay = { kind = 'bool', default = false, label = 'Road surface overlay' },
  expNewSidewalks = { kind = 'bool', default = false, label = 'New sidewalks' },
  expCanadaLidar = { kind = 'bool', default = false, label = 'Detailed Canadian lidar' },
  expStaleRevisit = { kind = 'bool', default = false, label = 'Show the older world while rebuilding' },
  expWinter = { kind = 'bool', default = true, label = 'Winter' },
  expWetRoads = { kind = 'bool', default = true, label = 'Wet roads (server)' },
  expPuddlesV2 = { kind = 'bool', default = false, label = 'New puddles (server)' },
  expLeafCycle = { kind = 'bool', default = true, label = 'Leaf cycle' },
  expLocalSnow = { kind = 'bool', default = true, label = 'Local snow' },
  expLocalRoadState = { kind = 'bool', default = true, label = 'Local road state' },
  expNodeMarkings = { kind = 'bool', default = false, label = 'Mapped stop lines and crosswalks' },
  expRoadEnds = { kind = 'bool', default = false, label = 'Mapped turning circles' },
  expCalming = { kind = 'bool', default = false, label = 'Speed bumps' },
  expModelLod = { kind = 'bool', default = false, label = '3D model detail levels' },
  expFullSpeed = { kind = 'bool', default = false, label = 'Full server speed (Windows only)' },
  -- in Germany: the German right-of-way signs and markings at junctions, 30-zone signs and traffic that gives way
  -- accordingly (server designs.py; the message german_junctions)
  germanJunctionSigns = { kind = 'bool', default = false, label = 'German junction signs' },
  -- approximation: the mapped rumble-strip installation corridors are not available globally
  rumbleStrips = { kind = 'bool', default = true, label = 'Rumble strip sound' },
  -- GTA-style: a little drag instead of the edge guard's stop when the world is behind (softdrag.lua; off by default)
  softDrag = { kind = 'bool', default = false, label = 'Soft slow-down when the world is behind' },
  -- the car slowed (held as the last resort) before a bridge whose road tile has not come (deckguard.lua)
  deckGuard = { kind = 'bool', default = true, label = 'Slow down before bridges still loading' },
  -- Earth imagery on supported vehicle dashboard screens (dashboard.lua)
  dashboardSatellite = { kind = 'bool', default = true, label = 'Satellite on dashboard screens' },
  hudVisible = { kind = 'bool', default = false, label = 'Status HUD at level start' },
  -- the status bar at the top (statusbar.lua): street, town / state / country, loading, fps
  profilerMode = { kind = 'enum', default = 'essential', values = { 'essential', 'full' }, label = 'Profiler mode' },
  runtimeProfiler = { kind = 'bool', default = false, label = 'Detailed performance profiler' },
  statusBar = { kind = 'bool', default = true, label = 'Status bar' },
  -- the GPS's turn-by-turn (navhud.lua): on screen, its speed limit sign, and what is heard before a turn
  navHud = { kind = 'bool', default = true, label = 'Turn-by-turn display' },
  navLimit = { kind = 'enum', default = 'route', values = { 'off', 'route', 'always' }, label = 'Speed limit sign' },
  navVoice = { kind = 'enum', default = 'voice', values = { 'off', 'chime', 'voice' }, label = 'Turn announcements' },
  -- the voice by its name in the system ('': picked for the language; one of another language, or gone since: the same)
  navVoiceName = { kind = 'string', default = '', maxLen = 200, label = 'GPS voice' },
  navVoiceSpeed = { kind = 'number', default = 100, min = 50, max = 200, debounceSave = true, label = 'GPS voice speed (%)' },
  navVoiceVolume = { kind = 'number', default = 100, min = 0, max = 100, debounceSave = true, label = 'GPS voice volume (%)' },
  -- the game's minimap (minimapview.lua): how much it shows, and the streets' names on it
  minimapZoom = { kind = 'enum', default = 'normal', values = { 'closest', 'closer', 'normal', 'farther', 'farthest' }, label = 'Minimap zoom' },
  minimapNames = { kind = 'bool', default = true, label = 'Street names on the minimap' },
  -- town / state / country names from Photon (komoot), sent the position rounded to ~1 km
  placeNamesOnline = { kind = 'bool', default = true, label = 'Place names in the status bar' },
  -- photos of places for add-ons (api.placePhotos, server placephotos.py): each lookup sends the place's position to
  -- Wikimedia Commons (and to Mapillary with a token; its name stays on this computer), so it is off until the player
  -- turns it on (the server reads the saved value itself: placephotos.allowed)
  addonPhotos = { kind = 'bool', default = false, label = 'Photos of places for add-ons' },
  -- BeamMP started by the BeamNG.Earth app with the game (launcher.py reads this file: bmplaunch.on_launch; its
  -- "don't ask again" writes it off)
  beammpOnLaunch = { kind = 'bool', default = true, label = 'Start BeamMP with BeamNG.Earth' },
  -- the on-screen data credits (credits.lua): on by default, CC BY licences ask for visible attribution
  creditsVisible = { kind = 'bool', default = true, label = 'Data credits on screen' },
  creditsCorner = { kind = 'enum', default = 'bottom-left', values = credits.CORNERS, label = 'Data credits corner' },
  creditsSize = { kind = 'enum', default = 'small', values = { 'small', 'normal' }, label = 'Data credits size' },
  mainMenuTile = { kind = 'bool', default = true, label = 'BeamNG.Earth on the main menu' },
  -- the server's download cache (server cache.py): its size cap in GB, sent on every hello and change
  -- (typed on the page since 2026-10-29, the user: "change the cache limit setting to be a text box"; 0: unlimited.
  -- The old choices '5' .. '50' read as numbers, 'unlimited' as 0: MIGRATE)
  cacheCapGb = { kind = 'number', default = 20, min = 0, max = 100000, label = 'Download cache size (GB, 0: unlimited)' },
  -- the world server's share of the CPU (server cpupin.player_settings reads them from this file when it starts;
  -- GitHub #529: an i5-3470 loaded the map in a few seconds instead of 10-20 with 2 of its 4 cores at normal priority)
  serverCores = { kind = 'enum', default = 'auto', values = { 'auto', '1', '2', '3', '4', '6', '8' },
    label = 'World server CPU cores' },
  -- which kind of core it takes where a CPU has two (Intel 12th gen and later: performance and efficiency cores;
  -- server cpupin.plan_split, tq256): auto = every E-core that fits and at least one P-core
  -- (more only while its share is short), performance = P-cores only where the game can spare them (else
  -- auto: cpupin.plan_split's fallback), efficiency = the
  -- E-cores first as before. A CPU whose cores are all alike splits the same whatever this says
  serverCoreClass = { kind = 'enum', default = 'auto', values = { 'auto', 'performance', 'efficiency' },
    label = 'World server CPU core type' },
  serverPriority = { kind = 'enum', default = 'low', values = { 'low', 'normal' }, label = 'World server priority' },
  -- the server's loading boosts on some of the game's cores, on top of serverCores (its baseline): after a teleport
  -- and while a driving player's world is behind (server cpupin.lends: off = --load-boost off and BNGE_CATCHUP_LEND=0,
  -- read when it starts, unless either is set by hand: then this changes nothing; GitHub #1643). A file without it
  -- (from before): on, as before
  serverBorrowCores = { kind = 'bool', default = true, label = 'Borrow game cores when behind' },
  -- after a teleport the server on every CPU core and the game on two, until the new place is loaded (server
  -- cpupin.full_split, read at each teleport; the user, 2026-10-31)
  teleportPriority = { kind = 'bool', default = false, label = 'Full priority loading (joining, teleports)' },
  narrowRoadAvoidance = { kind = 'bool', default = false, label = 'Narrow-road avoidance adjustment' },
  reversingYield = { kind = 'bool', default = false, label = 'Yield after reversing' },
  autodriveOncomingPass = { kind = 'bool', default = false, label = 'Autodrive opposing-lane passing' },
  autodriveObstacles = { kind = 'bool', default = false, label = 'Autodrive obstacle avoidance' },
  -- the most memory the world server may hold, all its processes together (server budget.py / memwatch.py; read from
  -- this file when it starts, cpupin.player_settings, and sent at once when changed: core.memorySetLimit). 'auto': a
  -- third of the RAM (at least 1.5 GB), 60 % of it on a 24 GB or bigger machine (at most 24 GB)
  maxRamGb = { kind = 'enum', default = 'auto', values = { 'auto', '3', '4', '6', '8', '12', '16', '24', '32' },
    label = 'Max RAM for BeamNG.Earth' },
  -- the GPS route's data fetched ahead (the server's route_download; sent with each route): none, the next 12 miles
  -- (20 km), or the whole route (up to 300 miles)
  routeDownload = { kind = 'enum', default = 'ahead', values = { 'off', 'ahead', 'route' },
    label = 'Download along the GPS route' },
  routeAvoidHighways = { kind = 'bool', default = false, label = 'GPS: avoid highways' },     -- (GitHub #330)
  devOutlineKm = { kind = 'number', default = 3, min = 0.5, max = 20, label = 'Dev outlines radius (km)' },
  devMapKm = { kind = 'number', default = 10, min = 1, max = 80, label = 'Dev mini-map radius (km)' },
  -- not on the page: what the maps' switch turns the announcements on to again (M.uiGpsVoice)
  navVoiceOn = { kind = 'enum', default = 'voice', values = { 'chime', 'voice' }, label = 'Turn announcements, when on' },
  -- not on the page (not in ORDER): the welcome version last shown (EarthWelcome.vue)
  welcomeSeen = { kind = 'number', default = 0, min = 0, max = 1000, label = 'Welcome page seen (version)' },
  -- not on the page: the newer version whose update notice the player dismissed (core.lua drawUpdateNotice)
  updateDismissed = { kind = 'string', default = '', maxLen = 40, label = 'Update notice dismissed (version)' },
  devNoticeSeen = { kind = 'string', default = '', maxLen = 40, label = 'Development build notice seen (version)' },
}
M.ORDER = { 'quality', 'naturalCliffs', 'cliffRoadCuts', 'cliffDetail', 'cliffTextures', 'terrainDetail', 'lodPx', 'groundPhoto', 'groundSource', 'groundGrid', 'terrainShadows', 'trees', 'treeDistance', 'propDistance', 'rimSkirt', 'buildingDistance', 'objectDetail',
  'grassDistance', 'nightLights', 'streetLampBrightness', 'streetLampGlow', 'streetLampBeam', 'roadDetail', 'distantTraffic', 'distantTrafficWithoutTraffic', 'distantTrafficQuality', 'rebaseDistance',
  'viewDistanceMode', 'viewDistanceKm', 'hazeStrength', 'skyMode', 'seasonDate', 'clouds',
  'weatherMode', 'weatherPreset', 'weatherIntensity', 'weatherChange', 'weatherPrecip', 'rainVisibility', 'weatherStormLight',
  'weatherLightning', 'weatherStreaks', 'weatherWetLook', 'weatherWetGrip', 'weatherPuddleLook', 'weatherSoundSource', 'weatherThunderSound', 'weatherRainSound', 'weatherWindSound', 'realClouds',
  'realFog', 'realWind', 'realPrecip', 'fogLimit', 'realGravity', 'lowFuelPrompt', 'groundCover', 'groundCoverDensity', 'rocks', 'powerPlants', 'plumeDetail', 'roads', 'roadAppearance', 'roadColor', 'roadStrength', 'highwaySigns', 'directionSigns', 'roadSigns', 'germanJunctionSigns', 'rumbleStrips', 'softDrag', 'deckGuard', 'townSigns', 'adaptiveTraffic', 'trafficStyles', 'winterGrip', 'ghostTraffic', 'ghostTrafficSource', 'ghostTrafficAmount', 'ghostTrafficRadius', 'ghostTrafficPhysics', 'ghostTrafficDistance', 'ghostTrafficBeams', 'ghostTrafficWheels', 'ghostTrafficLiving', 'ghostTrafficParked', 'stationBuses', 'airTraffic', 'airTrafficRoutes', 'airTrafficRangeNm', 'airTrafficLabels', 'airTrafficContrails', 'airTrafficSounds', 'airTrafficVolume', 'airTrafficGround', 'airTrafficSizeBoost', 'airTrafficMaxModels', 'airTrafficMap', 'narrowRoadAvoidance', 'reversingYield', 'autodriveObstacles', 'autodriveOncomingPass', 'models3dmr',
  'dashboardSatellite', 'autodriveSpeedOffsetMph',
  'hudVisible', 'statusBar', 'navHud', 'navLimit', 'navVoice', 'navVoiceName', 'navVoiceSpeed', 'navVoiceVolume', 'minimapZoom', 'minimapNames', 'profilerMode', 'runtimeProfiler',
  'placeNamesOnline', 'addonPhotos', 'telemetry', 'telemetryPerf', 'telemetryNet', 'mapStyle', 'mapPause', 'creditsVisible', 'beammpOnLaunch',
  'creditsCorner', 'creditsSize', 'mainMenuTile', 'cacheCapGb', 'routeDownload', 'routeAvoidHighways', 'serverCores', 'serverCoreClass', 'serverPriority', 'serverBorrowCores',
  'teleportPriority', 'maxRamGb', 'devOutlineKm',
  'devMapKm',
  'standalonePaths', 'localPois', 'expStorefronts', 'expPitches',
  -- (the Experimental page's: server/experimental.py FEATURES, in its order; roadSigns is above, smoothRoads is server/smoothroads.py's)
  'expNlRoadSigns', 'expRoadRevamp', 'smoothRoads', 'expSurfaceOverlay', 'expNewSidewalks', 'expEuScenery', 'expDropRails', 'expEntranceFlares', 'expPriorityStops', 'expRoadBumps', 'expRoughDirt', 'expRuralBank',
  'expWearStrips', 'expGradeGuard', 'expTerrainBumps', 'expRoadFollow', 'expCliffWalls', 'expTunnelLids',
  'expAiTunnels', 'expRailCollide', 'expCatenary', 'expRailCrossings', 'expRailTunnels', 'expRailCurves', 'expWatertight',
  'expCanadaLidar', 'expStaleRevisit', 'expWinter', 'expWetRoads', 'expPuddlesV2',
  'expLeafCycle', 'expLocalSnow', 'expLocalRoadState',
  'expNodeMarkings', 'expRoadEnds', 'expCalming', 'expModelLod', 'expFullSpeed' }

-- Stored but not on the settings page
M.HIDDEN = { welcomeSeen = true, updateDismissed = true, devNoticeSeen = true, qualityDetected = true, telemetryChoice = true,
  airTrafficConsent = true, navVoiceOn = true }

-- The quality presets: each sets these knobs at once ('high' = the defaults before presets existed, 2026-10-28). A
-- Steam Deck on Handheld in a forest (Patapsco, 2026-10-28): low 37.0 fps, high 31.5, ultra 30.9; 'medium' (its first-run
-- pick) thins the trees too: the same trees as 'high' gave it only 32.2. 'extreme' (the user, 2026-10-28: "an extreme
-- quality setting that puts everything at max quality to the real horizon"): every knob at its most, never picked by
-- the first run (M.detectQuality).
M.PRESET_KEYS = { 'trees', 'treeDistance', 'groundCover', 'groundCoverDensity', 'grassDistance', 'rocks', 'nightLights', 'distantTrafficQuality',
  'viewDistanceMode', 'viewDistanceKm', 'terrainDetail', 'buildingDistance', 'groundPhoto', 'objectDetail', 'roadDetail',
  'groundGrid', 'terrainShadows', 'cliffDetail', 'plumeDetail' }
-- (plumeDetail: low on Low and on Medium, the Steam Deck's first-run pick (Handheld): 60 billow moves a frame, at most
-- 8 plumes; plumes.lua's tiers)
M.PRESETS = {
  low = { cliffDetail = 'low', trees = 'low', treeDistance = 'near', groundCover = false, groundCoverDensity = 'low', grassDistance = 'near',
    rocks = true, nightLights = 'few', viewDistanceMode = 'fixed', viewDistanceKm = 40, terrainDetail = 'low',
    buildingDistance = 'near', groundPhoto = '1024', objectDetail = 'game', distantTrafficQuality = 'low', roadDetail = 'off',
    groundGrid = '2', terrainShadows = false, plumeDetail = 'low' },
  medium = { cliffDetail = 'medium', trees = 'medium', treeDistance = 'medium', groundCover = true, groundCoverDensity = 'low',
    grassDistance = 'normal', rocks = true, nightLights = 'few', viewDistanceMode = 'horizon', viewDistanceKm = 100,
    terrainDetail = 'normal', buildingDistance = 'normal', groundPhoto = '2048', objectDetail = 'game', distantTrafficQuality = 'medium',
    roadDetail = 'basic', groundGrid = '2', terrainShadows = false, plumeDetail = 'low' },
  high = { cliffDetail = 'normal', trees = 'normal', treeDistance = 'normal', groundCover = true, groundCoverDensity = 'normal',
    grassDistance = 'normal', rocks = true, nightLights = 'normal', viewDistanceMode = 'horizon', viewDistanceKm = 100,
    terrainDetail = 'normal', buildingDistance = 'normal', groundPhoto = '2048', objectDetail = 'game', distantTrafficQuality = 'high',
    roadDetail = 'full', groundGrid = '1', terrainShadows = true, plumeDetail = 'high' },
  ultra = { cliffDetail = 'high', trees = 'high', treeDistance = 'far', groundCover = true, groundCoverDensity = 'high', grassDistance = 'normal',
    rocks = true, nightLights = 'many', viewDistanceMode = 'horizon', viewDistanceKm = 100, terrainDetail = 'high',
    buildingDistance = 'far', groundPhoto = '2048', objectDetail = 'game', distantTrafficQuality = 'high', roadDetail = 'full',
    groundGrid = '1', terrainShadows = true, plumeDetail = 'high' },
  extreme = { cliffDetail = 'extreme', trees = 'extreme', treeDistance = 'max', groundCover = true, groundCoverDensity = 'high',
    grassDistance = 'far', rocks = true, nightLights = 'many', viewDistanceMode = 'horizon', viewDistanceKm = 100,
    terrainDetail = 'extreme', buildingDistance = 'max', groundPhoto = '4096', objectDetail = 'extreme', distantTrafficQuality = 'high',
    roadDetail = 'full', groundGrid = '1', terrainShadows = true, plumeDetail = 'high' },
}
M.PRESET_ORDER = { 'low', 'medium', 'high', 'ultra', 'extreme' }

-- The server's knobs (core.sendGraphics, the 'graphics' message): the far field's K table times TERRAIN_DETAIL (64
-- cells, Baltimore's first selection, 2026-10-28: 0.75 -> 0.78x the far tiles, 1.3 -> ~1.3x, 1.6 -> ~1.6x, 2 -> 2.1x;
-- L1 splits at 288 / 384 / 499 / 614 / 768 m), the far buildings' / skyline's / far bridges' reach times
-- BUILDING_DISTANCE (1.6 / 4.8 / 4.8 km at 1).
M.TERRAIN_DETAIL = { low = 0.75, normal = 1.0, high = 1.3, ultra = 1.6, extreme = 2.0 }
M.BUILDING_DISTANCE = { near = 0.6, normal = 1.0, far = 1.5, max = 2.0 }
-- A file saved before the tree distance had its own setting: the distance its tree level had (trees.lua, before)
M.TREE_DISTANCE_OF = { low = 'near', medium = 'medium', normal = 'normal', high = 'far', ultra = 'farther' }

-- A computer with less memory than this (GB of 10^9 bytes, the server's budget.LEAN_GB: an 8 GB PC) starts on Low,
-- whatever its GPU: the game alone holds ~6.5-7.5 GB there and the world server runs its lean tier (2026-11-12: 8 GB
-- machines had 1,493 hitches over 100 ms an hour in the players' reports, 16 GB ones 540). LOW_RAM_GB = 0: off.
M.LOW_RAM_GB = 10

-- Pure: the preset a first run picks for this hardware (Engine.Platform.getGPUInfo: { name, memoryMB }; ramBytes: the
-- machine's memory, Engine.Platform.getMemoryInfo().osPhysAvailable) and why. A Steam Deck (its APU: "AMD Custom GPU
-- 0405 / 0932 (RADV VANGOGH)") or a GPU with under 3 GB: medium / low; under LOW_RAM_GB of memory: low.
function M.detectQuality(gpu, ramBytes)
  local name = type(gpu) == 'table' and tostring(gpu.name or '') or ''
  local mem = type(gpu) == 'table' and tonumber(gpu.memoryMB) or nil
  local ram = tonumber(ramBytes)
  if ram and ram > 0 and M.LOW_RAM_GB > 0 and ram / 1e9 < M.LOW_RAM_GB then
    return 'low', string.format('%.0f GB of memory', ram / 1073741824)
  end
  local up = name:upper()
  if up:find('VANGOGH', 1, true) or up:find('CUSTOM GPU 0405', 1, true) or up:find('CUSTOM GPU 0932', 1, true) then
    return 'medium', 'Steam Deck'
  end
  if mem and mem > 0 and mem < 3072 then return 'low', string.format('%s, %d MB', name, mem) end
  if mem and mem > 0 and mem < 6144 then return 'medium', string.format('%s, %d MB', name, mem) end
  return 'high', name ~= '' and name or 'this PC'
end

-- Old values that still load (and set) as their replacement, without a warning: 'auto' weather
-- (real unless BWM_Weather was changing the weather) is Real now, which switches itself to Manual
-- when anyone changes the weather.
M.MIGRATE = { weatherMode = { auto = 'real' }, cacheCapGb = { unlimited = 0 } }

local values = {}       -- the settings in use (always complete and valid)
local cachePolls = 0    -- uiState calls (the cache usage is asked every CACHE_POLL-th)
M.CACHE_POLL = 5
local pageFlag = false  -- index.js said the page exists
local appliedView = nil -- last view distance written to LevelInfo (m)

local function defaults()
  local t = {}
  for k, s in pairs(M.SCHEMA) do t[k] = s.default end
  return t
end
M.defaults = defaults
values = defaults() -- until load(): the defaults (= today's behaviour)

-- Settings no longer on the page, left in older files: ignored without a warning (gasStations: gas stations are
-- always on since the user's 2026-10-25 "make gas station always enabled and remove the toggle"; framePacing: the
-- engine patch dtsmooth keeps game speed steady instead, 2026-11-11 "make consistent performance the default";
-- expGenGround: the Experimental "Generated ground" is the default since 2026-11-27, the Graphics page's groundSource)
M.RETIRED = { gasStations = true, framePacing = true, expGenGround = true, expSubseaTunnels = true }

-- The settings the world server reads only at its start (the page's "Restart world server": server srvrestart.view's
-- keys, SERVER_KEYS + SUPERVISOR_KEYS + cliffsettings.KEYS + experimental.IDS, and the memory limit, budget.py;
-- server tests/test_srvrestart.py checks this list against them). A failed save keeps their last saved values
-- (M.commit, Codex r279-flip3 #3): the next start reads the file, so a value not in it would be a restart that
-- applies nothing.
M.RESTART_KEYS = { 'groundGrid', 'groundSource', 'seasonDate', 'serverCores', 'serverCoreClass', 'serverPriority', 'models3dmr',
  'serverBorrowCores', 'roadAppearance', 'roadColor', 'roadStrength',
  'standalonePaths', 'localPois', 'expStorefronts', 'expPitches',
  'maxRamGb', 'naturalCliffs', 'cliffRoadCuts', 'cliffDetail', 'cliffTextures', 'roadSigns', 'expNlRoadSigns',
  'expRoadRevamp', 'smoothRoads', 'expSurfaceOverlay', 'expNewSidewalks', 'expEuScenery', 'expDropRails', 'expEntranceFlares',
  'expPriorityStops', 'expRoadBumps', 'expRoughDirt', 'expRuralBank', 'expWearStrips', 'expGradeGuard', 'expTerrainBumps',
  'expRoadFollow', 'expCliffWalls', 'expTunnelLids', 'expAiTunnels', 'expRailCollide',
  'expCatenary', 'expRailCrossings', 'expRailTunnels', 'expRailCurves', 'expWatertight', 'expCanadaLidar',
  'expStaleRevisit', 'expWinter', 'expWetRoads', 'expPuddlesV2', 'expLeafCycle', 'expLocalSnow', 'expLocalRoadState',
  'expNodeMarkings', 'expRoadEnds', 'expCalming', 'expModelLod', 'expFullSpeed' }
M.SAVE_FAILED = 'the settings file could not be written: the change is not kept'
M._persisted = {}       -- (the RESTART_KEYS values the file holds: as loaded, then as last saved; M.commit)
local lampSaveIn, lampSaveError

-- The ONE grammar of a saved value, the mod's and the server's (server experimental.py's comment, which this follows;
-- shared cases mod/tests/fixtures/exp_defaults.json, read by both suites; Codex r279-flip3 #1):
--   a boolean: on for true, "true" or 1; off for false, "false" or 0; anything else ("yes", "True", "0", 2) keeps the
--     default (M.validate);
--   a choice: exactly one of its strings ('2', never the number 2) (M.validate);
--   the version: a finite number as it is (5, 4.5, -1); anything else (a string even "5", true, a table, inf) is 1,
--     the oldest file (M.fileVersion; M.save writes it as a number).
function M.fileVersion(data)
  local v = type(data) == 'table' and data.version or nil
  if type(v) == 'number' and v == v and v ~= math.huge and v ~= -math.huge then return v end
  return 1
end

-- A valid value for key, or nil + error. Numbers are clamped to the range; strings that read as a
-- number or boolean are accepted (the page sends what its controls hold).
function M.validate(key, v)
  local s = M.SCHEMA[key]
  if not s then return nil, 'unknown setting ' .. tostring(key) end
  if key == 'seasonDate' then
    if v == 'real' or require('beamngEarth/seasonlook').parseDate(v) then return v end
    return nil, 'seasonDate: expected real or MM-DD'
  elseif s.kind == 'number' then
    if M.MIGRATE[key] and M.MIGRATE[key][v] ~= nil then v = M.MIGRATE[key][v] end
    local n = tonumber(v)
    if not n or n ~= n or n == math.huge or n == -math.huge then return nil, key .. ': not a number' end
    return math.max(s.min, math.min(s.max, n))
  elseif s.kind == 'hex' then
    local hex = type(v) == 'string' and v:match('^%s*#?(%x%x%x%x%x%x)%s*$')
    if not hex then return nil, key .. ': enter six hex digits' end
    return '#' .. hex:upper()
  elseif s.kind == 'string' then
    if type(v) ~= 'string' and type(v) ~= 'number' then return nil, key .. ': not a string' end
    return tostring(v):sub(1, s.maxLen or 200)
  elseif s.kind == 'bool' then
    if v == true or v == 'true' or v == 1 then return true end
    if v == false or v == 'false' or v == 0 then return false end
    return nil, key .. ': not a boolean'
  else
    if M.MIGRATE[key] and M.MIGRATE[key][v] ~= nil then v = M.MIGRATE[key][v] end
    for _, ok in ipairs(s.values) do if v == ok then return v end end
    return nil, key .. ': must be one of ' .. table.concat(s.values, ', ')
  end
end

-- Read the file (path: FILE): every valid known value is taken, the rest stays at its default.
-- Returns the values and a list of warnings (unknown keys, invalid values, an unreadable file).
function M.load(path)
  values = defaults()
  local warnings = {}
  local read = rawget(_G, 'jsonReadFile')
  local ok, data = false, nil
  if read and (not FS or not FS.fileExists or FS:fileExists(path or M.FILE)) then ok, data = pcall(read, path or M.FILE) end
  if ok and type(data) == 'table' then
    for k, v in pairs(data) do
      if k ~= 'version' and k ~= 'runtimeProfiler' and k ~= 'profilerMode' and not M.RETIRED[k] then
        local val, err = M.validate(k, v)
        if val ~= nil then values[k] = val else warnings[#warnings + 1] = err end
      end
    end
    M.fillNewKnobs(data)
    local ver = M.fileVersion(data)
    -- (town signs became on by default with version 2, the user 2026-11-10: a file from before had false as the
    -- old default, not as a choice; once saved as version 2 the player's own setting stands)
    if ver < 2 and data.townSigns == false then values.townSigns = true end
    -- (road signs became a real switch, off by default, with version 3, 2026-11-15: a file from before had true as the
    -- hidden switch's default, not as a choice; the server reads it so too, experimental.SINCE_VERSION)
    if ver < 3 then values.roadSigns = false end
    -- (the generated ground became the default with version 4, 2026-11-27: a file from before had the Experimental
    -- switch's false as its default, not as a choice of the photos; the server reads it so too, srvrestart.ground_source)
    if ver < 4 then values.groundSource = 'generated' end
    -- (road signs, guard rails at drops and rock faces became on by default with version 5, 2026-12-04: a file from
    -- before had false as the old default, not as a choice; the server reads it so too, experimental.DEFAULT_ON_SINCE.
    -- After the version-3 line above, which this overrides for road signs)
    for _, t in ipairs({ M.DEFAULT_ON, M.CLIENT_DEFAULT_ON }) do
      for k, since in pairs(t) do
        if ver < since then values[k] = true end
      end
    end
  elseif ok and data ~= nil then
    warnings[#warnings + 1] = 'settings file is not an object'
  elseif not ok and data ~= nil then
    warnings[#warnings + 1] = 'settings file unreadable: ' .. tostring(data)
  end
  for _, w in ipairs(warnings) do log('W', 'beamngEarth', 'settings: ' .. w) end
  M.persist()                   -- (the file as read: what the server's next start reads too)
  if values.quality == 'auto' then M.resolveAuto() end
  return values, warnings
end

-- A file from before some preset knobs existed (the graphics knobs of 2026-10-28): each knob it lacks follows its
-- quality preset (a player on Ultra gets Ultra's terrain detail), on Custom its default, the tree distance the one
-- its tree level had then (TREE_DISTANCE_OF). Nothing for a first run (quality 'auto': resolveAuto).
function M.fillNewKnobs(data)
  local preset = M.PRESETS[values.quality]
  for _, k in ipairs(M.PRESET_KEYS) do
    if data[k] == nil then
      if preset then values[k] = preset[k]
      elseif k == 'treeDistance' and data.trees ~= nil then values[k] = M.TREE_DISTANCE_OF[values.trees] or values[k] end
    end
  end
end

-- Pure-ish: the preset whose knobs all equal the current values, or nil.
function M.matchingPreset()
  for _, p in ipairs(M.PRESET_ORDER) do
    local all = true
    for _, k in ipairs(M.PRESET_KEYS) do
      if M.PRESETS[p][k] ~= values[k] then all = false; break end
    end
    if all then return p end
  end
  return nil
end

-- The first run (quality 'auto'): the hardware's preset, unless the player changed one of its knobs before presets
-- existed (then 'custom', theirs kept). Saved by the caller's next save (and here, when the file can be written).
function M.resolveAuto(gpu, ramBytes)
  local P = rawget(_G, 'Engine') and Engine.Platform
  if gpu == nil then
    if P and P.getGPUInfo then
      local ok, g = pcall(P.getGPUInfo)
      if ok then gpu = g end
    end
  end
  if ramBytes == nil and P and P.getMemoryInfo then     -- (osPhysAvailable is the total: ge_utils.lua's RAM size)
    local ok, m = pcall(P.getMemoryInfo)
    if ok and type(m) == 'table' then ramBytes = tonumber(m.osPhysAvailable) end
  end
  local pick, why = M.detectQuality(gpu, ramBytes)
  values.qualityDetected = why .. ': ' .. pick
  local changed = false
  for _, k in ipairs(M.PRESET_KEYS) do
    if values[k] ~= M.SCHEMA[k].default then changed = true end
  end
  if changed then
    values.quality = M.matchingPreset() or 'custom'
  else
    for _, k in ipairs(M.PRESET_KEYS) do values[k] = M.PRESETS[pick][k] end
    values.quality = pick
  end
  log('I', 'beamngEarth', 'settings: quality ' .. values.quality .. ' (detected ' .. values.qualityDetected .. ')')
  if rawget(_G, 'jsonWriteFile') then return M.commit() end
end

-- Pick a preset: its knobs set, saved and applied. Returns { ok, settings, error }.
function M.setQuality(p)
  if not M.PRESETS[p] then return { ok = false, error = 'unknown preset ' .. tostring(p) } end
  for _, k in ipairs(M.PRESET_KEYS) do values[k] = M.PRESETS[p][k] end
  values.quality = p
  local saved = M.commit()      -- (not written: its restart-bound knobs, the Ground grid, keep their saved values)
  for _, k in ipairs(M.PRESET_KEYS) do M.apply(k) end
  local at = rawget(_G, 'beamngEarth_airtraffic')
  if at and at.applyBudgets then pcall(at.applyBudgets, p) end       -- (its model and contrail budgets by preset)
  return { ok = saved, settings = M.getAll(), error = (not saved) and M.SAVE_FAILED or nil }
end

-- Write every value (and the version) to the file. Returns true on success.
function M.save(path)
  local write = rawget(_G, 'jsonWriteFile')
  if not write then return false end
  local out = { version = M.VERSION }
  for k, v in pairs(values) do out[k] = v end
  -- Profiling requires a fresh opt-in after restarting/reloading the extension.
  out.runtimeProfiler = false
  local ok, err = pcall(write, path or M.FILE, out, true)
  if not ok then log('W', 'beamngEarth', 'settings: write failed: ' .. tostring(err)) end
  return ok and err ~= false
end

-- The RESTART_KEYS values as the file now holds them (M._persisted).
function M.persist()
  M._persisted = {}
  for _, k in ipairs(M.RESTART_KEYS) do M._persisted[k] = values[k] end
end

function M.isRestartKey(key)
  for _, k in ipairs(M.RESTART_KEYS) do if k == key then return true end end
  return false
end

-- Save every value; written: these are the file's now (M.persist); not written: each RESTART_KEYS value goes back to
-- the file's (the server's next start reads the file: a value only in memory would be a pending restart that applies
-- nothing; Codex r279-flip3 #3: set, a preset, the first run's preset and the reset all come here). Returns whether it
-- was written and the keys put back.
function M.commit()
  local pendingLampSave = lampSaveIn ~= nil
  lampSaveIn = nil
  if M.save() then
    lampSaveError = nil
    M.persist()
    return true, {}
  end
  if pendingLampSave then lampSaveError = 'The last slider changes could not be saved. They apply until the game closes.' end
  local back = {}
  for _, k in ipairs(M.RESTART_KEYS) do
    if M._persisted[k] ~= nil and values[k] ~= M._persisted[k] then values[k] = M._persisted[k]; back[#back + 1] = k end
  end
  for _, k in ipairs(back) do
    for _, pk in ipairs(M.PRESET_KEYS) do
      if pk == k then values.quality = M.matchingPreset() or 'custom' end     -- (a preset's knob went back)
    end
  end
  return false, back
end

function M.get(key) return values[key] end

-- The download cache's cap for the server: GB, 0 = unlimited.
function M.cacheCapGb() return math.max(0, tonumber(values.cacheCapGb) or 0) end
-- The world server's memory limit in GB (0: Auto)
function M.maxRamGb() return math.max(0, tonumber(values.maxRamGb) or 0) end

-- The page's "World server memory" line from the server's 'memory' message (core.memoryState()).
function M.memoryLine(m)
  if type(m) ~= 'table' then return 'no information from the server' end
  local function gb(mb) return string.format('%.1f GB', (tonumber(mb) or 0) / 1024) end
  local line = gb(m.usedMB) .. ' of ' .. gb(m.limitMB)
  if (tonumber(m.setting) or 0) > 0 then line = line .. ' (set)' else line = line .. ' (Auto)' end
  local setting, limit, eff = tonumber(m.setting) or 0, tonumber(m.limitMB) or 0, tonumber(m.effMB) or 0
  local lowered = eff > 0 and eff < limit - 1
  if lowered then
    line = line .. ', lowered to ' .. gb(m.effMB) .. ' while the computer is short of memory'
  end
  line = line .. string.format(', %d processes', tonumber(m.processes) or 0)
  if m.tooLow then
    -- (what helps, as the server's own note: memwatch._note. The highest limit: the last choice, or one held to 90 % of
    -- the computer's memory; raising it changes nothing, GitHub #1695)
    local choices = M.SCHEMA.maxRamGb.values
    if lowered then
      line = line .. '. The world loads slowly: close other programs, or lower the game\'s graphics settings'
    elseif setting > 0 and (setting >= tonumber(choices[#choices]) or limit < setting * 1024 - 1) then
      line = line .. '. The world loads slowly: this place needs more, but this is the highest limit for this computer'
    else
      line = line .. '. Too low for this place: the world loads slowly, raise it'
    end
  end
  if m.restart then line = line .. '. Restart BeamNG.Earth to resize its caches and processes' end
  return line
end

-- bytes as the page shows them: "350 MB", "1.2 GB", "20 GB" (decimal units, as the cap)
local function size(b, whole)
  if b < 0.1e9 then return string.format('%d MB', math.floor(b / 1e6 + 0.5)) end
  if whole then return string.format('%g GB', math.floor(b / 1e8 + 0.5) / 10) end
  return string.format('%.1f GB', b / 1e9)
end

-- The page's "Download cache" line from the server's 'cache' message (core.cacheState()).
function M.cacheLine(c)
  if type(c) ~= 'table' then return 'no information from the server' end
  local used = size(c.usedBytes or 0)
  if not c.ready then return 'counting files... (' .. used .. ' so far)' end
  local files = string.format('%d files', c.files or 0)
  if not c.managed then return used .. ', ' .. files .. ' (a newer version\'s cache: left alone)' end
  local kept = (c.pinnedBytes or 0) > 0 and (', ' .. size(c.pinnedBytes) .. ' in saved areas (Clear cache keeps them)')
    or ''
  if (c.capBytes or 0) <= 0 then return used .. ', ' .. files .. ' (no limit)' .. kept end
  return used .. ' of ' .. size(c.capBytes, true) .. ', ' .. files .. kept
end

function M.getAll()
  local t = {}
  for k, v in pairs(values) do t[k] = v end
  return t
end

------------------------------------------------------------------------------------------
-- applying values to the running mod (each through the module that owns the behaviour)

local function ext(name) return rawget(_G, name) end

-- LevelInfo.visibleDistance only takes effect after postApply (in-game, 2026-10-10). Only in our
-- level, and the default (the level file's 100 km) never touches the engine: nothing changes until
-- the player picks another distance.
-- The fixed view distance (m) in force now: the setting's while driving, none with the real horizon or the 3D map open
-- (the map reaches as far as its eye: a 1 km driving distance must not make a 1 km map; core.applyHorizon drives the
-- distance then, and closing the map puts the fixed one back: M.reapplyView).
function M.fixedViewM()
  if values.viewDistanceMode ~= 'fixed' then return nil end
  local m3 = rawget(_G, 'beamngEarth_map3d')
  if m3 and m3.isActive and m3.isActive() then return nil end
  return values.viewDistanceKm * 1000
end

local function applyViewDistance(force)
  local li = scenetree and scenetree.theLevelInfo
  local level = rawget(_G, 'getCurrentLevelIdentifier') and getCurrentLevelIdentifier()
  if not M.fixedViewM() then
    -- 'horizon' (the default): v1.4 M1h drives it. Coming back from a fixed distance we set, the
    -- level's own distance is put back once (M1h's next status sets its own).
    if li and level == M.LEVEL_ID and appliedView ~= nil then
      li.visibleDistance = M.SCHEMA.viewDistanceKm.default * 1000
      if li.postApply then li:postApply() end
      appliedView = nil
      local core = ext('beamngEarth_core')
      if core and core.refreshHorizon then core.refreshHorizon() end    -- (the horizon's own distance at once)
    end
    return
  end
  local m = M.fixedViewM()
  if not li or level ~= M.LEVEL_ID or (appliedView == m and not force) then return end
  -- (the default untouched at a level's start; force: the 3D map closed, a globe view may have raised it)
  if not force and appliedView == nil and m == M.SCHEMA.viewDistanceKm.default * 1000 then return end
  li.visibleDistance = m
  if li.postApply then li:postApply() end
  appliedView = m
end

-- The 3D map opened or closed (core's onUpdate): the view distance as fixedViewM says now (a globe view may have raised
-- it meanwhile: set again whatever it was).
function M.reapplyView()
  applyViewDistance(M.fixedViewM() ~= nil)
end

-- The server's graphics knobs now ({ lodScale, lodPx, treeScale, buildingScale, photoPx, viewM }: core.sendGraphics). photoPx: the
-- ground photo size of the block in the level now, or of the next one (terrain.photoSize).
function M.serverGraphics()
  local okT, trees = pcall(require, 'beamngEarth/trees')
  local okR, terrain = pcall(require, 'beamngEarth/terrain')
  return {
    lodScale = M.TERRAIN_DETAIL[values.terrainDetail] or 1.0,
    lodPx = tonumber(values.lodPx) or 0,
    treeScale = okT and trees.distanceScale and trees.distanceScale(values.treeDistance) or 1.0,
    buildingScale = M.BUILDING_DISTANCE[values.buildingDistance] or 1.0,
    photoPx = okR and terrain.photoSize and terrain.photoSize() or tonumber(values.groundPhoto),
    -- a fixed view distance: the far field's radius at most (nothing past it is drawn); 0 = the real horizon
    viewM = values.viewDistanceMode == 'fixed' and values.viewDistanceKm * 1000 or 0,
    rimSkirt = values.rimSkirt == true,       -- (the server makes the short banks' rock only while on)
  }
end

local function sendGraphics()
  local core = ext('beamngEarth_core')
  if core and core.sendGraphics then core.sendGraphics() end
end

local function inOurLevel()
  local core = ext('beamngEarth_core')
  local st = core and core._state and core._state() or nil
  return st and st.inOurLevel or false
end

local function airTrafficApply()
  local at = rawget(_G, 'beamngEarth_airtraffic')
  if at and at.applySettings and at.enabled then at.applySettings() end
end

-- The AI helpers of traffic and Autodrive cars (PR #1281), each loaded into a vehicle only while its setting is on.
local CLEARANCE = { { 'narrowRoadAvoidance', 'beamngEarth_oncomingClearance' }, { 'reversingYield', 'beamngEarth_maneuverClearance' } }

-- The vehicle Lua that loads and binds the helpers that are on; '' with both off (nothing to queue).
function M.clearanceCommand()
  local out = ''
  for _, c in ipairs(CLEARANCE) do
    if M.get(c[1]) == true then
      out = out .. "if not " .. c[2] .. " then extensions.load('" .. c[2] .. "') end; if " .. c[2] .. " then "
        .. c[2] .. ".bindMap() end; "
    end
  end
  return out
end

local function clearanceApply(key, on)
  if not (be and be.queueAllObjectLua) then return end
  if on then
    be:queueAllObjectLua("if ai and (ai.mode == 'traffic' or ai.mode == 'manual') then " .. M.clearanceCommand() .. 'end')
    return
  end
  for _, c in ipairs(CLEARANCE) do
    if c[1] == key then -- (its onExtensionUnloaded gives back what it holds)
      be:queueAllObjectLua('if ' .. c[2] .. " then extensions.unload('" .. c[2] .. "') end")
    end
  end
end

-- An extension loaded only while its setting is on (not in modScript.lua), so off it takes no memory, no hook and no
-- time: setEnabled(false) puts back all it changed, then it and its modules (dir) are gone.
local function optional(name, dir, v)
  local x, ext = rawget(_G, name), rawget(_G, 'extensions')
  if v == true then
    if not x and ext and ext.load then
      ext.load(name)
      x = rawget(_G, name)
    end
    if x and x.setEnabled then x.setEnabled(true) end
  elseif x then
    if x.setEnabled then x.setEnabled(false) end
    if ext and ext.unload then
      ext.unload(name)
      for k in pairs(package.loaded) do
        if type(k) == 'string' and k:find(dir, 1, true) then package.loaded[k] = nil end
      end
    end
  end
end

M.APPLY = {
  winterGrip = function(v) optional('beamngEarth_wintergrip', 'beamngEarth/wintergrip', v) end,
  -- the traffic's driver styles (trafficstyles.lua): the extension and its modules are loaded only while the setting is
  -- on (not in modScript.lua), so off they take no memory, no hook and no time. The game unloads it when a level is
  -- left; onClientPostStartMission applies the setting again.
  trafficStyles = function(v) optional('beamngEarth_trafficstyles', 'beamngEarth/trafficstyles', v) end,
  -- the hybrid road traffic (ghosttraffic.lua), likewise. Its modules are under ghosts/: 'beamngEarth/ghost' would also
  -- forget ghostroads.lua, which navgraph.lua uses.
  ghostTraffic = function(v) optional('beamngEarth_ghosttraffic', 'beamngEarth/ghosts/', v) end,
  -- the live air traffic: on only with the consent given (airtraffic.setEnabled checks it again)
  airTraffic = function(v)
    local at = rawget(_G, 'beamngEarth_airtraffic')
    if at and at.setEnabled then at.setEnabled(v == true) end
  end,
  quality = function()
    local at = rawget(_G, 'beamngEarth_airtraffic')
    if at and at.applyBudgets then at.applyBudgets() end
  end,
  airTrafficRoutes = airTrafficApply, airTrafficRangeNm = airTrafficApply, airTrafficLabels = airTrafficApply,
  airTrafficContrails = airTrafficApply, airTrafficSounds = airTrafficApply, airTrafficVolume = airTrafficApply,
  airTrafficGround = airTrafficApply, airTrafficSizeBoost = airTrafficApply, airTrafficMaxModels = airTrafficApply,
  narrowRoadAvoidance = function(v) clearanceApply('narrowRoadAvoidance', v) end,
  reversingYield = function(v) clearanceApply('reversingYield', v) end,
  autodriveOncomingPass = function(v)
    if be and be.queueAllObjectLua then
      be:queueAllObjectLua("if beamngEarth_oncomingPass and beamngEarth_oncomingPass.setEnabled then beamngEarth_oncomingPass.setEnabled(" .. tostring(v) .. ') end')
    end
  end,
  autodriveObstacles = function(v)
    if be and be.queueAllObjectLua then
      be:queueAllObjectLua("if beamngEarth_staticObstacles and beamngEarth_staticObstacles.setEnabled then beamngEarth_staticObstacles.setEnabled(" .. tostring(v) .. ') end')
    end
  end,
  rebaseDistance = function(v)
    local core = ext('beamngEarth_core')
    if core and core.setRebaseDistance then core.setRebaseDistance(v) else rebase.setDistance(v) end
  end,
  viewDistanceMode = function() applyViewDistance(); sendGraphics() end,
  viewDistanceKm = function() applyViewDistance(); sendGraphics() end,
  skyMode = function(v)
    local sky = ext('beamngEarth_sky')
    if sky and sky.setMode and sky.getMode and sky.getMode() ~= v then sky.setMode(v) end
  end,
  clouds = function(v)
    local sky = ext('beamngEarth_sky')
    if sky and sky.setClouds and sky.CLOUDS_ENABLED ~= v then sky.setClouds(v) end
  end,
  -- real weather and gravity (weather.lua; the server's --weather / --gravity decide whether data come).
  -- weather.lua and sky.lua save 'manual' here themselves when the weather / time is changed in the
  -- game; the mode is then already set, so it is not applied again. 'real' always is: it also clears
  -- a gravity change made in the game (weather.lua keeps that until setMode('real')).
  weatherMode = function(v)
    local w = ext('beamngEarth_weather')
    if w and w.setMode and not (v == 'manual' and w.getMode and w.getMode() == v) then w.setMode(v) end
  end,
  weatherPreset = function(v) local w = ext('beamngEarth_weather') if w and w.setPresetChoice then w.setPresetChoice(v) end end,
  weatherIntensity = function(v) local w = ext('beamngEarth_weather') if w and w.setIntensity then w.setIntensity(v) end end,
  weatherChange = function(v) local w = ext('beamngEarth_weather') if w and w.setChangeSpeed then w.setChangeSpeed(tonumber(v)) end end,
  weatherPrecip = function(v) local w = ext('beamngEarth_weather') if w and w.setShowPrecip then w.setShowPrecip(v) end end,
  rainVisibility = function(v) local w = ext('beamngEarth_weather') if w and w.setRainVisibility then w.setRainVisibility(v) end end,
  weatherStormLight = function(v) local w = ext('beamngEarth_weather') if w and w.setStormLight then w.setStormLight(v) end end,
  weatherLightning = function(v) local w = ext('beamngEarth_weather') if w and w.setLightning then w.setLightning(v) end end,
  weatherStreaks = function(v) local w = ext('beamngEarth_weather') if w and w.setStreaks then w.setStreaks(v) end end,
  weatherWetLook = function(v) local w = ext('beamngEarth_weather') if w and w.setWetLook then w.setWetLook(v) end end,
  weatherWetGrip = function(v) local w = ext('beamngEarth_weather') if w and w.setWetGrip then w.setWetGrip(v) end end,
  weatherPuddleLook = function(v) local w = ext('beamngEarth_weather') if w and w.setPuddleLook then w.setPuddleLook(v) end end,
  weatherSoundSource = function(v) require('beamngEarth/liveaudio').setMode(v) end,
  weatherThunderSound = function(v)
    require('beamngEarth/liveaudio').setThunderSet(v)
    local ok, storm = pcall(require, 'beamngEarth/storm')
    if ok and storm and storm.setThunderSet then storm.setThunderSet(v) end
  end,
  weatherWindSound = function(v)
    local ok, amb = pcall(require, 'beamngEarth/ambience')
    if ok and amb and amb.setWindSet then amb.setWindSet(v) end
  end,
  weatherRainSound = function(v)
    local ok, amb = pcall(require, 'beamngEarth/ambience')
    if ok and amb and amb.setRainSet then amb.setRainSet(v) end
  end,
  realClouds = function(v) local w = ext('beamngEarth_weather') if w and w.setRealPart then w.setRealPart('clouds', v) end end,
  realFog = function(v) local w = ext('beamngEarth_weather') if w and w.setRealPart then w.setRealPart('fog', v) end end,
  realWind = function(v) local w = ext('beamngEarth_weather') if w and w.setRealPart then w.setRealPart('wind', v) end end,
  realPrecip = function(v) local w = ext('beamngEarth_weather') if w and w.setRealPart then w.setRealPart('precip', v) end end,
  fogLimit = function(v) local w = ext('beamngEarth_weather') if w and w.setFogLimit then w.setFogLimit(tonumber(v)) end end,
  realGravity = function(v)
    local w = ext('beamngEarth_weather')
    if w and w.setGravityEnabled and w.GRAVITY_ENABLED ~= v then w.setGravityEnabled(v) end
  end,
  trees = function(v) require('beamngEarth/trees').setQuality(v) end,
  treeDistance = function(v)
    require('beamngEarth/trees').setDistance(v)
    sendGraphics()          -- (the server's tree tiles reach as far)
  end,
  -- (draw selection in the mod from rows already sent: no server message; 'normal' leaves trees.lua as it was)
  propDistance = function(v) require('beamngEarth/trees').setPropDistance(v) end,
  -- (core requires rimskirt.lua only when on; off: cleared and dropped)
  rimSkirt = function(v)
    local core = ext('beamngEarth_core')
    if core and core.setRimSkirt then core.setRimSkirt(v == true) end
    sendGraphics()
  end,
  terrainDetail = sendGraphics,
  lodPx = sendGraphics,
  buildingDistance = sendGraphics,
  groundPhoto = function(v)
    require('beamngEarth/terrain').setPhotoSize(tonumber(v))
    sendGraphics()
  end,
  grassDistance = function(v) require('beamngEarth/groundcover').setDistance(v) end,
  terrainShadows = function(v)
    require('beamngEarth/terrain').setCastShadows(v)
    require('beamngEarth/farfield').setCastShadows(v)
  end,
  objectDetail = function(v) require('beamngEarth/enginepref').setLevel(v, inOurLevel()) end,
  streetLampBrightness = function(v) require('beamngEarth/nightlights').setBrightness(v) end,
  streetLampGlow = function(v) require('beamngEarth/nightlights').setGlow(v) end,
  streetLampBeam = function(v) require('beamngEarth/nightlights').setBeam(v) end,
  nightLights = function(v) require('beamngEarth/nightlights').setLightCount(v) end,
  distantTraffic = function(v) require('beamngEarth/trafficvisuals').setEnabled(v) end,
  distantTrafficWithoutTraffic = function(v) require('beamngEarth/trafficvisuals').setWithoutTraffic(v) end,
  distantTrafficQuality = function(v) require('beamngEarth/trafficvisuals').setQuality(v) end,
  groundCover = function(v) require('beamngEarth/groundcover').setEnabled(v) end,
  groundCoverDensity = function(v) require('beamngEarth/groundcover').setDensity(v) end,
  rocks = function(v) require('beamngEarth/trees').setGroupEnabled({ 'rock', 'desert_rock' }, v) end,
  powerPlants = function(v)
    local core = ext('beamngEarth_core')
    if core and core.setPowerPlants then core.setPowerPlants(v == true) end
  end,
  plumeDetail = function(v)
    local ok, pl = pcall(require, 'beamngEarth/plumes')
    if ok and pl and pl.setQuality then pl.setQuality(v) end
  end,
  highwaySigns = function(v)
    local core = ext('beamngEarth_core')
    if core and core.setHighwaySigns then core.setHighwaySigns(v) else require('beamngEarth/roads').setSignsEnabled(v) end
  end,
  directionSigns = function(v)
    local core = ext('beamngEarth_core')
    if core and core.setDirectionSigns then core.setDirectionSigns(v) end
  end,
  roadSigns = function(v)
    local core = ext('beamngEarth_core')
    if core and core.setRoadSigns then core.setRoadSigns(v) end
  end,
  germanJunctionSigns = function(v)
    local core = ext('beamngEarth_core')
    if core and core.setGermanJunctionSigns then core.setGermanJunctionSigns(v) end
  end,
  roadDetail = function(v)
    local core = ext('beamngEarth_core')
    if core and core.setRoadWear then core.setRoadWear(v) end
  end,
  townSigns = function(v)
    local core = ext('beamngEarth_core')
    if core and core.setTownSigns then core.setTownSigns(v) end
  end,
  adaptiveTraffic = function(v) require('beamngEarth/navgraph').setAdaptive(v) end,
  rumbleStrips = function(v) require('beamngEarth/rumble').setEnabled(v) end,
  softDrag = function(v) require('beamngEarth/softdrag').setEnabled(v) end,
  deckGuard = function(v) require('beamngEarth/deckguard').setEnabled(v) end,
  roads = function(v)
    local core = ext('beamngEarth_core')
    if core and core.setRoadsEnabled then core.setRoadsEnabled(v) else require('beamngEarth/roads').setEnabled(v) end
  end,
  dashboardSatellite = function(v)
    local dashboard = ext('beamngEarth_dashboard')
    if dashboard and dashboard.setEnabled then dashboard.setEnabled(v) end
  end,
  hudVisible = function(v)
    if M.pageExists() then ui.visible = v end
  end,
  creditsVisible = function(v) credits.setEnabled(v) end,
  profilerMode = function(v) require('beamngEarth/profiler').setMode(v) end,
  runtimeProfiler = function(v) require('beamngEarth/profiler').setEnabled(v) end,
  statusBar = function(v) require('beamngEarth/statusbar').enabled = v and true or false end,
  navHud = function(v) require('beamngEarth/navhud').enabled = v and true or false end,
  navLimit = function(v) require('beamngEarth/navhud').limit = v end,
  navVoice = function(v) require('beamngEarth/navhud').voice = v end,
  navVoiceName = function(v) require('beamngEarth/navhud').voiceName = v end,
  navVoiceSpeed = function(v) require('beamngEarth/navhud').voiceSpeed = v end,
  navVoiceVolume = function(v) require('beamngEarth/navhud').voiceVolume = v end,
  minimapZoom = function(v) require('beamngEarth/minimapview').zoom = v end,
  minimapNames = function(v) require('beamngEarth/minimapview').names = v and true or false end,
  autodriveSpeedOffsetMph = function(v) require('beamngEarth/gps').setSpeedOffsetMph(v) end,
  creditsCorner = function(v) credits.setCorner(v) end,
  creditsSize = function(v) credits.setSize(v) end,
  cacheCapGb = function()
    local core = ext('beamngEarth_core')
    if core and core.cacheSetCap then core.cacheSetCap(M.cacheCapGb()) end
  end,
  maxRamGb = function()
    local core = ext('beamngEarth_core')
    if core and core.memorySetLimit then core.memorySetLimit(M.maxRamGb()) end
  end,
  devOutlineKm = function(v)
    local dev = ext('beamngEarth_dev')
    if dev and dev.setParam then dev.setParam('outlineKm', v) end
  end,
  devMapKm = function(v)
    local dev = ext('beamngEarth_dev')
    if dev and dev.setParam then dev.setParam('mapKm', v) end
  end,
  -- hazeStrength: a placeholder until the haze exists (v1.4 M1h)
}

function M.apply(key)
  local f = M.APPLY[key]
  if not f then return end
  local ok, err = pcall(f, values[key])
  if not ok then log('W', 'beamngEarth', 'settings: applying ' .. key .. ' failed: ' .. tostring(err)) end
end

function M.applyAll()
  for _, k in ipairs(M.ORDER) do if k ~= 'hudVisible' then M.apply(k) end end
end

-- Validate, store and apply one value. The page's lamp sliders share a trailing save.
function M.set(key, v, fromPage)
  local val, err = M.validate(key, v)
  if val == nil then return { ok = false, error = err, value = values[key] } end
  if key == 'quality' then
    if M.PRESETS[val] then return M.setQuality(val) end
    if val == 'auto' then
      local saved = M.resolveAuto() ~= false
      M.applyAll()
      return { ok = saved, value = values.quality, settings = M.getAll(), error = (not saved) and M.SAVE_FAILED or nil }
    end
  end
  values[key] = val
  if key == 'navVoice' and val ~= 'off' then values.navVoiceOn = val end
  local follows = false
  for _, k in ipairs(M.PRESET_KEYS) do if k == key then follows = true end end
  if follows then values.quality = M.matchingPreset() or 'custom' end     -- (a knob moved: Custom, or the preset it now is)
  if fromPage and M.SCHEMA[key].debounceSave then
    lampSaveIn = 0.25
    M.apply(key)
    return { ok = true, value = val, quality = values.quality }
  end
  local saved = M.commit()
  if not saved and M.isRestartKey(key) then
    -- (a setting read at the server's start counts only through the file: not written, the page keeps the last saved
    -- value (M.commit put it back) and says so, instead of showing one the next start would not apply, Codex r277 #6,
    -- r279-flip3 #3)
    return { ok = false, error = M.SAVE_FAILED, value = values[key], quality = values.quality }
  end
  M.apply(key)
  -- (a setting applied now but not written: in force until the game closes; the page says it was not kept)
  return { ok = true, value = val, quality = values.quality, saved = saved or nil,
    error = (not saved) and 'the settings file could not be written: in force until the game closes' or nil }
end

------------------------------------------------------------------------------------------
-- the settings page

-- Does the pause-menu page exist? index.js says so, or the pause menu lists our button.
function M.pageExists()
  if pageFlag then return true end
  local pa = ext('ui_pause_actions')
  if not pa or not pa.getVisibleModTabs then return false end
  local ok, tabs = pcall(pa.getVisibleModTabs)
  if not ok or type(tabs) ~= 'table' then return false end
  for _, tab in ipairs(tabs) do
    for _, b in ipairs(tab.buttons or {}) do
      if b.id == M.BUTTON_ID then pageFlag = true; return true end
    end
  end
  return false
end

-- The window becomes the compact HUD once the page exists; hidden unless hudVisible.
local function applyHud()
  ui.compact = true
  ui.hudHidden = not values.hudVisible
  ui.visible = values.hudVisible
end

function M.setPageExists(on)
  pageFlag = on and true or false
  if pageFlag then applyHud() end
  return pageFlag
end

-- Called by core at level start: is the window hidden there? (Nothing changes without the page.)
function M.hudHiddenAtStart()
  if not M.pageExists() then return false end
  applyHud()
  return not values.hudVisible
end

function M.uiState()
  local core = ext('beamngEarth_core')
  local st = core and core._state and core._state() or nil
  local dev = ext('beamngEarth_dev')
  local status = {
    lampSaveError = lampSaveError,
    connection = net.state(), lastError = (not net.isConnected()) and net.lastError or nil,
    session = st and st.sessionId, anchorId = st and st.anchorId,
    anchorLat = st and st.anchor and st.anchor.lat, anchorLon = st and st.anchor and st.anchor.lon,
    playerLat = st and st.player and st.player.lat, playerLon = st and st.player and st.player.lon,
    dist = st and st.player and st.player.dist, rebaseDistance = rebase.distance,
    status = st and st.status or '', statusMessage = st and st.statusMessage, inOurLevel = st and st.inOurLevel or false,
    attribution = core and core.attribution and core.attribution() or '',
    credits = core and core.credits and core.credits() or nil, -- the on-screen data credits now
    -- the connection banner's state line { id, level, text, guard } (docs/ROADMAP.md "Robustness" 1)
    banner = core and core.banner and core.banner() or nil,
    update = core and core.updateInfo and core.updateInfo() or nil,  -- a newer version on GitHub
  }
  -- server features (status only): weather and gravity
  local w = ext('beamngEarth_weather')
  status.weather = w and w.statusLine and w.statusLine() or nil
  status.gravity = w and w.gravityLine and w.gravityLine() or nil
  local la = package.loaded['beamngEarth/liveaudio']
  status.weatherSound = la and la.status().text or 'Pre-recorded'
  -- the live air traffic: its line and the consent version its box asks for
  local at = ext('beamngEarth_airtraffic')
  if at and at.status then
    local a = at.status()
    status.airTrafficConsent = at.CONSENT_VERSION
    if not a.on then
      status.airTraffic = 'Off'
      status.airTrafficMessage = { key = 'settings.option.off' }
    elseif a.connected then
      status.airTraffic = string.format('%d aircraft (%s)', a.count or 0, a.credit or a.source or '')
      status.airTrafficMessage = { key = 'settings.airTraffic.count', params = { count = a.count or 0, source = a.credit or a.source or '' } }
    else
      status.airTraffic = 'Waiting for data' .. (a.error and (': ' .. a.error) or '')
      status.airTrafficMessage = a.error and { key = 'settings.airTraffic.waitingError', params = { error = a.error } }
        or { key = 'settings.airTraffic.waiting' }
    end
  end
  -- the download cache: the server's last numbers, fresh ones asked every CACHE_POLL-th call (the page
  -- polls every 2 s while it is open)
  cachePolls = cachePolls + 1
  if core and core.cacheQuery and cachePolls % M.CACHE_POLL == 1 then core.cacheQuery() end
  local c = core and core.cacheState and core.cacheState() or nil
  status.cache = { line = M.cacheLine(c), clears = c and c.clears or 0, clearedBytes = c and c.clearedBytes or nil,
    clearedText = c and c.clearedBytes and size(c.clearedBytes) or nil }
  -- the world server's memory and its limit (the server's 'memory' message), asked with the cache numbers
  if core and core.memoryQuery and cachePolls % M.CACHE_POLL == 1 then core.memoryQuery() end
  local mem = core and core.memoryState and core.memoryState() or nil
  status.memory = { line = M.memoryLine(mem) }
  -- the cache folder and the BeamMP launcher (the server's app_paths), asked with the cache numbers
  if core and core.appPath and cachePolls % M.CACHE_POLL == 1 then core.appPath() end
  status.paths = core and core.appPathState and core.appPathState() or nil
  -- the settings waiting for a world server restart, and a restart under way (core.restartState, srvrestart.lua)
  status.cliffsAvailable = core and core.cliffsAvailable and core.cliffsAvailable() or false
  -- (the page's own choices: srvrestart.pending resolves each dependent switch against its needed one as in effect, a
  -- fixed parent by its running value; restartState's fixedParents drive the rows' visibility, Codex r279-round2 P2)
  status.restart = core and core.restartState and core.restartState(values, M.ORDER, M.NEEDS) or nil
  local schema = {}
  for _, k in ipairs(M.ORDER) do
    local s = M.SCHEMA[k]
    schema[#schema + 1] = { id = k, kind = s.kind, default = s.default, min = s.min, max = s.max, values = s.values,
      label = s.label }
  end
  return { settings = M.getAll(), schema = schema, status = status,
    dev = dev and dev.state and dev.state() or nil, hudVisible = ui.visible }
end

function M.uiSet(key, v) return M.set(key, v, true) end

-- The styles window's key while the styles are off (their extension is not loaded then): where to switch them on.
function M.trafficStylesOff()
  if not ui_message then return end
  ui_message(require('beamngEarth/i18n').t('settings.trafficStylesOff', nil,
    'Traffic driver styles are off: turn them on in the BeamNG.Earth settings, Experimental'), 6, 'trafficDriverStyles')
end


-- The winter window's key while the details are off, likewise.
function M.winterGripOff()
  if not ui_message then return end
  ui_message(require('beamngEarth/i18n').t('settings.winterGripOff', nil,
    'Winter road details are off: turn them on in the BeamNG.Earth settings, Experimental'), 6, 'winterGrip')
end

function M.uiReset()
  values = defaults()
  M.resolveAuto()                               -- (quality 'auto': the hardware's preset again; M.commit)
  M.commit()                                    -- (not written: the restart-bound settings keep their saved values)
  M.applyAll()
  return M.getAll()
end

-- "Restart world server" (the page's button, shown when a setting read only at the server's start differs from the
-- value it started with): the server stops cleanly and its launcher starts it again with the settings read anew; the
-- world reloads round the car, held meanwhile (core.restartServer, srvrestart.lua; server srvrestart.py).
function M.uiRestartServer()
  local core = ext('beamngEarth_core')
  if not (core and core.restartServer) then return { ok = false, error = 'mod not loaded' } end
  local ok, why = core.restartServer()
  return { ok = ok == true, error = why }
end

-- "Clear cache" (the page asked for confirmation): the server removes every download but this
-- session's and the gravity model; its answer (core.cacheState().clears + 1) carries the bytes freed.
function M.uiCacheClear()
  local core = ext('beamngEarth_core')
  if not (core and core.cacheClear) then return { ok = false, error = 'mod not loaded' } end
  local sent, why = core.cacheClear()
  if not sent then return { ok = false, error = why or 'server not connected' } end
  return { ok = true }
end

-- "Change..." (pick: the system's file window, on the server's computer) or a typed path ("Use") for the cache folder
-- (what 'cache') or the BeamMP launcher ('beammp'); the answer comes in status.paths (answers + 1).
function M.uiPathSet(what, pick, path)
  if what ~= 'cache' and what ~= 'beammp' then return { ok = false, error = 'unknown path' } end
  local core = ext('beamngEarth_core')
  if not (core and core.appPath) then return { ok = false, error = 'mod not loaded' } end
  local sent, why = core.appPath(what, pick == true, path)
  if not sent then return { ok = false, error = why or 'server not connected' } end
  return { ok = true }
end

function M.uiDevSet(name, on)
  local dev = ext('beamngEarth_dev')
  if dev and dev.set then dev.set(name, on and true or false) end
  return dev and dev.state and dev.state() or nil
end

function M.uiDevPreset(name)
  local dev = ext('beamngEarth_dev')
  if dev and dev.preset then dev.preset(name) end
  return dev and dev.state and dev.state() or nil
end

-- Show / hide the HUD now (the page's "Show status HUD" switch also sets the level-start default).
function M.uiShowHud(on)
  ui.visible = on and true or false
  return ui.visible
end

-- Saved places (places.lua): the page's "Places" section. Each answers with the whole list again;
-- an error inside answers { ok = false, error } (the page would otherwise get nothing back).
local function placesCall(f, ...)
  local ok, res = pcall(f, ...)
  if ok then return res end
  log('W', 'beamngEarth', 'places: ' .. tostring(res))
  return { ok = false, error = 'Places: ' .. tostring(res), places = {}, recent = {} }
end
function M.uiPlaces() return placesCall(places.uiState) end
function M.uiPlaceAddHere(name) return placesCall(places.uiAddHere, name) end
function M.uiPlaceAdd(name, text) return placesCall(places.uiAdd, name, text) end
function M.uiPlaceRename(id, name) return placesCall(places.uiRename, id, name) end
function M.uiPlaceDelete(id) return placesCall(places.uiDelete, id) end
function M.uiPlaceGo(id) return placesCall(places.uiGo, id) end
function M.uiPlaceGoText(text) return placesCall(places.uiGoText, text) end
function M.uiPlaceGoRecent(i, lat, lon) return placesCall(places.uiGoRecent, i, lat, lon) end

-- The Add-ons page (EarthAddons.vue; addons.lua through beamngEarth_core._addons). Each answers a table; an error inside
-- answers { ok = false, error }.
function M.addonsCall(name, ...)
  local core = ext('beamngEarth_core')
  local a = core and core._addons
  if not a then return { ok = false, error = 'BeamNG.Earth is not loaded' } end
  local ok, res, why = pcall(a[name], ...)
  if not ok then
    log('W', 'beamngEarth', 'add-ons: ' .. tostring(res))
    return { ok = false, error = 'Add-ons: ' .. tostring(res) }
  end
  if type(res) == 'table' then return res end
  return { ok = res == true, error = why }
end
function M.uiAddons() return M.addonsCall('uiState') end
function M.uiAddonsRefresh() return M.addonsCall('request', true) end
function M.uiAddonOpen(id, refresh) return M.addonsCall('requestDetail', id, refresh) end
function M.uiAddonDetail(id) return M.addonsCall('uiDetail', id) end
function M.uiAddonInstall(id, agreed, offer) return M.addonsCall('install', id, agreed, offer) end
function M.uiAddonManage(id, op, removal) return M.addonsCall('manage', id, op, removal) end
function M.uiAddonAdd(repo) return M.addonsCall('add', repo) end
function M.uiAddonForget(id) return M.addonsCall('forget', id) end
function M.uiAddonOptions(id, values) return M.addonsCall('setOptions', id, values) end

------------------------------------------------------------------------------------------
-- The world map (ui/ui-vue/mods/beamngEarth/EarthMap.vue: a route of its own, and a pause-menu
-- button; tiles from the server's 127.0.0.1 endpoint, server/maptiles.py, port in hello.mapPort).

M.MAP_ROUTE = 'beamngEarthMap' -- index.js registers the route under this name
M.SETTINGS_ROUTE = 'beamngEarthSettings' -- the full settings page (index.js; the pause menu's card opens it)

function M.openSettings()
  return M.navigate(M.SETTINGS_ROUTE)
end

-- The page's Back (and Esc): the menu it was opened from (the pause menu in a level, the main menu outside one)
function M.closeSettings()
  return M.navigate('menu')
end
local mapOpen = false

-- The player's heading in degrees clockwise from north (the bubble's +y is north, +x east), or nil.
local function playerHeading()
  local gpv = rawget(_G, 'getPlayerVehicle')
  local veh = gpv and gpv(0)
  if not veh then return nil end
  local ok, dir = pcall(function() return veh:getDirectionVector() end)
  if not ok or not dir then return nil end
  if math.abs(dir.x) + math.abs(dir.y) < 1e-6 then return nil end
  local h = math.deg(math.atan2(dir.x, dir.y))
  -- from true north (the map's up): the frame's +y is north only at the anchor
  local core = ext('beamngEarth_core')
  local st = core and core._state and core._state() or nil
  local a = st and st.anchor
  if a and a.northAt then
    local okP, p = pcall(function() return veh:getPosition() end)
    local okN, nx, ny = pcall(a.northAt, a, okP and p and p.x or 0, okP and p and p.y or 0)
    if okN and tonumber(nx) and tonumber(ny) then h = h - math.deg(math.atan2(nx, ny)) end
  end
  return (h + 360) % 360
end

-- The map's tiles as files (the game's UI browser cancels every http request, even to 127.0.0.1): list
-- {{z, x, y, layer}, ...} the map shows, the most wanted first (layer 'sat' when left out, 'map', 'labels'); returns
-- the keys "layer/z/x/y" whose file is there (mapTilePath) and asks the server for the others (map_tiles): the
-- whole missing list whenever it changes, and again every MAP_ASK_S while some are missing. The server builds the
-- newest list first and drops what it no longer has (server/maptiles.py TileFiles), so a list that became empty
-- goes out too (it cancels).
-- A 'sat' tile with only its stand-in there (server maptiles.PROV_DIR: a later source standing in for a better one
-- that could not be read yet) comes back as "satp/z/x/y" (its file: mapTilePath('satp', ...)) and is still asked for:
-- the server builds it again now and then, and the real one's own path makes the screens load it.
M.MAP_ASK_S = 4
M.MAP_TILES_DIR = '/temp/beamngEarth/maptiles2/'      -- (server maptiles.MAP_DIR: a new folder drops Sentinel-only finals)
M.MAP_LAYERS = { sat = '.jpg', map = '.jpg', labels = '.png' }   -- server maptiles.LAYERS
function M.mapTilePath(layer, z, x, y)
  local zxy = string.format('%d/%d/%d', z, x, y)
  if layer == 'sat' then return M.MAP_TILES_DIR .. zxy .. '.jpg' end   -- (where it always was)
  if layer == 'satp' then return M.MAP_TILES_DIR .. 'prov/' .. zxy .. '.jpg' end
  return M.MAP_TILES_DIR .. layer .. '/' .. zxy .. M.MAP_LAYERS[layer]
end
local mapSent, mapSentAt = '', nil
function M.mapTiles(list)
  local ready, missing, keys = {}, {}, {}
  for _, t in ipairs(type(list) == 'table' and list or {}) do
    local z, x, y = tonumber(t[1]), tonumber(t[2]), tonumber(t[3])
    local layer = t[4] == nil and 'sat' or t[4]
    if z and x and y and type(layer) == 'string' and M.MAP_LAYERS[layer] then
      local key = string.format('%s/%d/%d/%d', layer, z, x, y)
      if FS:fileExists(M.mapTilePath(layer, z, x, y)) then
        ready[#ready + 1] = key
      else
        if layer == 'sat' and FS:fileExists(M.mapTilePath('satp', z, x, y)) then
          ready[#ready + 1] = string.format('satp/%d/%d/%d', z, x, y)
        end
        missing[#missing + 1] = { z, x, y, layer }
        keys[#keys + 1] = key
      end
    end
  end
  local sig = table.concat(keys, ',')
  local now = os.clock()
  if sig ~= mapSent or (#missing > 0 and (not mapSentAt or now - mapSentAt > M.MAP_ASK_S)) then
    local core = ext('beamngEarth_core')
    if core and core.requestMapTiles and core.requestMapTiles(missing) then
      mapSent, mapSentAt = sig, now
    end
  end
  return ready
end

-- What the map polls every second: the player, the places, the tile endpoint, the credits.
-- The other players of a BeamMP session for the map's arrows and its Players list ({ { pid, name, lat, lon, h } },
-- mpsession.others()), nil outside one.
local function otherPlayers()
  local okB, inMP = pcall(function() return require('beamngEarth/beammp').inSession() end)
  if not okB or not inMP then return nil end
  local ok, list = pcall(function() return require('beamngEarth/mpsession').others() end)
  -- (none: nil, an empty Lua table reaches the map as {} and not [])
  return ok and type(list) == 'table' and next(list) ~= nil and list or nil
end

-- The map's weather + local-time badge (the player's spot): sky.lua's real local clock for the lat/lon, and the
-- latest 'weather' message's code/temperature (weather.current(), a plain table; weather.status() is a dumps()
-- string for the console, too slow to parse every second). nil when neither is up yet.
local function localWeatherBadge()
  local okS, sky = pcall(require, 'beamngEarth/sky')
  local sst = okS and sky.status and sky.status()
  local okW, weather = pcall(require, 'beamngEarth/weather')
  local m = okW and weather.current and weather.current()
  if not (sst and sst.localTime) and not m then return nil end
  -- night: the game's sun under the horizon (its own clock: Real or Manual), else the weather message's isDay
  local night = nil
  if sst and sst.sunElev then night = sst.sunElev < sky.NIGHT_ELEV_DEG
  elseif m and m.isDay ~= nil then night = not m.isDay end
  return {
    localTime = sst and sst.localTime or nil,
    code = m and m.code or nil,
    night = night,
    tempC = m and (m.tempC or m.slTempC) or nil,
    metric = require('beamngEarth/gps').metric(),      -- (the game's unit: the badge's °C or °F)
  }
end

-- The GPS's state for the maps with the guidance's part (navhud.mapState).
-- (a key: the minimap a step closer, d -1, or farther, d 1; kept as the setting)
function M.minimapZoom(d) M.set('minimapZoom', require('beamngEarth/minimapview').step(M.get('minimapZoom'), d)) end

function M._gpsState()
  local gps = require('beamngEarth/gps')
  return require('beamngEarth/navhud').mapState(gps.status(), gps.guide())
end

local mapPolledAt = nil    -- when the map last asked for its state (MAP_LOST_S)
function M.uiMapState(drivenSeq, drivenEpoch)
  mapPolledAt = os.clock()
  local core = ext('beamngEarth_core')
  local st = core and core._state and core._state() or nil
  local pl = core and core.carPlace and core.carPlace() or st and st.player
  local ok, ps = pcall(places.uiState)
  if not ok then ps = { places = {}, recent = {} } end
  return {
    connected = net.isConnected(), connection = net.state(),
    mapPort = net.isConnected() and st and st.mapPort or nil,
    player = (pl and pl.lat) and { lat = pl.lat, lon = pl.lon, heading = playerHeading(), speed = pl.speed } or nil,
    others = otherPlayers(),
    places = ps.places, recent = ps.recent, cannotGo = ps.cannotGo,
    attribution = core and core.attribution and core.attribution() or '',
    creditsByArea = core and core.creditsByArea and core.creditsByArea() or nil,
    gps = M._gpsState(),
    gpsRev = require('beamngEarth/gps').stopsRev(),  -- (also with no destination: the maps' writes are made from it)
    metric = require('beamngEarth/gps').metric(),     -- (the game's length unit with no GPS route: the Players list)
    mapDate = core and core.mapDataDate and core.mapDataDate() or nil,     -- (the world's map data: both maps say it)
    weather = localWeatherBadge(),
    roadsDriven = require('beamngEarth/roads_driven').uiState(drivenSeq, drivenEpoch),
  }
end

-- Full roads driven snapshot requested only on init / recovery (Issue #365)
function M.uiDrivenLines()
  local ok, res = pcall(function() return require('beamngEarth/roads_driven').uiSnapshot() end)
  return ok and res or {}
end

-- Teleport from the map (the page asked "Teleport here?" first); recorded in the recent places.
-- The map's "Teleport here?" box opened (or a search result picked): load the place ahead (core.preloadPlace).
-- hover: a search result, saved or recent place the pointer rests on (the light part).
function M.uiMapPreload(lat, lon, hover)
  local core = ext('beamngEarth_core')
  return { ok = core ~= nil and core.preloadPlace ~= nil
    and core.preloadPlace(tonumber(lat), tonumber(lon), hover == true) or false }
end

function M.uiMapTeleport(lat, lon, name)
  local ok, why = places.goTo(lat, lon, name)
  return { ok = ok and true or false, error = (not ok) and why or nil }
end

-- The maps' ONE GPS write (tq250/tq257, GitHub #935 / #886): set the destination, the stops, or Clear. points
-- { {lat, lon, name}... }: the stops in order, the destination last (gps.setQueue: driven to one after another, tq266;
-- one point: a plain destination; none: Clear). rev: the GPS state's revision the edit was made from (gps.stopsRev, uiMapState's gpsRev), required: a write
-- from any other (a stop passed, arrived, another edit taken first, a reload, none given) is refused (stale), never
-- written over the GPS (tq255/tq257, Codex r250a/r250b). { ok, error, stale, rev: the revision now }.
function M.uiMapRoute(points, rev)
  local gps = require('beamngEarth/gps')
  local now = gps.stopsRev()
  if type(rev) ~= 'number' or rev ~= now then
    return { ok = false, stale = true, error = 'The GPS changed meanwhile: try again', rev = now }
  end
  if type(points) == 'table' and next(points) == nil then
    gps.clear()
    return { ok = true, rev = gps.stopsRev() }
  end
  local ok, why = gps.setQueue(points)
  return { ok = ok == true, error = (not ok) and why or nil, rev = gps.stopsRev() }
end

-- The map's GPS "Autodrive": the player's car drives itself along the route (gps.lua) / stops doing so.
function M.uiGpsAutodrive(on)
  return { ok = true, autodrive = require('beamngEarth/gps').setAutodrive(on) }
end

-- The map's cruise buttons: one step slower (-1) or faster (1), 0 = the road's speed limit again. A step is 5 mph, or
-- 10 km/h where the game shows metric units. Counted here, so rapid clicks cannot overwrite one another with a stale
-- UI value.
function M.uiGpsSpeedOffset(dir)
  if dir ~= -1 and dir ~= 0 and dir ~= 1 then return { ok = false, error = 'Expected -1, 0 or 1' } end
  local key = 'autodriveSpeedOffsetMph'
  if dir == 0 then return M.set(key, 0) end
  local step = require('beamngEarth/gps').metric() and 10 / 1.609344 or 5
  local n = math.floor(M.get(key) / step + 0.5) + dir
  if math.abs(n * step) > M.SCHEMA[key].max then n = n - dir end
  return M.set(key, n * step)
end

-- The GPS's planned route for the map's line: { version, points = {{lat, lon}...}, dist, dur } or nil.
function M.uiGpsRoute()
  return require('beamngEarth/gps').route()
end

-- The maps' switch for the turn announcements: off, or on again as they were (a chime stays a chime).
function M.uiGpsVoice(on)
  return M.uiSet('navVoice', on and values.navVoiceOn or 'off')
end

-- The settings page's Test button: an announcement as it sounds now.
function M.uiVoiceTest()
  require('beamngEarth/navhud').test(require('beamngEarth/gps').metric())
end

-- The planned route's directions for the maps' list (navhud.list), or nil.
function M.uiGpsSteps()
  return require('beamngEarth/navhud').list(require('beamngEarth/gps').guide())
end

-- The world map's power plant layer (server powerplants.py): ask (lat, lon, rKm -> { id } or { error }) and poll (id ->
-- nil while waiting, else { items = {{id, lat, lon, name, fuel, mw, closed, closedYear, km}...}, error }).
local plantAskId = 0
function M.uiPlants(lat, lon, rKm)
  local core = ext('beamngEarth_core')
  if not core or not core.requestPlants then return { error = 'BeamNG.Earth is not loaded' } end
  plantAskId = plantAskId + 1
  if not core.requestPlants(plantAskId, tonumber(lat), tonumber(lon), tonumber(rKm)) then
    return { error = 'Companion server not connected' }
  end
  return { id = plantAskId }
end
function M.uiPlantsResult(id)
  local core = ext('beamngEarth_core')
  return core and core.takePlants and core.takePlants(tonumber(id)) or nil
end

-- The 2D map's shops and places, and the border of the city at its middle (server mapextras.py): ask (what 'places' |
-- 'border', lat, lon, zoom, rKm -> { id } or { error }) and poll (id -> nil while waiting, else { rows } or { name,
-- rings }, with partial, error).
local extrasAskId = 0
function M.uiMapExtras(what, lat, lon, zoom, rKm)
  local core = ext('beamngEarth_core')
  if not core or not core.requestMapExtras then return { error = 'BeamNG.Earth is not loaded' } end
  extrasAskId = extrasAskId + 1
  if not core.requestMapExtras(extrasAskId, what == 'border' and 'border' or 'places', tonumber(lat), tonumber(lon),
      tonumber(zoom), tonumber(rKm)) then
    return { error = 'Companion server not connected' }
  end
  return { id = extrasAskId }
end
function M.uiMapExtrasResult(id)
  local core = ext('beamngEarth_core')
  return core and core.takeMapExtras and core.takeMapExtras(tonumber(id)) or nil
end

-- The station finder's map layers (finder.lua, server stationindex.py): ask (lat, lon, rKm, kinds {'fuel', 'ev'}, mode
-- 'map' | 'near' -> { id } or { error }) and poll (id -> nil while waiting, else { items = {{lat, lon, name, brand,
-- kind, km}...}, partial, error }); Nearest for the car (the GPS set to it, a message saying where).
function M.uiStations(lat, lon, rKm, kinds, mode)
  local f = ext('beamngEarth_finder')
  if not f then return { error = 'BeamNG.Earth is not loaded' } end
  local id, err = f.send(tonumber(lat), tonumber(lon), tonumber(rKm), kinds, mode == 'near' and 'near' or 'map')
  return id and { id = id } or { error = err }
end
function M.uiStationsResult(id)
  local f = ext('beamngEarth_finder')
  return f and f.take(tonumber(id)) or nil
end
-- The live air traffic for the settings page and the maps: { status = {on, consented, connected, count, error,
-- source, credit}, items = airtraffic.mapItems() (only with withItems and the map layer on) }.
function M.uiAirTraffic(withItems)
  local at = ext('beamngEarth_airtraffic')
  if not at then return { status = { on = false } } end
  local out = { status = at.status(), consentVersion = at.CONSENT_VERSION }
  if withItems and values.airTrafficMap ~= false then out.items = at.mapItems() end
  return out
end
-- The consent box's Turn on: the consent version recorded, then the switch on.
function M.uiAirTrafficConsent(version)
  local at = ext('beamngEarth_airtraffic')
  local v = tonumber(version) or 0
  if not at or v < at.CONSENT_VERSION then return { ok = false, error = 'old consent text' } end
  M.set('airTrafficConsent', v)
  return M.set('airTraffic', true)
end
function M.uiNearest()
  local f = ext('beamngEarth_finder')
  if not f then return { error = 'BeamNG.Earth is not loaded' } end
  f.nearest()
  return { ok = true }
end

-- The map's search-as-you-type: send (q -> { id } or { error }) and poll (id -> nil while waiting, else
-- { results = {{name, detail, kind, lat, lon}...}, error }). Biased toward the player.
local geocodeId = 0
function M.uiGeocode(q, full)
  local core = ext('beamngEarth_core')
  if not core or not core.requestGeocode then return { error = 'BeamNG.Earth is not loaded' } end
  local st = core._state and core._state() or nil
  local pl = st and st.player
  geocodeId = geocodeId + 1
  if not core.requestGeocode(geocodeId, tostring(q or ''), pl and pl.lat, pl and pl.lon, full) then
    return { error = 'Companion server not connected' }
  end
  return { id = geocodeId }
end
function M.uiGeocodeResult(id)
  local core = ext('beamngEarth_core')
  return core and core.takeGeocode and core.takeGeocode(tonumber(id)) or nil
end

-- The map's cache view (server covermap.py): ask (z, x0, y0, x1, y1, mode -> { id } or { error }) and poll (id -> nil
-- while waiting, else { z, x0, y0, w, h, cells (base64 levels), gen, ready, error }).
local cacheMapId = 0
-- Regional placement overlays: read-only geographic providers, requested only by the debug map UI (shown only when
-- the server has cliffs available or BNE_CLIFFS_DEBUG: uiCliffDebugAvailable).
function M.uiCliffDebugAvailable()
  local core = ext('beamngEarth_core')
  return core and core.cliffDebugAvailable and core.cliffDebugAvailable() or false
end
function M.uiDebugMap(layer, s, w, n, e)
  local core = ext('beamngEarth_core')
  if not core or not core.requestDebugMap then return { error = 'BeamNG.Earth is not loaded' } end
  M._debugMapId = (M._debugMapId or 0) + 1
  if not core.requestDebugMap(M._debugMapId, tostring(layer), tonumber(s), tonumber(w), tonumber(n), tonumber(e)) then
    return { error = 'Companion server not connected' }
  end
  return { id = M._debugMapId }
end
function M.uiDebugMapResult(id)
  local core = ext('beamngEarth_core')
  return core and core.takeDebugMap and core.takeDebugMap(tonumber(id)) or nil
end


function M.uiCacheMap(z, x0, y0, x1, y1, mode)
  local core = ext('beamngEarth_core')
  if not core or not core.requestCacheMap then return { error = 'BeamNG.Earth is not loaded' } end
  cacheMapId = cacheMapId + 1
  if not core.requestCacheMap(cacheMapId, tonumber(z), tonumber(x0), tonumber(y0), tonumber(x1), tonumber(y1),
      tostring(mode or 'summary')) then
    return { error = 'Companion server not connected' }
  end
  return { id = cacheMapId }
end
function M.uiCacheMapResult(id)
  local core = ext('beamngEarth_core')
  return core and core.takeCacheMap and core.takeCacheMap(tonumber(id)) or nil
end

-- Saved areas (server areas.py): a picked box's estimate (send -> { id }, poll -> nil or the estimate), a new area and
-- pause / resume / delete (send -> { id }, poll uiAreaResult -> nil or { ok, error }), the list (uiAreas).
local areaId = 0
local function areaSend(fn, ...)
  local core = ext('beamngEarth_core')
  if not core or not core[fn] then return { error = 'BeamNG.Earth is not loaded' } end
  areaId = areaId + 1
  if not core[fn](areaId, ...) then return { error = 'Companion server not connected' } end
  return { id = areaId }
end
-- mode: 'data' (the downloads) or 'world' (them, then the roads, buildings etc. built ahead: server areas.py)
local function areaMode(mode) return mode == 'world' and 'world' or 'data' end
function M.uiAreaPlan(s, w, n, e, mode)
  return areaSend('requestAreaPlan', tonumber(s), tonumber(w), tonumber(n), tonumber(e), areaMode(mode))
end
function M.uiAreaPlanResult(id)
  local core = ext('beamngEarth_core')
  return core and core.takeAreaPlan and core.takeAreaPlan(tonumber(id)) or nil
end
-- fast: the fast pre-cache (the game paused, every core: server areas.py fast mode)
-- hold: nothing of it is made until the game is closed (server areas.py, held areas)
function M.uiAreaAdd(s, w, n, e, name, mode, fast, hold)
  return areaSend('areaAdd', tonumber(s), tonumber(w), tonumber(n), tonumber(e), tostring(name or ''), areaMode(mode),
    fast == true, hold == true)
end
-- A saved route: the GPS's planned route with half m each side (the estimate, then the download, as an area's).
-- routeVer: the estimate's (its plan's routeVer): a route planned since (the next stop's leg) is refused, stale.
-- gpsRev: the GPS state's revision the estimate was made for (uiRoutePlan's): a confirmation from another (Clear, a stop
-- reached, an edit) is refused, stale, before the server is asked; no estimate while the GPS has no planned route
-- (cleared, or the next leg still planning: the server still holds the last one).
function M.uiRoutePlan(half, mode)
  local gps = require('beamngEarth/gps')
  if not gps.route() then return { error = 'The GPS has no planned route yet' } end
  local r = areaSend('requestRoutePlan', tonumber(half), areaMode(mode))
  r.gpsRev = gps.stopsRev()
  return r
end
function M.uiRouteAdd(half, name, mode, fast, routeVer, gpsRev, hold)
  if gpsRev ~= require('beamngEarth/gps').stopsRev() then
    return { error = 'The GPS changed meanwhile: estimate again', stale = true }
  end
  return areaSend('routeAdd', tonumber(half), tostring(name or ''), areaMode(mode), fast == true, tonumber(routeVer),
    hold == true)
end
function M.uiAreaCmd(area, op)
  return areaSend('areaCmd', tostring(area or ''), tostring(op or ''))
end
function M.uiAreaResult(id)
  local core = ext('beamngEarth_core')
  return core and core.takeAreaResult and core.takeAreaResult(tonumber(id)) or nil
end
function M.uiAreas()
  local core = ext('beamngEarth_core')
  local a = core and core.areasState and core.areasState()
  return { areas = a and a.areas or {}, pinnedBytes = a and a.pinnedBytes or nil, fast = a and a.fast or '' }
end

-- "lat, lon" typed in the map's search box -> { lat, lon } or { error }.
function M.uiMapParse(text)
  local lat, lon = places.parseLatLon(text)
  if not lat then return { error = lon } end
  return { lat = lat, lon = lon }
end

-- A controller on the map (the user, 2026-10-20: "make sure our map is controller compatible; see how the default map
-- handles controllers"): as the stock big map does (freeroam/bigMapMode.lua), its own action map "BigMap" is on while
-- the map is open, with the player's bindings for it (stock pads: the right stick pans, the triggers zoom, A selects;
-- X and Y come to EarthMap.vue as the menus' own 'UINavigation' events). Its
-- actions call freeroam_bigMapMode's functions by name; while our map is open those go to EarthMap.vue
-- (guihooks 'BeamNGEarthMapInput'). The stock map pauses the game; ours does not (the GPS autodrive drives on), so the
-- player's own driving controls are held off instead (the triggers would rev and brake the car), the car's inputs let
-- go first (a pedal held when the map opened would stay down), with the stock map's blocked groups.
M.MAP_INPUT_EVENT = 'BeamNGEarthMapInput'
M.MAP_BLOCKED = { 'gameCam', 'vehicleTeleporting', 'funStuff', 'freeCam', 'physicsControls',
  'vehicleSwitching', 'walkingMode', 'vehicleMenues', 'aiControls', 'photoMode', 'couplers', 'missionPopup',
  'resetPhysics', 'miniMap' }
-- ... and every driving action by name: the action filter's groups have none ('vehicle' named no group, so the sticks
-- and triggers still drove the car behind the map, the user 2026-10-21): the actions of these categories
-- (core/input/actions/vehicle.json, the vehicles' own input_actions), else this list
M.MAP_BLOCKED_CATS = { vehicle = true, vehicle_specific = true }
M.MAP_BLOCKED_DRIVING = { 'accelerate', 'brake', 'accelerate_brake', 'steering', 'steer_left', 'steer_right', 'clutch',
  'parkingbrake', 'parkingbrake_temporary', 'parkingbrake_toggle', 'shiftUp', 'shiftDown', 'gearR', 'gearN', 'gear1',
  'gear2', 'gear3', 'gear4', 'gear5', 'gear6', 'gear7', 'gear8', 'horn', 'activateStarterMotor', 'toggleShifterMode' }

-- The actions the map holds off: the stock map's groups and the driving actions (M.MAP_BLOCKED_CATS).
function M.mapBlockedActions(filter, actions)
  local out = filter.createActionTemplate(M.MAP_BLOCKED)
  local seen = {}
  for _, a in ipairs(out) do seen[a] = true end
  local all = actions and actions.getActiveActions and actions.getActiveActions()
  local n = 0
  for name, a in pairs(type(all) == 'table' and all or {}) do
    if type(a) == 'table' and M.MAP_BLOCKED_CATS[a.cat] and not seen[name] then
      out[#out + 1], seen[name], n = name, true, n + 1
    end
  end
  if n == 0 then
    for _, name in ipairs(M.MAP_BLOCKED_DRIVING) do
      if not seen[name] then out[#out + 1], seen[name] = name, true end
    end
  end
  return out
end
local mapCtl = nil      -- the stock map's functions while ours has its controls
-- The map asks for its state every second while it is open (uiMapState). With our controls on and no ask for MAP_LOST_S
-- the map is gone without its close reaching us (a level load, a UI reload): the car's controls are given back. Left
-- on, every driving action stayed blocked: the car could not drive, steer or be recovered while the menus and the free
-- camera still worked (GitHub #252).
M.MAP_LOST_S = 5

local function mapInput(kind, a, b)
  local gh = rawget(_G, 'guihooks')
  if gh then gh.trigger(M.MAP_INPUT_EVENT, { kind = kind, a = a, b = b }) end
end

-- The game's pause while the 2D map is open (setting mapPause, on by default): only the pause we made is let go of at
-- the close (a game the player had paused stays so), never in a BeamMP session. simhold is the mod's one pause door.
local mapPaused = false
function M.mapHold(on, hold)
  hold = hold or require('beamngEarth/simhold')
  if on then
    if mapPaused or values.mapPause == false or hold.mpSession() or hold.paused() then return false end
    hold.pause(true)
    mapPaused = true
    mapPolledAt = os.clock()      -- (armed here, not with the controls: the watchdog below frees the pause if the map vanishes)
    return true
  end
  if not mapPaused then return false end
  mapPaused = false
  if hold.paused() and not hold.carHeld() then hold.pause(false) end
  return true
end
function M.mapPausedByUs() return mapPaused end

function M.mapControls(on)
  pcall(M.mapHold, on)
  local bm = rawget(_G, 'freeroam_bigMapMode')
  local filter = rawget(_G, 'core_input_actionFilter')
  if on and not mapCtl and bm then
    mapCtl = { bm = bm }
    mapPolledAt = os.clock()
    for _, f in ipairs({ 'camMoveController', 'camMoveKey', 'zoomInOut', 'controllerZoom', 'zoom', 'onControllerSelect',
        'onChangeUiFilter' }) do mapCtl[f] = bm[f] end
    bm.camMoveController = function(upDown, v) mapInput(upDown and 'move_ud' or 'move_lr', v) end
    bm.camMoveKey = function(v, dir) mapInput('move_key', v, dir) end
    bm.zoomInOut = function(v, zoomIn) mapInput('zoom_trigger', v, zoomIn) end
    bm.controllerZoom = function(v) mapInput('zoom_axis', v) end
    bm.zoom = function(v) mapInput('zoom_axis', v) end
    bm.onControllerSelect = function() mapInput('select') end
    bm.onChangeUiFilter = function(v, dir) mapInput('filter', v, dir) end
    local veh = rawget(_G, 'getPlayerVehicle') and getPlayerVehicle(0)
    if veh then
      -- the pedals let go (blocked below, they would hold their last value), the steering left as it is: written
      -- here with the direct filter and no wheel angle, a force-feedback wheel locked fully right after the map until
      -- the car was respawned, G920 / G29 / Fanatec / Moza (GitHub #284); the car stands still without it
      pcall(veh.queueLuaCommand, veh, "input.event('throttle', 0, 2) input.event('brake', 0, 2) "
        .. "input.event('clutch', 0, 2)")
    end
    if filter and filter.createActionTemplate then
      pcall(function()
        filter.setGroup('beamngEarthMapBlocked', M.mapBlockedActions(filter, rawget(_G, 'core_input_actions')))
        filter.addAction(0, 'beamngEarthMapBlocked', true)
      end)
    end
    -- X and Y: the stock pads bind them to the vehicle triggers too (triggerAction1 / 2, gameplay.json), whose action map
    -- takes the press before the menus' (cui_action_2 / cui_context never came on a Steam Deck, 2026-10-21): while
    -- the map is open those two go to the map as X and Y, any other trigger as before
    local vt = rawget(_G, 'core_vehicleTriggers') or (rawget(_G, 'extensions') and extensions.core_vehicleTriggers)
    if vt and vt.onActionEvent then
      mapCtl.vt, mapCtl.vtOrig = vt, vt.onActionEvent
      vt.onActionEvent = function(id, value, ...)
        if id == 1 then mapInput('pad_x', value) return end
        if id == 2 then mapInput('pad_y', value) return end
        return mapCtl and mapCtl.vtOrig and mapCtl.vtOrig(id, value, ...)
      end
    end
    pcall(pushActionMap, 'BigMap')
    local am = scenetree.findObject('BigMapActionMap')
    if am then
      -- A handled zoom must not reach the menu action map too: its filter bindings can change the cache view.
      -- Unhandled menu navigation still passes through. Restore the map's previous policy on close.
      mapCtl.actionMap, mapCtl.trapHandledEvents = am, am.trapHandledEvents
      am.trapHandledEvents = true
    end
  elseif not on then
    if mapCtl then
      if mapCtl.vt then mapCtl.vt.onActionEvent = mapCtl.vtOrig end
      -- (pcall: the action map may be gone by now, a level unload)
      if mapCtl.actionMap then pcall(function() mapCtl.actionMap.trapHandledEvents = mapCtl.trapHandledEvents end) end
      for _, f in ipairs({ 'camMoveController', 'camMoveKey', 'zoomInOut', 'controllerZoom', 'zoom',
          'onControllerSelect', 'onChangeUiFilter' }) do mapCtl.bm[f] = mapCtl[f] end
      mapCtl = nil
    end
    pcall(popActionMap, 'BigMap')
    if filter and filter.addAction then pcall(filter.addAction, 0, 'beamngEarthMapBlocked', false) end
  end
end

function M.mapOpened(on)
  mapOpen = on and true or false
  M.mapControls(mapOpen)
end
function M.isMapOpen() return mapOpen end

-- Go to a UI screen (route): extensions.ui_router.navigate, BeamNG 0.40's way (its patch notes: "Use
-- extensions.ui_router.navigate(routeName, params) instead of guihooks.trigger('ChangeState', ...)"; it exists in 0.39.4
-- too); the old ChangeState only without it.
function M.navigate(state)
  local r = rawget(_G, 'ui_router')
  if r and r.navigate then
    local ok = pcall(r.navigate, state)
    if ok then return true end
  end
  local gh = rawget(_G, 'guihooks')
  if gh then gh.trigger('ChangeState', { state = state }) return true end
  return false
end

-- The map key before the map is there (GitHub #377, #1698: "the HUD disappears, and nothing else happens", "the map
-- doesn't load"). The map's screens are registered a moment after the game's UI is up (index.js registerMapRoute, which
-- says so with setMapReady); going to a screen the game does not know yet hides the HUD and shows nothing. Until then the
-- key says that the map is still loading, and the map opens by itself.
M.MAP_WAIT_S = 60              -- a map that is not there after this long: said, and no longer waited for
M.MAP_GUESS_S = 5              -- the settings page is there and index.js says nothing (our Lua was loaded again): taken as ready
local mapState = nil           -- true / 'failed' / 'pending' (index.js), nil: nothing said
local pageSeenAt = nil
local mapWait = nil            -- { t, to3d }: the key (to3d: the 3D map's own) was pressed before the map was ready
local mapAskAt = 0

function M.setMapReady(ok)
  mapState = ok == 'pending' and ok or (ok and true or 'failed')
  return mapState
end

local function mapReady()
  if mapState then return mapState ~= 'pending' and mapState end
  if not M.pageExists() then pageSeenAt = nil return false end
  pageSeenAt = pageSeenAt or os.clock()
  return os.clock() - pageSeenAt >= M.MAP_GUESS_S
end

local function mapSay(key, text)
  if rawget(_G, 'ui_message') then
    pcall(ui_message, require('beamngEarth/i18n').t(key, nil, text), 6, 'beamngEarthMap')
  end
end

-- (the 3D map starts at the car: without one, while the level still loads, the 2D map)
local function openMap(m3)
  local to3d = mapWait and mapWait.to3d
  mapWait = nil
  if to3d then M.toggleMap3d() return end
  if m3 and M.get('mapStyle') == '3d' and (not m3.canEnter or m3.canEnter()) then m3.enter()
  else M.navigate(M.MAP_ROUTE) end
end

-- Every frame while the key waits for the map
local function mapWaitStep()
  if mapOpen then mapWait = nil return end
  local ready = mapReady()
  if ready == true then
    openMap(rawget(_G, 'beamngEarth_map3d'))
  elseif ready == 'failed' then
    mapWait = nil
    mapSay('map.loadFailed', 'The map could not be loaded. Restart the game to try again.')
  elseif os.clock() - mapWait.t > M.MAP_WAIT_S then
    mapWait = nil
    mapSay('map.notReady', 'The map is not ready yet. Try again in a moment.')
  end
end
M._mapWaiting = function() return mapWait ~= nil end

-- true when the map is there; if not, that is said, and the map opens once it is
local function mapThere(to3d)
  local ready = mapReady()
  if ready == 'failed' then
    mapSay('map.loadFailed', 'The map could not be loaded. Restart the game to try again.')
  elseif not ready then
    mapWait = { t = mapWait and mapWait.t or os.clock(), to3d = to3d }
    mapSay('map.stillLoading', 'The map is still loading. It opens by itself as soon as it is ready.')
  end
  return ready == true
end

-- The 3D map's own key (actions/beamngEarth.json; no key by default)
function M.toggleMap3d()
  local m3 = rawget(_G, 'beamngEarth_map3d')
  if not m3 or not m3.toggle then return end
  if m3.isActive() then m3.toggle() return end
  if not mapThere(true) then return end
  if m3.canEnter and not m3.canEnter() then
    mapSay('map.needsCar', 'The 3D map starts at your car: wait until it is there.')
  else m3.toggle() end
end

-- The key binding (actions/beamngEarth.json; M and the pause menu Map via redirectBigMap): open the map, or close it back to driving.
function M.toggleMap()
  local m3 = rawget(_G, 'beamngEarth_map3d')
  if m3 and m3.isActive() then m3.toggle() return end
  if mapOpen then
    M.navigate('play')
    mapOpen = false
    return
  end
  if mapThere() then openMap(m3) end
end

-- The 2D map's "3D map" button: the 3D map instead, remembered as the map key's style from now on (the user,
-- 2026-11-07: "have the game remember which map mode the player last switched to")
function M.uiOpen3d()
  local m3 = rawget(_G, 'beamngEarth_map3d')
  if not m3 or not m3.enter then return { ok = false, error = 'the 3D map is not loaded' } end
  if m3.canEnter and not m3.canEnter() then
    return { ok = false, error = require('beamngEarth/i18n').t('map.needsCar', nil, 'The 3D map starts at your car: wait until it is there.') }
  end
  pcall(M.set, 'mapStyle', '3d')
  M.navigate('play')
  mapOpen = false
  m3.enter()
  return { ok = true }
end

------------------------------------------------------------------------------------------
-- extension hooks

-- The game's own map (the user, 2026-10-14: "replace the default map, via the keybind or the pause menu"): the M key
-- (toggleBigMap) and the pause menu's Map entry (enterBigMap) both go through freeroam_bigMapMode; in our level they
-- open this map instead (the stock big map is a 3D overhead view of a stock level). Career keeps its own; leaving
-- the level puts the stock functions back.
M.replaceBigMap = true
local bigMapOrig = nil
function M.redirectBigMap(inOurLevel)
  local bm = rawget(_G, 'freeroam_bigMapMode')
  local career = rawget(_G, 'career_career')
  local want = M.replaceBigMap and inOurLevel and bm ~= nil and not (career and career.isActive and career.isActive())
  if want and not bigMapOrig then
    bigMapOrig = { bm = bm, enter = bm.enterBigMap, toggle = bm.toggleBigMap }
    bm.toggleBigMap = function() M.toggleMap() end
    bm.enterBigMap = function() if not mapOpen then M.toggleMap() end end
  elseif not want and bigMapOrig then
    bigMapOrig.bm.enterBigMap, bigMapOrig.bm.toggleBigMap = bigMapOrig.enter, bigMapOrig.toggle
    bigMapOrig = nil
  end
end

local i18n = require('beamngEarth/i18n')
M.uiLanguagePreference = i18n.preference
M.uiSetLanguage = i18n.setPreference
M.onSettingsChanged = i18n.gameLanguageChanged
M.onLanguageChanged = i18n.gameLanguageChanged

function M.onExtensionLoaded()
  M.load()
  M.applyAll()
end

local function flushLampSave()
  if lampSaveIn then M.commit() end
end
M.onExit = flushLampSave

function M.onExtensionUnloaded()
  flushLampSave()
  M.mapOpened(false)
  M.redirectBigMap(false)
end

-- The one-time welcome (the user, 2026-10-15: "add a 1 time popup with info about this project"): shown a moment after
-- our level starts, once per WELCOME_VERSION (raise it when the page has news worth showing again).
M.WELCOME_VERSION = 1
M.WELCOME_ROUTE = 'beamngEarthWelcome' -- index.js registers the route under this name
M.WELCOME_DELAY_S = 2
local welcomeAt = nil

function M.showWelcome()
  mapWait = nil                  -- (a map waited for does not take the page's place)
  M.navigate(M.WELCOME_ROUTE)
end

-- The telemetry choice (TELEMETRY.md; the user, 2026-11-08: "give all players a popup and let them choose before
-- playing"): the server sends nothing until telemetryChoice reaches the consent version its hello names. The defaults
-- the welcome page shows are its region's (server privacyregion.py, from this computer's time zone): 'neutral' (nothing
-- ticked: the EU / EEA, China, Russia, India, unknown), 'perf_off' (performance unticked), 'all'.
M.privacyRegion = 'neutral'
M.privacyKnown = false            -- (the hello came: before it, the page shows nothing ticked and asks again)
M.telemetryConsent = 1
function M.serverPrivacy(region, consent)
  if region == 'neutral' or region == 'perf_off' or region == 'all' then M.privacyRegion = region; M.privacyKnown = true end
  if type(consent) == 'number' and consent >= 1 then M.telemetryConsent = math.floor(consent) end
  -- (a newer consent version than the one answered, learnt after the level started: the welcome page once more, once a
  -- session; a player who chose under version 1 is asked again when the performance data starts, version 2)
  local level = rawget(_G, 'getCurrentLevelIdentifier') and getCurrentLevelIdentifier()
  if M.privacyNeeded() and not M._privacyAsked and level == M.LEVEL_ID and not welcomeAt then
    M._privacyAsked = true
    welcomeAt = os.clock() + M.WELCOME_DELAY_S
  end
end
function M.privacyNeeded() return (values.telemetryChoice or 0) < M.telemetryConsent end

-- { region, needed, telemetry, perf, net } for the welcome page: before a choice, the region's defaults
function M.uiPrivacy()
  if M.privacyNeeded() and (values.telemetryChoice or 0) == 0 then     -- (asked again: the boxes as they chose before)
    local r = M.privacyRegion
    local on = r ~= 'neutral' and values.telemetry ~= false       -- (a player who had switched it off: still off)
    return { region = r, known = M.privacyKnown, needed = true, telemetry = on, net = on, perf = on and r == 'all' }
  end
  return { region = M.privacyRegion, known = M.privacyKnown, needed = M.privacyNeeded(), telemetry = values.telemetry ~= false,
    net = values.telemetryNet ~= false, perf = values.telemetryPerf ~= false }
end

-- EarthWelcome.vue's buttons: seen, and the telemetry choice it shows (choice: { telemetry, perf, net }) made.
function M.uiWelcomeDone(choice)
  if (values.welcomeSeen or 0) < M.WELCOME_VERSION then M.set('welcomeSeen', M.WELCOME_VERSION) end
  if type(choice) == 'table' then
    M.set('telemetry', choice.telemetry == true)
    M.set('telemetryPerf', choice.telemetry == true and choice.perf == true)
    M.set('telemetryNet', choice.telemetry == true and choice.net == true)
    M.set('telemetryChoice', M.telemetryConsent)
  end
  return { ok = true }
end

-- Automation (tools/benchmark.py, autodrive_perf.py: mcp.quiet_ui) keeps the page away for this game session only; the
-- player still gets it on their next start.
M.welcomeSuppressed = false

-- The settings page's Feedback buttons ('report': the report window, Ctrl+Shift+E; 'profiler': Ctrl+Shift+Y): the pause
-- menu closes first, and the report runs FEEDBACK_FRAMES frames later, so its screenshot is the world, not the menu.
M.FEEDBACK_FRAMES = 6
local feedbackQ = nil      -- { what, frames } waiting for the menu to go

function M.feedback(what)
  if what ~= 'report' and what ~= 'profiler' then return { error = 'unknown' } end
  M.navigate('play')
  feedbackQ = { what = what, frames = M.FEEDBACK_FRAMES }
  return { ok = true }
end

-- X and Y on the map are the menus' cui_action_2 / cui_context; the UI turns each menu action's map on only for an
-- element that says it takes it, and off again on a route or scope change (with the map open both were off on a Steam
-- Deck, 2026-10-21; turned on, X worked once, then the reopened map had them off). Kept on while the map is open.
M.MAP_MENU_ACTIONS = { cui_action_2 = true, cui_context = true }
M.MAP_MENU_CHECK_S = 0.25
local menuCheckAt = 0
local function keepMapMenuActions()
  local b = rawget(_G, 'core_input_bindings')
  if not (b and b.getMenuActionStates and b.setMenuActionsEnabled) or os.clock() < menuCheckAt then return end
  menuCheckAt = os.clock() + M.MAP_MENU_CHECK_S
  local states = b.getMenuActionStates() or {}
  for name in pairs(M.MAP_MENU_ACTIONS) do
    if states[name] == false then pcall(b.setMenuActionsEnabled, M.MAP_MENU_ACTIONS) return end
  end
end

-- Our map's hold on the controls let go (the map is not open any more, or its close never came: MAP_LOST_S).
-- (also the map's own pause: it holds without the controls when the stock big map mode is missing)
local function releaseMap(why)
  if not mapCtl and not mapPaused then return end
  log('W', 'beamngEarth', 'map controls given back: ' .. why)
  mapOpen = false
  if mapCtl then M.mapControls(false) else M.mapHold(false) end
end

function M.onUpdate(dtReal)
  if lampSaveIn and dtReal then
    lampSaveIn = lampSaveIn - dtReal
    if lampSaveIn <= 0 then M.commit() end
  end
  if mapOpen then keepMapMenuActions() end
  if (mapCtl or mapPaused) and mapPolledAt and os.clock() - mapPolledAt > M.MAP_LOST_S then
    releaseMap(string.format('the map has not asked for %.0f s', os.clock() - mapPolledAt))
  end
  if feedbackQ then
    feedbackQ.frames = feedbackQ.frames - 1
    if feedbackQ.frames <= 0 then
      local what, rep = feedbackQ.what, ext('beamngEarth_report')
      feedbackQ = nil
      if rep then if what == 'report' then rep.note() else rep.profiler() end end
    end
  end
  -- (the welcome page is registered with the map: held back until they are there, also after a failure that recovers)
  -- (nor over the 3D map, which would come back over it: after it)
  local m3 = welcomeAt and rawget(_G, 'beamngEarth_map3d')
  if welcomeAt and os.clock() >= welcomeAt and (M.welcomeSuppressed or mapReady() == true
    and not (m3 and (m3.isActive() or m3.isTransitioning and m3.isTransitioning()))) then
    welcomeAt = nil
    if not M.welcomeSuppressed then M.showWelcome() end
  end
  if mapWait then mapWaitStep()
  elseif mapState == nil and os.clock() >= mapAskAt then     -- (MAP_GUESS_S counts from when the page is there)
    mapAskAt = os.clock() + 1
    mapReady()
  end
end

-- (what was waiting to open belonged to the level left)
function M.onClientEndMission() mapWait, welcomeAt = nil, nil end

-- other extensions (sky, dev) may load after this one: apply again once the level runs
function M.onClientPostStartMission()
  releaseMap('a level started')
  appliedView = nil
  M.applyAll()
  local level = rawget(_G, 'getCurrentLevelIdentifier') and getCurrentLevelIdentifier()
  if level == M.LEVEL_ID and ((values.welcomeSeen or 0) < M.WELCOME_VERSION or M.privacyNeeded()) then
    welcomeAt = os.clock() + M.WELCOME_DELAY_S       -- (and until the telemetry choice is made: before playing)
    M._privacyAsked = M.privacyNeeded() or nil
  end
end

return M
