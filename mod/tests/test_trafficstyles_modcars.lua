-- luajit mod/tests/test_trafficstyles_modcars.lua  (traffic driver styles, trafficstyles.lua: ported from the add-on's tests)
-- lua tests/test_modcars.lua (from the project folder): the mod cars to draw from, and the draw.
package.path = (((arg and arg[0]) or ''):match('^(.*)[/\\]') or '.') .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. package.path
local MC = require('beamngEarth/trafficstyles/modcars')

local passed, failed = 0, 0
local function check(name, ok, info)
  if ok then passed = passed + 1 else failed = failed + 1 print('FAIL ' .. name .. (info and (': ' .. tostring(info)) or '')) end
end

local official = { Source = { ['BeamNG - Official'] = true } }
local mod = { Source = { Mod = true } }
local models = {
  audia7 = { Type = 'Car', aggregates = mod },
  golfix = { Type = 'Car', aggregates = mod },
  etk800 = { Type = 'Car', aggregates = official },
  modtrailer = { Type = 'Trailer', aggregates = mod },
  modtruck = { Type = 'Truck', aggregates = mod },
  broken = { Type = 'Car', aggregates = mod },
}
local function getModel(k)
  if k == 'audia7' then return { configs = { base = {}, rs7 = {}, police = { ['Config Type'] = 'Police' },
    mytest = { Source = 'Custom' } } } end
  if k == 'golfix' then return { configs = { a = {}, b = {}, c = {}, d = {} } } end
  if k == 'etk800' then return { configs = { base = {} } } end
  if k == 'modtrailer' then return { configs = { x = {} } } end
  if k == 'modtruck' then return { configs = { hauler = { Type = 'Truck' } } } end
  if k == 'broken' then error('bad mod') end
end
local list = MC.candidates(models, getModel)
local seen = {}
for _, e in ipairs(list) do seen[e.model .. '/' .. e.config] = true end
check('mod cars and trucks', seen['audia7/base'] and seen['audia7/rs7'] and seen['golfix/a'] and seen['modtruck/hauler'])
check('no stock cars, trailers or police builds', not seen['etk800/base'] and not seen['modtrailer/x']
  and not seen['audia7/police'] and not seen['audia7/mytest'])
check('a broken mod is skipped', #list == 7, #list)
check('official: by its aggregates or its source', MC.official({ aggregates = official })
  and MC.official({ Source = 'BeamNG - Official' }) and not MC.official({ Source = 'Mod' }) and not MC.official(nil))

-- the draw: each model as likely, whatever its number of configs; one not on the road yet first
local n = 0
local i = 0
local function rnd() i = i + 1 return ((i * 0.6180339887) % 1) end
for _ = 1, 3000 do if MC.pick(list, nil, rnd).model == 'audia7' then n = n + 1 end end
check('each model as likely (3 models)', n > 800 and n < 1200, n)
local fresh = true
for _ = 1, 200 do if MC.pick(list, { audia7 = true, golfix = true }, rnd).model ~= 'modtruck' then fresh = false end end
check('a model not on the road yet first', fresh)
check('all on the road: any of them', MC.pick(list, { audia7 = true, golfix = true, modtruck = true }, rnd) ~= nil)
check('nothing to draw from: nil', MC.pick({}, nil, rnd) == nil)
local wb = MC.withoutBad(list, { audia7 = true })
local anyA7 = false
for _, e in ipairs(wb) do if e.model == 'audia7' then anyA7 = true end end
check('a model left out is not drawn from', not anyA7 and #wb > 0 and MC.withoutBad(list, {}) == list)
check('spawn crash: standing 0.3 s after its spawn yes; at speed, or 6 s on, no', MC.spawnCrash(0, 0.3)
  and not MC.spawnCrash(20, 0.3) and not MC.spawnCrash(0, 6) and not MC.spawnCrash(0, nil))

-- the launch wrappers run in a stand-in vehicle Lua: a mod car's push capped at 14 m/s, every push over 0.5 s at least
local function runWrapper(code)
  local got = {}
  local V = {}
  V.__index = V
  V.__mul = function(a, k) return setmetatable({ x = a.x * k, y = a.y * k, z = a.z * k }, V) end
  function V:length() return math.sqrt(self.x * self.x + self.y * self.y + self.z * self.z) end
  local env = setmetatable({ thrusters = { applyVelocity = function(vel, dt) got.vel, got.dt = vel, dt end } }, { __index = _G })
  local f = assert(load(code, 'wrapper', 't', env))
  f()
  env.thrusters.applyVelocity(setmetatable({ x = 24, y = 0, z = 0 }, V))
  local first = got.dt
  env.thrusters.applyVelocity(setmetatable({ x = 10, y = 0, z = 0 }, V), 0.25)
  return got, first, env
end
local g1, d1, env1 = runWrapper(MC.NO_LAUNCH)
check('mod car push: 24 m/s capped at 14, spread over 0.5 s', d1 == 0.5 and g1.vel.x == 10 and g1.dt == 0.5
  and env1.beamngEarth_spawnMotion ~= nil)
local g2, d2 = runWrapper(MC.SOFT_LAUNCH)
check('stock car push: not capped, 0.5 s at least', d2 == 0.5 and g2.vel.x == 10 and g2.dt == 0.5)
local h = {}
local V2 = { __index = {}, __mul = function(a, k) return { x = a.x * k } end }
V2.__index.length = function(s) return math.abs(s.x) end
local env3 = setmetatable({ thrusters = { applyVelocity = function(vel) h.vel = vel end } }, { __index = _G })
assert(load(MC.NO_LAUNCH, 'w', 't', env3))()
env3.thrusters.applyVelocity(setmetatable({ x = 24 }, V2))
check('mod car push: the cap applied (24 -> 14)', h.vel and math.abs(h.vel.x - 14) < 1e-9, h.vel and h.vel.x)

-- ... and either one capped by _tdsPushCap while it is set (the car ahead): the lower cap; 0: no push at all
local function capped(code, cap)
  local hv, n = nil, 0
  local env = setmetatable({ _tdsPushCap = cap, thrusters = { applyVelocity = function(vel) hv, n = vel, n + 1 end } }, { __index = _G })
  assert(load(code, 'w', 't', env))()
  env.thrusters.applyVelocity(setmetatable({ x = 24 }, V2))
  return hv and hv.x, n
end
check('push cap: a stock car 24 -> 9', capped(MC.SOFT_LAUNCH, 9) == 9)
check('push cap: a mod car keeps its own 14 under a cap of 20', math.abs(capped(MC.NO_LAUNCH, 20) - 14) < 1e-9)
check('push cap: unset, the stock push as it was', capped(MC.SOFT_LAUNCH, nil) == 24)
local _, n0 = capped(MC.SOFT_LAUNCH, 0)
check('push cap: 0 -> no push', n0 == 0)

-- taken out again (MC.UNPATCH): applyVelocity and beamngEarth_spawnMotion as they were, no push cap left
do
  local orig = function() end
  local realSM = { applyRollingSpeed = function() return 'real' end }
  local env = setmetatable({ thrusters = { applyVelocity = orig }, beamngEarth_spawnMotion = realSM }, { __index = _G })
  assert(load(MC.SOFT_LAUNCH, 'w', 't', env))()
  assert(load('_tdsPushCap = 9', 'w', 't', env))()
  check('patched: the wrapper and the stub in', env.thrusters.applyVelocity ~= orig and env.beamngEarth_spawnMotion ~= realSM)
  assert(load(MC.SOFT_LAUNCH, 'w', 't', env))()          -- (sent twice: still the first original kept)
  assert(load(MC.UNPATCH, 'w', 't', env))()
  check('unpatched: applyVelocity, spawnMotion back, no cap left', env.thrusters.applyVelocity == orig
    and env.beamngEarth_spawnMotion == realSM and env._tdsPushCap == nil and env._tdsSoftPush2 == nil and env._tdsSpawnMotion0 == nil)
  local env2 = setmetatable({ thrusters = { applyVelocity = orig } }, { __index = _G })
  assert(load(MC.NO_LAUNCH, 'w', 't', env2))()
  assert(load(MC.UNPATCH, 'w', 't', env2))()
  check('unpatched: no spawnMotion before, none after (Earth loads its own again)', env2.beamngEarth_spawnMotion == nil
    and env2.thrusters.applyVelocity == orig)
  assert(load(MC.UNPATCH, 'w', 't', env2))()
  check('unpatched twice: harmless', env2.thrusters.applyVelocity == orig)
end

print(string.format('%d passed, %d failed', passed, failed))
os.exit(failed == 0 and 0 or 1)
