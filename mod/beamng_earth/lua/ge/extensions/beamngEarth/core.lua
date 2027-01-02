-- BeamNG.Earth core: GE extension 'beamngEarth_core' (lua/ge/extensions/beamngEarth/core.lua).
-- Ties together the server connection, the two world-moving mechanisms - terrain-follow (frequent,
-- same anchor) and origin rebase (rare, new anchor) - the far field, the sky location and the UI.
-- Contract: docs/V1_3_SPEC.md (protocol 4) over docs/V1_2_DESIGN.md (its section 12 wins), over
-- docs/V1_1_SPEC.md and docs/V1_SPEC.md.
-- Every frame first opens the governor's frame (governor.lua): far-tile streaming gets a small,
-- ramped per-frame budget, and the heavy operations (terrain commit, rebase, teleport) run in
-- isolated heavy slots with no streaming in or around them.
-- Near visual (server hello.nearVisual): 'mesh' = the far-tile system draws all the ground and the
-- TerrainBlock is physics-only (render disabled, re-applied after every import); 'terrain' = v1.2.
-- Block size (server hello.blockSize, docs/V1_4_SPEC.md 3.5 M4; none = 1024, v1.3.1): 512 sets the
-- lattice, terrain-follow table, layer / flat maps and rebase staleness rule of the session
-- (setBlockSize), before anything else reads them.
-- Horizon (server hello.horizon, docs/V1_4_SPEC.md 3.6 M1h; none = off, v1.3.1): LevelInfo.visibleDistance
-- follows the server's far-field radius (status.radius, +10 %) and the sky's planet radius is the
-- tiles' (horizon.lua); the level's values come back when it ends.
-- Robustness (docs/ROADMAP.md "Robustness: no server, lost server, lost internet" 1-3): the
-- connection banner (banner.lua) says what is wrong with the world server, the edge guard
-- (edgeguard.lua) holds the car on the last physics block while the server cannot move it (never
-- while the server is healthy), and hello / pose name the session folders still in use by terrain,
-- roads and far tiles so a restarted server keeps their files (server/README.md).
--
-- World logic is active in our level (levels/beamng_earth) from the start, and in any other
-- level once the player teleports (for testing). Console helpers:
--   beamngEarth_core.teleport(lat, lon)   beamngEarth_core.toggleUI()   beamngEarth_core.status()
--   beamngEarth_core.setRebaseDistance(m)   beamngEarth_core.setFarBudget(ms)  (streaming budget, 1-4 ms)

local M = {}
M._anchorload = require('beamngEarth/anchorload')
-- terrain-follow moves swap in the server's .ter when it sends one (terrain.swap); false: always importMaps
M.TER_SWAP = true
-- teleports and rebases land on an anchor on its grid (geodesy.snapAnchor; teleportTo, rebaseAnchor): the server's
-- revisit cache keys on it
M.SNAP_TELEPORTS = true

-- No terrain change while the window is minimized (canvas client size 0): on 0.40.3 every crash of 2026-10-24
-- whose log shows the window state (access violation reading 0x48 at exe+0x143296, main thread) came 20-60 ms
-- after a block move or anchor resync with the window minimized (minimap's "Canvas size is invalid: 0, 0" not
-- yet followed by "valid again"); the moves wait until it is restored.
local canvasObj = nil
local function windowMinimized()
  canvasObj = canvasObj or scenetree.findObject('Canvas')
  if not canvasObj or not canvasObj.getWindowClientSizeXY then return false end
  local w, h = canvasObj:getWindowClientSizeXY()
  return w ~= nil and h ~= nil and (w <= 0 or h <= 0)
end
M.dependencies = { 'ui_imgui' }

-- Helper modules live next to this file. 'lua/ge/extensions/?.lua' is on package.path
-- (main.lua:58 extensions.addModulePath), so they resolve as 'beamngEarth/<name>'.
local geodesy = require('beamngEarth/geodesy')
local net = require('beamngEarth/net')
local terrain = require('beamngEarth/terrain')
local farfield = require('beamngEarth/farfield')
local crossover = require('beamngEarth/crossover')
local rebase = require('beamngEarth/rebase')
local follow = require('beamngEarth/follow')
local lattice = require('beamngEarth/lattice')
local governor = require('beamngEarth/governor')
local camshift = require('beamngEarth/camshift')
local stopwatch = require('beamngEarth/stopwatch')
local horizon = require('beamngEarth/horizon')
local ui = require('beamngEarth/ui')
local settings = require('beamngEarth/settings') -- the pause-menu page's values (docs/DEVTOOLS.md)
local credits = require('beamngEarth/credits') -- the on-screen data credits (docs/DEVTOOLS.md)
local statusbar = require('beamngEarth/statusbar') -- the slim bar at the top: street, place, loading, fps
M.statusbar = statusbar   -- (map3d.lua's screen reads statusbar.location())
local loadprogress = require('beamngEarth/loadprogress') -- the bar's loading line after a teleport
local places = require('beamngEarth/places') -- saved and recent places (the settings page)
local levelinfo = require('beamngEarth/levelinfo') -- the level select's spawn points: the places, Random
local banner = require('beamngEarth/banner') -- the connection banner (docs/DEVTOOLS.md)
local hudapps = require('beamngEarth/hudapps') -- the same three as BeamNG UI apps (the ".Earth" app layout)
local edgeguard = require('beamngEarth/edgeguard') -- never fall off the last block (docs/ROADMAP.md)
local drophold = require('beamngEarth/drophold') -- a car dropped far away waits for its ground
local groundcover = require('beamngEarth/groundcover') -- grass on the surface layers (docs/ROADMAP.md v1.5)
local roads = require('beamngEarth/roads') -- DecalRoads from the server's road tiles (docs/ROADMAP.md v1.6)
local sea = require('beamngEarth/sea') -- the sea's WaterBlock tiles (server seatiles.py)
local trees = require('beamngEarth/trees') -- trees, bushes, rocks (server vegetation.py)
local ambience = require('beamngEarth/ambience') -- forest wind and room tone (the stock core_audioForest)
local pumpjacks = require('beamngEarth/pumpjacks') -- oil wells' pump jacks (server oilwells.py)
local nightlights = require('beamngEarth/nightlights') -- the buildings' windows lit at night
pumpjacks.onCollide = roads.markCollisionDirty
require('beamngEarth/windturbines').onCollide = roads.markCollisionDirty
local parking = require('beamngEarth/parking') -- parked cars on the road tiles' spots (stock gameplay_parking)
local gasstations = require('beamngEarth/gasstations') -- pumps and the stock refuel prompt (server gasstations.py)
-- (the stations' pump islands: lit at night)
nightlights.providers.gas = function() return gasstations.lightPoints() end
-- (the tunnels' lights at night: by day the engine's sky light is not shut out of our tunnel meshes, so lights there
-- changed nothing, 2026-10-27)
nightlights.providers.tunnel = function() return ambience.tunnelLights() end
gasstations.onCollide = roads.markCollisionDirty
local navgraph = require('beamngEarth/navgraph')
local postfx = require('beamngEarth/postfx')       -- no far depth-of-field blur in our level
local gps = require('beamngEarth/gps')               -- the game's GPS route to a place picked on the world map
local collisionfoci = require('beamngEarth/collisionfoci') -- other vehicles' collision islands
local terrainpatch = require('beamngEarth/terrainpatch')   -- ground under the islands off the terrain block
local farcars = require('beamngEarth/farcars')             -- far player cars saved, taken out and put back
local fociBroken = false
-- The pose's foci: the last collision foci (collisionfoci.lua), rounded, at most 16 (earthd FOCI_MAX); nil when none.
local function poseFoci()
  local f = collisionfoci.last
  if not f or #f == 0 then return nil end
  local out = {}
  for i = 1, math.min(#f, 16) do
    out[i] = { x = math.floor(f[i].x + 0.5), y = math.floor(f[i].y + 0.5), r = f[i].r, trees = f[i].trees }
  end
  return out
end
local beammp = require('beamngEarth/beammp')           -- BeamMP sessions: the install recommendation
local mpsession = require('beamngEarth/mpsession')     -- BeamMP sessions (the plugin's anchors, damage, joining)
local mpanchor = require('beamngEarth/mpanchor')       -- BeamMP: other players' positions into our frame (PR #88)
local seasonlook = require('beamngEarth/seasonlook')   -- the trees' leaves in the season (hello.season) -- the AI road graph for the stock traffic and AI (map.reset)
local perflog = require('beamngEarth/perflog')         -- hitches and frame-rate drops into server.log (perflog.lua)

local LEVEL_ID = 'beamng_earth'
local MOD_VERSION = '0.4.0'
M.MOD_VERSION = MOD_VERSION
-- The release this copy of the mod came with (release.lua, written by tools/package.py into a BeamMP server's copy), or
-- nil (the dev tree, an older package): the hello names it so the app can say when it is not its own.
function M.releaseVersion()
  local ok, rel = pcall(require, 'beamngEarth/release')
  return ok and type(rel) == 'string' and rel or nil
end
local lastHello = nil     -- the last server hello (scalars only; report.lua's hardware.json)
local PROTOCOL = 4
-- Far-tile artefact formats the mod reads: 3 (v1.3.1, 32-cell tiles) and 4 (docs/V1_4_SPEC.md 3.1
-- M1: 64-cell tiles down to L-1, hello.cells, far_tile.tex). hello.format = the newest (FORMAT).
local FORMAT = 4
local FORMATS = { 3, 4 }
local POSE_INTERVAL = 0.5      -- ~2 Hz
local SKY_INTERVAL = 5.0       -- TimeOfDay lat/lon follow
local VISIBLE_DISTANCE = 100000
local LAG_PROBE_FRAMES = 10   -- simulated frames to watch for a rebase's vehicle move to show up
local PLACE_DELAY_FRAMES = 2   -- let the collision rebuild settle before placing the vehicle
M.FLOOR_WAIT_S = 180           -- s a teleport waits for a tunnel's floor or a bridge's deck once the place is loaded (waitStep)
M.TELEPORT_RETRY_MAX_S = 60    -- s at most between the tries of a teleport whose first block failed (anchor_error)
M.FLOOR_HIT_M = 0.8            -- m the static collision found under floorZ + 2 may differ from floorZ: the tube is there
local PRE_LIFT = 5             -- m above groundZ + 1 to hold the vehicle until it is placed
local LOADING_AFTER_TELEPORT_S = 3 -- governor loading mode (8 ms budget) this long after a teleport
local SLOW_SPEED, SLOW_S = 1, 3    -- ... and while the player is below 1 m/s for over 3 s
local DEFAULT_LAT, DEFAULT_LON = 36.596718, -118.169991 -- Whitney Portal Road under Mt Whitney (the summit, 36.5785,
                                                         -- -118.2923, was a start on a 20 % slope 3 km from any road)
-- The server cannot move the block when it is not connected, has not said hello, or does not answer
-- terrain requests: one unanswered for STUCK_S, or a terrain_error within ERROR_HOLD_S. Only then
-- does the edge guard run.
local STUCK_S = 5
local ERROR_HOLD_S = 10
local ATTRIBUTION = 'Elevation: Mapterhorn (https://mapterhorn.com/attribution), AWS Terrain Tiles / Mapzen'
-- shown once satellite-textured tiles arrive (docs/V1_3_SPEC.md C; EOX's required wording; the server's hello.attribution
-- replaces it with the sources it uses. EOX's 2023 mosaic, CC BY-NC-SA, left the chain 2026-11-23)
local FULL_ATTRIBUTION = 'Imagery: USGS The National Map; Map services and data available from U.S. Geological Survey, National Geospatial Program (public domain); '
  .. 'Contains modified Copernicus Sentinel data 2021 (ESA WorldCover Sentinel-2 composite, CC BY 4.0); '
  .. 'EOxCloudless https://cloudless.eox.at by '
  .. 'EOX IT Services GmbH (Contains modified Copernicus Sentinel data 2016 & 2017; CC BY 4.0)'
  .. '\n' .. ATTRIBUTION

local st -- all runtime state, see resetState()
local rebaseLag = 0 -- frames between a vehicle move request and its visibility (measured, see commitRebase)
local roadsSession = nil -- the server session whose road tiles are shown (roads.lua)
local gov = governor.new() -- outlives levels (keeps its target and cost estimates)
local warned = {}          -- one-time warnings
local nearVisual = 'terrain' -- from the server's hello; outlives levels like the connection
local serverAttribution = nil -- hello.attribution (protocol 4): the credits for the sources it uses
local serverCreditsByArea, serverOtherCredits = nil, nil  -- hello.imageryCredits / otherCredits (the map)
local blockSize = 1024        -- the session's terrain block size (hello.blockSize); outlives levels
local guardFailed = false     -- the edge guard threw once: off for the rest of the game (logged)
local bannerInfo = { port = net.PORT } -- banner.update's inputs, filled every frame (no allocation)
local horizonOn = false       -- hello.horizon (M1h); outlives levels like the connection
local farRadius = nil         -- status.radius: the server's far-field radius (m), horizon mode only
local cacheInfo = nil         -- the server's last 'cache' message (download cache usage); outlives levels
-- (M._memoryInfo: the server's last 'memory' message, its memory and limit for the settings page; not a local: the
-- main chunk is at its 200 locals)
local appPaths = nil          -- the server's last 'app_paths' (the cache folder, the BeamMP launcher; apppaths.py)
local appPathAnswers = 0      -- how many of them answered a choice (the settings page tells a new answer by it)
local updateInfo = nil       -- a newer version on GitHub: { current, latest, url } (server updates.py)
local updateHidden = false   -- the notice closed for this session (its releases-page button)
local cacheClears = 0         -- answers to a clear so far (the settings page waits for the next one)

local function resetState()
  loadprogress.reset()
  st = {
    inOurLevel = false,
    active = false,          -- world logic running (rebase, far field, sky, pose)
    anchor = nil,            -- geodesy anchor of the committed frame
    anchorId = nil,
    anchorKey = nil,         -- server's opaque anchor key (protocol 3), for display
    anchorSession = nil,     -- the server session (hello.sessionId) the committed anchor belongs to
    resync = false,          -- a server said hello while an anchor is committed: the block cannot
                             -- follow until the resync (same origin, that server's anchor) commits
    pending = nil,           -- anchor request { requestId, purpose = 'teleport'|'rebase'|'resync', ready, msg }
    nextRequestId = 1,
    retryAt = 0,
    block = nil,             -- { cx, cy } centre of the committed terrain block, current anchor frame
    terrainPending = nil,    -- terrain-follow request { requestId, anchorId, cx, cy, ready, msg }
    -- frames a follow request spent waiting, by cause (the harness's view of why the block lags):
    -- server = not answered yet, gate = ready but its far tiles not live, governor = no heavy slot yet
    followWait = { server = 0, gate = 0, governor = 0 },
    followHeld = false, followHolds = 0, groundAhead = nil, -- the altitude rule (follow.altitudeHold)
    -- the last 20 follow commits, each { load, coll, cover (ms in the commit), f = { the wall ms of
    -- the commit frame and the two after it } } (what a block move costs, and where: GPU uploads land in
    -- the frames after)
    commits = {}, commitFrames = nil,
    terrainRetryAt = 0,
    rebasing = nil,          -- a rebase between its two phases (see commitRebase)
    lagProbe = nil,          -- watches, at onPreRender, when the last rebase's vehicle move became visible
    paused = false,
    lastFollowMs = nil, lastRebaseMs = nil, lastRebaseWait = nil, followCount = 0, rebaseCount = 0,
    clock = 0,
    sessionId = nil,
    status = '',
    placeFrames = nil,       -- countdown to placing the player after a teleport
    placeZ = nil,
    camAt = nil,             -- no car: where a teleport put the camera, until it reads back there (heldCamera)
    placedCam = nil,         -- where a teleport's placement put the free camera (cameraStill)
    floorZ = nil,            -- a teleport into a tunnel: its floor (the car moved down once the tube collides)
    floorWait = nil,
    poseTimer = 0,
    skyTimer = SKY_INTERVAL,
    autoTeleportDone = false,
    player = nil,            -- { x, y, z, vx, vy, lat, lon, dist, speed } of this frame
    cam = nil,               -- { x, y, z, fx, fy, fz, fovDeg } of this frame (core_camera), or nil
    loadingUntil = 0,        -- governor loading mode until this clock (after a teleport)
    teleportAt = nil,        -- clock of the last teleport while its loading cover may still run on (M._loadCover)
    slowFor = 0,             -- s the player has been below SLOW_SPEED
    serverBacklog = nil,     -- status.backlog of the server's last status (v1.4 M0), nil before / from v1.3.1
    anchorLatency = nil,     -- s from prepare_anchor to anchor_ready of the last rebase request (M4 stale rule)
    terrainLatency = nil,    -- s from prepare_terrain to terrain_ready of the last one (M4 follow re-check)
    visibleDistance = nil,   -- LevelInfo.visibleDistance set for the horizon (M1h); nil = VISIBLE_DISTANCE
    flat = false,            -- the level-start flat block is loaded (centred on the origin), no anchor block yet
    serverNote = nil,        -- the network note in the server's last status ('offline' / 'degraded', banner.noteOf)
    serverNoteDetail = nil,
    terrainErrorAt = nil,    -- clock of the last terrain_error since the last terrain arrived
    serverHeardAt = nil,     -- clock of the server's last message (updateBanner: a silent server does not answer)
    guard = edgeguard.new(), -- the edge guard's state (mode 'off' while the block can follow)
    deck = require('beamngEarth/deckguard').new(),   -- the deck guard's (bridges whose road tile has not come)
    guardBox = {},           -- the collidable area it guards (reused)
  }
end
resetState()

local function warnOnce(key, text)
  if warned[key] then return end
  warned[key] = true
  log('W', 'beamngEarth', text)
end

local function setStatus(text, key, params)
  st.status = text
  st.statusMessage = key and {key = key, params = params} or nil
  log('I', 'beamngEarth', text)
end

local function hypot(x, y) return math.sqrt(x * x + y * y) end

------------------------------------------------------------------------------------------
-- anchors

local function nextId()
  local id = st.nextRequestId
  st.nextRequestId = id + 1
  return id
end

local teleportTo -- defined with M.teleport (the level start's own teleport is one too)

-- the level start's teleport: to the place picked in the level select (levelinfo.lua: a saved place, or a random
-- road from the server), else to the window's lat/lon (the default start until it is changed)
-- "Where you left off": the last place of this game run, else the newest of the saved recent places (the window's
-- lat / lon live only as long as the game: after a restart, an update's for one, every start went to Mount Whitney,
-- Discord 2026-10-25), else the default start
local function defaultStart()
  -- where the car was last (places.notePosition: while driving, at level end and game close), else the newest recent
  -- place (a teleport's target), else this run's
  local okP, pos = pcall(places.lastPosition)
  if okP and type(pos) == 'table' and tonumber(pos.lat) and tonumber(pos.lon) then
    return teleportTo(pos.lat, pos.lon, nil, 'start', pos.heading)   -- (facing the way it was left, placePlayer)
  end
  if not ui.hasLatLon() then
    local okR, recent = pcall(places.recentList)
    local r = okR and type(recent) == 'table' and recent[1] or nil
    if r and tonumber(r.lat) and tonumber(r.lon) then return teleportTo(r.lat, r.lon, r.name, 'start') end
  end
  local lat, lon = ui.getLatLon(DEFAULT_LAT, DEFAULT_LON)
  return teleportTo(lat, lon, nil, 'start')
end
-- onUpdate while a random place is asked for: none within 15 s (an older server never answers), so the default start.
-- (This and the other rare steps below are fields called only when due: onUpdate is near Lua's 60 upvalues.)
function M._randomLate()
  if st.clock - st.randomStart.t0 <= 15 then return end
  st.randomStart = nil
  if not st.anchor then defaultStart() end
end
local function startTeleport()
  local choice = levelinfo.chosen()
  local id = levelinfo.placeId(choice)
  local p = id and places.find(id)
  if p then return teleportTo(p.lat, p.lon, p.name, 'start') end
  if choice == levelinfo.RANDOM and net.isConnected() then
    st.randomStart = { id = nextId(), t0 = st.clock }
    net.send({ type = 'random_place', id = st.randomStart.id })
    setStatus('Picking a random place...', "settings.status.pickPlace")
    return true
  end
  return defaultStart()
end
-- Where startTeleport will go, without going there: lat, lon, or nil (a random start: the server picks it). The same
-- order as startTeleport and defaultStart above: change them together (test_initial_load.lua compares them). (A field:
-- the main chunk is at LuaJIT's 200 locals.)
function M._startPlace()
  local choice = levelinfo.chosen()
  local id = levelinfo.placeId(choice)
  local p = id and places.find(id)
  if not p then
    if choice == levelinfo.RANDOM then return nil end
    p = places.lastPosition() or (not ui.hasLatLon() and places.recentList()[1])
  end
  if p then return p.lat, p.lon end
  return ui.getLatLon(DEFAULT_LAT, DEFAULT_LON)
end

-- cx, cy: where the anchor's first terrain should be centred in the NEW frame
-- ((0,0) for a teleport, snap256(predicted) for a rebase; V1_1_SPEC 3).
-- place: { x, y } the player's spot in the new frame when it is not the origin (a teleport onto another BeamMP
-- player's anchor, mpsession.adoptAnchor).
local function requestAnchor(lat, lon, purpose, cx, cy, place)
  if not net.isConnected() then
    setStatus('Companion server not connected (127.0.0.1:' .. net.PORT .. ')', "settings.status.notConnected", {port = tostring(net.PORT)})
    return false
  end
  if st.releaseHold then      -- (a server of other map data than this level's world: nothing is asked of it)
    setStatus(M._releaseHoldText(), 'hud.mapDataChanged.hold')
    return false
  end
  local id = nextId()
  if purpose == 'teleport' then st.loadingFault = nil end
  st.pending = { requestId = id, purpose = purpose, lat = lat, lon = lon, sentAt = st.clock, cx = cx, cy = cy,
    place = place }
  net.send({ type = 'prepare_anchor', requestId = id, lat = lat, lon = lon, cx = cx or 0, cy = cy or 0,
    px = place and place.x or nil, py = place and place.y or nil, purpose = purpose })
  return true
end

-- Where the player will be, in the new frame, when the rebase commits: the new anchor is the
-- player's position now, and the commit comes once the distance reaches rebase.distance.
-- M4 stale-anchor rule (rebase.KEEP_EDGE > 0, the 512² block): at or past the distance (a re-request
-- after a stale anchor was discarded) the terrain goes where the player will be when the answer
-- arrives, p + v * (measured anchor latency + 1 s), so a slow server cannot make it stale forever.
-- (dx, dy): the player's spot in the new frame when its anchor is not the player's position (snapped: rebaseAnchor)
local function rebaseHint(pl, dx, dy)
  dx, dy = dx or 0, dy or 0
  local rem = math.max(0, rebase.distance - pl.dist)
  if rem <= 0 and rebase.KEEP_EDGE > 0 then
    local lead = rebase.aheadLead(st.anchorLatency)
    local lat = lead - rebase.LEAD_EXTRA_S
    return follow.centreNear(dx + pl.vx * lead, dy + pl.vy * lead, dx + pl.vx * lat, dy + pl.vy * lat,
      follow.reachFor(pl.vx, pl.vy))
  end
  local px, py = 0, 0
  if pl.speed > 1 then px, py = pl.vx / pl.speed * rem, pl.vy / pl.speed * rem end
  return follow.target(dx + px, dy + py, pl.vx, pl.vy)
end

-- The anchor of a rebase at the player's position (lat, lon): on its grid like a teleport's (geodesy.snapAnchor; the
-- server's revisit cache keys on it: a road driven again finds what was built along it), with the player's spot in
-- that frame. -> lat, lon, dx, dy
local function rebaseAnchor(lat, lon)
  if not M.SNAP_TELEPORTS then return lat, lon, 0, 0 end
  local sLat, sLon = geodesy.snapAnchor(lat, lon)
  local dx, dy = geodesy.newAnchor(sLat, sLon):geodeticToEnu(lat, lon, 0)
  return sLat, sLon, dx, dy
end

-- A rebase's request for the player now (pl: st.player): anchor lat, lon and the terrain hint cx, cy in its frame.
function M._rebaseRequest(pl)
  local aLat, aLon, dx, dy = rebaseAnchor(pl.lat, pl.lon)
  local cx, cy = rebaseHint(pl, dx, dy)
  return aLat, aLon, cx, cy
end

-- A rebase request unanswered for rebase.RESEND_S past the rebase distance (GitHub #1467: a flight went on for hours in
-- its old frame) is asked again where the player is now; the answer to either is used (rebase.answered). prevId tells
-- the server to keep the older one's anchor too. (A field: the main chunk is at LuaJIT's 200 locals.)
function M._resendLateRebase(pl)
  local p = st.pending
  if st.releaseHold or not net.isConnected() then return end
  local aLat, aLon, cx, cy = M._rebaseRequest(pl)
  local late = st.clock - p.sentAt
  rebase.resent(p, nextId(), st.clock)
  p.lat, p.lon, p.cx, p.cy = aLat, aLon, cx, cy
  net.send({ type = 'prepare_anchor', requestId = p.requestId, prevId = p.prevId, lat = aLat, lon = aLon, cx = cx or 0,
    cy = cy or 0, purpose = 'rebase' })
  log('W', 'beamngEarth', string.format('rebase request %s unanswered for %.0f s: sent again as %s at the player',
    tostring(p.prevId), late, tostring(p.requestId)))
end

-- Terrain centre for a resync (same frame): where terrain-follow would put it now.
local function resyncHint()
  local pl = st.player
  if pl then return follow.target(pl.x, pl.y, pl.vx, pl.vy) end
  if st.block then return st.block.cx, st.block.cy end
  return 0, 0
end

-- R = I and t = 0 (a resync re-registers the same origin).
local function isIdentity(xf)
  local r, t = xf.r, xf.t
  return math.abs(t[1]) + math.abs(t[2]) + math.abs(t[3]) < 1e-6
    and math.abs(r[2]) + math.abs(r[3]) + math.abs(r[4]) + math.abs(r[6]) + math.abs(r[7]) + math.abs(r[8]) < 1e-12
end

-- The terrain an anchor_ready carries (V1_1_SPEC 3), or nil + error.
local function anchorTerrain(msg)
  local tr = msg.terrain
  if type(tr) ~= 'table' then return nil, 'anchor_ready without terrain' end
  if tr.size ~= terrain.SIZE then return nil, 'unsupported terrain size ' .. tostring(tr.size) end -- the session's (M4)
  if type(tr.heightmap) ~= 'string' or not FS:fileExists(tr.heightmap) then
    return nil, 'heightmap not found: ' .. tostring(tr.heightmap)
  end
  return tr
end

-- Import a terrain message ({cx, cy, heightmap, squareSize, zBase, maxHeight, q}) as the block.
-- The caller rebuilds collision. squareSize must be the 2.0 m lattice (lattice.lua); maxHeight is
-- q * 65536 with zBase a multiple of q (design 12, P1), checked here and logged once if not.
-- The server's .ter (terrain.swap) is taken whenever the block exists: ~12 ms, no collision rebuild
-- (the third result is then true; teleports and rebases rebuild it anyway), and it carries the edge
-- holes (heightmap.write_ter). The first import of a session takes the .ter right after it too.
local function loadBlock(tr, aid)
  local x, y = follow.blockOrigin(tr.cx, tr.cy)
  local sq = tonumber(tr.squareSize) or follow.SQUARE_SIZE
  if math.abs(sq - follow.SQUARE_SIZE) > 1e-9 then
    warnOnce('square', string.format('server squareSize %.12g, mod lattice %.12g: terrain-follow geometry will be off',
      sq, follow.SQUARE_SIZE))
  end
  local maxH, warn = lattice.heightParams(tr)
  if warn then warnOnce('height', 'terrain height scale: ' .. warn) end
  local layers = (type(tr.layers) == 'table' and type(tr.materials) == 'table')
    and { masks = tr.layers, materials = tr.materials } or nil -- server --surface on (surface.py)
  -- (the bush state follows the block only once it is installed: a failed import keeps the block in use and its floor)
  local bushWas = groundcover.layerState()
  if layers then groundcover.ensure(layers.materials) end
  -- Detail mode: the block's photo (server write_base; or its stand-in, write_quick_base: the far tiles' textures of
  -- its ground), else the level's flat base (false). nil (left as it was) kept the block before's photo on the
  -- materials, drawn on this block where it had moved: the ground of 128 m or more away, its painted roads beside the
  -- real ones, since photo-less blocks are drawn again (PHOTOLESS_FAR_GROUND).
  local base = nil
  if nearVisual == 'detail' then
    base = false
    if type(tr.base) == 'string' and FS:fileExists(tr.base) then
      base = tr.base
    elseif aid == st.anchorId and st.anchorSession == st.sessionId and st.block and
        st.block.cx == tr.cx and st.block.cy == tr.cy and not st.photoMissing then
      base = terrain.base() or false  -- a same-place regrade can keep the correctly aligned photograph
      if base and not FS:fileExists(base) then base = false end
    end
  end
  local ter = M.TER_SWAP and type(tr.ter) == 'string'
  M._rimLastGen = nil
  if ter and terrain.swap(tr.ter, sq, maxH, x, y, tr.zBase, layers, base, tonumber(tr.baseSize)) then
    M._rewetDrop(tr.ter)
    if not layers then groundcover.leaveLayers() end
    st.blockLoads = (st.blockLoads or 0) + 1      -- (M.groundSerial)
    roads.terrainSwapped()      -- its collision follows by itself next frame: no other rebuild meanwhile
    groundcover.afterBlockChange()
    M._blockPhotoInstalled(base)
    st.blockMsg = tr            -- (the block in use, as it was sent: a generation swap's rollback installs it again)
    M._groundInstalled(tr, aid, true, x, y, sq, maxH)
    return true, nil, true
  end
  local ok, err = terrain.load(tr.heightmap, sq, maxH, x, y, tr.zBase, layers, base, tonumber(tr.baseSize))
  local holed = false
  if ok and ter and terrain.swap(tr.ter, sq, maxH, x, y, tr.zBase, layers, base, tonumber(tr.baseSize)) then
    roads.terrainSwapped()
    holed = true
  end
  -- every block import / move drops all the grass on it; rebuild it before this frame is drawn
  groundcover.afterBlockChange()
  if ok then
    if not layers then groundcover.leaveLayers() end
    st.blockLoads = (st.blockLoads or 0) + 1
    M._blockPhotoInstalled(base)
    st.blockMsg = tr
    M._groundInstalled(tr, aid, holed, x, y, sq, maxH)
  else
    groundcover.restoreLayers(bushWas)
    M._groundFailed()
  end
  return ok, err
end

-- Terrain rim skirt (tq566, rimskirt.lua; the rimSkirt setting, default off): the block's edge ring of holes (the .ter
-- writer's material 255 on rows / columns 0 and N-1) filled by four draw-only TSStatics. Off: the module is never
-- required and nothing here does more than test M._rim. The block's holed state is kept either way (tri-state):
-- st.groundHoled true = its .ter installed (the ring is holes), false = PNG-only and known current, nil = unknown /
-- failed; with the install's own records (the blockMsg table, blockLoads, aid, session) for a later rewet's promotion.
M._rim = nil            -- the module while the setting is on
M._rimPending = false   -- its cached demand (rimskirt.lua M._rimPending, mirrored by ctx.onPending): beginFrame
M._rimLastGen = nil     -- the rim generation the last loadBlock installed (nil: none), for the anchor switch after it
function M._rimCall(fn, ...)    -- (never raises into the caller)
  local r = M._rim
  if not r then return nil end
  local ok, res = pcall(r[fn], ...)
  if not ok then
    log('W', 'beamngEarth', 'rimskirt ' .. fn .. ': ' .. tostring(res))
    return nil
  end
  return res
end
function M._groundInstalled(tr, aid, holed, x, y, sq, maxH)
  st.groundHoled = holed and true or false
  st.groundMsg, st.groundLoads = tr, st.blockLoads
  st.groundAid, st.groundSession = aid or st.anchorId, st.sessionId     -- (the originating session: never retagged)
  st.groundX, st.groundY, st.groundSq, st.groundMaxH = x, y, sq, maxH  -- (scalars: no table while the setting is off)
  if not M._rim then return end
  M._rimLastGen = nil
  if holed then M._rimLastGen = M._rimCall('onInstall', M._rimInfo())
  else M._rimCall('onLoadFail') end        -- (no holes to fill: the old block's rim goes)
end
function M._groundFailed()
  st.groundHoled = nil
  if M._rim then M._rimCall('onLoadFail') end
end
-- rimskirt.onInstall's info for the recorded block (nil: it has no .ter)
function M._rimInfo()
  local tr = st.groundMsg
  if type(tr) ~= 'table' or type(tr.ter) ~= 'string' then return nil end
  return { terPath = tr.ter, banks = M._rockReady and nearVisual == 'detail' and tr.cutBanks or nil,
    base = nearVisual == 'detail' and terrain.base() or nil,
    N = terrain.SIZE, sq = st.groundSq, x0 = st.groundX, y0 = st.groundY,
    zBase = tonumber(tr.zBase), maxH = st.groundMaxH, session = st.groundSession, aid = st.groundAid }
end
-- The anchor switch (teleport, rebase): gen = the generation this switch's own load installed, nil clears the rim.
function M._rimAnchor(gen, aid)
  if M._rim then M._rimCall('onAnchor', gen, aid) end
end
-- The block in use is still the one whose holed state was recorded (a rewet's promotion, the setting turned on).
function M._groundCurrent()
  local tr = st.blockMsg
  return type(tr) == 'table' and st.groundMsg == tr and st.groundLoads == st.blockLoads and type(tr.ter) == 'string'
    and st.groundAid == st.anchorId and st.groundSession == st.anchorSession
    and st.block ~= nil and st.block.cx == tr.cx and st.block.cy == tr.cy
end
-- The recorded block named again with its short banks' rock (the setting turned on after it came: server
-- set_rim_skirt): only the rim takes it, the ground stays as it is.
function M._banksLate(msg)
  local tr = st.groundMsg
  if type(msg.cutBanks) ~= 'string' or type(tr) ~= 'table' or tr.ter ~= msg.ter or tr.cutBanks then return end
  tr.cutBanks = msg.cutBanks
  if M._rim and st.inOurLevel and st.groundHoled == true and M._groundCurrent() then
    M._rimLastGen = M._rimCall('onInstall', M._rimInfo())
  end
end
-- The rimSkirt setting (settings.lua APPLY): on requires the module (here, never per frame) and gives the block in use
-- its rim if it is holed; off clears every object, the material and the pool files, and drops the module.
function M.setRimSkirt(on)
  if on == true then
    if M._rim then return true end
    local ok, r = pcall(require, 'beamngEarth/rimskirt')
    if not ok or type(r) ~= 'table' then
      log('W', 'beamngEarth', 'rimskirt: ' .. tostring(r))
      return false
    end
    r.init({ isRenderEnabled = terrain.isRenderEnabled, inViewFrame = M.inViewFrame,
      onPending = function(v) M._rimPending = v and true or false end })
    M._rim, M._rimPending = r, r._rimPending and true or false
    r.active = true         -- (terrain.setRenderEnabled forwards to it only while set)
    if r.sweepPool then M._rimCall('sweepPool') end     -- (an earlier run's leftover pool files; once per turn-on)
    if st.inOurLevel and st.groundHoled == true and M._groundCurrent() then
      M._rimLastGen = M._rimCall('onInstall', M._rimInfo())
    end
    return true
  end
  if M._rim then M._rimCall('clear', true); M._rim.active = false end
  M._rim, M._rimPending, M._rimLastGen = nil, false, nil
  gov:forget('rim')         -- (its learned cost no longer weighs on maxUnit)
  return true
end
-- The rimSkirt setting as settings.lua holds it, applied (core's load / reload while settings stays loaded: its APPLY
-- does not run again).
function M._rimFromSettings()
  local stg = rawget(_G, 'beamngEarth_settings')
  if stg and stg.get then
    local ok, v = pcall(stg.get, 'rimSkirt')
    if ok and v == true then M.setRimSkirt(true) end
  end
end

-- Wet city streets at once (the 2026-11-26 playtest: "ground dosnt look super wet"): wetlook.lua's step reaches the
-- terrain's paved layers at a block swap (terrain.applyWet: their wet maps ride on the swap's own rebind; a terrain
-- material change of its own, updateMaterial, costs ~1 s), and a car standing in the rain saw no swap. So the block in
-- use is swapped in again from a second name of its .ter (a copy beside it: the engine skips a terrainFile it already
-- has; the next re-wet goes back to the first name): one swap's cost per wet step, a few per rain. Only while the car
-- stands still (REWET_STILL_MS): a moving car's next block swap brings the step anyway within a few hundred metres, and
-- a swap's next frame can be slow (RenderShadows). The copy goes when the next block comes (_rewetDrop).
M.REWET_STILL_MS = 2
M._rewetAlt = nil       -- the copy made (its path), until the next block
function M._rewetDrop(ter)
  local alt = M._rewetAlt
  if alt and alt ~= ter then
    M._rewetAlt = nil
    pcall(function() if FS:fileExists(alt) then FS:removeFile(alt) end end)
  end
end
-- Called every frame (a flag test while nothing waits); force: also while moving (probes). -> what it did.
function M._rewetBlock(force)
  if not terrain.wetDirty then return 'clean' end
  local tr = st.blockMsg
  if not (st.inOurLevel and M.TER_SWAP and type(tr) == 'table' and type(tr.ter) == 'string' and st.block
      and tr.cx == st.block.cx and tr.cy == st.block.cy) then return 'no block' end
  if st.swap or M._loadCover() then return 'busy' end
  if not terrain.wetPending() then terrain.wetDirty = false; return 'on step' end
  local p = st.player
  if not force and p and math.sqrt((p.vx or 0) ^ 2 + (p.vy or 0) ^ 2) > M.REWET_STILL_MS then return 'moving' end
  local orig = tr.ter         -- (the block as sent; the copy is ours, never in blockMsg)
  local alt = orig:gsub('%.ter$', '') .. '_wet.ter'
  local tb = terrain.get()
  local want = (tb and tb:getField('terrainFile', 0) == alt) and orig or alt
  if want == alt and not FS:fileExists(alt) then
    local okc, res = pcall(function() return FS:copyFile(orig, alt) end)
    if not (okc and (res == true or res == 0) and FS:fileExists(alt)) then
      terrain.wetDirty = false          -- (no copy possible: the next block swap brings the step)
      return 'no copy'
    end
  end
  if not terrain.reswap(want) then terrain.wetDirty = false; return 'failed' end
  if want == alt then M._rewetAlt = alt end
  roads.terrainSwapped()      -- (its collision follows by itself next frame, the same heights)
  groundcover.afterBlockChange()
  terrain.wetDirty = false
  -- a PNG-only block (its .ter swap failed at install) now has its .ter, ring holes and all: promoted, a new rim
  -- generation (only from a known false and the same install; never from nil: unknown / failed)
  if st.groundHoled == false and M._groundCurrent() then
    st.groundHoled = true
    if M._rim then M._rimLastGen = M._rimCall('onInstall', M._rimInfo()) end
  end
  return 'rewet'
end

-- M1h: in horizon mode LevelInfo.visibleDistance follows the server's radius (+10 %, with
-- hysteresis, never below VISIBLE_DISTANCE, each change with postApply) and the sky uses the tiles'
-- planet radius; otherwise both go back to what they were (only if horizon mode changed them).
local function applyHorizon()
  if not st.active then return end
  if horizonOn then
    horizon.applySky()
    -- (a fixed view distance in the settings: theirs stays; the horizon's radius moving set it back before)
    local stg = rawget(_G, 'beamngEarth_settings')
    local fixed = stg and stg.fixedViewM and stg.fixedViewM() ~= nil      -- (none with the 3D map open)
    -- (horizon.extraVisible: the 3D map's globe, the far side of the earth in view)
    local v = not fixed and horizon.visibleTarget(farRadius, st.visibleDistance or VISIBLE_DISTANCE,
                                                  math.max(VISIBLE_DISTANCE, horizon.extraVisible or 0))
    if v and horizon.setVisibleDistance(v) then st.visibleDistance = v end
  else
    horizon.restoreSky()
    if st.visibleDistance and horizon.setVisibleDistance(VISIBLE_DISTANCE) then st.visibleDistance = nil end
  end
end

local function activateWorld()
  if st.active then return end
  st.active = true
  -- bigMapMode.lua:866-867 sets the same LevelInfo field at runtime (not over the settings' fixed view distance)
  local stg = rawget(_G, 'beamngEarth_settings')
  local fixed = stg and stg.get and stg.get('viewDistanceMode') == 'fixed'
  if scenetree.theLevelInfo and not fixed then scenetree.theLevelInfo.visibleDistance = VISIBLE_DISTANCE end
  terrain.hideGroundPlanes()
  applyHorizon()
end

local function sendCommits(anchorId, cx, cy)
  net.send({ type = 'commit_anchor', anchorId = anchorId })
  net.send({ type = 'commit_terrain', anchorId = anchorId, cx = cx, cy = cy })
end

-- Teleport: switch to a ready anchor and place the player at its origin.
-- Motion blur across a frame change. The blur's velocity pass derives every pixel's motion from
-- the camera's world-space move since the last frame, with no teleport check
-- (shaders/common/postFx/motionBlur/clear.cs.hlsl:25-37): a rebase or teleport moves the camera
-- by kilometres and the frame smears at full strength (the "flash" seen in-game at rebases).
-- Its strength goes to 0 for a few frames and back (strength, not isEnabled: as the graphics
-- settings do it, core/settings/graphic.lua:1392). docs/research/2026-10-10-origin-distance.md.
local blurHold = { frames = 0, saved = nil, HOLD = 4 }     -- (HOLD: frames held)

local function holdMotionBlur()
  local fx = scenetree.PostFxMotionBlur
  if not fx then return end
  if blurHold.frames <= 0 then
    blurHold.saved = tonumber(fx.strength)
    if not blurHold.saved or blurHold.saved <= 0 then blurHold.saved = nil; return end
    fx.strength = 0
  end
  blurHold.frames = blurHold.HOLD
end

local function tickMotionBlur()
  if blurHold.frames <= 0 then return end
  blurHold.frames = blurHold.frames - 1
  if blurHold.frames > 0 then return end
  local fx = scenetree.PostFxMotionBlur
  -- the player may have changed the setting meanwhile (then it is no longer 0): leave theirs
  if fx and blurHold.saved and (tonumber(fx.strength) or 0) == 0 then fx.strength = blurHold.saved end
  blurHold.saved = nil
end

-- A teleport with no car (a BeamMP join without one, the free camera after the car was removed; the user, 2026-10-28:
-- "teleport to locations without being in a vehicle"): the world follows the free camera then (updatePlayer), and the
-- teleport leaves the camera at its old coordinates, anywhere in the new frame (underground: a black screen), so it is
-- moved to the target as a car is: over it in the commit frame, then over the ground there (placePlayer). Until the
-- camera reads back there (the game may say where it is a frame late) the target is the player (heldCamera). With a
-- car and the free camera on, the camera goes along behind the car.
M.CAM_ABOVE_M = 2                -- over where a car is set down (the ground + 1): 3 m over the ground, as mpsession's
M.CAM_BEHIND_M, M.CAM_OVER_M = 6, 3     -- the free camera with a car: behind it, over it
M.CAM_TUBE_BEHIND_M, M.CAM_TUBE_OVER_M = 2, 1.5   -- the same in a tunnel's tube (floorCheck): floor + 2.5
M.CAM_HOLD_FRAMES = 30
-- Whether the view is the free camera (as tools/benchmark.lua isFree)
function M.freeCamera()
  local c = rawget(_G, 'commands')
  if c and c.isFreeCamera then
    local ok, v = pcall(c.isFreeCamera)
    if ok then return v and true or false end
  end
  local cam = rawget(_G, 'core_camera')
  if cam and cam.getActiveCamName then
    local ok, n = pcall(cam.getActiveCamName)
    if ok then return n == 'free' end
  end
  return false
end
-- The camera at (x, y, z) facing (fx, fy) (default: its own heading), looking a little down (as mpsession.placeCamera)
function M.moveCamera(x, y, z, fx, fy)
  local cam = rawget(_G, 'core_camera')
  if not cam or not cam.setPosRot then return end
  if not fx then fx, fy = st.cam and st.cam.fx or 0, st.cam and st.cam.fy or 1 end
  local l = math.sqrt(fx * fx + fy * fy)
  if l < 1e-3 then fx, fy, l = 0, 1, 1 end
  local q = quatFromDir(vec3(fx / l, fy / l, -0.15), vec3(0, 0, 1))
  if not pcall(cam.setPosRot, 0, x, y, z, q.x, q.y, q.z, q.w) then return end
  if not getPlayerVehicle(0) then st.camAt = { x = x, y = y, z = z, frames = M.CAM_HOLD_FRAMES } end
end
-- Whether the camera is still where a teleport's placement put it (st.placedCam, within 5 m): a later move of the
-- player (floorCheck: down onto a tunnel's floor once its tube collides) leaves a free camera flown away alone
function M.cameraStill()
  local pc, c = st.placedCam, st.cam
  return pc ~= nil and c ~= nil and (c.x - pc.x) ^ 2 + (c.y - pc.y) ^ 2 + (c.z - pc.z) ^ 2 < 25
end
-- The camera's position as the player's (no car): the teleport's target while the camera has not read back there
-- (within 2 m) for CAM_HOLD_FRAMES frames
function M.heldCamera(c)
  local h = st.camAt
  if not h then return c end
  h.frames = h.frames - 1
  local there = c and (c.x - h.x) ^ 2 + (c.y - h.y) ^ 2 + (c.z - h.z) ^ 2 < 4
  if h.frames <= 0 or there then
    -- (said once: the game did not move the free camera, core_camera.setPosRot; the player is its own spot again)
    if not there then log('W', 'beamngEarth', string.format('teleport: the camera never read back at (%.0f, %.0f, %.0f)', h.x, h.y, h.z)) end
    st.camAt = nil
    return c
  end
  return h
end

-- The modding API's rebased event (api.lua, 1.7): the world's origin moved from the anchor `old` (nil: the first one)
-- to st.anchor, so an add-on's own game coordinates are stale and it converts them again (api.toGame). Said right
-- after st.anchor changed, in the frame that moved the world.
-- (1.13: the two frames kept for api.fromOldFrame, and the distance between the origins: the ECEF chord, m)
function M._apiRebased(old, purpose)
  local api = rawget(_G, 'beamngEarth_api')
  if not (api and api._event and st.anchor) then return end
  if api._setFrames then pcall(api._setFrames, old, st.anchor) end
  local a, dist = st.anchor, nil
  if old and old.ox and a.ox then dist = math.sqrt((old.ox - a.ox) ^ 2 + (old.oy - a.oy) ^ 2 + (old.oz - a.oz) ^ 2) end
  pcall(api._event, 'rebased', { lat = st.anchor.lat, lon = st.anchor.lon, oldLat = old and old.lat or nil,
    oldLon = old and old.lon or nil, anchorId = st.anchorId, purpose = purpose, distance = dist })
end

local function commitTeleport(msg)
  local tr, err = anchorTerrain(msg)
  gov:heavyNow() -- the user asked for a jump: no waiting for a calm frame
  if st.viewFrame then M._leaveViewFrame() end   -- (the 3D map's Drive here: the car is placed in the new frame)
  local sw = stopwatch.new()
  local ok
  if tr then ok, err = loadBlock(tr, msg.anchorId) end
  -- a new place: grass made fresh (with tools/gcpatch the engine keeps it across block moves)
  if ok then groundcover.rebuild() end
  if not ok then
    setStatus('Terrain import failed: ' .. tostring(err))
    st.retryAt = st.clock + rebase.RETRY_S -- don't re-request every frame
    return false, err
  end
  -- (the global far tiles stay, placed into the new anchor's world: farfield.lua)
  -- the 3D map's Drive here, watched from above: every shown tile moved into the new frame and kept until the new
  -- anchor's cover it, as a rebase (the user, 2026-11-07: "make it look seamless"; dropped, the land round the view
  -- vanished at the teleport's commit)
  local keepOld, newA = false, geodesy.newAnchor(msg.lat, msg.lon)
  local m3 = rawget(_G, 'beamngEarth_map3d')
  if st.anchor and m3 and m3.isActive and m3.isActive() then
    local xf = st.anchor:transformTo(newA)
    farfield.transform(xf, newA)
    pcall(require('beamngEarth/globe').transform, xf, msg.anchorId)
    keepOld = true
  end
  farfield.switchAnchor(msg.anchorId, keepOld, { cx = tr.cx, cy = tr.cy, zBase = tr.zBase, cover = tr.cover }, st.sessionId,
    newA)
  if M._rim then M._rimAnchor(M._rimLastGen, msg.anchorId) end      -- (this load's rim, or none)
  st.loadingUntil = st.clock + LOADING_AFTER_TELEPORT_S
  st.teleportAt = st.clock         -- (the loading cover past loadingUntil: M._loadCover)
  st.placeFrames = PLACE_DELAY_FRAMES
  -- "Where you left off": the heading asked with this very request, for placePlayer (once)
  local hf = st.headingFor
  st.startHeading = hf and msg.requestId ~= nil and hf.requestId == msg.requestId and hf.heading or nil
  st.headingFor = nil
  st.placeZ = (msg.groundZ or 0) + 1.0
  st.placeX, st.placeY = tonumber(msg.px) or 0, tonumber(msg.py) or 0
  -- in a tunnel: set down on the ground over it first (placed in the tube before its road tile came, the car fell
  -- through the world under the one-sided terrain), moved down onto the floor once that collides (2026-10-17)
  st.floorZ = msg.floorZ
  st.floorWait = msg.floorZ and M.waitStart() or nil
  -- on a bridge over water: up onto its deck once that collides (deckCheck)
  st.deckWait = st.deckWanted and not st.floorZ and M.waitStart() or nil
  st.deckWanted, st.deckLifted = nil, nil
  st.placedCam = nil          -- (an earlier teleport's camera spot: not this one's, cameraStill)
  -- The player's old coordinates may now lie anywhere on the new terrain.
  -- Lift it above the new origin in this same frame (velocity zeroed as in spawn.lua:532-534)
  -- so physics never sees that; placePlayer() then sets it down properly.
  local veh = getPlayerVehicle(0)
  holdMotionBlur()
  if veh then
    veh:setClusterPosRelRot(-1, st.placeX, st.placeY, st.placeZ + PRE_LIFT, 0, 0, 0, 1)
    veh:applyClusterVelocityScaleAdd(-1, 0, 0, 0, 0)
  end
  -- (no car, or the free camera: the camera over the target too, as the car)
  if not veh or M.freeCamera() then M.moveCamera(st.placeX, st.placeY, st.placeZ + PRE_LIFT) end
  be:reloadCollision()
  M._psum.mod.note('collision')

  local oldAnchor = st.anchor
  st.anchor, st.anchorId, st.anchorKey = geodesy.newAnchor(msg.lat, msg.lon), msg.anchorId, msg.anchorKey
  st.koppen = tonumber(msg.koppen)  -- (anchor_ready.koppen: the place's Koppen-Geiger class, server climate.py; nil when not
                                    -- sent: the full leaf cycle; seasonlook.climateFactor, baretrees.lua)
  st.leaf = type(msg.leaf) == 'table' and msg.leaf or nil  -- (anchor_ready.leaf: the place's leaf calendar, server
                                    -- leafcycle.py, only with BNE_LEAF_CYCLE; baretrees.lua's trees by their own dates)
  trees.reanchor(st.anchor)       -- (the geotiles it has: placed into the new world; the server drops the far ones)
  require('beamngEarth/turbinestream').reanchor(st.anchor)
  M._plantstream().reanchor(st.anchor)
  roads.replace(st.anchor, msg.anchorId)     -- (road geotiles too: roads.lua)
  st.anchorSession, st.resync = st.sessionId, false
  mpanchor.announceOwn(msg.lat, msg.lon)
  M._apiRebased(oldAnchor, 'teleport')
  pcall(function() require('beamngEarth/roads_driven').onTeleport() end)
  st.block, st.terrainPending, st.terrainErrorAt = { cx = tr.cx, cy = tr.cy }, nil, nil
  edgeguard.newFrame(st.guard)
  M._deckguard.newFrame(st.deck)
  sendCommits(msg.anchorId, tr.cx, tr.cy)
  activateWorld()
  st.skyTimer, st.poseTimer = SKY_INTERVAL, POSE_INTERVAL -- refresh both right away
  setStatus(string.format('Anchor #%s at %.5f, %.5f (teleport, %.0f ms)', tostring(msg.anchorId),
    msg.lat, msg.lon, sw()))
  return true
end

-- Second phase of a rebase: everything except the vehicles, in one frame, from onUpdate.
local function finishRebase()
  local rb = st.rebasing
  st.rebasing = nil
  gov:heavyNow() -- phase 2 must follow phase 1's vehicle move; its frame is a heavy slot anyway
  local sw = stopwatch.new()
  local msg, tr, xf = rb.msg, rb.terrain, rb.xf
  local viewMove = rb.purpose == 'view' or rb.purpose == 'carback'
  st.recouple = rebase.recoupleStart(rb.couplings, st.clock)   -- (trailers hitched again: rebase.lua)
  local ok, err = true, nil
  if tr then
    ok, err = loadBlock(tr, msg.anchorId)
    -- the world shifts under the grass: made fresh (with tools/gcpatch the engine would keep it)
    groundcover.rebuild()
  end
  if not ok then log('E', 'beamngEarth', 'rebase terrain import failed: ' .. tostring(err)) end
  farfield.transform(xf, rb.newAnchor)   -- (the global far tiles placed exactly into the new anchor: farfield.lua)
  pcall(require('beamngEarth/globe').transform, xf, msg.anchorId)
  -- roads, buildings, street furniture and trees move with it and stay until the new anchor's tiles cover them
  roads.transform(xf, geodesy)
  trees.transform(xf, geodesy, rb.newAnchor)    -- (geotiles: placed into the new anchor, nothing sent again)
  ambience.transform(xf)
  pumpjacks.transform(xf)
  require('beamngEarth/windturbines').transform(xf)
  require('beamngEarth/turbinestream').reanchor(rb.newAnchor)
  -- (the plumes moved with the world first, billows and all; then the plants and their sources placed again from
  -- their geotiles' frames: the same places, so the plumes keep their state)
  do local pl = package.loaded['beamngEarth/plumes']; if pl then pl.transform(xf) end end
  M._plantstream().reanchor(rb.newAnchor)
  nightlights.transform(xf)
  gasstations.transform(xf)
  -- road geotiles: their content placed exactly into the new anchor (its rows' modules after their transforms above),
  -- the skins moved and lifted until the new anchor's come (roads.lua M.replace)
  roads.replace(rb.newAnchor, msg.anchorId)
  sea.transform(xf, msg.anchorId, rb.newAnchor)
  navgraph.transform(xf, msg.anchorId, viewMove)  -- (the AI's road graph too: applied again at once, the AI planning afresh)
  -- a resync with a restarted server keeps the previous session's tiles the same way (st.sessionId
  -- is the new session's): they go once the new session's tiles cover them
  farfield.switchAnchor(msg.anchorId, true, tr and { cx = tr.cx, cy = tr.cy, zBase = tr.zBase, cover = tr.cover } or false,
    st.sessionId, rb.newAnchor)
  -- (the rim: this rebase's own load's, else none: a view rebase's tr = false, a failed import)
  if M._rim then M._rimAnchor(tr and ok and M._rimLastGen or nil, msg.anchorId) end
  -- (the 3D map's own camera is placed by latitude / longitude: nothing of it to shift)
  local cs = viewMove and { points = 0, triples = 0, viaDebug = true }
    or camshift.shift(xf, rb.playerOld[1], rb.playerOld[2], rb.playerOld[3])
  be:reloadCollision()
  roads.collisionRebuilt()      -- (the moved colliders are solid: no second rebuild up to RELOAD_EVERY_S later)
  if rb.purpose == 'view' then M._enterViewFrame(xf)
  elseif rb.purpose == 'carback' then M._leaveViewFrame() end

  local oldAnchor = st.anchor
  st.anchor, st.anchorId, st.anchorKey = rb.newAnchor, msg.anchorId, msg.anchorKey
  st.koppen = tonumber(msg.koppen) or st.koppen    -- (a rebase nearby: the same climate when not sent)
  -- the leaf calendar: every anchor_ready carries it while the server's BNE_LEAF_CYCLE is on; a rebase that lacks it (its
  -- lookup failed) keeps the one taken, a resync (a new server session, perhaps restarted with Leaf cycle off) does not
  if type(msg.leaf) == 'table' then st.leaf = msg.leaf elseif rb.purpose == 'resync' then st.leaf = nil end
  st.anchorSession, st.resync = st.sessionId, false
  mpanchor.announceOwn(st.anchor.lat, st.anchor.lon)
  M._apiRebased(oldAnchor, rb.purpose)
  st.block, st.terrainPending, st.terrainErrorAt = tr and { cx = tr.cx, cy = tr.cy } or nil, nil, nil
  edgeguard.newFrame(st.guard)
  M._deckguard.newFrame(st.deck)
  if tr then sendCommits(msg.anchorId, tr.cx, tr.cy)
  else net.send({ type = 'commit_anchor', anchorId = msg.anchorId }) end
  activateWorld()
  st.skyTimer, st.poseTimer = SKY_INTERVAL, POSE_INTERVAL
  st.lastRebaseMs, st.lastRebaseWait = rb.phase1Ms + sw(), rb.waited
  st.rebaseCount = st.rebaseCount + 1
  setStatus(string.format('Anchor #%s at %.5f, %.5f (%s, %.0f ms, %.3f deg, phase 2 after %d frame(s), camera: %d points%s)%s',
    tostring(msg.anchorId), msg.lat, msg.lon, rb.purpose, st.lastRebaseMs, math.deg(xf:angle()), rb.waited,
    cs.points + cs.triples, cs.viaDebug and '' or ', no camData', ok and '' or ' TERRAIN FAILED'))
end

-- The 3D map's view frame (map3d.lua; the user, 2026-11-07: zooming into a spot far from the car "the screen stays
-- black"): the world's origin moves to the view with no block there ('view'); the car, the other vehicles and the
-- car's block keep their coordinates in the car's own frame (st.viewFrame.carLat / carLon) and are hidden meanwhile
-- (they would stand near the view's origin); 'carback' goes back to that frame before the map closes.
function M._setViewHidden(vf, hide)     -- (a field: core.lua is at Lua's 200 locals)
  local t = scenetree.findObject('bngEarthTerrain')
  if t and t.setHidden then pcall(function() t:setHidden(hide) end) end
  if hide then
    vf.vehicles = {}
    for i = 0, be:getObjectCount() - 1 do
      local o = be:getObject(i)
      if o and o.setHidden and not o:isHidden() then
        pcall(function() o:setHidden(true) end)
        table.insert(vf.vehicles, o:getID())
      end
    end
  else
    for _, id in ipairs(vf.vehicles or {}) do
      local o = scenetree.findObjectById(id)
      if o and o.setHidden then pcall(function() o:setHidden(false) end) end
    end
    vf.vehicles = {}
  end
end

function M._enterViewFrame(xf)
  local vf = st.viewFrame
  if not vf then
    local veh = getPlayerVehicle(0)
    local p = veh and veh:getPosition() or vec3(0, 0, 0)
    vf = { carLat = st.anchor.lat, carLon = st.anchor.lon, block = st.block, carAt = { p.x, p.y, p.z } }
    local lat, lon = st.anchor:worldToGeodetic(p.x, p.y, p.z)      -- (st.anchor is still the car's)
    vf.anchor = st.anchor
    vf.car = { lat = lat, lon = lon, speed = 0, x = p.x, y = p.y, z = p.z, vx = 0, vy = 0, vz = 0 }
    st.viewFrame = vf
    M._setViewHidden(vf, true)
    if M._rim then M._rimCall('setShown', false) end
    log('I', 'beamngEarth', string.format('view frame: the car kept in %.5f, %.5f (hidden)', vf.carLat, vf.carLon))
  end
  vf.carAt = { xf:apply(vf.carAt[1], vf.carAt[2], vf.carAt[3]) }
end

function M._leaveViewFrame()
  local vf = st.viewFrame
  if not vf then return end
  st.viewFrame = nil
  M._setViewHidden(vf, false)
  -- (a rim installed in the view frame waits hidden: the terrain's render flag may not change, so no setShown came)
  if M._rim then M._rimCall('setShown', terrain.isRenderEnabled()) end
  log('I', 'beamngEarth', 'view frame left: back in the car\'s frame')
end

-- (map3d.lua) is the world in a view frame; ask to go back to the car's frame (true when asked or nothing to do)
function M.inViewFrame() return st.viewFrame ~= nil end
-- Where the car is while the world is in a view frame (st.player is the 3D map's target then), nil otherwise.
function M.carPlace() return st.viewFrame and st.viewFrame.car or nil end
function M.returnToCar()
  local vf = st.viewFrame
  if not vf then return true end
  if st.pending and st.pending.purpose == 'carback' then return true end
  if st.pending or st.rebasing or not net.isConnected() then return false end
  local b = vf.block or { cx = 0, cy = 0 }
  return requestAnchor(vf.carLat, vf.carLon, 'carback', b.cx, b.cy)
end

-- Is the player's move visible to GE yet (veh:getPosition, the value the camera reads at
-- cameraUpdate.lua:145)? Nearer the new position than the old one = moved.
local function moveVisible(probe)
  local veh = getPlayerVehicle(0)
  local m = probe.playerId and probe.moved[probe.playerId]
  if not veh or not m or veh:getID() ~= probe.playerId then return true end
  local p = veh:getPosition()
  local function d2(q) return (p.x - q[1]) ^ 2 + (p.y - q[2]) ^ 2 + (p.z - q[3]) ^ 2 end
  return d2(m.new) < d2(m.old)
end

-- Origin rebase (V1_1_SPEC 1b), purpose 'rebase' or 'resync'.
--
-- Timing. GE calls update() -> onUpdate "after input and before physics" and luaPreRender() ->
-- onPreRender "right before the rendering, and after running the physics" (main.lua:819-824, 920),
-- and the camera is computed in core_camera's onPreRender (camera.lua: M.onPreRender =
-- cameraUpdate.onPreRender). setClusterPosRelRot is a request to the physics side, so the vehicle
-- is expected to show up at its new position in the onPreRender of the SAME frame. Everything else
-- (terrain + collision, far tiles, the camera's state) is changed directly by Lua and must change
-- in the onUpdate of the frame whose physics step applies the move: then physics never sees the
-- car and the ground in different frames, and the camera never renders the car in one frame with
-- its own history (or the world) in the other.
-- Phase 1 (vehicles) runs now; phase 2 (finishRebase) runs `st.rebaseLag` simulated frames later,
-- in onUpdate. rebaseLag starts at 0 (same frame) and is measured on every rebase: onPreRender
-- records after how many frames the move became visible, and the next rebase uses that.
local function commitRebase(msg, purpose)
  -- the 3D map's origin moves (map3d.lua): 'view' (the frame only, no block: the car and its block stay in their own
  -- frame, hidden) and 'carback' (back to the car's own frame, its block with it); vehicles never move in either
  local viewMove = purpose == 'view' or purpose == 'carback'
  local tr, err = anchorTerrain(msg)
  if purpose == 'view' then tr, err = false, nil end
  if tr == nil then
    setStatus('Rebase failed: ' .. tostring(err))
    st.retryAt = st.clock + rebase.RETRY_S
    return false
  end
  local sw = stopwatch.new()
  st.camAt = nil              -- (a held camera's target is in the old frame: the camera's own spot, shifted, from now)
  local newAnchor = geodesy.newAnchor(msg.lat, msg.lon)
  -- (corrected at the player: the new world's place of the spot the car is on; geodesy worldTransformTo)
  local pp = st.player
  if purpose == 'carback' and st.viewFrame then
    local c = st.viewFrame.carAt         -- (exact at the car, where the world is going back to)
    pp = { x = c[1], y = c[2], z = c[3] }
  end
  local xf = pp and st.anchor:worldTransformTo(newAnchor, pp.x, pp.y, pp.z) or st.anchor:transformTo(newAnchor)
  -- nothing to move for an identity transform (resync); setClusterPosRelRot from the GE-side
  -- position would only pull the car back to where GE last saw it
  local moved, playerId = {}, nil
  local couplings = {}
  if not viewMove and not isIdentity(xf) then
    holdMotionBlur()
    couplings = rebase.couplings()      -- (re-hitched after phase 2: rebase.recoupleStart)
    moved, playerId = rebase.moveVehicles(xf, geodesy)
  end
  local m = playerId and moved[playerId]
  st.rebasing = { msg = msg, terrain = tr, purpose = purpose, newAnchor = newAnchor, xf = xf,
    wait = rebaseLag, waited = 0,
    playerOld = m and m.old or { st.player and st.player.x or 0, st.player and st.player.y or 0, st.player and st.player.z or 0 },
    couplings = couplings }
  st.lagProbe = { moved = moved, playerId = playerId, frames = 0 }
  st.rebasing.phase1Ms = sw()
  if moveVisible(st.lagProbe) then
    st.lagProbe = nil -- applied synchronously: no lag at all
    st.rebasing.wait = 0
  end
  if st.rebasing.wait <= 0 then finishRebase() end
  return true
end

local function commitAnchor(msg, purpose)
  if st.rebasing then finishRebase() end -- never mix two frame changes
  -- the anchor's region's gas station shapes loaded now (in this heavy slot), not at its first station
  if msg.fuelShapes then
    local gt = stopwatch.new()
    local ok, err = pcall(gasstations.prewarm, msg.fuelShapes)
    if ok then log('D', 'beamngEarth', string.format('gas stations: shapes prewarmed in %.0f ms', gt()))
    else log('W', 'beamngEarth', 'gas stations prewarm: ' .. tostring(err)) end
  end
  if purpose == 'teleport' or not st.anchor then return commitTeleport(msg) end
  return commitRebase(msg, purpose)
end

function M.failAnchorLoad(kind, detail)
  st.pending, st.teleportRetry = nil, nil
  st.loadingFault = kind
  loadprogress.start(st.clock)
  setStatus('Ground load failed: ' .. tostring(detail), "settings.status.groundLoadFailed", {detail = tostring(detail)})
  if guihooks and guihooks.trigger then
    pcall(guihooks.trigger, 'Message', { ttl = 20, category = 'bngEarthGround', icon = 'warning',
      msg = M._anchorload.failure(kind) })
  end
end

-- Keep the prepared files until a successful import. A failed import used to discard the only request and
-- autoTeleportDone prevented another: an empty first map stayed at "Loading the ground" forever.
function M.tryPreparedAnchor(p)
  if M._anchorload.expired(p, nil, st.clock) then M.failAnchorLoad('timeout', 'first ground deadline exceeded'); return end
  local tr, invalid = anchorTerrain(p.msg)
  if not tr then M.failAnchorLoad('prepare', invalid); return end
  local called, ok, err = pcall(commitAnchor, p.msg, p.purpose)
  if called and ok then
    st.pending, st.loadingFault = nil, nil
    return
  end
  p.imports = (p.imports or 0) + 1
  log('E', 'beamngEarth', 'ground import for request ' .. tostring(p.requestId) .. ': ' .. tostring(called and err or ok))
  if not called or p.imports >= M._anchorload.IMPORT_TRIES then
    M.failAnchorLoad('import', called and err or ok)
    return
  end
  p.ready, p.importAt = true, st.clock + M._anchorload.IMPORT_RETRY_S * 2 ^ (p.imports - 1)
end

-- Terrain-follow commit (V1_1_SPEC 1a, V1_2_DESIGN 2.3), in a governor heavy slot, atomic in one
-- frame: importMaps + setPosition + reloadCollision + the far tiles' cover change. Vehicles and
-- camera stay where they are; far tiles only sink / hide / come back (no imports in this frame).
local frameTimer = hptimer and hptimer() or nil

local function commitTerrain(msg, quiet)
  local sw = stopwatch.new()
  local ok, err, swapped = loadBlock(msg, msg.anchorId)
  if not ok then
    setStatus('Terrain-follow import failed: ' .. tostring(err))
    if not quiet then st.terrainRetryAt = st.clock + follow.RETRY_S end
    return false
  end
  local tLoad = sw()
  if not swapped then             -- a swapped .ter collides by the next frame by itself
    be:reloadCollision()
    roads.collisionRebuilt()      -- the sidewalks made so far collide now too
  end
  local tColl = sw()
  farfield.onBlockCommit(msg.cx, msg.cy, msg)   -- (each far tile against this block: its zBase, cover)
  local ls = swapped and terrain.lastSwap or nil
  local c = { load = tLoad, coll = tColl - tLoad, cover = sw() - tColl, f = {}, swap = swapped or nil,
    ter = ls and ls.apply or nil,   -- the .ter load alone (ms)
    mats = ls and ls.mats or nil, fresh = ls and ls.fresh or nil, at = { msg.cx, msg.cy } }
  table.insert(st.commits, c)
  if #st.commits > 20 then table.remove(st.commits, 1) end
  st.commitFrames = c
  M._psum.mod.note('swap')
  st.block = { cx = msg.cx, cy = msg.cy }
  net.send({ type = 'commit_terrain', anchorId = st.anchorId, cx = msg.cx, cy = msg.cy })
  st.lastFollowMs = sw()
  st.followCount = st.followCount + 1
  log('I', 'beamngEarth', string.format('terrain block now at (%d, %d), %.1f ms', msg.cx, msg.cy, st.lastFollowMs))
  return true
end

-- The commit frame and the two after it (wall ms between updates; onUpdate, only while they are counted).
function M._commitFrame(frameMs)
  local cf = st.commitFrames
  cf.f[#cf.f + 1] = frameMs
  if #cf.f == 1 and Engine and Engine.Debug and Engine.Debug.getLastPerformanceMetrics then
    -- the engine's per-subsystem breakdown of the commit frame (the frame that just ended): its 8 largest
    local m = {}
    if pcall(Engine.Debug.getLastPerformanceMetrics, m) then
      local arr = {}
      for k, v in pairs(m) do
        if type(v) == 'number' and not k:find('^phys') and not k:find('^virt') then arr[#arr + 1] = { k, v } end
      end
      table.sort(arr, function(a, b) return a[2] > b[2] end)
      cf.engine = {}
      for i = 1, math.min(8, #arr) do cf.engine[arr[i][1]] = math.floor(arr[i][2] * 10 + 0.5) / 10 end
    end
  end
  if #cf.f >= 3 then
    st.commitFrames = nil
    if cf.f[1] and cf.f[1] > 300 then
      -- a terrain commit's slow first frame (the user's freezes driving through towns, 2026-10-21: 2.7 s of
      -- RenderShadows in one): what it listed, for the log
      local e = {}
      for k, v in pairs(cf.engine or {}) do e[#e + 1] = k .. ' ' .. tostring(v) end
      log('W', 'beamngEarth', string.format('slow terrain commit at %s,%s: %.0f ms (%s), %s materials, new: %s',
        tostring(cf.at and cf.at[1]), tostring(cf.at and cf.at[2]), cf.f[1], table.concat(e, ', '),
        tostring(cf.mats), cf.fresh and table.concat(cf.fresh, ' ') or 'none'))
    end
  end
end

-- onUpdate's rare steps: a refresh that waited for its anchor's commit, a rebase's trailers.
function M._commitRefresh(rl)
  st.refreshLater = nil
  if st.block and rl.cx == st.block.cx and rl.cy == st.block.cy and rl.size == terrain.SIZE then commitTerrain(rl) end
end
function M._recoupleStep()
  local okR, plan = pcall(rebase.recoupleTick, st.recouple, st.clock)
  st.recouple = okR and plan or nil
end

-- A generation swap's frame step (server stale_swap; swapgen.lua has the rules, in seconds as st.clock): the skins
-- staged by roads.lua and the swap's terrain are committed in one frame with the car held, and the server is told only
-- once the collision of both is in effect; any failure puts the old ground back whole (the old block from its own
-- files: st.blockMsg, set by every terrain install) before the car is let go. From its commit on the swap is stepped
-- to its end whatever happens to the server (M._swapLive).
function M._swapStep()
  local sw = st.swap
  if not sw then return end
  local simhold = require('beamngEarth/simhold')
  local res = require('beamngEarth/swapgen').step(sw, {
    clock = st.clock, roads = roads, minimized = windowMinimized,
    classify = function(msg)
      local p = st.terrainPending
      if msg.anchorId ~= st.anchorId or msg.size ~= terrain.SIZE then return nil end
      if st.block and msg.cx == st.block.cx and msg.cy == st.block.cy then return 'now' end
      if p and p.ready and p.msg and msg.cx == p.cx and msg.cy == p.cy then return 'later' end
      return nil
    end,
    commitTerrain = function(msg)
      sw.oldTerrain = st.blockMsg         -- (the block in use: committed again if the swap must be rolled back)
      return commitTerrain(msg, true) == true
    end,
    restoreTerrain = function()
      local old = sw.oldTerrain
      if type(old) ~= 'table' or not (st.block and old.cx == st.block.cx and old.cy == st.block.cy) then return false end
      return commitTerrain(old, true) == true
    end,
    setLater = function(msg)
      local p = st.terrainPending
      if p and p.ready and p.msg and msg.cx == p.cx and msg.cy == p.cy then p.msg = msg end
    end,
    hold = function(on)
      if on then
        if simhold.paused() then return false end       -- (held already: not ours to release)
        simhold.pause(true)
        return true
      end
      simhold.pause(false)
      return true
    end,
    send = function(m) if st.sessionId then net.send(m) end end,
  })
  if res then
    st.swap = nil
    log('I', 'beamngEarth', 'generation swap ' .. tostring(sw.gen) .. ': ' .. res)
  end
end
function M._swapLive() return require('beamngEarth/swapgen').live(st.swap) end

-- A generation swap ends with the level or the extension: the hold released, nothing of it left (roads.reset forgets
-- its tiles and parts).
function M._swapTeardown()
  local sw = st.swap
  st.swap = nil
  if sw and sw.held then require('beamngEarth/simhold').pause(false) end
  roads.swapCancel()
end

-- Pure: a spot with collision under it near (x, y): (x, y, ground z) where groundAt(x, y) (the ground's height there or
-- nil: nothing to stand on) finds some, the nearest first (rings SAFE_RING_M apart, SAFE_DIRS around, out to
-- SAFE_MAX_M); nil when none. A teleport onto a tunnel's portal set the car down over the terrain's hole there before
-- the cutting's road tile came, and it fell through the world (GitHub #339's spot near Grenoble, 2026-10-27).
M.SAFE_RING_M, M.SAFE_DIRS, M.SAFE_MAX_M = 8, 12, 96
function M.safeSpot(x, y, groundAt)
  local z = groundAt(x, y)
  if z then return x, y, z end
  for r = M.SAFE_RING_M, M.SAFE_MAX_M, M.SAFE_RING_M do
    for k = 0, M.SAFE_DIRS - 1 do
      local a = 2 * math.pi * k / M.SAFE_DIRS
      local qx, qy = x + r * math.cos(a), y + r * math.sin(a)
      z = groundAt(qx, qy)
      if z then return qx, qy, z end
    end
  end
  return nil
end

-- The ground under (x, y) from a ray down from z + 60 (nil: no collision within 200 m).
function M.groundRay(z)
  local ray = rawget(_G, 'castRayStatic')
  return function(x, y)
    if not ray then return z end
    local d = ray(vec3(x, y, z + 60), vec3(0, 0, -1), 200)
    if d and d < 200 then return z + 60 - d end
    return nil
  end
end

-- The player car's heading at (x, y) in the world frame: degrees clockwise from true north (the anchor's northAt there;
-- the frame's +y without an anchor), or nil (no car, no direction). "Where you left off" saves it (notePlayerPos).
function M.carHeading(x, y)
  local veh = getPlayerVehicle and getPlayerVehicle(0)
  if not veh then return nil end
  local ok, dir = pcall(function() return veh:getDirectionVector() end)
  if not ok or not dir or math.abs(dir.x) + math.abs(dir.y) < 1e-6 then return nil end
  local north = 0
  local a = st.anchor
  if a and a.northAt and x and y then
    local okN, nx, ny = pcall(a.northAt, a, x, y)
    if okN and tonumber(nx) and tonumber(ny) then north = math.atan2(nx, ny) end
  end
  return (math.deg(math.atan2(dir.x, dir.y) - north) + 360) % 360
end
-- The world frame's (dx, dy) unit direction at (x, y) for a heading in degrees clockwise from true north (carHeading's
-- inverse), or nil.
function M.headingDir(heading, x, y)
  heading = tonumber(heading)
  if not heading or heading ~= heading then return nil end
  local north = 0
  local a = st.anchor
  if a and a.northAt then
    local okN, nx, ny = pcall(a.northAt, a, x or 0, y or 0)
    if okN and tonumber(nx) and tonumber(ny) then north = math.atan2(nx, ny) end
  end
  local ang = north + math.rad(heading)
  return math.sin(ang), math.cos(ang)
end

-- Put the player vehicle on the new ground at the origin, upright, keeping its heading.
-- spawn.safeTeleport with resetVehicle=true resets the vehicle, drops its bounding box onto
-- the ground (spawn.lua:494 getBBOnGround) and zeroes velocity (spawn.lua:533-534).
-- The heading-preserving quat follows main.lua:1306.
-- No car: the free camera over the same spot (moveCamera); with a car and the free camera on, the camera behind it.
-- again (floorCheck): the camera only if it is still where the first placement put it (cameraStill).
local function placePlayer(z, again)
  local veh = getPlayerVehicle(0)
  local x, y = st.placeX or 0, st.placeY or 0
  if (x ~= 0 or y ~= 0) and not st.placeSnapped then
    -- away from the origin (a BeamMP player's anchor): the server's height there is the raw elevation data; set down
    -- on the collision under it (a graded road can be a few metres off)
    local g = M.groundRay(z)(x, y)
    if g then z = g + 1.0 end
  elseif not again then
    -- the server's height there is the raw elevation data's as well: up onto the block where its ground (a graded road
    -- or slope) is higher, or the car starts under it. By the block's own height, never a ray from above: that hit the
    -- old place's buildings, still in the static collision, and the car fell 30 m (2026-10-25), and a tunnel's roof
    -- once the player goes down onto its floor (again: floorCheck).
    local g = M._deckCtx.groundAt(x, y)
    if g then z = math.max(z, g + 1.0) end
  end
  -- nothing under the spot (a hole in the terrain: a tunnel's portal before its road tile): the nearest spot that has
  -- some (safeSpot); a tunnel's tube (floorZ) is left to floorCheck
  if not st.floorZ and rawget(_G, 'castRayStatic') and not M.groundRay(z)(x, y) then
    local sx, sy, sz = M.safeSpot(x, y, M.groundRay(z))
    if sx then
      log('I', 'beamngEarth', string.format('teleport: no ground at (%.0f, %.0f), set down %.0f m away', x, y,
        math.sqrt((sx - x) ^ 2 + (sy - y) ^ 2)))
      x, y, z = sx, sy, sz + 1.0
    end
  end
  local camToo = not again or M.cameraStill()
  if not veh then
    if camToo then
      M.moveCamera(x, y, z + M.CAM_ABOVE_M)
      st.placedCam = { x = x, y = y, z = z + M.CAM_ABOVE_M }
    end
    return
  end
  local dir = veh:getDirectionVector()
  dir = vec3(dir.x, dir.y, 0)
  -- "Where you left off": the heading the car was left with (teleportTo's heading, once: floorCheck's second placement
  -- keeps the car's own, which it is by then)
  local hx, hy = M.headingDir(st.startHeading, x, y)
  st.startHeading = nil
  if hx then dir = vec3(hx, hy, 0) end
  if dir:length() < 1e-3 then dir = vec3(0, 1, 0) end
  dir = dir:normalized()
  spawn.safeTeleport(veh, vec3(x, y, z), quatFromDir(dir, vec3(0, 0, 1)), nil, nil, false, nil, true)
  st.placedAt = { x = x, y = y, z = z, t = st.clock }
  if camToo and M.freeCamera() then
    -- (over the ground behind the car too: a slope up behind it, a wall; in a tunnel's tube (again) close behind and
    -- low: the tube is ~9 m wide, its vault 3.6 m at the lowest, and the car's heading need not be along it)
    local back = again and M.CAM_TUBE_BEHIND_M or M.CAM_BEHIND_M
    local bx, by = x - back * dir.x, y - back * dir.y
    local g = not again and M.groundRay(z)(bx, by)
    local bz = math.max(z + (again and M.CAM_TUBE_OVER_M or M.CAM_OVER_M), g and (g + 1 + M.CAM_ABOVE_M) or -math.huge)
    M.moveCamera(bx, by, bz, dir.x, dir.y)
    st.placedCam = { x = bx, y = by, z = bz }
  end
end

-- After a teleport: a car falling far under where it was set down (through a hole nobody saw coming) is set down
-- again on the nearest ground (FALL_WATCH_S, FALL_M).
M.FALL_WATCH_S, M.FALL_M, M.FALL_MS = 30, 40, 15
function M.fallGuard()
  local pa = st.placedAt
  if not pa then return end
  if st.clock - pa.t > M.FALL_WATCH_S then st.placedAt = nil; return end
  local veh = getPlayerVehicle(0)
  if not veh then return end
  local p = veh:getPosition()
  local vz = veh:getVelocity().z
  -- (falling, not driving down a mountain road: fast, and nothing under it)
  if p.z < pa.z - M.FALL_M and vz < -M.FALL_MS and not M.groundRay(p.z - 58)(p.x, p.y) then
    local sx, sy, sz = M.safeSpot(p.x, p.y, M.groundRay(pa.z))
    if not sx then sx, sy, sz = M.safeSpot(pa.x, pa.y, M.groundRay(pa.z)) end
    st.placedAt = nil
    if sx then
      log('W', 'beamngEarth', string.format('teleport: the car fell through at (%.0f, %.0f); set down again', p.x, p.y))
      local dir = veh:getDirectionVector()
      dir = vec3(dir.x, dir.y, 0)
      if dir:length() < 1e-3 then dir = vec3(0, 1, 0) end
      spawn.safeTeleport(veh, vec3(sx, sy, sz + 1.0), quatFromDir(dir:normalized(), vec3(0, 0, 1)), nil, nil, false, nil, true)
      st.placedAt = { x = sx, y = sy, z = sz + 1.0, t = st.clock }
    end
  end
end

-- The two waits after a teleport (a tunnel's floor, a bridge's deck), checked every WAIT_EVERY_S. The FLOOR_WAIT_S do
-- not run while the place still loads (the loading line on, or the road tiles round the spot not in): the Lake
-- Pontchartrain Causeway took 265 s on a first visit (2026-12-27). Never longer than WAIT_MAX_S. Neither runs while
-- the game is paused, and nothing is lifted then.
M.WAIT_EVERY_S, M.WAIT_MAX_S = 1, 900
function M.waitStart() return { hard = st.clock + M.WAIT_MAX_S, left = M.FLOOR_WAIT_S, at = 0 } end

-- A due check: w, then the spot and our car's place; or nil: not due, paused, undecided, or over (time up, another
-- car, or our car moved: more than DECK_MOVED_M from where it was set down, DECK_WET_MOVED_M while under our water).
-- Undecided: it moved that little while the place still loads and no water is known where it is (the server's first
-- plans lack water still being built): no lift, judged again, and it counts as moved even if it comes back.
function M.waitStep(key)
  local w = st[key]
  if st.clock < w.at then return end
  local x, y = st.placeX or 0, st.placeY or 0     -- (the teleport's spot: a snapped anchor's is off the origin)
  local settled = roads.settledFor(st.anchorId, x, y)
  local loading = not settled or loadprogress.active()
  if st.paused then
    w.hard = w.hard + st.clock - (w.last or st.clock)
  elseif w.last and not loading then
    w.left = w.left - (st.clock - w.last)
  end
  w.last, w.at = st.clock, st.clock + M.WAIT_EVERY_S
  if st.paused then return end
  local veh = M._deckCtx.getVeh()       -- (BeamMP: our own car, or none)
  local p = veh and veh:getPosition()
  local why = (w.left <= 0 or st.clock > w.hard) and 'time up' or nil
  local undecided = false
  if p then
    local car = tostring(veh.getID and veh:getID()) .. ' ' .. tostring(veh.getJBeamFilename and veh:getJBeamFilename())
    if not w.car then                   -- (its reference point need not be the spot itself; far off: set down elsewhere)
      w.car, w.x, w.y = car, p.x, p.y
      if math.abs(p.x - x) + math.abs(p.y - y) > 15 then why = 'car elsewhere' end
    elseif w.car ~= car then
      why = 'car changed'
    end
    local d2 = (p.x - w.x) ^ 2 + (p.y - w.y) ^ 2
    if d2 > M.DECK_MOVED_M ^ 2 or w.strayed then
      local top = sea.surfaceZ(st.anchorId, p.x, p.y)
      if d2 > M.DECK_WET_MOVED_M ^ 2 or (top and p.z >= top) or (not top and not loading) then
        why = 'car moved'
      elseif not top then
        w.strayed, undecided = true, true
      end
    end
  elseif w.car or getPlayerVehicle(0) then
    why = 'car changed'
  end
  if why then
    st[key] = nil
    log('I', 'beamngEarth', 'teleport: no longer waiting (' .. key .. '): ' .. why)
    return
  end
  if undecided then return end
  return w, x, y, p, settled
end

-- A teleport into a tunnel: once a ray down from just over its floor (floorZ) meets collision at the floor (the tube's
-- road tile is in), the player goes down onto it; when the wait is over it stays where it is (on the ground over it).
function M.floorCheck()
  local w, x, y, _, settled = M.waitStep('floorWait')
  if not w then
    if not st.floorWait then st.floorZ = nil end
    return
  end
  if not settled then return end
  local ray = rawget(_G, 'castRayStatic')
  if not ray then return end
  local from = vec3(x, y, st.floorZ + 2)
  local d = ray(from, vec3(0, 0, -1), 6)
  if d and math.abs((from.z - d) - st.floorZ) < M.FLOOR_HIT_M then
    local z = st.floorZ
    st.floorZ, st.floorWait = nil, nil
    log('I', 'beamngEarth', string.format('teleport: down onto the tunnel floor at %.1f', z))
    placePlayer(z + 1.0, true)
  end
end

-- A teleport onto a bridge over water: the server's height is the bare ground's, so the car stood under the deck, in the
-- sea at the Lake Pontchartrain Causeway (2026-12-27). Once the road tiles there collide it goes up onto the deck, only
-- where our water (sea.surfaceZ) stands DECK_WATER_M over the block's ground at the spot: over land the car stays down
-- (a car park or a path under a viaduct is not in the AI graph, so the graph alone cannot tell them from the bridge).
-- The deck: the lowest road of the AI graph over the spot (navgraph.lowestRoadZ), met by a ray from DECK_RAY_M over that
-- road's own height, never from high above, DECK_OVER_M over the ground. Given up as waitStep says, DECK_MOVED_M the
-- distance (DECK_WET_MOVED_M while it is under water: it rolls as it sinks, and the graded block took 43 s at the
-- causeway), or for a tunnel's floor (floorZ). The lift is to the spot asked for.
-- Only a player's teleport (teleportTo): not a level start, a test tool or the far cars' switch.
M.DECK_RAY_M, M.DECK_OVER_M, M.DECK_WATER_M, M.DECK_MOVED_M = 2, 1, 0.5, 2
M.DECK_WET_MOVED_M = 15
function M.deckCheck()
  if st.floorZ then st.deckWait = nil return end
  local dw, x, y, p, settled = M.waitStep('deckWait')
  if not dw then return end
  local g, ray = navgraph.currentGraph(), rawget(_G, 'castRayStatic')
  if not ray or not g or g.anchor ~= st.anchorId or not settled then return end
  if dw.graph ~= g then dw.graph, dw.z = g, navgraph.lowestRoadZ(g, x, y) end
  local ground = dw.z and M._deckCtx.groundAt(x, y)
  local water = ground and sea.surfaceZ(st.anchorId, x, y)
  if not water or water - ground < M.DECK_WATER_M then return end
  local d = ray(vec3(x, y, dw.z + M.DECK_RAY_M), vec3(0, 0, -1), 6)
  local z = d and dw.z + M.DECK_RAY_M - d
  if not z or math.abs(z - dw.z) >= M.FLOOR_HIT_M or z - ground < M.DECK_OVER_M then return end
  st.deckWait = nil
  if p and p.z > z - 0.5 then return end                  -- (on it already)
  log('I', 'beamngEarth', string.format('teleport: up onto the bridge deck at %.1f (the water under it %.1f)', z, water))
  st.deckLifted = true          -- (a tunnel's floor sent later: not for this car)
  placePlayer(z + 1.0, true)
end

------------------------------------------------------------------------------------------
-- messages

local function formatKnown(f)
  for _, v in ipairs(FORMATS) do if v == f then return true end end
  return false
end

M._answers = { geocode = {},    -- the world map's address search answers: id -> { results, error, text }
  route = {} }                  -- the GPS's planned routes: id -> { points, dist, dur, error }

-- The pooled shape slots (far tiles, road / building tiles) let go since the last pose, for this server; nil if none.
local function slotsGoneNow()
  local out = farfield.takeSlotsGone(st.sessionId) or {}
  for _, g in ipairs(roads.takeSlotsGone(st.sessionId)) do out[#out + 1] = g end
  return #out > 0 and out or nil
end

-- (onUpdate: the server's messages a frame, up to a budget; on M: core.lua is at Lua's 200-locals limit)
-- In the loading cover coverMs a frame (and coverDecode times net's decode share): every message at once there made
-- single 230-470 ms frames of tile imports at loads and teleports (Windows, game perf report 2026-11-12, #5).
M._netq = { q = {}, head = 1, cost = {}, budgetMs = 4.0, busyMs = 12.0, busyN = 24, drainDiv = 16,
  coverMs = 30.0, coverDecode = 4,
  -- handled at once, ahead of the queue: the terrain's and the UI's answers (a player on dev.151, 2026-11-03: holds for
  -- terrain grew over a session, even at 19 mph, a block's terrain_ready waiting behind hundreds of tile messages)
  -- (and a block's photo and patches with it, in their order: a photo update queued behind tiles while its block was
  -- taken at once brought the road / green / road ground flicker back, the same player)
  -- (and a generation swap's own messages: its terrain_refresh is handled at once, so its swap_begin must be before it)
  urgent = { terrain_ready = true, terrain_ready_set = true, terrain_refresh = true, terrain_error = true,
    swap_begin = true, swap_end = true, swap_abort = true,
    block_base = true, terrain_patch = true, ground_ahead = true, deck_spans = true, status = true, load_progress = true, where_result = true, geocode_result = true, stations_result = true,
    route_result = true, random_place_result = true, runtime_profiler_pong = true } }
-- Pure: may a ready block (its terrain message msg) be taken now as far as its photo goes? Detail mode: not one that came
-- without its photo (the level's flat brown base until its block_base, which fills msg.base) while the block in use
-- shows one (shown: terrain.base()). It is follow.decide's gate, so only until the hard commit distance: past it the
-- block is taken anyway. The ground went brown for seconds at a time on every lap of Daytona (2026-11-19): blocks built
-- again came without their photo and were taken at once; the block in use still had its own under the car.
function M.photoGateOpen(msg, shown, mode)
  if mode ~= 'detail' or shown == nil or type(msg) ~= 'table' then return true end
  return type(msg.base) == 'string'
end
-- A block's refreshed base photo (block_base) waits while the car is faster than BASE_LATER_MS, and is applied once it
-- is slower than BASE_NOW_MS, if that block is still the one in use (a later block brings its own photo)
M.BASE_LATER_MS, M.BASE_NOW_MS = 35, 30         -- m/s (78 / 67 mph; the server skips a block's photo wait over 89 mph)
M._baseLater = nil
function M.applyBaseLater()
  local bl, pl = M._baseLater, st.player
  if not bl or not pl or (pl.speed or 0) > M.BASE_NOW_MS then return false end
  M._baseLater = nil
  local b = st.block
  if bl.anchorId ~= st.anchorId or not b or b.cx ~= bl.cx or b.cy ~= bl.cy or not FS:fileExists(bl.base) then return false end
  if terrain.setBase(bl.base, bl.size) and M._rim then M._rimCall('onPhoto', bl.base) end
  st.baseRefreshes = (st.baseRefreshes or 0) + 1
  return true
end
-- The loading cover after a teleport: the governor's loading mode (its 8 ms budget), every server message handled and
-- decoded in the frame it came, and the trees' new shapes all at once (trees.lua fill). LOADING_AFTER_TELEPORT_S (3 s)
-- always; then on while the load is on (loadprogress.active: until ground, roads, trees and far land are in and quiet)
-- and the player stays put (under STILL_MPH), at most MAX_S after the teleport. The car driving off, the load done or
-- MAX_S ends it for good (a stop later is no teleport). Telemetry (2026-11-11): ~3.7 freezes of 1 s+ a teleport, only
-- 7 % inside the 3 s; the user: "im not to concered with performance during teliports if they dont last a long time".
-- ON = false: the 3 s alone (the old rule). (st.loadingUntil keeps its meaning for the status / telemetry lines.)
-- GOV (2026-11-13): the governor's cover budget, frame caps, lanes and the trees within the frame cap (governor.lua
-- FRAME CAP; false: the 8 ms loading budget in the cover, as before). TREES_MIN_MS: the trees' least time a frame then.
M._cover = { ON = true, MAX_S = 25, STILL_MPH = 5, GOV = true, TREES_MIN_MS = 2.0 }
function M._loadCover()
  if st.placeFrames ~= nil or st.clock < st.loadingUntil then return true end
  local c, at = M._cover, st.teleportAt
  if not at then return false end
  local p = st.player
  if not c.ON or st.clock - at > c.MAX_S or not loadprogress.active()
      or (p and math.sqrt((p.vx or 0) ^ 2 + (p.vy or 0) ^ 2) * 2.23694 >= c.STILL_MPH) then  -- (level: not its drop)
    st.teleportAt = nil
    return false
  end
  return true
end
function M.netCosts() return M._netq.cost end      -- {type = {n, ms, max}}: probes
function M.netBacklog() return #M._netq.q - M._netq.head + 1 + (net.decodeBacklog and net.decodeBacklog() or 0) end  -- (+ those not decoded yet)
if net.setUrgent then net.setUrgent(M._netq.urgent) end  -- (net.lua decodes these at once while other payloads wait to be decoded)

M._terrainFiles = require('beamngEarth/terrainfiles')

function M._stopRoadState()
  if M._roadsUpdate then roads.update, M._roadsUpdate = M._roadsUpdate, nil end
  M._roadstate = nil
end

function M._startRoadState()
  if M._roadstate then return end
  local rs, update = require('beamngEarth/roadstate'), roads.update
  M._roadstate, M._roadsUpdate = rs, update
  roads.update = function(gov, anchorId, player, view, anchor, dtSim, dtReal)
    update(gov, anchorId, player, view, anchor, dtSim, dtReal)
    local ok, pending = pcall(rs.update, dtReal)
    if not ok then log('E', 'beamngEarth', 'road state: ' .. tostring(pending))
    elseif not pending then M._stopRoadState() end
  end
end

function M._setCloudCtl(on)
  M._cloudsEnabled = on
  local w = rawget(_G, 'beamngEarth_weather')
  if w and w.setCloudCtl then w.setCloudCtl(on) end
end

-- "Update now" only for a checked offer of the connection in use (Codex r1 P1 on #1484): the app that checked it went
-- with its connection, and an older app reached next sends none (its handler downloads its own latest, not the version
-- the notice shows). The notice stays (the releases page); a download in flight went with its app. A field: the
-- 200-local limit.
function M._forgetCheckedOffer()
  if not updateInfo then return end
  updateInfo.checkedDownload = false
  local us = updateInfo.status
  if us and us.state == 'progress' then updateInfo.status = nil end
end

local function onMessage(msg)
  local t = msg.type
  if type(t) == 'string' and t:byte(1) ~= 95 then   -- (from the server: not our own '_connected' and kin)
    st.serverHeardAt = st.clock                       -- (it answers: updateBanner's silence)
    -- The pending terrain request's own progress (terrainStuck: late, not stuck, while it comes): a load_progress of its
    -- anchor with downloads in flight (what a first visit's block waits on). Not any message: far tiles, roads, other
    -- blocks' terrain_* kept a hung request looking healthy for good (Codex stallfix #9); TERRAIN_LATE_MAX_S caps it.
    if t == 'load_progress' then
      local tp, n = st.terrainPending, type(msg.net) == 'table' and tonumber(msg.net[1]) or 0
      if tp and not tp.ready and msg.anchorId == tp.anchorId and n > 0 then tp.progressAt = st.clock end
    end
  end
  if t == '_connected' then
    if not net.isCurrent(msg) then return end -- a queued event of an already-replaced transport cannot start a snapshot
    M._forgetCheckedOffer()
    sea.forgetIce()                   -- (this server has sent none yet, and says nothing where nothing is frozen)
    -- A restarted server keeps the session folders our terrain, roads and far tiles still use.
    -- slotsHeld: the pooled shape slots our objects hold, if the server is the one that sent them (a reconnect)
    local leaseSession, leaseId = net.lease()
    local snapshotSession = leaseSession or farfield.session()
    local held = {}
    if snapshotSession then
      held = farfield.slotsHeld(snapshotSession)
      for _, h in ipairs(roads.slotsHeld(snapshotSession)) do held[#held + 1] = h end
    end
    local anchors = (snapshotSession == farfield.session()) and farfield.heldAnchors() or {}
    if snapshotSession and snapshotSession == farfield.session() and st.anchorId then anchors[#anchors + 1] = st.anchorId end
    -- vegFlat: the vegetation tiles may come as one flat array of numbers (trees.lua onTile), no table per tree
    net.send({ type = 'hello', protocol = PROTOCOL, format = FORMAT, modVersion = MOD_VERSION,
    -- the release this copy of the mod came with (release.lua, written by the packaging: a BeamMP server's copy names
    -- its version, and the app tells the player when it is not its own; none in the dev tree)
    release = M.releaseVersion(),
      cloudCtl = 1,
      waterguard = sea.GUARD_VERSION,
      seaIce = 1,                      -- (ice sheets over the frozen lake tiles near the car: 'sea_ice', icesheet.lua)
      terrainFiles = 1, terrainHeld = M._terrainFiles.snapshot(st, M._netq, leaseSession, terrain),
      streamLease = 1, leaseSession = leaseSession, leaseId = leaseId,
      sessions = M._terrainFiles.sessions(roads.allHeldSessions()), slotSession = snapshotSession, slotsHeld = held, held = anchors, vegFlat = true,
      geoTiles = require('beamngEarth/geotile').Z,
      -- (geotiles: vegetation in the global tiles' frames: trees.lua)
      roadPatch = 1,
      deckPieces = 1,                  -- can hold and retire individually leased bridge colliders
      roadGeo = roads.ROAD_GEO,        -- (road tiles as geotiles too: roads.lua)
      swapGen = 1,                     -- (a generation swap's commit barrier: 'swap_begin', roads.swapCommit)
      farGeo = roads.FAR_GEO,          -- (and the far buildings, skyline and far bridges: roads.lua)
      farPack = roads.FAR_PACK,        -- (and the far buildings past the road geotiles' as a pack a square: roads.lua)
      farHz = roads.FAR_HZ,            -- (and the horizon ring's tall buildings past the skyline: roads.lua 'H')
      turbineGeo = require('beamngEarth/turbinestream').PROTOCOL,
      -- (the power plants' geotiles: plantstream.lua / plumes.lua, only with the "Power plants" setting on)
      plantGeo = M.powerPlantsOn() and require('beamngEarth/plantstream').PROTOCOL or nil,
      globalFar = farfield.GLOBAL_FAR,    -- (and the far field from level 3 up as global tiles: farfield.lua)
      trafficVisuals = M._trafficvisuals.PROTO,
      -- (the game's own user folder: the server checks it writes its files there, GitHub #770)
      userPath = (FS and FS.getUserPath) and FS:getUserPath() or nil,
      deckGuard = M._deckguard.PROTO,  -- (it slows the car before a bridge whose road tile is late: 'deck_spans')
      readySet = 1 })      -- (it takes a built block near its target: follow.preferReady, 'terrain_ready_set')
    setStatus('Connected to companion server', "settings.status.connected")
  elseif t == '_disconnected' then
    -- (only this connection's: an earlier one's, queued behind tiles while the game reconnected in the menu and handled
    -- when the level drained that queue, discarded the new connection's checked offer, Codex r2 P3 on #1484)
    if net.isCurrent(msg) then M._forgetCheckedOffer() end
    M._setCloudCtl(false)
    st.roadPatch = nil
    if M._roadstate and not M._roadstate.reset(true) then M._stopRoadState() end
    -- (a generation swap: before its commit it is dropped at the next frame's step; from its commit on it is stepped
    -- to its end, committed or rolled back, and only then is the car let go: the new terrain was left under the old
    -- skins when the connection went in between)
    if st.swap and not M._swapLive() then st.swap.cancel = 'the connection was lost' end
    st.pending, st.sessionId, st.terrainPending = nil, nil, nil
    st.teleportRetry, st.loadingFault = nil, nil
    M.fastAreaPause(nil)        -- (a fast pre-cache's pause ends with the app that ran it)
    cacheInfo = nil
    M._memoryInfo = nil
    -- (the settings page's "Restart world server": the server's start-time values went with it; a restart under way
    -- now waits for the new server, srvrestart.lua)
    -- (a user-folder mismatch is the connection's: the next server may use the game's folder, Codex r279-flip3 #4)
    st.startSettings, st.startFixed, st.restartable, st.userDirMismatch = nil, nil, false, nil
    M._srvrestart.disconnected(M._restart, st.clock)
    M._relpin.disconnected(M._relpinState)     -- (a level started from now on is pinned by the next server's hello)
    st.serverNote, st.serverNoteDetail, st.terrainErrorAt = nil, nil, nil
    -- an auto-teleport lost with the connection is retried on the next hello
    if not st.anchor then st.autoTeleportDone = false end
    sea.clear()
    trees.clear()
    ambience.clear()
    require('beamngEarth/liveaudio').reset()    -- (the pre-recorded weather sounds back at once)
    M._trafficvisuals.session(nil, false)
    setStatus('Disconnected from companion server: ' .. tostring(msg.error), "settings.status.disconnected", {detail = tostring(msg.error)})
  elseif t == 'runtime_profiler_pong' then
    require('beamngEarth/profiler').pong(msg)
  elseif t == 'runtime_profiler' then
    require('beamngEarth/profiler').receive(msg.profile)
  elseif t == 'hello' then
    st.roadPatch = msg.roadPatch == 1
    if not st.roadPatch and M._roadstate and not M._roadstate.reset(true) then M._stopRoadState() end
    M._cliffsAvailable = msg.cliffs and msg.cliffs.available == true or false
    M._cliffsDebug = msg.cliffs and msg.cliffs.debug == true or false     -- (server BNE_CLIFFS_DEBUG)
    require('beamngEarth/clifftalus').configure(msg.cliffs)
    local rockReady = require('beamngEarth/cliffmaterials').configure(msg.cliffs)
    require('beamngEarth/cliffcontact').configure(msg.cliffs)
    M._rockReady = rockReady == true
    roads.configureCliffs(msg.cliffs, rockReady)     -- (the cliff parts in the tile loops: only when on)
    roads.configureBoundaries(msg.boundaries)     -- (the mapped boundaries' parts, the same)
    if msg.streamLease == 1 and type(msg.leaseId) == 'string' then
      net.serverHello(msg.sessionId, msg.leaseId, msg)
    else
      net.serverHello(nil, nil, msg)
    end
    require('beamngEarth/profiler').serverHello(msg.runtimeProfiler)
    -- the welcome page's telemetry defaults for this computer's region and the choice the server waits for (settings.lua)
    if rawget(_G, 'beamngEarth_settings') and beamngEarth_settings.serverPrivacy then
      pcall(beamngEarth_settings.serverPrivacy, msg.privacyRegion, msg.telemetryConsent)
    end
    st.sessionId = msg.sessionId
    terrain.setWetReady(msg.wetPacks, msg.snowPacks)     -- (the wet and the snow look's packs the server has)
    -- the start-time values of the settings the server reads only at its start, and whether its launcher starts it
    -- again (the settings page's "Restart world server": srvrestart.lua); a restart under way: the new server
    st.startSettings = type(msg.startSettings) == 'table' and msg.startSettings or nil
    st.startFixed = type(msg.startFixed) == 'table' and msg.startFixed or nil     -- (set by hand: never pending)
    st.restartable = msg.restartable == true
    M._srvrestart.hello(M._restart, st.clock, msg.sessionId)
    -- the map data's release (releasepin.lua): this level's world is of the release it was pinned to; a server of
    -- another one (or of none after a known one) streams nothing into it (st.releaseHold, below)
    st.releaseHold = M._relpin.hello(M._relpinState, msg.overtureRelease, st.inOurLevel, msg.sessionId) == 'mismatch'
      or nil
    pcall(mpsession.setRelease, M._relpin.pinned(M._relpinState))     -- (the level's: BeamMP poses carry it)
    M._trafficvisuals.session(msg.sessionId, msg.trafficVisuals == M._trafficvisuals.PROTO)
    st.refreshLater = nil       -- (a restarted server numbers its anchors from 1 again)
    roads.setSession(msg.sessionId)   -- the road / building tiles' pooled shape files belong to this server
    lastHello = {}           -- the server's version and options, for the reports' hardware.json
    for k, v in pairs(msg) do if k ~= 'attribution' and type(v) ~= 'table' then lastHello[k] = v end end
    if net.isCurrent(msg) then   -- (a queued hello of a replaced transport must not touch the current connection's list)
      M._apiCaps = nil           -- (the optional APIs the connected app lists in its hello: api.has; each current hello replaces
                                 -- them, a queued old '_disconnected' does not clear them, and api.lua asks net.isReady() first)
      if type(msg.apiCaps) == 'table' then
        M._apiCaps = {}
        for i, v in ipairs(msg.apiCaps) do
          if i > 32 then break end
          if type(v) == 'string' and #v <= 32 then M._apiCaps[#M._apiCaps + 1] = v end
        end
      end
    end
    -- road tiles belong to the session that sent them: a restarted server (anchor ids start again
    -- at 1) never drops the old session's tiles, so they stayed forever (2026-10-11: meshes of four
    -- sessions in the scene, some built by older code)
    roads.setGeo(msg.roadGeo == roads.ROAD_GEO)     -- (road tiles as geotiles: roads.lua)
    roads.setFarGeo(msg.farGeo == roads.FAR_GEO)    -- (... and the far buildings, skyline and far bridges)
    if roadsSession ~= msg.sessionId then
      -- (road geotiles stay: the new session's content with the same hash keeps them, the rest go once far or old)
      roads.newSession()
      require('beamngEarth/turbinestream').reset() -- the new server does not own the previous far tile keys
      require('beamngEarth/plantstream').reset()
      roadsSession = msg.sessionId
    end
    roads.prewarm(msg.prewarm)  -- the materials of the server's shapes set up now, not at their first tile
    st.serverNote, st.serverNoteDetail = nil, nil
    -- a computer with too little memory for the game (the server's emergency tier, budget.memory_notice): said once a
    -- server session, as a warning toast and in the log (the lean tier's note stays in the app's window)
    if msg.memoryTier == 'emergency' and type(msg.memoryNote) == 'string' and M._memoryNoted ~= msg.sessionId then
      M._memoryNoted = msg.sessionId
      log('W', 'beamngEarth', 'memory: ' .. msg.memoryNote)
      local gh = rawget(_G, 'guihooks')
      if gh and gh.trigger then
        local i18n = require('beamngEarth/i18n')   -- (literal: a toast is BBCode + a Vue template)
        pcall(gh.trigger, 'toastrMsg', { type = 'warning', title = i18n.literal(i18n.critical('hud.memoryWarning.title', nil, 'BeamNG.Earth: not enough memory')), msg = i18n.literal(msg.memoryNote),
          config = { timeOut = 30000 } })
      end
    end
    -- a new server session: its own gravity message follows the first pose (none with --gravity off)
    local w = rawget(_G, 'beamngEarth_weather')
    if w and w.clearGravity then w.clearGravity() end
    M._setCloudCtl(msg.clouds == true)
    if M._winter then M._winter.onHello() end   -- (a server without winter: stock grip again after a while)
    st.deshadow = msg.deshadow -- server-side imagery de-shadowing ('lambert' / 'full'; nil = off), shown on the settings page
    st.colormatch = msg.colormatch -- server-side imagery colour-seam removal ('s2'; nil = off), likewise
    -- Follow the running server's date, even if the player has already saved a different one for the next start.
    seasonlook.setMode(msg.season, st.startSettings and st.startSettings.seasonDate)
    trees.applySeason() -- the previous session's items were cleared, but its catalogue can still be loaded
    seasonlook.setSnow(msg.snow) -- winter's snow (server BNE_WINTER; nil: off): the snow layer's look, the grass
    st.mapPort = msg.mapPort -- the world map's tile endpoint on 127.0.0.1 (server/maptiles.py; nil = an older server)
    -- the download cache: the new server's usage follows its hello; it gets the page's size cap (the
    -- server keeps it for its next start too)
    cacheInfo = nil
    M._memoryInfo = nil
    local settings = rawget(_G, 'beamngEarth_settings')
    if settings and settings.cacheCapGb then net.send({ type = 'cache', capGb = settings.cacheCapGb() }) end
    -- gas stations on, after every hello (a server started without them too; this comes before any tile request)
    net.send({ type = 'gas_stations', on = true })
    -- live weather sounds: the Weather sounds setting said again to this server (liveaudio.lua)
    do
      local la = require('beamngEarth/liveaudio')
      la.reset()
      la.setSender(function(m) if st.sessionId and net.isConnected() then net.send(m) return true end return false end)
    end
    -- the live air traffic: a test server's switch (BNE_AIRTRAFFIC_TEST, the person who started it: airtraffic.onHello)
    if rawget(_G, 'beamngEarth_airtraffic') then beamngEarth_airtraffic.onHello(msg) end
    -- the highway signs' switch (settings highwaySigns): no sign tiles built while it is off
    net.send({ type = 'highway_signs', on = roads.signsEnabled })
    -- the direction signs' switch (settings directionSigns, on by default): sign tiles with boards only while it is on
    do
      local settings = rawget(_G, 'beamngEarth_settings')
      M.directionSigns = settings and settings.get and settings.get('directionSigns') == true or M.directionSigns or false
      net.send({ type = 'direction_signs', on = M.directionSigns })
    end
    do
      local settings = rawget(_G, 'beamngEarth_settings')
      local v = settings and settings.get and settings.get('roadSigns')
      if v ~= nil then M.roadSigns = v == true end
      net.send({ type = 'road_signs', on = M.roadSigns ~= false })
    end
    -- the German junction signs' switch (settings germanJunctionSigns, off by default until its performance check)
    do
      local settings = rawget(_G, 'beamngEarth_settings')
      local v = settings and settings.get and settings.get('germanJunctionSigns')
      if v == nil then v = M.germanJunctionSigns end
      M.germanJunctionSigns = v == true
      net.send({ type = 'german_junctions', on = M.germanJunctionSigns })
    end
    -- the town signs' switch (settings townSigns, on by default since 2026-11-10)
    do
      local settings = rawget(_G, 'beamngEarth_settings')
      local v = settings and settings.get and settings.get('townSigns')
      if v == nil then v = M.townSigns end
      M.townSigns = v ~= false
      net.send({ type = 'town_signs', on = M.townSigns })
    end
    -- the road surface's wear (settings roadDetail: the quality presets'; server roadwear.py)
    do
      local settings = rawget(_G, 'beamngEarth_settings')
      local v = settings and settings.get and settings.get('roadDetail')
      M.roadWear = type(v) == 'string' and v or M.roadWear
      if M.roadWear then net.send({ type = 'road_wear', value = M.roadWear }) end
    end
    -- the graphics settings the server serves (terrain detail, tree and building reach, the ground photo's size)
    M.graphicsSent = nil
    M.sendGraphics()
    -- the on-screen credits: this session's own follow (the attribution line until then)
    credits.clear()
    -- M4: the terrain block first (everything below may use the lattice / follow table); a server without
    -- hello.squareSize has 2 m squares, without hello.blockSize the v1.3.1 1024² block
    local size, okSize = M.setBlockSize(msg.blockSize or 1024, msg.squareSize or 2.0)
    if not okSize then
      setStatus('Unsupported terrain block size ' .. tostring(msg.blockSize) .. ': using ' .. size)
    end
    if msg.protocol ~= PROTOCOL then
      setStatus('Protocol mismatch: server ' .. tostring(msg.protocol) .. ', mod ' .. PROTOCOL)
    elseif msg.format ~= nil and not formatKnown(msg.format) then
      setStatus('Format mismatch: server ' .. tostring(msg.format) .. ', mod ' .. table.concat(FORMATS, '/'))
    end
    -- M1 (FORMAT 4): the tiles' cells per edge; a FORMAT 3 server sends none (32). It sets the
    -- crossover's fallback error and the exact (physics lattice) level of the exactMiss metric.
    local cells = crossover.setCells(msg.cells)
    farfield.setExactLevel(farfield.exactLevelFor(cells))
    -- every far tile references the server's material name; this mod ships (and loads) one
    -- static material (farfield.MATERIALS_FILE). A different name renders every tile without it.
    if msg.material ~= nil and msg.material ~= farfield.MATERIAL then
      warnOnce('material', 'far-tile material mismatch: server ' .. tostring(msg.material) .. ', mod ' .. farfield.MATERIAL)
      setStatus('Far-tile material mismatch: server ' .. tostring(msg.material) .. ', mod ' .. farfield.MATERIAL)
    end
    -- protocol 4: who draws the near ground (a protocol-3 server sends nothing: the terrain does),
    -- and the credit line for the imagery / elevation sources the server actually uses
    M.setNearVisual(msg.nearVisual)
    -- M1h: horizon mode (a server without hello.horizon: the level's sky and 100 km view distance)
    M.setHorizon(msg.horizon == true)
    serverAttribution = (type(msg.attribution) == 'string' and msg.attribution ~= '') and msg.attribution or nil
    -- per imagery source: its credit and its area (the world map credits what its view shows)
    serverCreditsByArea = type(msg.imageryCredits) == 'table' and msg.imageryCredits or nil
    serverOtherCredits = type(msg.otherCredits) == 'string' and msg.otherCredits or nil
    pcall(places.syncLevel)     -- the level select's place pictures (the server makes the missing ones)
    if st.releaseHold then
      st.resync = st.anchor ~= nil    -- (the block does not follow, no anchor is asked: nothing of the other release)
      M._releaseMismatch(msg.overtureRelease)
    elseif st.anchor then
      -- A (re)started server knows nothing of our anchor: re-register the SAME geodetic origin under
      -- a new anchorId. The transform is then the identity, so nothing in the world moves (a shift
      -- here could happen close to the origin, where camshift cannot tell positions from offsets).
      -- Until it commits the block cannot follow (st.resync: the edge guard runs, a failed resync is
      -- asked again in updateWorld).
      st.resync = true
      requestAnchor(st.anchor.lat, st.anchor.lon, 'resync', resyncHint())
    elseif st.inOurLevel and not st.anchor and not st.autoTeleportDone then
      st.autoTeleportDone = true
      startTeleport()
    end
  elseif t == 'status' then
    st.status = tostring(msg.text)
    st.statusMessage = nil
    -- the server's network note ("Offline - using cached data" / "Degraded: ..."): the banner shows it
    st.serverNote, st.serverNoteDetail = banner.noteOf(msg.text)
    -- v1.4 M0: the server's far-tile backlog (desired - shown) rides on every status; nil from a
    -- v1.3.1 server. For the harness (status()), nothing here acts on it.
    st.serverBacklog = tonumber(msg.backlog)
    -- M1h: the far-field radius rides on every status in horizon mode (the view distance follows it)
    if msg.radius ~= nil then M.setFarRadius(msg.radius) end
  elseif t == 'user_dir_mismatch' then  -- the server writes its files where this game does not look (GitHub #770)
    st.userDirMismatch = msg
    -- two servers, two fields: the Python server's kept says whether it saved the game's folder for its next start, the
    -- native launcher sends saved = false, as it saves nothing; an older server sends neither and saved it
    local detail = 'the world server writes to ' .. tostring(msg.server) .. ' but the game uses ' .. tostring(msg.game)
    local notice
    if msg.saved == false then
      -- A session-only launcher leaves preferences untouched. Restarting with the same arguments cannot fix this.
      local english = 'The map cannot load because the server and game use different BeamNG user folders. '
        .. 'Close the game and BeamNG.Earth. Relaunch BeamNG.Earth with the option --user-dir "'
        .. tostring(msg.game) .. '".'
      log('E', 'beamngEarth', detail .. '. ' .. english)
      msg.relaunch = english
      notice = require('beamngEarth/i18n').t('hud.toast.userDirRelaunch', { folder = tostring(msg.game) }, english)
    else
      log('E', 'beamngEarth', detail .. (msg.kept == false and ': start BeamNG.Earth with --user-dir and that folder'
        or ': close BeamNG.Earth and the game and start it again (it uses the game\'s folder then)'))
      msg.relaunch = M.RELAUNCH_TEXT
      if msg.kept == false then msg.relaunch = M.notKeptText(msg.game) end
      local english = 'BeamNG.Earth is writing the world to a different BeamNG user folder than the game uses, so the map '
        .. 'cannot load. ' .. (msg.kept == false and msg.relaunch
          or 'Close the game and BeamNG.Earth and start BeamNG.Earth again: it will use the game\'s folder '
          .. '(' .. tostring(msg.game) .. ').')
      local i18n, params = require('beamngEarth/i18n'), { folder = tostring(msg.game) }
      if msg.kept == false then notice = i18n.t('hud.toast.userDirNotKept', params, english)
      else notice = i18n.t('hud.toast.userDir', params, english) end
    end
    guihooks.trigger('Message', { ttl = 60, category = 'bngEarthUserDir', icon = 'warning', msg = notice })
  elseif t == 'load_progress' then      -- the loading line's counts (server Connection.send_progress)
    st.loadProgress = msg
  elseif t == 'share_info' then        -- BeamMP shared generation v2: our share code and weight (mpsession poses)
    pcall(mpsession.onShareInfo, msg)
  elseif t == 'share_out' then         -- a share message for the group, through the plugin (mpshare.py)
    pcall(mpsession.shareOut, msg)
  elseif t == 'terrain_patch' then
    pcall(terrainpatch.onPatch, msg)
  elseif t == 'tunnel_floor' then        -- the teleport's spot is in a tunnel: down onto its floor once it collides
    -- (only while the car is still at that spot: sent after anchor_ready, its tube's chains solved first)
    local veh = getPlayerVehicle(0)
    local vp = veh and veh:getPosition()
    if msg.anchorId == st.anchorId and tonumber(msg.floorZ) and not st.deckLifted and (not vp
        or math.abs(vp.x - (st.placeX or 0)) + math.abs(vp.y - (st.placeY or 0)) < 15) then
      st.floorZ, st.floorWait = tonumber(msg.floorZ), M.waitStart()
      st.deckWait = nil
    end
  elseif t == 'space_clouds' then        -- the clouds seen from space (spaceclouds.lua / server spaceclouds.py)
    pcall(require('beamngEarth/spaceclouds').onMessage, msg, st.anchorId)
  elseif t == 'globe' then               -- the 3D map's whole earth (globe.lua / server globe.py)
    pcall(require('beamngEarth/globe').onMessage, msg, st.anchorId)
  elseif t == 'anchor_progress' then
    local p = st.pending
    if p and (msg.requestId == p.requestId or (p.prevId ~= nil and msg.requestId == p.prevId)) and not p.ready then
      p.stage, p.progressAt = msg.stage, st.clock
    end
  elseif t == 'anchor_ready' then
    M._terrainFiles.received(msg)
    local p = st.pending
    if p and p.purpose == 'rebase' then     -- (its re-send's answer or its own late one: _resendLateRebase)
      local noted, sentAt = rebase.answered(p, msg.requestId, msg)
      if noted then st.anchorLatency = st.clock - sentAt end
      return                                -- (committed in updateWorld(): the distance rule)
    end
    if not p or msg.requestId ~= p.requestId then return end -- stale answer
    if p.importAt then return end       -- duplicate ready while retrying the same files
    if (p.purpose == 'resync' and st.anchor)  -- (a rebase: above)
        or ((p.purpose == 'view' or p.purpose == 'carback') and st.anchor) then
      p.ready, p.msg = true, msg -- committed in updateWorld() (when not paused)
    else
      p.msg = msg
      M.tryPreparedAnchor(p)
    end
  elseif t == 'anchor_error' then
    local p = st.pending
    if p and p.purpose == 'rebase' then
      local noted = rebase.answered(p, msg.requestId, nil)
      if not noted then return end
      if noted ~= 'failed' then             -- (its other request is awaited or ready)
        st.retryAt = st.clock + rebase.RETRY_S
        return
      end
    elseif not p or msg.requestId ~= p.requestId then
      return
    end
    st.pending = nil
    st.retryAt = st.clock + rebase.RETRY_S
    if p.purpose == 'teleport' then
      -- a teleport's (or the level start's) first block that failed (a damaged elevation download, a host down) is
      -- asked again, RETRY_S doubling up to TELEPORT_RETRY_MAX_S: nothing else asks for it, and the world stayed
      -- empty (#286: the start block failed once and the map never loaded)
      local n = (p.retries or 0) + 1
      if n >= M._anchorload.PREPARE_TRIES then M.failAnchorLoad('prepare', msg.error); return end
      local wait = math.min(M.TELEPORT_RETRY_MAX_S, rebase.RETRY_S * 2 ^ (n - 1))
      st.teleportRetry = { lat = p.lat, lon = p.lon, cx = p.cx, cy = p.cy, place = p.place, n = n, at = st.clock + wait,
        firstAt = p.firstAt or p.sentAt, requestId = p.requestId }
      setStatus(string.format('Terrain failed (%s), trying again in %d s', tostring(msg.error), wait))
    else
      setStatus('Anchor request failed: ' .. tostring(msg.error))
    end
  elseif t == 'terrain_ready_set' then   -- blocks built already (follow.preferReady): this anchor's only
    follow.setReady(msg.anchorId == st.anchorId and msg.centres or {})
  elseif t == 'terrain_ready' then
    M._terrainFiles.received(msg)
    local p = st.terrainPending
    if not p or (msg.requestId ~= p.requestId and (p.prevId == nil or msg.requestId ~= p.prevId))
        or msg.anchorId ~= st.anchorId then return end -- stale (prevId: the answer to it before its re-send came)
    if msg.size ~= terrain.SIZE or msg.cx ~= p.cx or msg.cy ~= p.cy then
      st.terrainPending, st.terrainRetryAt = nil, st.clock + follow.RETRY_S
      setStatus('Unexpected terrain_ready (size ' .. tostring(msg.size) .. ')')
      return
    end
    -- committed by the distance rule in updateWorld(). A refresh of the block that came while it was unanswered is at
    -- least as new as this answer (a repaint sent before it; the answer can carry the revision it replaced): taken
    -- instead (Codex stallfix #8: dropped, the older revision was committed). With tickets (the server's delivery
    -- order) only a refresh delivered after the answer is newer: an answer that carries a later repaint is taken (tq187
    -- final review #5: the refresh's revision, replaced meanwhile, was committed)
    local r = p.refresh
    if r and r.terrainTicket and msg.terrainTicket and r.terrainTicket <= msg.terrainTicket then r = nil end
    p.ready, p.msg, p.refresh = true, r or msg, nil
    if p.sentAt then st.terrainLatency = st.clock - p.sentAt; pcall(M._psum.mod.block, st.terrainLatency) end
    st.terrainErrorAt = nil
  elseif t == 'terrain_refresh' then
    M._terrainFiles.received(msg)
    -- the graded block in place of a teleport's provisional one (server make_provisional; the user, 2026-10-22:
    -- "place the car as soon as possible"): swapped in while that block is still ours, else dropped (the block
    -- moved on: its replacements are built graded anyway)
    -- A refresh for an anchor not committed yet is kept for the commit: a cached place's graded block came 1 s after
    -- the provisional one while the teleport's commit waited out a 1.9 s level-load frame, and the provisional block
    -- (no road grading, ground through the roads) stayed until the car drove off (BeamMP join, 2026-10-24)
    -- A follow block sent provisional too (server provisional_follow: its road plans late, a first visit's cells;
    -- 2026-11-01): the graded one for the block about to be committed replaces it in the pending request.
    local p = st.terrainPending
    if msg.swap ~= nil then
      -- a generation swap's block (server stale_swap): held until every skin of the swap is staged, then committed
      -- with them in one frame (the frame's swap step); one of a swap not running is not wanted
      if st.swap and st.swap.gen == msg.swap then st.swap.terrains[#st.swap.terrains + 1] = msg end
    elseif msg.anchorId ~= st.anchorId then
      st.refreshLater = msg
    elseif st.block and msg.cx == st.block.cx and msg.cy == st.block.cy and msg.size == terrain.SIZE then
      -- (not the block loaded already, its .ter a revision's own path: a refresh repeated after its answer took it imported
      -- it again, an extra reloadCollision hitch, tq187 final review #6)
      if not (type(msg.ter) == 'string' and st.blockMsg and st.blockMsg.ter == msg.ter) then
        if windowMinimized() then st.deferredRefresh = msg else commitTerrain(msg) end
      else
        M._banksLate(msg)
      end
    elseif p and p.ready and p.msg and msg.cx == p.cx and msg.cy == p.cy and msg.size == terrain.SIZE then
      p.msg = msg
    elseif p and not p.ready and p.anchorId == msg.anchorId and msg.cx == p.cx and msg.cy == p.cy
        and msg.size == terrain.SIZE then
      p.refresh = msg     -- the request still unanswered: kept for its answer ('terrain_ready'), the newer of the two
    end
  elseif t == 'terrain_error' then
    local p = st.terrainPending
    if not p or (msg.requestId ~= p.requestId and (p.prevId == nil or msg.requestId ~= p.prevId)) then return end
    st.terrainPending, st.terrainRetryAt = nil, st.clock + follow.RETRY_S
    st.terrainErrorAt = st.clock -- the edge guard holds the car meanwhile
    setStatus('Terrain request failed: ' .. tostring(msg.error))
  elseif t == 'roads_tile' then
    roads.onTile(msg, st.anchorId, st.anchor)
  elseif t == 'roads_skin' then           -- a road geotile's draped surfaces for this anchor (roads.lua)
    roads.onSkin(msg, st.anchorId)
  elseif t == 'swap_begin' then           -- a generation swap (server stale_swap): what follows with its gen is staged
    if msg.anchorId == st.anchorId then
      st.swap = { gen = msg.gen, terrains = {}, t0 = st.clock }
      roads.swapBegin(msg.gen)
    else
      net.send({ type = 'swap_done', gen = msg.gen, ok = false })
    end
  elseif t == 'swap_end' then             -- ... all of it is sent: committed once it is all made (the frame's swap step)
    if st.swap and st.swap.gen == msg.gen then st.swap.ended, st.swap.skins = true, tonumber(msg.skins)
    else net.send({ type = 'swap_done', gen = msg.gen, ok = false }) end
  elseif t == 'swap_abort' then           -- ... given up: what was staged goes, the old ground stays
    -- (before its commit: dropped at the next frame's step, with its answer. From its commit on it is a local
    -- transaction that ends committed or rolled back by itself, swapgen.lua: the server's abort changes nothing)
    if st.swap and st.swap.gen == msg.gen and not M._swapLive() then
      st.swap.cancel = 'given up by the server'
    end
  elseif t == 'roads_stage_deck' then
    roads.onStageDeck(msg, st.anchorId)
  elseif t == 'roads_exact' then          -- ... its tall parts' exact variants for this anchor
    roads.onExact(msg, st.anchorId)
  elseif t == 'roads_drop' then
    roads.onDrop(msg)
  elseif t == 'far_tile' then
    farfield.onTile(msg)
  elseif t == 'far_swap' then
    farfield.onSwap(msg)
  elseif t == 'far_remove' then
    farfield.onRemove(msg)
  elseif t == 'far_done' then
    farfield.onDone(msg)
  elseif t == 'far_retex' then
    farfield.onRetex(msg) -- a shown tile's re-rendered texture (--colormatch / --deshadow)
  elseif t == 'catchup' then            -- the server's catch-up boost (a slow frame's context: perfsummary.lua)
    st.catchupOn = msg.on == true
  elseif t == 'cdn_clouds' then
    M._setCloudCtl(msg.on == true)
  elseif t == 'weather' then
    -- real weather (server weather.py): applied by the separate beamngEarth_weather extension
    local w = rawget(_G, 'beamngEarth_weather')
    if w and w.onWeather then w.onWeather(msg) end
  elseif t == 'audio_state' then
    require('beamngEarth/liveaudio').onAudioState(msg) -- live weather sounds (server liveaudio.py): the synth's state
  elseif t == 'wet_packs' then
    terrain.setWetReady(msg.ready, msg.snow)     -- (the packs now on disk: the wanted looks from the next swap)
  elseif t == 'roadpatch' then
    -- the local road state (server roadstate.py, BNE_ROAD_STATE=local only): loaded with the first one
    if st.roadPatch and msg.v == 1 then
      M._startRoadState()
      M._roadstate.onPatch(msg)
    end
  elseif t == 'snowstate' then
    -- winter grip (server snow.py, BNE_WINTER only): winter.lua loads with the first one (nothing of it runs before)
    M._winter = M._winter or require('beamngEarth/winter')
    M._winter.onState(msg)
    seasonlook.setSnowState(msg) -- (the bare trees' frost, baretrees.lua)
  elseif t == 'gravity' then
    -- real gravity at the player (server gravity.py): applied by beamngEarth_weather's setGravity path
    local w = rawget(_G, 'beamngEarth_weather')
    if w and w.onGravity then w.onGravity(msg) end
  elseif t == 'server_list' then
    -- the BeamNG.Earth servers for the tab in BeamMP's server browser (serverlist.lua)
    local sl = rawget(_G, 'beamngEarth_serverlist')
    if sl and sl.onList then sl.onList(msg) end
  elseif t == 'snow' then
    seasonlook.setSnow(msg.snow) -- another snow state live (server snow_mode)
  elseif t == 'block_base' then
    -- detail mode: a block's base photo rendered again with its NAIP tiles (server base_refresh): the block
    -- in use takes it now, a ready one not committed yet takes it at its commit
    if nearVisual == 'detail' and msg.anchorId == st.anchorId and type(msg.base) == 'string' then
      local b, tp = st.block, st.terrainPending
      if b and b.cx == msg.cx and b.cy == msg.cy and FS:fileExists(msg.base) then
        -- (a new base photo rebuilds every terrain material the next frame, as a block swap does: 55-140 ms, on
        -- Windows twice that. At speed the next block replaces this one in seconds, so the refresh waits until the
        -- car slows: M.applyBaseLater)
        -- (only a photo replacing another: a block taken without one (the level's flat brown base, its photo not
        -- ready at speed) takes its first at once; deferred, the ground stayed brown until the car slowed down)
        local pl, shown = st.player, terrain.base()
        -- A cold teleport can have a slope-coloured ground stand-in before its first aerial.
        if pl and (pl.speed or 0) > M.BASE_LATER_MS and not st.photoMissing and shown and not shown:match('_base_g%d+%.') then
          M._baseLater = { anchorId = msg.anchorId, cx = msg.cx, cy = msg.cy, base = msg.base, size = tonumber(msg.baseSize) }
        else
          M._baseLater = nil
          if terrain.setBase(msg.base, tonumber(msg.baseSize)) then
            M._blockPhotoInstalled(msg.base)
            if M._rim then M._rimCall('onPhoto', msg.base) end
            st.baseRefreshes = (st.baseRefreshes or 0) + 1
          end
        end
      end
      if tp and tp.msg and tp.msg.cx == msg.cx and tp.msg.cy == msg.cy then tp.msg.base, tp.msg.baseSize = msg.base, msg.baseSize end
    end
  elseif t == 'deck_spans' then
    -- the bridges round the car (server deckspans.py): the deck guard slows the car before one whose tile is late
    M._deckguard.onSpans(st.deck, msg, st.anchorId)
  elseif t == 'ground_ahead' then
    -- the highest ground near the player's path (server groundahead.py): the altitude rule (follow.lua)
    if tonumber(msg.z) then st.groundAhead = { anchorId = msg.anchorId, z = tonumber(msg.z), at = st.clock } end
  elseif t == 'veg_tile' then
    -- trees, bushes and rocks of a tile (server vegetation.py, --trees on): Forest items (trees.lua)
    local data = trees.onTile(msg, st.anchorId, st.anchor)
    if data then ambience.onTile(msg.anchorId, msg.key, data) end
  elseif t == 'veg_drop' then
    trees.onDrop(msg)
    ambience.onDrop(msg.anchorId, msg.key)
  elseif t == 'turbines_tile' then
    require('beamngEarth/turbinestream').onTile(msg, st.anchor, st.sessionId)
  elseif t == 'turbines_drop' then
    require('beamngEarth/turbinestream').onDrop(msg)
  elseif t == 'plants_tile' then             -- power plants (plantstream.lua; server powerplants.py)
    if M.powerPlantsOn() then M._plantstream().onTile(msg, st.anchor, st.sessionId) end
  elseif t == 'plants_drop' then
    M._plantstream().onDrop(msg)
  elseif t == 'plants_result' then           -- the map's power plant layer (settings.uiPlants)
    if msg.id then
      M._plantResults = M._plantResults or {}
      M._plantResults[msg.id] = { items = msg.items or {}, error = msg.error }
    end
  elseif t == 'map_extras_result' then       -- the 2D map's places and city border (settings.uiMapExtras), the minimap's names
    -- (the answer to the layer's newest ask only: nobody takes an older one)
    if msg.id and M._mapExtrasAsked and msg.what and M._mapExtrasAsked[msg.what] == msg.id then
      M._mapExtras = M._mapExtras or {}
      M._mapExtras[msg.id] = { rows = msg.rows, name = msg.name, kind = msg.kind, rings = msg.rings,
        partial = msg.partial, error = msg.error }
    end
  elseif t == 'bldfar_tile' then
    -- far buildings (server buildings.far_tile, --buildings on): render-only, roads.lua
    roads.onFarTile(msg, st.anchorId)
  elseif t == 'bldfar_drop' then
    roads.onFarDrop(msg)
  elseif t == 'bldsky_tile' then
    -- the skyline past the far buildings (server buildings.skyline_tile): render-only, roads.lua
    roads.onFarTile(msg, st.anchorId, true)
  elseif t == 'bldsky_drop' then
    roads.onFarDrop(msg, true)
  elseif t == 'brfar_tile' then
    -- the bridges past the road tiles (server buildings.far_bridge_tile): render-only, roads.lua
    roads.onFarTile(msg, st.anchorId, 'B')
  elseif t == 'brfar_drop' then
    roads.onFarDrop(msg, 'B')
  elseif t == 'bldpack_tile' then
    -- the far buildings of a whole skyline square past the road geotiles' far tiles (server buildings.PACK_*): roads.lua
    roads.onFarTile(msg, st.anchorId, 'P')
  elseif t == 'bldpack_drop' then
    roads.onFarDrop(msg, 'P')
  elseif t == 'bldhz_tile' then
    -- the horizon ring's tall buildings past the skyline (server bldhz.py), a piece per skyline square: roads.lua
    roads.onFarTile(msg, st.anchorId, 'H')
  elseif t == 'bldhz_drop' then
    roads.onFarDrop(msg, 'H')
  elseif t == 'where_result' then
    statusbar.onResult(msg)
  elseif t == 'map_labels_result' then       -- the 3D map's labels (map3d.lua; server maplabels.py)
    local m3 = rawget(_G, 'beamngEarth_map3d')
    if m3 and m3.onMapLabels then m3.onMapLabels(msg) end
  elseif t == 'places_result' then           -- the modding API's places (api.lua; server places.py)
    local api = rawget(_G, 'beamngEarth_api')
    if api and api._onPlaces then api._onPlaces(msg) end
  elseif t == 'towns_result' then            -- the modding API's towns (api.lua; server placenames.py)
    local api = rawget(_G, 'beamngEarth_api')
    if api and api._onTowns then api._onTowns(msg) end
  elseif t == 'place_details_result' then    -- the modding API's place details (api.lua; server placedetails.py)
    local api = rawget(_G, 'beamngEarth_api')
    if api and api._onPlaceDetails then api._onPlaceDetails(msg) end
  elseif t == 'place_photos_result' then     -- the modding API's place photos (api.lua; server placephotos.py)
    local api = rawget(_G, 'beamngEarth_api')
    if api and api._onPlacePhotos then api._onPlacePhotos(msg) end
  elseif t == 'ground_result' then           -- the land's heights past the block (ground.lua; server earthd ground)
    local gm = package.loaded['beamngEarth/ground']
    if gm and gm.onResult then gm.onResult(msg) end
  elseif t == 'place_previews_ready' then      -- the level select's place pictures are there (levelinfo.lua)
    pcall(places.syncLevel)
  elseif t == 'random_place_result' then
    local r = st.randomStart
    if r and msg.id == r.id then
      st.randomStart = nil
      local lat, lon = tonumber(msg.lat), tonumber(msg.lon)
      if lat and lon and not st.anchor then teleportTo(lat, lon, msg.name, 'start')
      elseif not st.anchor then defaultStart() end
    end
  elseif t == 'route_result' then
    -- (legs and steps too: gps.lua reads them for the API's gpsRoute().legs / .steps; GitHub #1259)
    if msg.id then M._answers.route[msg.id] = { points = msg.points or {}, dist = msg.dist, dur = msg.dur, error = msg.error,
      elev = msg.elev, legs = msg.legs, steps = msg.steps, avoided = msg.avoided, retryAt = msg.retryAt,
      slack = msg.slack } end
  elseif t == 'route_download' then
    -- the planned route's corridor prefetch (server routeahead.py): total/done tile+cell count, shown on the map
    gps.onRouteDownload(msg)
  elseif t == 'stations_result' then         -- the station finder's answer (finder.lua: Nearest, the prompt, the map)
    local f = rawget(_G, 'beamngEarth_finder')
    if f and f.onStations then f.onStations(msg) end
  elseif t == 'air_traffic_result' then      -- the live air traffic's aircraft (airtraffic.lua; server airtraffic.py)
    local at = rawget(_G, 'beamngEarth_airtraffic')
    if at and at.onResult then at.onResult(msg) end
  elseif t == 'bus_lines_result' then       -- the bus lines near the player (busline.lua)
    local b = rawget(_G, 'beamngEarth_busline')
    if b and b.onLines then b.onLines(msg) end
  elseif t == 'geocode_result' then
    if msg.id then M._answers.geocode[msg.id] = { results = msg.results or {}, error = msg.error, text = msg.text } end
  elseif t == 'areas' then
    -- the saved areas downloaded ahead (server areas.py): the list and progress; result answers an area_add / area_cmd
    M._areas = msg
    M.fastAreaPause(msg.fast)
    if type(msg.result) == 'table' and msg.result.id then M._areaResults = { [msg.result.id] = msg.result } end
  elseif t == 'area_plan_result' then
    if msg.id then M._areaPlans = { [msg.id] = msg } end
  elseif t == 'debug_map_result' then
    if msg.id then M._debugMapResults = { [msg.id] = msg } end
  elseif t == 'cache_map_result' then
    -- the map's cache view: a grid of levels for the asked box (EarthMap.vue polls takeCacheMap)
    if msg.id then M._cacheMapResults = { [msg.id] = msg } end
  elseif t == 'map_tiles_ready' then
    -- a world map tile file is written (settings.mapTiles: the map polls every 250 ms while it misses tiles)
  elseif t == 'traffic_tile' or t == 'traffic_drop' or t == 'traffic_far_tile' or t == 'traffic_far_drop' then
    M._trafficvisuals.onMessage(msg)
  elseif t == 'navgraph' then
    -- the AI road graph around the player (server navgraph.py, --traffic on): map.reset (navgraph.lua)
    navgraph.onMessage(msg, st.anchorId)
  elseif t == 'sea' then
    -- the sea's water tiles near the player (server seatiles.py, --sea on): sea.lua
    -- (one queued from a replaced connection, e.g. across the menu, is dropped: its _disconnected took that water
    -- away, and the new connection's server sends its own set; both servers can use the same anchor id)
    if net.isCurrent(msg) then sea.onMessage(msg) end
  elseif t == 'sea_ice' then
    -- the lake tiles of the last 'sea' that are frozen whole (server seaice.py)
    if net.isCurrent(msg) then sea.onIce(msg) end
  elseif t == 'addons' or t == 'addon_detail' or t == 'addon_status' or t == 'addon_apply' or t == 'addon_added' then
    M._addons.onMessage(msg)          -- the Add-ons page (addons.lua; server addons.py)
  elseif t == 'credits' then
    -- the sources around the player (server credits.py): msg.near, msg.far, drawn by credits.lua
    credits.onMessage(msg)
  elseif t == 'update' then
    -- a newer version on GitHub (server updates.py): said once a session in game, and on the settings page
    -- (not one decoded on a replaced transport: that app's checked offer is not this connection's; an older app
    -- downloads its own latest whatever version the notice shows, Codex r1 P1 on #1484)
    if type(msg.latest) == 'string' and net.isCurrent(msg) then
      local was = updateInfo
      updateInfo = { current = tostring(msg.current or ''), latest = msg.latest, url = tostring(msg.url or ''),
        dev = msg.dev == true, checkedDownload = msg.checkedDownload == true }
      -- (the release changed under "Update now": the server offers the new one; the notice keeps saying why)
      if was and was.latest ~= msg.latest and was.status and was.status.offerChanged then
        updateInfo.status = was.status
      end
    end
  elseif t == 'update_status' then
    -- the "Update now" download (server selfupdate.py): progress, ready, error; shown in the update notice
    if updateInfo and net.isCurrent(msg) and msg.offerVersion == updateInfo.latest then
      updateInfo.status = { state = tostring(msg.state or ''), text = tostring(msg.text or ''),
        offerChanged = msg.reason == 'offer_changed', done = tonumber(msg.done) or 0, total = tonumber(msg.total) or 0 }
      if msg.state == 'ready' or msg.state == 'error' then updateHidden = false end
    end
  elseif t == 'app_paths' then
    -- the settings page's "Cache folder" and "BeamMP launcher": the paths now, and the answer to the last choice
    local r = type(msg.result) == 'table' and msg.result or nil
    if r then appPathAnswers = appPathAnswers + 1 end
    appPaths = { cacheDir = tostring(msg.cacheDir or ''), cacheNext = tostring(msg.cacheNext or ''),
      beammp = tostring(msg.beammp or ''), answers = appPathAnswers,
      result = r and { what = tostring(r.what or ''), ok = r.ok == true, text = tostring(r.text or '') }
        or (appPaths and appPaths.result) }
  elseif t == 'report_status' or t == 'report_context_done' then
    -- the in-game reports' sends and the server's part of a report (report.lua, reportsend.lua; server reportsend.py)
    local rep = rawget(_G, 'beamngEarth_report')
    if rep and rep.onServerMessage then rep.onServerMessage(msg) end
  elseif t == 'server_restart' then
    -- the server's answer to the settings page's "Restart world server" (srvrestart.lua; server srvrestart.py)
    M._srvrestart.answer(M._restart, st.clock, msg.ok == true, msg.error)
    if msg.ok ~= true then log('W', 'beamngEarth', 'world server restart refused: ' .. tostring(msg.error)) end
  elseif t == 'memory' then
    -- the world server's memory and its limit (server memwatch.status): the settings page's line
    M._memoryInfo = { usedMB = tonumber(msg.usedMB) or 0, limitMB = tonumber(msg.limitMB) or 0,
      effMB = tonumber(msg.effMB) or 0, autoMB = tonumber(msg.autoMB) or 0, setting = tonumber(msg.setting) or 0,
      tier = tostring(msg.tier or ''), processes = tonumber(msg.processes) or 0, peakMB = tonumber(msg.peakMB) or 0,
      restart = msg.restart == true, tooLow = msg.tooLow == true }
  elseif t == 'cache' then
    -- the download cache (server cache.py): its usage for the settings page; clearedBytes answers a clear
    local prev = cacheInfo
    cacheInfo = { usedBytes = tonumber(msg.usedBytes) or 0, capBytes = tonumber(msg.capBytes) or 0,
      files = tonumber(msg.files) or 0, ready = msg.ready == true, managed = msg.managed ~= false,
      clearedBytes = prev and prev.clearedBytes, clears = cacheClears, pinnedBytes = tonumber(msg.pinnedBytes) }
    if msg.clearedBytes ~= nil then
      cacheClears = cacheClears + 1
      cacheInfo.clearedBytes, cacheInfo.clears = tonumber(msg.clearedBytes) or 0, cacheClears
    end
  end
end

------------------------------------------------------------------------------------------
-- per frame

-- The screen's height in pixels (GFXDevice.getVideoMode, looked up every 2 s): the server's screen-space LOD.
local screenH, screenAt = nil, -math.huge
local function screenHeight()
  local t = os.clock()
  if t - screenAt > 2 then
    screenAt = t
    local ok, vm = pcall(function() return GFXDevice.getVideoMode() end)
    screenH = ok and type(vm) == 'table' and tonumber(vm.height) or screenH
  end
  return screenH
end

-- The rendering camera (core_camera, core/camera.lua:1927-1937: getPositionXYZ, getForwardXYZ,
-- getFovDeg), for the server's view-angle priority and the off-screen swap test, and the screen's height (h)
-- for its screen-space LOD. nil if unavailable.
local function cameraState()
  local cam = rawget(_G, 'core_camera')
  if not cam or not cam.getPositionXYZ then return nil end
  local ok, x, y, z = pcall(cam.getPositionXYZ)
  if not ok or type(x) ~= 'number' then return nil end
  local okF, fx, fy, fz = pcall(cam.getForwardXYZ)
  if not okF or type(fx) ~= 'number' then return nil end
  local okV, fov = pcall(cam.getFovDeg)
  local out = { x = x, y = y, z = z, fx = fx, fy = fy, fz = fz, fovDeg = (okV and type(fov) == 'number') and fov or 60,
    h = screenHeight() }
  -- the 3D map (map3d.lua): what the view is about is the orbit's target on the ground, up to kilometres ahead of the
  -- camera; the server centres the far field and the tiles round it there (camera_away: tx / ty), the camera's own
  -- position still decides what is near the eye
  local m3 = rawget(_G, 'beamngEarth_map3d')
  if m3 and m3.isActive and m3.isActive() then
    local g = cam.getGlobalCameras and cam.getGlobalCameras()[m3.CAMERA]
    if g and g.target then out.tx, out.ty, out.tz = g.target.x, g.target.y, g.target.z end
  end
  return out
end

-- The camera's {x, y} when it is more than VIEW_AWAY_M from the car (a free camera, a far chase camera): what is drawn
-- follows it (trees here; the server's far field, tree and far building tiles from the pose's cam), what the car drives
-- on stays round the car. nil otherwise.
M.VIEW_AWAY_M = 50
function M.viewAway()
  local c, p = st.cam, st.player
  if not c or not p or not c.x or not p.x then return nil end
  local cx, cy = c.tx or c.x, c.ty or c.y       -- (the 3D map's target first)
  local dx, dy = cx - p.x, cy - p.y
  if dx * dx + dy * dy <= M.VIEW_AWAY_M * M.VIEW_AWAY_M then return nil end
  return { x = cx, y = cy }
end

local function updatePlayer(dt)
  st.player = nil
  st.cam = cameraState()
  local veh = getPlayerVehicle(0)
  if not st.anchor then return end
  if not veh then
    -- no car at all (a BeamMP server is joined without one, a free camera after the car was removed): the world
    -- follows the camera, standing still (poses, terrain, rebases; nothing moves a vehicle); a teleport's target
    -- while the camera is on its way there (heldCamera)
    local c = M.heldCamera(st.cam)
    if not c then return end
    local lat, lon = st.anchor:worldToGeodetic(c.x, c.y, c.z)
    st.player = { x = c.x, y = c.y, z = c.z, vx = 0, vy = 0, vz = 0, lat = lat, lon = lon, dist = hypot(c.x, c.y),
      speed = 0, camera = true }
    st.slowFor = st.slowFor + dt
    return
  end
  if st.viewFrame then
    -- (a view frame: the car is in its own frame, hidden; the player is the 3D map's target on the ground)
    local c = st.cam
    if not c then return end
    local x, y = c.tx or c.x, c.ty or c.y
    local lat, lon = st.anchor:worldToGeodetic(x, y, 0)
    st.player = { x = x, y = y, z = 0, vx = 0, vy = 0, vz = 0, lat = lat, lon = lon, dist = hypot(x, y), speed = 0,
      camera = true }
    return
  end
  st.camAt = nil              -- (a car now: the player is the car)
  local p = veh:getPosition()
  local v = veh:getVelocity()
  local lat, lon = st.anchor:worldToGeodetic(p.x, p.y, p.z)
  st.player = { x = p.x, y = p.y, z = p.z, vx = v.x, vy = v.y, vz = v.z, lat = lat, lon = lon, dist = hypot(p.x, p.y),
    speed = v:length(), vehicleId = veh:getID() }
  st.slowFor = st.player.speed < SLOW_SPEED and (st.slowFor + dt) or 0
end

-- Drop hold (drophold.lua): a car dropped far off the block (the game's drop-at-camera) is held at rest where it was
-- dropped until the block that follows it is committed and has ground under it.
local dropHold = drophold.new()
local dropHoldFailed = false
M.dropHoldState = function() return dropHold end      -- (tests, tools)

-- Whether the ground where the player is has loaded (the status bar's "Loading the ground" is over: loadLine's
-- placed): Go waits for it (places.cannotGo; the user, 2026-10-28: "double check that it waits for the ground to load
-- before allowing teleport. gray out the button"). Never for good: a teleport whose ground failed and waits to be
-- asked again (teleportRetry) lets another place be asked, and one the server has not answered in GO_WAIT_MAX_S too.
M.GO_WAIT_MAX_S = 120
-- Changes whenever the collidable ground may have: a block installed or a collision rebuild (new road tiles, decks,
-- buildings). gps.lua sets its route line's heights again then.
function M.groundSerial() return (st.blockLoads or 0) + roads.reloads() end

function M.groundReady()
  if st.teleportRetry then return true end
  local p = st.pending
  if p and (p.purpose == 'teleport' or p.purpose == 'resync') then
    return st.clock - (p.sentAt or st.clock) > M.GO_WAIT_MAX_S
  end
  -- (no ground yet and nothing on its way: the first place's terrain failed to import, commitTeleport; another may be
  -- asked, else Go stayed greyed until the level was loaded again)
  if not st.anchor then return p == nil and st.randomStart == nil end
  return st.placeFrames == nil and not dropHold.active
end

-- The game's own pause (simTimeAuthority, what the pause key does): holding the car by setting its position every frame
-- strained it (its damage rose 0 -> 93k in 7 s of holding, the user 2026-10-18: "the hold seems to damage my car",
-- "can you use the actual pause system"). Resumed only if the hold paused it; the player resuming it ends the hold.
-- (in a BeamMP session: our own car held, not every car on the screen: simhold.lua)
local simhold = require('beamngEarth/simhold')
local function simPause(on) simhold.pause(on) end
local function simPaused() return simhold.paused() end

local function setCarAt(veh, x, y, z)
  -- the cluster moves by the reference node: set it where it is relative to the vehicle's position, at the target
  local ref = veh:getRefNodeId()
  local rel = veh:getNodePosition(ref)
  veh:setClusterPosRelRot(ref, x + rel.x, y + rel.y, z + rel.z, 0, 0, 0, 1)
  veh:applyClusterVelocityScaleAdd(ref, 0, 0, 0, 0)
end

local function endHold(h)
  if h.pausedByUs and simPaused() then simPause(false) end
  h.pausedByUs = nil
  roads.setHold(false)
end

local function updateDropHold(dt)
  if st.viewFrame then return end       -- (the 3D map's view frame: the car is not where the player is)
  local pl = st.player
  local veh = getPlayerVehicle(0)
  if not pl or not veh then return end
  local box = nil
  if st.block then
    local b = st.dropBox or {}
    st.dropBox = b
    b[1], b[2], b[3], b[4] = lattice.groundBox(st.block.cx, st.block.cy)
    box = b
  end
  local h = dropHold
  if h.active and h.last and h.last.anchorId ~= st.anchorId then drophold.moved(h, pl.x, pl.y, pl.z) end
  roads.setHold(h.active)
  local busy = st.placeFrames ~= nil or st.floorZ ~= nil
  -- (no server: no road tiles will come, nothing to wait for)
  local nearReady = function(x, y) return not net.isConnected() or roads.readyAround(st.anchorId, x, y, drophold.NEAR_M) end
  if not st.paused and drophold.observe(h, pl.x, pl.y, pl.z, pl.speed, dt, st.anchorId, box, busy, nearReady) == 'start' then
    log('I', 'beamngEarth', string.format('drop hold: the car is %.0f m from the block; paused until its ground, bridges ' ..
      'and buildings load', box and math.max(box[1] - pl.x, pl.x - box[3], box[2] - pl.y, pl.y - box[4], 0) or -1))
    loadprogress.start(st.clock)    -- a jump the mod did not make (F7, the world editor): the bar says "Loading" too
    if not simPaused() then
      simPause(true)
      h.pausedByUs = true
    end
  end
  roads.setHold(h.active)
  if not h.active then return end
  if h.pausedByUs and not simPaused() then         -- the player resumed: their call
    drophold.cancel(h)
    h.pausedByUs = nil
    roads.setHold(false)
    log('I', 'beamngEarth', 'drop hold: resumed by the player')
    return
  end
  local gz = nil
  if box and drophold.inside(box, h.x, h.y, drophold.EDGE_MARGIN) then
    local ray = rawget(_G, 'castRayStatic')
    if ray then
      -- what is under the drop point first (a drop under a bridge: the road below, not the deck); nothing (the drop
      -- point under the ground): from high above, the top surface
      for _, up in ipairs({ 2.5, 600 }) do
        local from = vec3(h.x, h.y, h.z + up)
        local d = ray(from, vec3(0, 0, -1), 3000)
        if d and d < 3000 then gz = from.z - d; break end
      end
    end
  end
  local serial = st.block and (st.block.cx .. ',' .. st.block.cy .. ',' .. tostring(st.followCount)) or nil
  local building = (st.terrainPending ~= nil or (st.pending ~= nil and not st.pending.ready)) and net.isConnected()
  local near = nearReady(h.x, h.y)
  local act, z = drophold.step(h, st.clock, box, serial, gz, building, near)
  if act == nil then return end
  if act == 'place' then
    if simhold.carHeld() then simPause(false) end     -- (BeamMP: the car active again before it is placed)
    setCarAt(veh, h.x, h.y, z)
    log('I', 'beamngEarth', string.format('drop hold: set on the ground at %.1f', z))
  elseif act == 'timeout' then
    log('W', 'beamngEarth', 'drop hold: no ground after ' .. drophold.MAX_S .. ' s, resumed')
  else
    log('I', 'beamngEarth', 'drop hold: ground loaded, resumed')
  end
  endHold(h)
end

-- An error in it never breaks the frame: off for the session, said once (onUpdate).
function M._dropHoldOff(err)
  dropHoldFailed = true
  drophold.cancel(dropHold)
  endHold(dropHold)
  log('E', 'beamngEarth', 'drop hold turned off: ' .. tostring(err))
end

local function updateSky(dt)
  st.skyTimer = st.skyTimer + dt
  if st.skyTimer < SKY_INTERVAL or not st.player then return end
  st.skyTimer = 0
  local lat, lon = st.player.lat, st.player.lon
  if core_celestial and core_celestial.setLocation then
    core_celestial.setLocation(lat, lon) -- core/celestial.lua:762, writes TimeOfDay.latitude/longitude
  else
    local names = scenetree.findClassObjects('TimeOfDay')
    local tod = names and names[1] and scenetree.findObject(names[1])
    if tod then tod.latitude, tod.longitude = lat, lon end
  end
end

-- Does the connected server know our anchor? After a server restart the committed anchor's id is
-- the old session's, and the new server numbers its own anchors from 1 again: until the resync
-- commits, a pose / prepare_terrain naming it would name one of the new server's anchors (its resync
-- anchor 1 is the usual one), which it would switch to and stream tiles for that the far field files
-- under the old session.
local function anchorKnown()
  return st.anchorId ~= nil and st.anchorSession == st.sessionId
end

-- the car's place for "Where you left off" (places.notePosition): force at level end and game close
local function notePlayerPos(force)
  local pl = st.player
  if pl and pl.lat and pl.lon and st.anchorId and not st.pending and not st.viewFrame then
    pcall(places.notePosition, pl.lat, pl.lon, st.clock, force, M.carHeading(pl.x, pl.y))
  end
end

-- Bounded recovery of a request unanswered for TERRAIN_LATE_MAX_S: sent again once (a new id; an answer or error to
-- either is taken), at most one such re-send per TERRAIN_RESEND_GAP_S. The server joins the same build, or answers a
-- provisional block at once; a request lost on the way gets built. (A per-request heartbeat would tell a hang from a
-- CPU-bound build: a protocol change, not made here.)
M.TERRAIN_RESEND_GAP_S = 60
function M._resendLateTerrain()   -- (a field: the main chunk is at LuaJIT's 200 locals)
  local tp = st.terrainPending
  if not tp or tp.ready or tp.prevId or not tp.sentAt or st.clock - tp.sentAt <= M.TERRAIN_LATE_MAX_S then return end
  if st.clock < (st.terrainResendAt or -math.huge) or tp.anchorId ~= st.anchorId or not net.isConnected() then return end
  local id = nextId()
  tp.prevId, tp.requestId = tp.requestId, id
  st.terrainResendAt = st.clock + M.TERRAIN_RESEND_GAP_S
  net.send({ type = 'prepare_terrain', requestId = id, anchorId = tp.anchorId, cx = tp.cx, cy = tp.cy })
  log('W', 'beamngEarth', string.format('terrain request (%d, %d) unanswered for %.0f s: sent again', tp.cx, tp.cy,
    st.clock - tp.sentAt))
end

local function updateWorld(dt)
  if (st.pending and (st.pending.purpose == 'teleport' or st.pending.importAt)) or st.teleportRetry then
    if M._anchorload.expired(st.pending, st.teleportRetry, st.clock) then
      M.failAnchorLoad('timeout', 'first ground deadline exceeded')
    elseif st.pending and st.pending.importAt and st.clock >= st.pending.importAt then
      M.tryPreparedAnchor(st.pending)
    end
  end
  if st.floorZ and not st.placeFrames then M.floorCheck() end
  if st.deckWait and not st.placeFrames then M.deckCheck() end
  if st.placedAt and not st.placeFrames then M.fallGuard() end
  if st.placeFrames then
    st.placeFrames = st.placeFrames - 1
    if st.placeFrames <= 0 then
      st.placeFrames = nil
      placePlayer(st.placeZ)
    end
    return -- no rebase decisions while the player is being placed
  end
  -- a teleport whose first block failed (anchor_error), asked again (before the player test: there is
  -- none before the first anchor)
  local retry = st.teleportRetry
  if retry and not st.pending and st.clock >= retry.at and net.isConnected() then
    st.teleportRetry = nil
    if requestAnchor(retry.lat, retry.lon, 'teleport', retry.cx, retry.cy, retry.place) then
      st.pending.retries, st.pending.firstAt = retry.n, retry.firstAt
      -- ("Where you left off": the heading goes with the retry, Codex on aa16d9c9)
      local hf = st.headingFor
      if hf and retry.requestId ~= nil and hf.requestId == retry.requestId then hf.requestId = st.pending.requestId end
    end
  end

  local pl = st.player
  if not pl then return end
  notePlayerPos(false)          -- (every places.POS_EVERY_S at most, once moved POS_MOVE_M)
  M._resendLateTerrain()        -- (a terrain request unanswered for TERRAIN_LATE_MAX_S: once)

  st.poseTimer = st.poseTimer + dt
  -- no pose before the resync with a restarted server commits (anchorKnown; hello named the
  -- session folders meanwhile)
  -- nor between a rebase's two phases (st.rebasing): the car is already in the new frame while st.anchorId is still the
  -- old one, and the server, reading that position in the old frame, dropped every road tile around the car at each
  -- rebase (2026-10-17, 100 mph on the salt flats: 42 road tiles -> 0 at the rebase)
  if st.poseTimer >= POSE_INTERVAL and net.isReady() and anchorKnown() and not st.rebasing then
    st.poseTimer = 0
    local c = st.cam
    local fMean, fMax = gov:frameWindow()     -- (the frames since the last pose: the server's CPU share follows them)
    -- held: previous anchors of this server's session only (the far field's older sessions' anchor
    -- ids are another server's); sessions: every session folder in use
    net.send({ type = 'pose', anchorId = st.anchorId, x = pl.x, y = pl.y, z = pl.z, vx = pl.vx, vy = pl.vy,
      lat = pl.lat, lon = pl.lon, speed = pl.speed, follow = not st.followHeld and not st.viewFrame,
      view = st.viewFrame and true or nil,       -- (the 3D map's view frame: server Conn.map_view)
      map = (rawget(_G, 'beamngEarth_map3d') and beamngEarth_map3d.isActive()) and true or nil,   -- (Conn.map_open)
      held = (farfield.session() == st.sessionId) and farfield.heldAnchors() or {},
      sessions = M._terrainFiles.sessions(roads.allHeldSessions()),
      skinReceipts = roads._skinReceipts and roads.skinReceipts(st.anchorId),
      slotsGone = slotsGoneNow(), -- pooled shape slots let go (server/matslots.py)
      foci = poseFoci(),          -- other vehicles' collision islands (collisionfoci.lua; earthd parse_foci)
      -- the edge guard holds the car for its ground: the server takes every core meanwhile (earthd hold_boost)
      -- (and while the deck guard holds the car, or has it at rest, before a bridge whose road tile is late: that tile
      -- built first, deckWait)
      guardHold = (st.guard.mode == 'hold' or M._deckguard.waiting(st.deck)) or nil,
      deckWait = M._deckguard.waitKeys(st.deck),
      frameMs = fMean and math.floor(fMean * 10 + 0.5) / 10 or nil,
      frameMaxMs = fMax and math.floor(fMax * 10 + 0.5) / 10 or nil,
      cam = c and { x = c.x, y = c.y, z = c.z, fx = c.fx, fy = c.fy, fz = c.fz, fovDeg = c.fovDeg, h = c.h } or nil })
    -- far tiles a swap named that never came: asked for again (farfield.groupReady; earthd Connection.far_missing)
    if farfield.takeMissing and farfield.session() == st.sessionId then
      local miss = farfield.takeMissing()
      if miss then net.send({ type = 'far_missing', anchorId = farfield.anchorId(), keys = miss }) end
    end
  end

  -- a resync the server could not build (anchor_error: offline, never visited) is asked again
  if st.resync and not st.pending and st.sessionId and st.clock >= st.retryAt and not st.releaseHold then
    requestAnchor(st.anchor.lat, st.anchor.lon, 'resync', resyncHint())
  end

  -- origin rebase first: when it commits, the terrain-follow state belongs to the old frame
  local p = st.pending
  if p and p.ready and (p.purpose == 'view' or p.purpose == 'carback') then
    if gov:requestHeavy() then
      st.pending = nil
      commitAnchor(p.msg, p.purpose)
    end
    return
  end
  if st.viewFrame then return end       -- (the car's terrain-follow and rebases wait for its own frame: carback)
  local staleDist, edgeDist
  if p and p.ready and (p.purpose == 'rebase' or p.purpose == 'resync') then
    p.anchorObj = p.anchorObj or geodesy.newAnchor(p.msg.lat, p.msg.lon)
    p.xf = p.xf or st.anchor:worldTransformTo(p.anchorObj, pl.x, pl.y, pl.z)
    local nx, ny = p.xf:apply(pl.x, pl.y, pl.z)
    local tr = p.msg.terrain or {}
    staleDist = follow.cheb(nx, ny, tr.cx or 0, tr.cy or 0)
    -- M4 stale-anchor rule: how far inside the prepared terrain's collidable area the player is
    local x0, y0, x1, y1 = lattice.groundBox(tr.cx or 0, tr.cy or 0)
    edgeDist = math.min(nx - x0, x1 - nx, ny - y0, y1 - ny)
  end
  local action = rebase.decide(pl.dist, p, staleDist, st.clock, st.retryAt, edgeDist)
  -- (the 3D map open, map3d.lua: the origin follows the view, not the car: no rebase to the car; and the map's own
  -- rebases commit with the car paused and far from them (nothing has to drive meanwhile) - the car's rebase, and the
  -- resync's "the car is off its prepared terrain" re-ask, undid the map's at once and the view a continent away stayed
  -- under the old origin's curve, black, 2026-11-07)
  local m3 = rawget(_G, 'beamngEarth_map3d')
  local mapOpen = m3 and m3.isActive and m3.isActive()
  if p and p.ready and p.purpose == 'resync' then
    -- the player may have driven off the terrain the server prepared meanwhile: ask again
    if staleDist > rebase.STALE_DIST and not mapOpen then
      action = nil
      -- at most one re-request per RETRY_S: if the server can't centre the block where we ask,
      -- re-asking every frame turns into a request storm
      if st.clock >= st.retryAt then
        st.retryAt = st.clock + rebase.RETRY_S
        requestAnchor(st.anchor.lat, st.anchor.lon, 'resync', resyncHint())
      end
    else
      action = 'resync'
    end
  end
  local minimized = windowMinimized()
  if minimized ~= (st.wasMinimized or false) then
    st.wasMinimized = minimized
    log('I', 'beamngEarth', minimized and 'window minimized: terrain moves wait' or 'window restored: terrain moves resume')
  end
  if minimized then return end
  M.applyBaseLater()
  local dr = st.deferredRefresh
  if dr then
    st.deferredRefresh = nil
    if dr.anchorId == st.anchorId and st.block and dr.cx == st.block.cx and dr.cy == st.block.cy then
      commitTerrain(dr)
    end
  end
  if mapOpen and (action == 'prefetch' or action == 'resend') then action = nil end
  if (action == 'commit' or action == 'resync') and st.paused and not mapOpen then
    -- vehicles move only with physics running. A guard pause gives way to it: updateGuard lets go this frame, the commit
    -- runs in the first unpaused frame (urgent) and the guard pauses nothing before it (Codex stallfix #12: let go, the
    -- edge rule paused the car again the next frame while the commit waited for a heavy slot, declined while paused...)
    if st.guard.pausedByUs then st.guard.yieldWanted = p end
    action = nil
  end
  if action == 'prefetch' then
    if net.isConnected() then
      local aLat, aLon, cx, cy = M._rebaseRequest(pl)
      requestAnchor(aLat, aLon, 'rebase', cx, cy)
    end
  elseif action == 'commit' or action == 'resync' then
    -- a heavy op: it runs once the governor has ramped streaming down (asked again every frame);
    -- terrain-follow waits meanwhile, its state belongs to the frame that is about to change
    -- (urgent when the guard let go of its pause for it, or holds our car in BeamMP: the car waits at the edge for it)
    local g = st.guard
    if gov:requestHeavy(g.yieldTo == p or g.pausedByUs == true) then
      st.pending = nil
      commitAnchor(p.msg, p.purpose)
    end
    return
  elseif action == 'discard' then
    if not rebase.discarded(p) then st.pending = nil end -- the next frame prefetches at the player's position
  elseif action == 'resend' then
    M._resendLateRebase(pl)
  end

  -- an unstable car (NaN position or speed, the frames before the game resets it): no block asked for from it (the
  -- server refused "cx is not finite", a Steam Deck test drive 2026-10-23)
  local function finite(v) return type(v) == 'number' and v == v and v > -math.huge and v < math.huge end
  if not (finite(pl.x) and finite(pl.y) and finite(pl.vx or 0) and finite(pl.vy or 0)) then return end
  -- terrain-follow, unless the altitude rule holds the block (high above the ground)
  local ga = st.groundAhead
  local gz = ga and ga.anchorId == st.anchorId and st.clock - ga.at <= follow.GROUND_STALE_S and ga.z or nil
  local held = follow.altitudeHold(st.followHeld, pl.z, pl.vz, gz)
  if dropHold.active then held = false end -- a car dropped high up still needs the block under it (2026-10-18)
  if held ~= st.followHeld then
    st.followHeld = held
    st.followHolds = st.followHolds + (held and 1 or 0)
    log('I', 'beamngEarth', string.format('terrain follow %s at %.0f m above the ground ahead',
      held and 'held' or 'resumed', pl.z - (gz or pl.z)))
  end
  if held then return end
  local b = st.block
  -- commit gating: the far tiles of the strip the move uncovers must be live, and no coarse tile
  -- may straddle the new block (design 2.3, farfield.uncoverReady)
  -- detail mode: and a block that came without its photo is not taken while the one in use shows one (M.photoGateOpen)
  local gate = b and function(ncx, ncy)
    local tp = st.terrainPending
    return farfield.uncoverReady(b.cx, b.cy, ncx, ncy) and M.photoGateOpen(tp and tp.msg, not st.photoMissing and terrain.base() or nil, nearVisual)
  end
  local tp0 = st.terrainPending
  if tp0 then
    tp0.worse = tp0.ready and tp0.msg and tp0.msg.provisional == true and st.blockMsg ~= nil and st.blockMsg.provisional ~= true
  end
  local fa, tx, ty, preferred = follow.decide(pl.x, pl.y, pl.vx, pl.vy, b and b.cx, b and b.cy, st.terrainPending,
    st.clock, st.terrainRetryAt, gate, st.terrainLatency)
  if fa == 'prepare' then
    if net.isConnected() and anchorKnown() then
      local id = nextId()
      st.terrainPending = { requestId = id, anchorId = st.anchorId, cx = tx, cy = ty, sentAt = st.clock,
        preferred = preferred }
      net.send({ type = 'prepare_terrain', requestId = id, anchorId = st.anchorId, cx = tx, cy = ty })
    end
  elseif fa == 'commit' then
    -- isolated heavy slot (governor.lua); until then the request repeats. Past the hard commit
    -- distance it is urgent: the car's ground comes before the frame budget (a far-tile import backlog
    -- held commits for seconds at 90 m/s, 2026-10-12)
    local urgent = b ~= nil and follow.cheb(pl.x, pl.y, b.cx, b.cy) > follow.HARD_COMMIT_DIST
    if gov:requestHeavy(urgent) then
      local tp = st.terrainPending
      st.terrainPending = nil
      commitTerrain(tp.msg)
    else
      st.followWait.governor = st.followWait.governor + 1
    end
  elseif fa == 'discard' then
    st.terrainPending = nil
  elseif st.terrainPending and b and follow.cheb(pl.x, pl.y, b.cx, b.cy) > follow.COMMIT_DIST then
    -- past the commit distance and still not committing: why
    local w = st.followWait
    if not st.terrainPending.ready then w.server = w.server + 1 else w.gate = w.gate + 1 end
  end
end

------------------------------------------------------------------------------------------
-- robustness: the edge guard and the connection banner (docs/ROADMAP.md "Robustness" 1, 2)

-- A terrain request is stuck: a terrain_error within ERROR_HOLD_S, or since it while the retry is unanswered (the hold
-- lasts until usable terrain arrives: terrain_ready clears terrainErrorAt; the retry outlasting ERROR_HOLD_S let Autodrive
-- go, Codex stallfix #9), or (not allowPending) one unanswered for STUCK_S with no progress of its own (tp.progressAt,
-- onMessage) in that time either: a first visit's 70 s block on a server that reports its downloads all along is late,
-- not stuck (tq187, Brezice). One unanswered for TERRAIN_LATE_MAX_S is stuck whatever comes.
-- allowPending true: an unanswered request never counts (Autodrive's base health); 'late': only once TERRAIN_LATE_MAX_S
-- old (the warning distance Autodrive and the banner go by: the STUCK_S guess is the guard's own, a CPU-bound build sends
-- no progress at all, Codex stallfix #9).
M.TERRAIN_LATE_MAX_S = 120
local function terrainStuck(allowPending)
  local tp = st.terrainPending
  local waiting = tp ~= nil and not tp.ready and tp.sentAt ~= nil
  if st.terrainErrorAt ~= nil and (waiting or st.clock - st.terrainErrorAt < ERROR_HOLD_S) then return true end
  if allowPending == true or not waiting then return false end
  local age = st.clock - tp.sentAt
  if allowPending == 'late' then return age > M.TERRAIN_LATE_MAX_S end
  return age > M.TERRAIN_LATE_MAX_S or st.clock - math.max(tp.sentAt, tp.progressAt or tp.sentAt) > STUCK_S
end
-- updateBanner: a request pending this long with nothing at all from the server since (nor since it was sent) gets the
-- red "does not answer" line in place of "still building". Long, and the wording only (Autodrive and the guard do not
-- use it): load_progress comes only when its counts change and a terrain build holds the background loops
-- (pacer.foreground_begin), so a working server can be silent for 30 s+ on a CPU-bound block once its downloads are
-- done. (A server-side terrain_progress heartbeat, like anchor_progress, would make this exact.)
M.TERRAIN_SILENT_S = 120

-- Can the server move the physics block? Connected, its hello arrived, an anchor block committed
-- (terrain-follow never moves the level-start flat block), no resync pending (a server that came
-- back: until it commits, nothing follows) and terrain requests answered.
local function serverHealthy(allowPending)
  return net.isConnected() and st.sessionId ~= nil and st.block ~= nil and not st.resync and not terrainStuck(allowPending)
end

M.serverHealthy = function() return serverHealthy() end
-- A late prefetch does not remove the ground already loaded. Let the AI keep
-- using it; the edge guard still uses normal health and protects its boundary.
-- Connection loss, resync and actual terrain errors continue to hold Autodrive.
-- The next block is late where the car is: the server not answering (lost, resync, a terrain_error, a request
-- TERRAIN_LATE_MAX_S old), or a request still unanswered. Never the STUCK_S guess (g.healthy, the guard's own).
function M._blockLate()   -- (a field: the main chunk is at LuaJIT's 200 locals)
  local tp = st.terrainPending
  return not serverHealthy('late') or (tp ~= nil and not tp.ready and tp.sentAt ~= nil)
end
M.autodriveReady = function()
  local g = st.guard
  -- An overdue prefetch may wait while usable ground remains. Brake before
  -- its warning becomes a whole-game edge pause; a healthy moving block keeps following normally.
  return serverHealthy(true) and not (g.pausedByUs or g.mode == 'hold' or (g.mode == 'warn' and M._blockLate()))
end
M.mpStatus = function() return mpanchor.status() end -- console: beamngEarth_core.mpStatus()

-- The collidable area of the block in use (the anchor's, else the level-start flat block), or nil.
local function guardBox()
  local cx, cy
  if st.block then cx, cy = st.block.cx, st.block.cy
  elseif st.flat then cx, cy = 0, 0
  else return nil end
  local box = st.guardBox
  box[1], box[2], box[3], box[4] = lattice.groundBox(cx, cy)
  return box
end

M.YIELD_FRAMES = 5      -- unpaused frames a guard pause's let-go waits for its rebase / resync commit (updateGuard)
M.YIELD_AGAIN_S = 5     -- s before the same commit is let through again, if it did not run in them

-- After the frame's world update (a block commit has already moved the block): the guard runs only
-- while the server cannot move the block, with physics running and the player placed (also on the
-- level-start flat block, before any anchor: no server at all).
local function updateGuard()
  local g = st.guard
  -- a rebase / resync updateWorld would commit but for the pause (yieldWanted): it moves the car with physics running, so
  -- a guard pause gives way to it (it re-centres the block on the car) and the guard pauses nothing before it (g.yieldTo,
  -- edgeguard.update): the commit runs in the first unpaused frame. Bounded: YIELD_FRAMES unpaused frames without the
  -- commit (a frame that skips it: minimized, the 3D map) and the guard protects the edge again; the same commit is let
  -- through again YIELD_AGAIN_S later at the soonest (never a pause / let-go flicker)
  local p = st.pending
  if g.yieldTo then
    if g.yieldTo ~= p then g.yieldTo = nil                   -- committed (or replaced, discarded)
    elseif not st.paused then
      g.yieldFrames = g.yieldFrames + 1
      if g.yieldFrames > M.YIELD_FRAMES then g.yieldTo = nil end
    end
  end
  local yw = g.yieldWanted
  g.yieldWanted = nil
  if yw and yw == p and p.ready and g.pausedByUs and st.clock >= (p.yieldAgainAt or -math.huge) then
    edgeguard.release(g)
    g.yieldTo, g.yieldFrames, p.yieldAgainAt = p, 0, st.clock + M.YIELD_AGAIN_S
  end
  -- a guard pause runs on until the car is well inside the (followed) block or the player resumes (edgeguard.update).
  -- With a healthy server too (2026-10-19, "I always want the ground ... to have collision ... going at high speeds"):
  -- if the next block is late (a first visit, a busy server) the car is paused at the edge of the collidable ground
  -- instead of driving off it; normally the block follows long before (the pause needs the edge within PAUSE_LEAD_S).
  g.healthy = serverHealthy()
  -- (the block follows: warned only when it is late. Not the STUCK_S guess: Autodrive and the banner go by this warning)
  g.warnCap = serverHealthy('late') and follow.warnCap() or nil
  if not g.pausedByUs and (guardFailed or st.placeFrames or st.paused) then
    g.mode = 'off'
    return
  end
  local veh = getPlayerVehicle(0)
  local box = guardBox()
  if not veh or not box then
    g.mode = 'off'
    return
  end
  local ok, err = pcall(edgeguard.update, g, veh, box, st.clock)
  if not ok then
    guardFailed, g.mode = true, 'off'
    pcall(edgeguard.release, g)
    log('E', 'beamngEarth', 'edge guard turned off: ' .. tostring(err))
    return
  end
  -- (the setting's soft slow-down while the next block is late: softdrag.lua; never during the guard's own pause)
  if g.healthy and not g.pausedByUs and g.mode ~= 'hold' then
    local okd, errd = pcall(require('beamngEarth/softdrag').update, veh, box, g.warnCap, st.clock)
    if not okd then log('W', 'beamngEarth', 'soft drag: ' .. tostring(errd)) end
  end
end

-- The deck guard (deckguard.lua): after the edge guard, never while it holds the car, the game is paused by someone
-- else or the car is being placed. Its engine calls (the vehicle, the velocity scale) only with a gap ahead.
M._deckguard = require('beamngEarth/deckguard')
M._deckFailed = false
M._deckCtx = {
  -- (our own car only: in BeamMP the camera may be on another player's, MPVehicleGE.isOwn)
  getVeh = function()
    local veh = getPlayerVehicle(0)
    local mp = rawget(_G, 'MPVehicleGE')
    if veh and type(mp) == 'table' and type(mp.isOwn) == 'function' then
      local ok, own = pcall(mp.isOwn, veh:getID())
      if not (ok and own == true) then return nil end
    end
    return veh
  end,
  grid = roads.deckGrid,          -- (the road tiles, walked along a span: roads.lua)
  -- the block's ground (the terrain's height), nil off its collidable area (getTerrainHeight answers the base there)
  groundAt = function(x, y)
    local b = st.block
    local ct = rawget(_G, 'core_terrain')
    if not b or not ct or not ct.getTerrainHeight then return nil end
    local x0, y0, x1, y1 = lattice.groundBox(b.cx, b.cy)
    if x < x0 + 4 or x > x1 - 4 or y < y0 + 4 or y > y1 - 4 then return nil end
    local h = ct.getTerrainHeight(vec3(x, y, 0))
    if type(h) ~= 'number' or h ~= h then return nil end
    return h
  end,
  hold = require('beamngEarth/simhold'),
}
function M._deckGuardStep(dtReal, dtSim)
  local g, c = st.deck, M._deckCtx
  if M._deckFailed then return end
  local others = st.guard.pausedByUs or st.placeFrames or st.swap ~= nil
    or (st.paused and not g.held) or not roads.enabled
  if others then
    if g.mode ~= 'off' then
      -- (the edge guard's pause took over: it is theirs to end now, one pause for both)
      if st.guard.pausedByUs then g.held = nil else pcall(M._deckguard.release, g, c.hold) end
      g.mode, g.danger = 'off', nil
    end
    return
  end
  c.clock, c.dtReal, c.dtSim, c.pl, c.anchorId = st.clock, dtReal, dtSim or dtReal, st.player, st.anchorId
  local ok, err = pcall(M._deckguard.update, g, c)
  if not ok then
    M._deckFailed = true
    pcall(M._deckguard.release, g, c.hold)
    g.mode = 'off'
    log('E', 'beamngEarth', 'deck guard turned off: ' .. tostring(err))
  end
end

local function updateBanner(dt)
  local i = bannerInfo
  i.net, i.session = net.state(), st.sessionId ~= nil
  i.everConnected, i.attempts = net.everConnected(), net.attempts()
  i.note, i.noteDetail = st.serverNote, st.serverNoteDetail
  -- (a world server restart under way: its line in place of the lost connection's, srvrestart.lua)
  if M._restart.phase then i.restart, i.restartLevel = M.restartBanner() else i.restart, i.restartLevel = nil, nil end
  local g = st.guard
  local m = g.mode
  -- The red edge line only while the server does not answer: lost, no hello, a resync, a terrain_error (serverHealthy
  -- with the pending request allowed). One that answers while the next block is late (a first visit, a busy server)
  -- gets the calm "still building" line: the edge line's "until the server answers terrain requests again" came on
  -- every late block of a slow first visit (tq187, Brezice: 70 s blocks on a server answering all along).
  -- (healthy: no warning, the block follows; a pause there waits for the late block)
  local tp = st.terrainPending
  local answering = serverHealthy(true) and not (tp and not tp.ready and tp.sentAt
    and st.clock - math.max(tp.sentAt, st.serverHeardAt or tp.sentAt) > M.TERRAIN_SILENT_S)
  local late = ((m == 'warn' or m == 'hold') and M._blockLate()) and m or nil
  i.edge = (late and not answering) and late or nil
  i.building = answering and (late or (g.pausedByUs and 'hold')) or nil
  i.dropHold = dropHold.active or nil
  local dm = st.deck.mode       -- (the deck guard slowing the car for, or holding it before, a bridge not loaded yet)
  i.deck = (dm == 'slow' or dm == 'wait' or dm == 'hold') and dm or nil
  -- connected and said hello, yet the server does not answer terrain requests (not merely late: answering above)
  i.stuck = (i.session and net.isConnected() and not answering) and true or false
  local lp = st.loadProgress
  i.downloadNet = (lp and lp.anchorId == st.anchorId) and lp.net or nil
  banner.update(dt, i)
end

-- The credits line: the server's own (protocol 4 hello) when it sent one; else ours, with the
-- imagery credits once satellite-textured tiles arrived.
local function attributionText(fs)
  if serverAttribution then return serverAttribution end
  return (fs.textured > 0) and FULL_ATTRIBUTION or ATTRIBUTION
end

local function buildView()
  local pl = st.player
  local fs = farfield.stats()
  local b = st.block
  local toPrepare, toCommit
  if pl and b then toPrepare, toCommit = follow.thresholds(pl.x, pl.y, b.cx, b.cy) end
  local tp = st.terrainPending
  return {
    defaultLat = DEFAULT_LAT, defaultLon = DEFAULT_LON,
    connection = net.state() .. (st.sessionId and ('  (session ' .. tostring(st.sessionId) .. ')') or '')
      .. ((not net.isConnected() and net.lastError) and ('  - ' .. tostring(net.lastError)) or ''),
    anchorId = st.anchorId,
    anchorLat = st.anchor and st.anchor.lat, anchorLon = st.anchor and st.anchor.lon,
    playerLat = pl and pl.lat, playerLon = pl and pl.lon,
    dist = pl and pl.dist, toRebase = pl and (rebase.distance - pl.dist),
    rebasePending = st.pending and st.pending.purpose == 'rebase' and (st.pending.ready and 'ready' or 'preparing') or nil,
    blockCx = b and b.cx, blockCy = b and b.cy,
    toFollowPrepare = toPrepare, toFollowCommit = toCommit,
    followPending = tp and string.format('(%d, %d) %s', tp.cx, tp.cy, tp.ready and 'ready' or 'preparing') or nil,
    farText = st.anchor and string.format('Far tiles (%s near ground): %d live (%d covered), %d loading, %d swaps waiting, '
      .. '%d moving, %d old/deleting%s, %d imagery materials',
      fs.nearVisual, fs.live, fs.covered, fs.queued, fs.groups, fs.transitions, fs.old + fs.deleting,
      fs.done and ' (done)' or '', fs.materials),
    lastFollowMs = st.lastFollowMs, followCount = st.followCount,
    lastRebaseMs = st.lastRebaseMs, rebaseCount = st.rebaseCount,
    rebaseDistance = rebase.distance, rebaseMin = rebase.MIN_DISTANCE, rebaseMax = rebase.MAX_DISTANCE,
    status = st.status,
    attribution = attributionText(fs),
  }
end

-- The on-screen credits before the server's first credits message (or from an older server): the
-- attribution line. Called every frame then, so no farfield.stats() table: its counters only.
local function creditsFallback() return attributionText(farfield.counters()) end

-- The status bar's loading part (loadprogress.lua): false when no load is on; worked out at most every 0.25 s.
local loadLineAt, loadLineText = -math.huge, false
local function loadLine()
  -- The world behind the car while driving (no load on): the server's catch-up boost, or the edge guard warning;
  -- BEHIND_SHOW_S (2 s) of it before the line comes back. (Inside: core.lua's main chunk is at Lua's 200 locals.)
  local function worldBehind()
    local m = st.guard and st.guard.mode
    return st.catchupOn == true or m == 'warn' or m == 'hold'
  end
  if not loadprogress.active() then
    -- (driving: the line comes back while the world is behind the car; the user, 2026-11-11: "the loading bar never
    -- comes back after it hits 100% while driving")
    if worldBehind() then
      st.behindSince = st.behindSince or st.clock
      if st.clock - st.behindSince < 2.0 then return false end
      loadprogress.start(st.clock, 'driving')
      loadLineAt = -math.huge
    else
      st.behindSince = nil
      return false
    end
  end
  if st.clock - loadLineAt < 0.25 then return loadLineText end
  loadLineAt = st.clock
  local p = st.pending
  local placed = st.anchor ~= nil and not (p and (p.purpose == 'teleport' or p.purpose == 'resync'))
    and st.placeFrames == nil and not dropHold.active
  local lp = st.loadProgress
  local pend = {}
  local okR, rq = pcall(roads.queued)       -- (the light counts, not the status tables' walks over every tile)
  if okR and rq then pend.roads = rq end
  local okT, ts = pcall(trees.status)
  if okT and ts then pend.trees = ts.pending or 0 end
  local okF, fs = pcall(farfield.brief)
  if okF and fs then pend.far = fs.queued or 0 end
  loadLineText = loadprogress.line(st.clock, { placed = placed,
    failure = st.loadingFault and M._anchorload.failure(st.loadingFault),
    groundLine = M._anchorload.text(st.clock, st.pending, st.teleportRetry),
    progress = lp and lp.anchorId == st.anchorId and lp or nil, pending = pend, behind = worldBehind() }) or false
  if not loadLineText then st.behindSince = nil end
  return loadLineText
end

-- The UI apps' texts (hudapps.update calls it at most every SEND_S while an app is on screen).
local hudInput = { banner = nil }
local function hudTexts()
  local shown = st.inOurLevel and st.active
  hudInput.status = shown and statusbar.enabled and statusbar.text(st.status, loadLine()) or ''
  hudInput.loading = shown and statusbar.enabled and statusbar.loading(st.status, loadLine()) or ''
  hudInput.credits = st.active and credits.enabled and credits.text(creditsFallback) or ''
  hudInput.banner = (st.inOurLevel or st.active) and banner.enabled and banner.current() or nil
  hudInput.hidden = credits.hiddenByUi()
  hudInput.place = shown and hudapps.placeLabel(statusbar.location(), statusbar.enabled) or ''
  hudInput.nav = M._navhud.current()
  return hudInput
end

-- The imgui window, the on-screen credits (one text draw; the attribution line until the server
-- sends credits) and the connection banner (in our level or world only; hidden like the credits).
-- A newer version on GitHub (the server's update check, updates.py): a small window that stays until the player opens the
-- releases page (hidden for this session) or dismisses it (hidden until a newer version; settings updateDismissed). It was
-- a 15 s toast (the user, 2026-10-18: "Make it persistant and add a dismiss buttion or a buttion to open the releases
-- page").
M.RELEASES_URL = 'https://github.com/TecnaGamer/BeamNG.Earth/releases/latest'
-- A web page in the player's browser through the server (updates.open_page: only this project's pages, its Discord and
-- Ko-fi, a GitHub profile): the game's openWebBrowser refuses every site outside its own domain filter, and does
-- nothing in the native Linux build. Without a server, the game's own call. The settings page's About links.
function M.openPage(url)
  if type(url) ~= 'string' or url == '' then return false end
  if net.isConnected() then net.send({ type = 'open_page', url = url }) return true end
  if openWebBrowser then pcall(openWebBrowser, url) end
  return false
end
-- One bounded cache for the ImGui notice. Retry missing catalogs before comparing their revision.
function M._updateNoticeCopy(info)
  local i18n = require('beamngEarth/i18n')
  i18n.language()
  local copy = M._updateNoticeCache
  if not copy or copy.revision ~= i18n.revision or copy.latest ~= info.latest or copy.current ~= info.current
    or copy.dev ~= info.dev then
    local versions = { latest = tostring(info.latest), current = tostring(info.current) }
    local fallback = string.format(info.dev and 'BeamNG.Earth development build %s is available (you have %s).'
      or 'BeamNG.Earth %s is available (you have %s).', versions.latest, versions.current)
    copy = { revision = i18n.revision, latest = info.latest, current = info.current, dev = info.dev,
      release = i18n.critical(info.dev and 'update.devAvailable' or 'update.available', versions, fallback),
      update = i18n.label('update.now', nil, 'Update now') .. '###bngeUpdateNow',
      releases = i18n.label('update.openReleases', nil, 'Open releases page') .. '###bngeReleasePage',
      dismiss = i18n.label('update.dismiss', nil, 'Dismiss') .. '###bngeUpdateDismiss',
      checking = i18n.critical('update.checking', nil, 'Asking GitHub...') }
    M._updateNoticeCache = copy
  end
  local status = info.status
  local text = status and (status.checking and copy.checking or status.text)
  if status and status.offerChanged then
    if not copy.offerChanged then
      copy.offerChanged = i18n.critical('launcher.update.offerChanged', nil, status.text)
    end
    text = copy.offerChanged
  end
  local progress = text and text ~= '' and status.state == 'progress' and status.total > 0
  local done = progress and math.floor(status.done / 1048576) or nil
  local total = progress and math.floor(status.total / 1048576) or nil
  if copy.statusText ~= text or copy.done ~= done or copy.total ~= total then
    copy.statusText, copy.done, copy.total = text, done, total
    copy.statusLine = progress and string.format('%s %d of %d MB', text, done, total) or text
  end
  return copy
end

local function drawUpdateNotice()
  if updateHidden or not updateInfo or settings.get('updateDismissed') == tostring(updateInfo.latest) then return end
  local im = ui_imgui
  if not im then return end
  local vp = im.GetMainViewport()
  if vp then
    -- the top left corner (the user, 2026-10-18)
    im.SetNextWindowPos(im.ImVec2(vp.Pos.x + 12, vp.Pos.y + 12), im.Cond_Always, im.ImVec2(0, 0))
  end
  local flags = im.WindowFlags_AlwaysAutoResize + im.WindowFlags_NoCollapse + im.WindowFlags_NoSavedSettings
    + im.WindowFlags_NoTitleBar
  if im.Begin('BeamNG.Earth update##beamngEarthUpdate', nil, flags) then
    local copy = M._updateNoticeCopy(updateInfo)
    im.TextUnformatted(copy.release)
    local us = updateInfo.status
    if copy.statusLine and copy.statusLine ~= '' then
      if copy.total then im.TextUnformatted(copy.statusLine)
      else    -- (TextUnformatted: TextWrapped's native format would read a catalog's % sequences)
        im.PushTextWrapPos(0); im.TextUnformatted(copy.statusLine); im.PopTextWrapPos()
      end
    end
    -- the packaged app downloads and checks the new version itself (GitHub #140); a git copy pulls
    if updateInfo.checkedDownload and not (us and (us.state == 'progress' or us.state == 'ready'))
      and net.isConnected() then
      if im.Button(copy.update) then
        updateInfo.status = { state = 'progress', checking = true, text = copy.checking, done = 0, total = 0 }
        net.send({ type = 'update_now', version = updateInfo.latest })
      end
      im.SameLine()
    end
    if im.Button(copy.releases) then
      local url = (updateInfo.url ~= '' and updateInfo.url) or M.RELEASES_URL
      -- the server opens it (the game's openWebBrowser does nothing in the native Linux build); the game's own
      -- call only without a server
      M.openPage(url)
      updateHidden = true
    end
    im.SameLine()
    if im.Button(copy.dismiss) then settings.set('updateDismissed', tostring(updateInfo.latest)) end
  end
  im.End()
end

local beammpBroken = false   -- an error in the BeamMP window turns it off for the session
local mpsessionBroken = false -- the same for the BeamMP session by area (mpsession.lua)
-- Collision foci besides the vehicles' (collisionfoci.update's extra): the stored far cars about to come back
-- (farcars.lua) and, in BeamMP, where other players' cars switched off here are coming back on (mpsession.groundFoci)
local function extraFoci()
  local out = farcars.foci()
  if beammp.inSession() then
    for _, f in ipairs(mpsession.groundFoci()) do out[#out + 1] = f end
  end
  return out
end
-- the minimap's label (hudapps.hookCityZone)
-- (the car's coordinates, formatted again only when they change at the label's 5 decimals)
local coordsKey, coordsText = nil, nil
local function minimapName()
  local p = st.player
  if not (p and p.lat and p.lon) then return hudapps.minimapName(statusbar.location()) end
  local k = math.floor(p.lat * 1e5 + 0.5) * 1e7 + math.floor(p.lon * 1e5 + 0.5)
  if k ~= coordsKey then coordsKey, coordsText = k, hudapps.coordsLabel(p.lat, p.lon) end
  return coordsText
end
-- the minimap compass's true north at the camera (hudapps.hookMinimapNorth)
local function minimapNorth()
  if not st.anchor then return nil end
  local cx, cy = core_camera.getPositionXYZ()
  if not cx then return nil end
  return st.anchor:northAt(cx, cy)
end
local function drawUi(dt)
  require('beamngEarth/profiler').draw(st.inOurLevel)
  -- the window's view only while it is shown: buildView walks every far tile (farfield.stats) and makes its tables, and
  -- the window is hidden by default (settings hudVisible), where ui.draw returns at once (in-game 2026-10-26, Fells
  -- Point, ~400 far tiles: drawUi 0.085-0.089 -> 0.009-0.011 ms a frame, 2.4 KB less garbage a frame)
  if ui.visible then ui.draw(buildView(), { teleport = M.teleport, setRebaseDistance = M.setRebaseDistance }) end
  -- each element drawn by imgui unless its UI app is on screen (hudapps.lua)
  if not hudapps.mounted('credits') then credits.draw(st.active, creditsFallback) end
  updateBanner(dt)
  if not hudapps.mounted('banner') then banner.draw(st.inOurLevel or st.active, credits.hiddenByUi()) end
  if not hudapps.mounted('status') then
    statusbar.draw(st.inOurLevel and st.active, credits.hiddenByUi(), st.status, loadLine())
  end
  -- turn-by-turn (navhud.lua): its app, or a card drawn here while the layout has none
  M._navhud.update(os.clock(), st.inOurLevel and st.active, st.player, gps, require('beamngEarth/api'))
  if not hudapps.mounted('nav') and M._navhud.current() then M._navhud.draw(credits.hiddenByUi()) end
  hudapps.update(st.clock or 0, hudTexts)
  if st.inOurLevel then
    hudapps.hookCityZone(minimapName)
    hudapps.hookMinimapNorth(minimapNorth)
    require('beamngEarth/minimaproads').hook()
    require('beamngEarth/minimapview').hook()
    levelinfo.hookSpawnPois()
  end
  if updateInfo and st.inOurLevel and st.active and not credits.hiddenByUi()
      and (st.clock or 0) > (st.loadingUntil or 0) then
    local ok, err = pcall(drawUpdateNotice)
    if not ok then updateInfo = nil; log('E', 'beamngEarth', 'update notice: ' .. tostring(err)) end
  end
  -- a development build's notice (devbuild.lua), below the update notice when that one is up
  if st.inOurLevel and st.active and not credits.hiddenByUi() and (st.clock or 0) > (st.loadingUntil or 0)
      and lastHello and M._devbuild.isDev(lastHello.appVersion) then
    local up = updateInfo and not updateHidden and settings.get('updateDismissed') ~= tostring(updateInfo.latest)
    local ok, err = pcall(M._devbuild.draw, lastHello.appVersion, settings, up and 120 or 12)
    if not ok then lastHello.appVersion = nil; log('E', 'beamngEarth', 'dev build notice: ' .. tostring(err)) end
  end
end

-- BeamMP: its window and the session (other players' anchors, cars, damage). Timed as its own part ('beammp'): inside
-- drawUi a BeamMP car's spawn was logged as a 1.1 s "draw" hitch (2026-10-24, a three-player test).
local function updateBeamMP(dt)
  if not beammpBroken then
    local ok, err = pcall(beammp.update, dt, st.inOurLevel, net.isConnected(), settings)
    if not ok then beammpBroken = true; log('E', 'beamngEarth', 'BeamMP window: ' .. tostring(err)) end
  end
  if not mpsessionBroken and st.inOurLevel and net.isConnected() and beammp.inSession() then
    local ok, err = pcall(mpsession.update, dt, st.anchor, st.player or st.cam)
    if not ok then mpsessionBroken = true; log('E', 'beamngEarth', 'BeamMP session: ' .. tostring(err)) end
  end
  -- far players' cars not spawned here (mpdefer.lua; from the level's start, before the world server is up: the cars
  -- already on the server come as we join). An error: everything kept handed back, BeamMP's own behaviour again.
  if st.inOurLevel and beammp.inSession() then
    local md = require('beamngEarth/mpdefer')
    if not md.broken then
      local ok, err = pcall(md.update, dt)
      if not ok then
        md.broken = true
        log('E', 'beamngEarth', 'BeamMP far cars: ' .. tostring(err))
        pcall(md.reset)
        pcall(md.handBack, 'handed back (an error)')
      end
    end
  end
end

-- Hitch attribution (the user, 2026-10-14: "there's definitely some performance issues sometimes"): each frame
-- times the mod's own parts; a frame over HITCH_MS keeps them and the engine's per-subsystem breakdown, so a
-- recorded drive (tools/autodrive_perf.py) says whether we or the engine (rendering, collision, streaming) took it.
M.HITCH_MS = 50
M.HITCH_KEEP = 64
local hitchClock = stopwatch.clock()
local marks, prevMarks = {}, {}
local hitches = {}
local function mark(name, t0)
  local t = hitchClock()
  marks[name] = (marks[name] or 0) + (t - t0)
  -- (the Lua garbage the part made since the last mark: M._alloc's per-part split for the perf lines)
  local al = M._alloc
  if al and al.markKb then
    local kb = collectgarbage('count')
    local d = kb - al.markKb
    if d > 0 then al.cur.marks[name] = (al.cur.marks[name] or 0) + d end
    al.markKb = kb
  end
  return t
end
-- The mod's parts' ms in the last whole frame (diagnostics: a per-frame probe; not to be changed by the caller)
function M.frameMarks() return prevMarks end
local function noteHitch(frameMs)
  local h = { ms = math.floor(frameMs + 0.5), at = math.floor(st.clock * 10 + 0.5) / 10, mod = {} }
  -- marks: the mod's parts in the frame that just ended (onUpdate swaps them to prevMarks after this call; reading
  -- prevMarks named the frame before it, and most Lua-led hitches showed no part at all, 2026-10-18)
  for k, v in pairs(marks) do if v >= 1 then h.mod[k] = math.floor(v * 10 + 0.5) / 10 end end
  if Engine and Engine.Debug and Engine.Debug.getLastPerformanceMetrics then
    local m = {}
    if pcall(Engine.Debug.getLastPerformanceMetrics, m) then
      local arr = {}
      for k, v in pairs(m) do
        if type(v) == 'number' and not k:find('^phys') and not k:find('^virt') then arr[#arr + 1] = { k, v } end
      end
      table.sort(arr, function(a, b) return a[2] > b[2] end)
      h.engine = {}
      for i = 1, math.min(6, #arr) do h.engine[arr[i][1]] = math.floor(arr[i][2] * 10 + 0.5) / 10 end
    end
  end
  local okU, unit = pcall(farfield.takeSlowUnit)
  if okU and unit then h.unit = unit end                    -- (a slow far unit's name: perflog.lua)
  hitches[#hitches + 1] = h
  if #hitches > M.HITCH_KEEP then table.remove(hitches, 1) end
  return h
end

-- The performance log (perflog.lua): where the player is and what the mod is doing, for its lines.
local perfMetrics = {}
-- The mod's Lua garbage over the last whole minute (perf lines' "alloc"): what the frames grew the heap by (a lower
-- bound: collection steps inside a frame hide some), what decoding the server's messages made, and the message type
-- whose handling made the most. LuaGC frames of up to 183 ms on a fast drive (Fells Point, 2026-11-07): which part
-- of the mod feeds the collector. One collectgarbage('count') per step: microseconds.
-- (on M, and its helpers fields: core.lua's main chunk is at Lua's 200-local limit, not one more fits)
M._alloc = { at = nil, kb = nil, markKb = nil, cur = { total = 0, decode = 0, types = {}, marks = {} }, last = nil }
function M._alloc.roll(now)
  local alloc = M._alloc
  if not alloc.at then alloc.at = now end
  if now - alloc.at >= 60 then
    alloc.last, alloc.at = alloc.cur, now
    alloc.cur = { total = 0, decode = 0, types = {}, marks = {} }
  end
end
function M._alloc.frame()
  local alloc = M._alloc
  local kb = collectgarbage('count')
  if alloc.kb and kb > alloc.kb then alloc.cur.total = alloc.cur.total + (kb - alloc.kb) end
  alloc.kb = kb
end
function M._alloc.text()
  local a = M._alloc.last
  if not a then return '' end
  local top, topKb = nil, 0
  for k, v in pairs(a.types) do if v > topKb then top, topKb = k, v end end
  -- the frame's parts that made the most (mark names: roads, sea+trees, far, ...)
  local parts = {}
  for k, v in pairs(a.marks or {}) do parts[#parts + 1] = { k, v } end
  table.sort(parts, function(x, y) return x[2] > y[2] end)
  local ps = {}
  for i = 1, math.min(4, #parts) do ps[#ps + 1] = string.format('%s %.0f', parts[i][1], parts[i][2] / 1024) end
  -- (total: the whole game Lua's heap growth, the game's own UI / vehicles / gameplay too (a 2026-11-07 probe: ~20 of 108
  -- MB/min ours, parked); decode, msg and parts: ours)
  return string.format(', GE Lua garbage %.0f MB/min (ours: decode %.0f%s%s)', a.total / 1024, a.decode / 1024,
    top and string.format(', msg %s %.0f', top, topKb / 1024) or '', #ps > 0 and ('; parts ' .. table.concat(ps, ', ')) or '')
end
M._perfOut = {}        -- (perfEngine's answer, refilled: perflog only sums it into its window; not a table a call)
local function perfEngine()
  local dbg = Engine and Engine.Debug
  if not (dbg and dbg.getLastPerformanceMetrics) then return nil end
  for k in pairs(perfMetrics) do perfMetrics[k] = nil end
  if not pcall(dbg.getLastPerformanceMetrics, perfMetrics) then return nil end
  local out = M._perfOut
  for k in pairs(out) do out[k] = nil end
  for k, v in pairs(perfMetrics) do
    if type(v) == 'number' and not k:find('^phys') and not k:find('^virt') then out[k] = v end
  end
  return out
end
local function perfContext()
  local c = {}
  local p = st.player
  if p then
    c.lat, c.lon = p.lat, p.lon
    c.mph = math.sqrt((p.vx or 0) ^ 2 + (p.vy or 0) ^ 2) * 2.23694
  end
  if st.block then c.block = string.format('%d,%d', st.block.cx, st.block.cy) end
  local s = {}
  if dropHold.active then s[#s + 1] = 'held until its ground loads' end
  if st.guard and st.guard.pausedByUs then s[#s + 1] = 'held at the edge of the ground' end
  if st.rebasing then s[#s + 1] = 'moving the world origin' end
  if st.clock < (st.loadingUntil or 0) or st.placeFrames then s[#s + 1] = 'loading after a teleport' end
  if not net.isConnected() then s[#s + 1] = 'world server not connected' end
  if beammp.inSession() then s[#s + 1] = 'BeamMP' end
  c.state = table.concat(s, ', ')
  local d = {}
  if st.commitFrames then d[#d + 1] = 'ground block swap' end
  if st.terrainPending and st.terrainPending.sentAt then
    d[#d + 1] = string.format('next block asked %.1fs ago', st.clock - st.terrainPending.sentAt)
  end
  -- (the light counts: this runs in the frame after a hitch; farfield.stats / roads.status walk every tile)
  local okF, fs = pcall(farfield.brief)
  if okF and fs then
    if (fs.queued or 0) > 0 then d[#d + 1] = 'far tiles ' .. fs.queued .. ' queued' end
    if not fs.done then d[#d + 1] = 'far field loading' end
  end
  local okR, rq = pcall(roads.queued)
  if okR and rq and rq > 0 then
    d[#d + 1] = 'road tiles ' .. rq .. ' queued'
  end
  local okT, ts = pcall(trees.status)
  if okT and ts and (ts.pending or 0) > 0 then d[#d + 1] = 'tree tiles ' .. ts.pending .. ' pending' end
  local okW, fw = pcall(trees.frameWork)
  if okW and fw then
    for i = 1, 2 do
      local w = fw[i]
      if w.made + w.removed + w.forests > 0 then
        d[#d + 1] = string.format('trees %s: +%d -%d items, %d shapes (%d items in the level)%s%s',
          i == 1 and 'last pass' or 'pass before', w.made, w.removed, w.shapes, w.items,
          w.new > 0 and (', ' .. w.new .. ' new shapes') or '', w.forests > 0 and (', ' .. w.forests .. ' new Forests') or '')
      end
    end
  end
  if (st.serverBacklog or 0) > 0 then d[#d + 1] = 'server backlog ' .. st.serverBacklog end
  -- the single slow pieces of the last second (a "roads" or "net" frame is mostly one: a collision rebuild, a
  -- building mesh's first load, a terrain commit message; London 2026-11-12)
  local big = roads.lastBig
  if big and os.clock() - big.at < 1.0 then d[#d + 1] = string.format('roads unit %s %.0f ms', big.kind, big.ms) end
  local slowMsg = M._netq.lastSlow
  if slowMsg and os.clock() - slowMsg.at < 1.0 then
    d[#d + 1] = string.format('message %s %.0f ms', slowMsg.type, slowMsg.ms)
  end
  c.doing = table.concat(d, ', ')
  c.extra = string.format('Lua %.0f MB%s%s', collectgarbage('count') / 1024,
    st.terrainLatency and string.format(', last block %.1fs', st.terrainLatency) or '', M._alloc.text())
  return c
end
local machineSent = false       -- the machine's lines sent to this server connection
local machineTryAt = nil
local function perfMachine()
  local rep = rawget(_G, 'beamngEarth_report')
  local okH, hw = pcall(function() return rep and rep.collectHardware and rep.collectHardware() end)
  if not okH or not hw then return {} end
  local okF, md = pcall(require('beamngEarth/issuefmt').formatHardware, hw)
  if not okF or type(md) ~= 'table' then return {} end
  local out = {}
  for _, l in ipairs(md) do                -- its Markdown list lines, without the list and bold marks
    local item = type(l) == 'string' and l:match('^%- (.*)$')
    if item then out[#out + 1] = 'machine: ' .. (item:gsub('%*%*', '')) end
  end
  return out
end
-- The anonymous performance summary (perfsummary.lua, TELEMETRY.md sections 2-4): fed here, a window sent to the server
-- every 5 minutes and the setup once a connection, only while the player has "Performance data" switched on (the server
-- also keeps it only then). Counts and rounded steps; no position. (on M: core's main chunk is at the 200-local limit)
M._psum = { mod = require('beamngEarth/perfsummary'), sampleAt = 0, setupSent = false }
function M._psum.on()
  local S = rawget(_G, 'beamngEarth_settings')
  if not (S and S.get) then return false end
  return S.get('telemetry') ~= false and S.get('telemetryPerf') ~= false and not (S.privacyNeeded and S.privacyNeeded())
end
function M._psum.sample()
  local s = { heapMB = collectgarbage('count') / 1024 }
  if M._alloc.last then s.garbageMB = M._alloc.last.total / 1024 end
  local okS, sc = pcall(roads.scene)
  local loaded = {}
  if okS and sc then s.buildings = sc.buildings; loaded.roadTiles = sc.tiles; loaded.buildings = sc.buildings end
  local okR, rs = pcall(roads.status)
  if okR and rs then s.roadsQueued = (rs.queued or 0) + (rs.walksQueued or 0); loaded.farBuildings = rs.farBuildings end
  local okT, items = pcall(trees.itemCount)
  if okT then loaded.trees = items end
  local okF, fs = pcall(farfield.brief, true)
  if okF and fs then loaded.farTiles = fs.live end
  local P = rawget(_G, 'beamngEarth_parking') or package.loaded['beamngEarth/parking']
  local okP, ps = pcall(function() return P and P.status() end)
  if okP and ps then loaded.parked = ps.spots end
  local N = package.loaded['beamngEarth/nightlights']
  local okN, ns = pcall(function() return N and N.status() end)
  if okN and ns then loaded.lamps = ns.lit end
  local okV, tv = pcall(function()
    local api = rawget(_G, 'gameplay_traffic')
    return api and api.getNumOfTraffic and api.getNumOfTraffic()
  end)
  if okV and type(tv) == 'number' then loaded.traffic = tv end
  s.loaded = loaded
  -- held at the edge: the guard holding the car back (mode 'hold') or the rare full pause; the first night counted
  -- only the pause (0.0 % over 233 hours)
  s.edge = (st.guard and (st.guard.mode == 'hold' or st.guard.pausedByUs)) and true or false
  s.drop = dropHold.active or false
  s.loading = st.clock < (st.loadingUntil or 0) or st.placeFrames ~= nil
  local m3 = rawget(_G, 'beamngEarth_map3d')
  s.mapOpen = (m3 and m3.isActive and m3.isActive()) or false
  -- the machine's memory every MACHINE_S (engine calls: the game's own hardware page and metrics use them; bytes)
  if st.clock >= (M._psum.machineAt or 0) then
    M._psum.machineAt = st.clock + M._psum.MACHINE_S
    local okM, mem = pcall(function() return Engine.Platform.getMemoryInfo() end)
    if okM and type(mem) == 'table' then
      if tonumber(mem.processPhysUsed) then s.gameMB = mem.processPhysUsed / 1048576 end
      local free = tonumber(mem.availableBytes)
      if not free and tonumber(mem.osPhysAvailable) and tonumber(mem.osPhysUsed) then
        free = mem.osPhysAvailable - mem.osPhysUsed       -- (osPhysAvailable is the total: ge_utils.lua's RAM size)
      end
      if free then s.freeMB = free / 1048576 end
    end
    local okV, vram = pcall(function() return Engine.Render.getVRAMUsage() end)
    if okV and tonumber(vram) and vram > 0 then s.vramMB = vram / 1048576 end
  end
  -- (activity: the car's speed and the camera; idle frames are counted apart)
  local p = st.player
  s.mph = p and math.sqrt((p.vx or 0) ^ 2 + (p.vy or 0) ^ 2) * 2.23694 or 0
  s.cam = st.cam
  return s
end
M._psum.MACHINE_S = 5
-- What else was going on in a slow frame (perfsummary.TAGS; the events themselves are noted where they happen: block
-- swap, collision rebuilds, tree shapes, vehicles): the governor's units of the frame (roads, far tiles, retextures,
-- distant traffic), the server's messages, our UI or the map, the catch-up boost, a rebase, a garbage sweep, the hold.
function M._psum.tags(gc)
  local note = M._psum.mod.note
  if gc then note('gc') end
  if st.catchupOn then note('catchup') end
  if st.rebasing then note('rebase') end
  if (marks.net or 0) >= 5 then note('decode') end
  if (marks.draw or 0) >= 5 then note('ui') end
  local m3 = rawget(_G, 'beamngEarth_map3d')
  if m3 and m3.isActive and m3.isActive() then note('ui') end
  local held = M.heldReason()
  if held == 'edge' or held == 'ground' then note('held') end     -- ('loading' is its own tag: perfsummary.frame)
  for _, u in ipairs(gov.frameLog or {}) do
    local k = type(u) == 'string' and u:match('^([^:]+)')
    if k then
      if k:sub(1, 4) == 'road' then note('roads')
      elseif k == 'retex' then note('retex')
      elseif k == 'trafficVisuals' then note('traffic')
      elseif k ~= 'fuel' then note('far') end
    end
  end
end
-- Why the car is held still while the world loads, or nil: 'edge' (the edge guard holding it back at the ground's
-- edge), 'ground' (held until the ground under a dropped car loads), 'loading' (loading after a teleport). Frames then
-- may be smooth: the profiler and the issue report tell this apart from slow frames.
function M.heldReason()
  if not st then return nil end
  if st.guard and (st.guard.mode == 'hold' or st.guard.pausedByUs) then return 'edge' end
  if dropHold.active then return 'ground' end
  if st.clock < (st.loadingUntil or 0) or st.placeFrames ~= nil then return 'loading' end
  return nil
end
function M._psum.frame(ms, hrec)
  local ps = M._psum
  -- the engine patches' status files, read once a few seconds after our level started (enginepatches.lua: a warning
  -- when one is not applied, and the setup's enginePatches); nothing once read
  if not ps.epDone and st.clock >= (ps.epAt or 0) then
    ps.epAt = st.clock + 1
    local okE, d = pcall(M._enginepatches.tick, os.time(), M._epWarn)
    ps.epDone = not okE or d
  end
  local kb = collectgarbage('count')
  local gc = ps.kb ~= nil and kb < ps.kb - 1024          -- (the heap fell a MB or more since the last frame: a sweep)
  ps.kb = kb
  if not net.isConnected() then ps.setupSent = false; ps.mod.dropNotes(); return end
  if not ps.on() then ps.mod.dropNotes(); return end
  local p = st.player
  local mph = p and math.sqrt((p.vx or 0) ^ 2 + (p.vy or 0) ^ 2) * 2.23694 or 0
  local cause = ms >= ps.mod.CAUSE_MS and perflog.cause(ms, hrec) or nil
  -- only frames the player is playing: not paused (menus, the edge guard's pause: that time is counted as held) and
  -- not in the background, where the game slows its own frames down (the game's lowPerformance sampler does the same)
  local focused = not Engine.isProgramFocused or Engine.isProgramFocused()
  if focused and not simPaused() then
    if ms >= ps.mod.HITCH_MS[1] then pcall(ps.tags, gc) end
    ps.mod.frame(ms, mph, cause ~= perflog.UNMEASURED and cause or nil,
      st.clock < (st.loadingUntil or 0) or st.placeFrames ~= nil)
  else
    ps.mod.dropNotes()
  end
  if st.clock < ps.sampleAt then return end
  ps.sampleAt = st.clock + 1
  local okS, smp = pcall(ps.sample)
  if okS then ps.mod.sample(st.clock, smp) end
  if not ps.setupSent and not M._enginepatches.pending() then
    local rep = rawget(_G, 'beamngEarth_report')
    local okH, hw = pcall(function() return rep and rep.collectHardware and rep.collectHardware() end)
    local S = rawget(_G, 'beamngEarth_settings')
    if okH and hw then
      local okU, setup = pcall(ps.mod.setup, hw, S and S.get, M._enginepatches.states())
      if okU then net.send({ type = 'perf_setup', setup = setup }); ps.setupSent = true end
    end
  end
  local summary = ps.mod.take(st.clock, perflog.takeDrops)
  if summary then net.send({ type = 'perf_summary', summary = summary }) end
end
local function perfFrame(ms, hrec)
  local lines = perflog.frame(ms, st.clock, perfContext, hrec, marks, perfEngine)
  pcall(M._psum.frame, ms, hrec)
  if not net.isConnected() then
    machineSent = false
  elseif not machineSent and st.clock >= (machineTryAt or 0) then
    local m = perfMachine()
    if #m > 0 then
      machineSent = true
      net.send({ type = 'perf_log', lines = m })
    else
      machineTryAt = st.clock + 10           -- (the game's report extension not loaded yet)
    end
  end
  if #lines == 0 then return end
  for _, l in ipairs(lines) do log('I', 'beamngEarth', l) end
  if net.isConnected() then net.send({ type = 'perf_log', lines = lines }) end
end
-- The hitches since the last call: [{ms, at (s), mod = {part = ms}, engine = {subsystem = ms}}].
function M.hitches()
  local out = hitches
  hitches = {}
  return out
end

-- The previous frame's engine tick (ms), 0 without the metrics.
local tickMetrics = {}
local function engineTickMs()
  local dbg = Engine and Engine.Debug
  if not (dbg and dbg.getLastPerformanceMetrics) then return 0 end
  if not pcall(dbg.getLastPerformanceMetrics, tickMetrics) then return 0 end
  return tonumber(tickMetrics.Ticking) or 0
end

-- The 3D map opened or closed: the settings' fixed view distance off or on again (settings.fixedViewM), the horizon's
-- distance set at once (a few booleans a frame). (A field, not a local: this chunk is at LuaJIT's 200-local limit.)
function M.checkMapView()
  local m3 = rawget(_G, 'beamngEarth_map3d')
  local on = (m3 and m3.isActive and m3.isActive()) and true or false
  if on == st.mapViewOn then return end
  local first = st.mapViewOn == nil
  st.mapViewOn = on
  if first then return end          -- (the first frame: only noted, nothing changed)
  local stg = rawget(_G, 'beamngEarth_settings')
  if stg and stg.reapplyView then stg.reapplyView() end
  -- (horizon mode: its distance set again at once; st.visibleDistance otherwise says the level's was changed by it)
  if horizonOn then st.visibleDistance = nil end
  applyHorizon()
end

-- One server message handled, timed and its garbage counted (onUpdate's net queue). A field made once, not a closure
-- a frame (tq263; a field: the 200-local limit). M._netq is only ever the table made above.
function M._netHandle(msg)
  local nq = M._netq
  local m0, kb0 = hitchClock(), collectgarbage('count')
  require('beamngEarth/texdbg').log('msg', msg.type, msg.key or msg.ter or msg.base or msg.texture)
  local ok, err = pcall(onMessage, msg)
  if not ok then log('E', 'beamngEarth', 'message ' .. tostring(msg.type) .. ' failed: ' .. tostring(err)) end
  local dkb = collectgarbage('count') - kb0
  if dkb > 0 then
    local k, types = tostring(msg.type), M._alloc.cur.types
    types[k] = (types[k] or 0) + dkb
  end
  local ms = hitchClock() - m0
  local c = nq.cost[tostring(msg.type)]
  if not c then c = { n = 0, ms = 0, max = 0 }; nq.cost[tostring(msg.type)] = c end
  c.n, c.ms, c.max = c.n + 1, c.ms + ms, math.max(c.max, ms)
  if ms >= 20 then          -- (a hitch's context: perfContext names the message that made a "net" frame)
    local s = nq.lastSlow or {}
    s.type, s.ms, s.at = tostring(msg.type), ms, os.clock()
    nq.lastSlow = s
  end
end

-- Player-vehicle VM callback for rumble.lua's per-wheel contact sensor. The vehicle VM sends only
-- its player car's contact points; all road matching and audio playback stay in the GE VM.
function M.rumbleSensorData(vehicleId, positions)
  local rumble = package.loaded['beamngEarth/rumble']
  if not (rumble and rumble.receiveWheelPositions) then return false end
  return rumble.receiveWheelPositions(vehicleId, positions)
end

local function onUpdate(dtReal, dtSim)
  -- The previous frame has finished using its messages and applying the TerrainBlock.
  M._terrainReleaseIn = (M._terrainReleaseIn or 0) - (dtReal or 0)
  if M._terrainReleaseIn <= 0 then
    M._terrainReleaseIn = 0.5
    M._terrainFiles.release(st, net, terrain)
  end
  M.checkMapView()
  dtReal = dtReal or 0
  local frameMs0 = frameTimer and frameTimer:stopAndReset() or dtReal * 1000
  net.setIdle(not st.inOurLevel and not st.active)
  M._addons.tick(dtReal)       -- the Add-ons page's hand-overs to the game's mod manager (also in the menus)
  if not st.inOurLevel and not st.active then
    -- Other levels and the menus: nothing but the connection to the world server, kept open (on Linux the
    -- launcher's sign that the game still runs, launcher.game_connected; its messages only store what the
    -- server is). The user, 2026-10-20: the mod should be effectively off when not playing the BeamNG.Earth map.
    for _, msg in ipairs(net.update(dtReal)) do
      local ok, err = pcall(onMessage, msg)
      if not ok then log('E', 'beamngEarth', 'message ' .. tostring(msg.type) .. ' failed: ' .. tostring(err)) end
    end
    return
  end
  do    -- (the land's heights a mod asked for past the block: sent while any wait, ground.lua)
    local gm = package.loaded['beamngEarth/ground']
    if gm and gm.dirty then
      local ok, err = pcall(gm.flush)
      if not ok then gm.dirty = false; log('W', 'beamngEarth', 'ground heights: ' .. tostring(err)) end
    end
  end
  do
    local prof = require('beamngEarth/profiler')
    prof.update(frameMs0, marks, st.inOurLevel, net.isConnected(), net.send, prof.enabled and M.heldReason() or nil)
  end
  local hrec = nil
  if frameMs0 > M.HITCH_MS and st.inOurLevel then
    local okH, h = pcall(noteHitch, frameMs0)
    if okH then hrec = h end
  end
  if st.inOurLevel and not st.paused then
    local okP, errP = pcall(perfFrame, frameMs0, hrec)
    if not okP then log('W', 'beamngEarth', 'perf log: ' .. tostring(errP)) end
  end
  prevMarks, marks = marks, prevMarks
  for k in pairs(marks) do marks[k] = nil end
  if M._alloc then M._alloc.markKb = collectgarbage('count') end      -- (the frame's parts start counting here)
  local t = hitchClock()
  postfx.update(st.inOurLevel)
  require('beamngEarth/enginepref').update(st.inOurLevel)      -- (the settings' object detail: our level only)
  local stg = rawget(_G, 'beamngEarth_settings')
  if stg and stg.redirectBigMap then stg.redirectBigMap(st.inOurLevel) end
  seasonlook.update(st.inOurLevel, st.anchor and st.anchor.lat, st.koppen, st.leaf)
  if terrain.wetDirty then pcall(M._rewetBlock) end        -- (the wet streets' step: a flag test otherwise)
  t = mark('ui', t)
  local frameMs = frameMs0
  statusbar.frame(frameMs0)
  if st.inOurLevel and net.isConnected() then
    local stg2 = rawget(_G, 'beamngEarth_settings')
    -- (the 3D map: where the view is, not the car: map3d.lua's target; its screen shows statusbar.location())
    local who = st.player
    local m3 = rawget(_G, 'beamngEarth_map3d')
    if m3 and m3.isActive and m3.isActive() then
      local ms = m3.state()
      if ms.lat then who = { lat = ms.lat, lon = ms.lon } end
    end
    local q = statusbar.request(st.clock, who, not stg2 or not stg2.get or stg2.get('placeNamesOnline') ~= false,
      hudapps.mounted('place') or m3 and m3.isActive and m3.isActive() or false)     -- (the 3D map says it too)
    if q then net.send({ type = 'where', id = q.id, lat = q.lat, lon = q.lon, online = q.online }) end
  end
  if st.commitFrames then M._commitFrame(frameMs) end     -- the commit frame and the two after it
  st.clock = st.clock + dtReal
  if st.randomStart then M._randomLate() end
  -- the governor's frame opens first: its clock is the wall time since the last onUpdate (hptimer)
  local cover = M._loadCover()
  gov:setFarCap(governor.FAR_CAP_MS)    -- (PR #1128's far cap; FAR_CAP_MS 0: off, the old behaviour as a whole)
  gov:setLoading(cover or st.slowFor > SLOW_S)
  gov:setCover(cover and M._cover.GOV)   -- (governor.lua: the cover's budget, frame cap and heavy slots)
  local hybrid = st.inOurLevel and rawget(_G, 'beamngEarth_ghosttraffic')
  if hybrid and not hybrid.wantsFrame() then hybrid = nil end
  gov:beginFrame(farfield.hasWork() or roads.hasWork() or M._trafficvisuals.hasWork() or M._rimPending or (st.active and hybrid ~= nil))
  gov:chargeEngine(engineTickMs())     -- what the engine spent on last frame's new tiles (governor.lua)
  -- The server's messages, in order, up to a budget a frame (NET_BUDGET_MS; NET_BUSY_MS while NET_BUSY_N or more wait;
  -- none while loading), at least one: a burst was handled in one frame, 40-170 ms "net" hitches on a 120 mph drive,
  -- 2026-11-03. The rest waits for the next frames. Each type's cost is kept (M.netCosts).
  do
    local nq = M._netq
    local handle = M._netHandle
    M._alloc.roll(st.clock)
    M._alloc.frame()
    local kbD = collectgarbage('count')
    -- (decoding spread over frames, net.lua; coverDecode times as much a frame in the cover)
    local msgs = net.update(dtReal, cover and nq.coverDecode or nil)
    local dD = collectgarbage('count') - kbD
    local al = M._alloc
    if dD > 0 then al.cur.decode, al.cur.total = al.cur.decode + dD, al.cur.total + dD end
    al.kb = collectgarbage('count')        -- (the decode counted once: not again as the frame's growth)
    for _, msg in ipairs(msgs) do
      if nq.urgent[msg.type] then handle(msg) else nq.q[#nq.q + 1] = msg end
    end
    local waiting = #nq.q - nq.head + 1
    local budget = cover and nq.coverMs or ((waiting >= nq.busyN) and nq.busyMs or nq.budgetMs)
    -- (and at least 1/drainDiv of what waits: under a fixed budget a slower PC's backlog grew for the whole drive)
    local minN, done = math.ceil(waiting / nq.drainDiv), 0
    local n0 = hitchClock()
    while nq.head <= #nq.q do
      local msg = nq.q[nq.head]
      nq.head = nq.head + 1       -- (the slot kept: holes would make #nq.q, where the next ones go, unreliable)
      handle(msg)
      done = done + 1
      if done >= minN and hitchClock() - n0 >= budget then break end
    end
    if nq.head > #nq.q then
      if nq.head > 1 then nq.q, nq.head = {}, 1 end     -- (head 1 over an empty queue: already that, no new table)
    elseif nq.head > 256 then     -- (a lasting backlog: the handled ones dropped, the rest moved to the front)
      local rest = {}
      for k = nq.head, #nq.q do rest[#rest + 1] = nq.q[k] end
      nq.q, nq.head = rest, 1
    end
  end
  do
    local t1 = mark('net', t)
    gov:noteOther(t1 - t)       -- (the messages' time in the frame cap and the engine share's sums: governor.lua)
    t = t1
  end
  if M._restart.phase then M._restartStep() end     -- (a world server restart under way only: srvrestart.lua)
  if not scenetree.MissionGroup then return end -- no level loaded
  tickMotionBlur()

  st.paused = (dtSim or dtReal) <= 0
  local rb = st.rebasing
  if rb then
    -- phase 2 of a rebase is due once its vehicle move reaches this frame's physics step
    if not st.paused then
      rb.wait, rb.waited = rb.wait - 1, rb.waited + 1
    end
    if rb.wait <= 0 then
      finishRebase()
    else
      -- (paused, the rebase waits as long as the pause: the rumble loop is faded out here)
      if st.paused and M._rumble then pcall(M._rumble.update, dtReal, nil, false) end
      drawUi(dtReal)
      return -- positions are in neither frame for decisions this frame
    end
  end
  if st.swap then M._swapStep() end
  local rl = st.refreshLater
  if rl and rl.anchorId == st.anchorId then M._commitRefresh(rl) end    -- (its anchor committed: see 'terrain_refresh')
  if st.recouple then M._recoupleStep() end      -- a rebase's trailers hitched again over a few seconds (rebase.lua)

  updatePlayer(dtReal)
  -- Rebase commits can change the anchor after the previous frame's player sample. Route only with
  -- this frame's position, once the vehicle move has become visible in the matching world frame.
  if st.inOurLevel and not st.lagProbe then
    -- (the 3D map far away: the car, in its own frame; the view passing the destination is no arrival)
    local vf = st.viewFrame
    gps.update(vf and vf.anchor or st.anchor, vf and vf.car or st.player)
    if st.player then require('beamngEarth/roads_driven').update(dtReal, st.player, st.paused) end
  end
  if st.active then
    if not dropHoldFailed and (not st.paused or dropHold.active) then     -- (it runs on while it paused the game)
      local ok, err = pcall(updateDropHold, dtReal)
      if not ok then M._dropHoldOff(err) end
    end
    t = mark('player', t)
    updateWorld(dtReal)
    t = mark('world', t)
    -- the roads before the far tiles: they share the governor's budget and the first to ask gets it; after a
    -- teleport the far field's hundreds of tiles took it frame after frame and the road meshes under the car
    -- came after it had passed (Brasov, Sinaia 2026-10-15: the car drove bare ground)
    -- (the meshes round the car always first; the rest of the place's meshes and the far tiles share what is left
    -- while far tiles wait: governor.lua lanes, roads.lua NEAR_FIRST_M)
    gov.farWait = farfield.importWaiting()
    roads.railsHeld = st.lagProbe ~= nil or st.viewFrame ~= nil
    roads.update(gov, st.anchorId, st.player, M.viewAway(), st.anchor, dtSim or dtReal, dtReal)
    gasstations.update(gov)
    -- the terrain rim skirt: one side's piece a frame at most, charged as 'rim' (rimskirt.step; a flag test when off)
    if M._rimPending then M._rimCall('step', gov) end
    do      -- power plants: nothing while none is held / the plumes have no source (plantstream.lua, plumes.lua)
      local ps, pl = package.loaded['beamngEarth/plantstream'], package.loaded['beamngEarth/plumes']
      local c = st.cam
      if c and ps and ps.active() then ps.update(os.clockhp(), c.x, c.y) end
      if c and pl and pl.active() then pl.update(dtReal, c.x, c.y, c.z) end
    end
    t = mark('roads', t)
    if hybrid then
      hybrid.advanceFrame(dtReal, dtSim, gov)
      t = mark('hybridTraffic', t)
    end
    local rebasePending = st.rebasing ~= nil or (st.pending ~= nil and st.pending.purpose ~= 'teleport')
    farfield.update(gov, (gov.w1 or dtReal * 1000) / 1000, st.cam, st.player, cover or rebasePending)
    t = mark('far', t)
    sea.update(st.anchorId, st.player)
    -- the trees' own Lua time a frame (trees.lua FRAME_MS), more while the world loads, none in a heavy frame or the
    -- quiet frames round it (governor.lua: a heavy frame stays a lone spike). fill (every new shape at once): only the
    -- real fills - a teleport's cover, the level's start - not a stop, where the player sees each first load's frame
    -- (trees.lua NEW_SHAPES_PER_FRAME; PR #1128); with the far cap off, a stop fills as before
    do
      local m0, r0 = trees.made, trees.removed
      -- (within what the governor's frame cap leaves, TREES_MIN_MS at least: governor.lua roomLeft)
      -- (12 ms only in a real cover; a plain stop gets the middle STOP_FRAME_MS, FRAME_MS after a frame over 16 ms)
      local treeMs = trees.FRAME_MS
      if cover then treeMs = trees.LOADING_FRAME_MS
      elseif gov.loading and not (gov.w1 and gov.w1 > trees.STOP_SLOW_FRAME_MS) then treeMs = trees.STOP_FRAME_MS end
      if gov.blocked or gov:isHeavyFrame() then treeMs = 0 end
      if treeMs > 0 and M._cover.GOV then treeMs = math.min(treeMs, math.max(M._cover.TREES_MIN_MS, gov:roomLeft())) end
      local tt0 = hitchClock()
      trees.update(st.anchorId, st.player, M.viewAway(), treeMs, cover or (not gov.farCap and gov.loading), cover)
      gov:noteOther(hitchClock() - tt0)
      if trees.made ~= m0 or trees.removed ~= r0 then           -- (a slow frame's context: perfsummary.lua)
        M._psum.mod.note('trees')
        if trees.passNew and trees.passNew() > 0 then M._psum.mod.note('treeShapes') end
      end
    end
    pcall(ambience.update, st.anchorId, sea)      -- (sound never stops the world's updates)
    pcall(pumpjacks.update)
    pcall(nightlights.update)
    t = mark('sea+trees', t)
    local pb = nil
    if st.block then
      pb = st.parkBox or {}
      st.parkBox = pb
      pb[1], pb[2], pb[3], pb[4] = lattice.groundBox(st.block.cx, st.block.cy)
    end
    if not fociBroken then
      local sinks = M._fociSinks        -- (made again only if a module's function changed: no table a frame)
      if not sinks or sinks[1] ~= roads.setFoci or sinks[2] ~= trees.setFoci then
        sinks = { roads.setFoci, trees.setFoci }; M._fociSinks = sinks
      end
      local ok, err = pcall(collisionfoci.update, dtReal, sinks, extraFoci)
      if not ok then fociBroken = true; log('E', 'beamngEarth', 'collision foci: ' .. tostring(err)) end
      t = mark('foci', t)
      ok, err = pcall(terrainpatch.update, dtReal, st.anchorId, collisionfoci.last, st.player, pb, net.send)
      if not ok then fociBroken = true; log('E', 'beamngEarth', 'terrain patches: ' .. tostring(err)) end
      ok, err = pcall((M._spaceclouds or M._lazy('spaceclouds')).update, dtReal, st.anchor, st.anchorId, net.send)
      if not ok then log('E', 'beamngEarth', 'space clouds: ' .. tostring(err)) end
      ok, err = pcall((M._globe or M._lazy('globe')).update, dtReal, st.anchor, st.anchorId, net.send)
      if not ok then log('E', 'beamngEarth', 'globe: ' .. tostring(err)) end
      ok, err = pcall(farcars.update, dtReal)
      if not ok then fociBroken = true; log('E', 'beamngEarth', 'far cars: ' .. tostring(err)) end
      t = mark('farcars', t)
    end
    parking.update(st.anchorId, not (st.player and st.player.camera) and st.player or nil, pb, gov)  -- (no car: none parked)
    t = mark('parking', t)
    -- (the detail keep-up recorder, a debug switch: tools/keepup.py starts it; nothing loads it otherwise)
    if package.loaded['beamngEarth/keepup'] and package.loaded['beamngEarth/keepup'].on then
      pcall(package.loaded['beamngEarth/keepup'].tick, st)
    end
    navgraph.update(st.anchorId, pb, gov)
    t = mark('navgraph', t)
    do
      local ok, err = pcall((M._rumble or M._lazy('rumble')).update, dtReal, navgraph.currentGraph(), not st.paused)
      if not ok then log('W', 'beamngEarth', 'rumble strips: ' .. tostring(err)) end
    end
    t = mark('rumble', t)
    do                              -- (traffic over the limit as the country drives: speeding.lua)
      local ok, err = pcall((M._speeding or M._lazy('speeding')).update, dtReal, navgraph.currentGraph())
      if not ok then log('E', 'beamngEarth', 'speeding: ' .. tostring(err)) end
    end
    t = mark('speeding', t)
    do                               -- (road grip: its once-a-second check; loaded by a snowstate or a wet road shown)
      local wm = M._winter or package.loaded['beamngEarth/winter']
      if wm then
        local ok, err = pcall(wm.update, dtReal)
        if not ok then log('E', 'beamngEarth', 'winter: ' .. tostring(err)) end
      end
    end
    (M._minimaproads or M._lazy('minimaproads')).update(navgraph.currentGraph())
    t = mark('minimaproads', t)
    do
      local ok, err = pcall(M._trafficvisuals.update, dtReal, dtSim, st, pb, gov)
      if not ok then M._trafficvisuals.reset(); log('E', 'beamngEarth', 'distant traffic: ' .. tostring(err)) end
    end
    t = mark('trafficvisuals', t)
    updateSky(dtReal)
    updateGuard()
    M._deckGuardStep(dtReal, dtSim)
    t = mark('sky', t)
  end
  drawUi(dtReal)
  t = mark('draw', t)
  if not M._mpMarked then M._mpMarked = true; pcall(mpsession.setMark, mark, hitchClock) end
  updateBeamMP(dtReal)
  t = mark('beammp', t)
  groundcover.setLatitude(st.anchor and st.anchor.lat)    -- (the grass's season: the hemisphere)
  -- Lua garbage collection pacing (gcpace.lua): the engine's full collections kept out of play, after the frame's own
  -- work; hidden frames (the loading cover, paused, the 3D map) may take the unavoidable one
  if st.inOurLevel and not M._gcBroken then
    local m3 = rawget(_G, 'beamngEarth_map3d')
    local hidden = M._loadCover() or st.paused or (m3 and m3.isActive and m3.isActive()) or false
    local okG, errG = pcall(M._gcpace.update, st.clock, hidden)
    if not okG then M._gcBroken = true; log('E', 'beamngEarth', 'gc pacing: ' .. tostring(errG)) end
    mark('gc', t)
  end
end

-- After physics, before rendering (main.lua:819-824): measure when a rebase's vehicle move became
-- visible. Hook order relative to core_camera does not matter here; this only measures.
M._devbuild = require('beamngEarth/devbuild')    -- the development build's notice (a field: the 200-local limit)
M._navhud = require('beamngEarth/navhud')        -- turn-by-turn on screen and by ear (gpsVoice.js calls its chime)
M._pacer = require('beamngEarth/framepacer')    -- even frame pacing (fields: the main chunk's 200-local limit)
M._enginepatches = require('beamngEarth/enginepatches')   -- the engine patches' states (warned once when not applied)
function M._epWarn(title, text)
  local gh = rawget(_G, 'guihooks')
  if gh and gh.trigger then
    local i18n = require('beamngEarth/i18n')   -- (literal: a toast is BBCode + a Vue template)
    pcall(gh.trigger, 'toastrMsg', { type = 'warning', title = i18n.literal(title), msg = i18n.literal(text),
      config = { timeOut = 30000 } })
  end
end
M._gcpace = require('beamngEarth/gcpace')       -- Lua garbage collection pacing (onUpdate)
M._paceClock = stopwatch.clock()
local function onPreRender(dtReal, dtSim)
  -- frame pacing (framepacer.lua: only where the engine patch dtsmooth is not applied): our level, playing (not
  -- paused, not loading), not BeamMP
  local now = M._paceClock()
  if M._paceLast then
    local on = st.inOurLevel and (dtSim or 0) > 0 and not gov.loading and not beammp.inSession()
      and M._pacer.active(now / 1000)
    if on then
      local wait = M._pacer.step(now - M._paceLast)
      if wait > 0 then
        pcall(M._pacer.sleep, wait)
        local t = M._paceClock()
        M._pacer.slept(wait, t - now)     -- (a coarse system timer: every sleep overshoots; pacing then stops)
        now = t
      end
    else
      M._pacer.reset()
    end
  end
  M._paceLast = now
  local probe = st.lagProbe
  if not probe then return end
  if moveVisible(probe) then
    st.lagProbe = nil
    if probe.frames ~= rebaseLag then
      log('W', 'beamngEarth', string.format('rebase: vehicle move became visible after %d frame(s), expected %d; '
        .. 'using %d from now on (this rebase may have shown one mismatched frame)', probe.frames, rebaseLag, probe.frames))
    else
      log('I', 'beamngEarth', 'rebase: vehicle move visible after ' .. probe.frames .. ' frame(s), as scheduled')
    end
    rebaseLag = math.min(probe.frames, 3)
    st.lastMoveLag = probe.frames
  elseif (dtSim or dtReal or 0) > 0 then
    probe.frames = probe.frames + 1
    if probe.frames > LAG_PROBE_FRAMES then
      st.lagProbe = nil
      log('W', 'beamngEarth', 'rebase: vehicle move not visible after ' .. LAG_PROBE_FRAMES .. ' frames')
    end
  end
end

-- The game's UI state (pause menu, loading screens): the credits hide in the pause menu.
local function onUiChangedState(toState, fromState)
  credits.setUiState(toState)
end

------------------------------------------------------------------------------------------
-- level lifecycle

-- The state the connection holds, kept over a level's start / end (resetState): the hello comes at the main menu, so
-- the server's start-time settings and its restart capability (the settings page's "Restart world server") must
-- outlive the level that starts after it, or the page never offers the button (the user, 2026-11-15).
-- (userDirMismatch: the server's profile mismatch is the connection's, as its restart capability: a level start on the
-- same socket keeps it; a disconnect clears it, core's onDisconnect. Codex r279-round2 P2)
M._CONN_KEYS = { 'sessionId', 'nextRequestId', 'mapPort', 'startSettings', 'startFixed', 'restartable',
  'userDirMismatch' }
function M._resetKeepingConnection()
  local keep = {}
  for _, k in ipairs(M._CONN_KEYS) do keep[k] = st[k] end
  resetState()
  for k, v in pairs(keep) do st[k] = v end
end

local function onLevelStart()
  -- the connection outlives levels: keep its session, the request id sequence and the rest of its hello
  M._resetKeepingConnection()
  -- (this level's world is of the LIVE connection's map data release, or of the next hello's: releasepin.lua)
  M._relpin.levelStart(M._relpinState)
  pcall(mpsession.setRelease, M._relpin.pinned(M._relpinState))
  farfield.forget()
  terrain.onLevelChanged()
  st.inOurLevel = getCurrentLevelIdentifier() == LEVEL_ID
  -- (the stock terrain query answers the drawn ground past the block on our level, for other mods: ground.lua)
  pcall(require('beamngEarth/ground').setLevel, st.inOurLevel)
  -- the window opens by itself only in our level; elsewhere use beamngEarth_core.toggleUI(). With
  -- the pause-menu settings page it is a compact HUD, hidden unless the settings show it.
  ui.visible = st.inOurLevel and not settings.hudHiddenAtStart()
  groundcover.enginePatch(st.inOurLevel)
  if st.inOurLevel then M._enginepatches.levelStart(os.time()) else M._enginepatches.levelEnd() end
  M._psum.epDone, M._psum.epAt = false, 0
  M._gcpace.reset()               -- (the level's load ran full collections of its own: estimate afresh)
  if M._roadstate then M._roadstate.reset(); M._stopRoadState() end
  if not st.inOurLevel then return end
  -- the player's traffic / parked cars choice, before freeroam spawns them on a map without our roads yet
  navgraph.takeChoice(rawget(_G, 'freeroam_freeroam') and freeroam_freeroam.spawningOptionsHelper)

  activateWorld()
  -- the connected server's shape materials (its hello came at the main menu, before this level's objects)
  if lastHello and lastHello.prewarm then roads.prewarm(lastHello.prewarm) end
  -- the last session's tree shapes loaded now, under the loading screen (trees.prewarmSaved)
  do
    local okW, nW = pcall(trees.prewarmSaved)
    if not okW then log('W', 'beamngEarth', 'tree shapes prewarm: ' .. tostring(nW))
    elseif nW > 0 then log('I', 'beamngEarth', 'tree shapes prewarmed: ' .. nW) end
  end
  -- Something to stand on until the first anchor arrives (our level has no GroundPlane).
  local ok, err = terrain.loadFlat()
  if ok then
    st.flat = true
    be:reloadCollision()
    st.placeFrames, st.placeZ = PLACE_DELAY_FRAMES, 1.0
  else
    setStatus('Flat terrain failed: ' .. tostring(err))
  end
  if net.isConnected() then
    -- the level took every tile object: the server forgets what it sent this connection (its geotiles are kept as
    -- sent across anchors), else after another level and back the roads and buildings stayed missing until a
    -- teleport (game perf report 2026-11-12, #10; a no-op for the connection's first level)
    net.send({ type = 'world_reset' })
    M._trafficvisuals.session(st.sessionId, lastHello and lastHello.trafficVisuals == M._trafficvisuals.PROTO)
    st.autoTeleportDone = true
    startTeleport()
  end
end

local function onClientStartMission()
  onLevelStart()
end

-- After the game's own freeroam setGameState (lua/ge/main.lua clientPostStartMission): our level gets the ".Earth" app
-- layout (type beamngEarth: the player's own choice for that type, if any, is kept by the UI's layout map).
M.APP_LAYOUT = 'beamngEarth'
local function onClientPostStartMission(levelPath)
  if type(levelPath) ~= 'string' or not levelPath:find('/' .. LEVEL_ID .. '/', 1, true) then return end
  require('beamngEarth/cliffcontact').onMissionStart()
  local gs = rawget(_G, 'core_gamestate')
  if gs and gs.setGameState then pcall(gs.setGameState, 'freeroam', M.APP_LAYOUT, 'freeroam') end
end

-- BeamMP finished joining a server (its own hook): the combined app layout (beammp.lua); the first pose asks where
-- the others are (mpsession.lua).
function M.onBeamMPPostJoin() beammp.onPostJoin(); mpsession.onPostJoin() end

-- BeamMP left the server (its own hook): the other players' cars we deactivated back on; the player's own copy of the
-- mod back on once the session is over (beammp.lua).
function M.onBeamMPServerLeave() pcall(beammp.onServerLeave); pcall(mpsession.reset) end

-- The UI apps (ui/modules/apps/BeamNGEarth*) say when they are on screen: hudapps.lua.
function M.hudApp(name, on) return hudapps.setMounted(name, on) end

-- Before the level loads (freeroam spawns its traffic at camera-ready, which can come before our
-- onClientStartMission): the player's traffic choice, for our level only. And the place the level start will teleport
-- to is told to the server, which loads it while the level loads (earthd preload_place): what the server read itself
-- (startplace.py) is from before the player chose in the level select. Not in BeamMP (the start goes to the others).
local function onClientPreStartMission(levelPath)
  if type(levelPath) == 'string' and levelPath:find('/' .. LEVEL_ID .. '/', 1, true) then
    navgraph.takeChoice(rawget(_G, 'freeroam_freeroam') and freeroam_freeroam.spawningOptionsHelper)
    if not beammp.inSession() and not st.releaseHold then
      local ok, lat, lon = pcall(M._startPlace)
      if ok and tonumber(lat) and tonumber(lon) then pcall(M.preloadPlace, tonumber(lat), tonumber(lon)) end
    end
  end
end

local function onClientEndMission()
  if be and be.queueAllObjectLua then
    be:queueAllObjectLua([[
      if beamngEarth_maneuverClearance then extensions.unload('beamngEarth_maneuverClearance') end
      if beamngEarth_oncomingClearance then extensions.unload('beamngEarth_oncomingClearance') end
    ]])
  end
  notePlayerPos(true)
  pcall(require('beamngEarth/ground').setLevel, false)
  hudapps.unhookCityZone()
  hudapps.unhookMinimapNorth()
  require('beamngEarth/minimaproads').unhook()
  require('beamngEarth/minimapview').unhook()
  levelinfo.unhookSpawnPois()
  postfx.restore()
  require('beamngEarth/enginepref').restore()
  pcall(terrainpatch.clear)
  pcall(require('beamngEarth/spaceclouds').clear)
  pcall(require('beamngEarth/globe').clear)
  pcall(gasstations.reset)
  pcall(farcars.reset)
  pcall(mpsession.reset)
  gps.reset()
  pcall(function() require('beamngEarth/roads_driven').save(true) end)
  do local stg = rawget(_G, 'beamngEarth_settings') if stg and stg.redirectBigMap then stg.redirectBigMap(false) end end
  seasonlook.restore()
  -- runs before the level deletes its objects (server/server.lua:19 vs :34): delete the far tiles
  -- ourselves first, so their per-tile materials (not level objects) can go after them
  farfield.clear()
  if M._rim then M._rimCall('clear', true) end      -- (the rim's objects, then its material)
  M._rimLastGen = nil
  horizon.restoreSky() -- M1h: the level's sky planet radius (its LevelInfo goes with the level)
  groundcover.reset() -- its objects go with the level
  groundcover.enginePatch(false)
  M._swapTeardown()     -- (a generation swap under way: its hold released, nothing of it left)
  M._restartTeardown()  -- (a world server restart's hold released)
  roads.reset()
  sea.reset()
  if st.inOurLevel then pcall(trees.saveShapes, true) end    -- (the next level start warms them: prewarmSaved)
  trees.reset()
  ambience.reset()
  pumpjacks.reset()
  require('beamngEarth/windturbines').reset()
  require('beamngEarth/turbinestream').reset()
  M._plantstream().reset()
  do local pl = package.loaded['beamngEarth/plumes']; if pl then pl.reset() end end
  nightlights.reset()
  parking.reset()
  navgraph.reset()
  M._trafficvisuals.reset()
  if M._rumble then M._rumble.reset() end       -- (its sounds loop until stopped)
  M._resetKeepingConnection()
end

local function onExtensionLoaded()
  log('I', 'beamngEarth', 'beamngEarth_core loaded')
  groundcover.enginePatch(false)    -- a flag a crashed game left: stock until our level starts
  M._setCloudCtl(false)
  pcall(function()
    local ctl = '/temp/beamngearth_clouds_ctl'
    if FS and FS:fileExists(ctl) then FS:removeFile(ctl) end
  end)
  -- the level select's spawn points: the saved places (levelinfo.lua), from the main menu on
  pcall(places.list)
  pcall(places.syncLevel)
  -- the rimSkirt setting read now: a core-only reload while settings stays loaded gets no APPLY call (v3)
  M._rimFromSettings()
  -- loaded while a level is already running (e.g. extensions.reload from the console)
  if scenetree.MissionGroup and getCurrentLevelIdentifier() then onLevelStart() end
end

-- The places file changed on disk (the player edited it, or our own save): read it again, so the level select's spawn
-- points follow (levelinfo.lua writes only when they changed).
local function onFilesChanged(files)
  for _, f in pairs(type(files) == 'table' and files or {}) do
    local name = type(f) == 'table' and f.filename or nil
    if type(name) == 'string' and name:lower() == places.FILE:lower() then
      local ok, err = pcall(places.load)
      if not ok then log('W', 'beamngEarth', 'places: reload failed: ' .. tostring(err)) end
      pcall(places.syncLevel)
      return
    end
  end
end
M.onFilesChanged = onFilesChanged

local function onExtensionUnloaded()
  pcall(require('beamngEarth/ground').setLevel, false)     -- (the stock terrain query back)
  M._trafficvisuals.reset()
  if M._rumble then pcall(M._rumble.reset) end
  hudapps.unhookCityZone()
  hudapps.unhookMinimapNorth()
  require('beamngEarth/minimaproads').unhook()
  require('beamngEarth/minimapview').unhook()
  levelinfo.unhookSpawnPois()
  groundcover.enginePatch(false)
  farfield.clear()
  if M._rim then M._rimCall('clear', true); M._rim.active = false end
  M._rim, M._rimPending, M._rimLastGen = nil, false, nil
  M._swapTeardown()     -- (a generation swap under way: its hold released, nothing of it left)
  M._restartTeardown()  -- (a world server restart's hold released)
  roads.clear()
  pcall(function() require('beamngEarth/roads_driven').reset() end)
  sea.clear()
  trees.clear()
  ambience.clear()
  terrain.delete()
  if lastHello and lastHello.terrainFiles == 1 then net.send({ type = 'terrain_release', unloaded = true }) end
  net.close()
  -- M1h: the level stays loaded; give it back its sky and view distance
  horizon.restoreSky()
  if st.visibleDistance and horizon.setVisibleDistance(VISIBLE_DISTANCE) then st.visibleDistance = nil end
end

------------------------------------------------------------------------------------------
-- public / console API

-- kind: 'teleport' (M.teleport) or 'start' (the level start's), for the recent places list; 'tool'
-- (M.teleport with opts.record == false: test tools like tools/benchmark.lua) is not recorded
teleportTo = function(lat, lon, name, kind, heading)
  pcall(M._psum.mod.teleport)
  st.startHeading, st.headingFor = nil, nil   -- (only "Where you left off" sets the car's heading: the start's, below)
  lat, lon = tonumber(lat), tonumber(lon)
  if not lat or not lon or lat < -90 or lat > 90 or lon < -180 or lon > 180 then
    setStatus('Teleport: invalid lat/lon', "settings.status.invalidTeleportCoordinates")
    return false
  end
  ui.setLatLon(lat, lon)
  -- BeamMP: next to other players, onto their anchor (their tiles are ours: built once for the group, peerwork.py)
  local aLat, aLon, place, cx, cy = lat, lon, nil, 0, 0
  local okA, adLat, adLon = pcall(mpsession.adoptAnchor, lat, lon)
  if okA and adLat then
    local x, y = geodesy.newAnchor(adLat, adLon):geodeticToEnu(lat, lon, 0)
    aLat, aLon, place = adLat, adLon, { x = x, y = y }
    cx, cy = follow.target(x, y, 0, 0)
    log('I', 'beamngEarth', string.format('teleport onto the anchor %.5f, %.5f (%.0f, %.0f there)', aLat, aLon, x, y))
  elseif M.SNAP_TELEPORTS then
    -- the anchor on its grid (geodesy.snapAnchor), the car at its real spot in that frame: the server's revisit cache
    -- keeps what it built per anchor, so a place visited again (a game started where it was left) loads from it
    local sLat, sLon = geodesy.snapAnchor(lat, lon)
    if sLat ~= lat or sLon ~= lon then
      local x, y = geodesy.newAnchor(sLat, sLon):geodeticToEnu(lat, lon, 0)
      aLat, aLon, place = sLat, sLon, { x = x, y = y }
      cx, cy = follow.target(x, y, 0, 0)
    end
  end
  st.placeSnapped = place ~= nil and not (okA and adLat)
  st.deckWanted = kind == 'teleport' and not (okA and adLat)     -- (up onto a bridge's deck: deckCheck)
  st.teleportRetry = nil       -- (a new teleport replaces a failed one's retry)
  st.deckWait, st.floorWait, st.floorZ = nil, nil, nil     -- (and ends the last one's waits)
  if requestAnchor(aLat, aLon, 'teleport', cx, cy, place) then
    -- (degrees clockwise from true north) for this request only: taken when its anchor commits (commitTeleport), so a
    -- placement before that (the level start's flat ground) or another request never uses it (Codex on 2ffc2fcc)
    local h = places.validHeading(heading)
    st.headingFor = h and st.pending and { requestId = st.pending.requestId, heading = h } or nil
    setStatus(string.format('Preparing terrain at %.5f, %.5f ...', lat, lon), "settings.status.prepareTerrain", {coordinates = string.format('%.5f, %.5f', lat, lon)})
    loadprogress.reset()
    loadprogress.start(st.clock)        -- the bar says "Loading" from now (loadprogress.lua)
    parking.onTeleport()
    navgraph.onTeleport()
    M._trafficvisuals.onTeleport()
    do local ok, err = pcall(farcars.onTeleport) if not ok then log('W', 'beamngEarth', 'far cars: ' .. tostring(err)) end end
    pcall(mpsession.onTeleport)      -- (BeamMP: the camera is ours to put at the target, commitTeleport)
    do local w = rawget(_G, 'beamngEarth_weather') if w and w.onTeleport then pcall(w.onTeleport) end end   -- (wet roads stay behind)
    do local wm = package.loaded['beamngEarth/winter'] if wm and wm.onTeleport then pcall(wm.onTeleport) end end   -- (the origin's road state too)
    do local rsm = package.loaded['beamngEarth/roadstate'] if rsm then pcall(rsm.onTeleport) end end
    if kind ~= 'tool' then
      statusbar.reset()
      local ok, err = pcall(places.noteTeleport, lat, lon, name, kind)
      if not ok then log('W', 'beamngEarth', 'recent places: ' .. tostring(err)) end
    end
    return true
  end
  return false
end

-- Move the world's origin to (lat, lon) where the player is (BeamMP: every player of a group shares one anchor,
-- beammp.lua). The same smooth two-phase change as a rebase (commitRebase), asked as a resync so it commits as soon as
-- the server has it ready; the terrain centred where the player will be in the new frame. False if one is under way,
-- the server is not connected or the anchor is already that one.
function M.rebaseTo(lat, lon, purpose)
  lat, lon = tonumber(lat), tonumber(lon)
  if not lat or not lon then return false, 'bad lat/lon' end
  if not st.anchor then return false, 'no anchor' end
  if st.pending then return false, 'anchor request under way (' .. tostring(st.pending.purpose) .. ')' end
  if st.rebasing then return false, 'rebase under way' end
  if not net.isConnected() then return false, 'server not connected' end
  if math.abs(st.anchor.lat - lat) < 1e-9 and math.abs(st.anchor.lon - lon) < 1e-9 then return false, 'same anchor' end
  if purpose == 'view' then return requestAnchor(lat, lon, 'view', 0, 0) end
  local pl = st.player
  local x, y, z = 0, 0, 0
  if pl then x, y, z = pl.x, pl.y, pl.z end
  local nx, ny = st.anchor:worldTransformTo(geodesy.newAnchor(lat, lon), x, y, z):apply(x, y, z)
  local cx, cy = follow.target(nx, ny, pl and pl.vx or 0, pl and pl.vy or 0)
  return requestAnchor(lat, lon, 'resync', cx, cy)
end

-- name (optional): the place's name for the recent places (places.lua; the settings page's Go);
-- opts (optional): { record = false } keeps it out of the recent places (test tools)
-- (tests: the level start's own teleport, with the heading "Where you left off" saved)
function M._teleportTo(...) return teleportTo(...) end
function M.teleport(lat, lon, name, opts)
  local kind = (type(opts) == 'table' and opts.record == false) and 'tool' or 'teleport'
  return teleportTo(lat, lon, name, kind)
end

function M.toggleUI() ui.visible = not ui.visible end

-- The session's terrain block size (docs/V1_4_SPEC.md 3.5, M4): 1024 (v1.3.1) or 512, from the
-- server's hello.blockSize. Sets the lattice, the terrain-follow table, the importMaps layer / flat
-- maps and the rebase staleness rule together. Returns the size in use and whether `size` was valid.
function M.setBlockSize(size, square)
  local n, ok, width = lattice.configure(tonumber(size), tonumber(square))
  follow.configure()
  terrain.configure(n)
  rebase.configure(width)
  blockSize = n
  return n, ok
end

-- Who draws the near ground: 'mesh' (far tiles; the TerrainBlock is physics-only, render disabled),
-- 'detail' (the mesh layout with the block drawn: aerial photo base, surface textures; 2026-10-12) or
-- 'terrain' (v1.2; anything else). Set by the server's hello; callable from the console to test.
local rawView = false
-- Detail mode, a block without its photo (a provisional block at speed, its photo later: block_base): true showed the
-- far tiles at their own height as the ground instead of the block's flat base (7fd80cff, "far-field ground instead of
-- brown"), but they are not the ground the car drives on: L-1 tiles 4 m apart, graded where a provisional block is not,
-- coarse ones not split yet; the car drove through them (the user, 2026-11-21: "im driving through the old lod terrain
-- sometimes with the solid ground being under it"). false: the block is drawn (its flat base until the photo comes) and
-- the far tiles under it covered as with a photo.
M.PHOTOLESS_FAR_GROUND = false
function M._groundRender()
  local tiles = rawView or (nearVisual == 'detail' and st.photoMissing == true and M.PHOTOLESS_FAR_GROUND)
  farfield.setRawView(tiles)
  terrain.setRenderEnabled(nearVisual == 'terrain' or (nearVisual == 'detail' and not tiles))
end

function M._blockPhotoInstalled(base)   -- (base: the photo's path; nil or false: the level's flat base)
  if nearVisual ~= 'detail' then return end
  st.photoMissing = not base
  M._baseLater = nil
  M._groundRender()
end

function M.setNearVisual(mode)
  nearVisual = (mode == 'mesh' or mode == 'detail') and mode or 'terrain'
  farfield.setNearVisual(nearVisual)
  M._groundRender()
  return nearVisual
end

-- Detail mode, dev tools: on = show the raw data (the far tiles, aerial photo on the DEM) instead of the
-- generated near ground (the drawn block), for before / after captures. No server round trip: the tiles
-- under the block are loaded anyway (hidden or sunk). Returns the state.
function M.setRawView(on)
  rawView = on and true or false
  M._groundRender()
  return rawView
end

function M.rawView() return rawView end

function M.nearVisualMode() return nearVisual end

-- Horizon mode (docs/V1_4_SPEC.md 3.6 M1h), from the server's hello.horizon: the view distance follows
-- the far-field radius (setFarRadius, from status.radius) and the sky uses the tiles' planet radius.
-- Off restores both. Returns the mode in use.
function M.setHorizon(on)
  horizonOn = on and true or false
  if not horizonOn then farRadius = nil end
  applyHorizon()
  return horizonOn
end

-- The settings' view distance went back to the real horizon (settings.lua applyViewDistance): the horizon's
-- distance set again now (its hysteresis compares with the last one set here, which the fixed distance replaced).
function M.refreshHorizon()
  st.visibleDistance = nil
  applyHorizon()
end

-- The server's far-field radius in metres (status.radius, horizon mode). Returns the view distance in use.
function M.setFarRadius(m)
  farRadius = tonumber(m)
  applyHorizon()
  return st.visibleDistance or VISIBLE_DISTANCE
end

-- Origin rebase distance in metres (2000-25000, default 10000). Returns the value in use.
function M.setRebaseDistance(m)
  local d = rebase.setDistance(m)
  log('I', 'beamngEarth', 'rebase distance ' .. d .. ' m')
  return d
end

-- Far-tile streaming budget per frame in ms (the governor's target, 1-4 ms; default 2). Returns the value in use.
function M.setFarBudget(ms)
  return gov:setTarget(ms)
end

-- The connected server's hello (its version and options; nil before one arrived), for the reports.
function M.serverHello()
  if not lastHello then return nil end
  local c = {}
  for k, v in pairs(lastHello) do c[k] = v end
  return c
end

-- The optional APIs the connected app answers (its hello's apiCaps; nil before a first hello). Kept across a disconnect: api.lua hides them until the current transport's hello is in (net.isReady).
function M.apiCaps()
  if not M._apiCaps then return nil end
  local c = {}
  for i, v in ipairs(M._apiCaps) do c[i] = v end
  return c
end

-- The once-per-second drive sample needs only these fields. Full snapshots stay at the profile endpoints.
function M.profileSample()
  local p, far = st.player, farfield.brief(true)
  far.done = nil
  return { lat = p and p.lat, lon = p and p.lon, far = far, trees = trees.itemCount(),
    sea = sea.status().tiles, pacerWait = M._pacer.stats().wait }
end

function M.status()
  return dumps({ net = net.state(), lastError = net.lastError, session = st.sessionId, active = st.active,
    inOurLevel = st.inOurLevel, nearVisual = nearVisual, rawView = rawView, terrainRendered = terrain.isRenderEnabled(),
    anchorId = st.anchorId, anchorKey = st.anchorKey, pending = st.pending and st.pending.purpose,
    block = st.block, terrainPending = st.terrainPending and { st.terrainPending.cx, st.terrainPending.cy },
    followWait = st.followWait, commits = st.commits,
    followHeld = st.followHeld, followHolds = st.followHolds, groundAhead = st.groundAhead and st.groundAhead.z,
    baseRefreshes = st.baseRefreshes,
    rebaseDistance = rebase.distance, lastFollowMs = st.lastFollowMs, lastRebaseMs = st.lastRebaseMs,
    lastRebaseWaitFrames = st.lastRebaseWait, rebaseLag = rebaseLag, lastMoveLag = st.lastMoveLag, player = st.player, far = farfield.stats(), governor = gov:snapshot(), status = st.status,
    serverBacklog = st.serverBacklog, followCount = st.followCount, rebaseCount = st.rebaseCount,
    cells = crossover.cells(), blockSize = blockSize, anchorLatency = st.anchorLatency,
    terrainLatency = st.terrainLatency, horizon = horizonOn, farRadius = farRadius,
    visibleDistance = st.visibleDistance or VISIBLE_DISTANCE, banner = banner.current().id, guard = st.guard.mode,
    sessions = M._terrainFiles.sessions(roads.allHeldSessions()), tileSession = farfield.session(), sea = sea.status(), trees = trees.status(), ambience = ambience.status(),
    trafficAdaptive = navgraph.trafficStatus(), pacer = M._pacer.stats() })
end

-- The connection state line (the settings page shows it): the banner's { id, level, text } (text
-- 'World server connected' while all is well) and the edge guard's mode.
function M.banner()
  local b = banner.current()
  return { id = b.id, level = b.level, text = banner.line(), guard = st.guard.mode }
end

-- net.close() drops its '_disconnected' event, so reset the connection state here.
function M.reconnect()
  net.close()
  onMessage({ type = '_disconnected', error = 'reconnect requested' })
end

-- The credits line in use (the settings page shows it).
function M.attribution() return attributionText(farfield.stats()) end
-- The map's credits by area: { imagery = [[credit, w, s, e, n] or [credit]], other = credit } or nil.
function M.creditsByArea()
  if not serverCreditsByArea then return nil end
  return { imagery = serverCreditsByArea, other = serverOtherCredits or '' }
end

-- The on-screen data credits in use: the server's (near + far), else the attribution line.
function M.credits() return credits.text(creditsFallback) end
-- The update the server found on GitHub ({ current, latest, url }) or nil (settings page).
function M.updateInfo() return updateInfo end

-- The download cache (server cache.py), for the settings page: the last usage the server sent (nil
-- before any: no server, or one without a cache), and the page's requests to the server: the size cap
-- in GB (0 = unlimited), a clear (answered with clearedBytes), fresh usage numbers. Each returns
-- whether it went out (false without a server session; a clear also needs the server's numbers, and
-- says why it did not go out).
-- Only the server's explicit startup opt-in can expose Dynamic cliffs controls.
function M.cliffsAvailable() return M._cliffsAvailable == true end
-- The world map's "Cliff placement" overlay: only with cliffs available (BNE_CLIFFS) or the server's BNE_CLIFFS_DEBUG.
function M.cliffDebugAvailable() return M._cliffsAvailable == true or M._cliffsDebug == true end

function M.cacheState() return cacheInfo end
local function cacheReady() return net.isConnected() and st.sessionId ~= nil end
function M.cacheSetCap(gb)
  if not cacheReady() then return false end
  net.send({ type = 'cache', capGb = gb })
  return true
end
function M.cacheClear()
  if not cacheReady() then return false, 'server not connected' end
  -- a server without a cache sends no 'cache' after hello and would never answer the clear
  if not cacheInfo then return false, 'the server has no download cache' end
  net.send({ type = 'cache', clear = true })
  return true
end
function M.cacheQuery()
  if not cacheReady() then return false end
  net.send({ type = 'cache' })
  return true
end

-- The world server's memory (settings page): the last numbers the server sent (nil before any), a request for fresh
-- ones, and the page's Max RAM (GB, 0 Auto) sent when it differs from the server's (the page's own applyAll does not
-- override a limit the server was started with until the player changes it)
function M.memoryState() return M._memoryInfo end
function M.memoryQuery()
  if not cacheReady() then return false end
  net.send({ type = 'memory' })
  return true
end
function M.memorySetLimit(gb)
  local m = M._memoryInfo
  if not cacheReady() or not m or m.setting == gb then return false end
  net.send({ type = 'memory', limitGb = gb })
  return true
end

-- The settings page's paths (server apppaths.py, kept for the app's next start): what = 'cache' (the download cache's
-- folder) or 'beammp' (the BeamMP launcher), chosen in the system's own window (pick) or typed (path); without what,
-- the paths only. The answer is an app_paths (appPathState().answers + 1).
function M.appPathState() return appPaths end
function M.appPath(what, pick, path)
  if not cacheReady() then return false, 'server not connected' end
  if not what then net.send({ type = 'app_path' })
  elseif pick then net.send({ type = 'app_path', what = what, pick = true })
  else net.send({ type = 'app_path', what = what, path = tostring(path or '') }) end
  return true
end

-- A destination picked on the world map (its "Teleport here?" box, a search result): the server fetches its elevation
-- tiles and map cells in the background before the teleport is confirmed (earthd preload_place; the fastest world
-- generators load the destination ahead, the user 2026-11-11: "sub second world gen, even with clear cashe").
-- hover: a search result, saved or recent place the pointer rests on (the map's PRELOAD_HOVER_MS): the light part only
-- (earthd Server.preload "hover").
function M.preloadPlace(lat, lon, hover)
  if not net.isConnected() or type(lat) ~= 'number' or type(lon) ~= 'number' then return false end
  net.send({ type = 'preload_place', lat = lat, lon = lon, hover = hover and true or nil })
  return true
end

-- The world map's search box: addresses and places from the server (geocode.py); the answer is geocode_result.
function M.requestGeocode(id, q, lat, lon, full)
  if not net.isConnected() then return false end
  net.send({ type = 'geocode', id = id, q = q, lat = lat, lon = lon, full = full and true or nil })
  return true
end
-- Power plants (plantstream.lua, plumes.lua; the "Power plants" setting): the stream's module, set up once (its
-- collision through the roads' rebuild, the plumes it feeds); whether the setting is on.
function M._plantstream()
  local ps = require('beamngEarth/plantstream')
  if not ps.onCollide then
    ps.onCollide = roads.markCollisionDirty
    local ok, pl = pcall(require, 'beamngEarth/plumes')
    ps.plumes = ok and pl or nil
    if ps.plumes and ps.plumes.setEnabled then ps.plumes.setEnabled(M.powerPlantsOn()) end
  end
  return ps
end
function M.powerPlantsOn()
  return settings and settings.get and settings.get('powerPlants') == true or false
end
-- The setting turned on / off in play: the server told (it sends the plants' geotiles or stops), the plants and the
-- plumes dropped at once when off.
function M.setPowerPlants(on)
  local ps = M._plantstream()
  if ps.plumes and ps.plumes.setEnabled then ps.plumes.setEnabled(on) end
  if not on then ps.reset() end
  if net.isConnected() then net.send({ type = 'plant_geo', on = on and true or false }) end
end
-- The world map's power plant layer: the largest plants within rKm of lat, lon (server powerplants.map_items); the
-- answer is plants_result.
function M.requestPlants(id, lat, lon, rKm)
  if not net.isConnected() then return false end
  net.send({ type = 'plants', id = id, lat = lat, lon = lon, r_km = rKm })
  return true
end
function M.takePlants(id)
  local r = M._plantResults and M._plantResults[id]
  if r then M._plantResults[id] = nil end
  return r
end
-- The 2D map's places round lat, lon (what 'places') or the border of the city there ('border'; server mapextras.py);
-- the answer is map_extras_result. An answer nobody took (the map closed meanwhile) goes with the next ask of its kind.
function M.requestMapExtras(id, what, lat, lon, zoom, rKm)
  if not net.isConnected() then return false end
  local asked = M._mapExtrasAsked or {}
  M._mapExtrasAsked = asked
  if asked[what] and M._mapExtras then M._mapExtras[asked[what]] = nil end
  asked[what] = id
  net.send({ type = 'map_extras', id = id, what = what, lat = lat, lon = lon, zoom = zoom, r_km = rKm })
  return true
end
function M.takeMapExtras(id)
  local r = M._mapExtras and M._mapExtras[id]
  if r then M._mapExtras[id] = nil end
  return r
end
-- Console: the plants held nearest the camera.
function M.plants(n)
  local c = st.cam
  return M._plantstream().nearest(c and c.x or 0, c and c.y or 0, n or 10), M._plantstream().status()
end

function M.throwRailSwitch() return roads.throwRailSwitch() end       -- (a key: railparts.lua)
-- (a key, the radial menu: railplace.lua) The player's train on the nearest free track, again: on the next one.
function M.putOnRails()
  if not st.inOurLevel or st.viewFrame then return end      -- (the 3D map's view: the car is not where the tracks are)
  local i18n = require('beamngEarth/i18n')
  local what, gauge, couplings, text
  if not roads.railplace.any() and settings.get('expRailCollide') ~= true then
    what, text = 'off', i18n.t('hud.railPlaceOff', nil, 'Turn on "Solid railway rails" first (Settings > Experimental)')
  elseif not roads.railplace.any() and st.startSettings and st.startSettings.expRailCollide == false then
    local name = i18n.t('settings.item.expRailCollide.name', nil, 'Solid railway rails')
    what, text = 'restart', i18n.t('restart.serverRequired', { settings = name }, 'Waiting for a world server restart: ' .. name .. '.')
  else
    if st.rebasing or st.placeFrames ~= nil or dropHold.active then     -- (these put the car somewhere themselves)
      what = 'loading'
    else
      what, gauge, couplings = roads.putOnRails(rebase.couplings(), geodesy)
    end
    if what == 'placed' then
      -- (a teleport into a tunnel or onto a bridge: the car is not to be taken there any more, floorCheck / deckCheck)
      st.floorZ, st.floorWait, st.deckWait, st.deckLifted = nil, nil, nil, true
      st.recouple = rebase.recoupleStart(couplings, st.clock) or st.recouple
      -- (standard and wider: a standard train runs on it; a narrow one needs its own)
      local mm = string.format('%.0f', gauge * 1000)
      text = gauge > 1.4 and i18n.t('hud.railPlaced', nil, 'On the rails. Again: the next track')
        or i18n.t('hud.railPlacedGauge', { gauge = mm }, 'On the rails, ' .. mm .. ' mm gauge. Again: the next track')
    elseif what == 'walking' then
      text = i18n.t('hud.railPlaceWalking', nil, 'Get in your train first')
    elseif what == 'loading' then
      text = i18n.t('hud.railPlaceLoading', nil, 'The track here is still loading: try again in a moment')
    else
      text = i18n.t('hud.railPlaceNone', nil, 'No free stretch of railway track nearby')
    end
  end
  if ui_message then pcall(ui_message, text, 4, 'beamngEarthRail') end
  return what
end
-- The radial menu's entries for trains (as finder.lua's, in the stock "Other" ring), with solid rails only.
function M.onQuickAccessLoaded()
  local qa = rawget(_G, 'core_quickAccess')
  if not (qa and qa.addEntry) then return end
  qa.addEntry({ level = '/root/sandbox/other/', uniqueID = 'beamngEarthRails', generator = function(entries)
    if not st.inOurLevel or not roads.railplace.any() and settings.get('expRailCollide') ~= true then return end
    local i18n = require('beamngEarth/i18n')
    table.insert(entries, { title = i18n.t('hud.railPlace', nil, 'Put on the rails'), icon = 'car', uniqueID = 'beamngEarthRailPlace',
      desc = i18n.t('hud.railPlaceHelp', nil, 'Set your train and its coupled cars on the nearest free track'),
      onSelect = function() M.putOnRails() return { 'hide' } end })
  end })
end

-- The station finder (finder.lua, the world map's layers): the nearest gas stations / EV chargers (kinds: 'fuel', 'ev')
-- within rKm of lat, lon; mode 'map' (cached cells only) or 'near' (rings outward); the answer is stations_result.
function M.requestStations(id, lat, lon, rKm, kinds, mode)
  if not net.isConnected() then return false end
  net.send({ type = 'stations', id = id, lat = lat, lon = lon, r_km = rKm, kinds = kinds, mode = mode })
  return true
end
-- The bus lines near lat, lon (busline.lua; server buslines.py from OpenStreetMap); the answer is bus_lines_result.
function M.requestBusLines(id, lat, lon)
  if not net.isConnected() then return false end
  net.send({ type = 'bus_lines', id = id, lat = lat, lon = lon })
  return true
end
function M.requestRoute(id, lat0, lon0, lat1, lon1, bearing, via, profile)
  if not net.isConnected() then return false end
  net.send({ type = 'route', id = id, lat0 = lat0, lon0 = lon0, lat1 = lat1, lon1 = lon1, bearing = bearing,
    via = via, download = settings.get('routeDownload'), avoid = settings.get('routeAvoidHighways') and true or nil,
    profile = profile })
  return true
end
function M.takeRoute(id)
  local r = M._answers.route[id]
  M._answers.route[id] = nil
  return r
end
function M.takeGeocode(id)
  local r = M._answers.geocode[id]
  M._answers.geocode[id] = nil
  return r
end

-- The world map's cache view (server covermap.py): what is cached in the zoom-z tiles x0..x1, y0..y1 (mode: summary,
-- elevation, imagery, mapdata); the answer is cache_map_result. Only the newest answer is kept (M._cacheMapResults:
-- a field, not a local: the main chunk is at Lua's 200-local limit).
-- Regional placement debug requests share the existing companion connection.
function M.requestDebugMap(id, layer, s, w, n, e)
  if not net.isConnected() then return false end
  M._debugMapResults = {}
  net.send({ type = 'debug_map', id = id, layer = layer, s = s, w = w, n = n, e = e })
  return true
end
function M.takeDebugMap(id)
  local results = M._debugMapResults or {}
  local result = results[id]
  results[id] = nil
  return result
end

function M.requestCacheMap(id, z, x0, y0, x1, y1, mode)
  if not net.isConnected() then return false end
  M._cacheMapResults = {}
  net.send({ type = 'cache_map', id = id, z = z, x0 = x0, y0 = y0, x1 = x1, y1 = y1, mode = mode })
  return true
end
-- Saved areas (server areas.py; M._areas / _areaPlans / _areaResults: fields, not locals, as above): the estimate of
-- a picked box (area_plan -> area_plan_result), a new area (area_add), pause / resume / delete (area_cmd); the answers
-- come in the 'areas' message's result.
function M.requestAreaPlan(id, s, w, n, e, mode)
  if not net.isConnected() then return false end
  M._areaPlans = {}
  net.send({ type = 'area_plan', id = id, s = s, w = w, n = n, e = e, mode = mode })
  return true
end
-- A saved route (the GPS's planned route, which the server keeps: route 'current'): half m each side of it.
function M.requestRoutePlan(id, half, mode)
  if not net.isConnected() then return false end
  M._areaPlans = {}
  net.send({ type = 'area_plan', id = id, route = 'current', half = half, mode = mode })
  return true
end
-- routeVer: the estimate's (area_plan_result.routeVer): the server refuses it for another route (stale)
function M.routeAdd(id, half, name, mode, fastOn, routeVer, hold)
  if not net.isConnected() then return false end
  net.send({ type = 'area_add', id = id, route = 'current', half = half, name = name, mode = mode,
             fast = fastOn == true, routeVer = tonumber(routeVer), hold = hold == true or nil })
  return true
end
function M.takeAreaPlan(id)
  local all = M._areaPlans or {}
  local r = all[id]
  all[id] = nil
  return r
end
-- Fast pre-cache (server areas.py fast mode; Tann2019, 2026-11-05: "use all my cores, pause the game physics"): while
-- the 'areas' message names an area running fast the game's physics are paused (simhold: in BeamMP our own car held),
-- and let go when it no longer does (done, waiting, stopped); only a pause we made is let go.
-- (M._fastPaused: whether the pause is ours; one the player or a drop hold already made is left as it was when fast
-- mode ends, and the app going away ends it too: '_disconnected', PR #773's merge review 2026-11-06)
M._fastHeld = false
M._fastPaused = false
function M.fastAreaPause(fastId)
  local on = type(fastId) == 'string' and fastId ~= ''
  if on == M._fastHeld then return end
  M._fastHeld = on
  local simhold = require('beamngEarth/simhold')
  if on then
    if simhold.paused() then
      M._fastPaused = false
      log('I', 'beamngEarth', 'fast pre-cache of ' .. fastId .. ': the game was paused already')
    else
      M._fastPaused = true
      log('I', 'beamngEarth', 'fast pre-cache of ' .. fastId .. ': the game paused while it runs')
      simhold.pause(true)
    end
  else
    if M._fastPaused and simhold.paused() then
      log('I', 'beamngEarth', 'fast pre-cache over: the game goes on')
      simhold.pause(false)
    end
    M._fastPaused = false
  end
end
-- The settings page's "Restart world server" (srvrestart.lua has the phases; server srvrestart.py): asked by
-- settings.uiRestartServer; from the server's yes until the world round the car is there again the car is held
-- (simhold: the game paused, in BeamMP our own car only), released for the frames the resync needs to commit; a hold the
-- player let go themselves (resumed the game) is theirs from then on. Nothing runs per frame without a restart.
M._srvrestart = require('beamngEarth/srvrestart')
M._restart = M._srvrestart.new()
M._relpin = require('beamngEarth/releasepin')
M._relpinState = M._relpin.new()
-- The day of the map data this level's world is built from ('2026-12-16'), or nil (not known): the map's own pictures and
-- the GPS routes come from newer data (GitHub #1689, #1690).
function M.mapDataDate()
  local rel = M._relpin.pinned(M._relpinState)
  return type(rel) == 'string' and rel:match('^(%d%d%d%d%-%d%d%-%d%d)%.') or nil
end

function M._releaseHoldText()
  return require('beamngEarth/i18n').critical('hud.mapDataChanged.hold', nil,
    'The world server uses other map data than this level was built with: load the level again')
end
-- A server of another map data release than this level's world (releasepin.lua, st.releaseHold): the world stays as it
-- is (no anchor, no resync, the block does not follow: old roads never meet new terrain) and the player is told to
-- load the level again. Nothing restarts by itself (no loops); a later hello of the level's release lifts the hold.
function M._releaseMismatch(serverRelease)
  local pin = M._relpin.pinned(M._relpinState)
  log('W', 'beamngEarth', string.format("the world server reads map data %s, this level's world %s: held (load the "
    .. 'level again)', tostring(serverRelease or M._relpin.NONE), tostring(pin)))
  setStatus(M._releaseHoldText(), 'hud.mapDataChanged.hold')
  local gh = rawget(_G, 'guihooks')
  if gh and gh.trigger and M._releaseToasted ~= st.sessionId then
    M._releaseToasted = st.sessionId
    local i18n = require('beamngEarth/i18n')
    pcall(gh.trigger, 'toastrMsg', { type = 'warning', title = i18n.literal(i18n.critical('hud.mapDataChanged.title', nil, 'BeamNG.Earth: map data changed')),
      msg = i18n.literal(i18n.critical('hud.mapDataChanged.reload', nil, 'The world server now uses other map data than this level was built with. Load the level again to '
        .. 'continue building the world.')), config = { timeOut = 30000 } })
  end
end
M._restartCtx = {}
M.RESTART_KEY_FILE = '/temp/beamngEarth/restart.key'     -- (server srvrestart.KEY_FILE in its session root)
function M.restartKey()
  local read = rawget(_G, 'readFile')
  if not read then return nil end
  local ok, text = pcall(read, M.RESTART_KEY_FILE)
  if not ok or type(text) ~= 'string' then return nil end
  local key = text:match('^%s*(%x+)%s*$')
  return (key and #key >= 16) and key or nil
end
function M.restartServer()
  local r, sr = M._restart, M._srvrestart
  if sr.BUSY[r.phase] then return false, 'a restart is under way' end
  if not (net.isConnected() and st.sessionId) then return false, 'the world server is not connected' end
  if st.userDirMismatch and st.userDirMismatch.saved == false then return false, M.relaunchText() end
  if not st.restartable then
    return false, 'this world server was not started by the BeamNG.Earth app: restart it by hand'
  end
  -- (the server reads a different user folder's settings file: a restart would start it with that file again, so a
  -- choice made here stays pending; close the game and BeamNG.Earth and start again, Codex r277 #6)
  if st.userDirMismatch then return false, M.relaunchText() end
  -- (the key the server wrote in our own folder: only the game can ask, server srvrestart.write_key)
  local key = M.restartKey()
  if not key then
    return false, 'the restart key of the world server is not in this game\'s folder (does the server use another one?)'
  end
  if not net.send({ type = 'server_restart', key = key }) then return false, 'the world server is not connected' end
  sr.request(r, st.clock, st.sessionId)
  log('I', 'beamngEarth', 'world server restart asked (the settings page)')
  return true
end
M.RELAUNCH_TEXT = 'The world server uses a different BeamNG user folder: close the game and BeamNG.Earth and start BeamNG.Earth again.'
-- (user_dir_mismatch kept == false: the server did not keep the game's folder, so a new start alone changes nothing; an
-- older server says nothing)
function M.notKeptText(game)
  return 'BeamNG.Earth does not switch to the game\'s folder by itself here: close the game and BeamNG.Earth, then start '
    .. 'BeamNG.Earth with the option --user-dir "' .. tostring(game) .. '".'
end
-- (what the mismatch message said to do: onMessage)
function M.relaunchText()
  local m = st.userDirMismatch
  return m and m.relaunch or M.RELAUNCH_TEXT
end
-- For the settings page (settings.uiState): the settings waiting for a restart (values: the player's, as in effect;
-- order: theirs; needs: settings.NEEDS),
-- whether the button can be offered (never while this connection's server reads another user folder's settings file:
-- the page shows relaunch, the full relaunch it needs; restartServer refuses too, Codex r279-flip3 #4), and a restart
-- under way.
function M.restartState(values, order, needs)
  local r, sr = M._restart, M._srvrestart
  local mem = M._memoryInfo
  -- (fixedParents: each needed switch the page cannot change (hello.startFixed) -> its running value: the page shows a
  -- dependent row by it, not by the saved choice; srvrestart.pending compares alike, Codex r279-round2 P2)
  local fp = {}
  for _, k in pairs(type(st.startFixed) == 'table' and st.startFixed or {}) do
    for _, need in pairs(needs or {}) do
      if need == k and type(st.startSettings) == 'table' and type(st.startSettings[k]) == 'boolean' then
        fp[k] = st.startSettings[k]
      end
    end
  end
  return { pending = sr.pending(values, st.startSettings, mem and mem.restart, order, st.startFixed, needs),
    fixedParents = fp,
    restartable = st.restartable == true and net.isConnected() and st.sessionId ~= nil and not st.userDirMismatch,
    relaunch = st.userDirMismatch and M.relaunchText() or nil,
    phase = r.phase, busy = sr.BUSY[r.phase] == true, text = sr.text(r, r.ours),
    mp = require('beamngEarth/simhold').mpSession() }
end
-- The banner's line for a restart (nil without one) and its level.
function M.restartBanner()
  local r = M._restart
  if not r.phase then return nil end
  return M._srvrestart.text(r, r.ours), M._srvrestart.level(r)
end
function M._restartStep()
  local r, c = M._restart, M._restartCtx
  local simhold = require('beamngEarth/simhold')
  if r.ours and not simhold.paused() then r.ours, r.letGo = false, true end   -- (the player resumed: theirs now)
  local p, pl = st.pending, st.player
  c.clock, c.mp = st.clock, simhold.mpSession()
  c.inLevel = st.inOurLevel == true and st.anchor ~= nil and getPlayerVehicle(0) ~= nil
  c.resyncReady = p ~= nil and p.ready == true and p.purpose == 'resync'
  local ready = st.sessionId ~= nil and st.sessionId == r.newSession
  if ready and c.inLevel then
    ready = not st.resync and st.block ~= nil and st.anchorSession == st.sessionId
      and (not pl or roads.readyAround(st.anchorId, pl.x, pl.y, drophold.NEAR_M))
  end
  c.worldReady = ready
  local want = M._srvrestart.step(r, c)
  if want and not r.ours and not simhold.paused() then
    simhold.pause(true)
    r.ours = true
  elseif not want and r.ours then
    simhold.pause(false)
    r.ours = false
  end
end
function M._restartTeardown()
  local r = M._restart
  if r.ours then require('beamngEarth/simhold').pause(false) end
  r.ours = false
  if r.phase == 'loading' or r.phase == 'done' then r.phase = nil end
end
function M.areaAdd(id, s, w, n, e, name, mode, fastOn, hold)
  if not net.isConnected() then return false end
  net.send({ type = 'area_add', id = id, s = s, w = w, n = n, e = e, name = name, mode = mode, fast = fastOn == true,
             hold = hold == true or nil })
  return true
end
function M.areaCmd(id, area, op)
  if not net.isConnected() then return false end
  net.send({ type = 'area_cmd', id = id, area = area, op = op })
  return true
end
function M.takeAreaResult(id)
  local all = M._areaResults or {}
  local r = all[id]
  all[id] = nil
  return r
end
function M.areasState()
  return M._areas
end
function M.takeCacheMap(id)
  local all = M._cacheMapResults or {}
  local r = all[id]
  all[id] = nil
  return r
end

-- The world map asks for its tiles as files (settings.mapTiles; {{z, x, y, layer}, ...}, the most wanted first;
-- an empty list cancels the last one). Whether it went out.
function M.requestMapTiles(tiles)
  if not net.isConnected() then return false end
  net.send({ type = 'map_tiles', tiles = tiles })
  return true
end

function M._state() return st end -- read-only: the dev tools and the settings page
function M._rebaseLag() return rebaseLag end -- for tests
function M._governor() return gov end
-- The in-vehicle map app's session context. Read-only snapshot: map tiles are obtained through
-- settings.mapTiles(list), which requests files under /temp rather than using CEF HTTP.
function M.dashboardContext()
  local player
  local pl = st.player
  if pl then
    -- x, y: the world frame (the road graph's: the screens draw its roads round the car); north: true north's angle
    -- clockwise from the frame's +y at the car (radians)
    player = { lat = pl.lat, lon = pl.lon, speed = pl.speed, x = pl.x, y = pl.y, north = 0 } -- speed is m/s
    local anchor = st.anchor
    if anchor and anchor.northAt then
      local okN, nx, ny = pcall(anchor.northAt, anchor, pl.x, pl.y)
      if okN and tonumber(nx) and tonumber(ny) then player.north = math.atan2(nx, ny) end
    end
    local veh = getPlayerVehicle and getPlayerVehicle(0)
    if veh then
      local ok, dir = pcall(function() return veh:getDirectionVector() end)
      if ok and dir and math.abs(dir.x) + math.abs(dir.y) >= 1e-6 then
        local heading = math.deg(math.atan2(dir.x, dir.y)) - math.deg(player.north)
        player.heading = (heading + 360) % 360 -- degrees clockwise from true north
      end
    end
  end
  local creditsByArea
  if type(serverCreditsByArea) == 'table' then
    creditsByArea = {}
    for k, v in pairs(serverCreditsByArea) do creditsByArea[k] = v end
  end
  return {
    active = st.inOurLevel == true,
    connected = net.isConnected(),
    mapPort = st.mapPort,
    anchorId = st.anchorId,         -- (the road graph's frame must be this one: dashboard.lua)
    attribution = attributionText(farfield.counters()),
    imageryCreditsByArea = creditsByArea,
    otherCredits = serverOtherCredits,
    player = player,
  }
end

-- The Roads setting: off removes them; on again asks the server to send the tiles once more.
function M.setRoadsEnabled(on)
  if roads.setEnabled(on) then net.send({ type = 'roads_reset' }) end
end
-- The settings page's graphics the server serves (settings.serverGraphics: { lodScale, lodPx, treeScale, buildingScale,
-- photoPx, viewM }), after every hello and when one changes (sent only when it differs from the last one sent: applyAll
-- runs every knob at a level's start). Whether it went out.
M.graphicsSent = nil          -- (a field: core.lua is near Lua's 200-local limit)
function M.sendGraphics()
  local settings = rawget(_G, 'beamngEarth_settings')
  local g = settings and settings.serverGraphics and settings.serverGraphics()
  if type(g) ~= 'table' or not net.isConnected() or not st.sessionId then return false end
  local sig = string.format('%s/%s/%s/%s/%s/%s/%s', tostring(g.lodScale), tostring(g.treeScale), tostring(g.buildingScale),
    tostring(g.photoPx), tostring(g.viewM), tostring(g.lodPx), tostring(g.rimSkirt))
  if sig == M.graphicsSent then return false end
  net.send({ type = 'graphics', lodScale = g.lodScale, treeScale = g.treeScale, buildingScale = g.buildingScale,
    photoPx = g.photoPx, viewM = g.viewM, lodPx = g.lodPx, rimSkirt = g.rimSkirt })
  M.graphicsSent = sig
  return true
end

-- The highway signs on / off (settings highwaySigns): shown or hidden at once, built by the server only while on.
function M.setHighwaySigns(on)
  if roads.setSignsEnabled(on) then net.send({ type = 'highway_signs', on = roads.signsEnabled }) end
end

-- The direction signs on / off (settings directionSigns): the server builds the sign tiles again with or without the
-- boards (the tiles already shown keep what they were sent until the roads are reloaded).
function M.setDirectionSigns(on)
  on = on == true
  if M.directionSigns == on then return end
  M.directionSigns = on
  net.send({ type = 'direction_signs', on = on })
end

-- The road signs on / off (settings roadSigns): the server builds the sign tiles again with or without them.
function M.setRoadSigns(on)
  on = on == true
  if M.roadSigns == on then return end
  M.roadSigns = on
  net.send({ type = 'road_signs', on = on })
end

-- The German junction signs on / off (settings germanJunctionSigns): the server builds the road and sign tiles again
-- with or without them (the tiles already shown keep what they were sent until the roads are reloaded).
function M.setGermanJunctionSigns(on)
  on = on == true
  if M.germanJunctionSigns == on then return end
  M.germanJunctionSigns = on
  net.send({ type = 'german_junctions', on = on })
end

-- The road surface's wear (settings roadDetail: 'off' / 'basic' / 'full'): the server builds the road tiles again with
-- or without it (the tiles already shown keep what they were sent until the roads are reloaded).
function M.setRoadWear(v)
  if type(v) ~= 'string' or M.roadWear == v then return end
  M.roadWear = v
  if net.isConnected() then net.send({ type = 'road_wear', value = v }) end
end

-- The town signs on / off (settings townSigns): the server builds the road and sign tiles again with or without them
-- (the tiles already shown keep what they were sent until the roads are reloaded).
function M.setTownSigns(on)
  on = on == true
  if M.townSigns == on then return end
  M.townSigns = on
  net.send({ type = 'town_signs', on = on })
end

M.onUpdate = onUpdate
-- the stock gas stations' POI list (gameplay/rawPois.lua): ours, so freeroam/gasStations.lua offers "Refuel" at them
M.onGetRawPoiListForLevel = function(levelIdentifier, elements) gasstations.pois(levelIdentifier, elements) end
M.onPreRender = onPreRender
M.onDrawOnMinimap = function() require('beamngEarth/minimapview').draw(M, st, os.clock()) end
M.onUiChangedState = onUiChangedState
M.onClientStartMission = onClientStartMission
M.onClientPreStartMission = onClientPreStartMission
M.onNavgraphReloaded = function() navgraph.onReloaded() end
M.onVehicleMapmgrUpdate = function(id)
  gps.onVehicleMapmgrUpdate(id)
  local clearance = st.inOurLevel and settings.clearanceCommand() or ''       -- (PR #1281; '' with its settings off)
  local vehicle = clearance ~= '' and getObjectByID(id)
  if vehicle then
    vehicle:queueLuaCommand("if ai and (ai.mode == 'traffic' or ai.mode == 'manual') then " .. clearance .. 'end')
  end
end
M.onAiRouteDone = function(id) gps.onAiRouteDone(id) end
M.onVehicleSwitched = function(oldId, newId, player)
  if st.inOurLevel then navgraph.onVehicleSwitched(oldId, newId, player) end
end
-- (vehicles spawned / removed, traffic's pooled ones shown / hidden: a slow frame's context in the anonymous summary;
-- GitHub #594, freezes as traffic despawns)
M.onVehicleSpawned = function() M._psum.mod.note('spawn') end
M.onVehicleDestroyed = function() M._psum.mod.note('despawn') end
M.onVehicleActiveChanged = function(_, active) M._psum.mod.note(active and 'spawn' or 'despawn') end
M.onClientEndMission = onClientEndMission
M.onExit = function() notePlayerPos(true); if st.inOurLevel then pcall(trees.saveShapes, true) end end           -- the game closing (a crash or a kill: the last periodic one)
M.onClientPostStartMission = onClientPostStartMission
M.onExtensionLoaded = function(...) pcall(M.onQuickAccessLoaded) return onExtensionLoaded(...) end
M.onExtensionUnloaded = onExtensionUnloaded

M._trafficvisuals = require('beamngEarth/trafficvisuals')
-- The modules the frame update calls every frame, required the first time and kept in M._<name> (a require a module a
-- frame, five a frame, for nothing: tq549). (core has no room for more locals; codeswap reloads core with them)
function M._lazy(name)
  local m = require('beamngEarth/' .. name)
  M['_' .. name] = m
  return m
end
M._addons = require('beamngEarth/addons')       -- the Add-ons page's game side (a field: the 200-local limit)

-- Another copy of the mod mounted under this code (a BeamMP server's copy replacing the player's when they join, theirs
-- back when they leave): that copy's code loaded in place of ours (codeswap.lua: the BeamMP 1-2 fps of mismatched
-- versions). The copy we were loaded from is remembered now.
M._codeswap = require('beamngEarth/codeswap')
pcall(M._codeswap.remember)
M.onModActivated = function(mod)
  pcall(M._codeswap.check, 'turned on: ' .. tostring(type(mod) == 'table' and mod.modname or '?'), true)
end
M.onModDeactivated = function(mod)
  -- first: BeamMP switching the player's own copy off in a session arms its switch back on at the session's end (a job
  -- the swap below and the server copy's deletion leave in place: beammp.lua), whatever copy the server sent
  pcall(beammp.onModDeactivated, mod)
  pcall(M._codeswap.check, 'turned off: ' .. tostring(type(mod) == 'table' and mod.modname or '?'), true)
end

return M
