-- luajit mod/tests/test_trafficstyles_staletrees.lua  (traffic driver styles: which removed trees hurry a rebuild)
-- trafficstyles.lua's own staleScan in a small stubbed world: the player at the origin, heading +x; a road along y = 0.
local here = (((arg and arg[0]) or ''):match('^(.*)[/\\]') or '.')
package.path = here .. '/?.lua;' .. here .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. package.path
dofile(here .. '/stubs.lua')

local passed, failed = 0, 0
local function check(name, ok, info)
  if ok then passed = passed + 1 else failed = failed + 1 print('FAIL ' .. name .. (info and (': ' .. tostring(info)) or '')) end
end
if not vec3 then function vec3(x, y, z) return { x = x, y = y, z = z } end end

local LOGS, VEH, TILES, BOXES, asked, rebuilds, now
function log(level, _, msg) LOGS[#LOGS + 1] = level .. ' ' .. tostring(msg) end
local function countObjects() return #VEH end
be = { getPlayerVehicleID = function() return 1 end, getObjectCount = countObjects, getObject = function(_, i) return VEH[i + 1] end }
local function veh(id, x, y, vx, vy)
  local o = { x = x, y = y, vx = vx, vy = vy, active = true }
  function o:getId() return id end
  function o:getID() return id end
  function o:getActive() return o.active end
  function o:getPosition() return vec3(o.x, o.y, 0) end
  function o:getVelocity() return vec3(o.vx, o.vy, 0) end
  VEH[#VEH + 1] = o
  return o
end
local function closestRoad(p) return 'a', 'b', math.abs(p.y) end
map = { objects = {}, findClosestRoad = closestRoad,
  getMap = function() return { nodes = { a = { pos = vec3(-9e4, 0, 0), radius = 5 }, b = { pos = vec3(9e4, 0, 0), radius = 5 } } } end }
local roads = { RELOAD_EVERY_S = 6, reloads = function() return rebuilds end }
local function deferWhileRolling(v, ms) return v and v >= 0.1 and v < 25 and ms < 30000 or false end
roads.deferWhileRolling = deferWhileRolling
function roads.requestCollision(box) asked = asked + 1 if box then BOXES[#BOXES + 1] = box end end
package.loaded['beamngEarth/roads'] = roads
package.loaded['beamngEarth/trees'] = { debugTiles = function() return TILES end, NO_COLLIDE = {}, FAR_ONLY = {} }

local function item(x, y) return { getPosition = function() return vec3(x, y, 0) end } end
local function tree(i, x, y)
  TILES.t = TILES.t or { made = {}, solid = {}, half = 128 }
  TILES.t.made[i], TILES.t.solid[i] = item(x, y), true
end
local function gone(i) TILES.t.made[i], TILES.t.solid[i] = nil, nil end
local function madeSoft(i)                  -- as trees.lua takes the collision off: removed and made again
  local p = TILES.t.made[i]:getPosition()
  TILES.t.made[i], TILES.t.solid[i] = item(p.x, p.y), nil
end

local M = require('beamngEarth/trafficstyles')
local A = require('beamngEarth/trafficstyles/staleahead')
local function upvalue(f, name, set)
  for i = 1, 60 do
    local n, v = debug.getupvalue(f, i)
    if not n then return nil end
    if n == name then
      if set ~= nil then debug.setupvalue(f, i, set) end
      return v
    end
  end
end
local function scan(times)
  for _ = 1, times or 1 do
    now = now + 0.5
    upvalue(M._staleScan, 'clock', now)
    M._staleScan(vec3(VEH[1].x, VEH[1].y, 0))
  end
end
local function hurried() return upvalue(M._staleScan, 'stale').pending and roads.RELOAD_EVERY_S == 1 end
local clock0 = 0
local function world(speed)
  if M._staleRestore then M._staleRestore() end
  upvalue(M._staleScan, 'stale').aheadOff = nil
  clock0 = clock0 + 1000
  LOGS, VEH, TILES, BOXES, asked, rebuilds, now = {}, {}, {}, {}, 0, 0, clock0
  roads.RELOAD_EVERY_S, roads.deferWhileRolling = 6, deferWhileRolling
  map.findClosestRoad, be.getObjectCount = closestRoad, countObjects
  veh(1, 0, 0, speed or 30, 0)
end

-- which vehicle meets what
local player, car = { x = 0, y = 0, vx = 30, vy = 0, player = true }, { x = 0, y = 0, vx = 20, vy = 0 }
local stands, playerStands = { x = 0, y = 0, vx = 0, vy = 0 }, { x = 0, y = 0, vx = 0, vy = 0, player = true }
for _, c in ipairs({ { 'ahead', player, 150, 5, true }, { 'more than 6 s ahead', player, 190, 0, false }, { 'behind', player, -25, 5, false },
    { 'close behind', player, -10, 0, true }, { 'far to the side', player, 50, 60, false }, { 'in a bend', player, 100, 65, true },
    { 'a car', car, 110, 8, true }, { 'a car, behind it', car, -40, 0, false }, { 'a standing car', stands, 5, 0, false },
    { 'the player standing, near', playerStands, 5, 0, true }, { 'the player standing, 30 m', playerStands, 30, 0, true },
    { 'the player standing, too far', playerStands, 410, 0, false },
    { 'a slow car looks 60 m ahead', { x = 0, y = 0, vx = 0, vy = -3 }, 0, -55, true },
    { '400 m at most', { x = 0, y = 0, vx = 90, vy = 0 }, 410, 0, false } }) do
  check('meets: ' .. c[1], A.meets(c[2], c[3], c[4]) == c[5])
end

world() tree(1, 150, 6) scan(2) gone(1) scan()
check('gone ahead of the player: hurried', hurried())
scan() check('never with a box: the wait while slowly rolling stays', asked > 0 and #BOXES == 0 and roads.deferWhileRolling(4, 1100) == true)
rebuilds = 1 scan()
check('after the rebuild the usual pace is back', not hurried() and roads.RELOAD_EVERY_S == 6)
local before = asked
scan(2) check('and nothing more is asked', asked == before)

world() tree(1, -60, 7) scan(2) gone(1) scan(2)
check('gone behind the player, nobody near: not hurried', asked == 0 and not hurried())
veh(2, -170, 0, 20, 0) scan()
check('a vehicle comes toward it: hurried at the next look', hurried())
world() tree(1, -60, 7) scan(2) gone(1) scan() rebuilds = 1 veh(2, -170, 0, 20, 0) scan(2)
check('a rebuild in between has taken it away', asked == 0)

world() veh(2, -120, 0, 20, 0) tree(1, -60, 40) scan(2) gone(1) scan()
check('a car, and a tree 40 m off the road: not hurried', asked == 0)
world() veh(2, -120, 0, 20, 0) tree(1, -60, 12) scan(2) gone(1) scan()
check('a car, and a tree beside the road: hurried', hurried())
world() tree(1, 90, 40) scan(2) gone(1) scan()
check('the player may be off the road: hurried', hurried())
world() veh(2, -120, 0, 20, 0).active = false tree(1, -60, 5) scan(2) gone(1) scan()
check('an inactive vehicle: not hurried', asked == 0)

world() veh(2, -120, 0, 20, 0) tree(1, -60, 7) scan(2) madeSoft(1) scan(2)
check('made again without collision, still drawn: not hurried', asked == 0)
gone(1) scan() check('then not drawn any more: hurried', hurried())
world() veh(2, -120, 0, 20, 0) tree(1, -60, 7) scan(2) madeSoft(1) TILES.t.moved = {} scan()
check('a moved tile does not stand where it is drawn: hurried', hurried())

-- what cannot be told counts
world() TILES.t = { made = { {} }, solid = { true }, half = 128 } scan(2) gone(1) scan()
check('no position known: hurried', hurried())
-- a jump
world() tree(1, -60, 7) scan(2) VEH[1].x = 200 scan(20) madeSoft(1) scan(2)
check('a teleport, then a passed tree that is still drawn: not hurried', asked == 0)
world() tree(1, -60, 7) scan(2) gone(1) scan() before = asked VEH[1].x = 200 scan()
check('one that waits at a teleport: still waiting, not hurried', before == 0 and asked == 0)
veh(2, -170, 0, 20, 0) scan() check('and hurried when a vehicle comes', hurried())
world() tree(1, -60, 7) tree(2, -5060, 7) scan(2) VEH[1].x = -5000 gone(1) scan()
check('gone in the jump itself and over 400 m off: not hurried, as before', asked == 0)
gone(2) VEH[1].vx = -30 scan() check('a known place counts by the usual rule', hurried())
world() for i = 1, 9 do tree(i, -60, 90) end scan(2) VEH[1].x = 15000 TILES.t.moved, TILES.t.ghost = {}, true scan()
for i = 1, 9 do gone(i) scan() end
check('another origin, its old tiles drained one by one: their collision is far off, not hurried', asked == 0)
world() veh(2, -120, 0, 20, 0) map.findClosestRoad = function(p) return 'c', 'd', 500 end
local getMap = map.getMap
map.getMap = function() return { nodes = { c = { pos = vec3(0, 900, 0), radius = 5 }, d = { pos = vec3(9, 900, 0), radius = 5 } } } end
tree(1, -60, 7) scan(2) gone(1) scan() before = asked
map.findClosestRoad, map.getMap = closestRoad, getMap scan(10)
check('the road comes into the graph later: hurried then', before == 0 and hurried())
for _, flag in ipairs({ 'ghost', 'drop', 'flush' }) do
  world() veh(2, -120, 0, 20, 0) tree(1, -60, 7) scan(2) madeSoft(1) TILES.t[flag] = true scan()
  check('a tile with ' .. flag .. ' does not count as drawn: hurried', hurried())
end
world() veh(2, -120, 0, 20, 0) tree(1, -60, 7) scan(2) TILES.t.made[1], TILES.t.solid[1] = item(-60, 12), nil scan()
check('another tree drawn 5 m beside it: hurried', hurried())
world() veh(2, -120, 0, 20, 0) local looks = 0 map.findClosestRoad = function(p) looks = looks + 1 return 'a', 'b' end
for i = 1, 100 do tree(i, -60, 40) end scan(2) for i = 1, 100 do gone(i) end scan()
check('at most 40 looks into the road graph a scan', looks == 40, looks)
for name, find in pairs({ ['no road graph'] = false, ['an empty road graph'] = function() end }) do
  world() veh(2, -120, 0, 20, 0) map.findClosestRoad = find or nil tree(1, -60, 40) scan(2) gone(1) scan()
  check(name .. ': hurried', hurried())
end
world() for i = 1, 1100 do tree(i, -60, 90) end scan(2) for i = 1, 1100 do gone(i) end scan()
check('too many to look at: hurried', hurried())
world() tree(1, -60, 90) tree(2, -61, 90) scan(2) be.getObjectCount = nil gone(1) scan()
local said = 0
for _, l in ipairs(LOGS) do if l:find('^E removed trees') then said = said + 1 end end
check('an error: the old rule, said once', hurried() and said == 1, said)
rebuilds = 1 scan() gone(2) scan()
check('and it stays with the old rule', hurried())

world() tree(1, 150, 6) scan(2) gone(1) scan() M._staleRestore()
check('switched off: the roads module as it was', roads.RELOAD_EVERY_S == 6 and roads.deferWhileRolling == deferWhileRolling)

print(passed .. ' passed, ' .. failed .. ' failed')
if failed > 0 then os.exit(1) end
