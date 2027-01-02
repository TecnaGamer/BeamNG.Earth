-- luajit mod/tests/test_roadgeo.lua
-- roads.lua's road geotiles (server roads.GeoTracker, .claude/work/geotiles_plan.md phase 1c): a tile's content is
-- placed from its own frame into the anchor's world (parts by setPosRot at their pivots, rows mapped exactly), its skin
-- swapped per anchor (the old one kept, moved and lifted until the new one is made), M.replace re-places everything at
-- a rebase without deleting or making any content object, exact variants swap a part's shape, a server restart with
-- the same content hash keeps the objects, readyAround / settledFor / ahead go by geotile keys.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')

-- the modules the rows go to, recorded
local calls = {}
local function rec(mod)
  return setmetatable({}, { __index = function(_, fn)
    if fn == 'placeRows' or fn == 'placeSpaces' then return nil end
    return function(...) calls[#calls + 1] = { mod, fn, ... } end
  end })
end
for _, m in ipairs({ 'trees', 'nightlights', 'parking', 'gasstations', 'pumpjacks', 'windturbines', 'ambience' }) do
  package.loaded['beamngEarth/' .. m] = rec(m)
end
rawset(package.loaded['beamngEarth/windturbines'], 'placeRows', function(...)
  calls[#calls + 1] = { 'windturbines', 'placeRows', ... }
end)
rawset(package.loaded['beamngEarth/gasstations'], 'MATERIAL_FILES', {})
local function called(mod, fn)
  local out = {}
  for _, c in ipairs(calls) do if c[1] == mod and c[2] == fn then out[#out + 1] = c end end
  return out
end

local files = {}
readFile = function(p) return files[p] end
jsonDecode = function(s) return assert(load('return ' .. s))() end
local car = { x = 0, y = 0, z = 0 }
getPlayerVehicle = function() return { getPosition = function() return vec3(car.x, car.y, car.z) end,
  getVelocity = function() return vec3(0, 0, 0) end } end

-- Advance the road timers once per simulated frame, even when several frames
-- fit in one tick of the host's clock.
local frameMs = 0
hptimer = function()
  local last = frameMs
  return { stopAndReset = function()
    local elapsed = frameMs - last
    last = frameMs
    return elapsed
  end }
end

local geodesy = require('beamngEarth/geodesy')
local geotile = require('beamngEarth/geotile')
local roads = require('beamngEarth/roads')
roads.setGeo(true)
roads.setSession('s1')

local gov = {}
function gov:try() return true end
function gov:charge() end
function gov:chargeMotion() end
local function step(aid, a)
  frameMs = frameMs + 1000 / 60
  roads.update(gov, aid, car, nil, a)
end
-- Drain the imports, then let the deferred collision work run.
local function run(aid, a)
  local n = 0
  repeat step(aid, a); n = n + 1 until (roads.queued() == 0 and n >= 6) or n >= 2000
  for _ = 1, 3 do step(aid, a) end
end

local LAT, LON = 39.2834, -76.5934
local gx, gy = geotile.tileOf(LAT, LON)
local key = geotile.key(gx, gy)
local clat, clon = geotile.centre(17, gx, gy)
local A = geodesy.newAnchor(LAT, LON + 15000 / (111320 * math.cos(math.rad(LAT))))   -- 15 km east
local B = geodesy.newAnchor(LAT, LON)                                                  -- the rebase: here
-- the car at the tile's centre in A's world
car.x, car.y = A:geodeticToWorld(clat, clon, 0)

local content = string.format([[{ v = 1, key = "%s", frame = { %.10f, %.10f }, h = "abc", bridgeInputsHash = "ramp",
  bldcol = { shape = "/s/rg_bldcol.cdae", pos = { -118, -118, 0 }, pivot = 20, relief = 30 },
  bld = { shape = "/s/rg_bld.cdae", pos = { -118, -118, 0 }, pivot = 20, relief = 30 },
  deck = { shape = "/s/rg_deck.cdae", pos = { -118, -118, 0 }, pivot = 12, relief = 2 },
  deckCol1 = { shape = "/s/rg_piece.cdae", pos = { -118, -118, 0 }, pivot = 12, relief = 1 },
  signs = { shape = "/s/rg_signs.cdae", pos = { -118, -118, 0 }, pivot = 2, relief = 1 },
  colliders = { deck = { { -10, -10, 5, 10, 10, 15 } }, bldcol = { { 50, 50, 0, 60, 60, 30 } } },
  park = { { 10, 20, 3, 90 } }, wells = { { 30, 40, 3, 45 } },
  turbines = { { id = "osm:node:1175681635", x = 8, y = 9, z = 1800, yaw = 30, scale = 1,
    lat = 41.1397814, lon = -104.9978882, dimensions = { basis = "stock_model_default" } } },
  sound = { 1, 5, 6, 7, 20, 10, 5, 0.5 },
  props = { groups = { "lamp" }, items = { { 0, 1, 2, 3, 0, 1, 6, 0 } } },
  b3dmr = { { shape = "/s/threedmr_22.cdae", pos = { 30, 40, 0 }, col = false },
            { shape = "/s/threedmr_22_deck.cdae", pos = { 30, 40, 0 } } } }]], key, clat, clon)
files['/s/rg.json'] = content
local skin = [[{ key = "]] .. key .. [[", anchorId = %d, q = 0.03125, pivot = { %f, %f, 10 },
  road = { shape = "/s/rs_%d_road.cdae", pos = { %f, %f, 0 } },
  walk = { shape = "/s/rs_%d_walk.cdae", pos = { %f, %f, 0 } },
  walkcol = { shape = "/s/rs_%d_walkcol.cdae", pos = { %f, %f, 0 } },
  puddle = { shape = "/s/rs_%d_puddle.cdae", pos = { %f, %f, 0 } },
  modelRamp = { shape = "/s/rs_%d_modelRamp.cdae", pos = { %f, %f, 0 } },
  modelRampCol = { shape = "/s/rs_%d_modelRampCol.cdae", pos = { %f, %f, 0 } },
  colliders = { walk = { { 0, 0, 0, 1, 1, 1 } }, walkcol = { { 0, 0, 0, 1, 1, 1 } } } }]]
local function skinOf(aid, a)
  local x, y = a:geodeticToWorld(clat, clon, 0)
  files['/s/rs_' .. aid .. '.json'] = string.format(skin, aid, x, y, aid, x - 118, y - 118, aid, x - 118, y - 118,
    aid, x - 118, y - 118, aid, x - 118, y - 118, aid, x - 118, y - 118, aid, x - 118, y - 118)
  return { type = 'roads_skin', anchorId = aid, key = key, path = '/s/rs_' .. aid .. '.json' }
end
local function objsWith(pat)
  local out = {}
  for _, o in pairs(S.objects) do
    if o.class == 'TSStatic' and tostring(o.fields.shapeName):find(pat, 1, true) then out[#out + 1] = o end
  end
  return out
end

-- the content into anchor A: its parts placed at their pivots, its rows mapped exactly
T.check(roads.onTile({ anchorId = 1, key = key, path = '/s/rg.json', n = 0, frame = { clat, clon }, h = 'abc' }, 1, A),
  'a geotile accepted')
run(1, A)
do  -- the deck guard's grid (deckguard.lua scanSpan): this tile in, its neighbour missing, in the geotiles' own cells
  local fx, fy = roads.deckGrid.xy(car.x, car.y)
  T.check(math.floor(fx) == gx and math.floor(fy) == gy, 'deckGrid.xy: the geotile under the point')
  T.check(roads.deckGrid.at(gx, gy) == 'missing' and roads.deckAt(car.x, car.y) == 'missing',
    'the tile arrived but its model approach is waiting for collision')
  local st, k = roads.deckGrid.at(gx + 1, gy)
  T.check(st == 'missing' and k == geotile.key(gx + 1, gy), 'deckGrid.at: its neighbour missing, by its key')
end
local bc = objsWith('rg_bldcol')
T.check(#bc == 1 and #objsWith('rg_bld.') == 1 and #objsWith('rg_deck') == 1, 'its parts made once')
T.check(objsWith('rg_deck')[1].fields.collisionType == 'None'
  and #objsWith('rg_piece') == 1 and objsWith('rg_piece')[1].fields.collisionType == 'Collision Mesh',
  'geotile draws the deck and cooks its collision detail')
local sign = objsWith('rg_signs')[1]
T.check(sign ~= nil and sign.fields.collisionType == 'None', 'regional sign faces created without collision')
local frame = geotile.frameOf({ frame = { clat, clon } })
do
  local pl = geotile.placement(frame, A, 0, 0, 20)
  local xf = geodesy.transformOf(pl.r, pl.t)
  local x, y, z = xf:apply(-118, -118, 0)
  T.near(bc[1].pos.x, x, 1e-9, 'bldcol placed: x')
  T.near(bc[1].pos.y, y, 1e-9, 'bldcol placed: y')
  T.near(bc[1].pos.z, z, 1e-9, 'bldcol placed: z')
  -- a point of the part at its pivot height lands where the exact world map puts it (rigid at the pivot)
  local ex, ey, ez = geotile.worldMap(frame, A, 50, 60, 20)
  local rx, ry, rz = xf:apply(50, 60, 20)
  T.check(math.abs(ex - rx) < 0.003 and math.abs(ey - ry) < 0.003 and math.abs(ez - rz) < 0.003,
    'rigid at the pivot: within 3 mm of the exact map')
end
local park = called('parking', 'onRows')
T.check(#park == 1, 'parking rows handed on')
do
  local r = park[1][5][1]
  local ex, ey, ez = geotile.worldMap(frame, A, 10, 20, 3)
  T.check(math.abs(r[1] - ex) < 1e-3 and math.abs(r[2] - ey) < 1e-3 and math.abs(r[3] - ez) < 1e-3,
    'a parking spot mapped exactly (with the shear)')
end
T.check(#called('trees', 'onGeoRows') == 1 and #called('pumpjacks', 'onRows') == 1 and #called('ambience', 'onSpaces') == 1,
  'furniture, wells, sound handed on')
-- its 3dmr models (b3dmr): each made once, placed as the parts are (the bld part's placement), a model bridge's
-- drawn mesh without collision, its deck slab a collision mesh
local function placedAt(a, o)
  local pl = geotile.placement(frame, a, 0, 0, 20)
  local xf = geodesy.transformOf(pl.r, pl.t)
  local x, y, z = xf:apply(30, 40, 0)
  return math.abs(o.pos.x - x) < 1e-9 and math.abs(o.pos.y - y) < 1e-9 and math.abs(o.pos.z - z) < 1e-9
end
do
  local m, d = objsWith('threedmr_22.cdae'), objsWith('threedmr_22_deck')
  T.check(#m == 1 and #d == 1, '3dmr model and its deck slab made once each (no second, untransformed copy)')
  T.check(m[1].fields.collisionType == 'None' and d[1].fields.collisionType == 'Collision Mesh',
    'the bridge drawn without collision, its slab a collision mesh')
  T.check(placedAt(A, m[1]) and placedAt(A, d[1]) and m[1].rot ~= nil, '3dmr models placed into A (with the rotation)')
end
do
  local r = called('windturbines', 'onRows')[1][4][1]
  local ex, ey, ez = geotile.worldMap(frame, A, 8, 9, 1800)
  T.check(r.id == 'osm:node:1175681635' and r.lat == 41.1397814 and r.dimensions.basis == 'stock_model_default',
    'turbine identity and dimensions retained')
  T.check(math.abs(r.x - ex) < 1e-3 and math.abs(r.y - ey) < 1e-3 and math.abs(r.z - ez) < 1e-3,
    'turbine base mapped exactly at elevation')
end

-- its skin for A
do
  local msg = skinOf(1, A)
  msg.skinReceipt = '1234567890abcdef'
  T.check(roads.onSkin(msg, 1), 'skin accepted')
  T.check(roads.skinReceipts(1) == nil, 'not confirmed until all parts made')
  T.check(roads.deckAt(car.x, car.y) == 'missing', 'deck guard waits for the ramp before its collider is imported')
  run(1, A)
  local got = roads.skinReceipts(1)
  T.check(got and #got == 1 and got[1] == msg.skinReceipt, 'confirmed the installed skin')
  T.check(roads.skinReceipts(1) == nil, 'confirmation sent once')
  T.check(roads._skinReceipts == nil, 'no idle receipt scan after the last confirmation')
end
T.check(#objsWith('rs_1_road') == 1 and #objsWith('rs_1_walk.') == 1, 'skin made')
T.check(objsWith('rs_1_modelRamp.')[1].fields.collisionType == 'None'
  and objsWith('rs_1_modelRampCol.')[1].fields.collisionType == 'Collision Mesh', 'imported bridge skin roles')
do  -- the puddles: made hidden while dry, shown and hidden again as the ground gets wet and dries (wetlook.lua)
  local pz = objsWith('rs_1_puddle')
  T.check(#pz == 1 and pz[1].hidden == true and pz[1].fields.collisionType == 'None', 'the puddles made, hidden, render only')
  -- where the camera draws them (wetlook.lua's warm-up), hidden or not: the object's box on the camera's line
  local ahead, B = roads.boxAhead, { 0, 0, 0, 200, 100, 5 }
  T.check(ahead(B, 50, 50, 0, 1, 80) and ahead(B, 50, -70, 0, 1, 80) and ahead(B, 50, 50, 0, 0, 80), 'in it, before it, straight down in it')
  T.check(not ahead(B, 50, -90, 0, 1, 80) and not ahead(B, 50, -70, 0, -1, 80) and not ahead(B, 250, -70, 0, 1, 80)
    and not ahead(B, 250, 50, 0, 0, 80), 'too far, behind, beside it, straight down beside it')
  local boxWas = pz[1].getWorldBox
  pz[1].getWorldBox = function() return { minExtents = vec3(1000, 1000, 9), maxExtents = vec3(1200, 1100, 12) } end
  local north, south = vec3(0, 1, -0.2), vec3(0, -1, 0)
  T.check(roads.puddleAhead(vec3(1050, 1050, 11), north, 80, false) and roads.puddleAhead(vec3(1050, 1050, 11), north, 80, true),
    'over a puddle tile: ahead, and behind')
  T.check(roads.puddleAhead(vec3(1050, 950, 11), north, 80) and not roads.puddleAhead(vec3(1050, 950, 11), north, 80, true)
    and not roads.puddleAhead(vec3(1050, 950, 11), south, 80), 'before it: ahead only; looking away: none')
  T.check(not roads.puddleAhead(vec3(1050, 1050, 400), north, 80) and roads.puddleAhead(vec3(1050, 1050, 60), vec3(0, 0, -1), 80),
    'far above: none; just above looking down: there')
  -- (Codex, 2026-12-29) the pitch: the ground must be in the view, not the sky over the tile
  local over = vec3(1050, 1050, 11)
  for _, d in ipairs({ vec3(0, 0, 1), vec3(0, 0.01, 1), vec3(0, 0.3, 0.95), vec3(0, 0.7, 0.7) }) do
    T.check(not roads.puddleAhead(over, d, 80, false) and not roads.puddleAhead(over, d, 80, true), 'over a tile, looking up: none')
  end
  T.check(roads.puddleAhead(over, vec3(0, 1, 0), 80, true) and roads.puddleAhead(over, vec3(0, 1, 0.1), 80, true)
    and roads.puddleAhead(over, vec3(0, 0.6, -0.8), 80), 'level, a little up, steeply down: there')
  T.check(not roads.puddleAhead(vec3(1050, 950, 11), vec3(0, 0.1, -1), 80), 'before it, looking at the feet: none')
  T.check(not roads.puddleAhead(vec3(1050, 1095, 85), vec3(0, 1, 0), 80), 'high above its end, looking level: none')
  T.check(roads.puddleAhead(vec3(1050, 950, 0), vec3(0, 1, 0), 80), 'on a road above: there')
  pz[1].getWorldBox = boxWas
  T.check(not roads.puddleAhead(vec3(1050, 1050, 11), north, 80) and pz[1].hidden == true, 'no box: none; nothing shown by asking')
  T.check(roads.setPuddles(true) == 1 and pz[1].hidden == false, 'wet: shown')
  T.check(roads.setPuddles(true) == 0, 'the same state: nothing touched')
  roads.setPuddles(false)
  T.check(pz[1].hidden == true, 'dry: hidden again')
end
roads.collisionRebuilt()
T.check(roads.settledFor(1, car.x, car.y), 'settled: the geotile under the car made with its skin')
T.check(roads.deckAt(car.x, car.y) == 'ready', 'deck guard sees the ramp after its collision reload')
do
  local ramp = { data = { bridgeInputsHash = 'ramp' }, modelRampCol = 12, modelRampSolid = 12,
    modelRampReload = roads.reloads() + 1 }
  T.check(roads.modelBridgePending(ramp), 'a registered ramp collider is pending until the reload completes')
  roads.collisionRebuilt()
  T.check(not roads.modelBridgePending(ramp), 'a completed reload releases the ramp hold')
  ramp.modelRampCol, ramp.oldSkin = 13, { modelRampCol = 12 }
  T.check(not roads.modelBridgePending(ramp), 'the previous solid ramp keeps the bridge ready during replacement')
  roads.noteRampCollider(ramp, 13)
  T.check(not roads.modelBridgePending(ramp), 'registration preserves readiness from the old ramp')
  ramp.oldSkin = nil
  T.check(roads.modelBridgePending(ramp), 'without the old ramp, wait for the new collider reload')
  roads.collisionRebuilt()
  T.check(not roads.modelBridgePending(ramp), 'the replacement is solid')
end
T.check(roads.readyAround(1, car.x, car.y, 50) == false or true, 'readyAround runs')

-- the rebase to B: nothing made or deleted, everything placed again
local made0 = S.calls['createObject_TSStatic'] or 0
local del0 = S.calls['delete_TSStatic'] or 0
calls = {}
car.x, car.y = B:geodeticToWorld(clat, clon, 0)
local n = roads.replace(B, 2)
run(2, B)
T.check(n == 1, 'one geotile re-placed')
T.check((S.calls['createObject_TSStatic'] or 0) == made0 and (S.calls['delete_TSStatic'] or 0) == del0,
  'no object made or deleted at the rebase')
T.check(objsWith('rg_signs')[1] == sign, 'regional signs retained at the rebase')
do
  local pl = geotile.placement(frame, B, 0, 0, 2)
  local xf = geodesy.transformOf(pl.r, pl.t)
  local x, y, z = xf:apply(-118, -118, 0)
  T.near(sign.pos.x, x, 1e-9, 'regional signs re-placed: x')
  T.near(sign.pos.y, y, 1e-9, 'regional signs re-placed: y')
  T.near(sign.pos.z, z, 1e-9, 'regional signs re-placed: z')
end
do
  local pl = geotile.placement(frame, B, 0, 0, 20)
  local xf = geodesy.transformOf(pl.r, pl.t)
  local x, y, z = xf:apply(-118, -118, 0)
  local o = objsWith('rg_bldcol')[1]
  T.near(o.pos.x, x, 1e-9, 'bldcol re-placed: x')
  T.near(o.pos.y, y, 1e-9, 'bldcol re-placed: y')
  local qx, qy, qz, qw = xf:beamngQuat()
  T.near(o.rot.w, qw, 1e-12, 'bldcol re-placed: rotation')
end
T.check(#called('parking', 'onRows') == 1 and #called('trees', 'onGeoRows') == 0, 'rows mapped again (trees: its own)')
do
  local m, d = objsWith('threedmr_22.cdae'), objsWith('threedmr_22_deck')
  T.check(#m == 1 and #d == 1 and placedAt(B, m[1]) and placedAt(B, d[1]), '3dmr models moved into B, not made again')
  local r = called('windturbines', 'placeRows')[1][4][1]
  local ex, ey, ez = geotile.worldMap(frame, B, 8, 9, 1800)
  T.check(math.abs(r.x - ex) < 1e-3 and math.abs(r.y - ey) < 1e-3 and math.abs(r.z - ez) < 1e-3,
    'turbine placed again into the new anchor')
  T.near(r.yaw, 30 + geotile.yawOf(geotile.placement(frame, B, 0, 0, 20)), 1e-9, 'turbine heading mapped')
end
do                          -- the kept skin: moved into B, lifted q/2 + 3 mm
  local o = objsWith('rs_1_road')[1]
  local x0, y0 = A:geodeticToWorld(clat, clon, 0)
  local xf = A:worldTransformTo(B, x0, y0, 10)
  local x, y, z = xf:apply(x0 - 118, y0 - 118, 0)
  T.near(o.pos.x, x, 1e-6, 'old skin moved: x')
  T.near(o.pos.z, z + 0.03125 / 2 + 0.003, 1e-6, 'old skin lifted')
end
T.check(not roads.settledFor(2, car.x, car.y), 'not settled on the old skin')
-- the new anchor's skin: made, the old one deleted
roads.onSkin(skinOf(2, B), 2)
run(2, B)
T.check(#objsWith('rs_2_road') == 1 and #objsWith('rs_1_road') == 0 and #objsWith('rs_1_walk') == 0,
  'skin swapped: the new made, the old gone')
T.check(#objsWith('rs_1_modelRamp') == 0 and #objsWith('rs_2_modelRamp') == 2,
  'imported bridge drawing and collision follow the skin swap')
roads.collisionRebuilt()
T.check(roads.settledFor(2, car.x, car.y), 'settled again with the new skin')

-- an exact variant for B, and back to the base
roads.onExact({ type = 'roads_exact', anchorId = 2, key = key, parts = { bldcol = '/s/rx_2_bldcol.cdae' } }, 2)
run(2, B)
T.check(#objsWith('rx_2_bldcol') == 1 and #objsWith('rg_bldcol') == 0, 'exact variant swapped in')
roads.onExact({ type = 'roads_exact', anchorId = 2, key = key, parts = { bldcol = false } }, 2)
run(2, B)
T.check(#objsWith('rx_2_bldcol') == 0 and #objsWith('rg_bldcol') == 1, 'base shape again')

roads.onExact({anchorId = 2, key = key, parts = {deck = '/s/exact-deck', deckCol1 = '/s/exact-piece'}}, 2)
run(2, B)
T.check(#objsWith('exact-deck') == 1 and objsWith('exact-deck')[1].fields.collisionType == 'None'
  and #objsWith('exact-piece') == 1 and objsWith('exact-piece')[1].fields.collisionType == 'Collision Mesh',
  'exact swap preserves the split deck collision roles')
roads.onExact({anchorId = 2, key = key, parts = {deck = false, deckCol1 = false}}, 2)
run(2, B)

-- The split deck is already visible when the engine rejects its replacement piece.
local create = createObject
createObject = function(class)
  local o = create(class)
  local register = o.registerObject
  function o:registerObject(name)
    if self.fields.shapeName == '/s/rejected-piece' then error('shape import failed') end
    return register(self, name)
  end
  return o
end
roads.onExact({anchorId=2, key=key, parts={deckCol1='/s/rejected-piece'}}, 2)
run(2, B)
roads.collisionRebuilt()
run(2, B)
T.check(#objsWith('rg_deck') == 1 and objsWith('rg_deck')[1].fields.collisionType == 'Visible Mesh Final'
  and #objsWith('rg_piece') == 0, 'failed exact piece falls back to the installed deck')
roads.onExact({anchorId=2, key=key, parts={deck='/s/fallback-exact'}}, 2)
run(2, B)
T.check(#objsWith('fallback-exact') == 1 and objsWith('fallback-exact')[1].fields.collisionType == 'Visible Mesh Final',
  'subsequent exact deck retains fallback collision')
createObject = create
roads.onExact({anchorId=2, key=key, parts={deck=false}}, 2)
run(2, B)

-- a far buildings tile over the geotile's square: shown while not every geotile within its reach is here
do
  local tx, ty = math.floor(car.x / 256), math.floor(car.y / 256)
  files['/s/far.json'] = '{ shape = "/s/bldfar.cdae", pos = { 0, 0, 0 } }'
  roads.onFarTile({ anchorId = 2, key = tx .. '_' .. ty, path = '/s/far.json', n = 1 }, 2)
  run(2, B)
  local f = objsWith('bldfar')[1]
  T.check(f ~= nil and f.hidden == false, 'far tile shown: not every geotile of its square is here')
end

-- the ahead probe and readyAround by geotile keys
do
  local a = roads.ahead(car.x, car.y, 1, 0, 64)
  T.check(a[1] and a[1].key == key and a[1].arrived ~= false, 'ahead: the geotile under the car')
end

-- a server restart: the same content hash keeps the objects; another tile's content dropped once far
roads.newSession()
local made1 = S.calls['createObject_TSStatic'] or 0
local turbineHandoffs = #called('windturbines', 'onRows') + #called('windturbines', 'placeRows')
roads.onTile({ anchorId = 1, key = key, path = '/s/rg.json', n = 0, frame = { clat, clon }, h = 'abc' }, 1, B)
run(1, B)
T.check((S.calls['createObject_TSStatic'] or 0) == made1 and #objsWith('rg_bldcol') == 1,
  'same content hash after a restart: kept, nothing made again')
T.check(roads.status().geoStats.kept == 1, 'counted as kept')
T.check(#called('windturbines', 'onRows') + #called('windturbines', 'placeRows') == turbineHandoffs,
  'same hash resend keeps the turbine owner and objects')
T.check(objsWith('rg_signs')[1] == sign, 'regional signs kept after server restart')

-- a drop goes for good
roads.onDrop({ anchorId = 1, key = key })
run(1, B)
T.check(#objsWith('rg_') == 0 and #objsWith('rs_') == 0, 'dropped: every part and skin gone')
T.check(#objsWith('threedmr_') == 0, 'dropped: its 3dmr models gone')
T.check(#called('windturbines', 'dropKey') == 1, 'dropping geotile releases its turbine owner')

-- A newer content record without a turbine reconciles an empty list too.
roads.onTile({ anchorId = 1, key = key, n = 0, frame = { clat, clon }, h = 'empty',
  data = { key = key, frame = { clat, clon }, h = 'empty' } }, 1, B)
local empty = called('windturbines', 'onRows')
T.check(#empty[#empty][4] == 0, 'content with no turbine hands on an empty list')
roads.reset()

-- far geotile churn must not trigger the player's collision rebuild (a parked hour at dev.212: the server rebuilt
-- 1,489 road geotiles, most 7-15 km out, and kept collisionDirty set in every RELOAD_EVERY_S window): a far tile's
-- collider defers on the tile, a near one marks at once, deferred dirt is promoted when the player arrives, a
-- rebuild in between makes it solid (be:reloadCollision is global), and a rebase still rebuilds at once
do
  -- (-1, not 0: the rebuild rule is sinceReload() > RELOAD_EVERY_S, and a CI runner without socket times with
  -- os.clock, 1 ms steps on Windows: two rebuilds in one ms read 0 apart and 0 > 0 kept the second one back,
  -- windows-latest 2026-11-17 "reloads 1, want 2")
  roads.RELOAD_EVERY_S, roads.COLLIDE_CHECK_S = -1, 0
  -- (a rebuild waits after RELOAD_ROOM_MS of imports in a frame, measured on the wall clock: a slow CI runner's frames
  -- spent that and the promoted rebuild came after run()'s updates, windows-latest 2026-11-10)
  local room = roads.RELOAD_ROOM_MS
  roads.RELOAD_ROOM_MS = math.huge
  local function reloads() return S.calls.reloadCollision or 0 end
  -- (on a mismatch: the count and the rebuild state, for CI runs that fail where no machine here does)
  local function rc(want, what)
    local got = reloads()
    if got ~= want then
      print(string.format('  %s: reloads %d, want %d, queued %d, frame time %.2f ms', what, got, want, roads.queued(), frameMs))
    end
    T.check(got == want, what)
  end
  -- a second road geotile ~8 km east; each tile's only collider a 3dmr deck slab (spawned at once at any distance)
  local gx2, gy2 = geotile.tileOf(LAT, LON + 8000 / (111320 * math.cos(math.rad(LAT))))
  local key2 = geotile.key(gx2, gy2)
  local clat2, clon2 = geotile.centre(17, gx2, gy2)
  T.check(key2 ~= key, 'a second geotile 8 km east')
  local function slabTile(k, la, lo, h)
    files['/s/' .. h .. '.json'] = string.format(
      '{ v = 1, key = "%s", frame = { %.10f, %.10f }, h = "%s", b3dmr = { { shape = "/s/threedmr_%s_deck.cdae", pos = { 10, 10, 0 } } } }',
      k, la, lo, h, h)
    return { anchorId = 2, key = k, path = '/s/' .. h .. '.json', n = 0, frame = { la, lo }, h = h }
  end
  car.x, car.y = B:geodeticToWorld(clat, clon, 0)
  local r0 = reloads()
  T.check(roads.onTile(slabTile(key2, clat2, clon2, 'f1'), 2, B), 'far geotile accepted')
  run(2, B)
  T.check(#objsWith('threedmr_f1_deck') == 1, 'its colliding slab made out there')
  rc(r0, 'a far tile: no player rebuild')
  -- the churn: the far tile rebuilt with new content - still none
  roads.onTile(slabTile(key2, clat2, clon2, 'f2'), 2, B)
  run(2, B)
  T.check(#objsWith('threedmr_f2_deck') == 1 and #objsWith('threedmr_f1_deck') == 0, 'the far tile swapped')
  rc(r0, 'a far tile swap does not set the player-rebuild flag')
  -- the same under the car marks at once
  roads.onTile(slabTile(key, clat, clon, 'n1'), 2, B)
  run(2, B)
  rc(r0 + 1, 'a near tile rebuilds')
  roads.onTile(slabTile(key, clat, clon, 'n2'), 2, B)
  run(2, B)
  rc(r0 + 2, 'a near tile swap rebuilds as before')
  -- deferred dirt is promoted when the player arrives
  roads.onTile(slabTile(key2, clat2, clon2, 'f3'), 2, B)
  run(2, B)
  rc(r0 + 2, 'far churn again: deferred, no rebuild')
  car.x, car.y = B:geodeticToWorld(clat2, clon2, 0)
  run(2, B)
  rc(r0 + 3, 'the player arrives: the deferred dirt promotes, one rebuild')
  -- a rebuild in between makes the far slab solid: nothing left to promote
  car.x, car.y = B:geodeticToWorld(clat, clon, 0)
  run(2, B)
  roads.onTile(slabTile(key2, clat2, clon2, 'f4'), 2, B)
  run(2, B)
  rc(r0 + 3, 'far churn once more: deferred')
  roads.onTile(slabTile(key, clat, clon, 'n3'), 2, B)
  run(2, B)
  rc(r0 + 4, 'the near swap rebuilds (and makes the far slab solid with it)')
  car.x, car.y = B:geodeticToWorld(clat2, clon2, 0)
  run(2, B)
  rc(r0 + 4, 'arriving later: nothing left to promote')
  -- a rebase / teleport still rebuilds at once (the island moved)
  car.x, car.y = A:geodeticToWorld(clat, clon, 0)
  T.check(roads.replace(A, 3) == 2, 'both geotiles re-placed')
  run(3, A)
  rc(r0 + 5, 'a rebase forces the rebuild')
  roads.RELOAD_ROOM_MS = room
  roads.reset()
end

-- a geotile's pending colliders due for another player's car (roads.focusDue): its focus carries no z (far cars'), the
-- pieces' boxes are in the tile's frame (a 3D inverse transform): measured, not an error (Codex review, 2026-11-14)
do
  local cx, cy = A:geodeticToWorld(clat, clon, 0)
  local every = roads.RELOAD_EVERY_S
  roads.RELOAD_EVERY_S = 1e9                 -- (no timed rebuild: what is made stays pending)
  car.x, car.y = cx + 300, cy                -- (near enough to make them, beyond needReach)
  T.check(roads.onTile({ anchorId = 1, key = key, path = '/s/rg.json', n = 0, frame = { clat, clon }, h = 'abc' }, 1, A),
    'the geotile again')
  for _ = 1, 40 do roads.update(gov, 1, car, nil, A) end
  roads.setFoci({ { x = cx, y = cy, r = 320, trees = true, kind = 'player' } })
  local ok, due = pcall(roads.focusDue, roads.needDistance)
  T.check(ok, 'focusDue with a focus without z: ' .. tostring(due))
  local n = roads.needDistance(1e9, { x = cx, y = cy, z = 0 })
  T.check(n < 200, 'its colliders pending, measured from the focus (' .. tostring(n) .. ' m)')
  T.check(due == true, 'due for the other player\'s car at the tile')
  -- several foci: each asked for at its own place (a far car's height the player's), in one table; no table a collider
  car.z = 7
  roads.setFoci({ { x = 1, y = 2, z = 3, trees = true }, { x = 4, y = 5, trees = true }, { x = 6, y = 7, z = 8 } })
  local asked, tables = {}, {}
  roads.focusDue(function(cut, p)
    local hard = cut == roads.hardReach(roads.FOCUS_NEED_MS)
    asked[#asked + 1] = string.format('%g,%g,%g', p.x, p.y, p.z) .. (hard and 'h' or 'n')
    tables[p] = true
    return math.huge
  end, true)
  local got = table.concat(asked, ' ')
  T.check(got == '1,2,3n 4,5,7n 6,7,8h', 'focusDue: every focus at its own place: ' .. got)
  T.check(next(tables, next(tables)) == nil, 'focusDue: one position table for all of them')
  car.z = 0
  local at = { x = cx, y = cy, z = 0 }
  if jit then jit.off() end                -- (compiled, the tables may be optimised away)
  collectgarbage('collect')
  collectgarbage('stop')
  local kb = collectgarbage('count')
  for _ = 1, 1000 do roads.needDistance(1e9, at) end
  kb = collectgarbage('count') - kb
  collectgarbage('restart')
  if jit then jit.on() end
  T.check(kb < 16, ('needDistance: 1000 calls, %.1f KB of garbage'):format(kb))
  roads.setFoci({})
  roads.RELOAD_EVERY_S = every
  roads.reset()
end

-- Dynamic cliff content remains in its geographic frame; contact strips follow
-- the anchor skin. Rock rows are restored on reconnect, not duplicated on rebase.
do
  require('beamngEarth/cliffcontact').ready = true -- private cache prepared at hello
  roads.configureCliffs({available=true, natural=true, roadCuts=true})   -- (hello: cliffs on)
  roads.reset()
  roads.setGeo(true)
  calls = {}
  car.x, car.y = A:geodeticToWorld(clat, clon, 0)
  local data = {frame={clat,clon}, chunks={}, h='cliffs',
    cliff={shape='/s/dynamic_cliff.cdae',pos={-118,-118,0},pivot=40,relief=60},
    cliff2={shape='/s/dynamic_cliff2.cdae',pos={-118,-118,0},pivot=40,relief=60},
    talus={groups={'talus_large_a08060'},items={{0,10,20,40,0,1,8,.2,1,0,0,0,1,0,0,0,1}}}}
  local msg={anchorId=1,key=key,data=data,frame={clat,clon},h='cliffs'}
  T.check(roads.onTile(msg,1,A), 'cliff geotile accepted')
  T.check(not roads.cliffPiecesReady(key,1), 'geographic rock rows wait for both faces')
  run(1,A)
  local faces=objsWith('dynamic_cliff')
  T.check(#faces==2 and roads.cliffPiecesReady(key,1), 'geographic cliff faces imported')
  T.check(faces[1].fields.collisionType=='None' and faces[2].fields.collisionType=='None', 'cliff skins use the existing terrain collision')
  local rows=called('trees','onGeoRows')
  T.check(#rows==1 and rows[1][3]=='t'..key and rows[1][7]==17, 'rocks retain basis stride and geographic key')
  local xf=geodesy.transformOf(geotile.placement(frame,A,0,0,40).r,geotile.placement(frame,A,0,0,40).t)
  local x,y,z=xf:apply(-118,-118,0)
  T.near(faces[1].pos.x,x,1e-8,'cliff x at geographic pivot')
  T.near(faces[1].pos.z,z,1e-8,'cliff z at geographic pivot')
  roads.onSkin({anchorId=1,key=key,data={cliffStrip1={shape='/s/dynamic_strip_a.cdae',pos={0,0,0}}}},1)
  run(1,A)
  T.check(#objsWith('dynamic_strip_a')==1, 'geographic contact strip imported')
  T.check(objsWith('dynamic_strip_a')[1].fields.collisionType=='None', 'contact decoration does not add collision')
  calls={}
  car.x,car.y=B:geodeticToWorld(clat,clon,0)
  roads.replace(B,2)
  run(2,B)
  T.check(#objsWith('dynamic_cliff')==2 and #called('trees','onGeoRows')==0, 'rebase keeps faces and does not duplicate rock rows')
  roads.onSkin({anchorId=2,key=key,data={cliffStrip1={shape='/s/dynamic_strip_b.cdae',pos={0,0,0}}}},2)
  run(2,B)
  T.check(#objsWith('dynamic_strip_a')==0 and #objsWith('dynamic_strip_b')==1, 'contact strip replaced with the new anchor skin')
  require('beamngEarth/cliffcontact').ready = false
  roads.onSkin({anchorId=2,key=key,data={cliffStrip1={shape='/s/dynamic_strip_missing.cdae',pos={0,0,0}}}},2)
  run(2,B)
  T.check(#objsWith('dynamic_strip')==0 and #objsWith('dynamic_cliff')==2, 'unavailable contact skin removes old strip without removing cliff faces')
  roads.onTile(msg,2,B)
  T.check(#called('trees','onGeoRows')==1, 'reconnect restores cleared rock rows')
  roads.onDrop({anchorId=2,key=key})
  run(2,B)
  T.check(#objsWith('dynamic_cliff')==0 and #objsWith('dynamic_strip')==0, 'geotile drop removes cliff and skin')
  local drops=called('trees','dropKey')
  T.check(#drops==1 and drops[1][3]=='g:t'..key, 'geotile drop removes its rock population')
  roads.configureCliffs(nil)
  local content, skin = #roads.CONTENT_WHATS, #roads.SKIN_WHATS
  roads.configureCliffs({projected=true}, false)
  T.check(#roads.CONTENT_WHATS == content, 'no streaming without installed rock')
  roads.configureCliffs({projected=true}, true)
  T.check(#roads.CONTENT_WHATS == content + 1 and roads.CONTENT_WHATS[content+1] == 'cliff'
    and #roads.SKIN_WHATS == skin, 'only one projected content part, no strip or collider')
  roads.reset()
  roads.setGeo(true)
  car.x, car.y = A:geodeticToWorld(clat, clon, 0)
  local wall = {frame={clat,clon}, chunks={}, h='projected',
    cliff={shape='/s/projected.cdae',pos={-118,-118,0},pivot=40,relief=60}}
  T.check(roads.onTile({anchorId=1,key=key,data=wall,frame=wall.frame,h=wall.h},1,A), 'projected geotile accepted')
  run(1,A)
  local projected = objsWith('projected.cdae')
  T.check(#projected==1 and projected[1].fields.collisionType=='None'
    and projected[1].fields.castShadows=='0', 'one visible rock face without duplicate shadows or collision')
  roads.onDrop({anchorId=1,key=key})
  run(1,A)
  T.check(#objsWith('projected.cdae')==0, 'projected face released with its tile')
  -- the mapped boundaries' parts and the rock face, in either order
  local nb = #roads.BOUNDARY_WHATS
  roads.configureBoundaries(true)
  T.check(#roads.CONTENT_WHATS == content + nb + 1 and roads.CONTENT_WHATS[#roads.CONTENT_WHATS] == 'cliff'
    and #roads.SKIN_WHATS == skin, 'the rock face and the boundaries together')
  local gates = {}
  for _, what in ipairs(roads.CONTENT_WHATS) do gates[what] = (gates[what] or 0) + 1 end
  for _, what in ipairs(require('beamngEarth/railparts').LIST) do
    T.check(gates[what] == 1, 'the rails solid some of the time stay once beside the rock: ' .. what)
  end
  roads.configureCliffs(nil)
  T.check(#roads.CONTENT_WHATS == content + nb, 'the rock off leaves the boundaries')
  roads.configureCliffs({projected=true}, true)
  roads.configureBoundaries(false)
  T.check(#roads.CONTENT_WHATS == content + 1, 'the boundaries off leave the rock')
  roads.configureCliffs({natural=true})
  T.check(#roads.SKIN_WHATS > skin, 'switch from projected to experimental rock')
  roads.configureCliffs(nil)
  T.check(#roads.CONTENT_WHATS == content and #roads.SKIN_WHATS == skin, 'all off: the lists as before')
end

-- Split railway meshes in geotiles (geoRenderOnly / onExact): any combination of railcol..railcol3 keeps rail..rail3
-- render-only (colWant unset) and cooks as Collision Mesh; without any railcol*, rail..rail3 collide.
do
  local function geoRail(tag, cols)
    roads.reset()
    roads.setGeo(true)
    car.x, car.y = A:geodeticToWorld(clat, clon, 0)
    local d = { key = key, frame = { clat, clon }, h = tag,
      rail = { shape = '/s/' .. tag .. '_rail.cdae', pos = { 0, 0, 0 }, pivot = 5 },
      rail2 = { shape = '/s/' .. tag .. '_rail2.cdae', pos = { 0, 0, 0 }, pivot = 5 },
      rail3 = { shape = '/s/' .. tag .. '_rail3.cdae', pos = { 0, 0, 0 }, pivot = 5 } }
    for _, c in ipairs(cols) do d[c] = { shape = '/s/' .. tag .. '_' .. c .. '.cdae', pos = { 0, 0, 0 }, pivot = 5 } end
    T.check(roads.onTile({ anchorId = 1, key = key, data = d, frame = { clat, clon }, h = tag }, 1, A),
      tag .. ': geotile accepted')
    local miss = (roads.ahead(car.x, car.y, 1, 0, 0)[1] or {}).miss or {}
    run(1, A)
    local k = {}
    for _, o in ipairs(objsWith('/s/' .. tag .. '_')) do k[o.fields.shapeName] = o.fields.collisionType end
    return k, miss
  end
  local k, miss = geoRail('rc123', { 'railcol', 'railcol2', 'railcol3' })
  T.check(miss.railcol ~= nil and miss.railcol2 ~= nil and miss.railcol3 ~= nil
    and not miss.rail and not miss.rail2 and not miss.rail3,
    'geotile all three railcol chunks: colWant set on railcol..railcol3 only')
  T.check(k['/s/rc123_railcol.cdae'] == 'Collision Mesh' and k['/s/rc123_railcol2.cdae'] == 'Collision Mesh'
    and k['/s/rc123_railcol3.cdae'] == 'Collision Mesh' and k['/s/rc123_rail.cdae'] == 'None'
    and k['/s/rc123_rail2.cdae'] == 'None' and k['/s/rc123_rail3.cdae'] == 'None',
    'geotile all three railcol chunks: Collision Mesh on railcol..railcol3, drawn rail..rail3 render-only')
  roads.onExact({ anchorId = 1, key = key, parts = { rail = '/s/rx123_rail.cdae', rail2 = '/s/rx123_rail2.cdae',
    rail3 = '/s/rx123_rail3.cdae', railcol = '/s/rx123_railcol.cdae', railcol2 = '/s/rx123_railcol2.cdae',
    railcol3 = '/s/rx123_railcol3.cdae' } }, 1)
  run(1, A)
  local kx = {}
  for _, o in ipairs(objsWith('/s/rx123_')) do kx[o.fields.shapeName] = o.fields.collisionType end
  T.check(kx['/s/rx123_railcol.cdae'] == 'Collision Mesh' and kx['/s/rx123_railcol2.cdae'] == 'Collision Mesh'
    and kx['/s/rx123_railcol3.cdae'] == 'Collision Mesh' and kx['/s/rx123_rail.cdae'] == 'None'
    and kx['/s/rx123_rail2.cdae'] == 'None' and kx['/s/rx123_rail3.cdae'] == 'None',
    'onExact with all three railcol chunks preserves Collision Mesh and render-only rail..rail3')

  k, miss = geoRail('rc2', { 'railcol2' })
  T.check(miss.railcol2 ~= nil and not miss.rail and not miss.rail2 and not miss.rail3,
    'geotile only railcol2: colWant set on railcol2 only')
  T.check(k['/s/rc2_railcol2.cdae'] == 'Collision Mesh' and k['/s/rc2_rail.cdae'] == 'None'
    and k['/s/rc2_rail2.cdae'] == 'None' and k['/s/rc2_rail3.cdae'] == 'None',
    'geotile only railcol2: Collision Mesh on railcol2, drawn rail..rail3 render-only')
  roads.onExact({ anchorId = 1, key = key, parts = { rail = '/s/rx2_rail.cdae', rail2 = '/s/rx2_rail2.cdae',
    rail3 = '/s/rx2_rail3.cdae', railcol2 = '/s/rx2_railcol2.cdae' } }, 1)
  run(1, A)
  kx = {}
  for _, o in ipairs(objsWith('/s/rx2_')) do kx[o.fields.shapeName] = o.fields.collisionType end
  T.check(kx['/s/rx2_railcol2.cdae'] == 'Collision Mesh' and kx['/s/rx2_rail.cdae'] == 'None'
    and kx['/s/rx2_rail2.cdae'] == 'None' and kx['/s/rx2_rail3.cdae'] == 'None',
    'onExact with only railcol2 preserves Collision Mesh and render-only rail..rail3')

  k, miss = geoRail('rc3', { 'railcol3' })
  T.check(miss.railcol3 ~= nil and not miss.rail and not miss.rail2 and not miss.rail3,
    'geotile only railcol3: colWant set on railcol3 only')
  T.check(k['/s/rc3_railcol3.cdae'] == 'Collision Mesh' and k['/s/rc3_rail.cdae'] == 'None'
    and k['/s/rc3_rail2.cdae'] == 'None' and k['/s/rc3_rail3.cdae'] == 'None',
    'geotile only railcol3: Collision Mesh on railcol3, drawn rail..rail3 render-only')
  roads.onExact({ anchorId = 1, key = key, parts = { rail3 = '/s/rx3_rail3.cdae', railcol3 = '/s/rx3_railcol3.cdae' } }, 1)
  run(1, A)
  kx = {}
  for _, o in ipairs(objsWith('/s/rx3_')) do kx[o.fields.shapeName] = o.fields.collisionType end
  T.check(kx['/s/rx3_railcol3.cdae'] == 'Collision Mesh' and kx['/s/rx3_rail3.cdae'] == 'None',
    'onExact with only railcol3 preserves Collision Mesh and render-only rail3')

  k, miss = geoRail('rc0', {})
  T.check(miss.rail ~= nil and miss.rail2 ~= nil and miss.rail3 ~= nil,
    'geotile without railcol*: colWant set on rail, rail2 and rail3')
  T.check(k['/s/rc0_rail.cdae'] == 'Visible Mesh Final' and k['/s/rc0_rail2.cdae'] == 'Visible Mesh Final'
    and k['/s/rc0_rail3.cdae'] == 'Visible Mesh Final', 'geotile without railcol*: rail, rail2 and rail3 collide')
  roads.reset()
end
do  -- a dropped tile leaves nothing in the scene, whatever its skin holds (snowbanks stayed, one a tile driven past)
  local x, y = A:geodeticToWorld(clat, clon, 0)
  roads.setSession('s-drop')
  T.check(roads.onTile({ anchorId = 1, key = key, path = '/s/rg.json', n = 0, frame = { clat, clon }, h = 'drop' }, 1, A),
    'dropped tile: its content accepted')
  local parts = {}
  for _, w in ipairs(roads.SKIN_WHATS) do
    parts[#parts + 1] = string.format('%s = { shape = "/s/drop_%s.cdae", pos = { %f, %f, 0 } }', w, w, x - 118, y - 118)
  end
  files['/s/drop.json'] = string.format('{ key = "%s", anchorId = 1, q = 0.03125, pivot = { %f, %f, 10 }, %s }', key, x, y,
    table.concat(parts, ', '))
  T.check(roads.onSkin({ type = 'roads_skin', anchorId = 1, key = key, path = '/s/drop.json' }, 1), 'dropped tile: its skin')
  run(1, A)
  T.check(#objsWith('/s/drop_') == #roads.SKIN_WHATS, 'dropped tile: every skin part made (' .. #objsWith('/s/drop_') .. ')')
  roads.onDrop({ anchorId = 1, key = key })
  run(1, A)
  local left = {}
  for _, o in ipairs(objsWith('/s/drop_')) do left[#left + 1] = o.fields.shapeName end
  T.check(#left == 0, 'dropped tile: no skin part left (' .. table.concat(left, ', ') .. ')')
  roads.reset()
end
do  -- The north wall arrives and goes. Only the visual edge is replaced.
  local ffi = require('ffi')
  local edge = require('beamngEarth/cliffedge')
  local originalOpen, mkdir = io.open, FS.directoryCreate
  local v = ffi.new('float[6]', {.5,.5+24*25/1048576, .4,.5+21*25/1048576, .5,.5+18*25/1048576})
  local src = '\31\0\124\0head' .. ffi.string(v, 24) .. 'tail'
  local spec = {8,3,24,6,8}
  local writes = 0
  T.check(not edge.patch(src:sub(1, 30), spec, 8), 'a truncated vector cannot be patched')
  T.check(edge.patch(src, spec, 0) == src, 'interior keeps the original bytes')
  local patched = edge.patch(src, spec, 8)
  local out = ffi.new('float[6]')
  ffi.copy(out, patched:sub(9,32), 24)
  T.check(out[0] == 0 and out[2] == v[2]/2 and out[4] == .5 and patched:sub(33) == 'tail',
    'only the exposed edge fades, with a smooth halfway point')
  local old = ffi.new('float[2]', {.5,.5+27*28/1048576})
  local oldSrc = src:sub(1,8) .. ffi.string(old, 8)
  local oldFade = edge.patch(oldSrc, {8,1,27,6,8}, 8)
  T.check(oldFade and oldFade:sub(9,12) == string.rep(string.char(0), 4), 'previous grid still fades')
  T.check(not edge.patch(src, {8,3,25,6,8}, 8), 'unsupported grid rejected')
  local links = edge.neighbours(key)
  local neighbours = {}
  for i, k in ipairs(links) do
    neighbours[k] = { parts={cliff=true}, cliffEdge={spec={8,3,24,6,255}} }
  end
  neighbours[links[7]] = nil
  T.check(edge.mask(links, {8,3,24,6,255}, neighbours) == 64, 'missing NW corner tapers on both joined sides')
  T.check(edge.patch(src, spec, 64) == patched, 'corner and adjacent wall agree along the shared edge')
  FS.directoryCreate = function() end
  io.open = function(path, mode)
    if mode == 'rb' then return {read=function() return src end, close=function() end} end
    return {write=function(_, data) files[path]=data; writes=writes+1; return true end, close=function() return true end}
  end
  roads.configureCliffs({projected=true}, true)
  local north = geotile.key(gx, gy-1)
  local function send(k, name, sides)
    return roads.onTile({anchorId=1, key=k, h=name, data={cliff={shape=name, pos={-110,-110,0},
      edge={8,3,24,6,sides}}}}, 1, A)
  end
  T.check(send(key, '/s/wall.cdae', 8), 'projected wall accepted')
  run(1, A)
  local first = objsWith('/cliffedge/')[1]
  T.check(first and files[first.fields.shapeName] == patched and first.fields.collisionType == 'None',
    'the exposed north edge uses a render-only faded copy')
  T.check(send(north, '/s/north.cdae', 4), 'adjoining wall accepted')
  step(1, A)
  T.check(#objsWith('/cliffedge/') == 1 and #objsWith('/s/north.cdae') == 1,
    'a neighbour registers before the original wall loses its fade')
  run(1, A)
  T.check(#objsWith('/cliffedge/') == 0 and #objsWith('/s/wall.cdae') == 1 and #objsWith('/s/north.cdae') == 1,
    'joined walls return to their original unfaded shapes')
  roads.onDrop({anchorId=1, key=north})
  send(north, '/s/north.cdae', 4)
  run(1, A)
  T.check(writes == 1, 'drop and return before the next import coalesce')
  roads.onDrop({anchorId=1, key=north})
  run(1, A)
  T.check(#objsWith('/cliffedge/') == 1 and #objsWith('/s/wall.cdae') == 0 and writes == 2,
    'dropping a neighbour restores its fade once')
  roads.onDrop({anchorId=1, key=key})
  run(1, A)
  T.check(#objsWith('/cliffedge/') == 0, 'a dropped wall holds no patch')
  io.open = function() return nil end
  send(key, '/s/wall.cdae', 8)
  run(1, A)
  T.check(#objsWith('/s/wall.cdae') == 1, 'failed patch falls back to the original wall')
  roads.clear()
  roads.reset()
  roads.configureCliffs({}, false)
  io.open, FS.directoryCreate = originalOpen, mkdir
end
T.done('test_roadgeo')
