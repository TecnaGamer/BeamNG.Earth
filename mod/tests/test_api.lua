-- luajit mod/tests/test_api.lua  (the modding API for other mods, api.lua: beamngEarth_api; docs/ADDONS.md)
-- version / has; ready only in our level with the world there (a teleport under way: not; a rebase: still ready);
-- the pose (lat / lon / alt / heading from true north / speed / east-north-up velocity) from core's player and anchor,
-- also off the origin where the frame's north turns; the place names; teleport / GPS through places.lua and gps.lua;
-- notify; the events as game hooks and listeners (worldReady after loading, teleported after a teleport only,
-- routeArrived from gps.lua), a failing listener contained; places / buildings (1.4): the request sent, each answer
-- to its own callback (a pending one kept for the next), paging, a timeout heard once; cachedOnly (1.8): the flag
-- sent and result.truncated surfaced.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
dofile(dir .. '/stubs.lua')
local geodesy = require('beamngEarth/geodesy')

local connected = true
local sent = {}
local sendOk = true        -- (net.send's answer: false while the transport is not ready, the message dropped)
local ready = true        -- (net.isReady: the hello handshake done on this connection)
package.loaded['beamngEarth/net'] = { isConnected = function() return connected end, isReady = function() return ready end,
  send = function(m) sent[#sent + 1] = m return sendOk end }
local where = nil
package.loaded['beamngEarth/statusbar'] = { location = function() return where end }
local went = {}
package.loaded['beamngEarth/places'] = {
  goTo = function(lat, lon, name)
    if type(lat) ~= 'number' then return false, 'latitude must be -90..90 and longitude -180..180' end
    went[#went + 1] = { lat, lon, name }
    return true
  end }
local dest = nil
local routeData = { version = 7, points = { { 45.0, 7.0 }, { 45.01, 7.0 } }, dist = 1112,
  dur = 80, elev = { { 0, 250 }, { 1112, 260 } } }
package.loaded['beamngEarth/gps'] = {
  setDestination = function(lat, lon, name) dest = { lat = lat, lon = lon, name = name } return true end,
  setRoute = function(points) dest = { lat = points[#points].lat, lon = points[#points].lon, name = 'route' } return true end,
  clear = function() dest = nil end,
  status = function() return dest and { lat = dest.lat, lon = dest.lon, name = dest.name, remaining = 1200, eta = 90,
    off = 3.5, routeVersion = 7, legs = routeData.legs, queue = dest.queue } end,
  route = function() return dest and routeData end,
}

local anchor = geodesy.newAnchor(45.0, 7.0)
local st = { inOurLevel = true, anchor = anchor, player = nil, pending = nil }
local ground = true
local hello = { appVersion = '1.8.2-beta', apiCaps = { 'placeDetails' } }
beamngEarth_core = {
  _state = function() return st end,
  groundReady = function() return ground end,
  serverHello = function() return hello end,
  apiCaps = function() return type(hello.apiCaps) == 'table' and hello.apiCaps or nil end,
}
local dirV = vec3(0, 1, 0)
local veh = { getDirectionVector = function() return dirV end }
function getPlayerVehicle() return veh end
local messages = {}
function ui_message(text, s) messages[#messages + 1] = { text, s } end
local hooks = {}
extensions = { hook = function(name, info) hooks[#hooks + 1] = { name, info } end }

local api = require('beamngEarth/api')

T.check(api.version() == 1 and select(2, api.version()) == 16,
  'version 1.16 (placePhotos; 1.15 shapes; 1.14 placeDetails; 1.13 groundHeight, frameChange; 1.12 contentChanged ...; 1.9-1.11 unused)')
T.check(api.has('groundHeight') and api.has('frameChange'), '1.13 features')
T.check(api.has('shapes'), '1.15 features')
T.check(api.has('pose') and api.has('events') and not api.has('flying'), 'features')
T.check(api.earthVersion() == '1.8.2-beta', 'the app version from the server hello')

-- not ready before the player is there
T.check(not api.ready() and api.pose() == nil and api.position() == nil, 'no player yet: not ready, no pose')

local function setPlayer(x, y, z, vx, vy, vz, camera)
  local lat, lon = anchor:worldToGeodetic(x, y, z)
  st.player = { x = x, y = y, z = z, vx = vx, vy = vy, vz = vz, lat = lat, lon = lon, speed = math.sqrt(vx * vx + vy * vy + vz * vz),
    camera = camera }
end
setPlayer(0, 0, 250, 0, 20, 0)
T.check(api.ready(), 'ready: our level, the world there, connected')
local p = api.pose()
T.near(p.lat, 45.0, 1e-9, 'pose lat')
T.near(p.lon, 7.0, 1e-9, 'pose lon')
T.near(p.alt, 250, 1e-3, 'pose alt: over the ellipsoid')
T.near(p.heading, 0, 1e-6, 'heading north at the origin')
T.near(p.vn, 20, 1e-9, 'velocity north')
T.near(p.ve, 0, 1e-9, 'velocity east')
T.check(p.speed == 20 and p.camera == false, 'speed, a car')

-- off the origin the frame's north turns: heading and velocity are true north's
setPlayer(15000, 0, 0, 0, 10, 0)
dirV = vec3(0, 1, 0)
p = api.pose()
local nx, ny = anchor:northAt(15000, 0)
local turn = math.deg(math.atan2(nx, ny))
T.check(math.abs(turn) > 0.05, 'the frame north turns 15 km east at 45 deg (' .. turn .. ')')
T.near(p.heading, (-turn) % 360, 1e-6, 'heading measured from true north')
T.near(math.sqrt(p.ve ^ 2 + p.vn ^ 2), 10, 1e-9, 'velocity length kept')
T.near(math.deg(math.atan2(p.ve, p.vn)), -turn, 1e-6, 'velocity direction from true north')
dirV = vec3(1, 0, 0)
T.near(api.pose().heading, (90 - turn) % 360, 1e-6, 'facing frame east')

-- the free camera: no heading
setPlayer(0, 0, 0, 0, 0, 0, true)
T.check(api.pose().camera == true and api.pose().heading == nil, 'no car: camera, no heading')

-- not ready: other level, not connected, ground loading, teleport under way; a rebase is fine
setPlayer(0, 0, 0, 0, 0, 0)
st.inOurLevel = false
T.check(not api.ready() and not api.inWorld(), 'another level')
st.inOurLevel = true
connected = false
T.check(not api.ready() and not api.connected(), 'not connected')
connected = true
ground = false
T.check(not api.ready(), 'ground loading')
ground = true
st.pending = { purpose = 'rebase' }
T.check(api.ready(), 'a rebase: still ready')
st.pending = { purpose = 'teleport' }
T.check(not api.ready(), 'a teleport under way: not ready')
st.pending = nil

-- place names
T.check(api.place() == nil, 'no place known yet')
where = { street = 'Via Roma', place = 'Torino', region = '', country = 'Italy' }
local pl = api.place()
T.check(pl.street == 'Via Roma' and pl.place == 'Torino' and pl.region == nil and pl.country == 'Italy', 'place names, empty ones nil')

-- actions
T.check(api.teleport(46.5, 8.0, 'Grimsel') and went[1][1] == 46.5 and went[1][3] == 'Grimsel', 'teleport through places.goTo')
local ok, why = api.teleport('x', 8)
T.check(not ok and why, 'teleport refused with why')
T.check(api.gpsSet(46.5, 8.0, 'Depot') and api.gps().name == 'Depot' and api.gps().remaining == 1200, 'GPS set, read')
T.check(not api.gpsSet(91, 0), 'GPS: bad coordinates refused')
T.check(api.has('gpsRoute') and api.gpsSetRoute({ { lat = 46.6, lon = 8.1 }, { lat = 46.7, lon = 8.2 } })
  and api.gps().lat == 46.7 and #api.gps().waypoints == 0, 'GPS route through a waypoint (gps.setRoute)')
T.check(api.gps().queue == false, 'a route through waypoints: no queue')
dest.queue = true      -- (the maps' stops: remaining and eta are to the next stop)
T.check(api.gps().queue == true, 'gps(): the queue flag says remaining and eta are to waypoints[1]')
api.gpsClear()
T.check(api.gps() == nil, 'GPS cleared')
T.check(api.notify('Load delivered', 3) and messages[1][1] == 'Load delivered', 'notify')
T.check(not api.notify(''), 'notify: nothing to say')

-- events
api._reset()
hooks = {}
local got = {}
local h = api.on('teleported', function(info) got[#got + 1] = info end)
api.on('worldReady', function() error('a broken listener') end)
T.check(api.on('nonsense', print) == nil, 'unknown event refused')
st.player, st.pending = nil, nil
api.onUpdate()
setPlayer(0, 0, 0, 0, 0, 0)
api.onUpdate()
T.check(#hooks == 1 and hooks[1][1] == 'onBeamNGEarthWorldReady' and #got == 0, 'loaded: worldReady, not teleported')
api.onUpdate()
T.check(#hooks == 1, 'once')
st.pending = { purpose = 'teleport' }
api.onUpdate()
st.pending = nil
ground = false
api.onUpdate()
ground = true
api.onUpdate()
T.check(hooks[2][1] == 'onBeamNGEarthTeleported' and hooks[3][1] == 'onBeamNGEarthWorldReady', 'teleported, then world ready')
T.check(#got == 1 and math.abs(got[1].lat - 45) < 1e-9, 'the listener got where the player is')
st.pending = { purpose = 'rebase' }
api.onUpdate()
st.pending = nil
api.onUpdate()
T.check(#hooks == 3, 'a rebase is not an event')
api.off(h)
api._event('teleported', { lat = 1, lon = 2 })
T.check(#got == 1, 'off: no more calls')
api._event('routeArrived', { lat = 3, lon = 4, name = 'Depot' })
T.check(hooks[#hooks][1] == 'onBeamNGEarthRouteArrived' and hooks[#hooks][2].name == 'Depot', 'route arrived hook')
api._event('waypointReached', { lat = 3, lon = 4, name = 'Charger', left = 1 })
T.check(hooks[#hooks][1] == 'onBeamNGEarthWaypointReached' and hooks[#hooks][2].left == 1, 'waypoint reached hook')

-- 1.7: the world's origin moved (core.lua says so at a rebase's end and at a teleport's commit)
T.check(api.has('rebase') and select(2, api.version()) >= 7, 'rebase: has() and minor version 7')
local moved = {}
local hr = api.on('rebased', function(info) moved[#moved + 1] = info end)
T.check(hr ~= nil, 'rebased: a listener is taken')
api._event('rebased', { lat = 45.1, lon = 7.2, oldLat = 45.0, oldLon = 7.0, anchorId = 9, purpose = 'rebase' })
T.check(hooks[#hooks][1] == 'onBeamNGEarthRebased' and hooks[#hooks][2].anchorId == 9, 'rebased hook')
T.check(#moved == 1 and moved[1].oldLat == 45.0 and moved[1].lat == 45.1 and moved[1].purpose == 'rebase',
  'rebased: the listener got the old and the new origin')
api.off(hr)
T.check(api.rebasing() == false, 'rebasing: not between a rebase\'s frames')
st.rebasing = { purpose = 'rebase' }
T.check(api.rebasing() == true, 'rebasing: between a rebase\'s two frames')
st.rebasing = nil

-- 1.13: what an add-on kept in game coordinates, carried into the new frame (the AWS study: a storm km away jumped with
-- every rebase and came along with every teleport). Exact through latitude / longitude / height, at any distance.
T.check(api.fromOldFrame(10, 20, 30) == nil and api.fromOldFrameDir(1, 0, 0) == nil, 'no frame before: nil')
do
  local A, B = geodesy.newAnchor(45.0, 7.0), geodesy.newAnchor(45.02, 7.03)    -- (a rebase about 3 km on)
  api._setFrames(A, B)
  for _, p in ipairs({ { 0, 0, 250 }, { 6000, -2500, 900 }, { -24000, 18000, 1500 } }) do
    local x, y, zz = api.fromOldFrame(p[1], p[2], p[3])
    local la, lo, h = A:worldToGeodetic(p[1], p[2], p[3])
    local la2, lo2, h2 = B:worldToGeodetic(x, y, zz)
    T.check(math.abs(la - la2) < 1e-9 and math.abs(lo - lo2) < 1e-9 and math.abs(h - h2) < 1e-4,
      string.format('fromOldFrame: the same place (%.0f, %.0f) %.2e %.2e %.2e', p[1], p[2], la - la2, lo - lo2, h - h2))
  end
  -- the old origin lands about where the new frame says the old anchor is
  local ox, oy = api.fromOldFrame(0, 0, 0)
  local bx, by = B:geodeticToWorld(45.0, 7.0, 0)
  T.check(math.abs(ox - bx) < 1e-6 and math.abs(oy - by) < 1e-6 and ox < -2000 and oy < -2000,
    string.format('fromOldFrame: the old origin %.1f, %.1f south-west of the new one', ox, oy))
  local dx, dy, dz = api.fromOldFrameDir(3, 4, 0)
  T.near(math.sqrt(dx * dx + dy * dy + dz * dz), 5, 1e-9, 'fromOldFrameDir: the length kept')
  T.check(math.abs(dx - 3) < 0.01 and math.abs(dy - 4) < 0.01, 'fromOldFrameDir: turned only a little over 3 km')
  -- a teleport 500 km away: the kept place is where it really is, far off (the frame's world inverts to within a few
  -- tenths of a m at this distance, metres at 1000 km: far past anything drawn either way)
  local C = geodesy.newAnchor(48.85, 2.35)
  api._setFrames(B, C)
  local x, y, zz = api.fromOldFrame(1500, 0, 300)
  local la, lo = B:worldToGeodetic(1500, 0, 300)
  local la2, lo2 = C:worldToGeodetic(x, y, zz)
  T.check(math.abs(la - la2) < 1e-5 and math.abs(lo - lo2) < 1e-5 and math.sqrt(x * x + y * y) > 4e5,
    string.format('fromOldFrame after a teleport: the same real place, far away (%.0f km)', math.sqrt(x * x + y * y) / 1000))
  api._setFrames(nil, C)
  T.check(api.fromOldFrame(1, 2, 3) == nil, 'the level\'s first origin: no frame before it')
end

T.check(api.has('options') and select(2, api.version()) >= 1, 'options: has() and minor version 1')
package.loaded['beamngEarth/addons'] = { optionValues = function(id) return id == 'x' and { port = 1 } or nil end }
T.check(api.addonOptions('x').port == 1 and api.addonOptions('y') == nil, 'addonOptions from the add-ons list')
api._event('addonOptions', { id = 'x', values = { port = 2 } })
T.check(hooks[#hooks][1] == 'onBeamNGEarthAddonOptions' and hooks[#hooks][2].values.port == 2, 'options hook')
package.loaded['beamngEarth/addons'] = nil

-- 1.3: under a roof (ambience.inTunnel's rule, the player 1 m over its position) and the weather now
T.check(api.has('inTunnel') and api.has('weather') and select(2, api.version()) >= 3, 'inTunnel / weather: has()')
local asked = nil
package.loaded['beamngEarth/ambience'] = { inTunnel = function(x, y, z) asked = { x, y, z } return x > 100 end }
st.player = { lat = 45.0, lon = 7.0, x = 150, y = 2, z = 10 }
T.check(api.inTunnel() == true and asked[3] == 11, 'inTunnel: the player, 1 m up')
T.check(api.inTunnel(5, 6, 7) == false and asked[1] == 5, 'inTunnel: any point')
st.player = nil
T.check(api.inTunnel() == nil, 'inTunnel: nil before the world')
package.loaded['beamngEarth/ambience'] = { inTunnel = function() error('boom') end }
T.check(api.inTunnel(1, 2, 3) == nil, 'inTunnel: an error is nil')
package.loaded['beamngEarth/ambience'] = nil
local report = nil
package.loaded['beamngEarth/weather'] = { rainNow = 0.4, snowNow = 0, current = function() return report end }
T.check(api.weather() == nil, 'weather: nil before the first report')
report = { code = 63, slTempC = 12, visM = 8000, rainMmH = 2.5, snowCmH = 0, wind = { ms = 6, gustMs = 10 } }
local w = api.weather()
T.check(w and w.rain == 0.4 and w.code == 63 and w.windMs == 6 and w.gustMs == 10 and w.visibilityM == 8000
  and w.rainMmH == 2.5 and w.tempC == 12, 'weather: the report and the rain now')
package.loaded['beamngEarth/weather'] = nil

-- 1.4: places and buildings round a point (the app's places_result, server places.py)
api._reset()
sent = {}
T.check(api.has('places') and api.has('buildings') and select(2, api.version()) >= 4, 'places / buildings: has()')
local answers = {}
local id = api.places(39.2847, -76.5925, { radius = 2000, categories = { 'gas_station', 'group:food', 7 }, limit = 20 },
  function(r) answers[#answers + 1] = r end)
local q = sent[#sent]
T.check(id and q.type == 'places' and q.id == id and q.radius == 2000 and q.limit == 20 and q.buildings == false,
  'places: the request sent')
T.check(#q.categories == 2 and q.categories[2] == 'group:food', 'places: only string categories sent')
api._onPlaces({ id = id, places = { { id = 'p1', name = 'Joe\'s', category = 'restaurant', lat = 39.28, lon = -76.59,
  confidence = 0.9, open = 'open' } }, complete = false, pending = true, next = '120.00|p1' })
T.check(#answers == 1 and answers[1].places[1].name == "Joe's" and answers[1].pending and not answers[1].complete
  and answers[1].next == '120.00|p1', 'places: the first answer, more to come')
api._onPlaces({ id = id + 100, places = {}, complete = true })
T.check(#answers == 1, 'places: another request\'s answer not ours')
api._onPlaces({ id = id, places = {}, complete = true, pending = false })
T.check(#answers == 2 and answers[2].complete and answers[2].next == nil, 'places: the last answer')
api._onPlaces({ id = id, places = {}, complete = true, pending = false })
T.check(#answers == 2, 'places: nothing after the last answer')
local page2 = api.places(39.2847, -76.5925, { cursor = '120.00|p1' }, function() end)
T.check(page2 and sent[#sent].cursor == '120.00|p1' and sent[#sent].categories == nil, 'places: the next page by cursor')
api.places(1, 2, { categories = {} }, function() end)
T.check(sent[#sent].categories == nil, 'places: no categories: none sent (every kind)')
local bl = nil
T.check(api.buildings(39.2847, -76.5925, function(r) bl = r end) and sent[#sent].buildings == true,
  'buildings: opts may be left out; buildings asked')
api._onPlaces({ id = sent[#sent].id, places = {}, complete = true, buildings = { { id = 'b1', lat = 39.28, lon = -76.59,
  height = 12, outline = { { 39.28, -76.59 }, { 39.281, -76.59 }, { 39.281, -76.591 } } } } })
T.check(bl and bl.buildings[1].height == 12 and #bl.buildings[1].outline == 3, 'buildings: footprints in the result')
-- 1.8: a wide search over only the cells the app has (cachedOnly), and the truncated it can answer with
T.check(api.has('cachedPlaces') and select(2, api.version()) >= 8, 'cachedPlaces: has()')
T.check(sent[#sent].cachedOnly == false, 'places: cachedOnly false unless asked')
local cut = nil
local wide = api.places(69.6492, 18.9553, { radius = 25000, cachedOnly = true, categories = { 'car_dealer' } },
  function(r) cut = r end)
T.check(wide and sent[#sent].cachedOnly == true and sent[#sent].radius == 25000,
  'places: cachedOnly sent with the reach')
api._onPlaces({ id = wide, places = {}, complete = false, pending = false, truncated = true })
T.check(cut and cut.truncated == true and cut.pending == false and cut.complete == false,
  'places: truncated surfaced, the answer final')
local plain = api.places(1, 2, { cachedOnly = true }, function(r) cut = r end)
api._onPlaces({ id = plain, places = {}, complete = true, pending = false })
T.check(cut.truncated == false and cut.complete, 'places: truncated false where the app does not say it')

local n0, why = api.places(91, 0, {}, print)
T.check(n0 == nil and why == 'bad coordinates', 'places: bad coordinates refused')
T.check(api.places(1, 2, {}) == nil, 'places: no callback refused')
connected = false
local n1, why1 = api.places(1, 2, {}, print)
T.check(n1 == nil and why1 and why1:find('not connected'), 'places: not connected')
connected = true
-- a request never answered is heard once, timed out; a failing callback contained
local late = {}
api.places(1, 2, {}, function(r) late[#late + 1] = r error('a broken callback') end)
st.player = nil
api.onUpdate(api.PLACES_TIMEOUT_S - 1)
T.check(#late == 0, 'places: not timed out yet')
api.onUpdate(2)
T.check(#late == 1 and late[1].error == 'timed out' and late[1].pending == false, 'places: timed out once')
api.onUpdate(api.PLACES_TIMEOUT_S * 2)
T.check(#late == 1, 'places: only once')

-- the posted speed limit (1.5, GitHub #1061): the link's posted field, else its speed; nil off the road
T.check(api.has('speedLimit'), 'has speedLimit')
veh.getPosition = function() return vec3(0, 0, 0) end
local roadDist = 1.0
local link = { speedLimit = 22.35, inRadius = 3.5 }
map = { getMap = function() return { nodes = { a = { links = { b = link } }, b = { links = { a = link } } } } end,
        findClosestRoad = function() return 'a', 'b', roadDist end }
package.loaded['beamngEarth/navgraph'] = { currentGraph = function() return { mph = true } end }
local sl = api.speedLimit()
T.check(sl and sl.ms == 22.35 and sl.mapped == nil and sl.unit == 'mph', 'no posted field: the edge speed')
link.speedLimit, link.posted = 15.0, 22.4      -- (a bend: the AI's target lower than the limit)
sl = api.speedLimit()
T.check(sl.ms == 22.4 and sl.mapped == true, 'a bend: the posted limit, not the target')
link.posted = -13.9
sl = api.speedLimit()
T.check(sl.ms == 13.9 and sl.mapped == false, 'the class default: not mapped')
package.loaded['beamngEarth/navgraph'] = { currentGraph = function() return { mph = false } end }
T.check(api.speedLimit().unit == 'kmh', 'a km/h country')
roadDist = 20
T.check(api.speedLimit() == nil, 'off the road: nil')
st.inOurLevel = false
roadDist = 1
T.check(api.speedLimit() == nil, 'another level: nil')
st.inOurLevel = true

-- the route geometry and the coordinate transform (1.6, GitHub #1075)
T.check(api.has('routeGeometry') and api.has('transform'), 'has routeGeometry, transform')
T.check(api.gpsRoute() == nil, 'no destination: no route')
api.gpsSet(45.01, 7.0, 'north')
local r = api.gpsRoute()
T.check(r and r.version == 7 and #r.points == 2 and r.points[2][1] == 45.01 and r.elev[2][2] == 260, 'the route')
r.points[1][1] = 0
T.check(api.gpsRoute().points[1][1] == 45.0, 'a copy: the caller changes nothing')
local g = api.gps()
T.check(g.off == 3.5 and g.routeVersion == 7, 'gps(): off the route, its version')
T.check(g.legs == nil and r.legs == nil, 'a route without waypoints still has no legs')
routeData.legs = { { 400, 30 }, { 712, 50 } }
local a, b = api.gpsRoute(), api.gps()
a.legs[1][1] = -1
a.legs[2] = nil
b.legs[1][2] = -2
b.legs[3] = { 1, 1 }
T.check(#routeData.legs == 2 and routeData.legs[1][1] == 400 and routeData.legs[1][2] == 30
  and routeData.legs[2][1] == 712, 'editing either API snapshot leaves the GPS legs intact')
T.check(api.gpsRoute().legs[1][1] == 400 and api.gps().legs[1][2] == 30,
  'subsequent API reads get the original route legs')
r.elev[1][2] = 0
T.check(api.gpsRoute().elev[1][2] == 250, 'elevation rows are detached too')
T.check(api.has('routeSteps') and r.steps == nil, 'routeSteps capability, nil with an older companion')
routeData.steps = { { type = 'roundabout', exit = 3, name = 'Main Road', leg = 1, offset = 400, distance = 712,
  location = { lat = 45.01, lon = 7 }, lanes = { { valid = true, indications = { 'right' } } } } }
local steps = api.gpsRoute().steps
T.check(steps[1].exit == 3 and steps[1].location.lat == 45.01 and steps[1].lanes[1].valid,
  'the route maneuvers, position and turn lanes')
steps[1].location.lat = 0
steps[1].lanes[1].indications[1] = 'left'
steps[1].exit = 99
T.check(routeData.steps[1].location.lat == 45.01 and routeData.steps[1].lanes[1].indications[1] == 'right'
  and api.gpsRoute().steps[1].exit == 3, 'nested step data is detached from the GPS and other callers')
api.gpsClear()
local gx, gy, gz = api.toGame(45.0, 7.0)
T.near(gx, 0, 1e-6, 'toGame: the origin x')
T.near(gy, 0, 1e-6, 'toGame: the origin y')
local la, lo = api.toGeo(gx, gy, gz)
T.near(la, 45.0, 1e-9, 'toGeo: back')
T.near(lo, 7.0, 1e-9, 'toGeo: back lon')
local ex, ey = api.toGame(45.0, 7.01)
T.check(ex > 780 and ex < 800 and math.abs(ey) < 2, 'toGame: 0.01 deg east is ~787 m east (' .. ex .. ', ' .. ey .. ')')
local bl, bo = api.toGeo(ex, ey)
T.near(bo, 7.01, 1e-8, 'toGeo round trip')
st.inOurLevel = false
T.check(api.toGame(45.0, 7.0) == nil and api.toGeo(0, 0) == nil, 'another level: nil')
st.inOurLevel = true

-- 1.12: the streamed world. The content notice is rate limited (one hook per CONTENT_GAP_S, the notes between merged:
-- their kinds and the box round them), not fired with nothing changed, dropped off our level; a rebase between loses
-- the box (its frame is gone)
do
  api._reset()
  hooks = {}
  T.check(api.has('contentChanged') and api.has('loadedBuildings') and api.has('towns') and api.has('collisionReady'),
    'the streamed world: has()')
  local heard = {}
  api.on('contentChanged', function(info) heard[#heard + 1] = info end)
  local function fired()
    local n = 0
    for _, h in ipairs(hooks) do if h[1] == 'onBeamNGEarthContentChanged' then n = n + 1 end end
    return n
  end
  api.onUpdate(1)
  T.check(fired() == 0 and #heard == 0, 'content: nothing changed, nothing heard')
  api._contentChanged('buildings', { 10, 20, 0, 30, 40, 5 })
  api._contentChanged('roads', { -5, 25, 0, 12, 60, 1 })
  api.onUpdate(0.016)
  T.check(fired() == 1 and #heard == 1, 'content: heard once (the hook and the listener)')
  local i1 = heard[1]
  T.check(i1.kinds.buildings and i1.kinds.roads and not i1.kinds.graph and i1.changes == 2, 'content: the kinds merged')
  T.check(i1.x0 == -5 and i1.y0 == 20 and i1.x1 == 30 and i1.y1 == 60, 'content: the box round both')
  T.check(i1.lat0 and i1.lat1 and i1.lat0 < i1.lat1 and i1.lon0 < i1.lon1 and math.abs(i1.lat0 - 45.0) < 0.01,
    'content: the box in lat / lon too')
  for k = 1, 40 do api._contentChanged('buildings', { k, k, 0, k + 1, k + 1, 1 }) api.onUpdate(0.05) end
  T.check(fired() == 1, 'content: 40 more notes within ' .. api.CONTENT_GAP_S .. ' s: not yet')
  api.onUpdate(1.5)
  T.check(fired() == 2 and heard[2].changes == 40 and heard[2].x0 == 1 and heard[2].x1 == 41,
    'content: at most once every CONTENT_GAP_S, the notes between merged: ' .. tostring(heard[2] and heard[2].changes))
  api.onUpdate(10)
  T.check(fired() == 2, 'content: nothing new, nothing heard')
  api._contentChanged('town', nil)
  api.onUpdate(0.016)
  T.check(fired() == 3 and heard[3].kinds.town and heard[3].x0 == nil,
    'content: long after the last one: heard at once; a town change has no box')
  api._contentChanged('collision', { 0, 0, 0, 1, 1, 1 })
  api._event('rebased', { lat = 45.1, lon = 7.0 })
  api.onUpdate(10)
  T.check(fired() == 4 and heard[4].kinds.collision and heard[4].x0 == nil, 'content: a rebase between: no box')
  api._contentChanged('graph', { 0, 0, 0, 100, 100, 0 })
  st.inOurLevel = false
  api.onUpdate(10)
  st.inOurLevel = true
  api.onUpdate(10)
  T.check(fired() == 4, 'content: noted off our level: dropped')
  -- a listener's error is contained; the hook still goes
  api.on('contentChanged', function() error('broken') end)
  api._contentChanged('roads', { 0, 0, 0, 1, 1, 0 })
  api.onUpdate(10)
  T.check(fired() == 5, 'content: a failing listener contained')
end

-- loadedBuildings: roads.lua's boxes round a point (the player's by default), nearest first, capped; nil off our level
do
  local asked = nil
  local boxes = { { x = 50, y = 0, z = 2, top = 14, sizeX = 10, sizeY = 8, dist = 45 },
    { x = 10, y = 0, z = 1, top = 9, sizeX = 6, sizeY = 6, dist = 7 },
    { x = -10, y = 0, z = 1, top = 30, sizeX = 6, sizeY = 6, dist = 7 } }
  package.loaded['beamngEarth/roads'] = {
    buildingBoxesNear = function(x, y, r, out)
      asked = { x, y, r }
      for i, b in ipairs(boxes) do out[i] = b end
      return out
    end,
    readyAround = function(aid, x, y, r) asked = { aid, x, y, r } return x < 100 end }
  st.player = { lat = 45.0, lon = 7.0, x = 1, y = 2, z = 3 }
  local l = api.loadedBuildings()
  T.check(asked[1] == 1 and asked[2] == 2 and asked[3] == api.BUILDINGS_RADIUS_DEFAULT_M,
    'loadedBuildings: round the player, 300 m')
  T.check(#l == 3 and l[1].x == -10 and l[2].x == 10 and l[3].x == 50, 'loadedBuildings: nearest first, ties by x')
  T.check(l[1].height == 29 and l[3].z == 2 and l[3].top == 14 and l[3].sizeX == 10, 'loadedBuildings: its box and height')
  l[1].x = 999
  T.check(boxes[3].x == -10, 'loadedBuildings: a copy')
  T.check(#api.loadedBuildings(0, 0, 1e6, 2) == 2 and asked[3] == api.BUILDINGS_RADIUS_MAX_M,
    'loadedBuildings: the limit and the radius capped')
  st.inOurLevel = false
  T.check(api.loadedBuildings(0, 0) == nil, 'loadedBuildings: another level: nil')
  st.inOurLevel = true
  -- collisionReady: roads.readyAround for the anchor
  st.anchorId = 4
  T.check(api.collisionReady(5, 6, 20) == true and asked[1] == 4 and asked[4] == 20, 'collisionReady: the point')
  T.check(api.collisionReady(500, 6) == false and asked[4] == 0, 'collisionReady: not yet')
  T.check(api.collisionReady() == true and asked[2] == 1, 'collisionReady: the player by default')
  st.inOurLevel = false
  T.check(api.collisionReady(1, 1) == nil, 'collisionReady: another level: nil')
  st.inOurLevel = true
  package.loaded['beamngEarth/roads'] = nil
  st.player = nil
end

-- towns: the request sent, its one answer to its own callback (rows to tables), a places answer for its id ignored,
-- timed out once
do
  api._reset()
  sent = {}
  local got = {}
  local id = api.towns(39.28, -76.59, { radius = 30000, limit = 10 }, function(r) got[#got + 1] = r end)
  local q = sent[#sent]
  T.check(id and q.type == 'towns' and q.id == id and q.radius == 30000 and q.limit == 10, 'towns: the request sent')
  api._onPlaces({ id = id, places = {}, complete = true })
  T.check(#got == 0, 'towns: a places answer for its id is not its answer')
  api._onTowns({ id = id, complete = true, towns = { { 'Baltimore', 39.29, -76.61, 'city', 585708, 2100 },
    { 'Towson', 39.40, -76.60, 'town', 0, 13000 }, { 7, 1, 2 } } })
  T.check(#got == 1 and #got[1].towns == 2 and got[1].towns[1].name == 'Baltimore' and got[1].towns[1].class == 'city'
    and got[1].towns[1].population == 585708 and got[1].towns[2].dist == 13000 and got[1].complete,
    'towns: the answer, its rows as tables (a bad row left out)')
  api._onTowns({ id = id, towns = {} })
  T.check(#got == 1, 'towns: one answer only')
  T.check(api.towns(1, 200, print) == nil and api.towns(1, 2) == nil, 'towns: bad coordinates / no callback')
  local late = nil
  api.towns(1, 2, function(r) late = r end)
  api.onUpdate(api.PLACES_TIMEOUT_S + 1)
  T.check(late and late.error == 'timed out' and late.towns and #late.towns == 0, 'towns: timed out once')
end

-- 1.14: place details for rows an api.places answer gave (the app's place_details_result, server placedetails.py;
-- evengineer1ng, #1566)
do
  api._reset()
  sent = {}
  T.check(api.has('placeDetails') and select(2, api.version()) >= 14, 'placeDetails: has()')
  local got = nil
  local row = { id = 'p1', name = 'Glebe\'s Barber Shop', category = 'personal_or_beauty_service', lat = 45.40,
    lon = -75.69, confidence = 0.99, open = '' }
  local did = api.placeDetails({ row, { id = 'p2', lat = '45.41', lon = -75.68 } }, function(r) got = r end)
  local dq = sent[#sent]
  T.check(did and dq.type == 'place_details' and dq.id == did and #dq.places == 2 and dq.places[1].id == 'p1'
    and dq.places[1].name == nil and dq.places[2].lat == 45.41, 'placeDetails: only id, lat, lon sent')
  api._onPlaceDetails({ id = did + 100, details = {} })
  T.check(got == nil, 'placeDetails: another request\'s answer not ours')
  api._onPlaceDetails({ id = did, details = { { id = 'p1', name = 'Glebe\'s Barber Shop',
    address = { freeform = '738 Bank St' }, phones = { '+16134060705' } } }, missing = { 'p2' } })
  T.check(got and got.details[1].address.freeform == '738 Bank St' and got.missing[1] == 'p2' and got.error == nil,
    'placeDetails: the answer')
  got = nil
  api._onPlaceDetails({ id = did, details = {} })
  T.check(got == nil, 'placeDetails: one answer only')
  local tooMany = {}
  for i = 1, api.DETAILS_MAX + 1 do tooMany[i] = { id = 'p' .. i, lat = 1, lon = 2 } end
  local n2, why2 = api.placeDetails(tooMany, print)
  T.check(n2 == nil and why2:find('at most'), 'placeDetails: too many refused')
  T.check(api.placeDetails({}, print) == nil, 'placeDetails: none refused')
  T.check(api.placeDetails({ row }) == nil, 'placeDetails: no callback refused')
  local n3, why3 = api.placeDetails({ { id = 'p1', lat = 1 } }, print)
  T.check(n3 == nil and why3:find('place 1'), 'placeDetails: a row without lon refused')
  connected = false
  T.check(api.placeDetails({ row }, print) == nil, 'placeDetails: not connected')
  connected = true
  local dlate = {}
  api.placeDetails({ row }, function(r) dlate[#dlate + 1] = r error('a broken callback') end)
  api.onUpdate(api.DETAILS_TIMEOUT_S - 1)
  T.check(#dlate == 0, 'placeDetails: not timed out yet')
  api.onUpdate(2)
  T.check(#dlate == 1 and dlate[1].error == 'timed out' and #dlate[1].details == 0, 'placeDetails: timed out once')
  api.onUpdate(api.DETAILS_TIMEOUT_S * 2)
  T.check(#dlate == 1, 'placeDetails: only once')
end

-- (ours, Codex F12 on #1566) a send the transport dropped is refused at once, with no request kept for a later
-- 'timed out'; has('placeDetails') and the call need the app's hello to list it (apiCaps: an older app ignores the
-- message, so its add-on would only ever hear 'timed out')
do
  api._reset()
  sent = {}
  local row = { id = 'p1', lat = 45.40, lon = -75.69 }
  local heard = {}
  sendOk = false
  local n, why = api.placeDetails({ row }, function(r) heard[#heard + 1] = r end)
  sendOk = true
  T.check(n == nil and why == 'Companion server not connected', 'placeDetails: a dropped send refused')
  api.onUpdate(api.DETAILS_TIMEOUT_S * 2)
  T.check(#heard == 0, 'placeDetails: a dropped send kept no request (no later timed out)')
  local okId = api.placeDetails({ row }, function(r) heard[#heard + 1] = r end)
  T.check(okId ~= nil, 'placeDetails: sent once the transport takes it')

  local caps = hello.apiCaps
  hello.apiCaps = nil
  local n0 = #sent
  local n2, why2 = api.placeDetails({ row }, print)
  T.check(not api.has('placeDetails') and n2 == nil and why2 == 'the app is older than this mod' and #sent == n0,
    'placeDetails: an app whose hello has no apiCaps: has() false, refused, nothing sent')
  hello.apiCaps = { 'somethingElse' }
  T.check(not api.has('placeDetails'), 'placeDetails: not in apiCaps: has() false')
  hello.apiCaps = 'placeDetails'
  T.check(not api.has('placeDetails'), 'placeDetails: apiCaps not a list: has() false')
  T.check(api.has('places') and api.has('towns'), 'the other features do not depend on apiCaps')
  hello.apiCaps = caps
  T.check(api.has('placeDetails'), 'placeDetails: listed in apiCaps: has() true')
  local saved = beamngEarth_core.apiCaps
  beamngEarth_core.apiCaps = function() return nil end
  T.check(not api.has('placeDetails'), 'placeDetails: no hello yet: has() false')
  -- connected but the hello not here yet: not an older app, just not connected (Codex r1 P2)
  ready = false
  T.check(not api.has('placeDetails'), 'placeDetails: awaiting the hello: has() false (the last connection\'s caps are not this one\'s)')
  local n3, why3 = api.placeDetails({ row }, print)
  T.check(n3 == nil and why3 == 'Companion server not connected', 'placeDetails: awaiting the hello: not connected, not older')
  ready = true
  beamngEarth_core.apiCaps = saved
end

-- 1.16: place photos (the app's place_photos_result, server placephotos.py; evengineer1ng, #1566)
do
  api._reset()
  sent = {}
  local row = { id = 'p1', name = 'Aberdeen Pavilion', lat = 45.4, lon = -75.69 }
  local caps = hello.apiCaps
  hello.apiCaps = { 'placeDetails', 'placePhotos', 'placePhotosToken' }
  T.check(api.has('placePhotos'), 'placePhotos: has()')
  -- off until the player allows them (settings addonPhotos): refused, nothing sent
  local savedSettings, on = package.loaded['beamngEarth/settings'], false
  package.loaded['beamngEarth/settings'] = { get = function(k) if k == 'addonPhotos' then return on end end }
  local offId, offWhy = api.placePhotos({ row }, {}, print)
  T.check(offId == nil and offWhy == api.PHOTOS_OFF and #sent == 0 and not api.placePhotosAllowed(),
    'placePhotos: off by default: refused, nothing sent')
  on = true
  T.check(api.placePhotosAllowed(), 'placePhotos: allowed once the player turns them on')
  local got
  local id = api.placePhotos({ row, { id = 'p2', lat = 45.41, lon = -75.68 } }, { mapillaryToken = 'MLY|1|ab' },
    function(r) got = r end)
  local q = sent[#sent]
  T.check(id and q.type == 'place_photos' and q.id == id and #q.places == 2 and q.places[1].name == row.name
    and q.places[2].name == '' and q.mapillaryToken == 'MLY|1|ab', 'placePhotos: id, lat, lon, name and the token sent')
  api._onPlacePhotos({ id = id, photos = { { id = 'p1', file = '/temp/beamngEarth/photos/a.jpg' } }, missing = { 'p2' } })
  T.check(got and got.photos[1].id == 'p1' and got.missing[1] == 'p2' and got.error == nil, 'placePhotos: the answer')
  got = nil
  api._onPlacePhotos({ id = id, photos = {} })
  T.check(got == nil, 'placePhotos: one answer only')
  -- an app that records its connection does not list placePhotosToken: the token stays here
  hello.apiCaps = { 'placePhotos' }
  T.check(api.placePhotos({ row }, { mapillaryToken = 'MLY|1|ab' }, print) and sent[#sent].mapillaryToken == nil,
    'placePhotos: no token to an app that does not take it')
  hello.apiCaps = { 'placeDetails' }
  local n = #sent
  local _, older = api.placePhotos({ row }, {}, print)
  T.check(not api.has('placePhotos') and older == 'the app is older than this mod' and #sent == n, 'placePhotos: an older app')
  hello.apiCaps = { 'placePhotos', 'placePhotosToken' }
  local many = {}
  for i = 1, api.PHOTOS_MAX + 1 do many[i] = { id = 'p' .. i, lat = 1, lon = 2 } end
  T.check(api.placePhotos(many, {}, print) == nil and api.placePhotos({ { id = 'p1', lat = 1 } }, {}, print) == nil
    and api.placePhotos({ row }, {}) == nil and #sent == n, 'placePhotos: bad arguments refused')

  -- each add-on (its Lua file) has its own share: PHOTOS_PENDING requests waiting, PHOTOS_WINDOW_PLACES a window
  api._reset()
  local function addon(file)
    return assert(loadstring('local api, places, cb = ... local id, why = api.placePhotos(places, {}, cb) return id, why',
      '@/lua/ge/extensions/' .. file))
  end
  local a, b = addon('a/main.lua'), addon('b/main.lua')
  local late = {}
  local function heard(r) late[#late + 1] = r end
  for _ = 1, api.PHOTOS_PENDING do T.check(a(api, { row }, heard), 'placePhotos: within the share') end
  n = #sent
  local id3, why3 = a(api, { row }, heard)
  T.check(id3 == nil and why3:find('^busy') and #sent == n, 'placePhotos: too many waiting refused')
  local ok, id4 = pcall(a, api, { row }, heard)
  T.check(ok and id4 == nil, 'placePhotos: a pcall does not hide the caller')
  T.check(b(api, { row }, heard), 'placePhotos: another add-on is not held up')
  api.onUpdate(api.PHOTOS_TIMEOUT_S + 1)
  T.check(#late == api.PHOTOS_PENDING + 1 and late[1].error == 'timed out', 'placePhotos: timed out once each')
  many[#many] = nil
  local places = api.PHOTOS_PENDING
  while true do
    local nid, why = a(api, many, heard)
    if not nid then T.check(why:find('^busy') ~= nil, 'placePhotos: the window is full') break end
    places = places + #many
    api._onPlacePhotos({ id = nid })
  end
  T.check(places <= api.PHOTOS_WINDOW_PLACES and places + #many > api.PHOTOS_WINDOW_PLACES, 'placePhotos: places a window')
  api.onUpdate(api.PHOTOS_WINDOW_S)
  T.check(a(api, many, heard), 'placePhotos: a new window')
  package.loaded['beamngEarth/settings'], hello.apiCaps = savedSettings, caps
end

T.done('test_api')
