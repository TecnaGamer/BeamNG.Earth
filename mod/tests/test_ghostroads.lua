local T = dofile((arg[0]:match('^(.*)[/\\]') or '.') .. '/testlib.lua')
local G = require('beamngEarth/ghostroads')

-- The next block gains an exit, drops the old approach, renumbers every node and
-- narrows the through link to one lane. The cars on the through link stay put.
local old = { { id = 'a' }, { id = 'b' }, { id = 'c' }, { id = 'd' } }
local ab = { a = 1, b = 2, len = 100 }
local bc = { a = 2, b = 3, len = 100 }
local cd = { a = 3, b = 4, len = 100 }
local b = { a = 3, b = 1, dx = 1, dy = 0, len = 98, lanes = {0} }
local c = { a = 1, b = 2, dx = 1, dy = 0, len = 90, lanes = {0} }
local r = { a = 1, b = 3, dx = -1, dy = 0, len = 98, lanes = {0} }
local roads = { index = { c = 1, e = 2, b = 3 }, nodes = { {out = {r, c}}, {out = {}}, {out = {b}} } }
local car = { e = bc, prev = ab, plan = {cd}, next = cd, li = 2, s = 50, x = 150, y = 0, z = 2, gz = 2.5 }
local junction = { holders = { [car] = true } }
car.resJ = junction
local queued = { e = bc, plan = {}, li = 1, s = 100, deadEnd = true }
local brain = { ghosts = {car, {e = ab}, queued}, nearCache = { list = {ab} }, edgeLists = {[ab] = {}} }
function brain.removeGhost(i) table.remove(brain.ghosts, i) end
G.rebind(old, roads, brain)
T.check(#brain.ghosts == 2 and brain.ghosts[1] == car and car.e == b and not car.prev, 'only the disappeared link retires its ghost')
T.check(car.s == 49 and car.li == 1 and car.next == c and car.plan[1] == c, 'preserve progress and route onto the new exit')
T.check(queued.next == c and not queued.deadEnd, 'cars stopped at the former clip boundary can drive on')
T.check(not junction.holders[car] and not car.resJ and not brain.edgeLists and not brain.nearCache, 'new graph owns reservations and spawn candidates')
local same = { {id='c'}, {id='e'}, {id='b'} }
G.rebind(same, roads, brain, {apply = function(_, x, y, z) return x - 1000, y + 500, z + 4 end})
T.check(car.x == -850 and car.y == 500 and car.z == 6 and car.gz == 6.5 and car.next == c, 'rebase the surviving car and cached ground together')
G.rebind(same, {nodes = {}, index = {}}, brain)
T.check(#brain.ghosts == 0, 'an empty clip cannot leave cars driving on unloaded roads')

-- A ghost whose rebind throws retires; the others still rebind.
local function ghost(e) return { e = e, plan = {}, li = 1, s = 50 } end
local good, bad = ghost(bc), ghost(bc)
bad.plan = { 5 } -- indexing a number throws inside edgeFor
brain.ghosts = { good, bad }
G.rebind(old, roads, brain)
T.check(#brain.ghosts == 1 and brain.ghosts[1] == good and good.e == b, 'a throwing ghost retires, the rest rebind')

-- A zero-length old edge (coincident nodes) or new edge retires the ghost instead of NaN progress.
local zero = { a = 2, b = 3, len = 0 }
local fine = ghost(bc)
brain.ghosts = { ghost(zero), fine }
G.rebind(old, roads, brain)
local finite = true
for _, g in ipairs(brain.ghosts) do
  for _, v in pairs(g) do if type(v) == 'number' and (v ~= v or v == math.huge or v == -math.huge) then finite = false end end
end
T.check(#brain.ghosts == 1 and brain.ghosts[1] == fine and fine.s == 49 and finite, 'a zero-length edge retires its ghost, no NaN in survivors')
b.len = 0
brain.ghosts = { ghost(bc) }
G.rebind(old, roads, brain)
T.check(#brain.ghosts == 0, 'a zero-length new edge retires its ghost')
b.len = 98

-- refresh preflights the ghost schema: an unknown ghost shape leaves GT untouched.
local builds = 0
local gtRoads = { index = { a = 1 }, nodes = old }
function gtRoads.build() builds = builds + 1; gtRoads.nodes, gtRoads.index = roads.nodes, roads.index end
local kept, odd = ghost(bc), { e = bc, li = 1, s = 50 } -- odd lacks plan
local gtBrain = { ghosts = { kept, odd } }
function gtBrain.removeGhost(i) table.remove(gtBrain.ghosts, i) end
_G.ghostTraffic = { stats = function() return { state = 'run' } end }
package.loaded['ghosttraffic/roads'], package.loaded['ghosttraffic/brain'] = gtRoads, gtBrain
G.refresh()
T.check(builds == 0 and gtRoads.nodes == old and #gtBrain.ghosts == 2 and kept.e == bc and odd.e == bc and kept.s == 50,
  'a ghost without a plan leaves roads and ghosts untouched')
odd.plan = {}
G.refresh()
T.check(builds == 1 and #gtBrain.ghosts == 2 and kept.e == b and odd.e == b, 'a valid ghost schema rebuilds and rebinds')
_G.ghostTraffic, package.loaded['ghosttraffic/roads'], package.loaded['ghosttraffic/brain'] = nil, nil, nil

-- A removal that throws is reported once; the other ghosts still rebind.
local G2 = dofile(package.searchpath('beamngEarth/ghostroads', package.path))
local warnings, oldLog = 0, _G.log
_G.log = function(level) if level == 'W' then warnings = warnings + 1 end end
local stay = ghost(bc)
local stuck = { ghosts = { ghost(zero), ghost(zero), stay }, removeGhost = function() error('no') end }
G2.rebind(old, roads, stuck)
_G.log = oldLog
T.check(warnings == 1 and #stuck.ghosts == 3 and stay.e == b, 'a failed removal warns once and the rest rebind')
T.done('test_ghostroads')
