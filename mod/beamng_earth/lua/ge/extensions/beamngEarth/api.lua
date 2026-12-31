-- beamngEarth_api: BeamNG.Earth's modding API for other mods (docs/ADDONS.md "Modding API v1"). A stable surface over
-- the mod's internals, so an add-on asks this instead of beamngEarth_core._state() and our module tables (Trucking's
-- earthAdapter.lua reads core._state().anchor:enuToGeodetic, places.here, statusbar.location, gps.setDestination and
-- core.teleport today: each change of ours could break it). Its names and fields only change with a new major
-- version (version()); new functions come with a new minor version and a has() name.
--
--   local api = rawget(_G, 'beamngEarth_api')            -- nil: BeamNG.Earth is not installed (or too old)
--   if api and api.version() == 1 and api.ready() then
--     local p = api.pose()                                 -- { lat, lon, alt, heading, speed, ve, vn, vu, ... }
--   end
--
-- Events, as the game's own hooks (any extension that defines the function gets it; extensions.hook):
--   onBeamNGEarthWorldReady(info)     the world around the player is loaded (after the level loads, a teleport)
--   onBeamNGEarthTeleported(info)     a teleport finished: info.lat / lon where the player is now
--   onBeamNGEarthRouteArrived(info)   the GPS destination reached: info.lat / lon / name
--   onBeamNGEarthWaypointReached(info) a GPS waypoint passed (1.2, has('gpsRoute')): info.lat / lon / name / left
--                                     (both GPS events fire after the GPS's check finished, routeArrived after the
--                                     GPS cleared: a handler may call gpsSet / gpsSetRoute / gpsClear, and that stays)
--   onBeamNGEarthAddonOptions(info)   an add-on's options were saved on its Options tab: info.id, info.values
--   onBeamNGEarthRebased(info)        the world's origin moved (1.7, has('rebase')): info.lat / lon the new origin,
--                                     oldLat / oldLon the one before (nil at the first), anchorId, purpose, distance
--                                     (1.13: m between the origins, the straight chord); api.fromOldFrame moves a kept point
--   onBeamNGEarthContentChanged(info) the streamed world changed (1.12, has('contentChanged')): buildings, roads,
--                                     colliders, the road graph or the town came or went since the last one; at
--                                     most once every CONTENT_GAP_S (info: kinds, x0 / y0 / x1 / y1, below)
-- or with api.on(event, fn) ('worldReady', 'teleported', 'routeArrived', 'addonOptions', 'rebased', 'contentChanged'),
-- which returns a handle for api.off(handle).
--
-- Options (1.1, has('options')): an add-on declares them in its beamngEarth_addon.json ({"options": [{"key": "port",
-- "label": "Port", "type": "int", "default": 47700, "min": 1024, "max": 65535}]}, docs/ADDONS.md); the player sets them
-- on its Options tab; api.addonOptions(id) is { key = value } (the defaults until then), or nil before the list came.
-- Places (1.4, has('places') / has('buildings')): api.places(lat, lon, opts, callback) asks the BeamNG.Earth app for
-- Overture's places round a point (every kind, docs/ADDONS.md); the callback gets each answer (one at once from the map
-- cells on disk, one more later when some were missing: result.pending says whether another is coming).
-- Pure reads are cheap (no allocation beyond the returned table); nothing here blocks or talks to the network itself
-- (places only sends a request to the app, which answers from what it has).
-- A wide search over what is already on disk (1.8, has('cachedPlaces')): opts.cachedOnly takes the map cells the app
-- has and asks for no others, with no second answer, so opts.radius may go to 25 km; it must name opts.categories,
-- and result.truncated says the reach was cut back to the app's cell cap.
-- The streamed world for mods that scan the scene (1.12; the 2026-11-27 mod-compatibility study: a stock level has its
-- buildings at load, ours come and go as the player drives, so a scan at the level's start finds none):
-- onBeamNGEarthContentChanged says when to look again, loadedBuildings(x, y, r) are the buildings made round a point
-- (game coordinates, at once, no request), towns(lat, lon, opts, callback) the towns and villages round a point (the
-- app's own copy of Overture's divisions), collisionReady(x, y, r) whether the colliders round a point are in.
-- (1.9 and 1.10 are held for the open pull request #1249; 1.11 was #1566's, whose place details came as 1.14 after 1.12
-- and 1.13: 1.11 stays unused)
-- The ground and the moving origin (1.13; the 2026-11-27 AWS Tornado study: a storm placed on the ground km away sank
-- into hills and floated over valleys, and jumped with every teleport and rebase): groundHeight(x, y) is the ground
-- anywhere the world is drawn (the terrain block's, past it the far field's drawn ground: ground.lua, which also makes
-- the stock core_terrain.getTerrainHeight answer that past the block on our level), and fromOldFrame /
-- fromOldFrameDir carry what an add-on kept in game coordinates across the last onBeamNGEarthRebased exactly.
-- Place details (1.14, has('placeDetails'); evengineer1ng, #1566): api.placeDetails(places, callback) asks for the
-- address, phones, websites, socials, brand and category path of up to 20 places an api.places answer gave (one
-- answer, from the place tiles on disk: nothing is downloaded for it). It needs the app to answer it too: has() is
-- true only once the connected app's hello lists it in apiCaps (an older app ignores the message).
-- Shapes (1.15, has('shapes'); Iliyarne, #1232): api.registerShapes(owner, groups) gives the vegetation and
-- street-furniture groups the app's tiles name (a region's tree species, a group the mod draws nothing for yet) another
-- mod's shapes, with their draw distance and collision: groups = { group = { shapes = { { shape path (.dae / .cdae),
-- height m }, ... }, maxM = m, noCollide = bool } }; api.unregisterShapes(owner) puts back what was there. Register
-- from the onBeamNGEarthShapesCatalog(info) event (api.on('shapesCatalog', fn)): it comes when the vegetation module
-- was loaded and again whenever it is loaded afresh, before the world's tiles; the api keeps the registrations and
-- applies them again itself after such a reload. Tiles already shown keep their shapes; a shape file not there is
-- skipped.
-- Place photos (1.16, has('placePhotos')): api.placePhotos(places, opts, callback) gets a photo of each of up to 8
-- places as a JPEG file the UI can show by its path (Wikimedia Commons by name, else a Mapillary street-level photo
-- with opts.mapillaryToken, the player's own), with its credit. The app downloads it: seconds, not a frame.
local M = {}

M.MAJOR, M.MINOR = 1, 16
local FEATURES = { pose = true, place = true, teleport = true, gps = true, notify = true, events = true, options = true,
  gpsRoute = true, inTunnel = true, weather = true, places = true, buildings = true, speedLimit = true,
  routeGeometry = true, transform = true, routeSteps = true, rebase = true, cachedPlaces = true,
  contentChanged = true, loadedBuildings = true, towns = true, collisionReady = true,
  groundHeight = true, frameChange = true, placeDetails = true, shapes = true, placePhotos = true }
local EVENTS = { worldReady = 'onBeamNGEarthWorldReady', teleported = 'onBeamNGEarthTeleported',
  routeArrived = 'onBeamNGEarthRouteArrived', addonOptions = 'onBeamNGEarthAddonOptions',
  waypointReached = 'onBeamNGEarthWaypointReached', rebased = 'onBeamNGEarthRebased',
  contentChanged = 'onBeamNGEarthContentChanged', shapesCatalog = 'onBeamNGEarthShapesCatalog' }

-- (features the companion app must answer, from 1.14: has() is true only when the last hello's apiCaps lists them, so
-- a new mod beside an older app says no instead of sending requests that only ever time out. Earlier features are
-- not here: every app of their protocol answers them)
local COMPANION = { placeDetails = true, placePhotos = true }

local function core() return rawget(_G, 'beamngEarth_core') end
local function state()
  local c = core()
  if not (c and c._state) then return nil end
  local ok, st = pcall(c._state)
  return ok and type(st) == 'table' and st or nil
end
local function mod(name)
  local ok, m = pcall(require, 'beamngEarth/' .. name)
  return ok and type(m) == 'table' and m or nil
end

------------------------------------------------------------------------------------------
-- version and state

-- The API's version: major (a change that can break callers), minor (additions).
function M.version() return M.MAJOR, M.MINOR end
-- (the connected app's hello lists name in apiCaps)
local function appHas(name)
  local c = core()
  local net = mod('net')
  if not (net and net.isReady and net.isReady()) then return false end     -- (the capabilities are the current hello's)
  local caps = c and c.apiCaps and c.apiCaps()
  if type(caps) ~= 'table' then return false end
  for _, v in ipairs(caps) do if v == name then return true end end
  return false
end
-- Whether this API has a feature: 'pose', 'place', 'teleport', 'gps', 'notify', 'events', ... ('places', 'buildings'
-- since 1.4; docs/ADDONS.md lists them all). 'placeDetails' (1.14) only once the app says it answers it (apiCaps).
function M.has(name)
  if FEATURES[name] ~= true then return false end
  return not COMPANION[name] or appHas(name)
end
-- BeamNG.Earth's app version ("1.8.2-beta"), once its app is connected; nil before.
function M.earthVersion()
  local c = core()
  local h = c and c.serverHello and c.serverHello()
  return h and type(h.appVersion) == 'string' and h.appVersion or nil
end
-- The BeamNG.Earth app (the companion that builds the world) connected?
function M.connected()
  local ok, net = pcall(require, 'beamngEarth/net')
  return ok and net.isConnected() == true
end
-- The BeamNG.Earth level loaded?
function M.inWorld()
  local st = state()
  return st ~= nil and st.inOurLevel == true
end
-- The world loaded round the player and nothing on its way (not teleporting, not being set down): the time to read
-- a position that means something, or to start a job.
-- (readyOf: M.ready for a core state already read; onUpdate passes its own, read once a frame, tq263)
local function readyOf(st)
  local c = core()
  -- (a rebase moves the origin under the player without a stop: still ready; a teleport is not)
  local tp = st and st.pending and st.pending.purpose == 'teleport'
  if not (st and st.inOurLevel and st.anchor and st.player and not tp and M.connected()) then return false end
  local ok, ground = pcall(c.groundReady)
  return ok and ground == true
end
function M.ready() return readyOf(state()) end

------------------------------------------------------------------------------------------
-- where the player is

-- The player (their car, or the free camera with no car) now, or nil before the world is there:
--   lat, lon (degrees, WGS84), alt (m over the WGS84 ellipsoid), heading (degrees clockwise from true north: the car's
--   direction; nil without a car), speed (m/s), ve, vn, vu (m/s east, north, up), camera (true: no car, the camera),
--   anchorLat, anchorLon (the world's origin: game x, y are metres east / north of it, to within a fraction of a
--   degree near it), x, y, z (game coordinates).
function M.pose()
  local st = state()
  local pl = st and st.player
  local a = st and st.anchor
  if not (pl and a and pl.lat and pl.lon) then return nil end
  local _, _, alt = a:worldToGeodetic(pl.x, pl.y, pl.z)
  -- the frame's north turns away from true north off the origin (anchor:northAt): velocity and heading turned back
  local nx, ny = 0, 1
  if a.northAt then
    local ok, x, y = pcall(a.northAt, a, pl.x, pl.y)
    if ok and tonumber(x) and tonumber(y) then nx, ny = x, y end
  end
  local vx, vy = pl.vx or 0, pl.vy or 0
  local p = { lat = pl.lat, lon = pl.lon, alt = alt, speed = pl.speed or 0, camera = pl.camera == true,
    ve = vx * ny - vy * nx, vn = vx * nx + vy * ny, vu = pl.vz or 0, x = pl.x, y = pl.y, z = pl.z,
    anchorLat = a.lat, anchorLon = a.lon }
  local veh = not pl.camera and getPlayerVehicle and getPlayerVehicle(0)
  if veh then
    local ok, dir = pcall(function() return veh:getDirectionVector() end)
    if ok and dir and math.abs(dir.x) + math.abs(dir.y) >= 1e-6 then
      local h = math.deg(math.atan2(dir.x, dir.y)) - math.deg(math.atan2(nx, ny))
      p.heading = (h % 360 + 360) % 360
    end
  end
  return p
end

-- Is the player (or x, y, z in game coordinates) under a roof: a tunnel, a covered arch, a parking structure (1.3,
-- has('inTunnel'); GitHub #1028: an add-on's automatic headlights)? true / false; nil before the world is there. The
-- rule the tunnel sound uses (ambience.inTunnel); the player's point is 1 m over its position (a car's cabin).
function M.inTunnel(x, y, z)
  local amb = mod('ambience')
  if not (amb and type(amb.inTunnel) == 'function') then return nil end
  if x == nil then
    local st = state()
    local pl = st and st.player
    if not (pl and pl.x and pl.y and pl.z) then return nil end
    x, y, z = pl.x, pl.y, pl.z + 1
  end
  local ok, r = pcall(amb.inTunnel, x, y, z)
  if not ok then return nil end
  return r == true
end

-- The posted speed limit of the road the player is on (1.5, has('speedLimit'); GitHub #1061: a sat nav add-on):
-- { ms = the limit in m/s, mapped = true (the map's) / false (the road class's default) / nil (not known: where
-- the limit is the AI's own speed the graph does not say), unit = 'mph' | 'kmh' (the country's signs) }; nil off the
-- roads, before the world is there or off our level. The AI's target speed (lower in bends) is not it: the graph's
-- posted field, else its speed where the two are the same.
M.SPEED_ROAD_M = 4.0        -- m past the road's half width the player still counts as on it
function M.speedLimit()
  if not M.inWorld() then return nil end
  local nav = mod('navgraph')
  local g = nav and nav.currentGraph and nav.currentGraph()
  local veh = getPlayerVehicle and getPlayerVehicle(0)
  if not (g and veh and map and map.getMap and map.findClosestRoad) then return nil end
  local ok, m = pcall(map.getMap)
  if not ok or not m or not m.nodes then return nil end
  local p = veh:getPosition()
  local n1, n2, dist = map.findClosestRoad(p)
  local a, b = n1 and m.nodes[n1], n2 and m.nodes[n2]
  local e = a and b and a.links and (a.links[n2] or (b.links and b.links[n1]))
  if not e or not e.speedLimit then return nil end
  if dist and dist > (e.inRadius or 4) + M.SPEED_ROAD_M then return nil end
  local raw = tonumber(e.posted)
  local mapped = nil
  if raw then mapped = raw > 0 end
  return { ms = raw and math.abs(raw) or e.speedLimit, mapped = mapped,
           unit = g.mph == false and 'kmh' or 'mph' }
end

-- The weather the world shows now (1.3, has('weather')): { rain = 0..1, snow = 0..1 (how hard it falls where the
-- camera is: none above the cloud base), code (WMO weather code), tempC (at sea level), windMs, gustMs, visibilityM,
-- rainMmH, snowCmH }, fields nil where not known; nil when there is no weather yet (before the first report, or the
-- weather off).
function M.weather()
  local w = mod('weather')
  if not w then return nil end
  local m = type(w.current) == 'function' and w.current() or nil
  if type(m) ~= 'table' then return nil end
  local wind = type(m.wind) == 'table' and m.wind or {}
  return { rain = tonumber(w.rainNow) or 0, snow = tonumber(w.snowNow) or 0, code = tonumber(m.code),
    tempC = tonumber(m.slTempC), windMs = tonumber(wind.ms), gustMs = tonumber(wind.gustMs),
    visibilityM = tonumber(m.visM), rainMmH = tonumber(m.rainMmH), snowCmH = tonumber(m.snowCmH) }
end

-- lat, lon of the player now (nil before the world is there).
function M.position()
  local st = state()
  local pl = st and st.player
  if pl and pl.lat and pl.lon then return pl.lat, pl.lon end
  return nil
end

-- The place by name, as the status bar at the top of the screen shows it: { street, place, region, country } (each
-- a string or nil), or nil when none is known yet (just teleported, the status bar or online names off).
function M.place()
  local bar = mod('statusbar')
  local l = bar and bar.location and bar.location()
  if type(l) ~= 'table' then return nil end
  local out, any = {}, false
  for _, k in ipairs({ 'street', 'place', 'region', 'country' }) do
    if type(l[k]) == 'string' and l[k] ~= '' then out[k], any = l[k], true end
  end
  return any and out or nil
end

------------------------------------------------------------------------------------------
-- actions

-- Teleport the player to lat, lon (name: for the recent places, optional), as the map's Go does. True once BeamNG.Earth
-- took it (the place loads and the player is set down some seconds later: onBeamNGEarthTeleported), else false and
-- why ('Load the BeamNG.Earth level first', 'Companion server not connected', bad coordinates ...).
function M.teleport(lat, lon, name)
  local places = mod('places')
  if not places then return false, 'BeamNG.Earth is not loaded' end
  return places.goTo(lat, lon, type(name) == 'string' and name or nil)
end

-- Set the GPS destination (the route is planned on the roads, drawn on the map, with arrows on the road). True, or
-- false and why.
function M.gpsSet(lat, lon, name)
  lat, lon = tonumber(lat), tonumber(lon)
  if not lat or not lon or lat < -90 or lat > 90 or lon < -180 or lon > 180 then return false, 'bad coordinates' end
  local gps = mod('gps')
  if not gps then return false, 'BeamNG.Earth is not loaded' end
  return gps.setDestination(lat, lon, type(name) == 'string' and name or nil) == true
end

-- The GPS through waypoints (1.2, has('gpsRoute'); GitHub #935): points { { lat, lon, name? }... }, the last the
-- destination, at most 11 (10 waypoints), planned as one route. True, or false and why.
function M.gpsSetRoute(points)
  local gps = mod('gps')
  if not gps or not gps.setRoute then return false, 'BeamNG.Earth is not loaded' end
  return gps.setRoute(points)
end

function M.gpsClear()
  local gps = mod('gps')
  if gps then gps.clear() end
end

-- Route legs are pairs of distance/time. Neither public read may hand an add-on the GPS's own rows.
local function copyLegs(legs)
  if type(legs) ~= 'table' then return nil end
  local out = {}
  for i, leg in ipairs(legs) do out[i] = { leg[1], leg[2] } end
  return out
end

-- The GPS destination and the way there: { lat, lon, name, remaining (m), eta (s), planning, waypoints, legs, queue },
-- or nil without one (waypoints: those still ahead, { { lat, lon, name }... }; legs: the planned route's { { dist m,
-- dur s }... } from the start through each waypoint, with waypoints only). queue: true when the stops are the maps'
-- (driven to one after another, tq266): then remaining, eta, off and gpsRoute() are to waypoints[1], the next stop,
-- not to lat, lon (the last one); with a route through waypoints (gpsSetRoute) it is false.
function M.gps()
  local gps = mod('gps')
  local s = gps and gps.status and gps.status()
  if type(s) ~= 'table' then return nil end
  return { lat = s.lat, lon = s.lon, name = s.name, remaining = s.remaining, eta = s.eta, planning = s.planning == true,
           waypoints = s.waypoints or {}, legs = copyLegs(s.legs), off = s.off, routeVersion = s.routeVersion,
           queue = s.queue == true }
end

local function copyRouteValue(value)
  if type(value) ~= 'table' then return value end
  local out = {}
  for k, v in pairs(value) do out[k] = copyRouteValue(v) end
  return out
end

-- The planned route (1.6, has('routeGeometry'); GitHub #1075): { version, points = { { lat, lon }... }, dist (m),
-- dur (s), elev = { { distM, elevM }... }, legs }, as the map draws it, or nil without one. version changes with each
-- new plan (a replan after a wrong turn too); gps().routeVersion is the current one. A copy: the caller may keep it.
function M.gpsRoute()
  local gps = mod('gps')
  local r = gps and gps.route and gps.route()
  if type(r) ~= 'table' or type(r.points) ~= 'table' then return nil end
  local pts = {}
  for i, p in ipairs(r.points) do pts[i] = { p[1], p[2] } end
  local elev = nil
  if type(r.elev) == 'table' then
    elev = {}
    for i, e in ipairs(r.elev) do elev[i] = { e[1], e[2] } end
  end
  return { version = r.version, points = pts, dist = r.dist, dur = r.dur, elev = elev, legs = copyLegs(r.legs),
    steps = copyRouteValue(r.steps) }       -- 1.7, has('routeSteps'); nil with an older companion
end

------------------------------------------------------------------------------------------
-- coordinates (1.6, has('transform'); GitHub #1075)

-- lat, lon (and h m over the WGS84 ellipsoid, default 0) to the game's x, y, z in the current anchor's frame, as
-- pose() gives them; nil before the world is there. Game coordinates change at a rebase (onBeamNGEarthTeleported, and
-- the quiet rebases while driving): convert again rather than keep them.
function M.toGame(lat, lon, h)
  lat, lon = tonumber(lat), tonumber(lon)
  if not lat or not lon then return nil end
  local st = state()
  local a = st and st.inOurLevel and st.anchor
  if not a or not a.geodeticToWorld then return nil end
  return a:geodeticToWorld(lat, lon, tonumber(h) or 0)
end

-- The game's x, y (z: default 0) to lat, lon, h (m over the ellipsoid) in the current anchor's frame; nil before the
-- world is there.
function M.toGeo(x, y, z)
  x, y = tonumber(x), tonumber(y)
  if not x or not y then return nil end
  local st = state()
  local a = st and st.inOurLevel and st.anchor
  if not a or not a.worldToGeodetic then return nil end
  return a:worldToGeodetic(x, y, tonumber(z) or 0)
end

-- The frames of the last origin change (core.lua _apiRebased: the anchor before it and the one after), for
-- fromOldFrame; nil before a second origin.
local frames = nil
function M._setFrames(old, new)
  frames = (old and new and old.worldToGeodetic and new.geodeticToWorld) and { old = old, new = new } or nil
end

-- A point x, y, z given in the game coordinates of the frame before the last origin change (1.13, has('frameChange'))
-- in today's: the same real place (latitude, longitude, height), exact at any distance, for a rebase while driving and
-- a teleport alike (after a teleport across the world the place may be thousands of km away). Call it from
-- onBeamNGEarthRebased (or later, until the next one) for everything an add-on keeps in game coordinates: something
-- standing in the world (a storm, a marker, a parked prop of its own) stays where it really is. nil before a second
-- origin (the level's first has no frame before it).
function M.fromOldFrame(x, y, z)
  x, y = tonumber(x), tonumber(y)
  if not (frames and x and y) then return nil end
  local lat, lon, h = frames.old:worldToGeodetic(x, y, tonumber(z) or 0)
  return frames.new:geodeticToWorld(lat, lon, h)
end

-- A direction (a velocity, an axis) dx, dy, dz of the frame before the last origin change in today's (1.13): turned
-- as the frame turned (about the distance over the earth's radius: 0.01 degree for a 1 km rebase), its length kept.
function M.fromOldFrameDir(dx, dy, dz)
  dx, dy = tonumber(dx), tonumber(dy)
  if not (frames and dx and dy and frames.old.transformTo) then return nil end
  return frames.old:transformTo(frames.new):rotate(dx, dy, tonumber(dz) or 0)
end

-- The ground's height at x, y (game coordinates) anywhere the world is drawn (1.13, has('groundHeight')): z and kind,
-- 'terrain' on the terrain block round the player (what vehicles drive on: the same as core_terrain.getTerrainHeight
-- there) or 'land' past it (the land's height as the far field draws it, from the app's elevation data; nothing
-- collides there), or nil: off BeamNG.Earth's level, not known yet (asked for: ask again in a frame or a few), no
-- elevation there, or too many new points at once (about 2000 lattice corners a second). Buildings, roads and trees are
-- not the ground here (be:getSurfaceHeightBelow and castRayStatic hit those, and only where colliders are made). Costs
-- the game nothing beyond a table lookup once known.
function M.groundHeight(x, y)
  local g = mod('ground')
  if not (g and g.height) then return nil end
  local ok, z, kind = pcall(g.height, x, y)
  if not ok then return nil end
  return z, kind
end

-- (probes) whether getTerrainHeight answers the drawn ground on our level now, and the ground module's counters
function M._groundWrapped()
  local g = mod('ground')
  return g ~= nil and g.wrapped ~= nil and g.wrapped() == true
end
function M._groundStats()
  local g = mod('ground')
  return g and g.stats and g.stats() or nil
end

-- Is the world's origin being moved right now (1.7, has('rebase'))? True between a rebase's two frames: the vehicles
-- are in the new frame already, toGame / toGeo and pose() still in the old one. Leave positions alone until
-- onBeamNGEarthRebased, which comes in the frame that ends it.
function M.rebasing()
  local st = state()
  return st ~= nil and st.rebasing ~= nil
end

------------------------------------------------------------------------------------------
-- the streamed world (1.12)

-- The point an add-on asked about, or the player's (nil before the world is there).
local function pointOr(x, y)
  x, y = tonumber(x), tonumber(y)
  if x and y then return x, y end
  local st = state()
  local pl = st and st.player
  if pl and pl.x and pl.y then return pl.x, pl.y end
  return nil
end

-- The buildings made round x, y (game coordinates; nil: the player) within radius m (default 300, at most 2000), at
-- once from what is loaded (1.12, has('loadedBuildings')): { { x, y, z, top, height, sizeX, sizeY, dist }... } nearest
-- first, at most limit (default 200, at most 2000): x, y its footprint box's centre, z its lowest ground, top its roof,
-- height top - z, sizeX / sizeY the footprint box (game x / y), dist (m from the point to the box, 0 inside). A
-- streamed tile's buildings are one mesh to the scene (TSStatic bld_*, in the Buildings group): these are the single
-- ones in it. No outline or kind here: api.buildings has the map's footprints with their class. Not the open parking
-- decks, the bridges or the landmark frames. Nil before the world is there or off our level. Each call walks the
-- loaded tiles round the point (a few ms for a city's 2 km): ask after onBeamNGEarthContentChanged, not every frame.
M.BUILDINGS_RADIUS_DEFAULT_M, M.BUILDINGS_RADIUS_MAX_M = 300, 2000
M.BUILDINGS_LIMIT_DEFAULT, M.BUILDINGS_LIMIT_MAX = 200, 2000
function M.loadedBuildings(x, y, radius, limit)
  if not M.inWorld() then return nil end
  x, y = pointOr(x, y)
  local roads = mod('roads')
  if not (x and roads and roads.buildingBoxesNear) then return nil end
  local r = math.max(0, math.min(tonumber(radius) or M.BUILDINGS_RADIUS_DEFAULT_M, M.BUILDINGS_RADIUS_MAX_M))
  local n = math.max(0, math.min(math.floor(tonumber(limit) or M.BUILDINGS_LIMIT_DEFAULT), M.BUILDINGS_LIMIT_MAX))
  local ok, list = pcall(roads.buildingBoxesNear, x, y, r, {})
  if not ok or type(list) ~= 'table' then return nil end
  table.sort(list, function(a, b)
    if a.dist ~= b.dist then return a.dist < b.dist end
    if a.x ~= b.x then return a.x < b.x end
    return a.y < b.y
  end)
  local out = {}
  for i = 1, math.min(n, #list) do
    local b = list[i]
    out[i] = { x = b.x, y = b.y, z = b.z, top = b.top, height = b.top - b.z, sizeX = b.sizeX, sizeY = b.sizeY,
      dist = b.dist }
  end
  return out
end

-- Are the colliders round x, y (game coordinates; nil: the player) within radius m (default 0) in (1.12,
-- has('collisionReady'))? The road tiles' sidewalks, kerbs, decks, tunnels and buildings there are made and the
-- physics has them: true; false while they are not (not streamed yet, waiting for a rebuild, or dropped far from the
-- car: they come as the car comes near), nil off our level. A ray or ground-height probe (castRayStatic,
-- getSurfaceHeightBelow) that missed a sidewalk where this says false may be asked again after the next
-- onBeamNGEarthContentChanged with kinds.collision. The terrain block's ground is not in it (the road graph's nodes are
-- all on it).
function M.collisionReady(x, y, radius)
  local st = state()
  if not (st and st.inOurLevel and st.anchorId) then return nil end
  x, y = pointOr(x, y)
  local roads = mod('roads')
  if not (x and roads and roads.readyAround) then return nil end
  local ok, ready = pcall(roads.readyAround, st.anchorId, x, y, math.max(0, tonumber(radius) or 0))
  if not ok then return nil end
  return ready == true
end

-- A short message on the screen (the game's own messages), seconds (default 5).
function M.notify(text, seconds)
  if type(text) ~= 'string' or text == '' then return false end
  if ui_message then pcall(ui_message, text:sub(1, 300), tonumber(seconds) or 5, 'beamngEarthApi') return true end
  return false
end

------------------------------------------------------------------------------------------
-- places (1.4)

-- (an answer the app never sent, a lost connection: the callback still hears once, after this long. The app's own
-- wait for missing cells is 2 min, earthd PLACES_TRIES)
M.PLACES_TIMEOUT_S = 150
local placeReqs, placeReqId, clock = {}, 0, 0

local function placesRequest(lat, lon, opts, callback, buildings)
  if type(opts) == 'function' and callback == nil then opts, callback = nil, opts end
  lat, lon = tonumber(lat), tonumber(lon)
  if not lat or not lon or lat < -90 or lat > 90 or lon < -180 or lon > 180 then return nil, 'bad coordinates' end
  if type(callback) ~= 'function' then return nil, 'no callback' end
  local net = mod('net')
  if not (net and M.connected()) then return nil, 'Companion server not connected' end
  opts = type(opts) == 'table' and opts or {}
  local cats = nil
  if type(opts.categories) == 'table' then
    cats = {}
    for _, c in ipairs(opts.categories) do if type(c) == 'string' then cats[#cats + 1] = c end end
    if #cats == 0 then cats = nil end       -- (an empty table goes as JSON {}, not []: none sent, every kind)
  end
  placeReqId = placeReqId + 1
  placeReqs[placeReqId] = { fn = callback, t = clock }
  net.send({ type = 'places', id = placeReqId, lat = lat, lon = lon, radius = tonumber(opts.radius),
    categories = cats, limit = tonumber(opts.limit), cursor = type(opts.cursor) == 'string' and opts.cursor or nil,
    buildings = buildings or opts.buildings == true, minConfidence = tonumber(opts.minConfidence),
    cachedOnly = opts.cachedOnly == true })
  return placeReqId
end

-- Overture's places round lat, lon (1.4, has('places')), every kind (not only the 3D map's). opts (all optional):
--   radius (m, default 1000, at most 3000, or 25000 with cachedOnly), categories ({ 'gas_station', 'car_*',
--   'group:food' }: Overture basic_category values, prefixes ending in '*', or the map's icon groups), limit
--   (default 50, at most 200), cursor (a result's next: the next page), minConfidence (0..1), buildings (true: the
--   footprints too, as api.buildings), cachedOnly (1.8: only the cells the app already has, see below).
-- callback(result) for each answer: { places = { { id, name, category, lat, lon, confidence, open }... } nearest first
-- (open: Overture's operating_status, '' when not known), buildings (asked only), complete (every map cell round the
-- point was read), pending (another answer for this request is coming), next (the next page's cursor, nil on the
-- last), truncated (1.8: the reach was cut back to the app's cell cap), error (why there are none: no map data, bad
-- request, timed out) }. Returns the request's id, or nil and why.
-- Only places in map cells the app has or fetches in the background: nothing is downloaded ahead of the world.
-- cachedOnly = true asks for no cell the app does not already have on disk: it queues no download of its own, the
-- first answer is the only one (pending false, complete false where cells were missing), and radius may go to 25 km.
-- Such a search past 3000 m must name categories, and result.truncated says its reach was cut back (far north a cell
-- is small, so the cap comes sooner). Cheap, but it finds only what the player has already been near, and a cell
-- whose stored copy is damaged is still rebuilt from its sources.
function M.places(lat, lon, opts, callback) return placesRequest(lat, lon, opts, callback, false) end

-- The buildings' footprints round lat, lon (1.4, has('buildings')): as places, with result.buildings
-- { { id, lat, lon, height (m), levels, name, class, outline = { { lat, lon }... } }... } nearest first (height,
-- levels nil where not mapped), within 500 m and at most 100.
function M.buildings(lat, lon, opts, callback) return placesRequest(lat, lon, opts, callback, true) end

------------------------------------------------------------------------------------------
-- towns (1.12)

-- The towns, villages and cities round lat, lon (1.12, has('towns')): the app's own copy of Overture's divisions (the
-- status bar's town names, the 3D map's town labels). opts (optional): radius (m, default 20000, at most 150000),
-- limit (default 50, at most 400). callback(result) once: { towns = { { name, lat, lon, class ('megacity', 'city',
-- 'town', 'village', 'hamlet', or '' for a city's district), population (0 where not mapped), dist (m) }... } the
-- largest first (classed towns ahead of districts, then by population), complete (every map region round the point
-- was on disk: the app reads none it does not have for this, the status bar fetches the player's own), error }.
-- Returns the request's id, or nil and why.
function M.towns(lat, lon, opts, callback)
  if type(opts) == 'function' and callback == nil then opts, callback = nil, opts end
  lat, lon = tonumber(lat), tonumber(lon)
  if not lat or not lon or lat < -90 or lat > 90 or lon < -180 or lon > 180 then return nil, 'bad coordinates' end
  if type(callback) ~= 'function' then return nil, 'no callback' end
  local net = mod('net')
  if not (net and M.connected()) then return nil, 'Companion server not connected' end
  opts = type(opts) == 'table' and opts or {}
  placeReqId = placeReqId + 1
  placeReqs[placeReqId] = { fn = callback, t = clock, towns = true }
  net.send({ type = 'towns', id = placeReqId, lat = lat, lon = lon, radius = tonumber(opts.radius),
    limit = tonumber(opts.limit) })
  return placeReqId
end

local function placesCall(r, result)
  local ok, err = pcall(r.fn, result)
  if not ok and log then log('W', 'beamngEarth', 'api: a places callback failed: ' .. tostring(err)) end
end

-- (ours: core.lua hands the app's places_result here)
function M._onPlaces(msg)
  local r = type(msg) == 'table' and placeReqs[msg.id]
  if not r or r.towns then return end
  local result = { places = type(msg.places) == 'table' and msg.places or {}, complete = msg.complete == true,
    pending = msg.pending == true, next = type(msg.next) == 'string' and msg.next or nil,
    error = type(msg.error) == 'string' and msg.error or nil, truncated = msg.truncated == true,
    buildings = type(msg.buildings) == 'table' and msg.buildings or nil }
  if not result.pending then placeReqs[msg.id] = nil end
  placesCall(r, result)
end

-- (ours: core.lua hands the app's towns_result here; rows [name, lat, lon, class, population, dist])
function M._onTowns(msg)
  local r = type(msg) == 'table' and placeReqs[msg.id]
  if not (r and r.towns) then return end
  placeReqs[msg.id] = nil
  local towns = {}
  for _, row in ipairs(type(msg.towns) == 'table' and msg.towns or {}) do
    if type(row) == 'table' and type(row[1]) == 'string' and tonumber(row[2]) and tonumber(row[3]) then
      towns[#towns + 1] = { name = row[1], lat = tonumber(row[2]), lon = tonumber(row[3]),
        class = type(row[4]) == 'string' and row[4] or '', population = tonumber(row[5]) or 0, dist = tonumber(row[6]) }
    end
  end
  placesCall(r, { towns = towns, complete = msg.complete == true,
    error = type(msg.error) == 'string' and msg.error or nil })
end

------------------------------------------------------------------------------------------
-- place details (1.14)

M.DETAILS_MAX = 20
M.DETAILS_TIMEOUT_S = 30     -- (the app answers from disk at once; this is only for an answer that never comes)
local detailReqs, detailReqId = {}, 0

-- The details of places an api.places answer gave (1.14, has('placeDetails')): places is a list of its rows (or of
-- { id, lat, lon }), at most DETAILS_MAX. callback(result) once: { details = { { id, name, category, taxonomy,
-- hierarchy = { 'lifestyle_services', ... }, brand = { name, wikidata }, address = { freeform, locality, postcode,
-- region, country }, phones, websites, socials, emails, open, confidence, sources = { { dataset, license } } }... }
-- in the order asked, missing = { id... } (not in a place tile on disk), error }. Returns the request's id, or nil
-- and why: 'Companion server not connected' (also when the message could not be sent), 'the app is older than this
-- mod' (its hello does not list placeDetails in apiCaps), or a bad argument.
function M.placeDetails(places, callback)
  if type(callback) ~= 'function' then return nil, 'no callback' end
  if type(places) ~= 'table' or #places == 0 then return nil, 'no places' end
  if #places > M.DETAILS_MAX then return nil, 'at most ' .. M.DETAILS_MAX .. ' places' end
  local rows = {}
  for i, p in ipairs(places) do
    local lat, lon = type(p) == 'table' and tonumber(p.lat), type(p) == 'table' and tonumber(p.lon)
    if type(p) ~= 'table' or type(p.id) ~= 'string' or p.id == '' or not lat or not lon then
      return nil, 'place ' .. i .. ' needs id, lat and lon'
    end
    rows[i] = { id = p.id, lat = lat, lon = lon }
  end
  local net = mod('net')
  if not (net and M.connected() and net.isReady and net.isReady()) then return nil, 'Companion server not connected' end
  if not appHas('placeDetails') then return nil, 'the app is older than this mod' end
  detailReqId = detailReqId + 1
  -- (net.send is false while the transport is not ready, after a reconnect before the hello: the message dropped,
  -- so no request is kept to time out later)
  if net.send({ type = 'place_details', id = detailReqId, places = rows }) ~= true then
    return nil, 'Companion server not connected'
  end
  detailReqs[detailReqId] = { fn = callback, t = clock }
  return detailReqId
end

-- (ours: core.lua hands the app's place_details_result here)
function M._onPlaceDetails(msg)
  local r = type(msg) == 'table' and detailReqs[msg.id]
  if not r then return end
  detailReqs[msg.id] = nil
  placesCall(r, { details = type(msg.details) == 'table' and msg.details or {},
    missing = type(msg.missing) == 'table' and msg.missing or {},
    error = type(msg.error) == 'string' and msg.error or nil })
end

local function detailTimeouts()
  local late = {}
  for id, r in pairs(detailReqs) do
    if clock - r.t > M.DETAILS_TIMEOUT_S then late[#late + 1] = id end
  end
  table.sort(late)
  for _, id in ipairs(late) do
    local r = detailReqs[id]
    detailReqs[id] = nil
    placesCall(r, { details = {}, missing = {}, error = 'timed out' })
  end
end

------------------------------------------------------------------------------------------
-- place photos (1.16)

M.PHOTOS_MAX = 8
M.PHOTOS_TIMEOUT_S = 60      -- (the app stops asking after 45 s; this is only for an answer that never comes)
-- Each add-on's share (told apart by the Lua file that calls): requests waiting at once, and places in a window of
-- time. The app also bounds what all of them have waiting (server placephotos.JOBS_MAX).
M.PHOTOS_PENDING, M.PHOTOS_WINDOW_PLACES, M.PHOTOS_WINDOW_S = 2, 60, 600
local photoReqs, photoUse = {}, {}      -- id -> request; add-on -> { { t, n = places }... } of the last window

-- The Lua file that called the API function this is called from (through a pcall too), or '?'.
local function callerFile()
  if not (debug and debug.getinfo) then return '?' end
  for level = 3, 8 do
    local i = debug.getinfo(level, 'S')
    if not i then return '?' end
    if i.what ~= 'C' then return tostring(i.source) end
  end
  return '?'
end

-- nil when add-on who may ask for n more places now, else why not.
local function photoShare(who, n)
  local waiting = 0
  for _, r in pairs(photoReqs) do if r.who == who then waiting = waiting + 1 end end
  if waiting >= M.PHOTOS_PENDING then return 'busy: at most ' .. M.PHOTOS_PENDING .. ' photo requests at once' end
  local kept, asked = {}, 0
  for _, u in ipairs(photoUse[who] or {}) do
    if clock - u.t < M.PHOTOS_WINDOW_S then
      kept[#kept + 1] = u
      asked = asked + u.n
    end
  end
  photoUse[who] = kept
  if asked + n > M.PHOTOS_WINDOW_PLACES then
    return 'busy: at most ' .. M.PHOTOS_WINDOW_PLACES .. ' places in ' .. M.PHOTOS_WINDOW_S / 60 .. ' minutes'
  end
  return nil
end

-- Photos of places (1.16, has('placePhotos')): places is a list of { id, lat, lon, name } (an api.places row works),
-- at most PHOTOS_MAX; opts { mapillaryToken = 'MLY|...' } (optional: the player's own read-only client token; without
-- it, Wikimedia Commons only). callback(result) once: { photos = { { id, file = '/temp/beamngEarth/photos/<name>.jpg',
-- source = 'Wikimedia Commons' | 'Mapillary', by, year, licence, licenceUrl, sourceUrl, modified = true (made
-- smaller), fx = where across the picture the place should be (0-1), zoom = how much it may be enlarged round fx }
-- ... }, missing = { id... } (none to be had now), error }. Show the credit (by, source with its link, licence) with
-- the photo. Returns the request's id, or nil and why ('busy: ...' past the add-on's share). Off until the player
-- allows it (settings addonPhotos, "Photos of places for add-ons": each lookup sends the place's position to
-- Commons, and to Mapillary with a token; its name stays on this computer): then nil, M.PHOTOS_OFF and nothing is sent; the app checks the saved setting
-- itself too. The token goes to the app on this computer and from there to Mapillary only (and not to an app that is
-- recording its game connection: placePhotosToken in apiCaps); nothing here keeps it.
M.PHOTOS_OFF = 'photos are off: BeamNG.Earth settings > Interface > Photos of places for add-ons'
-- Whether the player allows place photos (placePhotos would ask): an add-on can say where to turn them on.
function M.placePhotosAllowed()
  local st = mod('settings')
  return st ~= nil and type(st.get) == 'function' and st.get('addonPhotos') == true
end

function M.placePhotos(places, opts, callback)
  if type(opts) == 'function' and callback == nil then opts, callback = {}, opts end
  if type(callback) ~= 'function' then return nil, 'no callback' end
  if type(places) ~= 'table' or #places == 0 then return nil, 'no places' end
  if #places > M.PHOTOS_MAX then return nil, 'at most ' .. M.PHOTOS_MAX .. ' places' end
  if not M.placePhotosAllowed() then return nil, M.PHOTOS_OFF end
  local rows = {}
  for i, p in ipairs(places) do
    local lat, lon = type(p) == 'table' and tonumber(p.lat), type(p) == 'table' and tonumber(p.lon)
    if type(p) ~= 'table' or type(p.id) ~= 'string' or p.id == '' or not lat or not lon then
      return nil, 'place ' .. i .. ' needs id, lat and lon'
    end
    rows[i] = { id = p.id, lat = lat, lon = lon, name = type(p.name) == 'string' and p.name or '' }
  end
  local net = mod('net')
  if not (net and M.connected() and net.isReady and net.isReady()) then return nil, 'Companion server not connected' end
  if not appHas('placePhotos') then return nil, 'the app is older than this mod' end
  local who = callerFile()
  local why = photoShare(who, #rows)
  if why then return nil, why end
  detailReqId = detailReqId + 1
  local id = detailReqId
  local tok = type(opts) == 'table' and type(opts.mapillaryToken) == 'string' and appHas('placePhotosToken')
    and opts.mapillaryToken or nil
  -- (as placeDetails: a message the transport dropped keeps no request)
  if net.send({ type = 'place_photos', id = id, places = rows, mapillaryToken = tok }) ~= true then
    return nil, 'Companion server not connected'
  end
  photoReqs[id] = { fn = callback, t = clock, who = who }
  local use = photoUse[who]
  use[#use + 1] = { t = clock, n = #rows }
  return id
end

-- (ours: core.lua hands the app's place_photos_result here)
function M._onPlacePhotos(msg)
  local r = type(msg) == 'table' and photoReqs[msg.id]
  if not r then return end
  photoReqs[msg.id] = nil
  placesCall(r, { photos = type(msg.photos) == 'table' and msg.photos or {},
    missing = type(msg.missing) == 'table' and msg.missing or {},
    error = type(msg.error) == 'string' and msg.error or nil })
end

local function photoTimeouts()
  local late = {}
  for id, r in pairs(photoReqs) do
    if clock - r.t > M.PHOTOS_TIMEOUT_S then late[#late + 1] = id end
  end
  table.sort(late)
  for _, id in ipairs(late) do
    local r = photoReqs[id]
    photoReqs[id] = nil
    placesCall(r, { photos = {}, missing = {}, error = 'timed out' })
  end
end

local function placesTimeouts()
  local late = {}
  for id, r in pairs(placeReqs) do
    if clock - r.t > M.PLACES_TIMEOUT_S then late[#late + 1] = id end
  end
  -- (called after the walk: a callback may ask again, and a key added during pairs() is undefined in Lua)
  table.sort(late)
  for _, id in ipairs(late) do
    local r = placeReqs[id]
    placeReqs[id] = nil
    placesCall(r, r.towns and { towns = {}, complete = false, error = 'timed out' }
      or { places = {}, complete = false, pending = false, error = 'timed out' })
  end
end

------------------------------------------------------------------------------------------
-- events

local listeners, nextHandle = {}, 0

function M.on(event, fn)
  if not EVENTS[event] or type(fn) ~= 'function' then return nil end
  nextHandle = nextHandle + 1
  listeners[nextHandle] = { event = event, fn = fn }
  return nextHandle
end

function M.off(handle) listeners[handle] = nil end

-- { key = value } of add-on id's options (its Options tab), or nil (no such add-on, or the list not come yet)
function M.addonOptions(id)
  local addons = mod('addons')
  return addons and type(addons.optionValues) == 'function' and addons.optionValues(id) or nil
end

-- The streamed world changed (1.12): what roads.lua, navgraph.lua and the status bar note, told at most every
-- CONTENT_GAP_S as one onBeamNGEarthContentChanged(info): info.kinds = { buildings = true, roads = true, collision =
-- true, graph = true, town = true } (those that changed: drawn buildings, drawn roads / sidewalks / decks / tunnels
-- made or deleted; colliders put in effect; the road graph applied to the game's map; the status bar's town),
-- x0, y0, x1, y1 (game coordinates: the box round the changed meshes, colliders and graph; nil when not known, e.g. a
-- rebase came between, or only the town changed), changes (how many notes were merged), lat0 / lon0 / lat1 / lon1 (the
-- box's corners). Only in our level; nothing pending when nothing changed.
M.CONTENT_GAP_S = 3.0
local content = { kinds = nil, box = nil, n = 0, lastAt = -math.huge, lost = false }
M.contentHeard, M.lastContent = 0, nil

function M._contentChanged(kind, b)
  if type(kind) ~= 'string' then return end
  local c = content
  c.kinds = c.kinds or {}
  c.kinds[kind] = true
  c.n = c.n + 1
  if type(b) == 'table' and tonumber(b[1]) and tonumber(b[2]) and tonumber(b[4]) and tonumber(b[5]) then
    local x
    if not c.box then c.box = { b[1], b[2], b[4], b[5] } else
      x = c.box
      x[1], x[2] = math.min(x[1], b[1]), math.min(x[2], b[2])
      x[3], x[4] = math.max(x[3], b[4]), math.max(x[4], b[5])
    end
  end
end

local function fireContent()
  local c = content
  local info = { kinds = c.kinds, changes = c.n }
  if c.box and not c.lost then
    info.x0, info.y0, info.x1, info.y1 = c.box[1], c.box[2], c.box[3], c.box[4]
    local la0, lo0 = M.toGeo(c.box[1], c.box[2])
    local la1, lo1 = M.toGeo(c.box[3], c.box[4])
    if la0 and la1 then
      info.lat0, info.lon0 = math.min(la0, la1), math.min(lo0, lo1)
      info.lat1, info.lon1 = math.max(la0, la1), math.max(lo0, lo1)
    end
  end
  c.kinds, c.box, c.n, c.lost, c.lastAt = nil, nil, 0, false, clock
  M.contentHeard = M.contentHeard + 1          -- (probes: how many were told, and the last)
  M.lastContent = info
  M._event('contentChanged', info)
end

-- (ours: the mod's modules say when something happens; gps.lua at arrival)
function M._event(event, info)
  local hook = EVENTS[event]
  if not hook then return end
  info = type(info) == 'table' and info or {}
  if event == 'rebased' and content.kinds then content.lost = true end     -- (the box is the old frame's)
  for _, l in pairs(listeners) do
    if l.event == event then
      local ok, err = pcall(l.fn, info)
      if not ok and log then log('W', 'beamngEarth', 'api: an ' .. event .. ' listener failed: ' .. tostring(err)) end
    end
  end
  if extensions and extensions.hook then pcall(extensions.hook, hook, info) end
end

------------------------------------------------------------------------------------------
-- shapes (1.15)

local shapeRegs, shapeSeq = {}, 0       -- owner -> { seq, groups } as registered (given again to a fresh vegetation module)
local newTrees = package.loaded['beamngEarth/trees'] or nil     -- a vegetation module not told of yet (shapesDue)

function M.registerShapes(owner, groups)
  local trees = mod('trees')
  if not trees then return false, 'no vegetation module' end
  local ok, why = trees.register(owner, groups)
  if ok then
    shapeSeq = shapeSeq + 1
    shapeRegs[owner] = { seq = shapeSeq, groups = groups }
  end
  return ok, why
end

function M.unregisterShapes(owner)
  if owner == nil then return false end
  shapeRegs[owner] = nil
  local trees = mod('trees')
  return trees and trees.unregister(owner) or false
end

-- trees.lua, at its load: the first, or a codeswap's fresh one. Heard at the next update, not in the middle of its
-- load: every add-on is loaded by then, and nothing has to look for a new module each frame.
function M._treesLoaded(trees) newTrees = trees end

-- The new module gets the kept registrations, in the order they were made (the latest of a group wins), and add-ons the
-- event, so those that keep their own state register again.
local function shapesDue()
  local trees = newTrees
  newTrees = nil
  if type(trees) ~= 'table' then return end
  local owners = {}
  for owner in pairs(shapeRegs) do owners[#owners + 1] = owner end
  table.sort(owners, function(a, b) return shapeRegs[a].seq < shapeRegs[b].seq end)
  for _, owner in ipairs(owners) do
    if not (trees.registered and trees.registered[owner]) then
      local ok, why = trees.register(owner, shapeRegs[owner].groups)
      if not ok and log then log('W', 'beamngEarth', 'api: shapes of ' .. tostring(owner) .. ': ' .. tostring(why)) end
    end
  end
  M._event('shapesCatalog', {})
end

local wasReady, teleporting = false, false

function M.onUpdate(dtReal)
  clock = clock + (tonumber(dtReal) or 0)
  if newTrees then shapesDue() end
  if next(placeReqs) then placesTimeouts() end
  if next(detailReqs) then detailTimeouts() end
  if next(photoReqs) then photoTimeouts() end
  local st = state()
  if not st then wasReady, teleporting = false, false return end
  local fired = false
  if content.kinds then
    if not st.inOurLevel then content.kinds, content.box, content.n = nil, nil, 0
    elseif clock - content.lastAt >= M.CONTENT_GAP_S then fireContent(); fired = true end
  end
  if st.pending and st.pending.purpose == 'teleport' then teleporting = true end
  -- (core's state read once a frame: c._state() returns its st table; read again only after add-on listeners ran,
  -- one of which could have reloaded the level, which makes a new st)
  local rst = st
  if fired then rst = state() end
  local ready = readyOf(rst)
  if ready and not wasReady then
    local lat, lon = M.position()
    if teleporting then M._event('teleported', { lat = lat, lon = lon }) end
    M._event('worldReady', { lat = lat, lon = lon })
    teleporting = false
  end
  wasReady = ready
end

function M._reset()
  listeners, wasReady, teleporting, placeReqs, detailReqs, photoReqs, clock, frames = {}, false, false, {}, {}, {}, 0, nil
  photoUse = {}
  content = { kinds = nil, box = nil, n = 0, lastAt = -math.huge, lost = false }
  shapeRegs, newTrees = {}, nil
end

return M
