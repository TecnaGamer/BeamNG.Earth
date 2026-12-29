-- luajit mod/tests/test_farpack.lua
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
local function farMsg(key, frame, data)
  return { anchorId = 1, key = key, path = '/s/x.json', n = 1, frame = frame, pivot = data.pivot or 0, data = data }
end
-- roads.lua far building packs (server buildings.PACK_*): a pack of a skyline square shows until the square's 16 far
-- buildings tiles are here and made, the skyline of the square hides under it, and a far tile's drop waits for its
-- square's pack to be made.
local PK = SK
local function keysOf(sq)
  local _, x, y = geotile.parse(sq)
  local out = {}
  for j = 0, 3 do for i = 0, 3 do out[#out + 1] = geotile.key(x * 4 + i, y * 4 + j) end end
  return out
end
local function centreOf(k)
  local z, x, y = geotile.parse(k)
  return { geotile.centre(z, x, y) }
end
local sdata = { v = 1, key = SK, frame = { slat, slon }, h = 's1', shape = '/s/bs_' .. SK .. '.cdae',
  pos = { -470, -470, 0 }, pivot = 15 }
roads.onFarTile(farMsg(SK, { slat, slon }, sdata), 1, true)
run(1, A)
T.check(#objsWith('bs_' .. SK) == 1 and objsWith('bs_' .. SK)[1].hidden == false, 'skyline shown: no far tile, no pack')
local pdata = { v = 1, key = PK, frame = { slat, slon }, h = 'p1', shape = '/s/bp_' .. PK .. '.cdae',
  pos = { -470, -470, 0 }, pivot = 15, lamps = { [K] = { pivot = 20, rows = { { 0, 0, 20 } } } } }
T.check(roads.onFarTile(farMsg(PK, { slat, slon }, pdata), 1, 'P'), 'pack accepted')
run(1, A)
T.check(#objsWith('bp_' .. PK) == 1 and objsWith('bp_' .. PK)[1].hidden == false, 'the pack made and shown')
T.check(objsWith('bs_' .. SK)[1].hidden == true, 'the skyline of its square hidden under the shown pack')
T.check(#called('trees', 'onGeoRows', 'FLP' .. K) == 1, 'the pack\'s lamps on')
-- the square's far tiles come (one with buildings): the pack shows until that one is made
local keys = keysOf(PK)
for _, k in ipairs(keys) do
  local d = { v = 1, key = k, frame = centreOf(k), h = 'e' }
  if k == K then d.shape, d.pos, d.pivot, d.h = '/s/bf_' .. K .. '.cdae', { -118, -118, 0 }, 25, 'f1' end
  roads.onFarTile(farMsg(k, d.frame, d), 1)
end
T.check(roads.packCovered(roads.debugFar()[roads.farGeoKey('P', PK)]) == false, 'not covered before the far tile is made')
run(1, A)
T.check(#objsWith('bf_' .. K) == 1 and objsWith('bf_' .. K)[1].hidden == false, 'the far tile made and shown')
T.check(objsWith('bp_' .. PK)[1].hidden == true, 'the pack hidden once its square\'s far tiles all show')
T.check(objsWith('bs_' .. SK)[1].hidden == true, 'the skyline stays hidden (all 16 far tiles here)')
-- driving away: the far tiles dropped (the pack made: at once), the pack shows again
for _, k in ipairs(keys) do roads.onFarDrop({ anchorId = 1, key = k }) end
run(1, A)
T.check(#objsWith('bf_' .. K) == 0, 'far tiles dropped at once: their pack is made')
T.check(objsWith('bp_' .. PK)[1].hidden == false, 'the pack shows again')
-- a far tile's drop waits for a pack not made yet
for _, k in ipairs(keys) do
  local d = { v = 1, key = k, frame = centreOf(k), h = 'e2' }
  if k == K then d.shape, d.pos, d.pivot = '/s/bf2_' .. K .. '.cdae', { -118, -118, 0 }, 25 end
  roads.onFarTile(farMsg(k, d.frame, d), 1)
end
run(1, A)
roads.onFarDrop({ anchorId = 1, key = PK }, 'P')
run(1, A)
T.check(#objsWith('bp_') == 0, 'the pack dropped')
local pdata2 = {}
for k, v in pairs(pdata) do pdata2[k] = v end
pdata2.h, pdata2.shape = 'p2', '/s/bp2_' .. PK .. '.cdae'
roads.onFarTile(farMsg(PK, { slat, slon }, pdata2), 1, 'P')
roads.onFarDrop({ anchorId = 1, key = SK }, true)     -- (no skyline to show either)
for _, k in ipairs(keys) do roads.onFarDrop({ anchorId = 1, key = k }) end
local fk = roads.debugFar()[roads.farGeoKey('F', K)]
T.check(fk ~= nil and fk.dropWait ~= nil, 'a far tile\'s drop waits while its square\'s pack is not made')
for _ = 1, 3 do run(1, A) end
T.check(#objsWith('bp2_' .. PK) == 1 and objsWith('bp2_' .. PK)[1].hidden == false, 'the new pack made and shown')
T.check(#objsWith('bf2_' .. K) == 0 and roads.debugFar()[roads.farGeoKey('F', K)] == nil, 'then the far tile went')
-- the horizon ring (kind 'H', server bldhz.py): a zoom-12 tile's pieces, one a skyline square; a piece hides while its
-- square has its skyline tile made, its pack made, or a far buildings tile under it seen
roads.onFarDrop({ anchorId = 1, key = PK }, 'P')
roads.onFarDrop({ anchorId = 1, key = SK }, true)
run(1, A)
local hx, hy = math.floor(gx / 32), math.floor(gy / 32)
local HK = geotile.key(hx, hy, 12)
local hlat, hlon = geotile.centre(12, hx, hy)
local OK = geotile.key(sx + 1, sy, 15)          -- (another square under the same tile, nothing of its own there)
local hdata = { v = 1, key = HK, frame = { hlat, hlon }, h = 'h1', parts = {
  [SK] = { shape = '/s/bh_' .. HK .. '_' .. SK .. '.cdae', pos = { -3700, -3700, 0 }, pivot = 40 },
  [OK] = { shape = '/s/bh_' .. HK .. '_' .. OK .. '.cdae', pos = { -3700, -3700, 0 }, pivot = 40 } } }
T.check(roads.onFarTile(farMsg(HK, { hlat, hlon }, hdata), 1, 'H'), 'horizon tile accepted')
for _ = 1, 3 do run(1, A) end
local hf = roads.debugFar()[roads.farGeoKey('H', HK)]
local function debugSky() return roads.debugFar()[roads.farGeoKey('S', SK)] end
T.check(hf ~= nil and hf.parts[SK] ~= nil and hf.parts[OK] ~= nil, 'a piece per skyline square')
T.check(roads.farGeoHidden(hf, SK) == false and roads.farGeoHidden(hf, OK) == false, 'nothing covers either square yet')
T.check(#objsWith('bh_' .. HK .. '_' .. OK) == 1 and objsWith('bh_' .. HK .. '_' .. OK)[1].hidden == false,
  'the uncovered piece made and shown')
roads.onFarTile(farMsg(SK, { slat, slon }, sdata), 1, true)
for _ = 1, 3 do run(1, A) end
T.check(roads.farGeoHidden(hf, SK) == true, 'a piece hides under its square\'s made skyline tile')
T.check(roads.farGeoHidden(hf, OK) == false, 'the other square\'s piece stays')
roads.onFarDrop({ anchorId = 1, key = SK }, true)
run(1, A)
T.check(roads.farGeoHidden(hf, SK) == false, 'the skyline tile gone: the piece shows again')
roads.onFarTile(farMsg(keys[1], centreOf(keys[1]), { v = 1, key = keys[1], frame = centreOf(keys[1]), h = 'e3' }), 1)
run(1, A)
T.check(roads.farGeoHidden(hf, SK) == false, 'one far tile of sixteen under its square: the piece stays (partial arrival)')
for i = 2, #keys - 1 do
  roads.onFarTile(farMsg(keys[i], centreOf(keys[i]), { v = 1, key = keys[i], frame = centreOf(keys[i]), h = 'e3' }), 1)
end
run(1, A)
T.check(roads.farGeoHidden(hf, SK) == false, 'fifteen of sixteen: the piece still stays')
roads.onFarTile(farMsg(keys[#keys], centreOf(keys[#keys]), { v = 1, key = keys[#keys], frame = centreOf(keys[#keys]), h = 'e3' }), 1)
run(1, A)
T.check(roads.farGeoHidden(hf, SK) == true, 'all far buildings tiles under its square in and made: hidden')
for _, k in ipairs(keys) do roads.onFarDrop({ anchorId = 1, key = k }) end
run(1, A)
T.check(roads.farGeoHidden(hf, SK) == false, 'the far tiles dropped: the piece shows again')
-- handover: a made skyline tile stays while its square's far tiles arrive; one far mesh still to make
roads.onFarTile(farMsg(SK, { slat, slon }, sdata), 1, true)
for _ = 1, 3 do run(1, A) end
T.check(roads.farGeoHidden(hf, SK) == true, 'the skyline tile back: the piece hides')
for _, k in ipairs(keys) do
  local d = { v = 1, key = k, frame = centreOf(k), h = 'e4' }
  if k == K then d.shape, d.pos, d.pivot, d.h = '/s/bf_' .. K .. '.cdae', { -118, -118, 0 }, 25, 'f4' end
  roads.onFarTile(farMsg(k, d.frame, d), 1)
end
T.check(roads.farGeoHidden(debugSky(), nil) == false, 'the skyline stays while a far mesh of its square is to make')
T.check(roads.farGeoHidden(hf, SK) == true, 'the piece stays hidden under the shown skyline')
for _ = 1, 3 do run(1, A) end
T.check(roads.farGeoHidden(debugSky(), nil) == true, 'the skyline hands over once all 16 far tiles are made')
T.check(objsWith('bf_' .. K)[1].hidden == false and debugSky() and objsWith('bs_' .. SK)[1].hidden == true,
  'the far mesh shown, the skyline hidden: one LOD at a time')
T.check(roads.farGeoHidden(hf, SK) == true, 'all far meshes made: the piece hides')
for _, k in ipairs(keys) do roads.onFarDrop({ anchorId = 1, key = k }) end
roads.onFarDrop({ anchorId = 1, key = SK }, true)
run(1, A)
roads.onFarDrop({ anchorId = 1, key = HK }, 'H')
run(1, A)
T.check(roads.debugFar()[roads.farGeoKey('H', HK)] == nil and #objsWith('bh_' .. HK) == 0, 'the horizon tile dropped')
-- a pack whose square misses one far tile hides once that geotile's road tile shows its own buildings (after a fast
-- run the far field lagged 30-60 s and the pack's painted walls stood over the real buildings beside a stopped car)
do
  local P2 = geotile.key(sx + 1, sy, 15)
  local p2lat, p2lon = geotile.centre(15, sx + 1, sy)
  roads.onFarTile(farMsg(P2, { p2lat, p2lon }, { v = 1, key = P2, frame = { p2lat, p2lon }, h = 'q1',
    shape = '/s/bp_' .. P2 .. '.cdae', pos = { -470, -470, 0 }, pivot = 15 }), 1, 'P')
  run(1, A)
  -- (a retained skyline tile of the square and a horizon piece over it: hidden under the pack, and still after it hands
  -- over to the mix of near and far tiles below; Codex review)
  local s2 = { v = 1, key = P2, frame = { p2lat, p2lon }, h = 's2', shape = '/s/bs_' .. P2 .. '.cdae',
    pos = { -470, -470, 0 }, pivot = 15 }
  roads.onFarTile(farMsg(P2, { p2lat, p2lon }, s2), 1, true)
  local hx2, hy2 = math.floor((sx + 1) / 8), math.floor(sy / 8)
  local H2 = geotile.key(hx2, hy2, 12)
  local h2lat, h2lon = geotile.centre(12, hx2, hy2)
  roads.onFarTile(farMsg(H2, { h2lat, h2lon }, { v = 1, key = H2, frame = { h2lat, h2lon }, h = 'h2', parts = {
    [P2] = { shape = '/s/bh_' .. H2 .. '_' .. P2 .. '.cdae', pos = { -3700, -3700, 0 }, pivot = 40 } } }), 1, 'H')
  for _ = 1, 3 do run(1, A) end
  local s2f = roads.debugFar()[roads.farGeoKey('S', P2)]
  local h2f = roads.debugFar()[roads.farGeoKey('H', H2)]
  T.check(roads.farGeoHidden(s2f) == true, 'the skyline hidden under the shown pack')
  T.check(roads.farGeoHidden(h2f, P2) == true, 'the horizon piece hidden: the square\'s pack made')
  local ks = keysOf(P2)
  local missing = geotile.key((sx + 1) * 4, gy)        -- (the square's geotile nearest the car: its road tile is made)
  for _, k in ipairs(ks) do
    if k ~= missing then roads.onFarTile(farMsg(k, centreOf(k), { v = 1, key = k, frame = centreOf(k), h = 'e9' }), 1) end
  end
  run(1, A)
  local pk = roads.debugFar()[roads.farGeoKey('P', P2)]
  T.check(roads.packCovered(pk) == false, 'one far tile of sixteen missing: the pack stays')
  local mc = centreOf(missing)
  car.x, car.y = A:geodeticToWorld(mc[1], mc[2], 0)   -- (the car beside it: buildings are made near the car)
  files['/s/rg_m.json'] = string.format([[{ v = 1, key = "%s", frame = { %.10f, %.10f }, h = "m1",
    bld = { shape = "/s/rgm_bld.cdae", pos = { -118, -118, 0 }, pivot = 20, relief = 30 } }]], missing, mc[1], mc[2])
  local okT = roads.onTile({ anchorId = 1, key = missing, path = '/s/rg_m.json', n = 0, frame = mc, h = 'm1' }, 1, A)
  T.check(okT, 'the road tile accepted')
  T.check(roads.packCovered(pk) == false, 'its road tile here, buildings not made yet: still')
  for _ = 1, 10 do run(1, A) end
  T.check(roads.nearShowsBuildings(missing) == true, 'the road tile shows its buildings')
  T.check(roads.packCovered(pk) == true, 'covered: the missing far tile\'s geotile shows its own buildings')
  T.check(objsWith('bp_' .. P2)[1].hidden == true, 'the pack hidden over the real buildings')
  T.check(roads.farGeoHidden(s2f) == true, 'the skyline stays hidden: near and far tiles cover its square')
  T.check(roads.farGeoHidden(h2f, P2) == true, 'the horizon piece stays hidden too')
  roads.onFarDrop({ anchorId = 1, key = P2 }, 'P')        -- (the pack gone: the horizon piece's own near/far rule decides)
  run(1, A)
  T.check(roads.debugFar()[roads.farGeoKey('P', P2)] == nil, 'the pack dropped')
  T.check(roads.farGeoHidden(h2f, P2) == true, 'the horizon piece still hidden: near and far tiles cover the square')
end
-- Drive through a partially covered square with a one-import frame and no
-- background visibility visits. The 15 missing siblings can stay missing.
do
  local k = keysOf(SK)[1]
  local fc = centreOf(k)
  car.x, car.y = A:geodeticToWorld(fc[1], fc[2], 0)
  roads.onFarTile(farMsg(SK, centreOf(SK), pdata), 1, 'P')
  roads.onFarTile(farMsg(SK, centreOf(SK), sdata), 1, true)
  roads.onFarTile(farMsg(k, fc, { shape = '/s/lod.cdae', pos = {0,0,0} }), 1)
  run(1, A)
  local cell, pack, sky = objsWith('lod.cdae')[1], objsWith('bp_' .. SK)[1], objsWith('bs_' .. SK)[1]
  T.check(cell and cell.hidden and pack and not pack.hidden,
    'the far cell made hidden under its incomplete pack (never both drawn)')
  roads.FAR_CHECKS_PER_FRAME = 0
  local tile = { bld = {shape = '/s/near1.cdae', pos = {0,0,0}}, bld2 = {shape = '/s/near2.cdae', pos = {0,0,0}} }
  roads.onTile({anchorId = 1, key = k, frame = fc, data = tile}, 1, A)
  local budget = 1
  local g = { try = function() return budget > 0 end, charge = function() budget = budget - 1 end, chargeMotion = function() end }
  roads.update(g, 1, car, nil, A)
  T.check(#objsWith('near1.cdae') + #objsWith('near2.cdae') == 1, 'only one near mesh imported this frame')
  T.check(cell.hidden and pack.hidden and (not sky or sky.hidden), 'no far buildings in the first partial near frame')
  local near1 = objsWith('near1.cdae')[1] or objsWith('near2.cdae')[1]
  roads.onDrop({anchorId = 1, key = k})
  T.check(roads.retiringCount() == 1 and near1 and not near1.hidden, 'the dropped tile\'s buildings stay drawn')
  budget = 1
  roads.update(g, 1, car, nil, A)
  T.check(near1.hidden and not pack.hidden and cell.hidden and roads.retiringCount() == 0,
    'its far LOD made: the near shape hidden and the pack shown in the same frame (no hole, no hysteresis)')
  roads.FAR_CHECKS_PER_FRAME = 80
  run(1, A)
  T.check(cell.hidden and not pack.hidden, 'after near release the incomplete pack is back, its far cell under it')
  roads.onFarDrop({anchorId = 1, key = SK}, 'P')
  run(1, A)
  sky = objsWith('bs_' .. SK)[1]
  T.check(sky and not sky.hidden, 'the skyline is visible without the pack')
  roads.FAR_CHECKS_PER_FRAME = 0
  roads.onTile({anchorId = 1, key = k, frame = fc, data = tile}, 1, A)
  roads.update(gov, 1, car, nil, A)
  T.check(sky.hidden, 'the first near building hides a visible skyline in its creation frame')
  roads.LAZY_FAR_PARTS = false
  roads.onFarTile(farMsg(SK, centreOf(SK), pdata), 1, 'P')
  roads.update(gov, 1, car, nil, A)
  T.check(objsWith('bp_' .. SK)[1].hidden, 'a late pack is hidden in its first frame')

end
-- A tile the server left out (its build keeps failing: vegetation.Tracker._failed) never comes, only its drop does: one
-- of a square's 16 far tiles missing, the pack stays over the square and the drops of what never came change nothing.
do
  local sq = geotile.key(sx + 3, sy + 3, 15)
  local sc = centreOf(sq)
  car.x, car.y = A:geodeticToWorld(sc[1], sc[2], 0)
  roads.LAZY_FAR_PARTS, roads.FAR_CHECKS_PER_FRAME = true, 80
  roads.onFarTile(farMsg(sq, sc, { shape = '/s/lopack.cdae', pos = { 0, 0, 0 }, h = 'lp' }), 1, 'P')
  local ks = keysOf(sq)
  for i = 2, #ks do
    roads.onFarTile(farMsg(ks[i], centreOf(ks[i]), { shape = '/s/locell' .. i .. '_.cdae', pos = { 0, 0, 0 }, h = 'l' .. i }), 1)
  end
  for _ = 1, 4 do run(1, A) end
  local pack = objsWith('lopack.cdae')[1]
  local cells = objsWith('/s/locell')
  local hidden = 0
  for _, o in ipairs(cells) do if o.hidden then hidden = hidden + 1 end end
  T.check(pack and not pack.hidden and #cells == 15 and hidden == 15, 'fifteen far tiles of sixteen: the pack still shows, alone')
  local n = 0
  for _ in pairs(roads.debugFar()) do n = n + 1 end
  roads.onFarDrop({ anchorId = 1, key = ks[1] })
  for _, kind in ipairs({ 'P', 'S', 'B' }) do roads.onFarDrop({ anchorId = 1, key = geotile.key(sx + 9, sy, 15) }, kind) end
  roads.onFarDrop({ anchorId = 1, key = geotile.key(hx + 5, hy, 12) }, 'H')
  roads.onFarDrop({ anchorId = 1, key = '77_77' })        -- (an anchor's tiles, without geotiles)
  run(1, A)
  local m = 0
  for _ in pairs(roads.debugFar()) do m = m + 1 end
  T.check(m == n and not pack.hidden and #objsWith('/s/locell') == 15, 'the drop of a tile that never came changes nothing')
end
T.done('test_farpack')
