-- luajit mod/tests/test_fargeo.lua
-- roads.lua's far geotiles (server blockworker.far_geo, .claude/work/geotiles_plan.md phase 2): the far buildings
-- (g17, the road geotiles' grid), the skyline (g15) and the far bridges (g15, a piece per road geotile) are placed from
-- their own frames at their pivots, kept across a rebase (re-placed, nothing made or deleted), shown by one ownership
-- rule by geotile key (a far buildings tile hides once the road geotile of its key shows its buildings, a far bridge
-- piece once its road geotile shows its deck and road mesh, a skyline tile once all 16 far tiles of its square are
-- here), their lamps trees.lua geotiles; a server restart with the same content hash keeps them; drops.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')

local calls = {}
local function rec(mod)
  return setmetatable({}, { __index = function(_, fn)
    if fn == 'placeRows' or fn == 'placeSpaces' then return nil end
    return function(...) calls[#calls + 1] = { mod, fn, ... } end
  end })
end
for _, m in ipairs({ 'trees', 'nightlights', 'parking', 'gasstations', 'pumpjacks', 'ambience' }) do
  package.loaded['beamngEarth/' .. m] = rec(m)
end
rawset(package.loaded['beamngEarth/gasstations'], 'MATERIAL_FILES', {})
local function called(mod, fn, arg1)
  local out = {}
  for _, c in ipairs(calls) do
    if c[1] == mod and c[2] == fn and (arg1 == nil or c[3] == arg1) then out[#out + 1] = c end
  end
  return out
end

local files = {}
readFile = function(p) return files[p] end
jsonDecode = function(s) return assert(load('return ' .. s))() end
local car = { x = 0, y = 0, z = 0 }
getPlayerVehicle = function() return { getPosition = function() return vec3(car.x, car.y, car.z) end,
  getVelocity = function() return vec3(0, 0, 0) end } end

local geodesy = require('beamngEarth/geodesy')
local geotile = require('beamngEarth/geotile')
local roads = require('beamngEarth/roads')
roads.setGeo(true)
roads.setFarGeo(true)
roads.setSession('s1')

local gov = {}
function gov:try() return true end
function gov:charge() end
function gov:chargeMotion() end
local function run(aid, a) for _ = 1, 6 do roads.update(gov, aid, car, nil, a) end end
local function objsWith(pat)
  local out = {}
  for _, o in pairs(S.objects) do
    if o.class == 'TSStatic' and tostring(o.fields.shapeName):find(pat, 1, true) then out[#out + 1] = o end
  end
  return out
end

local LAT, LON = 39.2834, -76.5934
local gx, gy = geotile.tileOf(LAT, LON)
local K = geotile.key(gx, gy)
local K2 = geotile.key(gx + 1, gy)
local sx, sy = math.floor(gx / 4), math.floor(gy / 4)
local SK = geotile.key(sx, sy, 15)
local clat, clon = geotile.centre(17, gx, gy)
local slat, slon = geotile.centre(15, sx, sy)
local A = geodesy.newAnchor(LAT, LON + 15000 / (111320 * math.cos(math.rad(LAT))))   -- 15 km east
local B = geodesy.newAnchor(LAT, LON)                                                  -- the rebase: here
car.x, car.y = A:geodeticToWorld(clat, clon, 0)
-- (anchorObj: the roads module's anchor, set by update)
run(1, A)

local function farMsg(key, frame, data, kind)
  return { anchorId = 1, key = key, path = '/s/x.json', n = 1, frame = frame, pivot = data.pivot or 0, data = data }
end

-- a far buildings tile of K with its lamps, a skyline tile of K's square, a far bridge tile with pieces in K and K2
local fdata = { v = 1, key = K, frame = { clat, clon }, h = 'f1', shape = '/s/bf_' .. K .. '.cdae',
  pos = { -118, -118, 0 }, pivot = 25, relief = 40,
  lamps = { [K] = { pivot = 30, rows = { { 1, 2, 30 }, { 5, 6, 31 } } } } }
T.check(roads.onFarTile(farMsg(K, { clat, clon }, fdata), 1), 'far buildings geotile accepted')
local sdata = { v = 1, key = SK, frame = { slat, slon }, h = 's1', shape = '/s/bs_' .. SK .. '.cdae',
  pos = { -470, -470, 0 }, pivot = 15, lamps = { [K2] = { pivot = 20, rows = { { 0, 0, 20 } } } } }
T.check(roads.onFarTile(farMsg(SK, { slat, slon }, sdata), 1, true), 'skyline geotile accepted')
local bdata = { v = 1, key = SK, frame = { slat, slon }, h = 'b1',
  parts = { [K] = { shape = '/s/bb_' .. SK .. '_' .. K .. '.cdae', pos = { -470, -470, 0 }, pivot = 12 },
            [K2] = { shape = '/s/bb_' .. SK .. '_' .. K2 .. '.cdae', pos = { -470, -470, 0 }, pivot = 14 } } }
T.check(roads.onFarTile(farMsg(SK, { slat, slon }, bdata), 1, 'B'), 'far bridge geotile accepted')
run(1, A)
local f1 = objsWith('bf_' .. K)
T.check(#f1 == 1 and f1[1].hidden == true, 'far buildings made, hidden under their square\'s shown skyline (never both drawn)')
T.check(#objsWith('bs_' .. SK) == 1 and objsWith('bs_' .. SK)[1].hidden == false, 'skyline shown: its square incomplete')
T.check(#objsWith('bb_' .. SK) == 2, 'a far bridge piece per road geotile')
local frame = geotile.frameOf({ frame = { clat, clon } })
do
  local pl = geotile.placement(frame, A, 0, 0, 25)
  local xf = geodesy.transformOf(pl.r, pl.t)
  local x, y, z = xf:apply(-118, -118, 0)
  T.near(f1[1].pos.x, x, 1e-9, 'far buildings placed at their pivot: x')
  T.near(f1[1].pos.y, y, 1e-9, 'far buildings placed at their pivot: y')
  T.near(f1[1].pos.z, z, 1e-9, 'far buildings placed at their pivot: z')
end
T.check(#called('trees', 'onGeoRows', 'FLF' .. K) == 0, 'its lamps off while it waits hidden')
T.check(#called('trees', 'onGeoRows', 'FLS' .. K2) == 1, 'the skyline lamps per road geotile key')
local fl = require('beamngEarth/roads').flatLamps({ a = { pivot = 3, rows = { { 1, 2, 3 }, 'x', { 4, 5, 6 } } }, b = { rows = {} } })
T.check(fl.a.pivot == 3 and table.concat(fl.a.flat, ',') == '1,2,3,1,0,4,5,6,3,0' and fl.b == nil,
  'flatLamps: a bad lamp left out, its index kept; a key without lamps none')
T.check(require('beamngEarth/roads').flatLamps({}) == nil and require('beamngEarth/roads').flatLamps(nil) == nil, 'flatLamps: none')

-- the other 15 far tiles of the square (no buildings): the skyline hides, its lamps go
for j = 0, 3 do
  for i = 0, 3 do
    local k = geotile.key(sx * 4 + i, sy * 4 + j)
    if k ~= K then
      roads.onFarTile(farMsg(k, nil, { v = 1, key = k, frame = { geotile.centre(17, sx * 4 + i, sy * 4 + j) }, h = 'e' }), 1)
    end
  end
end
run(1, A)
T.check(objsWith('bs_' .. SK)[1].hidden == true, 'skyline hidden: its square\'s far tiles all here')
T.check(objsWith('bf_' .. K)[1].hidden == false, 'the far buildings shown in that same frame (no hole, no overlap)')
T.check(#called('trees', 'onGeoRows', 'FLF' .. K) == 1, 'its lamps a trees geotile of its key')
do      -- the lamps' rows as the trees get them: kept as flat arrays, the same rows (glow phase by the lamp's index)
  local c = called('trees', 'onGeoRows', 'FLF' .. K)[1]
  local rows = c and c[5]
  local function ph(i) return ((i * 7919) % 997) / 997 * 0.19 end
  T.check(type(rows) == 'table' and #rows == 2 and rows[1][2] == 1 and rows[1][3] == 2 and rows[1][4] == 30
    and rows[2][2] == 5 and rows[2][4] == 31 and math.abs(rows[1][8] - ph(1)) < 1e-12 and math.abs(rows[2][8] - ph(2)) < 1e-12,
    'lamp rows: positions and phases')
end
T.check(#called('trees', 'dropKey', 'g:FLS' .. K2) == 1, 'its lamps dropped')

-- the road geotile K arrives (buildings and a deck): the far buildings of K hide once its buildings are made; the
-- bridge piece of K once its deck and its skin's road mesh are; K2's stays
files['/s/rg.json'] = string.format([[{ v = 1, key = "%s", frame = { %.10f, %.10f }, h = "abc",
  bld = { shape = "/s/rg_bld.cdae", pos = { -118, -118, 0 }, pivot = 20, relief = 30 },
  deck = { shape = "/s/rg_deck.cdae", pos = { -118, -118, 0 }, pivot = 12, relief = 2 },
  colliders = { deck = { { -10, -10, 5, 10, 10, 15 } } } }]], K, clat, clon)
T.check(roads.nearShowsBuildings(K) == false, 'no road geotile: not covered')
roads.onTile({ anchorId = 1, key = K, path = '/s/rg.json', n = 0, frame = { clat, clon }, h = 'abc' }, 1, A)
T.check(roads.nearShowsBuildings(K) == false, 'its buildings not made yet: the far ones stay')
run(1, A)
T.check(objsWith('bf_' .. K)[1].hidden == true, 'far buildings of K hidden: the road geotile shows its own')
T.check(#called('trees', 'dropKey', 'g:FLF' .. K) == 1, 'their lamps dropped')
local function piece(k)
  for _, o in ipairs(objsWith('bb_' .. SK .. '_' .. k)) do return o end
end
T.check(piece(K).hidden == false, 'bridge piece of K shown: no road mesh yet')
local x0, y0 = A:geodeticToWorld(clat, clon, 0)
files['/s/rs_1.json'] = string.format([[{ key = "%s", anchorId = 1, q = 0.03125, pivot = { %f, %f, 10 },
  road = { shape = "/s/rs_1_road.cdae", pos = { %f, %f, 0 } } }]], K, x0, y0, x0 - 118, y0 - 118)
roads.onSkin({ type = 'roads_skin', anchorId = 1, key = K, path = '/s/rs_1.json' }, 1)
run(1, A)
T.check(piece(K).hidden == true and piece(K2).hidden == false, 'bridge piece of K hidden, K2\'s shown')
T.check(objsWith('bf_' .. K)[1].hidden == true, 'still one of the two shows K\'s buildings')

-- the rebase to B: nothing made or deleted; every far part re-placed at its pivot
local made0 = S.calls['createObject_TSStatic'] or 0
local del0 = S.calls['delete_TSStatic'] or 0
car.x, car.y = B:geodeticToWorld(clat, clon, 0)
local xf = A:worldTransformTo(B, car.x, car.y, 0)
roads.transform(xf, geodesy)
roads.replace(B, 2)
run(2, B)
T.check((S.calls['createObject_TSStatic'] or 0) == made0 and (S.calls['delete_TSStatic'] or 0) == del0,
  'no object made or deleted at the rebase')
do
  local pl = geotile.placement(frame, B, 0, 0, 25)
  local xfb = geodesy.transformOf(pl.r, pl.t)
  local x, y, z = xfb:apply(-118, -118, 0)
  local o = objsWith('bf_' .. K)[1]
  T.near(o.pos.x, x, 1e-9, 'far buildings re-placed: x')
  T.near(o.pos.y, y, 1e-9, 'far buildings re-placed: y')
  T.near(o.pos.z, z, 1e-9, 'far buildings re-placed: z')
  local qx, qy, qz, qw = xfb:beamngQuat()
  T.near(o.rot.w, qw, 1e-12, 'far buildings re-placed: rotation')
  -- a point of the tile at its pivot height lands within 3 mm of where the exact world map puts it
  local ex, ey, ez = geotile.worldMap(frame, B, 80, -60, 25)
  local rx, ry, rz = xfb:apply(80, -60, 25)
  T.check(math.abs(ex - rx) < 0.003 and math.abs(ey - ry) < 0.003 and math.abs(ez - rz) < 0.003,
    'rigid at the pivot: within 3 mm of the exact map')
end
do
  local sframe = geotile.frameOf({ frame = { slat, slon } })
  local pl = geotile.placement(sframe, B, 0, 0, 14)
  local x, y = geodesy.transformOf(pl.r, pl.t):apply(-470, -470, 0)
  T.near(piece(K2).pos.x, x, 1e-9, 'bridge piece re-placed at its own pivot')
  T.near(piece(K2).pos.y, y, 1e-9, 'bridge piece re-placed: y')
end
T.check(roads.status().farGeoTiles == 18, 'kept: 16 far buildings tiles, the skyline, the bridges')
T.check(objsWith('bf_' .. K)[1].hidden == true, 'the ownership rule holds across the rebase')

-- the same content again (a server restart): kept; new content replaces
roads.newSession()
local made1 = S.calls['createObject_TSStatic'] or 0
roads.onFarTile(farMsg(K, { clat, clon }, fdata), 1)
run(1, B)
T.check((S.calls['createObject_TSStatic'] or 0) == made1 and #objsWith('bf_' .. K) == 1,
  'same hash after a restart: kept, nothing made again')
local fdata2 = {}
for k, v in pairs(fdata) do fdata2[k] = v end
fdata2.h, fdata2.shape = 'f2', '/s/bf2_' .. K .. '.cdae'
roads.onFarTile(farMsg(K, { clat, clon }, fdata2), 1)
run(1, B)
-- (LAZY_FAR_PARTS: K's road geotile shows its own buildings, so the new far part is not made while it would be hidden)
T.check(#objsWith('bf_' .. K) == 0 and #objsWith('bf2_' .. K) == 0, 'new content: the old object gone, the new one waits (hidden)')
T.check((roads.geoStats.farDeferred or 0) >= 1, 'the hidden part counted as deferred')
roads.LAZY_FAR_PARTS = false
roads.onFarTile(farMsg(K, { clat, clon }, fdata), 1)
run(1, B)
roads.onFarTile(farMsg(K, { clat, clon }, fdata2), 1)
run(1, B)
T.check(#objsWith('bf2_' .. K) == 1 and objsWith('bf2_' .. K)[1].hidden == true, 'lazy off: made at once, hidden')
roads.LAZY_FAR_PARTS = true
-- a deferred part is made once it would show: K's road geotile goes
local fdata3 = {}
for k, v in pairs(fdata) do fdata3[k] = v end
fdata3.h, fdata3.shape = 'f3', '/s/bf3_' .. K .. '.cdae'
roads.onFarTile(farMsg(K, { clat, clon }, fdata3), 1)
run(1, B)
T.check(#objsWith('bf3_' .. K) == 0, 'deferred while K shows its own buildings')
roads.onDrop({ anchorId = 1, key = K })
for _ = 1, 5 do run(1, B) end
T.check(#objsWith('bf3_' .. K) == 1 and objsWith('bf3_' .. K)[1].hidden == false,
  'K\'s road geotile gone: the deferred far buildings made and shown')

-- drops
roads.onFarDrop({ anchorId = 1, key = SK }, 'B')
roads.onFarDrop({ anchorId = 1, key = SK }, true)
roads.onFarDrop({ anchorId = 1, key = K })
run(1, B)
T.check(#objsWith('bb_') == 0 and #objsWith('bs_') == 0 and #objsWith('bf2_') == 0, 'dropped: their objects gone')
T.check(#objsWith('bf3_') == 1 and roads.debugFar()[roads.farGeoKey('F', K)].dropWait ~= nil,
  'a drawn far tile near the car waits for a pack or skyline to take over')
local hold = roads.PACK_HANDOVER_S
roads.PACK_HANDOVER_S = 0
run(1, B)
roads.PACK_HANDOVER_S = hold
T.check(#objsWith('bf3_') == 0, '... at most PACK_HANDOVER_S')

-- airfield lights in the lamps (server airfieldlights.far_points: a lamp row's fourth number is its glow group, 1 .. 5):
-- a runway's far tile holds lights and no buildings, its lamps shown by the rule its mesh would have followed (hidden
-- once the road geotile of its key shows its own), a tile with only street lamps and no mesh as before (unseen)
do
  local fa = roads.flatLamps({ a = { pivot = 3, rows = { { 1, 2, 3 }, { 4, 5, 6, 4 }, { 7, 8, 9, 9 }, { 1, 1, 1, 'x' } } } })
  T.check(table.concat(fa.a.flat, ',') == '1,2,3,1,0,4,5,6,2,4,7,8,9,3,0,1,1,1,4,0',
    'flatLamps: an airfield light keeps its group number, a bad one is lampglow')
  T.check(roads.hasAirfield(fa) and not roads.hasAirfield(roads.flatLamps({ a = { rows = { { 1, 2, 3 } } } }))
    and not roads.hasAirfield(nil), 'hasAirfield: only rows with a group')
  local g = roads.FAR_LAMP_GROUPS
  T.check(#g == 7 and g[1] == 'lampglow' and g[2] == 'afl_white' and g[3] == 'afl_green' and g[4] == 'afl_red'
    and g[5] == 'afl_blue' and g[6] == 'afl_yellow' and g[7] == 'apron_glow',
    'the far groups: lampglow, the colours in the server order, the pool of the apron masts')
  -- the apron masts' rows (server airsideprops.far_points): 6, a pool (group number 6, scale 1); FAR_HEAD, a head's glow, lampglow
  -- at the cluster's height
  T.check(roads.FAR_HEAD == 7 and roads.FAR_HEAD_HEIGHT == 2.5 and roads.farLampGroup(7) == 0 and roads.farLampHeight(7) == 2.5
    and roads.farLampGroup(6) == 6 and roads.farLampHeight(6) == 1 and roads.farLampGroup(8) == 0 and roads.farLampHeight(nil) == 1
    and roads.farLampCode(7) == 7 and roads.farLampCode(8) == 0 and roads.farLampCode(0) == 0, 'the far lamp codes: pool 6, head 7')
  local fm = roads.flatLamps({ a = { pivot = 3, rows = { { 1, 2, 3, 6 }, { 4, 5, 6, 7 } } } })
  T.check(table.concat(fm.a.flat, ',') == '1,2,3,1,6,4,5,6,2,7' and roads.hasAirfield(fm), 'flatLamps: a pool and a head keep their codes')
  local K3, K4 = geotile.key(gx + 1, gy + 1), geotile.key(gx + 2, gy + 1)
  local f3 = { v = 1, key = K3, frame = { geotile.centre(17, gx + 1, gy + 1) }, h = 'a1',
    lamps = { [K3] = { pivot = 30, rows = { { 1, 2, 30, 1 }, { 5, 6, 30, 4 }, { 9, 9, 31 }, { 3, 3, 30, 6 }, { 3, 3, 48, 7 } } } } }
  local f4 = { v = 1, key = K4, frame = { geotile.centre(17, gx + 2, gy + 1) }, h = 'a2',
    lamps = { [K4] = { pivot = 30, rows = { { 1, 2, 30 } } } } }
  roads.onFarTile(farMsg(K3, nil, f3), 1)
  roads.onFarTile(farMsg(K4, nil, f4), 1)
  run(1, B)
  local c = called('trees', 'onGeoRows', 'FLF' .. K3)
  local rows = c[#c] and c[#c][5]
  T.check(#c >= 1 and type(rows) == 'table' and #rows == 5 and rows[1][1] == 1 and rows[2][1] == 4 and rows[3][1] == 0
    and c[#c][6] == roads.FAR_LAMP_GROUPS, 'a tile with no mesh shows its airfield lights, each in its group')
  T.check(rows[4][1] == 6 and rows[4][6] == 1 and rows[4][7] == 1 and rows[5][1] == 0 and rows[5][6] == 1 and rows[5][7] == 2.5
    and rows[5][4] == 48 and rows[3][7] == 1, 'an apron mast: a pool (apron_glow, scale 1) and a head (lampglow, height 2.5)')
  T.check(#called('trees', 'onGeoRows', 'FLF' .. K4) == 0, 'street lamps alone in a tile with no mesh: unseen, as before')
  -- its road geotile arrives with buildings: the far tile hides, its lights go (the road geotile's own are in its props)
  files['/s/rg3.json'] = string.format([[{ v = 1, key = "%s", frame = { %.10f, %.10f }, h = "r3",
    bld = { shape = "/s/rg3_bld.cdae", pos = { -118, -118, 0 }, pivot = 20, relief = 30 } }]], K3,
    geotile.centre(17, gx + 1, gy + 1))
  roads.onTile({ anchorId = 1, key = K3, path = '/s/rg3.json', n = 0, frame = { geotile.centre(17, gx + 1, gy + 1) }, h = 'r3' }, 1, B)
  local drops = #called('trees', 'dropKey', 'g:FLF' .. K3)
  for _ = 1, 5 do run(1, B) end
  T.check(roads.nearShowsBuildings(K3) and #called('trees', 'dropKey', 'g:FLF' .. K3) > drops,
    'its road geotile shows its own buildings: the far tile lights dropped')
end

T.done('test_fargeo')
