-- luajit mod/tests/test_roads.lua  (roads.lua: road tiles from the server become DecalRoads, one chunk per
-- governor unit; drops, anchor changes, clear and the off switch remove them)
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')

-- DecalRoad methods roads.lua calls (not in the generic stub object)
local realCreate = createObject
createObject = function(class)
  local o = realCreate(class)
  o.nodes = {}
  function o:insertNodeNoRegen(p, w) self.nodes[#self.nodes + 1] = { p.x, p.y, p.z, w } end
  function o:regenerate() self.regenerated = (self.regenerated or 0) + 1 end
  function o:getId() return self.id end
  return o
end
local files = {}
readFile = function(p) return files[p] end
jsonDecode = function(s) return assert(load('return ' .. s))() end   -- the test writes Lua table text

-- Each update represents a frame. Do not depend on host clock resolution: on Windows several
-- updates can occur in the same os.clock tick, leaving the zero-delay rebuild tests pending.
local elapsedMs = 0
local stopwatch = require('beamngEarth/stopwatch')
stopwatch.clock = function()
  local start = elapsedMs
  return function() return elapsedMs - start end
end
stopwatch.new = stopwatch.clock
local turbineRows, turbineDrops = {}, {}
package.loaded['beamngEarth/windturbines'] = {
  onRows = function(key, rows) turbineRows[#turbineRows + 1] = { key, rows } end,
  dropKey = function(key) turbineDrops[#turbineDrops + 1] = key end,
}
local roads = require('beamngEarth/roads')
T.check(roads.SURFACE_FIRST == true, 'drawn road surfaces ranked with the colliders by default (2026-11-13)')
roads.SURFACE_FIRST = false     -- (the tests below: the base order; SURFACE_FIRST's own tests turn it on)
local update = roads.update
roads.update = function(...)
  elapsedMs = elapsedMs + 16
  return update(...)
end

local gov = { tries = 0 }
function gov:try() self.tries = self.tries + 1; return self.allow == nil or self.tries <= self.allow end
function gov:charge() end
function gov:chargeMotion() end

local function chunk(x)
  return string.format('{ m = "road_asphalt_2lane", w = 6, tl = 11, p = 20, n = { {%d, 0, 10}, {%d, 10, 10}, {%d, 20, 10} } }', x, x, x)
end
files['/t/a.json'] = '{ chunks = { ' .. chunk(0) .. ', ' .. chunk(5) .. [[ },
  turbines = { { id = "osm:node:1175681635", x = 1, y = 2, z = 1800, yaw = 30, scale = 1 } } }]]
files['/t/b.json'] = '{ chunks = { ' .. chunk(50) .. ' } }'

local function decalRoads()
  local n = 0
  for _, o in pairs(S.objects) do if o.class == 'DecalRoad' then n = n + 1 end end
  return n
end

-- fields of a chunk
local f = {}
for _, kv in ipairs(roads.fieldsFor({ m = 'road_asphalt_2lane', tl = 11, p = 20 })) do f[kv[1]] = kv[2] end
T.check(f.material == 'road_asphalt_2lane' and f.textureLength == '11' and f.renderPriority == '20', 'material, texture length, priority')
T.check(f.drivability == '-1' and f.overObjects == 'false', 'not in the navgraph; drawn on the terrain')
T.check(tonumber(f.decalBias) >= 0 and tonumber(f.decalBias) <= 0.05, 'decalBias in the stock maps\' range (0-0.05)')

-- a tile: queued, then made one chunk per governor unit
T.check(roads.onTile({ anchorId = 1, key = '0_0', path = '/t/a.json', n = 2 }, 1) == true, 'tile accepted')
T.check(roads.status().queued == 2 and decalRoads() == 0, 'queued, nothing made yet')
T.check(roads.queued() == roads.status().queued + roads.status().walksQueued, 'roads.queued(): the status queues without its walk')
T.check(turbineRows[1][1] == '1:0_0' and turbineRows[1][2][1].id == 'osm:node:1175681635'
  and turbineRows[1][2][1].z == 1800, 'legacy road tile passes turbine identity and world base')
gov.allow, gov.tries = 1, 0
roads.update(gov, 1)
T.check(decalRoads() == 1 and roads.status().queued == 1, 'one chunk per allowed unit')
T.check(roads.queued() == roads.status().queued + roads.status().walksQueued, 'roads.queued() follows the queue')
gov.allow, gov.tries = nil, 0
roads.update(gov, 1)
T.check(decalRoads() == 2 and roads.status().roads == 2 and not roads.hasWork(), 'all made')
local some
for _, o in pairs(S.objects) do if o.class == 'DecalRoad' then some = o end end
T.check(#some.nodes == 3 and some.nodes[1][4] == 6 and some.regenerated == 1 and some.canSave == false, 'nodes with width, one regenerate, not saved')

-- a stale tile (another anchor) is ignored
T.check(roads.onTile({ anchorId = 9, key = '0_0', path = '/t/b.json', n = 1 }, 1) == false, 'stale anchor ignored')

-- drop
roads.onTile({ anchorId = 1, key = '1_0', path = '/t/b.json', n = 1 }, 1)
T.check(#turbineRows[#turbineRows][2] == 0, 'legacy road tile without turbines reconciles an empty list')
roads.update(gov, 1)
T.check(decalRoads() == 3, 'second tile made')
roads.onDrop({ anchorId = 1, key = '0_0' })
roads.update(gov, 1)
T.check(decalRoads() == 1 and roads.status().tiles == 1, 'dropped tile deleted')
T.check(turbineDrops[1] == '1:0_0', 'legacy tile drop releases its turbine owner')

-- a re-sent tile replaces its old roads
roads.onTile({ anchorId = 1, key = '1_0', path = '/t/b.json', n = 1 }, 1)
roads.update(gov, 1)
T.check(decalRoads() == 1 and roads.status().roads == 1, 're-sent tile replaces, no duplicates')

-- a new anchor: the old anchor's roads go
roads.update(gov, 2)
T.check(decalRoads() == 0 and roads.status().tiles == 0, 'new anchor: old roads deleted')

-- unreadable file
T.check(roads.onTile({ anchorId = 2, key = '0_0', path = '/t/missing.json', n = 1 }, 2) == false and roads.status().error ~= nil,
  'unreadable tile reported')

-- off: everything removed at once, new tiles ignored
roads.onTile({ anchorId = 2, key = '0_0', path = '/t/a.json', n = 2 }, 2)
roads.update(gov, 2)
T.check(decalRoads() == 2, 'made again')
roads.setEnabled(false)
T.check(decalRoads() == 0 and roads.status().roads == 0, 'off: removed at once')
T.check(roads.onTile({ anchorId = 2, key = '1_1', path = '/t/a.json', n = 2 }, 2) == false, 'off: tiles ignored')
T.check(roads.setEnabled(true) == true, 'on again: reported (core then asks the server for the tiles)')
T.check(roads.setEnabled(true) == false, 'already on: nothing to ask')

-- raised sidewalks: the tile's sidewalk mesh is one TSStatic that collides; it goes with its tile
files['/t/w.json'] = '{ chunks = { ' .. chunk(0) .. ' }, walk = { shape = "/t/walks_2_5_5.cdae", pos = { 256, 512, 0 } } }'
local function statics()
  local r = {}
  for _, o in pairs(S.objects) do if o.class == 'TSStatic' then r[#r + 1] = o end end
  return r
end
S.calls.reloadCollision = 0
roads.RELOAD_EVERY_S = 0
roads.onTile({ anchorId = 2, key = '5_5', path = '/t/w.json', n = 1 }, 2)
roads.update(gov, 2)
local w = statics()[1]
T.check(#statics() == 1 and roads.status().walks == 1, 'sidewalk mesh made')
T.check(w.fields.shapeName == '/t/walks_2_5_5.cdae' and w.fields.collisionType == 'Visible Mesh Final' and w.canSave == false,
  'shape, collides with its visible mesh, not saved')
T.check(w.pos.x == 256 and w.pos.y == 512, 'at the tile corner')
T.check(S.calls.reloadCollision == 1, 'collision reloaded for it')
roads.update(gov, 2)
T.check(S.calls.reloadCollision == 1, 'nothing more while nothing changes')
-- a terrain .ter swap: no rebuild for SWAP_QUIET_FRAMES frames (its collision follows by itself; one in between took
-- the block before its heights were in, 2026-10-19)
do
  local quietMs = roads.SWAP_QUIET_MS
  roads.SWAP_QUIET_MS = 0
  roads.requestCollision()
  roads.terrainSwapped()
  for i = 1, roads.SWAP_QUIET_FRAMES - 1 do roads.update(gov, 2) end
  T.check(S.calls.reloadCollision == 1 and roads.swapQuiet(), 'no rebuild in the frames after a terrain swap')
  roads.update(gov, 2)
  T.check(S.calls.reloadCollision == 2 and not roads.swapQuiet(), 'then the pending rebuild runs')
  roads.SWAP_QUIET_MS = quietMs
  S.calls.reloadCollision = 1
end
roads.onDrop({ anchorId = 2, key = '5_5' })
roads.update(gov, 2)
T.check(#statics() == 0 and decalRoads() == 0 and S.calls.reloadCollision == 2, 'dropped tile: mesh deleted, collision reloaded')

-- with a lean collision mesh (walkcol) the drawn sidewalks only render; both go with the tile
files['/t/wc.json'] = '{ chunks = { }, walk = { shape = "/t/walks_2_6_6.cdae", pos = { 0, 0, 0 } }, ' ..
  'walkcol = { shape = "/t/walkcol_2_6_6.cdae", pos = { 0, 0, 0 } } }'
roads.onTile({ anchorId = 2, key = '6_6', path = '/t/wc.json', n = 0 }, 2)
roads.update(gov, 2)
local kinds = {}
for _, o in ipairs(statics()) do kinds[o.fields.shapeName] = o.fields.collisionType end
T.check(kinds['/t/walks_2_6_6.cdae'] == 'None' and kinds['/t/walkcol_2_6_6.cdae'] == 'Collision Mesh',
  'walkcol collides, the drawn sidewalks only render')
roads.onDrop({ anchorId = 2, key = '6_6' })
roads.update(gov, 2)
T.check(#statics() == 0, 'walkcol dropped with its tile')
-- the same for a railway track's lean collider (railcol, PR #41); without one the drawn track collides as before
files['/t/rc.json'] = '{ chunks = { }, rail = { shape = "/t/rail_2_6_6.cdae", pos = { 0, 0, 0 } }, ' ..
  'railcol = { shape = "/t/railcol_2_6_6.cdae", pos = { 0, 0, 0 } } }'
roads.onTile({ anchorId = 2, key = '6_6', path = '/t/rc.json', n = 0 }, 2)
roads.update(gov, 2)
kinds = {}
for _, o in ipairs(statics()) do kinds[o.fields.shapeName] = o.fields.collisionType end
T.check(kinds['/t/rail_2_6_6.cdae'] == 'None' and kinds['/t/railcol_2_6_6.cdae'] == 'Collision Mesh',
  'railcol collides, the drawn track only renders')
roads.onDrop({ anchorId = 2, key = '6_6' })
roads.update(gov, 2)
T.check(#statics() == 0, 'railcol dropped with its tile')
files['/t/r.json'] = '{ chunks = { }, rail = { shape = "/t/rail_2_6_6.cdae", pos = { 0, 0, 0 } } }'
roads.onTile({ anchorId = 2, key = '6_6', path = '/t/r.json', n = 0 }, 2)
roads.update(gov, 2)
T.check(#statics() == 1 and statics()[1].fields.collisionType == 'Visible Mesh Final', 'no railcol: the track collides')
roads.onDrop({ anchorId = 2, key = '6_6' })
roads.update(gov, 2)
-- split track and lean-collider chunks (rail2/rail3, railcol2/railcol3): any railcol* chunk collides as Collision Mesh
-- and keeps all drawn rail* chunks render-only (colWant unset); with none, every rail* chunk collides
do
  local function railTile(cols)
    local d = { chunks = {}, rail = { shape = '/t/rail', pos = { 0, 0, 0 } },
      rail2 = { shape = '/t/rail2', pos = { 0, 0, 0 } }, rail3 = { shape = '/t/rail3', pos = { 0, 0, 0 } } }
    for _, c in ipairs(cols) do d[c] = { shape = '/t/' .. c, pos = { 0, 0, 0 } } end
    roads.onTile({ anchorId = 2, key = '6_6', n = 0, data = d }, 2)
    local miss = (roads.ahead(6.5 * 256, 6.5 * 256, 1, 0, 0)[1] or {}).miss or {}
    roads.update(gov, 2)
    local k = {}
    for _, o in ipairs(statics()) do k[o.fields.shapeName] = o.fields.collisionType end
    roads.onDrop({ anchorId = 2, key = '6_6' })
    roads.update(gov, 2)
    return k, miss
  end
  local k, miss = railTile({ 'railcol', 'railcol2', 'railcol3' })
  T.check(k['/t/railcol'] == 'Collision Mesh' and k['/t/railcol2'] == 'Collision Mesh'
    and k['/t/railcol3'] == 'Collision Mesh' and k['/t/rail'] == 'None' and k['/t/rail2'] == 'None'
    and k['/t/rail3'] == 'None', 'all three railcol chunks cook as Collision Mesh, drawn rail..rail3 render-only')
  k, miss = railTile({ 'railcol2' })
  T.check(miss.railcol2 ~= nil and not miss.rail and not miss.rail2 and not miss.rail3,
    'only railcol2: colWant set on railcol2 only, drawn rail chunks unset')
  T.check(k['/t/railcol2'] == 'Collision Mesh' and k['/t/rail'] == 'None' and k['/t/rail2'] == 'None'
    and k['/t/rail3'] == 'None', 'only railcol2: overflow lean collider gets Collision Mesh, rail..rail3 render-only')
  k, miss = railTile({ 'railcol3' })
  T.check(miss.railcol3 ~= nil and not miss.rail and not miss.rail2 and not miss.rail3,
    'only railcol3: colWant set on railcol3 only, drawn rail chunks unset')
  T.check(k['/t/railcol3'] == 'Collision Mesh' and k['/t/rail'] == 'None' and k['/t/rail2'] == 'None'
    and k['/t/rail3'] == 'None', 'only railcol3: overflow lean collider gets Collision Mesh, rail..rail3 render-only')
  k, miss = railTile({})
  T.check(miss.rail ~= nil and miss.rail2 ~= nil and miss.rail3 ~= nil,
    'no railcol*: colWant set on rail, rail2 and rail3')
  T.check(k['/t/rail'] == 'Visible Mesh Final' and k['/t/rail2'] == 'Visible Mesh Final'
    and k['/t/rail3'] == 'Visible Mesh Final', 'no railcol*: rail, rail2 and rail3 collide')
end

-- pooled shape files (server/matslots.py): the slot paths replace the tile's own files; a slot is reported gone once
-- its tile is dropped and its object deleted (one the tile cannot use: at once)
gov.allow, gov.tries = nil, 0
roads.setSession('sA')
roads.takeSlotsGone('sA')
roads.onTile({ anchorId = 2, key = '6_7', path = '/t/wc.json', n = 0, slots = {
  walk = { '/temp/beamngEarth/sA/slot_00012.cdae', 40 }, walkcol = { '/temp/beamngEarth/sA/slot_00013.cdae', 41 },
  deck = { '/temp/beamngEarth/sA/slot_00014.cdae', 42 } } }, 2)
roads.update(gov, 2)
local shapes = {}
for _, o in ipairs(statics()) do shapes[o.fields.shapeName] = true end
T.check(shapes['/temp/beamngEarth/sA/slot_00012.cdae'] and shapes['/temp/beamngEarth/sA/slot_00013.cdae']
  and not shapes['/t/walks_2_6_6.cdae'], 'the slot paths are loaded instead of the tile files')
local gone = roads.takeSlotsGone('sA')
T.check(#gone == 1 and gone[1][1] == 14 and gone[1][2] == 42, 'a slot the tile has no mesh for: reported at once')
local held = roads.slotsHeld('sA')
T.check(#held == 2, 'held: the two loaded slots')
roads.onDrop({ anchorId = 2, key = '6_7' })
T.check(#roads.takeSlotsGone('sA') == 0, 'dropped but its objects not deleted yet: still held')
roads.update(gov, 2)
gone = roads.takeSlotsGone('sA')
local got = {}
for _, g in ipairs(gone) do got[g[1]] = g[2] end
T.check(#gone == 2 and got[12] == 40 and got[13] == 41, 'objects deleted: both slots reported with their serials')
T.check(#roads.takeSlotsGone('other') == 0, 'reports are per server session')

-- (from PR #64, KyzoFox 1.5.4) a tile sent again under the same key before its meshes were made: the old tile's queued meshes
-- (their slot paths already reported gone, so the server may have given them to another tile) are not made into the
-- new tile (houses floating near Cleburne, AL: another tile's buildings at this tile's place, 2026-10-19)
for _, o in ipairs(statics()) do o:delete() end
roads.takeSlotsGone('sA')
gov.allow, gov.tries = 0, 0                 -- no mesh made this frame
roads.onTile({ anchorId = 2, key = '6_8', path = '/t/wc.json', n = 0, slots = {
  walk = { '/temp/beamngEarth/sA/slot_00020.cdae', 50 }, walkcol = { '/temp/beamngEarth/sA/slot_00021.cdae', 51 } } }, 2)
roads.update(gov, 2)
T.check(#statics() == 0, 'resend: nothing made yet')
roads.onTile({ anchorId = 2, key = '6_8', path = '/t/wc.json', n = 0, slots = {
  walk = { '/temp/beamngEarth/sA/slot_00030.cdae', 60 }, walkcol = { '/temp/beamngEarth/sA/slot_00031.cdae', 61 } } }, 2)
gone = roads.takeSlotsGone('sA')
T.check(#gone == 2, 'resend: the first copy\'s slots reported gone (never loaded)')
gov.allow, gov.tries = nil, 0
roads.update(gov, 2); roads.update(gov, 2)
shapes = {}
for _, o in ipairs(statics()) do shapes[o.fields.shapeName] = (shapes[o.fields.shapeName] or 0) + 1 end
T.check(not shapes['/temp/beamngEarth/sA/slot_00020.cdae'] and not shapes['/temp/beamngEarth/sA/slot_00021.cdae'],
  'resend: the reported slots are never loaded')
T.check(shapes['/temp/beamngEarth/sA/slot_00030.cdae'] == 1 and shapes['/temp/beamngEarth/sA/slot_00031.cdae'] == 1
  and #statics() == 2, 'resend: the new copy\'s meshes made once each')
roads.onDrop({ anchorId = 2, key = '6_8' })
roads.update(gov, 2)
T.check(#statics() == 0, 'resend: every mesh goes with the tile (none orphaned)')
roads.takeSlotsGone('sA')

-- a sidewalk mesh never turns solid around the player's car: held while the car is in its boxes
files['/t/h.json'] = '{ chunks = { }, walk = { shape = "/t/walks_2_7_7.cdae", pos = { 0, 0, 0 } }, ' ..
  'colliders = { walk = { { 100, 100, 0, 120, 110, 1 } } } }'
local car = { pos = vec3(110, 105, 0.5) }
function car:getPosition() return self.pos end
getPlayerVehicle = function() return car end
roads.onTile({ anchorId = 2, key = '0_0', path = '/t/h.json', n = 0 }, 2)
roads.update(gov, 2)
T.check(#statics() == 0, 'not made with the car on it')
car.pos = vec3(120.5, 105, 0.5)        -- just past its box (the box's own margin covers the curb)
roads.update(gov, 2)
T.check(#statics() == 1, 'made with the car beside it (only the car over a sidewalk holds it)')
-- made, then the car drives into it before collision is rebuilt: removed, made again once clear
roads.onDrop({ anchorId = 2, key = '0_0' })
roads.update(gov, 2)
roads.RELOAD_EVERY_S = 1e9
roads.onTile({ anchorId = 2, key = '0_0', path = '/t/h.json', n = 0 }, 2)
roads.update(gov, 2)
T.check(#statics() == 1, 'made (car clear)')
car.pos = vec3(110, 105, 0.5)
roads.collisionRebuilt()
T.check(#statics() == 0 and roads.solidAround == 1, 'removed before it turns solid around the car')
car.pos = vec3(200, 105, 0.5)
roads.update(gov, 2)
T.check(#statics() == 1, 'made again once clear')
roads.RELOAD_EVERY_S = 0
roads.onDrop({ anchorId = 2, key = '0_0' })
roads.update(gov, 2)
-- a deck is held only with the car under its surface: a car on the approach at the deck's height (in its box) gets
-- it at once (held, a late deck stayed out until the car was past and the car fell through it, 2026-10-20)
files['/t/d.json'] = '{ chunks = { }, deck = { shape = "/t/deck_2_9_9.cdae", pos = { 0, 0, 0 } }, ' ..
  'colliders = { deck = { { 100, 100, 7.8, 120, 110, 12 } } } }'      -- (surface 10 m: 10 - 2.2 .. 10 + 2)
car.pos = vec3(110, 105, 10.5)
roads.onTile({ anchorId = 2, key = '0_0', path = '/t/d.json', n = 0 }, 2)
roads.update(gov, 2)
T.check(#statics() == 1, 'a deck made with the car driving onto it')
roads.onDrop({ anchorId = 2, key = '0_0' })
roads.update(gov, 2)
car.pos = vec3(110, 105, 9.0)          -- in its slab
roads.onTile({ anchorId = 2, key = '0_0', path = '/t/d.json', n = 0 }, 2)
roads.update(gov, 2)
T.check(#statics() == 0, 'held with the car in its slab')
car.pos = vec3(200, 105, 0.5)
roads.update(gov, 2)
T.check(#statics() == 1, 'made once the car is clear')
roads.onDrop({ anchorId = 2, key = '0_0' })
roads.update(gov, 2)
-- A cached coarsened ramp can still arrive from the previous server. The
-- final 20 m hold box is the server's cut at x=1000 on a five-percent grade.
do
  local boxes = {}
  for k=0,50 do
    local start, finish = math.max(0, 20*k-10), math.min(1000, 20*k+10)
    boxes[#boxes+1] = {start-5.5, 4.5, start*.05-2.2, finish+5.5, 15.5, finish*.05+2}
  end
  local ramp = {chunks={}, deck={shape='/t/ramp',pos={0,0,0}}, deckCol1={shape='/t/coarse',pos={0,0,0}},
    colliders={deck=boxes, deckCol1={{835,4,39.8,1005,16,52,{835,4,1005,4,1005,16,835,16}}}}}
  car.pos = vec3(1000,10,49)
  roads.onTile({anchorId=2, key='3_0', data=ramp}, 2)
  roads.update(gov, 2)
  T.check(#statics() == 0, 'high end of a cached coarsened ramp holds the whole deck in its slab')
  car.pos.z = 51
  roads.update(gov, 2)
  local made = statics()
  T.check(#made == 1 and made[1].fields.shapeName == '/t/ramp' and made[1].fields.collisionType == 'Visible Mesh Final',
    'clearing the sloped tail releases the legacy collider')
  roads.onDrop({anchorId=2, key='3_0'})
  roads.update(gov, 2)
end
-- Two ramp feet share the old box. Only the second slab intersects this car.
do
  local hull = {100, 100, 120, 100, 120, 102, 100, 102}
  local box = {98, 98, 7.8, 122, 115, 12}
  local function piece(outline) return {{98, 98, 7.8, 122, 115, 12, outline}} end
  local data = {chunks = {}, colliders = {deck = {box}, deckCol1 = piece(hull),
    deckCol2 = piece({100, 105, 120, 105, 120, 107, 100, 107})}}
  for _, w in ipairs({'deck', 'deckCol1', 'deckCol2'}) do data[w] = {shape = '/t/'..w, pos = {0,0,0}} end
  local probes = 0
  local axes = {vec3(0, 1, 0), vec3(1, 0, 0), vec3(0, 0, 1)}
  function car:getSpawnWorldOOBB()
    probes = probes + 1
    return {getCenter = function() return car.pos end, getAxis = function(_, i) return axes[i+1] end,
      getHalfExtents = function() return vec3(1, 2, .8) end}
  end
  function car:getDirectionVector() return vec3(1, 0, 0) end
  local function load()
    roads.onTile({anchorId = 2, key = '0_0', n = 0, data = data}, 2)
    for _ = 1, 4 do roads.update(gov, 2) end
    local kinds = {}
    for _, o in ipairs(statics()) do kinds[o.fields.shapeName] = o.fields.collisionType end
    return kinds
  end
  local function drop()
    roads.onDrop({anchorId = 2, key = '0_0'})
    roads.update(gov, 2)
  end
  car.pos = vec3(110, 104.4, 9)
  local kinds = load()
  T.check(kinds['/t/deck'] == 'None', 'split deck stays visible while its collider is held')
  T.check(kinds['/t/deckCol1'] == 'Collision Mesh', 'car beside the ramp foot releases that piece')
  T.check(not kinds['/t/deckCol2'], 'car intersecting the second slab holds just that collider')
  car.pos = vec3(110, 109, 9)
  roads.update(gov, 2)
  T.check(#statics() == 3, 'the held piece releases when the footprint clears its hull')
  drop()
  car.pos = vec3(110, 103.4, 9)
  T.check(not load()['/t/deckCol1'], '0.4 m between OOBB and slab holds within the margin')
  drop()
  car.pos = vec3(110, 101, 9)
  kinds = load()
  T.check(not kinds['/t/deckCol1'] and kinds['/t/deckCol2'] == 'Collision Mesh',
    'car inside the first slab holds it while the other piece becomes solid')
  drop()
  -- The OOBB's long axis points toward the ramp even though the vehicle heading stays east.
  axes[1], axes[2] = axes[2], axes[1]
  car.pos = vec3(110, 104.4, 9)
  kinds = load()
  local start = probes
  roads.update(gov, 2)
  T.check(not kinds['/t/deckCol1'] and not kinds['/t/deckCol2'] and probes == start + 1,
    'both held pieces use the rotated footprint and share one OOBB read on release')
  drop()
  data.colliders.deckCol1 = piece({100, 100, 120, 100, 120, 110})
  car.pos = vec3(102, 108, 9)
  T.check(load()['/t/deckCol1'] == 'Collision Mesh', 'sloping hull edge separates the car inside its AABB')
  drop()
  data.colliders.deckCol1 = piece(hull)
  -- Retain a held sidewalk while the car leaves the piece's vertical band.
  data.walkcol = {shape = '/t/walkcol', pos = {0,0,0}}
  data.colliders.walkcol = {{98, 98, 0, 122, 115, 30}}
  car.pos = vec3(110, 101, 9)
  kinds = load()
  T.check(not kinds['/t/walkcol'] and not kinds['/t/deckCol1'], 'both holds active before idle check')
  local idle = probes
  car.pos.z = 20
  roads.update(gov, 2)
  roads.update(gov, 2)
  T.check(probes == idle and #statics() == 3, 'held sidewalk and vertically clear deck need no OOBB read')
  drop()
  data.walkcol, data.colliders.walkcol = nil, nil

  -- Queue order is the reverse of piece distance. All three fit within the drive priority bonus.
  car.pos = vec3(108, 107, 20)
  data.colliders.deckCol1 = {{200, 100, 7.8, 220, 102, 12, hull}}
  roads.onTile({anchorId = 2, key = '0_0', n = 0, data = data}, 2)
  local queue = {}
  for _, w in ipairs({'deck', 'deckCol1', 'deckCol2'}) do
    queue[#queue+1] = {key='2:0_0', what=w, renderOnly=w=='deck'}
  end
  T.check(roads.nextWalk(queue) == 3, 'nearest piece wins the governed creation queue')
  T.check(roads.urgentWalk(queue) == 3, 'nearest piece wins the urgent creation queue')
  T.check(roads.urgentWalk({queue[1]}) == nil, 'draw-only deck always waits for the governor')
  drop()
  data.colliders.deckCol1 = piece(hull)
  -- A missing second piece must promote the deck, respecting the old whole-deck safety hold.
  local exists = FS.fileExists
  FS.fileExists = function(_, path) return path ~= '/t/deckCol2' end
  car.pos = vec3(110, 101, 9)
  kinds = load()
  T.check(kinds['/t/deck'] ~= 'Visible Mesh Final', 'fallback cannot turn solid around the car')
  car.pos.z = 20
  for _ = 1, 5 do roads.update(gov, 2) end
  local objects = statics()
  T.check(#objects == 1 and objects[1].fields.shapeName == '/t/deck' and
    objects[1].fields.collisionType == 'Visible Mesh Final', 'one whole colliding deck replaces failed split')
  FS.fileExists = exists
  drop()

  -- Each piece has its own inverse placement, but both should share the expensive world OOBB read.
  local fp = require('beamngEarth/deckfootprint')
  local cache, tile = {}, {parts={deckCol1={pivot=0}, deckCol2={pivot=800}}}
  local function shift(p, t, what) return vec3(p.x+t.parts[what].pivot, p.y, p.z) end
  local before = probes
  local function over(w) return fp.overlaps(car, car.pos, tile, w, shift, piece(hull)[1], cache, 0.5, 3) end
  T.check(over('deckCol1') and not over('deckCol2') and probes == before+1, 'shared OOBB with distinct piece pivots')

  local rootHalf = math.sqrt(.5)
  function car:getSpawnWorldOOBB()
    return {getCenter=function() return car.pos end, getHalfExtents=function() return vec3(1, 2, 2) end,
      getAxis=function(_, i) return ({vec3(1,0,0), vec3(0,rootHalf,rootHalf), vec3(0,-rootHalf,rootHalf)})[i+1] end}
  end
  car.pos = vec3(110, 105.2, 9)
  T.check(not load()['/t/deckCol1'], 'tilted up axis projects a truck corner into the footprint margin')
  drop()
  function car:getSpawnWorldOOBB()
    return {getCenter=function() return car.pos end, getHalfExtents=function() return vec3(1, 6, 2) end}
  end
  car.pos = vec3(110, 108, 9)
  T.check(not load()['/t/deckCol1'], 'without axes the OOBB circumsphere covers the long vehicle')
  drop()
  car.getSpawnWorldOOBB = nil
  car.pos = vec3(110, 104.9, 9)
  T.check(not load()['/t/deckCol1'], 'without an OOBB the three metre disc reaches the slab')
  drop()
  car.pos = vec3(122.5, 104.5, 9)
  T.check(load()['/t/deckCol1'] == 'Collision Mesh', 'fallback disc clears the ramp corner')
  drop()
  car.getDirectionVector = nil
end
-- with a lean collision mesh the drawn sidewalk is render-only: made with the car in its box (it cannot catch the car;
-- held, a roundabout's island band was never drawn, 2026-10-17); the collision mesh still waits
files['/t/hl.json'] = '{ chunks = { }, walk = { shape = "/t/walks_2_8_8.cdae", pos = { 0, 0, 0 } }, ' ..
  'walkcol = { shape = "/t/walkcol_2_8_8.cdae", pos = { 0, 0, 0 } }, ' ..
  'colliders = { walk = { { 100, 100, 0, 120, 110, 1 } }, walkcol = { { 100, 100, 0, 120, 110, 1 } } } }'
car.pos = vec3(110, 105, 0.5)
roads.onTile({ anchorId = 2, key = '0_0', path = '/t/hl.json', n = 0 }, 2)
roads.update(gov, 2)
local shapes = {}
for _, o in ipairs(statics()) do shapes[#shapes + 1] = o.fields.shapeName end
T.check(#statics() == 1 and shapes[1] == '/t/walks_2_8_8.cdae', 'the drawn sidewalk made with the car on it, its collision held')
car.pos = vec3(200, 105, 0.5)
roads.update(gov, 2)
T.check(#statics() == 2, 'the collision mesh once the car is clear')
roads.onDrop({ anchorId = 2, key = '0_0' })
roads.update(gov, 2)
-- A diagonal sidewalk may be inside the tile box but well away from the car.
files['/t/diagonal.json'] = '{ chunks = { }, walkcol = { shape = "/t/diag.cdae", pos = { 0, 0, 0 } }, ' ..
  'colliders = { walkcol = { { 99, 99, 0, 113, 113, 0.15, { 100, 100, 112, 112, 111, 113, 99, 101 } } } } }'
car.pos = vec3(109, 102, 0.5)
roads.onTile({ anchorId = 2, key = '0_0', path = '/t/diagonal.json', n = 0 }, 2)
roads.update(gov, 2)
T.check(#statics() == 1, 'collision made beside a diagonal sidewalk while inside its bounding box')
roads.onDrop({ anchorId = 2, key = '0_0' })
roads.update(gov, 2)
car.pos = vec3(108, 108.5, 0.5)
roads.onTile({ anchorId = 2, key = '0_0', path = '/t/diagonal.json', n = 0 }, 2)
roads.update(gov, 2)
T.check(#statics() == 0, 'a collider still waits if the player is on the actual sidewalk')
roads.onDrop({ anchorId = 2, key = '0_0' })
roads.update(gov, 2)
-- colliders only near the car: a far tile's sidewalk waits, made as the car comes near, dropped far behind
roads.COLLIDE_CHECK_S = 0
roads.RELOAD_EVERY_S = 0
car.pos = vec3(0, 0, 0.5)
files['/t/far.json'] = '{ chunks = { }, walk = { shape = "/t/walks_2_9_0.cdae", pos = { 2304, 0, 0 } } }'
roads.onTile({ anchorId = 2, key = '9_0', path = '/t/far.json', n = 0 }, 2)
roads.update(gov, 2)
T.check(#statics() == 0, 'a tile 2.4 km away: no collider yet')
car.pos = vec3(2200, 100, 0.5)
roads.update(gov, 2)
roads.update(gov, 2)
T.check(#statics() == 1, 'made once the car is near')
car.pos = vec3(0, 0, 0.5)
roads.update(gov, 2)
roads.update(gov, 2)
T.check(#statics() == 0, 'dropped again far behind')
T.check(roads.collideRadius(0) == roads.COLLIDE_M[1] and roads.collideRadius(45) == 45 * roads.COLLIDE_LEAD_S
  and roads.collideRadius(500) == roads.COLLIDE_M[2], 'the radius grows with speed, within its limits')
roads.onDrop({ anchorId = 2, key = '9_0' })
roads.update(gov, 2)
-- An exact deck installed by a swap stays drawn while distance parking cycles its collision piece.
do
  local geotile = require('beamngEarth/geotile')
  local gx, gy = geotile.tileOf(39, -76)
  local lat, lon = geotile.centre(17, gx, gy)
  local anchor = require('beamngEarth/geodesy').newAnchor(lat, lon)
  local tile = {anchorId = 2, key = geotile.key(gx, gy), frame = {lat, lon}, h = 'old', data = {
    deck = {shape = '/t/deck', pos = {0, 0, 0}}, deckCol1 = {shape = '/t/piece', pos = {0, 0, 0}}}}
  local function frames()
    for _ = 1, 4 do roads.update(gov, 2) end
  end
  local function shape(path)
    for _, o in ipairs(statics()) do if o.fields.shapeName == path then return o end end
  end
  T.check(roads.onTile(tile, 2, anchor), 'load split geotile before swap')
  frames()
  roads.swapBegin(41)
  T.check(roads.onStageDeck({anchorId = 2, key = tile.key, swap = 41, path = '/t/exact', h = 'new'}, 2),
    'stage the replacement deck')
  frames()
  T.check(roads.swapStaged(41, 1) and roads.swapCommit(41), 'commit the staged deck')
  local deck = shape('/t/exact')
  T.check(deck and not deck:isHidden() and deck.fields.collisionType == 'None',
    'committed split deck is visible without a whole-deck collider')
  T.check(roads.swapFinish(41), 'finish the split deck swap')
  local function checkParking()
    car.pos.x = 10000
    frames()
    T.check(shape('/t/exact') == deck and not shape('/t/piece'), 'only the collision piece parks')
    car.pos.x = 0
    frames()
    local piece = shape('/t/piece')
    T.check(piece and piece.fields.collisionType == 'Collision Mesh', 'piece supplies collision on return')
  end
  checkParking()
  tile.h, tile.exact = 'new', {deck = '/t/exact'}
  T.check(roads.onTile(tile, 2, anchor), 'transfer the installed deck to the matching geotile')
  checkParking()
  roads.onDrop(tile)
  frames()
end
-- a fast car: the road pieces along its path first (a tile 512 m ahead before one 512 m beside it), the ones behind
-- it last; standing, by distance (the user, 2026-10-19: at 100+ mph the road texture went first)
do
  files['/t/e.json'] = '{ chunks = { } }'
  for _, k in ipairs({ '2_0', '0_1', '0_2', '-2_0', '0_0' }) do roads.onTile({ anchorId = 2, key = k, path = '/t/e.json', n = 0 }, 2) end
  car.pos = vec3(128, 128, 0.5)
  function car:getVelocity() return vec3(45, 0, 0) end
  roads.update(gov, 2)              -- (the motion read: updateCollideRange)
  local q = { { key = '2:0_2' }, { key = '2:-2_0' }, { key = '2:2_0' } }
  T.check(q[roads.nextWalk(q)].key == '2:2_0', 'fast: the tile ahead on the path first')
  table.remove(q, 3)
  T.check(q[roads.nextWalk(q)].key == '2:0_2', 'then beside, behind last')
  q = { { key = '2:2_0', what = 'walkcol' }, { key = '2:2_0', what = 'bldcol' }, { key = '2:2_0', what = 'deck' } }
  T.check(q[roads.nextWalk(q)].what == 'deck', 'fast: what the car drives on first')
  q = { { key = '2:2_0', what = 'walkcol' }, { key = '2:0_0', what = 'walkcol' } }
  car.pos = vec3(230, 128, 0.5)       -- (past tile 0_0's centre by 102 m, still in it: not yet behind)
  roads.update(gov, 2)
  T.check(q[roads.nextWalk(q)].key == '2:0_0', 'the tile the car is in first')
  car.pos = vec3(300, 128, 0.5)       -- (its centre 172 m behind: left behind)
  roads.update(gov, 2)
  T.check(q[roads.nextWalk(q)].key == '2:2_0', 'a tile left behind goes after the one ahead')
  local legacy = { { key = '2:2_0', what = 'tunnel' }, { key = '2:0_0', what = 'deck' } }
  car.pos.x = 250  -- both tile centres within the 400 m bonus, neither behind
  roads.update(gov, 2)
  local first, priority = roads.nextWalk(legacy)
  T.check(first == 1 and priority == 0, 'nearby legacy tunnels and decks tie in queue order')
  car.pos = vec3(300, 128, 0.5)       -- (tile 2_0's centre 340 m ahead: within 6 s at 45 m/s)
  roads.update(gov, 2)
  q = { { key = '2:2_0', what = 'walkcol' }, { key = '2:0_2', what = 'deck' }, { key = '2:2_0', what = 'deck' },
        { key = '2:-2_0', what = 'deck' } }
  T.check(roads.urgentWalk(q) == 3, 'urgent: the deck ahead within reach (not beside first, not behind)')
  q[3].what = 'deckCol48'
  T.check(roads.urgentWalk(q) == 3 and roads.walkKind('deckCol48') == 'roadDrive',
    'even the last deck collider has deck import priority')
  T.check(roads.urgentWalk({ { key = '2:2_0', what = 'walkcol' } }) == nil, 'urgent: decks and tunnels only')
  -- the drawn surfaces after the colliders of their distance (RENDER_AFTER_M; nil: after every collider, as before),
  -- or by the same distance with SURFACE_FIRST
  q = { { key = '2:2_0', what = 'bldcol' }, { key = '2:2_0', what = 'walk', renderOnly = true } }
  T.check(q[roads.nextWalk(q)].what == 'bldcol', 'render-only sidewalks after the colliders')
  q = { { key = '2:0_2', what = 'bldcol' }, { key = '2:2_0', what = 'walk', renderOnly = true } }
  roads.SURFACE_FIRST = true
  T.check(q[roads.nextWalk(q)].what == 'walk', 'SURFACE_FIRST: the sidewalk ahead before a collider beside')
  q[2].what = 'bld'
  T.check(q[roads.nextWalk(q)].what == 'bld', 'a drawn building ahead before a collider left behind (RENDER_AFTER_M)')
  local after = roads.RENDER_AFTER_M
  roads.RENDER_AFTER_M = nil
  T.check(q[roads.nextWalk(q)].what == 'bldcol', 'RENDER_AFTER_M nil: drawn buildings after every collider')
  roads.RENDER_AFTER_M = after
  q = { { key = '2:2_0', what = 'bld', renderOnly = true }, { key = '2:2_0', what = 'bldcol' } }
  T.check(q[roads.nextWalk(q)].what == 'bldcol', 'SURFACE_FIRST: drawn buildings still after the colliders')
  local _, _, nearest = roads.nextWalk({ { key = '2:0_2', what = 'bldcol' }, { key = '2:2_0', what = 'bld', renderOnly = true } })
  T.check(nearest and math.abs(nearest - 340) < 1e-6, 'nearest: the way ahead before the render penalty, the tile behind left out')
  roads.update(gov, 2, nil, { x = 128, y = 128 })
  local behind = { key = '2:0_0', what = 'walkcol' }
  local building = { key = behind.key, what = 'bld', renderOnly = true }
  local wire = { key = behind.key, what = 'wire' }
  local ahead = { key = '2:2_0', what = 'walkcol' }
  q = { behind, building, wire, behind, ahead }
  local cameraPick, cameraPriority, cameraGap = roads.nextWalk(q)
  T.check(cameraPick == 2 and cameraPriority == roads.RENDER_AFTER_M and cameraGap == 0,
    'adjacent pieces share camera distance for rendering and retain arrival order')
  q[2], q[3] = behind, behind
  T.check(roads.nextWalk(q) == 5, 'camera distance does not promote colliders from the same tile')
  roads.SURFACE_FIRST = false
  function car:getVelocity() return vec3(0, 0, 0) end
  roads.update(gov, 2)
  q = { { key = '2:2_0' }, { key = '2:0_1' } }
  T.check(q[roads.nextWalk(q)].key == '2:0_1', 'standing: the nearer tile first')
  for _, k in ipairs({ '2_0', '0_1', '0_2', '-2_0', '0_0' }) do roads.onDrop({ anchorId = 2, key = k }) end
  roads.update(gov, 2)
  car.getVelocity = nil
end
getPlayerVehicle = nil

-- the walk loop's once-a-frame selection (M.WALK_SORT_MIN): the pop order is the repeated nextWalk order,
-- full-precision keys with exact ties by queue order, the queue keeping its FIFO order; a shrunk queue leaves no
-- stale entries; the DUE count follows every removal (forced ones included)
do
  local car = { pos = vec3(0, 0, 0.5) }
  function car:getPosition() return self.pos end
  function car:getVelocity() return vec3(30, 10, 0) end     -- (moving: ORDER_MS ranks by the way ahead)
  getPlayerVehicle = function() return car end
  local check0 = roads.COLLIDE_CHECK_S
  roads.COLLIDE_CHECK_S = 0
  roads.update(gov, 2)                    -- (the motion read: updateCollideRange -> orderDir)
  local after0 = roads.WALK_SORT_AFTER
  T.check(after0 == 1, "the selection is built at a frame's second admission (WALK_SORT_AFTER)")
  roads.WALK_SORT_AFTER = 1               -- (the tests below: built at the frame's second admission)
  -- pure: M._selOrder's order against repeated nextWalk pops on the same queue
  files['/t/s.json'] = '{ chunks = { } }'
  local keys = { '0_0', '2_0', '0_1', '-1_0', '3_1', '-2_-2', '1_-1' }
  for _, k in ipairs(keys) do roads.onTile({ anchorId = 2, key = k, path = '/t/s.json', n = 0 }, 2) end
  local whats = { 'walkcol', 'deck', 'bld', 'road', 'wire', 'bldcol', 'walk' }
  local q = {}
  for i, k in ipairs(keys) do
    local w = whats[i]
    q[i] = { key = '2:' .. k, what = w, renderOnly = w == 'bld' or w == 'wire' }
  end
  local qq, exp = {}, {}
  for i, e in ipairs(q) do qq[i] = e end
  while #qq > 0 do
    local i = roads.nextWalk(qq)
    exp[#exp + 1] = qq[i]
    table.remove(qq, i)
  end
  local ord, nearest, selKeys = roads._selOrder(q)
  local same = #ord == #exp
  for i = 1, #exp do if ord[i] ~= exp[i] then same = false end end
  T.check(same, 'the once-a-frame selection pops in the repeated nextWalk order')
  local _, _, nExp = roads.nextWalk(q)
  T.check(nearest == nExp, "the selection's nearest is nextWalk's (min key before the render/drive adjustments)")
  T.check(type(selKeys) == 'table' and #selKeys == #ord, 'full-precision keys aligned with the order')
  for _, k in ipairs(keys) do roads.onDrop({ anchorId = 2, key = k }) end
  roads.update(gov, 2)
  -- through M.update with the selection forced on (WALK_SORT_MIN = 0): every queued mesh made, in that order
  local keys2 = { '5_0', '6_1', '7_-1', '4_2', '8_0', '-3_2', '9_1' }
  local q2, exp2 = {}, {}
  for i, k in ipairs(keys2) do
    files['/t/r' .. k .. '.json'] = '{ chunks = { }, road = { shape = "/t/road_' .. k .. '.cdae", pos = { 0, 0, 0 } } }'
    roads.onTile({ anchorId = 2, key = k, path = '/t/r' .. k .. '.json', n = 0 }, 2)
    q2[i] = { key = '2:' .. k, what = 'road' }
  end
  local qq2 = {}
  for i, e in ipairs(q2) do qq2[i] = e end
  while #qq2 > 0 do
    local i = roads.nextWalk(qq2)
    exp2[#exp2 + 1] = qq2[i].key:sub(3)
    table.remove(qq2, i)
  end
  local made, realCreate2 = {}, createObject
  createObject = function(class)
    local o = realCreate2(class)
    if class == 'TSStatic' then made[#made + 1] = o end
    return o
  end
  local min0, us0 = roads.WALK_SORT_MIN, roads.URGENT_SURFACES
  roads.WALK_SORT_MIN, roads.URGENT_SURFACES = 0, false   -- (no forced urgent surface: the selection alone)
  gov.allow, gov.tries = nil, 0
  roads.update(gov, 2)
  roads.WALK_SORT_MIN, roads.URGENT_SURFACES = min0, us0
  createObject = realCreate2
  T.check(#made == #keys2, 'the selected queue made every mesh')
  local order = {}
  for i, o in ipairs(made) do order[i] = (o.fields.shapeName or ''):match('road_(.*)%.cdae') end
  local same2 = #order == #exp2
  for i = 1, #exp2 do if order[i] ~= exp2[i] then same2 = false end end
  T.check(same2, 'made in the selected order (' .. table.concat(order, ',') .. ')')
  for _, k in ipairs(keys2) do roads.onDrop({ anchorId = 2, key = k }) end
  roads.update(gov, 2)

  -- the tiles table, for placing tile centres exactly (roads.update is wrapped in this file; onTile is not)
  local tilesUp
  for i = 1, 200 do
    local n, v = debug.getupvalue(roads.onTile, i)
    if not n then break end
    if n == 'tiles' then tilesUp = v end
  end
  T.check(tilesUp ~= nil, 'setup: the tiles table reached')
  local still = { pos = vec3(0, 0, 0.5) }
  function still:getPosition() return self.pos end
  function still:getVelocity() return vec3(0, 0, 0) end       -- (stopped: raw distance keys, dueReach 150)
  getPlayerVehicle = function() return still end
  -- (the tiles are placed by their centre below, far from the key's own: keep them collide-near so onTile
  -- queues them, and re-poll the stopped car so orderDir is nil)
  local collide0 = roads.COLLIDE_M
  roads.COLLIDE_M = { 1e9, 1e9 }
  roads.update(gov, 2)

  -- tie and lane: full-precision keys - 400.20 and 400.10 must not share the truncated 400
  do
    files['/t/tf.json'] = '{ chunks = { }, road = { shape = "/t/road_tf.cdae", pos = { 0, 0, 0 } } }'
    files['/t/tn.json'] = '{ chunks = { }, road = { shape = "/t/road_tn.cdae", pos = { 0, 0, 0 } } }'
    roads.onTile({ anchorId = 2, key = '10_0', path = '/t/tf.json', n = 0 }, 2)   -- queued first, but farther
    roads.onTile({ anchorId = 2, key = '11_0', path = '/t/tn.json', n = 0 }, 2)
    tilesUp['2:10_0'].cx, tilesUp['2:10_0'].cy = 400.20, 0
    tilesUp['2:11_0'].cx, tilesUp['2:11_0'].cy = 400.10, 0
    local q2 = { { key = '2:10_0', what = 'road' }, { key = '2:11_0', what = 'road' } }
    local ord2, _, keys2 = roads._selOrder(q2)
    T.check(ord2[1].key == '2:11_0' and ord2[2].key == '2:10_0'
      and math.abs(keys2[1] - 400.10) < 1e-9 and math.abs(keys2[2] - 400.20) < 1e-9,
      'full-precision keys: 400.10 pops before 400.20 although queued after it')
    local made2, realCreate2 = {}, createObject
    createObject = function(class)
      local o = realCreate2(class)
      if class == 'TSStatic' then made2[#made2 + 1] = o end
      return o
    end
    local g = { lanes = {} }
    function g:try(_, lane) if lane then self.lanes[#self.lanes + 1] = lane end; return true end
    function g:charge() end
    function g:chargeMotion() end
    roads.WALK_SORT_MIN, roads.URGENT_SURFACES = 0, false
    roads.update(g, 2)
    roads.WALK_SORT_MIN, roads.URGENT_SURFACES = min0, us0
    createObject = realCreate2
    local madeNames = {}
    for i, o in ipairs(made2) do madeNames[i] = (o.fields.shapeName or ''):match('road_(%w+)') end
    T.check(#madeNames == 2 and madeNames[1] == 'tn' and madeNames[2] == 'tf',
      'made nearer first (' .. table.concat(madeNames, ',') .. ')')
    T.check(g.lanes[1] == 'mid' and g.lanes[2] == 'mid',
      'both past NEAR_FIRST_M at full precision: mid lanes, not the truncated key\'s near')
    for _, k in ipairs({ '10_0', '11_0' }) do roads.onDrop({ anchorId = 2, key = k }) end
    roads.update(gov, 2)
  end

  -- DUE: the remaining due entries are counted and updated on every removal - a removed mesh no longer
  -- reserves budget against the far tiles; a forced (urgent) removal is not counted either
  do
    files['/t/dn.json'] = '{ chunks = { }, road = { shape = "/t/road_dn.cdae", pos = { 0, 0, 0 } } }'
    files['/t/dx.json'] = '{ chunks = { }, road = { shape = "/t/road_dx.cdae", pos = { 0, 0, 0 } } }'
    roads.onTile({ anchorId = 2, key = '20_0', path = '/t/dn.json', n = 0 }, 2)   -- 100 m: within the due reach
    roads.onTile({ anchorId = 2, key = '21_0', path = '/t/dx.json', n = 0 }, 2)   -- 500 m: not
    tilesUp['2:20_0'].cx, tilesUp['2:20_0'].cy = 100, 0
    tilesUp['2:21_0'].cx, tilesUp['2:21_0'].cy = 500, 0
    local g = { n = 0, reserved = {}, due = 0 }
    function g:try() self.n = self.n + 1; return self.n == 1 end   -- (admit the first mesh, refuse the rest)
    function g:charge() end
    function g:chargeMotion() end
    function g:setDue() self.due = self.due + 1 end
    function g:reserve(kind) self.reserved[#self.reserved + 1] = kind end
    roads.WALK_SORT_MIN, roads.URGENT_SURFACES = 0, false
    roads.update(g, 2)
    T.check(g.due == 1 and #g.reserved == 0,
      'the due mesh admitted; the refused one after it is not due any more: no reservation')
    -- a forced (urgentWalk) due mesh: same - after it is removed, a refused import reserves nothing
    files['/t/dd.json'] = '{ chunks = { }, deck = { shape = "/t/deck_dd.cdae", pos = { 0, 0, 0 } } }'
    roads.onTile({ anchorId = 2, key = '22_0', path = '/t/dd.json', n = 0 }, 2)   -- a deck 100 m ahead: forced
    tilesUp['2:22_0'].cx, tilesUp['2:22_0'].cy = 100, 0
    g.n, g.reserved, g.due = 0, {}, 0
    roads.update(g, 2)
    T.check(g.n == 1 and #g.reserved == 0,
      'the due deck forced at once (no try); the refused one after it reserves nothing')
    roads.WALK_SORT_MIN, roads.URGENT_SURFACES = min0, us0
    for _, k in ipairs({ '20_0', '21_0', '22_0' }) do roads.onDrop({ anchorId = 2, key = k }) end
    roads.update(gov, 2)
  end

  -- non-finite keys (tq507, Codex PR #1630 r1 P2): a NaN car position (seen in game) makes every key NaN. Dev's
  -- per-pop scan then takes the queue head with the +inf start key and asks for the 'mid' lane; the selection
  -- must give the same picks and lanes (the governor never sees a NaN key's 'near'), so the frame keeps the
  -- per-pop scan. 20 centred meshes, the car stopped (no orderDir), three admitted, the fourth refused.
  do
    local nkeys, madeN = {}, {}
    for i = 1, 20 do
      local k = (59 + i) .. '_0'
      nkeys[i] = k
      files['/t/n' .. i .. '.json'] = '{ chunks = { }, road = { shape = "/t/road_n' .. i .. '.cdae", pos = { 0, 0, 0 } } }'
      roads.onTile({ anchorId = 2, key = k, path = '/t/n' .. i .. '.json', n = 0 }, 2)
      tilesUp['2:' .. k].cx, tilesUp['2:' .. k].cy = 1000 - 40 * i, 0     -- (finite keys: the last queued is nearest)
    end
    local realCreateN = createObject
    createObject = function(class)
      local o = realCreateN(class)
      if class == 'TSStatic' then madeN[#madeN + 1] = o end
      return o
    end
    local g = { n = 0, lanes = {} }
    function g:try(_, lane) self.n = self.n + 1; self.lanes[#self.lanes + 1] = tostring(lane); return self.n <= 3 end
    function g:charge() end
    function g:chargeMotion() end
    local pos0 = still.pos
    still.pos = vec3(0 / 0, 0 / 0, 0.5)
    roads.WALK_SORT_MIN, roads.URGENT_SURFACES = 16, false
    local ok, err = pcall(roads.update, g, 2)
    roads.WALK_SORT_MIN, roads.URGENT_SURFACES = min0, us0
    still.pos = pos0
    createObject = realCreateN
    local names = {}
    for i, o in ipairs(madeN) do names[i] = (o.fields.shapeName or ''):match('road_(n%d+)') end
    T.check(ok, 'NaN car position: the frame runs (' .. tostring(err) .. ')')
    T.check(#names == 3 and names[1] == 'n1' and names[2] == 'n2' and names[3] == 'n3',
      'NaN car position: three made from the queue head, as dev (' .. table.concat(names, ',') .. ')')
    T.check(#g.lanes == 4 and g.lanes[1] == 'mid' and g.lanes[2] == 'mid' and g.lanes[3] == 'mid' and g.lanes[4] == 'mid',
      "NaN car position: every pick asks for dev's 'mid' lane (" .. table.concat(g.lanes, ',') .. ')')
    for i = 1, 20 do roads.onDrop({ anchorId = 2, key = nkeys[i] }) end
    roads.update(gov, 2)
  end

  -- mixed keys: NaN (a tile centre gone NaN), 1e9 (a tile with no centre) and finite ones in one queue. The
  -- pure order and the walk loop pop exactly what repeated nextWalk pops, with the same lanes, and nothing raises
  -- (table.sort's "invalid order function" with an inconsistent comparator)
  do
    local mkeys, madeM, shapeOf = {}, {}, {}
    for i = 1, 24 do
      local k = (79 + i) .. '_0'
      mkeys[i] = k
      shapeOf['2:' .. k] = '/t/road_m' .. i .. '.cdae'
      files['/t/m' .. i .. '.json'] = '{ chunks = { }, road = { shape = "' .. shapeOf['2:' .. k] .. '", pos = { 0, 0, 0 } } }'
      roads.onTile({ anchorId = 2, key = k, path = '/t/m' .. i .. '.json', n = 0 }, 2)
      local t = tilesUp['2:' .. k]
      if i % 3 == 0 then t.cx, t.cy = 0 / 0, 0                -- NaN
      elseif i % 3 == 1 then t.cx, t.cy = nil, nil            -- 1e9
      else t.cx, t.cy = 30 * ((i * 7) % 11), 0 end            -- finite (with ties)
    end
    local wq
    for i = 1, 60 do
      local n, v = debug.getupvalue(roads._selBuild, i)
      if not n then break end
      if n == 'walkQ' then wq = v end
    end
    local copy, exp, expLanes = {}, {}, {}
    for i, e in ipairs(wq) do copy[i] = e end
    while #copy > 0 do
      local i, k = roads.nextWalk(copy)
      exp[#exp + 1] = copy[i].key
      expLanes[#expLanes + 1] = (k and k > roads.NEAR_FIRST_M) and 'mid' or 'near'
      table.remove(copy, i)
    end
    T.check(#exp == 24, 'mixed keys setup: 24 queued (' .. #exp .. ')')
    local okO, ord = pcall(roads._selOrder, wq)
    local sameO = okO and #ord == #exp
    if sameO then for i = 1, #exp do if ord[i].key ~= exp[i] then sameO = false end end end
    T.check(sameO, 'mixed NaN/1e9/finite keys: the pure order is the repeated nextWalk order (' .. tostring(okO or ord) .. ')')
    local realCreateM = createObject
    createObject = function(class)
      local o = realCreateM(class)
      if class == 'TSStatic' then madeM[#madeM + 1] = o end
      return o
    end
    local g = { lanes = {} }
    function g:try(_, lane) self.lanes[#self.lanes + 1] = tostring(lane); return true end
    function g:charge() end
    function g:chargeMotion() end
    roads.WALK_SORT_MIN, roads.URGENT_SURFACES = 0, false
    local ok, err = pcall(roads.update, g, 2)
    roads.WALK_SORT_MIN, roads.URGENT_SURFACES = min0, us0
    createObject = realCreateM
    local sameM, sameL = ok and #madeM == #exp, ok and #g.lanes == #expLanes
    if sameM then for i = 1, #exp do if madeM[i].fields.shapeName ~= shapeOf[exp[i]] then sameM = false end end end
    if sameL then for i = 1, #expLanes do if g.lanes[i] ~= expLanes[i] then sameL = false end end end
    T.check(ok, 'mixed NaN/1e9/finite keys: the frame runs (' .. tostring(err) .. ')')
    T.check(sameM, 'mixed NaN/1e9/finite keys: the walk loop makes them in the repeated nextWalk order (' .. #madeM .. ' made)')
    T.check(sameL, 'mixed NaN/1e9/finite keys: the same lanes as repeated nextWalk (' .. table.concat(g.lanes, ',') .. ')')
    for i = 1, 24 do roads.onDrop({ anchorId = 2, key = mkeys[i] }) end
    roads.update(gov, 2)
  end

  -- shrink: a queue that got smaller between frames (drops) leaves no stale selection entries - every live
  -- mesh is made exactly once, in key order, and nothing nil or duplicated is popped
  do
    local skeys, made3 = {}, {}
    for i = 1, 20 do
      local k = (29 + i) .. '_0'
      skeys[i] = k
      files['/t/s' .. i .. '.json'] = '{ chunks = { }, road = { shape = "/t/road_s' .. i .. '.cdae", pos = { 0, 0, 0 } } }'
      roads.onTile({ anchorId = 2, key = k, path = '/t/s' .. i .. '.json', n = 0 }, 2)
      tilesUp['2:' .. k].cx, tilesUp['2:' .. k].cy = 100 * i, 0
    end
    local realCreate3 = createObject
    createObject = function(class)
      local o = realCreate3(class)
      if class == 'TSStatic' then made3[#made3 + 1] = o end
      return o
    end
    local g = { n = 0 }
    function g:try() self.n = self.n + 1; return self.n <= 5 end   -- (five a frame)
    function g:charge() end
    function g:chargeMotion() end
    roads.WALK_SORT_MIN, roads.URGENT_SURFACES = 0, false
    roads.update(g, 2)                                             -- (5 made; the selection built over 15)
    local madeNames3 = {}
    for i, o in ipairs(made3) do madeNames3[i] = (o.fields.shapeName or ''):match('road_(s%d+)') end
    T.check(#madeNames3 == 5, 'five made in the first frame')
    for i = 6, 15 do roads.onDrop({ anchorId = 2, key = skeys[i] }) end   -- (ten of the remaining dropped)
    g.n = 0
    function g:try() return true end
    roads.update(g, 2)                                             -- (the queue shrank to 5 between frames)
    roads.WALK_SORT_MIN, roads.URGENT_SURFACES = min0, us0
    createObject = realCreate3
    local allNames = {}
    for i, o in ipairs(made3) do allNames[i] = (o.fields.shapeName or ''):match('road_(s%d+)') end
    local seen, dup = {}, false
    for _, m in ipairs(allNames) do if seen[m] then dup = true end seen[m] = true end
    T.check(#allNames == 10 and not dup, 'after the shrink: the 5 remaining made, each exactly once (got ' .. #allNames .. ')')
    local tail = {}
    for i = 6, 10 do tail[#tail + 1] = allNames[i] end
    T.check(tail[1] == 's16' and tail[2] == 's17' and tail[3] == 's18' and tail[4] == 's19' and tail[5] == 's20',
      'the survivors made in key order (' .. table.concat(tail, ',') .. ')')
    for i = 1, 20 do roads.onDrop({ anchorId = 2, key = skeys[i] }) end
    roads.update(gov, 2)
  end

  -- removal order, build trigger, the per-entry due flag, the after-frame clear - a two-frame equal-rank test:
  -- six tiles at the same spot (exact key ties, so the pop order is the queue order); frame 1 admits one (no
  -- sort), frame 2 admits two (the sort built), frame 3 the rest (the survivors must pop in the original queue
  -- order - a tail swap would have moved the last entry into the gap)
  do
    local ekeys, made4 = {}, {}
    for i = 1, 6 do
      local k = (40 + i) .. '_0'
      ekeys[i] = k
      files['/t/e' .. i .. '.json'] = '{ chunks = { }, road = { shape = "/t/road_e' .. i .. '.cdae", pos = { 0, 0, 0 } } }'
      roads.onTile({ anchorId = 2, key = k, path = '/t/e' .. i .. '.json', n = 0 }, 2)
      tilesUp['2:' .. k].cx, tilesUp['2:' .. k].cy = 100, 0
    end
    local realCreate4 = createObject
    createObject = function(class)
      local o = realCreate4(class)
      if class == 'TSStatic' then made4[#made4 + 1] = o end
      return o
    end
    local function names4()
      local out = {}
      for i, o in ipairs(made4) do out[i] = (o.fields.shapeName or ''):match('road_(e%d+)') end
      return out
    end
    local g = { n = 0 }
    function g:try() self.n = self.n + 1; return self.n == 1 end    -- (frame 1: one admitted)
    function g:charge() end
    function g:chargeMotion() end
    roads.WALK_SORT_MIN, roads.URGENT_SURFACES = 0, false
    local built0 = roads.selBuilt or 0
    roads.update(g, 2)
    T.check(#made4 == 1 and names4()[1] == 'e1', 'frame 1: the single equal-rank import made')
    T.check((roads.selBuilt or 0) == built0, 'frame 1 admitted a single mesh: no sort built')
    g.n = 0
    function g:try() self.n = self.n + 1; return self.n <= 2 end    -- (frame 2: two admitted)
    roads.update(g, 2)
    T.check((roads.selBuilt or 0) == built0 + 1, 'frame 2 admitted a second mesh: the sort built once')
    local n2 = names4()
    T.check(#n2 == 3 and n2[2] == 'e2' and n2[3] == 'e3',
      'frame 2: the ties popped in queue order (' .. table.concat(n2, ',') .. ')')
    -- the selection writes nothing onto the queue entries (its due flags live in its own arrays)
    local wq
    for i = 1, 40 do
      local n, v = debug.getupvalue(roads._selBuild, i)
      if not n then break end
      if n == 'walkQ' then wq = v end
    end
    T.check(wq ~= nil and #wq == 3 and wq[1].key == '2:44_0' and wq[1].due == nil,
      'the survivors carry no selection state (no e.due)')
    g.n = 0
    function g:try() return true end                               -- (frame 3: the rest)
    roads.update(g, 2)
    local n3 = names4()
    T.check(#n3 == 6 and n3[4] == 'e4' and n3[5] == 'e5' and n3[6] == 'e6',
      'frame 3: the survivors pop in the original queue order, no tail swap (' .. table.concat(n3, ',') .. ')')
    -- after the frame the selection is cleared
    local up = {}
    for _, fn in ipairs({ roads._selBuild, roads._selPeek, roads._selPop, roads._selDue, roads._selClear }) do
      for i = 1, 60 do
        local n, v = debug.getupvalue(fn, i)
        if not n then break end
        up[n] = v
      end
    end
    T.check(up.selN == 0 and up.selB == 0 and up.selGoneN == 0 and up.dueN == 0 and up.peekI == nil
      and up.selRecN == 0 and type(up.selQ) == 'table' and next(up.selQ) == nil,
      'after the frame: selQ, selN, selB, selGoneN, dueN, the record cleared')
    roads.WALK_SORT_MIN, roads.URGENT_SURFACES = min0, us0
    createObject = realCreate4
    for i = 1, 6 do roads.onDrop({ anchorId = 2, key = ekeys[i] }) end
    roads.update(gov, 2)
  end

  -- idle cost (tq507, Codex PR #1630 r1 P2): after a frame that built the selection over 25,000 entries, the
  -- frames after it - idle (empty queue), blocked (nothing admitted) and single-admission ones - do no selection
  -- work: no clear runs, and nothing walks the selection's tables with pairs() (an emptied hash keeps its buckets,
  -- so a pairs() over it costs its old size every frame). Deterministic: calls are counted, not timed.
  do
    local wq
    for i = 1, 60 do
      local n, v = debug.getupvalue(roads._selBuild, i)
      if not n then break end
      if n == 'walkQ' then wq = v end
    end
    local selTables = {}
    local function noteTables()
      for _, fn in ipairs({ roads._selBuild, roads._selPeek, roads._selPop, roads._selDue, roads._selClear }) do
        for i = 1, 60 do
          local n, v = debug.getupvalue(fn, i)
          if not n then break end
          if type(v) == 'table' and v ~= wq and v ~= roads and v ~= tilesUp and n ~= 'M' then selTables[v] = n end
        end
      end
    end
    noteTables()
    local clears, walks = 0, 0
    local clear0, pairs0 = roads._selClear, pairs
    roads._selClear = function(...) clears = clears + 1; return clear0(...) end
    pairs = function(t, ...)
      if selTables[t] then walks = walks + 1 end
      return pairs0(t, ...)
    end
    local function fill(n)
      for i = #wq, 1, -1 do wq[i] = nil end
      for i = 1, n do wq[i] = { key = 'idle:' .. i, what = 'road' } end   -- (no tile: popped, nothing made)
    end
    local g = { n = 0, allow = 2 }
    function g:try() self.n = self.n + 1; return self.n <= self.allow end
    function g:charge() end
    function g:chargeMotion() end
    roads.WALK_SORT_MIN, roads.URGENT_SURFACES = 16, false
    fill(25000)
    local built0 = roads.selBuilt or 0
    roads.update(g, 2)                                    -- (two admitted: the selection built over 25,000)
    T.check((roads.selBuilt or 0) == built0 + 1 and #wq == 24998, 'idle cost setup: the selection built over 25,000 entries')
    T.check(clears == 1, 'the frame that built the selection clears it once (' .. clears .. ')')
    noteTables()
    T.check(walks == 0, "the selection's clear walks none of its tables with pairs() (" .. walks .. ')')
    clears, walks = 0, 0
    g.n, g.allow = 0, 0
    roads.update(g, 2); roads.update(g, 2)                -- blocked: nothing admitted
    g.n, g.allow = 0, 1
    roads.update(g, 2)                                    -- a single admission
    for i = #wq, 1, -1 do wq[i] = nil end
    for _ = 1, 5 do roads.update(g, 2) end                -- idle: the queue drained
    noteTables()
    T.check(clears == 0 and walks == 0, 'blocked, single-admission and idle frames after it: no selection clear, '
      .. 'no pairs() over its tables (' .. clears .. ' clears, ' .. walks .. ' walks)')
    pairs, roads._selClear = pairs0, clear0
    roads.WALK_SORT_MIN, roads.URGENT_SURFACES = min0, us0
  end

  roads.COLLIDE_M = collide0
  roads.COLLIDE_CHECK_S = check0
  roads.WALK_SORT_AFTER = after0
  getPlayerVehicle = nil
end

-- a road mesh: the tile's DecalRoads are not made; one TSStatic without collision instead
files['/t/r.json'] = '{ chunks = { ' .. chunk(0) .. ', ' .. chunk(5) .. ' }, road = { shape = "/t/road_2_6_6.cdae", pos = { 0, 0, 0 } } }'
S.calls.reloadCollision = 0
roads.onTile({ anchorId = 2, key = '6_6', path = '/t/r.json', n = 2 }, 2)
roads.update(gov, 2)
local rm = statics()[1]
T.check(#statics() == 1 and decalRoads() == 0 and roads.status().roadMeshes == 1, 'road mesh instead of DecalRoads')
T.check(rm.fields.shapeName == '/t/road_2_6_6.cdae' and rm.fields.collisionType == 'None', 'render only')
T.check(S.calls.reloadCollision == 0, 'no collision reload for it')
roads.onDrop({ anchorId = 2, key = '6_6' })
roads.update(gov, 2)
T.check(#statics() == 0 and S.calls.reloadCollision == 0, 'dropped without a collision reload')

-- origin rebase: the shown tiles move into the new frame and stay ("ghosts") until the new anchor's made tiles cover
-- them; the server's drop of a ghost does not remove it early
local shift = { apply = function(_, x, y, z) return x, y - 20, z end, beamngQuat = function() return 0, 0, 0, 1 end }
local geo = { quatMul = function(ax, ay, az, aw) return ax, ay, az, aw end }
roads.onTile({ anchorId = 2, key = '0_0', path = '/t/r.json', n = 2 }, 2)
roads.update(gov, 2)
local g0 = statics()[1]
T.check(#statics() == 1 and g0.pos.x == 0, 'a road mesh at its place')
roads.transform(shift, geo)
T.check(g0.pos.x == 0 and g0.pos.y == -20 and g0.rot ~= nil, 'moved (and turned) by the rebase')
roads.update(gov, 3)
T.check(#statics() == 1 and roads.status().tiles == 1, 'kept under the new anchor')
roads.onDrop({ anchorId = 2, key = '0_0' })
roads.update(gov, 3)
T.check(#statics() == 1, 'the server\'s drop of a ghost waits for its cover')
-- its square (centre 128, 128-20) overlaps the new grid's 0_0 and 0_-1: covered once both are made
roads.onTile({ anchorId = 3, key = '0_0', path = '/t/r.json', n = 2 }, 3)
roads.update(gov, 3); roads.update(gov, 3)
T.check(#statics() == 2, 'half covered: the ghost stays')
roads.onTile({ anchorId = 3, key = '0_-1', path = '/t/r.json', n = 2 }, 3)
roads.update(gov, 3); roads.update(gov, 3); roads.update(gov, 3)
T.check(#statics() == 2 and roads.status().tiles == 2, 'covered: the ghost goes, the two new tiles stay')
roads.onDrop({ anchorId = 3, key = '0_0' }); roads.onDrop({ anchorId = 3, key = '0_-1' })
roads.update(gov, 3)

-- a ghost dropped far from the car counts as deletesDirty (its stale collision harms nobody out there: the lazy
-- RELOAD_DELETES_S rebuild picks it up), and a rebase itself still rebuilds at once (the island moved)
do
  gov.allow, gov.tries = nil, 0
  roads.RELOAD_EVERY_S, roads.COLLIDE_CHECK_S = 0, 0
  local waitS = roads.GHOST_FAR_WAIT_S
  roads.GHOST_FAR_WAIT_S = 0
  local car2 = { pos = vec3(100, 100, 0.5) }
  function car2:getPosition() return self.pos end
  getPlayerVehicle = function() return car2 end
  files['/t/gw.json'] = '{ chunks = { }, walk = { shape = "/t/walks_ghost.cdae", pos = { 0, 0, 0 } } }'
  roads.onTile({ anchorId = 3, key = '0_0', path = '/t/gw.json', n = 0 }, 3)
  roads.update(gov, 3)
  T.check(#statics() == 1, 'sidewalk made near the car')
  local r0 = S.calls.reloadCollision
  roads.transform(shift, geo)
  roads.update(gov, 4, { x = 100, y = 100 })
  T.check(S.calls.reloadCollision == r0 + 1, 'a rebase rebuilds at once (the island moved)')
  r0 = S.calls.reloadCollision
  -- the car leaves; the ghost goes far behind it (GHOST_FAR_M): no prompt rebuild for a far drop
  car2.pos = vec3(5000, 5000, 0.5)
  roads.update(gov, 4, { x = 5000, y = 5000 })
  roads.update(gov, 4, { x = 5000, y = 5000 })
  roads.update(gov, 4, { x = 5000, y = 5000 })
  T.check(roads.status().tiles == 0 and #statics() == 0, 'the far ghost dropped')
  T.check(S.calls.reloadCollision == r0, 'a ghost dropped far from the car: no prompt rebuild')
  local deletesS = roads.RELOAD_DELETES_S
  roads.RELOAD_DELETES_S = 0
  roads.update(gov, 4, { x = 5000, y = 5000 })
  T.check(S.calls.reloadCollision == r0 + 1, 'its stale collision goes with the lazy deletes rebuild')
  roads.RELOAD_DELETES_S = deletesS
  roads.GHOST_FAR_WAIT_S = waitS
  getPlayerVehicle = nil
end

-- another module's colliders (markCollisionDirty, wired to the gas stations', pump jacks' and wind turbines'
-- onCollide): with the spot's position the prompt flag only near an island; a far spot waits and promotes when the
-- player arrives; without a position: prompt, as before
do
  gov.allow, gov.tries = nil, 0
  roads.RELOAD_EVERY_S, roads.COLLIDE_CHECK_S = 0, 0
  local car3 = { pos = vec3(0, 0, 0.5) }
  function car3:getPosition() return self.pos end
  getPlayerVehicle = function() return car3 end
  roads.update(gov, 4)
  local r0 = S.calls.reloadCollision
  roads.markCollisionDirty(8962, 0)             -- a pump jack spawned ~9 km out, by its square's west edge
  roads.update(gov, 4)
  T.check(S.calls.reloadCollision == r0, 'a far spot: no prompt rebuild')
  roads.markCollisionDirty(9215, 200)           -- the same square (8960..9216) churns again, at its far corner
  roads.update(gov, 4)
  T.check(S.calls.reloadCollision == r0, 'the far spot churning: still none')
  -- the square promotes by its own geometry (centre 9088, 128 + the tile margins: ~758 m reach), never by whichever
  -- spot was marked last: from 8400, 0 the centre is ~700 m away, the far-corner spot ~839 m
  car3.pos = vec3(8400, 0, 0.5)
  roads.update(gov, 4)
  T.check(S.calls.reloadCollision == r0 + 1, 'the player arrives: the deferred square rebuilds once, by its geometry')
  roads.update(gov, 4)
  T.check(S.calls.reloadCollision == r0 + 1, 'and is done')
  roads.markCollisionDirty(8405, 5)
  roads.update(gov, 4)
  T.check(S.calls.reloadCollision == r0 + 2, 'a near spot marks at once')
  roads.markCollisionDirty()
  roads.update(gov, 4)
  T.check(S.calls.reloadCollision == r0 + 3, 'no position: prompt, as before')
  getPlayerVehicle = nil
end

-- a Lua reload: the new module state deletes the objects the old one left
roads.onTile({ anchorId = 2, key = '0_0', path = '/t/a.json', n = 2 }, 2)
roads.update(gov, 2)
T.check(decalRoads() == 2, 'made')
package.loaded['beamngEarth/roads'] = nil
local fresh = require('beamngEarth/roads')
T.check(decalRoads() == 0 and fresh.status().roads == 0, 'a reloaded module sweeps the old roads')
roads = fresh

-- level end
roads.onTile({ anchorId = 2, key = '0_0', path = '/t/a.json', n = 2 }, 2)
roads.reset()
T.check(roads.status().tiles == 0 and roads.status().queued == 0, 'level end: forgotten')

-- high speed (2026-10-19): the collision reach is ahead of a fast car only, all round when slow or no direction
do
  local p = vec3(0, 0, 0)
  local east = { x = 1, y = 0 }
  T.check(roads.radiusToward(p, 1500, 100, 1400, east) == 1400, 'ahead of a fast car: the full reach')
  T.check(roads.radiusToward(p, 900, 500, 1400, east) == roads.COLLIDE_M[1], 'a distant side street inside the forward cone stays parked')
  T.check(roads.radiusToward(p, -1500, 0, 1400, east) == roads.COLLIDE_M[1], 'behind it: the minimum')
  T.check(roads.radiusToward(p, 0, 1500, 1400, east) == roads.COLLIDE_M[1], 'beside it: the minimum')
  T.check(roads.radiusToward(p, -100, 50, 1400, east) == 1400, 'its own tile: the full reach')
  T.check(roads.radiusToward(p, -1500, 0, 1400, nil) == 1400, 'slow (no direction): all round')
  T.check(roads.collideRadius(100) == 1400 and roads.collideRadius(500) == roads.COLLIDE_M[2], 'reach: 14 s of driving, capped')
end

-- the skyline: a 1 km square is covered once all 16 of its far tiles are here (no hole while they arrive)
do
  local seen = {}
  T.check(not roads.skyCovered(seen, 1, 0, 0), 'skyCovered: nothing here')
  for i = 0, 3 do for j = 0, 3 do if not (i == 3 and j == 3) then seen['1:' .. i .. '_' .. j] = true end end end
  T.check(not roads.skyCovered(seen, 1, 0, 0), 'skyCovered: 15 of 16: still shown')
  seen['1:3_3'] = true
  T.check(roads.skyCovered(seen, 1, 0, 0), 'skyCovered: all 16: hidden')
  T.check(not roads.skyCovered(seen, 2, 0, 0), 'skyCovered: another anchor\'s')
  local s2 = {}
  for i = -4, -1 do for j = 4, 7 do s2['1:' .. i .. '_' .. j] = true end end
  T.check(roads.skyCovered(s2, 1, -1, 1), 'skyCovered: negative squares')
end
-- the opaque road surfaces: drawn opaque and casting no sun shadow, one reload each (PR #41)
do
  roads.reset()
  local made = {}
  for _, name in ipairs({ 'road_asphalt_2lane', 'm_gm_concrete_plain', 'curbs' }) do
    local m = createObject('Material'); m:registerObject(name); m:setField('translucent', 0, '1'); made[name] = m
  end
  S.calls.reload_Material = 0
  files['/t/mat.json'] = '{ chunks = { ' .. chunk(0) .. ' } }'
  roads.onTile({ anchorId = 7, key = '0_0', path = '/t/mat.json', n = 1 }, 7)
  roads.update(gov, 7)
  local a, c, k = made.road_asphalt_2lane, made.m_gm_concrete_plain, made.curbs
  T.check(a:getField('translucent') == '0' and a:getField('castShadows') == '0', 'asphalt: opaque, no shadow')
  T.check(c:getField('castShadows') == '0' and c:getField('translucent') == '1', 'concrete streets: no shadow')
  T.check(k:getField('castShadows') == nil, 'the curbs keep their shadow')
  T.check(S.calls.reload_Material == 2, 'one reload a changed material')
  for _, m in pairs(made) do m:delete() end
  roads.reset()
end

-- Dynamic sign text is one render-only mesh; resend/drop clean up the same way as wires.
roads.reset(); gov.allow = nil
files['/t/signs.json'] = '{ chunks = {}, signs = { shape = "/t/signs_3_0_0.cdae", pos = {0,0,0} } }'
roads.onTile({anchorId=3,key='0_0',path='/t/signs.json',n=0},3)
roads.update(gov,3)
T.check(#statics() == 1 and statics()[1].fields.collisionType == 'None', 'sign faces render only (posts collide separately)')
roads.onTile({anchorId=3,key='0_0',path='/t/signs.json',n=0},3); roads.update(gov,3)
T.check(#statics() == 1, 'revisited signs do not duplicate')
roads.onDrop({anchorId=3,key='0_0'}); roads.update(gov,3)
T.check(#statics() == 0, 'sign mesh deleted with tile')
-- the materials' prewarm shape, and its sibling in the dirt and gravel strips' vertex format when the server wrote one
do
  roads.reset()
  local function shapes()
    local r = {}
    for _, o in ipairs(S.liveOf('TSStatic')) do r[#r + 1] = o:getField('shapeName') end
    table.sort(r)
    return table.concat(r, ' ')
  end
  for _, o in ipairs(S.liveOf('TSStatic')) do o:delete() end
  local exists = FS.fileExists
  FS.fileExists = function(_, p) return p == '/t/a/prewarm_x.cdae' end
  T.check(roads.prewarm('/t/a/prewarm.cdae'), 'prewarm taken')
  T.check(shapes() == '/t/a/prewarm.cdae /t/a/prewarm_x.cdae', 'both prewarm shapes: ' .. shapes())
  FS.fileExists = function() return false end
  roads.prewarm('/t/b/prewarm.cdae')
  T.check(shapes() == '/t/b/prewarm.cdae', 'an older server: its one shape, the old ones gone: ' .. shapes())
  FS.fileExists = exists
  for _, o in ipairs(S.liveOf('TSStatic')) do o:delete() end
  roads.reset()
end
-- Custom median walls have their own collision and lifecycle, separate from decks and signs.
do
  roads.reset()
  -- (the barrier's statics only: the materials' prewarm shapes stand beside them)
  local function statics()
    local r = {}
    for _, o in pairs(S.objects) do
      if o.class == 'TSStatic' and not tostring(o.fields and o.fields.shapeName or ''):find('prewarm', 1, true) then
        r[#r + 1] = o
      end
    end
    return r
  end
  gov.allow, gov.tries = nil, 0
  car.pos = vec3(103, 105, .5)
  getPlayerVehicle = function() return car end
  files['/t/barrier.json'] = '{ chunks = {}, barrier = { shape = "/t/barrier_7_0_0.cdae", pos = { 0, 0, 0 } }, ' ..
    'colliders = { barrier = { { 99.5, 100, -.5, 100.5, 110, 1.9 } } } }'
  roads.onTile({ anchorId = 7, key = '0_0', path = '/t/barrier.json', n = 0 }, 7)
  roads.update(gov, 7)
  T.check(#statics() == 1, 'barrier beside the car loads without a wide collision hold')
  T.check(statics()[1].fields.collisionType == 'Visible Mesh Final', 'custom barrier collides')
  roads.onDrop({ anchorId = 7, key = '0_0' })
  roads.update(gov, 7)
  T.check(#statics() == 0, 'barrier deleted with its tile')
  car.pos = vec3(100, 105, .5)
  roads.onTile({ anchorId = 7, key = '0_0', path = '/t/barrier.json', n = 0 }, 7)
  roads.update(gov, 7)
  T.check(#statics() == 0, 'barrier collision held while intersecting the car')
  car.pos = vec3(103, 105, .5)
  roads.update(gov, 7)
  T.check(#statics() == 1, 'barrier released once the car is clear')
  roads.clear()
  T.check(#statics() == 0, 'clear leaves no orphaned barrier')
  getPlayerVehicle = nil
end
-- non-urgent collision rebuilds wait while the car rolls slowly (wheels trapped in the terrain by a rebuild)
do
  local d = roads.deferWhileRolling
  T.check(d(0, 0) == false, 'parked: a rebuild runs')
  T.check(d(nil, 0) == false, 'speed unknown: a rebuild runs')
  T.check(d(4, 6000) == true, 'rolling at 4 m/s: the rebuild waits')
  T.check(d(4, roads.ROLL_DEFER_S * 1000 + 1) == false, '... ROLL_DEFER_S at most')
  T.check(d(roads.FAST_MS, 6000) == false, 'at FAST_MS and above: no wait')
end
-- rebuild by deadline (NEED): a collider made within the collision radius waits until the car is within needReach of
-- what it covers (its boxes), and one rebuild then makes everything pending solid; the old rule (tile centre within
-- URGENT_S + the tile's half-diagonal) rebuilt at once
do
  roads.clear()
  gov.allow, gov.tries = nil, 0
  local every, check = roads.RELOAD_EVERY_S, roads.COLLIDE_CHECK_S
  roads.RELOAD_EVERY_S, roads.COLLIDE_CHECK_S = 1e9, 0
  local carN = { pos = vec3(110, -150, 10.5) }   -- tile 0_0's centre 278 m away, the deck's box 250 m
  function carN:getPosition() return self.pos end
  getPlayerVehicle = function() return carN end
  files['/t/nd.json'] = '{ chunks = { }, deck = { shape = "/t/deck_8_0_0.cdae", pos = { 0, 0, 0 } }, ' ..
    'colliders = { deck = { { 100, 100, 7.8, 120, 110, 12 } } } }'
  local function upd() elapsedMs = elapsedMs + 16; roads.update(gov, 8) end   -- (the reloaded module: unwrapped)
  local function settle() for _ = 1, 80 do upd() end end    -- (past URGENT_GAP_S)
  local function decks()
    local n = 0
    for _, o in ipairs(statics()) do if o.fields.shapeName == '/t/deck_8_0_0.cdae' then n = n + 1 end end
    return n
  end
  roads.NEED = false
  settle()
  roads.onTile({ anchorId = 8, key = '0_0', path = '/t/nd.json', n = 0 }, 8)
  local r0 = S.calls.reloadCollision
  upd()
  T.check(decks() == 1 and S.calls.reloadCollision == r0 + 1, 'old rule: the deck rebuilds at once (its tile within reach)')
  roads.clear()
  settle()
  roads.NEED = true
  T.check(roads.needReach(0) == roads.NEED_MIN_M + roads.NEED_PAD_M and roads.needReach(20) == 20 * roads.NEED_S +
    roads.NEED_PAD_M and roads.needReach(40) == 40 * roads.URGENT_S + roads.NEED_PAD_M, 'needReach: floor, NEED_S, URGENT_S when fast')
  roads.onTile({ anchorId = 8, key = '0_0', path = '/t/nd.json', n = 0 }, 8)
  r0 = S.calls.reloadCollision
  settle()
  T.check(decks() == 1 and S.calls.reloadCollision == r0, 'NEED: made, but no rebuild 250 m from its box')
  T.check(math.abs(roads.needDistance() - 250) < 1e-6, 'its distance: to the deck box, not the tile')
  carN.pos = vec3(110, 100 - roads.needReach(0) + 1, 10.5)
  upd()
  T.check(S.calls.reloadCollision == r0 + 1, 'the car within needReach of the box: rebuilt')
  local log = roads.reloadLog()
  T.check(log[#log].why == 'urgent' and log[#log].n == 1 and log[#log].kinds.deck == 1, 'the reload log says why and what')
  T.check(roads.needDistance() == math.huge, 'nothing pending after it')
  settle()
  T.check(S.calls.reloadCollision == r0 + 1, 'and nothing more')
  T.check(roads.onlyColliderDirt({ tile = 2, tileNear = 1 }) and not roads.onlyColliderDirt({ tile = 1, request = 1 }),
    'onlyColliderDirt: made colliders only')
  -- right after a rebuild a collider inside needReach but beyond hardReach waits for NEED_GAP_S (the same tile's next
  -- collider a frame later rides along); one within hardReach goes after URGENT_GAP_S
  files['/t/nd2.json'] = '{ chunks = { }, deck = { shape = "/t/deck_8_1_0.cdae", pos = { 0, 0, 0 } }, ' ..
    'colliders = { deck = { { 356, 100, 7.8, 376, 110, 12 } } } }'
  carN.pos = vec3(356 - roads.needReach(0) + 5, 105, 10.5)      -- inside needReach, beyond hardReach
  T.check(356 - carN.pos.x > roads.hardReach(0), '(the test spot is beyond hardReach)')
  roads.onTile({ anchorId = 8, key = '1_0', path = '/t/nd2.json', n = 0 }, 8)
  upd()
  T.check(S.calls.reloadCollision == r0 + 1, 'inside needReach right after a rebuild: waits')
  for _ = 1, math.ceil(roads.NEED_GAP_S * 1000 / 16) do upd() end
  T.check(S.calls.reloadCollision == r0 + 2, '... until NEED_GAP_S after it')
  roads.onDrop({ anchorId = 8, key = '1_0' }); upd()
  for _ = 1, 3 do upd() end
  r0 = S.calls.reloadCollision
  carN.pos = vec3(356 - roads.hardReach(0) + 5, 105, 10.5)      -- within hardReach
  roads.onTile({ anchorId = 8, key = '1_0', path = '/t/nd2.json', n = 0 }, 8)
  for _ = 1, math.ceil(roads.URGENT_GAP_S * 1000 / 16) + 1 do upd() end
  T.check(S.calls.reloadCollision >= r0 + 1 and S.calls.reloadCollision <= r0 + 2, 'within hardReach: after URGENT_GAP_S')
  roads.clear()
  roads.RELOAD_EVERY_S, roads.COLLIDE_CHECK_S = every, check
  getPlayerVehicle = nil
end
-- the road import queue on a Steam Deck (2026-11-14): each mesh class its own governor kind, due work said to the
-- governor (setDue) and reserved against the far tiles (reserve), the drawn surfaces under the car made at once
do
  T.check(roads.walkKind('road') == 'roadSurf' and roads.walkKind('walk') == 'roadSurf'
    and roads.walkKind('bldcol') == 'roadCol' and roads.walkKind('railcol2') == 'roadCol'
    and roads.walkKind('deck') == 'roadDrive' and roads.walkKind('bld') == 'roadWalk', 'each mesh class its own kind')
  roads.KIND_SPLIT = false
  T.check(roads.walkKind('road') == 'roadWalk', 'KIND_SPLIT off: one kind, as before')
  roads.KIND_SPLIT = true
  T.check(roads.dueReach(0) == roads.DUE_MIN_M and roads.dueReach(30) == 30 * roads.DUE_S, 'the due reach')
  local car = { pos = vec3(128, 128, 0.5) }
  function car:getPosition() return self.pos end
  function car:getVelocity() return vec3(20, 0, 0) end     -- (45 mph: under FAST_MS, over ORDER_MS)
  getPlayerVehicle = function() return car end
  local check = roads.COLLIDE_CHECK_S
  roads.COLLIDE_CHECK_S = 0
  -- a recording governor: denies every unit (tokens), takes due and reservations
  local g = { kinds = {}, due = 0, reserved = {} }
  function g:try(kind) self.kinds[#self.kinds + 1] = kind; return false end
  function g:charge() end
  function g:chargeMotion() end
  function g:setDue(on) if on then self.due = self.due + 1 end end
  function g:reserve(kind) self.reserved[#self.reserved + 1] = kind end
  files['/t/dq.json'] = '{ chunks = { }, road = { shape = "/t/road_9_0_0.cdae", pos = { 0, 0, 0 } }, ' ..
    'bld = { shape = "/t/bld_9_0_0.cdae", pos = { 0, 0, 0 } }, bldcol = { shape = "/t/bldcol_9_0_0.cdae", pos = { 0, 0, 0 } } }'
  files['/t/dq2.json'] = '{ chunks = { }, bldcol = { shape = "/t/bldcol_9_5_0.cdae", pos = { 0, 0, 0 } } }'
  roads.onTile({ anchorId = 9, key = '0_0', path = '/t/dq.json', n = 0 }, 9)
  roads.onTile({ anchorId = 9, key = '5_0', path = '/t/dq2.json', n = 0 }, 9)
  g.blocked = true          -- (quiet frames: no urgent surface)
  roads.update(g, 9)
  T.check(g.due == 1 and g.kinds[1] == 'roadSurf' and g.reserved[1] == 'roadSurf' and #g.kinds == 1,
    'the tile under the car is due: said once, its road tried under its own kind and reserved')
  -- 45 mph, ORDER_MS: a tile behind the car comes after one ahead
  car.pos = vec3(1300, 128, 0.5)            -- (tile 0_0's centre 1172 m behind, 5_0's 108 m ahead)
  g.kinds, g.reserved, g.due = {}, {}, 0
  roads.update(g, 9)
  T.check(g.kinds[1] == 'roadCol' and g.due == 1, 'the tile ahead first, due')
  local q = { { key = '9:0_0', what = 'bldcol' }, { key = '9:5_0', what = 'bldcol' } }
  local i, _, nearest = roads.nextWalk(q)
  T.check(i == 2 and math.abs(nearest - 108) < 1e-6, 'moving (ORDER_MS): the way ahead first, behind left out of nearest')
  -- nothing due far from the car
  car.pos = vec3(-3000, 128, 0.5)
  function car:getVelocity() return vec3(0, 0, 0) end
  g.kinds, g.reserved, g.due = {}, {}, 0
  roads.update(g, 9)
  T.check(g.due == 0 and #g.reserved == 0 and #g.kinds > 0, 'nothing within the due reach: not due, nothing reserved')
  -- the drawn road under the car: made at once (urgentWalk), but not in the quiet frames round a heavy op
  car.pos = vec3(128, 128, 0.5)
  function car:getVelocity() return vec3(20, 0, 0) end
  roads.update(g, 9)
  q = { { key = '9:5_0', what = 'bldcol' }, { key = '9:0_0', what = 'walk' }, { key = '9:0_0', what = 'road' } }
  T.check(roads.urgentWalk(q) == 3, 'urgent surfaces: the road of the tile under the car')
  T.check(roads.urgentWalk(q, true) == nil, 'not in quiet frames')
  table.remove(q, 3)
  T.check(roads.urgentWalk(q) == 2, 'then its sidewalks')
  T.check(roads.urgentWalk({ { key = '9:5_0', what = 'road' } }) == nil, 'not a tile 1 km ahead')
  car.pos = vec3(1200, 128, 0.5)            -- (tile 5_0 starts 80 m ahead: within URGENT_SURFACE_S at 20 m/s)
  roads.update(g, 9)
  T.check(roads.urgentWalk({ { key = '9:5_0', what = 'road' } }) == 1, 'the tile the car reaches within URGENT_SURFACE_S')
  roads.URGENT_SURFACES = false
  T.check(roads.urgentWalk({ { key = '9:5_0', what = 'road' } }) == nil, 'URGENT_SURFACES off: decks and tunnels only')
  roads.URGENT_SURFACES = true
  -- a forced surface is made whatever the governor says
  local made0 = 0
  for _, o in pairs(S.objects) do if o.class == 'TSStatic' then made0 = made0 + 1 end end
  car.pos = vec3(128, 128, 0.5)
  g.blocked = false
  for _ = 1, roads.URGENT_EVERY_FRAMES + 1 do roads.update(g, 9) end
  local made = 0
  for _, o in pairs(S.objects) do if o.class == 'TSStatic' then made = made + 1 end end
  T.check(made == made0 + 1, 'the road under the car made at once, the budget denied (' .. made .. ')')
  -- with the real governor: an urgent surface skips token starvation, not a used-up frame or a deep debt
  -- (governor.lua tryUrgent)
  local function count()
    local n = 0
    for _, o in pairs(S.objects) do if o.class == 'TSStatic' then n = n + 1 end end
    return n
  end
  roads.onDrop({ anchorId = 9, key = '0_0' })
  for _ = 1, 3 do roads.update(gov, 9) end
  local G = require('beamngEarth/governor')
  local gv = G.new({ clock = function() return elapsedMs end })
  local function frameWith(setup)
    gv:beginFrame(true, 30)
    setup(gv)
    roads.update(gv, 9)
  end
  roads.onTile({ anchorId = 9, key = '0_0', path = '/t/dq.json', n = 0 }, 9)
  local c0 = count()
  for _ = 1, roads.URGENT_EVERY_FRAMES + 1 do
    frameWith(function(x) x.tokens = -G.URGENT_DEBT_MS - 5 end)
  end
  T.check(count() == c0, 'urgent surface: not with the bucket deep in debt')
  frameWith(function(x) x.tokens = -2; x:noteOther(G.URGENT_ROOM_MS + 2) end)
  T.check(count() == c0, 'urgent surface: not into a frame already busy (its budget used up, tokens negative)')
  frameWith(function(x) x.tokens = -2 end)
  T.check(count() == c0 + 1, 'urgent surface: starved of tokens but the frame free: made at once')
  roads.onDrop({ anchorId = 9, key = '0_0' }); roads.onDrop({ anchorId = 9, key = '5_0' })
  roads.update(gov, 9)
  roads.COLLIDE_CHECK_S = check
  getPlayerVehicle = nil
end
-- BEHIND (2026-11-14): no colliders behind a moving car; its heading kept through a stop, dropped when it moves back
do
  local d = { x = 1, y = 0 }
  T.check(roads.behindBy({ x = 0, y = 0 }, d, -300, 0, 128) == 172 and roads.behindBy({ x = 0, y = 0 }, d, 200, 0, 128) < 0,
    'behindBy: the near edge along the heading')
  T.check(math.abs(roads.behindBy({ x = 0, y = 0 }, { x = 0.6, y = 0.8 }, -300, -400, 100) - (500 - 140)) < 1e-9,
    'behindBy: a diagonal heading takes the square\'s extent along it')
  local st = {}
  roads.behindStep(st, 0, 0, 20, 0, 250, false)
  T.check(st.dir and st.dir.x == 1, 'heading set at speed')
  roads.behindStep(st, 5, 0, 0, 0, 100000, false)
  T.check(st.dir ~= nil, 'kept through a stop')
  roads.behindStep(st, 5, 0, 0.5, 0.5, roads.BEHIND_SLOW_S * 1000, false)
  T.check(st.dir == nil, 'all round again after BEHIND_SLOW_S slow')
  roads.behindStep(st, 5, 0, 20, 0, 250, false)
  roads.behindStep(st, 5, 0, -2, 0, 250, false)
  T.check(st.dir == nil, 'dropped when the car moves back along it')
  roads.behindStep(st, 5, 0, 20, 0, 250, false)
  roads.behindStep(st, 5, 0, 1.5, 1, 250, false)
  T.check(st.dir ~= nil, 'kept turning sideways at low speed')
  roads.behindStep(st, 500, 0, 20, 0, 250, false)
  T.check(st.dir == nil, 'dropped at a jump (a teleport)')
  roads.behindStep(st, 505, 0, 20, 0, 250, false)
  roads.behindStep(st, 510, 0, 20, 0, 250, true)
  T.check(st.dir == nil, 'dropped under a drop hold')

  roads.clear()
  local function upd7() elapsedMs = elapsedMs + 16; roads.update(gov, 7) end   -- (the reloaded module: unwrapped)
  local car = { pos = vec3(128, 128, 0.5), v = vec3(20, 0, 0) }
  function car:getPosition() return self.pos end
  function car:getVelocity() return self.v end
  getPlayerVehicle = function() return car end
  local check, jump = roads.COLLIDE_CHECK_S, roads.BEHIND_JUMP_M
  roads.COLLIDE_CHECK_S, roads.BEHIND_JUMP_M = 0, 1e9      -- (the test moves the car in steps of hundreds of m)
  local function count()
    local n = 0
    for _, o in pairs(S.objects) do if o.class == 'TSStatic' then n = n + 1 end end
    return n
  end
  local c0 = count()
  files['/t/bh0.json'] = '{ chunks = { }, walk = { shape = "/t/walks_bh_0.cdae", pos = { 0, 0, 0 } } }'
  files['/t/bh1.json'] = '{ chunks = { }, walk = { shape = "/t/walks_bh_1.cdae", pos = { -256, 0, 0 } } }'
  upd7(); upd7()
  roads.onTile({ anchorId = 7, key = '0_0', path = '/t/bh0.json', n = 0 }, 7)
  roads.onTile({ anchorId = 7, key = '-1_0', path = '/t/bh1.json', n = 0 }, 7)
  upd7(); upd7()
  T.check(count() == c0 + 1, 'moving east: the tile under the car collides, the one behind it (128 m) waits')
  roads.collisionRebuilt()
  car.pos = vec3(300, 128, 0.5)
  upd7(); upd7()
  T.check(count() == c0 + 1, '44 m past the tile: kept')
  car.pos = vec3(420, 128, 0.5)
  for _ = 1, 3 do upd7() end
  T.check(count() == c0, '164 m past it: dropped')
  roads.collisionRebuilt()
  local L = roads.reloadLog()
  T.check(not (L[#L].src or {}).delete, 'its deletion no prompt rebuild (the stale collision is behind the car)')
  car.v = vec3(0, 0, 0)
  for _ = 1, 3 do upd7() end
  T.check(count() == c0, 'stopped: the heading kept, nothing made behind')
  car.v = vec3(-3, 0, 0)
  for _ = 1, 3 do upd7() end
  T.check(count() == c0 + 1, 'moving back: all round again, the tile behind made again')
  roads.BEHIND = false
  car.pos, car.v = vec3(128, 128, 0.5), vec3(20, 0, 0)
  for _ = 1, 3 do upd7() end
  T.check(count() == c0 + 2 and roads.behindDir() == nil, 'BEHIND off: colliders all round, as before')
  roads.BEHIND = true
  roads.onDrop({ anchorId = 7, key = '0_0' }); roads.onDrop({ anchorId = 7, key = '-1_0' })
  upd7()
  -- a collider queued while its tile was near, the tile behind the car by the time the governor lets it through:
  -- parked again, not made only to be dropped
  local c1 = count()
  local function walksMade() local u = roads.status().units.bldcol return u and u.n or 0 end
  files['/t/bh2.json'] = '{ chunks = { }, bldcol = { shape = "/t/bldcol_bh_2.cdae", pos = { 0, 0, 0 } } }'
  local w1 = walksMade()
  gov.allow, gov.tries = 0, 0
  car.pos, car.v = vec3(128, 128, 0.5), vec3(20, 0, 0)
  upd7()
  roads.onTile({ anchorId = 7, key = '0_0', path = '/t/bh2.json', n = 0 }, 7)
  upd7()
  car.pos = vec3(420, 128, 0.5)
  upd7()
  gov.allow, gov.tries = nil, 0
  upd7(); upd7()
  T.check(count() == c1 and walksMade() == w1 and roads.status().queued == 0, 'queued, then behind the car: parked, not made')
  car.v = vec3(-3, 0, 0)
  upd7(); upd7()
  T.check(count() == c1 + 1, '... made once the car turns back')
  roads.onDrop({ anchorId = 7, key = '0_0' })
  upd7()
  -- AHEAD_LEAD_S: with the heading, the colliders ahead made farther out (not beside the car)
  files['/t/ah1.json'] = '{ chunks = { }, bldcol = { shape = "/t/bldcol_ah_1.cdae", pos = { 512, 0, 0 } } }'
  files['/t/ah2.json'] = '{ chunks = { }, bldcol = { shape = "/t/bldcol_ah_2.cdae", pos = { 0, 512, 0 } } }'
  local c2 = count()
  car.pos, car.v = vec3(0, 128, 0.5), vec3(20, 0, 0)   -- (tile 2_0's centre 640 m ahead, 0_2's 528 m off at 76 deg)
  roads.onTile({ anchorId = 7, key = '2_0', path = '/t/ah1.json', n = 0 }, 7)
  roads.onTile({ anchorId = 7, key = '0_2', path = '/t/ah2.json', n = 0 }, 7)
  for _ = 1, 3 do upd7() end
  T.check(count() == c2, 'AHEAD_LEAD_S off: neither')
  roads.AHEAD_LEAD_S = 30
  for _ = 1, 3 do upd7() end
  T.check(count() == c2 + 1, 'AHEAD_LEAD_S: the tile 640 m ahead collides, the one beside waits')
  roads.AHEAD_LEAD_S = 0
  for _, k in ipairs({ '2_0', '0_2' }) do roads.onDrop({ anchorId = 7, key = k }) end
  upd7()
  -- another module's colliders: urgent with a distance within needReach, else the throttled slot
  roads.collisionRebuilt()
  local r0 = S.calls.reloadCollision
  local every = roads.RELOAD_EVERY_S
  roads.RELOAD_EVERY_S = 1e9
  for _ = 1, 80 do upd7() end       -- (past URGENT_GAP_S)
  car.pos, car.v = vec3(128, 128, 0.5), vec3(20, 0, 0)
  upd7()
  roads.requestCollision({ 628, 100, 0, 640, 140, 0 })        -- (500 m ahead)
  upd7()
  T.check(S.calls.reloadCollision == r0, 'trees made 500 m off: no prompt rebuild')
  roads.requestCollision({ 148, 100, 0, 160, 140, 0 })        -- (20 m ahead)
  upd7()
  T.check(S.calls.reloadCollision == r0 + 1, 'trees made 20 m off (the car turned back): rebuilt at once')
  -- within URGENT_GAP_S of that rebuild no distance is measured, after it they are
  do
    local real, asked = roads.urgentColliders, 0
    roads.urgentColliders = function() asked = asked + 1; return real() end
    roads.requestCollision({ 628, 100, 0, 640, 140, 0 })
    for _ = 1, 10 do upd7() end
    T.check(asked == 0, 'just rebuilt: no collider\'s distance asked for: ' .. asked)
    for _ = 1, 80 do upd7() end
    T.check(asked > 0 and S.calls.reloadCollision == r0 + 1, '... past URGENT_GAP_S they are, the far trees not due')
    roads.urgentColliders = real
    roads.collisionRebuilt()
  end
  -- made 150 m ahead (beyond needReach): no rebuild; due as the car drives up to them, nothing asked again
  for _ = 1, 80 do upd7() end
  r0 = S.calls.reloadCollision
  roads.requestCollision({ 278, 100, 0, 290, 140, 0 })
  upd7()
  T.check(S.calls.reloadCollision == r0, 'trees made 150 m ahead: not yet')
  car.pos = vec3(240, 128, 0.5)
  upd7()
  T.check(S.calls.reloadCollision == r0 + 1, '... rebuilt once the car is within hardReach of them')
  -- another player's car (a focus with trees) about to reach trees made again behind the active car: due for it too
  for _ = 1, 80 do upd7() end
  r0 = S.calls.reloadCollision
  car.pos = vec3(3000, 128, 0.5)
  upd7()
  roads.requestCollision({ 148, 100, 0, 160, 140, 0 })
  upd7()
  T.check(S.calls.reloadCollision == r0, 'trees 2.8 km behind the active car: not due for it')
  roads.setFoci({ { x = 128, y = 128, r = 320, trees = true, kind = 'player' } })
  upd7()
  T.check(S.calls.reloadCollision == r0 + 1, '... but due for the other player\'s car 20 m from them')
  roads.setFoci({ { x = 128, y = 128, r = 80, trees = false, kind = 'traffic' } })
  roads.requestCollision({ 148, 100, 0, 160, 140, 0 })
  for _ = 1, 80 do upd7() end
  T.check(S.calls.reloadCollision == r0 + 1, 'traffic: not (no solid trees round it, its rebuilds as before)')
  -- a road collider made again for an AI traffic car (its island) far behind the active car: due within hardReach of it
  roads.collisionRebuilt()
  r0 = S.calls.reloadCollision
  roads.setFoci({ { x = 128 + 182 + 100, y = 128, r = 400, trees = false, kind = 'traffic' } })
  roads.onTile({ anchorId = 7, key = '0_0', path = '/t/bh2.json', n = 0 }, 7)
  for _ = 1, 80 do upd7() end
  T.check(S.calls.reloadCollision == r0, 'made for traffic 100 m off it: not yet (' .. S.calls.reloadCollision - r0 .. ')')
  roads.setFoci({ { x = 128 + 182 + 20, y = 128, r = 400, trees = false, kind = 'traffic' } })
  upd7()
  T.check(S.calls.reloadCollision == r0 + 1, '... rebuilt with the traffic car 20 m from it')
  roads.onDrop({ anchorId = 7, key = '0_0' })
  upd7()
  roads.setFoci({})
  T.check(not roads.extDue(nil, 20, 1e6) and not roads.extDue(roads.needReach(20) + 1, 20, 1e6)
    and roads.extDue(roads.hardReach(20), 20, 0) and not roads.extDue(roads.hardReach(20) + 1, 20, 0)
    and roads.extDue(roads.hardReach(20) + 1, 20, roads.NEED_GAP_S * 1000), 'extDue: the NEED rule of the roads\' colliders')
  -- late points (trees.lua REACH: items made solid far ahead; by LATE_CELL_M cell): due only once the car is within
  -- hardReach of one, and gone with any rebuild before that
  T.check(not roads.lateDue(nil, 20) and roads.lateDue(roads.hardReach(20), 20) and not roads.lateDue(roads.hardReach(20) + 1, 20),
    'lateDue: within hardReach')
  for _ = 1, 80 do upd7() end
  r0 = S.calls.reloadCollision
  car.pos, car.v = vec3(128, 128, 0.5), vec3(20, 0, 0)
  upd7()
  roads.requestLate({ 280, 120, 285, 130 })                     -- (150 m ahead)
  for _ = 1, 80 do upd7() end
  T.check(S.calls.reloadCollision == r0, 'late points 150 m ahead: not yet')
  car.pos = vec3(218, 128, 0.5)                                 -- (60 m: within needReach, beyond hardReach)
  for _ = 1, 80 do upd7() end
  T.check(S.calls.reloadCollision == r0, 'late points 60 m ahead: still not (a NEED box would be due)')
  car.pos = vec3(240, 128, 0.5)                                 -- (38 m)
  upd7()
  T.check(S.calls.reloadCollision == r0 + 1, '... rebuilt once the car is within hardReach of it')
  for _ = 1, 80 do upd7() end
  T.check(S.calls.reloadCollision == r0 + 1, '... once: the rebuild took the late points with it')
  roads.requestLate({ 280, 120 })
  roads.collisionRebuilt()                                      -- (another rebuild first: the terrain commit's)
  for _ = 1, 80 do upd7() end
  T.check(S.calls.reloadCollision == r0 + 1, 'late points made solid by another rebuild: none of their own')
  T.check(roads.onlyLateDirt({ requestLate = 2 }) and not roads.onlyLateDirt({ requestLate = 1, request = 1 })
    and not roads.onlyLateDirt({}), 'onlyLateDirt')
  -- only late points since the last rebuild, the car standing: no RELOAD_EVERY_S rebuild for them (each is due by its
  -- own distance); a bare request with them: the timer as before
  roads.RELOAD_EVERY_S = 0
  car.v = vec3(0, 0, 0)
  for _ = 1, 80 do upd7() end
  r0 = S.calls.reloadCollision
  roads.requestLate({ 500, 120 })                               -- (260 m off)
  for _ = 1, 80 do upd7() end
  T.check(S.calls.reloadCollision == r0, 'late points only: no timed rebuild')
  roads.requestCollision()
  for _ = 1, 80 do upd7() end
  T.check(S.calls.reloadCollision == r0 + 1, 'with a bare request: the timed rebuild')
  roads.RELOAD_EVERY_S = 1e9
  roads.RELOAD_EVERY_S = every
  roads.COLLIDE_CHECK_S, roads.BEHIND_JUMP_M = check, jump
  getPlayerVehicle = nil
end
roads.clear()
roads.setEnabled(true)
require('beamngEarth/clifftalus').enabled = true
local cliffTile0 = {chunks={}, cliff={shape='/t/cliff.cdae',pos={0,0,0}}, cliffCol1={shape='/t/cliff_col.cdae',pos={0,0,0}}}
-- cliffs off (hello without them, the default): cliff parts are not in the tile loops; nothing of them is imported
T.check(not roads._cliffsOn, 'cliffs off until hello says on')
T.check(roads.onTile({anchorId=7,key='0_0',data=cliffTile0,n=0},7), 'a tile with cliff parts is accepted with cliffs off')
for _=1,12 do roads.update(gov,7,{x=0,y=0,z=0}) end
do
  local n = 0
  for _,o in pairs(S.objects) do
    if o.fields and o.fields.shapeName and tostring(o.fields.shapeName):find('/t/cliff',1,true) then n = n + 1 end
  end
  T.check(n == 0, 'cliffs off: no cliff part imported')
end
roads.onDrop({anchorId=7,key='0_0'})
for _=1,12 do roads.update(gov,7,{x=0,y=0,z=0}) end
roads.configureCliffs({available=true, natural=true, roadCuts=true})
local cliffTile = {chunks={}, cliff={shape='/t/cliff.cdae',pos={0,0,0}},
  cliff2={shape='/t/cliff2.cdae',pos={0,0,0}},
  cliffCol1={shape='/t/cliff_col.cdae',pos={0,0,0}},
  cliffStrip1={shape='/t/cliff_strip.cdae',pos={0,0,0}}}
require('beamngEarth/cliffcontact').ready = true -- private cache prepared at hello
T.check(roads.onTile({anchorId=7,key='0_0',data=cliffTile,n=0},7), 'accept streamed cliff parts')
T.check(not roads.cliffPiecesReady('0_0',7), 'rocks wait before cliff imports')
gov.allow=nil
for _=1,12 do roads.update(gov,7,{x=0,y=0,z=0}) end
T.check(roads.cliffPiecesReady('0_0',7), 'rocks may load after all cliff pieces exist')
local function cliffObjects()
  local count=0
  for _,o in pairs(S.objects) do
    if o.fields and o.fields.shapeName and tostring(o.fields.shapeName):find('/t/cliff',1,true) then count=count+1 end
  end
  return count
end
T.check(cliffObjects()==4, 'cliff faces, collision and contact strip are imported')
for _,o in pairs(S.objects) do
  local path=o.fields and o.fields.shapeName
  if path and tostring(path):find('/t/cliff',1,true) then
    T.check(o.fields.collisionType == (path == '/t/cliff_col.cdae' and 'Collision Mesh' or 'None'), 'only the cliff collision proxy collides')
  end
end
roads.onDrop({anchorId=7,key='0_0'})
for _=1,12 do roads.update(gov,7,{x=0,y=0,z=0}) end
T.check(not roads.cliffPiecesReady('0_0',7) and cliffObjects()==0, 'tile removal removes all cliff parts')
require('beamngEarth/cliffcontact').ready = false
roads.onTile({anchorId=7,key='0_0',data=cliffTile,n=0},7)
for _=1,12 do roads.update(gov,7,{x=0,y=0,z=0}) end
T.check(cliffObjects()==3 and roads.cliffPiecesReady('0_0',7), 'missing private stock skips contacts but keeps cliff faces')
roads.onDrop({anchorId=7,key='0_0'})
for _=1,12 do roads.update(gov,7,{x=0,y=0,z=0}) end
roads.configureCliffs({available=true, natural=false, roadCuts=false})
T.check(not roads._cliffsOn and #roads.CONTENT_WHATS == #roads._cliffBase.content and #roads.SKIN_WHATS == #roads._cliffBase.skin,
  'cliffs off again: the lists are the ones without cliffs')
require('beamngEarth/clifftalus').enabled = false
-- mod compatibility (2026-11-27): the buildings' TSStatics in a SimGroup named Buildings as the stock maps' (made by us;
-- another mod's object of that name left alone), add-ons told of the drawn content made and deleted and of colliders
-- put in effect (api._contentChanged: kind and box), the loaded buildings' boxes read round a point
do
  roads.reset()
  local gpv0 = getPlayerVehicle
  local still = { pos = vec3(200, 200, 0.5) }     -- (a car at rest beside the tile: its colliders made, rebuilt at once)
  function still:getPosition() return self.pos end
  function still:getVelocity() return vec3(0, 0, 0) end
  getPlayerVehicle = function() return still end
  local function frames(n)     -- (the reloaded module's update has no frame clock of its own: the test's)
    for _ = 1, n do elapsedMs = elapsedMs + 16; roads.update(gov, 3) end
  end
  local notes = {}
  beamngEarth_api = { _contentChanged = function(kind, b) notes[#notes + 1] = { kind, b } end }
  local function noted(kind)
    local n = 0
    for _, x in ipairs(notes) do if x[1] == kind then n = n + 1 end end
    return n
  end
  S.BOX_TOP = 20
  roads.RELOAD_EVERY_S = 0
  files['/t/bg.json'] = '{ chunks = { }, bld = { shape = "/t/bld_3_1_1.cdae", pos = { 256, 256, 0 } }, ' ..
    'walk = { shape = "/t/walks_3_1_1.cdae", pos = { 256, 256, 0 } }, ' ..
    'colliders = { bld = { { 260, 270, 4.4, 280, 290, 26 }, { 400, 300, 9.4, 410, 330, 30 } } } }'
  roads.onTile({ anchorId = 3, key = '1_1', path = '/t/bg.json', n = 0 }, 3)
  frames(6)
  local g = scenetree.findObject(roads.BUILDINGS_GROUP)
  T.check(roads.BUILDINGS_GROUP == 'Buildings' and g and g.class == 'SimGroup' and g.canSave == false
    and g.fields.bngEarth == '1', 'the Buildings group, ours, not saved')
  local inG = {}
  for _, c in ipairs(g.children or {}) do inG[c.fields.shapeName] = true end
  T.check(inG['/t/bld_3_1_1.cdae'] and not inG['/t/walks_3_1_1.cdae'], 'the building in it, the sidewalk not')
  T.check(noted('buildings') == 1 and noted('roads') == 1 and notes[1][2] and notes[1][2][1] == 256,
    'content: the building and the sidewalk heard, with their boxes')
  T.check(noted('collision') >= 1, 'content: their colliders heard at the rebuild')
  local near = roads.buildingBoxesNear(270, 280, 10)
  T.check(#near == 1 and near[1].x == 270 and near[1].y == 280 and math.abs(near[1].z - 5.0) < 1e-9
    and near[1].top == 20 and near[1].sizeX == 20 and near[1].sizeY == 20 and near[1].dist == 0,
    'buildingBoxesNear: the box round the point, its ground and roof (less the collider pads)')
  T.check(#roads.buildingBoxesNear(270, 280, 500) == 2 and #roads.buildingBoxesNear(-3000, 0, 10) == 0,
    'buildingBoxesNear: within the radius only')
  local far = roads.buildingBoxesNear(270, 280, 200)
  T.check(#far == 2 and math.abs(far[2].dist - math.sqrt(130 * 130 + 20 * 20)) < 1e-9, 'buildingBoxesNear: dist to the box')
  local n0 = #notes
  roads.onDrop({ anchorId = 3, key = '1_1' })
  frames(6)
  T.check(noted('buildings') == 2 and noted('roads') == 2 and #notes > n0, 'content: their deletion heard too')
  T.check(#roads.buildingBoxesNear(270, 280, 10) == 0, 'buildingBoxesNear: none once the tile went')
  -- a Lua reload: the Buildings group's objects swept with the roads'
  roads.onTile({ anchorId = 3, key = '1_1', path = '/t/bg.json', n = 0 }, 3)
  frames(6)
  T.check(g:getCount() == 1 and roads.sweep() >= 2 and g:getCount() == 0, 'sweep: the Buildings group emptied too')
  roads.reset()
  -- someone else's object named Buildings: ours go to our own group
  S.objects[g.id] = nil
  local theirs = createObject('SimGroup')
  theirs:registerObject('Buildings')
  roads.onTile({ anchorId = 3, key = '1_1', path = '/t/bg.json', n = 0 }, 3)
  frames(6)
  T.check(theirs.children == nil and roads.sweep() >= 1, 'another mod\'s Buildings group: left alone')
  T.check(not roads.GROUP:lower():find('bounce') and not roads.BUILDINGS_GROUP:lower():find('bounce'),
    'no group of ours named with "bounce" (scene-light scanners skip those)')
  S.objects[theirs.id] = nil
  roads.reset()
  beamngEarth_api = nil
  S.BOX_TOP = nil
  getPlayerVehicle = gpv0
end

-- equivalence (PR #1630 merge): the once-a-frame selection (selBuild / selPeek / selPop / selDue, and the pure
-- _selOrder) pops exactly what repeated per-pop selection pops - same entry, same index, same full-precision key,
-- same DUE answer before every pop - on random queues (fixed seed) of roads, sidewalks, decks, deck pieces,
-- tunnels, wires and render-only parts over several tiles, with and without viewAt and orderDir. The reference is
-- dev's per-pop nextWalk loop as it was before the merge (inline key, adjacent-tile cost memo), copied here.
do
  local function upv(fn, name)
    for i = 1, 200 do
      local n, v = debug.getupvalue(fn, i)
      if not n then return nil end
      if n == name then return v, i end
    end
  end
  local tilesT = upv(roads.onTile, 'tiles')
  local wek = upv(roads.nextWalk, 'walkEntryKey')
  local _, dirIdx = upv(roads.nextWalk, 'orderDir')
  local _, viewIdx = upv(wek, 'viewAt')
  local lastSpeed = upv(roads._selBuild, 'lastSpeed')
  T.check(tilesT and wek and dirIdx and viewIdx and lastSpeed, 'equivalence setup: tiles, orderDir, viewAt reached')
  local M = roads
  -- (the reference: dev e8d79b8cc's walkCentre and nextWalk body, parameterised)
  local function refCentre(t, what)
    local boxes = M.DECK_PIECE_SET[what] and t.colliders and t.colliders[what]
    local b = boxes and boxes[1]
    if not b then return t.cx, t.cy end
    local x, y = (b[1]+b[4])*0.5, (b[2]+b[5])*0.5
    local pp = t.pls and t.pls[what]
    if pp then return pp.xf:apply(x, y, (b[3]+b[6])*0.5) end
    return x, y
  end
  local function refNextWalk(q, p, dir, viewAt, tiles)
    if #q == 0 then return 1 end
    local best, bestKey, nearest = 1, math.huge, nil
    local previousKey, t, tileCost, tileBehind, cameraCost
    for i, e in ipairs(q) do
      if e.key ~= previousKey then
        previousKey, t = e.key, tiles[e.key]
        tileCost, tileBehind, cameraCost = nil, nil, nil
      end
      local deckPiece = M.DECK_PIECE_SET[e.what]
      local k, behind = tileCost, tileBehind
      if deckPiece or k == nil then
        k, behind = 1e9, false
        if t and t.cx then
          local cx, cy = refCentre(t, e.what)
          local dx, dy = cx - p.x, cy - p.y
          if dir then
            local along = dx * dir.x + dy * dir.y
            if along < -M.TILE_M / 2 then
              k, behind = math.sqrt(dx * dx + dy * dy) * 3 + M.LEAD_MAX_M, true
            else
              local side = math.abs(dx * dir.y - dy * dir.x)
              if deckPiece then k = math.sqrt(dx * dx + dy * dy) + (M.SIDE_PENALTY - 1) * side
              else k = math.max(0, along) + M.SIDE_PENALTY * math.max(0, side - M.TILE_M / 2) end
            end
          else k = math.sqrt(dx * dx + dy * dy) end
        end
        if not deckPiece then tileCost, tileBehind = k, behind end
      end
      local drawn = e.renderOnly or e.what == 'wire'
      if viewAt and drawn and t and t.cx then
        if cameraCost == nil then
          local vx, vy = t.cx - viewAt.x, t.cy - viewAt.y
          cameraCost = math.sqrt(vx * vx + vy * vy)
        end
        if cameraCost < k then k, behind = cameraCost, false end
      end
      if not behind and (not nearest or k < nearest) then nearest = k end
      if drawn and e.what ~= 'deck' and not (M.SURFACE_FIRST and (e.what == 'road' or e.what == 'walk')) then
        k = k + (M.RENDER_AFTER_M or 1e6)
      end
      if deckPiece then
        k = k - M.DRIVE_FIRST_M
      elseif not e.renderOnly and (e.what == 'deck' or e.what == 'tunnel') then
        k = math.max(0, k - M.DRIVE_FIRST_M)
      end
      if k < bestKey then best, bestKey = i, k end
    end
    return best, bestKey, nearest
  end

  local seed = 20261213
  local function rnd(n)          -- (Park-Miller: exact in doubles, the same on every platform)
    seed = seed * 16807 % 2147483647
    return seed % n + 1
  end
  local pos = vec3(0, 0, 0.5)
  local eqCar = {}
  function eqCar:getPosition() return pos end
  local gpv0 = getPlayerVehicle
  getPlayerVehicle = function() return eqCar end
  local surface0 = roads.SURFACE_FIRST
  local whats = { 'road', 'walk', 'walkcol', 'bld', 'bldcol', 'deck', 'tunnel', 'wire', 'signs',
    M.DECK_PIECES[1], M.DECK_PIECES[2], M.DECK_PIECES[3] }
  local dirs = { false, { x = 1, y = 0 }, { x = 0.6, y = -0.8 }, { x = -0.28, y = 0.96 } }
  local views = { false, { x = 0, y = 0 }, { x = 700, y = -300 } }
  local fails, pops, trials, dueFlips, recorded = 0, 0, 0, 0, 0
  local firstFail
  for trial = 1, 240 do
    trials = trial
    local dir = dirs[(trial - 1) % #dirs + 1] or nil
    local view = views[math.floor((trial - 1) / #dirs) % #views + 1] or nil
    roads.SURFACE_FIRST = trial % 2 == 0
    pos = vec3((rnd(9) - 5) * 64, (rnd(9) - 5) * 64, 0.5)
    -- tiles on a coarse grid (exact distance ties), one without a centre, one key with no tile at all
    local tkeys = {}
    for j = 1, 6 do
      local key = 'eq' .. trial .. ':' .. j
      tkeys[j] = key
      local t = { cx = (rnd(7) - 4) * 256, cy = (rnd(7) - 4) * 256, colliders = {}, pls = {} }
      if j == 5 then t.cx, t.cy = nil, nil end
      for d = 1, 3 do
        local w = M.DECK_PIECES[d]
        if rnd(3) > 1 then
          local x, y = t.cx and (t.cx + (rnd(5) - 3) * 40) or 0, t.cy and (t.cy + (rnd(5) - 3) * 40) or 0
          t.colliders[w] = { { x - 10, y - 10, 0, x + 10, y + 10, 4 } }
          if rnd(2) == 1 then
            local ox, oy = (rnd(5) - 3) * 16, (rnd(5) - 3) * 16
            t.pls[w] = { xf = { apply = function(_, a, b) return a + ox, b + oy end } }
          end
        end
      end
      if j ~= 6 then tilesT[key] = t end
    end
    -- the queue: runs of one tile's parts (the memo's case) and scattered ones
    local q, n = {}, rnd(60) + 4
    while #q < n do
      local key = tkeys[rnd(#tkeys)]
      for _ = 1, rnd(4) do
        local w = whats[rnd(#whats)]
        local ro = (w == 'bld' or w == 'signs' or ((w == 'road' or w == 'walk' or w == 'deck') and rnd(3) == 1)) or nil
        q[#q + 1] = { key = key, what = w, renderOnly = ro, id = #q + 1 }
      end
    end
    debug.setupvalue(roads.nextWalk, dirIdx, dir)
    debug.setupvalue(wek, viewIdx, view)
    local dueReach = M.dueReach(lastSpeed)
    -- the reference pops, and the module's per-pop nextWalk, on copies
    local refQ, nwQ, ref = {}, {}, {}
    for i, e in ipairs(q) do refQ[i], nwQ[i] = e, e end
    local p = pos
    while #refQ > 0 do
      local i, k, nearest = refNextWalk(refQ, p, dir, view, tilesT)
      local i2, k2, nearest2 = roads.nextWalk(nwQ)
      if i ~= i2 or k ~= k2 or nearest ~= nearest2 then
        fails = fails + 1
        firstFail = firstFail or ('nextWalk trial ' .. trial .. ' pop ' .. #ref + 1)
      end
      ref[#ref + 1] = { e = refQ[i], i = i, k = k, due = nearest ~= nil and nearest <= dueReach, nearest = nearest }
      table.remove(refQ, i)
      table.remove(nwQ, i2)
    end
    -- the pure order
    local ord, nearest0, keys0 = roads._selOrder(q)
    if nearest0 ~= ref[1].nearest then fails = fails + 1; firstFail = firstFail or ('_selOrder nearest trial ' .. trial) end
    for j, r in ipairs(ref) do
      if ord[j] ~= r.e or keys0[j] ~= r.k then
        fails = fails + 1
        firstFail = firstFail or ('_selOrder trial ' .. trial .. ' pop ' .. j)
        break
      end
    end
    -- the walk loop's selection over walkQ itself
    local wq = upv(roads._selBuild, 'walkQ')
    local saved = {}
    for i, e in ipairs(wq) do saved[i] = e end
    for i = #wq, 1, -1 do wq[i] = nil end
    for i, e in ipairs(q) do wq[i] = e end
    -- (half the trials build from the keys the walk loop's scan recorded - nextWalk(walkQ, true), as M.update
    -- does for a frame's second pick - the other half rank the queue in selBuild)
    local built
    if trial % 2 == 0 then
      local i0, k0, n0 = roads.nextWalk(wq, true)
      if i0 ~= ref[1].i or k0 ~= ref[1].k or n0 ~= ref[1].nearest or upv(roads._selBuild, 'selRecN') ~= #q then
        fails = fails + 1
        firstFail = firstFail or ('recording scan trial ' .. trial)
      end
      built = roads._selBuild(true)
      recorded = recorded + 1
    else
      built = roads._selBuild()
    end
    if not built then fails = fails + 1; firstFail = firstFail or ('not built trial ' .. trial) end
    local live = {}
    for i, e in ipairs(q) do live[i] = e end
    for j, r in ipairs(ref) do
      local due = roads._selDue()
      local idx, k = roads._selPeek()
      local e = roads._selPop()
      pops = pops + 1
      if j > 1 and due ~= ref[j - 1].due then dueFlips = dueFlips + 1 end
      table.remove(live, r.i)
      local sameQ = #wq == #live
      for x = 1, #live do if wq[x] ~= live[x] then sameQ = false end end
      if e ~= r.e or idx ~= r.i or k ~= r.k or due ~= r.due or not sameQ then
        fails = fails + 1
        firstFail = firstFail or ('selection trial ' .. trial .. ' pop ' .. j)
        break
      end
    end
    if roads._selPeek() ~= nil or #wq ~= 0 then fails = fails + 1; firstFail = firstFail or ('drained trial ' .. trial) end
    roads._selClear()
    for i, e in ipairs(saved) do wq[i] = e end
    for _, e in ipairs(q) do e.due = nil end
    for _, key in ipairs(tkeys) do tilesT[key] = nil end
  end
  debug.setupvalue(roads.nextWalk, dirIdx, nil)
  debug.setupvalue(wek, viewIdx, nil)
  roads.SURFACE_FIRST = surface0
  getPlayerVehicle = gpv0
  T.check(fails == 0, 'equivalence: the selection pops as repeated dev-style nextWalk does (' .. trials .. ' queues, '
    .. pops .. ' pops' .. (firstFail and ('; first mismatch: ' .. firstFail) or '') .. ')')
  T.check(pops > 3000 and dueFlips > 0 and recorded >= 100, 'equivalence: the random queues are large and exercise '
    .. 'the DUE change and the recorded keys (' .. pops .. ' pops, ' .. dueFlips .. ' due changes, ' .. recorded
    .. ' built from a recording scan)')
  -- walkQ changed under a live selection (no built-in path does this; a guard): the peek gives nothing rather
  -- than a wrong index, and the walk loop falls back to the per-pop scan
  do
    local wq = upv(roads._selBuild, 'walkQ')
    local saved = {}
    for i, e in ipairs(wq) do saved[i] = e end
    for i = #wq, 1, -1 do wq[i] = nil end
    tilesT['g:1'] = { cx = 10, cy = 0 }
    for i = 1, 20 do wq[i] = { key = 'g:1', what = 'road' } end
    getPlayerVehicle = function() return eqCar end
    pos = vec3(0, 0, 0.5)
    local built = roads._selBuild()
    local i1 = roads._selPeek()
    table.insert(wq, 1, { key = 'g:1', what = 'road' })
    local i2 = roads._selPeek()
    T.check(built and i1 == 1 and i2 == nil and roads._selPop() == nil and #wq == 21,
      'a walkQ changed under the selection: no peek, no pop')
    roads._selClear()
    getPlayerVehicle = gpv0
    tilesT['g:1'] = nil
    for i = #wq, 1, -1 do wq[i] = nil end
    for i, e in ipairs(saved) do wq[i] = e end
  end
end

T.done('test_roads')
