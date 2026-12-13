-- luajit mod/tests/test_sea.lua  (sea.lua: the sea's WaterBlock tiles from the server's 'sea' messages)
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')

local realCreate = createObject
createObject = function(class)
  local o = realCreate(class)
  function o:getId() return self.id end
  function o:setScale(s) self.scale = vec3(s.x, s.y, s.z) end
  return o
end
local car = { pos = vec3(100, 100, -1), nudged = 0 }
function car:getPosition() return vec3(self.pos.x, self.pos.y, self.pos.z) end
function car:getRotation() return { x = 0, y = 0, z = 0, w = 1 } end
function car:setPositionRotation() self.nudged = self.nudged + 1 end
getPlayerVehicle = function() return car end
quat = quat or function(q) return q end
local sea = require('beamngEarth/sea')

local function blocks()     -- the drawn tiles (not the physics block)
  local r = {}
  for _, o in pairs(S.objects) do if o.class == 'WaterBlock' and o.name ~= sea.PHYS_NAME then r[o.name] = o end end
  return r
end
local function physBlock()
  for _, o in pairs(S.objects) do if o.name == sea.PHYS_NAME then return o end end
end
local function count(t) local n = 0; for _ in pairs(t) do n = n + 1 end; return n end
local function tile(key, x, y, z, size, nx, ny) return { key, x, y, z, size, nx or 0, ny or 0 } end
local player = { x = 100, y = 100, z = -1, vx = 0, vy = 0, vz = 0 }

sea.update(1, player)
T.check(count(blocks()) == 0, 'nothing before the server says so')

local six = {}
for i = 0, 5 do six[#six + 1] = tile('512_' .. i .. '_0', 256 + 512 * i, 256, -0.01 * i, 512, (256 + 512 * i) / 6371000, 0) end
sea.onMessage({ type = 'sea', anchorId = 1, tiles = six })
sea.update(1, player)
T.check(count(blocks()) == sea.CREATE_PER_FRAME, 'a few tiles per frame')
sea.update(1, player)
local b = blocks()
T.check(count(b) == 6 and sea.status().tiles == 6, 'all made over the next frames')
local t0 = b[sea.PREFIX .. '512_0_0']
T.check(t0 and t0.pos.x == 256 and t0.pos.z == 0 and t0.scale.x == 512 + sea.TILE_OVERLAP_M and t0.scale.z == sea.DEPTH_M,
  'surface at the position, the tile\'s size, DEPTH_M deep')
T.check(t0.canSave == false and t0.fields.baseColor ~= nil and t0.fields.rotation ~= nil, 'not saved, styled, tilted')
sea.onMessage({ type = 'sea', anchorId = 1, tiles = { six[1], tile('L512_0_0_895', 256, 256, 89.5, 512) } })
sea.update(1, player)
local lake = blocks()[sea.PREFIX .. 'L512_0_0_895']
T.check(lake and lake.fields.baseColor ~= t0.fields.baseColor, 'lakes and rivers have their own colour')
sea.onMessage({ type = 'sea', anchorId = 1, tiles = six })
sea.update(1, player); sea.update(1, player)
T.check(car.nudged >= 1, 'a parked car inside a new tile is re-placed (its physics sees the water)')
local pb = physBlock()
T.check(pb and pb.renderEnabled == false and pb.pos.x == 100 and math.abs(pb.pos.z) < 0.01 and pb.scale.x == sea.PHYS_SIZE,
  'a physics block around the player at the level of its tile, not drawn')
T.check(pb.fields.rippleTex and pb.fields.foamTex and pb.fields.depthGradientTex,
  'the physics block has its textures (without, every move logged "Texture missing")')
local made0 = sea.physMade
sea.update(1, player)
T.check(sea.physMade == made0 + 1, 'made again once the batch of new tiles is done')
for _, o in pairs(blocks()) do
  T.check(physBlock().id > o.id, 'newer than every tile (a vehicle takes the newest water object)')
end
sea.update(1, player)
T.check(sea.physMade == made0 + 1, 'not made again while nothing changes')
made0 = sea.physMade
player.x = 100 + sea.PHYS_SIZE / 2 - sea.PHYS_MARGIN + 1
sea.update(1, player)
T.check(sea.physMade == made0 + 1 and physBlock().pos.x == player.x, 'made again around the player near its edge')
player.x = 100

local c0 = sea.created
sea.onMessage({ type = 'sea', anchorId = 1, tiles = { six[1], six[2], tile('1024_1_0', 1536, 512, -0.2, 1024) } })
sea.update(1, player)
b = blocks()
T.check(count(b) == 3 and b[sea.PREFIX .. '1024_1_0'] and not b[sea.PREFIX .. '512_5_0'], 'a new set: changed tiles only')
T.check(sea.created == c0 + 1, 'the kept ones not made again')

player.vx = 20
local nudged = car.nudged
sea.onMessage({ type = 'sea', anchorId = 1, tiles = { tile('512_0_0b', 100, 100, 0, 512) } })
sea.update(1, player)
T.check(car.nudged == nudged, 'a moving car is not re-placed (it sees new water by moving)')
player.vx = 0
sea.onMessage({ type = 'sea', anchorId = 1, tiles = { tile('512_9_9', 5000, 5000, 0, 512) } })
sea.update(1, player)
T.check(physBlock() == nil, 'no tile under the player: no physics block')

sea.update(2, player)
T.check(count(blocks()) == 0, 'another anchor: removed until the server says')
sea.onMessage({ type = 'sea', anchorId = 2, tiles = six })
sea.update(2, player); sea.update(2, player)
T.check(count(blocks()) == 6, 'the new anchor\'s tiles')
sea.onMessage({ type = 'sea', anchorId = 2, tiles = {} })
sea.update(2, player)
T.check(count(blocks()) == 0, 'no sea near: removed')

sea.onMessage({ type = 'sea', anchorId = 2, tiles = six })
sea.update(2, player)
sea.clear()
T.check(count(blocks()) == 0 and sea.status().want == 0, 'clear: removed and forgotten')

-- rivers: River objects along the server's centrelines, made from a definition, changed keys only
local defs = {}
jsonEncode = function(t) return t end            -- the test's Sim reads the table itself
Sim = { deserializeObjectFromText = function(def)
  local o = S.newObject('River')
  function o:getId() return self.id end
  function o:reloadTextures() self.reloaded = true end
  function o:regenerate() self.regenerated = true end
  function o:getWorldBox()          -- (its nodes' box, as the engine's)
    local lo, hi = vec3(1e9, 1e9, 1e9), vec3(-1e9, -1e9, -1e9)
    for _, n in ipairs(def.nodes) do
      lo = vec3(math.min(lo.x, n[1]), math.min(lo.y, n[2]), math.min(lo.z, n[3]))
      hi = vec3(math.max(hi.x, n[1]), math.max(hi.y, n[2]), math.max(hi.z, n[3]))
    end
    return { minExtents = lo, maxExtents = hi }
  end
  o.def = def
  o:registerObject(def.name)
  defs[#defs + 1] = def
  return o.id
end }
local function rivers()
  local r = {}
  for _, o in pairs(S.objects) do if o.class == 'River' then r[o.name] = o end end
  return r
end
local stream = { 'Rabc_0_0_0', 'stream', 0.6, { { 0, 0, 10, 4, 1 }, { 10, 0, 9.8, 4, 1 }, { 20, 0, 9.5, 4, 1 } } }
sea.onMessage({ type = 'sea', anchorId = 3, tiles = {}, rivers = { stream } })
sea.update(3, player)
local rv = rivers()[sea.RIVER_PREFIX .. 'Rabc_0_0_0']
T.check(rv ~= nil and #rv.def.nodes == 3 and rv.def.nodes[2][3] == 9.8 and rv.def.nodes[2][4] == 4,
  'a River along the nodes: their heights and widths')
T.check(rv.def.nodes[1][8] == 1 and rv.fields.flowMagnitudePhysics == '0.6' and rv.canSave == false,
  'upright, flowing at the server\'s speed, not saved')
T.check(rv.reloaded and rv.regenerated, 'textures and mesh built again after styling')
T.check(rv.fields.SubdivideLength == '6.0', 'a narrow river: the near mesh at the finest allowed')
T.check(sea.status().rivers == 1, 'counted')
sea.update(3, player)
T.check(sea.riversMade == 1, 'made once')
sea.onMessage({ type = 'sea', anchorId = 3, tiles = {}, rivers = {} })
sea.update(3, player)
T.check(next(rivers()) == nil and sea.status().rivers == 0, 'gone from the set: removed')
sea.onMessage({ type = 'sea', anchorId = 3, tiles = {}, rivers = { stream } })
sea.update(3, player)
sea.clear()
T.check(next(rivers()) == nil, 'clear: removed')

-- far Rivers hidden (each is a WaterObject drawn and reflected every frame), shown again on the way back
T.check(sea.boxDistance({ 0, 0, 0, 10, 10, 10 }, vec3(5, 5, 5)) == 0, 'inside the box: 0')
T.check(math.abs(sea.boxDistance({ 0, 0, 0, 10, 10, 10 }, vec3(13, 14, 5)) - 5) < 1e-9, 'to its nearest corner')
local cullS = sea.RIVER_CULL_S
sea.RIVER_CULL_S = 0
local cam = vec3(10, 0, 10)
getCameraPosition = function() return cam end
sea.onMessage({ type = 'sea', anchorId = 3, tiles = {}, rivers = { stream } })
sea.update(3, player)
rv = rivers()[sea.RIVER_PREFIX .. 'Rabc_0_0_0']
T.check(rv and not rv.hidden and sea.status().riversHidden == 0, 'near the camera: drawn')
cam = vec3(20 + sea.RIVER_HIDE_M + 50, 0, 10)
sea.update(3, player)
T.check(rv.hidden == true and sea.status().riversHidden == 1, 'past RIVER_HIDE_M: hidden')
cam = vec3(20 + (sea.RIVER_HIDE_M + sea.RIVER_SHOW_M) / 2, 0, 10)
sea.update(3, player)
T.check(rv.hidden == true, 'between the two: stays hidden (no flicker at the line)')
cam = vec3(20 + sea.RIVER_SHOW_M - 50, 0, 10)
sea.update(3, player)
T.check(rv.hidden == false and sea.status().riversHidden == 0, 'back within RIVER_SHOW_M: drawn again')
sea.clear()
getCameraPosition = nil
sea.RIVER_CULL_S = cullS

-- origin rebase: the water moves into the new frame at once and stays under the new anchor (no gap until the server's
-- next 'sea' message)
local shift = { apply = function(_, x, y, z) return x - 1000, y + 500, z end }      -- a pure translation
local p4 = { x = 1100, y = -400, z = -1, vx = 0, vy = 0, vz = 0 }
sea.onMessage({ type = 'sea', anchorId = 4, tiles = { tile('a', 1024, -512, 0, 512) } })
sea.update(4, p4); sea.update(4, p4)
local made4 = blocks()[sea.PREFIX .. 'a']
T.check(made4 and made4.pos.x == 1024 and physBlock() ~= nil, 'a tile and the physics block under the player')
local created4 = sea.created
sea.transform(shift, 5)
T.check(made4.pos.x == 24 and made4.pos.y == -12, 'the made tile moved by the rebase')
T.check(physBlock().pos.x == 100 and physBlock().pos.y == 100, 'the physics block too')
p4 = { x = 100, y = 100, z = -1, vx = 0, vy = 0, vz = 0 }
sea.update(5, p4)
T.check(blocks()[sea.PREFIX .. 'a'] == made4 and sea.created == created4, 'kept under the new anchor: nothing removed or made')
T.check(physBlock() ~= nil, 'still water under the player')
sea.onMessage({ type = 'sea', anchorId = 5, tiles = { tile('b', 0, 0, 0, 512) } })
sea.update(5, p4); sea.update(5, p4)
T.check(blocks()[sea.PREFIX .. 'a'] == nil and blocks()[sea.PREFIX .. 'b'] ~= nil, 'the server\'s new set replaces it')

-- tq263: the reconcile passes run only when want / made / madeRivers changed (setVer). Settled, an update scans no tile
-- set (pairs is counted: tileAt's one scan under the player stays); a new message, a rebase, a clear each wake it.
do
  local p0 = { x = 5000, y = 5000, z = 50, vx = 0, vy = 0, vz = 0 }      -- (off every tile: tileAt scans them all)
  sea.onMessage({ type = 'sea', anchorId = 5, tiles = { tile('c', 0, 0, 0, 512), tile('d', 512, 0, 0, 512) } })
  sea.update(5, p0); sea.update(5, p0); sea.update(5, p0)
  local realPairs, scans = pairs, 0
  pairs = function(t) scans = scans + 1; return realPairs(t) end
  sea.update(5, p0)
  pairs = realPairs
  T.check(scans <= 2, 'settled: no reconcile scans (only tileAt and the river cull): ' .. scans)
  T.check(blocks()[sea.PREFIX .. 'c'] and blocks()[sea.PREFIX .. 'd'] and not blocks()[sea.PREFIX .. 'b'], 'settled set kept')
  sea.onMessage({ type = 'sea', anchorId = 5, tiles = { tile('c', 0, 0, 0, 512) } })
  sea.update(5, p0)
  T.check(blocks()[sea.PREFIX .. 'd'] == nil and blocks()[sea.PREFIX .. 'c'] ~= nil, 'a new message wakes the passes')
  local cpf = sea.CREATE_PER_FRAME
  sea.CREATE_PER_FRAME = 0          -- nothing may be made: never settled while a tile is missing
  sea.onMessage({ type = 'sea', anchorId = 5, tiles = { tile('c', 0, 0, 0, 512), tile('e', 1024, 0, 0, 512) } })
  sea.update(5, p0); sea.update(5, p0)
  sea.CREATE_PER_FRAME = cpf
  sea.update(5, p0)
  T.check(blocks()[sea.PREFIX .. 'e'] ~= nil, 'a tile left missing by the per-frame cap is made later')
  sea.transform(shift, 6)
  sea.update(6, p0)
  T.check(blocks()[sea.PREFIX .. 'e'] ~= nil, 'after a rebase the set is still there')
  sea.clear(); sea.update(6, p0)
  T.check(next(blocks()) == nil, 'clear removes everything')
  sea.onMessage({ type = 'sea', anchorId = 6, tiles = { tile('f', 0, 0, 0, 512) } })
  sea.update(6, p0)
  T.check(blocks()[sea.PREFIX .. 'f'] ~= nil, 'made again after a clear')
end

-- tq263 r263a: every change bumps setVer BEFORE its first write that can fail (a delete, a mapping), so a change cut
-- short by an error (core pcalls each message) still wakes the passes, which finish it as dev's every-frame passes did.
do
  local p0 = { x = 5000, y = 5000, z = 50, vx = 0, vy = 0, vz = 0 }
  sea.onMessage({ type = 'sea', anchorId = 6, tiles = { tile('g', 0, 0, 0, 512), tile('h', 512, 0, 0, 512) } })
  sea.update(6, p0); sea.update(6, p0); sea.update(6, p0)
  local g = blocks()[sea.PREFIX .. 'g']
  T.check(g and blocks()[sea.PREFIX .. 'h'], 'failing delete: set made (test setup)')
  local realDelete = g.delete
  g.delete = function(self) self.delete = realDelete; error('injected delete failure') end
  local ok = pcall(sea.onMessage, { type = 'sea', anchorId = 6, tiles = { tile('h', 512, 0, 0, 512), tile('i', 1024, 0, 0, 512) } })
  T.check(not ok, 'failing delete: replan threw (test setup)')
  sea.update(6, p0); sea.update(6, p0)
  T.check(blocks()[sea.PREFIX .. 'g'] == nil, 'a replan cut short by a failing delete: the old tile still goes')
  T.check(blocks()[sea.PREFIX .. 'i'] ~= nil, 'a replan cut short by a failing delete: the new tile is still made')
  local rv, calls = sea.riversVersion, 0
  local bad = { apply = function(_, x, y, z) calls = calls + 1; if calls == 3 then error('injected mapping failure') end; return x, y, z end }
  T.check(not pcall(sea.transform, bad, 7), 'failing mapping: transform threw (test setup)')
  T.check(sea.riversVersion ~= rv, 'a rebase cut short mid-mapping still bumps riversVersion (ambience\'s river sounds)')
end

-- (adversarial pass: a clear cut short by a failing delete; the next updates still remove the rest, and a later set
-- is made. What makes it recover is update's anchor check, outside the version gate: removeAll throws before it clears
-- madeAnchor, so the next update calls it again (want is nil). The bump positions in clear and removeAll are not
-- load-bearing on this path (dev's clear passed it too; r263e Low): the test checks the recovery path itself and the
-- one bump a failed clear must still make, riversVersion, which ambience's river sounds follow)
do
  local p0 = { x = 5000, y = 5000, z = 50, vx = 0, vy = 0, vz = 0 }
  sea.clear()
  sea.onMessage({ type = 'sea', anchorId = 8, tiles = { tile('j', 0, 0, 0, 512), tile('k', 512, 0, 0, 512) } })
  sea.update(8, p0); sea.update(8, p0); sea.update(8, p0)
  local j = blocks()[sea.PREFIX .. 'j']
  T.check(j and blocks()[sea.PREFIX .. 'k'], 'failing clear: set made (test setup)')
  local realDelete = j.delete
  j.delete = function(self) self.delete = realDelete; error('injected delete failure') end
  local rv = sea.riversVersion
  T.check(not pcall(sea.clear), 'failing clear: clear threw (test setup)')
  T.check(sea.riversVersion ~= rv, 'a clear cut short by a failing delete still bumps riversVersion')
  T.check(sea.status().tiles > 0, 'failing clear: tiles left for update to remove (test setup: the retry path runs)')
  sea.update(8, p0)
  T.check(next(blocks()) == nil, 'a clear cut short by a failing delete: the next update removes every tile')
  sea.onMessage({ type = 'sea', anchorId = 8, tiles = { tile('j', 0, 0, 0, 512) } })
  sea.update(8, p0); sea.update(8, p0)
  T.check(blocks()[sea.PREFIX .. 'j'] ~= nil, 'and the next set is made')
end

-- (round 17 sweep: update's pass records settledVer only after a pass that found nothing missing; a create that throws
-- leaves its tile missing (made is written last in create), so the next pass makes it, and only then it settles)
do
  local p0 = { x = 5000, y = 5000, z = 50, vx = 0, vy = 0, vz = 0 }
  sea.clear(); sea.update(9, p0)
  local realC, failed = createObject, false
  createObject = function(class)
    if not failed and class == 'WaterBlock' then failed = true; error('injected create failure') end
    return realC(class)
  end
  sea.onMessage({ type = 'sea', anchorId = 9, tiles = { tile('m', 0, 0, 0, 512), tile('n', 512, 0, 0, 512) } })
  local ok = pcall(sea.update, 9, p0)
  createObject = realC
  T.check(not ok and failed, 'failing create: the pass threw (test setup)')
  sea.update(9, p0); sea.update(9, p0)
  T.check(blocks()[sea.PREFIX .. 'm'] ~= nil and blocks()[sea.PREFIX .. 'n'] ~= nil,
    'a pass cut short by a failing create: the next pass makes both tiles')
  local realPairs, scans = pairs, 0
  pairs = function(t) scans = scans + 1; return realPairs(t) end
  sea.update(9, p0)
  pairs = realPairs
  T.check(scans <= 2, 'and then it settles: ' .. scans)
end

-- W6 frozen standing lakes: lakes at or above lakeFreezeZ (or heavy preset) swap WaterBlocks + phys for ice TSStatics.
do
  local function iceStatics()
    local r = {}
    for _, o in pairs(S.objects) do
      if o.class == 'TSStatic' and tostring(o.name):sub(1, #sea.ICE_PREFIX) == sea.ICE_PREFIX then r[o.name] = o end
    end
    return r
  end

  T.near(sea.tileLevel('L256_0_0_35905'), 3590.5, 1e-6, 'tileLevel parses positive decimetre elevation')
  T.near(sea.tileLevel('L256_0_0_-20'), -2.0, 1e-6, 'tileLevel parses negative decimetre elevation')
  T.check(sea.isLakeFrozen('L256_0_0_35905', { winter = true, lakeFreezeZ = 2500 }), 'alpine lake above freeze line freezes')
  T.check(not sea.isLakeFrozen('L256_0_0_15000', { winter = true, lakeFreezeZ = 2500 }), 'valley lake below freeze line stays open')
  T.check(not sea.isLakeFrozen('2048_0_0', { winter = true, lakeFreezeZ = -500, lakeShare = 8 }), 'sea tiles never freeze')
  T.check(not sea.isLakeFrozen('L256_0_0_35905', { winter = false, lakeFreezeZ = 2500 }), 'winter=false keeps lakes liquid')
  T.check(sea.isLakeFrozen('L256_0_0_100', { winter = true, lakeShare = 8 }), 'heavy preset freezes lakes')

  sea.clear(); sea.setSnowState(nil); sea.update(10, player)
  local pLake = { x = 0, y = 0, z = 3590.0, vx = 0, vy = 0, vz = 0 }
  sea.onMessage({
    type = 'sea', anchorId = 10,
    tiles = { tile('L256_0_0_35905', 0, 0, 3590.5, 256) },
    ice = { L256_0_0_35905 = '/art/lakeice_10_L256_0_0_35905.cdae' },
  })
  sea.update(10, pLake); sea.update(10, pLake)
  T.check(blocks()[sea.PREFIX .. 'L256_0_0_35905'] ~= nil and physBlock() ~= nil, 'before freeze: liquid WaterBlock and phys')
  T.check(count(iceStatics()) == 0, 'before freeze: no ice static yet')

  sea.setSnowState({ winter = true, lakeFreezeZ = 2500, elevM = 3590 })
  T.check(blocks()[sea.PREFIX .. 'L256_0_0_35905'] == nil and physBlock() == nil, 'on freeze: liquid WaterBlock and phys removed')
  sea.update(10, pLake)
  local ice = iceStatics()[sea.ICE_PREFIX .. 'L256_0_0_35905']
  T.check(ice ~= nil and sea.status().ice == 1 and sea.status().tiles == 0, 'frozen lake spawns TSStatic ice sheet')
  T.check(ice.fields['shapeName'] == '/art/lakeice_10_L256_0_0_35905.cdae' and ice.fields['collisionType'] == 'Visible Mesh Final',
    'ice static binds colliding CDAE shape')

  sea.update(10, pLake)
  local realPairs, scans = pairs, 0
  pairs = function(t) scans = scans + 1; return realPairs(t) end
  sea.update(10, pLake)
  pairs = realPairs
  T.check(scans <= 2, 'settled frozen lake stays within scan budget: ' .. scans)

  local shiftIce = { apply = function(_, x, y, z) return x - 100, y + 50, z - 2 end }
  sea.transform(shiftIce, 11)
  T.check(ice.pos.x == -100 and ice.pos.y == 50 and ice.pos.z == 3588.5, 'origin rebase shifts frozen lake static')

  sea.onTeleport()
  sea.update(11, pLake)
  T.check(count(iceStatics()) == 0 and blocks()[sea.PREFIX .. 'L256_0_0_35905'] ~= nil, 'onTeleport clears stale snowState until arrival')

  sea.setSnowState({ winter = true, lakeFreezeZ = 2500, elevM = 3590 })
  sea.update(11, pLake)
  T.check(count(iceStatics()) == 1, 'destination snowState re-freezes lake')
  sea.clear()
  sea.onMessage({ type = 'sea', anchorId = 12, tiles = { tile('L256_0_0_35905', 0, 0, 3590.5, 256) }, ice = { L256_0_0_35905 = '/art/lakeice_10_L256_0_0_35905.cdae' } })
  sea.update(12, pLake)
  T.check(count(iceStatics()) == 0 and blocks()[sea.PREFIX .. 'L256_0_0_35905'] ~= nil, 'clear drops previous server snowState')

  sea.setSnowState({ winter = true, lakeFreezeZ = 4500, elevM = 3590 })
  sea.update(12, pLake); sea.update(12, pLake)
  T.check(count(iceStatics()) == 0 and blocks()[sea.PREFIX .. 'L256_0_0_35905'] ~= nil, 'thawing above lake restores WaterBlock')
  sea.clear(); sea.setSnowState(nil); sea.update(12, pLake)
end

T.done('test_sea')
