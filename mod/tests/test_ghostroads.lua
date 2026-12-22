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
T.done('test_ghostroads')
