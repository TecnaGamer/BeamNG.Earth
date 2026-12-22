-- Numerical water-volume bounds and real sea/roads lifecycle consumers; engine calls are stubbed.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')
local G = require('beamngEarth/waterguard')
local realCreate = createObject
createObject = function(class)
  local o = realCreate(class)
  function o:getId() return self.id end
  function o:setScale(s) self.scale = vec3(s.x, s.y, s.z) end
  return o
end
local function count(t) local n = 0; for _ in pairs(t) do n = n + 1 end; return n end
local records = { bore = { r = 7, h = 6.8, nodes = { { -500, 0, -40 }, { 500, 0, -40 } } } }
local segs = G.segments(records)
local root = { x = 0, y = 0, z = 0, size = 1024, nx = 0, ny = 0 }
local tiles = G.blocks({ bay = root }, segs, 100)
T.check(count(tiles) <= G.MAX_BLOCKS and count(tiles) > 1, 'adaptive subdivisions have a bounded object count')
local protected, deep, surfaceArea = 0, 0, 0
for _, t in pairs(tiles) do
  surfaceArea = surfaceArea + t.size ^ 2
  if t.depth < 100 then protected = protected + 1 else deep = deep + 1 end
end
T.check(protected > 0 and deep > 0, 'depth is changed locally; distant columns remain deep')
T.near(surfaceArea, root.size ^ 2, .01, 'the sea surface is preserved')
local dry = true
for x = -490, 490, 7 do
  for y = -6, 6, 2 do
    for _, t in pairs(tiles) do
      if math.abs(x - t.x) <= t.size / 2 + .5 and math.abs(y - t.y) <= t.size / 2 + .5 then
        dry = dry and t.z - t.depth >= -40 + 6.8 + G.CLEARANCE - 1e-8
      end
    end
  end
end
T.check(dry, 'every overlapping water column stops above the full bore width and roof, including tile overlaps')
local budget = G.MAX_BLOCKS
G.MAX_BLOCKS = 1
local coarse = G.blocks({ bay = root }, segs, 100)
T.check(count(coarse) == 1 and coarse.bay.depth <= 32.2, 'budget exhaustion keeps a safe capped parent')
G.MAX_BLOCKS = budget
T.check(G.cap(root, G.segments({ b = { r = 5, h = 6.8,
  nodes = { { -5, 0, -150 }, { 5, 0, -150 } } } }), 100) == 100, 'a bore below the water volume changes nothing')
T.check(G.cap(root, G.segments({ b = { r = 5, h = 6.8,
  nodes = { { -5, 0, 10 }, { 5, 0, 10 } } } }), 100) == 0, 'solid land above the water plane needs no water volume')
local tilted = { x = 100, y = 30, z = 4, size = 256, nx = .02, ny = -.01 }
local depth = G.cap(tilted, segs, 100)
T.check(depth > 0 and depth < 100, 'tilted volumes use their own surface normal')
local river = { kind = 'river', flow = 2, nodes = { { 0, -200, 0, 20, 80 }, { 0, 200, 0, 20, 80 } } }
local rr = G.rivers({ r = river }, segs)
local crossingDry, intactEnds = true, false
for _, r in pairs(rr) do
  T.check(#r.nodes == 2 and r.nodes[1][5] == r.nodes[2][5], 'affected river spans cannot overshoot depth between spline controls')
  for _, n in ipairs(r.nodes) do
    if math.abs(n[2]) <= 20 then crossingDry = crossingDry and n[5] <= 32.2 + 1e-8 end
    if math.abs(n[2]) > 150 then intactEnds = intactEnds or n[5] == 80 end
  end
  T.check(r.flow == 2, 'river flow survives finite depth clipping')
end
T.check(crossingDry and intactEnds, 'a river keeps its deep ends and has no interpolated fluid through the bore')

local sea = require('beamngEarth/sea')
local anchor = { geodeticToWorld = function(_, a, b, h) return a, b, h end }
local bore = { { id = 'bay-bore', r = 7, h = 6.8, nodes = records.bore.nodes } }
local player = { x = 0, y = 0, z = -39, vx = 0, vy = 0, vz = 0 }
local car = { nudges = 0 }
function car:getPosition() return vec3(0, 0, -39) end
function car:getRotation() return { x = 0, y = 0, z = 0, w = 1 } end
function car:setPositionRotation() self.nudges = self.nudges + 1 end
getPlayerVehicle = function() return car end
quat = function(q) return q end
local function water()
  local out = {}; for _, o in pairs(S.objects) do if o.class == 'WaterBlock' then out[#out + 1] = o end end
  return out
end
local function checkDry(msg)
  local ok = true
  for _, o in ipairs(water()) do
    if math.abs(o.pos.x - player.x) <= o.scale.x / 2 and math.abs(o.pos.y - player.y) <= o.scale.y / 2 then
      ok = ok and o.pos.z - o.scale.z / 2 >= -32.2 - 1e-7
    end
  end
  T.check(ok, msg)
end
local function message(aid) return { anchorId = aid, tiles = { { 'bay', 0, 0, 0, 1024, 0, 0 } } } end
sea.onMessage(message(1)); sea.update(1, player)
T.check(#water() == 2, 'baseline includes the visible and player-local deep physics volumes')
local oldWater = water()
sea.protect('first-instance', bore, anchor)
local removed = true; for _, o in ipairs(oldWater) do removed = removed and not S.objects[o.id] end
T.check(removed, 'old deep fluid volumes are deleted synchronously before any tunnel collision creation')
for _ = 1, 70 do sea.update(1, player) end
checkDry('visible and invisible player-local water blocks both leave the tunnel dry')
T.check(car.nudges > 0, 'stationary vehicle fluid membership is refreshed after the volumes change')
player.z = -.2
sea.update(1, player)
local floats = false
for _, o in ipairs(water()) do
  if math.abs(o.pos.x) <= o.scale.x / 2 and math.abs(o.pos.y) <= o.scale.y / 2 then
    floats = floats or (o.pos.z >= player.z and o.pos.z - o.scale.z / 2 < player.z)
  end
end
T.check(floats, 'surface water physics still supports a boat over the tunnel')
sea.protect('second-instance', bore, anchor)
T.check(sea.status().guards == 1 and sea.status().guardOwners == 2, 'neighbouring road tiles deduplicate a whole bore')
sea.retain('first-instance') -- a live mesh
sea.release('first-instance'); sea.release('second-instance')
T.check(sea.status().guards == 1, 'dropping tile owners leaves protection while a mesh is alive')
sea.clear(); sea.onMessage(message(1))
for _ = 1, 70 do sea.update(1, player) end
checkDry('a reconnect cannot replace retained road geometry with deep water')
sea.transform({ apply = function(_, x, y, z) return x - 100, y + 100, z end }, 2)
player.x, player.y = -100, 100
sea.update(2, player)
T.check(sea.status().guards == 1, 'a rebase retains the bore while moving its exclusion with the water')
checkDry('rebased water stays above the rebased bore')
sea.release('first-instance')
T.check(sea.status().guards == 0 and sea.status().guardOwners == 0, 'last actual mesh release restores the original columns')
sea.clear(); sea.reset()

-- Road metadata can precede water, and a rebase can precede any water-object creation.
player.x, player.y = 0, 0
sea.protect('early', bore, anchor)
sea.onMessage(message(10))
sea.transform({ apply = function(_, x, y, z) return x - 100, y + 100, z end }, 11)
player.x, player.y = -100, 100
for _ = 1, 70 do sea.update(11, player) end
T.check(#water() > 0, 'a rebase maps water wanted before its first creation')
checkDry('road metadata received first protects late water in the new anchor')
sea.release('early'); sea.clear(); sea.reset()
player.x, player.y = 0, 0
sea.protect('land', { { id = 'land', r = 7, h = 6.8, nodes = { { -500, 0, 10 }, { 500, 0, 10 } } } }, anchor)
sea.onMessage(message(12))
for _ = 1, 70 do sea.update(12, player) end
local noLandWater = true
for _, o in ipairs(water()) do
  if math.abs(o.pos.x) <= o.scale.x / 2 and math.abs(o.pos.y) <= o.scale.y / 2 then noLandWater = false end
end
T.check(noLandWater, 'an exposed landward roof has neither visible fluid nor an invisible physics block')
sea.clear(); sea.reset()

-- Actual roads consumer: protect on receipt, retain mesh references, wait for deletion AND collision rebuild.
local roads = require('beamngEarth/roads')
readFile = function() return 'bore' end
jsonDecode = function() return { chunks = {}, waterguard = bore,
  deck = { shape = '/deck.cdae', pos = { 0, 0, 0 } }, tunnel = { shape = '/tunnel.cdae', pos = { 0, 0, 0 } } } end
local gov = { try = function(self, kind) return kind ~= 'roadDelete' or self.delete end,
  charge = function() end, chargeMotion = function() end }
sea.onMessage(message(1)); sea.update(1, player)
roads.onTile({ anchorId = 1, key = '0_0', path = '/bore.json' }, 1, anchor)
T.check(sea.status().guards == 1, 'roads register the exclusion before the queued collider is created')
roads.update(gov, 1, player, nil, anchor)
roads.onDrop({ anchorId = 1, key = '0_0' })
T.check(sea.status().guards == 1, 'time-sliced mesh deletion retains water protection')
gov.delete = true
roads.update(gov, 1, player, nil, anchor)
T.check(sea.status().guards == 1, 'object deletion alone does not release cached collision protection')
roads.collisionRebuilt()
roads.update(gov, 1, player, nil, anchor); roads.update(gov, 1, player, nil, anchor)
T.check(sea.status().guards == 0, 'protection ends after the rebuild has passed a subsequent update')

-- Production geotiles carry global metadata even though their shapes use a tile frame and a pivot.
roads.clear(); sea.clear(); sea.reset(); roads.setGeo(true)
local geodesy, geotile = require('beamngEarth/geodesy'), require('beamngEarth/geotile')
local a = geodesy.newAnchor(59.038578, 5.932688)
local gx, gy = geotile.tileOf(a.lat, a.lon)
local key = geotile.key(gx, gy)
local data = { frame = { a.lat, a.lon }, chunks = {},
  waterguard = { { id = 'geo-bore', r = 7, h = 6.8,
    nodes = { { a.lat, a.lon - .001, -40 }, { a.lat, a.lon + .001, -40 } } } },
  deck = { shape = '/geo-deck.cdae', pos = { 0, 0, 0 }, pivot = -40 },
  tunnel = { shape = '/geo-tunnel.cdae', pos = { 0, 0, 0 }, pivot = -40 } }
local msg = { key = key, h = 'same-bore', data = data }
T.check(roads.onGeoTile(msg, 1, a) == true and sea.status().guards == 1,
  'geotile receipt protects the bore before placing its queued shapes')
roads.update(gov, 1, player, nil, a)
T.check(roads.onGeoTile(msg, 1, a) == true and sea.status().guardOwners == 1,
  'same-content geotile replay keeps the original owner without leaking another reference')
roads.onDrop({ anchorId = 1, key = key })
roads.update(gov, 1, player, nil, a)
T.check(sea.status().guards == 1, 'geotile shape deletion also waits for the collision rebuild')
roads.collisionRebuilt()
roads.update(gov, 1, player, nil, a); roads.update(gov, 1, player, nil, a)
T.check(sea.status().guards == 0, 'the last geotile collision reference is released')

-- A stopped car out of the water: a tunnel's protection arriving and going (the streamed road tiles do this all the
-- time) rebuilds the water but never re-places the car (players' "resets when stationary", 2026-11-08: every such
-- change reset a stopped car in place, wherever it was)
player.x, player.y, player.z = 0, 0, 25
sea.onMessage(message(1))
for _ = 1, 70 do sea.update(1, player) end
local before = car.nudges
sea.protect('land-car', bore, anchor)
for _ = 1, 10 do sea.update(1, player) end
sea.release('land-car')
for _ = 1, 10 do sea.update(1, player) end
T.check(#water() > 0 and car.nudges == before, 'a stopped car above the water is not re-placed when the water is rebuilt')
sea.clear(); sea.reset()

-- The same indexed top record covers both a fitted bridge and a ground carriageway. The drawn
-- River and its physical fluid both come from these controls. Sample the spline, not just its nodes.
local function strip(id, x, skew, half, y0, y1, z)
  return { id = id, top = { 1, 2, 3, 2, 4, 3 }, nodes = {
    { x + skew * y0 - half, y0, z }, { x + skew * y0 + half, y0, z },
    { x + skew * y1 - half, y1, z }, { x + skew * y1 + half, y1, z } } }
end
local function cubic(nodes, i, k, t)
  local a, b = nodes[i - 1][k], nodes[i][k]
  local p, q = (nodes[i - 2] or nodes[i - 1])[k], (nodes[i + 1] or nodes[i])[k]
  return a + t * .5 * (b - p + t * (2 * p - 5 * a + 4 * b - q + t * (3 * a - 3 * b + q - p)))
end
local function clears(nodes, x, skew, half, y0, y1, z)
  local samples = 0
  for i = 2, #nodes do
    for j = 0, 100 do
      local px, pz = cubic(nodes, i, 1, j / 100), cubic(nodes, i, 3, j / 100)
      for _, y in ipairs({ y0, (y0 + y1) / 2, y1 }) do
        if math.abs(px - x - y * skew) <= half then
          samples = samples + 1
          if pz > z - G.CLEARANCE + 1e-6 then return false end
        end
      end
    end
  end
  return samples > 0
end
jsonEncode = function(t) return t end
Sim = { deserializeObjectFromText = function(def)
  local o = S.newObject('River')
  function o:getId() return self.id end
  o.def = def
  o:registerObject(def.name)
  return o.id
end }
local function stream(key, y, width)
  return { key, 'stream', 1.2, { { -90, y, 9.18, width, 3 }, { 90, y, 9.18, width, 3 } } }
end
local function drawnRiver(key) return scenetree.findObject(sea.RIVER_PREFIX .. key) end
local aSide = strip('deck:left', -7, .6, 3, -20, 20, 9)
local bSide = strip('deck:right', 7, .6, 3, -20, 20, 8.5)
local pavement = strip('ground:shore', 45, 0, 2, 7, 12, 9)
sea.onMessage({ anchorId = 20, rivers = { stream('wide', 0, 15.2), stream('bank', 30, 8), stream('ford_mapped', 0, 5) } })
sea.update(20)
local original, bank = drawnRiver('wide'), drawnRiver('bank')
sea.protect('left', { aSide }, anchor)
T.check(original and not S.objects[original.id], 'a late bridge removes the old high fluid before publishing collision')
sea.protect('right', { bSide, pavement }, anchor)
sea.update(20)
local lowered = drawnRiver('wide').def
T.check(clears(lowered.nodes, -7, .6, 3, -7.6, 7.6, 9) and clears(lowered.nodes, 7, .6, 3, -7.6, 7.6, 8.5),
  'the whole oblique crossing, both divided decks and both river edges clear between widely spaced controls')
T.check(clears(lowered.nodes, 45, 0, 2, 7, 7.6, 9), 'a ground road touching only the far bank is protected')
T.check(lowered.nodes[1][3] == 9.18 and lowered.nodes[#lowered.nodes][3] == 9.18
  and lowered.flowMagnitudePhysics == 1.2 and lowered.nodes[1][5] == 3, 'open ends, depth and flow survive')
T.check(bank == drawnRiver('bank') and drawnRiver('ford_mapped').def.nodes[1][3] == 9.18,
  'a neighbouring channel stays live and a mapped ford remains wet')
sea.retain('left'); sea.release('left'); sea.release('right')
sea.update(20)
T.check(clears(drawnRiver('wide').def.nodes, -7, .6, 3, -7.6, 7.6, 9), 'only the dropped crossing is restored')
sea.transform({ apply = function(_, x, y, z) return x + 120, y, z end }, 21)
sea.update(21)
T.check(clears(drawnRiver('wide').def.nodes, 113, .6, 3, -7.6, 7.6, 9), 'the deck index and river move together')
sea.release('left'); sea.update(21)
local restored = drawnRiver('wide').def.nodes
T.check(#restored == 2 and restored[1][1] == 30 and restored[1][3] == 9.18, 'last release restores the rebased source')
sea.clear(); sea.reset()

local crossing = strip('ground:lake', 0, 0, 4, -24, 24, 9)
local under = { id = 'lake-bore', r = 6, h = 6.8, nodes = { { 0, -40, -12 }, { 0, 40, -12 } } }
sea.protect('causeway', { crossing, under }, anchor)
sea.onMessage({ anchorId = 22, tiles = { { 'Lbay', 0, 0, 9.18, 256, 0, 0 } } })
player.x, player.y, player.z = 40, 0, 15
for _ = 1, 70 do sea.update(22, player) end
local crossingWet, open, proxy, clear = false, false, false, true
for _, o in ipairs(water()) do
  local h = o.scale.x / 2
  if math.abs(o.pos.x) <= h + 4 and math.abs(o.pos.y) <= h + 24 then
    crossingWet = true
    clear = clear and o.pos.z <= 8 and o.pos.z - o.scale.z / 2 >= -4.2 - 1e-7
  end
  if math.abs(o.pos.x - 40) <= h and math.abs(o.pos.y) <= h and o.pos.z == 9.18 then
    open = true
    if o.name == sea.PHYS_NAME then proxy = true end
  end
end
T.check(crossingWet and clear, 'each water column fits between the ground road and the bore')
T.check(open and proxy, 'open water and the neighbouring high physics proxy remain at their original level')
sea.clear(); sea.reset()

local grid = {}
G.deck(grid, crossing, true)
local slopingLake = { x = 0, y = 0, size = 128, z = 9.18, nx = .02, ny = -.01 }
local tiltOK, touched = true, false
for _, t in pairs(G.blocks({ L = slopingLake }, {}, 100, grid)) do
  local h = t.size / 2 + .5
  for _, x in ipairs({ -4, 0, 4 }) do for _, y in ipairs({ -24, 0, 24 }) do
    if math.abs(t.x - x) <= h and math.abs(t.y - y) <= h then
      local nz = math.sqrt(1 - t.nx * t.nx - t.ny * t.ny)
      local z = t.z - (t.nx * (x - t.x) + t.ny * (y - t.y)) / nz
      tiltOK, touched = tiltOK and z <= 8 + 1e-6, true
    end
  end end
end
T.check(touched and tiltOK, 'tilted water and the half-metre overlap also stay below the pavement')
local hill = strip('deck:grade', 0, 1, 3, -100, 100, 0)
hill.nodes[3][3], hill.nodes[4][3] = 20, 20
local high = {}
G.deck(high, hill, true)
local channel = { kind = 'stream', flow = 1, nodes = { { 60, 80, 10, 4, 5 }, { 90, 80, 10, 4, 5 } } }
local parallel = { kind = 'stream', flow = 1, nodes = { { -70, -55, 25, 6, 6 }, { 70, 85, 25, 6, 6 } } }
local unaffected = G.rivers({ open = channel, beside = parallel }, {}, high)
T.check(unaffected.open == channel and unaffected.beside == parallel,
  'a low end far upstream and an adjacent oblique road do not lower open channels')
T.done('test_subsea_water')
