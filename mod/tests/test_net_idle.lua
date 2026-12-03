-- luajit mod/tests/test_net_idle.lua  (off our level, no world server: the reconnects back off; GitHub #741)
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local tries = 0
local fake = { settimeout = function() end, connect = function() tries = tries + 1; return nil, 'connection refused' end,
  setoption = function() end, close = function() end, getpeername = function() return nil end }
package.loaded.socket = { tcp = function() return fake end }
jsonEncode = function() return '{}' end
jsonDecode = function() return {} end
local N = require('beamngEarth/net')

local function run(seconds, step)
  for _ = 1, math.floor(seconds / step) do N.update(step) end
end
run(60, 0.1)
T.check(tries >= 25 and tries <= 31, 'in our level: every 2 s: ' .. tries)
tries = 0
N.setIdle(true)
run(120, 0.1)
T.check(tries >= 4 and tries <= 9, 'off it, no server: backing off to 30 s: ' .. tries)
local before = tries
run(300, 0.5)
T.check(tries - before >= 9 and tries - before <= 11, '... then every 30 s: ' .. (tries - before))
tries = 0
N.setIdle(false)
N.update(0.01)
T.check(tries == 1, 'our level loaded: a try at once')
run(10, 0.1)
T.check(tries >= 5 and tries <= 6, '... then every 2 s again: ' .. tries)
-- tq263: nothing received, no garbage a frame: the same shared empty result each update, which no caller may fill
local e1, e2 = N.update(0.01), N.update(0.01)
T.check(#e1 == 0 and e1 == e2, 'idle updates return the one shared empty result')
local okW = pcall(function() e1[1] = 'x' end)
T.check(not okW and #e1 == 0, 'the shared empty result is read-only')
collectgarbage('stop')
local kb0 = collectgarbage('count')
for _ = 1, 1000 do N.update(0.001) end
local dkb = collectgarbage('count') - kb0
collectgarbage('restart')
T.check(dkb < 8, '1000 idle updates make (almost) no garbage: ' .. string.format('%.1f KB', dkb))
-- tq263 r263a: a caller that writes the shared empty result anyway (rawset passes __newindex) cannot leak its write
-- into a later frame's result: update hands out a fresh empty one then
rawset(e1, 1, 'x')
local e3 = N.update(0.01)
T.check(#e3 == 0 and next(e3) == nil, 'a rawset on the empty result does not reach the next update\'s result')
T.check(not pcall(function() e3[1] = 'y' end), 'the fresh empty result is read-only too')
-- tq263 r263d Low: invariant 'every empty result update hands out is empty and guarded by net's own write guard; no
-- caller can reach, change or replace that guard, so nothing a caller does carries into a later frame's result'.
-- The guard used to be a plain metatable, reachable with getmetatable and copied into each replacement: a caller that
-- cleared __newindex or swapped the metatable left every later empty result writable. Each route, then several
-- frames, each result checked.
local function guarded(e, label)
  T.check(#e == 0 and next(e) == nil, label .. ': empty')
  T.check(not pcall(function() e[1] = 'z' end) and next(e) == nil, label .. ': a write is refused')
end
local routes = {
  { 'getmetatable(e).__newindex = nil', function(e) getmetatable(e).__newindex = nil end },
  { 'rawset into getmetatable(e)', function(e) rawset(getmetatable(e), '__newindex', nil) end },
  { 'setmetatable(e, nil)', function(e) setmetatable(e, nil) end },
  { 'setmetatable(e, {}) with no write', function(e) setmetatable(e, {}) end },
}
for _, r in ipairs(routes) do
  local e = N.update(0.01)
  guarded(e, r[1] .. ' (before)')
  pcall(r[2], e)                        -- (refused or not: what counts is what later frames get)
  pcall(function() e[1] = 'w' end)
  for f = 1, 3 do guarded(N.update(0.01), r[1] .. ': frame ' .. f .. ' after') end
end
T.done('net_idle')
