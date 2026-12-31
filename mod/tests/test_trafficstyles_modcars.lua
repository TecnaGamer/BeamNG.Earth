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

-- the player's own configuration left of a removed mod (vehicles/talent/dolboeb.pc, Config Type "Custom", no jbeam)
local m2 = { audia7 = models.audia7, talent = { Type = 'Car' } }
local function gm2(k)
  if k == 'talent' then return { configs = { dolboeb = { ['Config Type'] = 'Custom' } } } end
  if k == 'audia7' then return { configs = { base = {}, mine = { ['Config Type'] = 'Custom' } } } end
end
local l2 = MC.candidates(m2, gm2, function(k) return k ~= 'talent' end)
local s2 = {}
for _, e in ipairs(l2) do s2[e.model .. '/' .. e.config] = true end
check('a model with no files of its own (its mod removed): left out', not s2['talent/dolboeb'] and s2['audia7/base'])
check('the mod own build of Config Type "Custom" (a tuned one): kept', s2['audia7/mine'] and #l2 == 2, #l2)
check('a files check that fails: the model left out', #MC.candidates(m2, gm2, function() error('fs') end) == 0)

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
check('stuck broken: 12,925 damage yes, 300 or none no', MC.brokenStuck(12925) and not MC.brokenStuck(300) and not MC.brokenStuck(nil))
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

-- ... the gear module loaded by the same command, and armed by every push with its time
local function geared(code)
  local loaded, armed = {}, {}
  local env
  env = setmetatable({ thrusters = { applyVelocity = function() end },
    extensions = { load = function(n) loaded[#loaded + 1] = n env[n] = { arm = function(dt) armed[#armed + 1] = dt end } end } },
    { __index = _G })
  assert(load(code, 'w', 't', env))()
  assert(load(code, 'w', 't', env))()                 -- (sent again on the next respawn: loaded once)
  env.thrusters.applyVelocity(setmetatable({ x = 24 }, V2))
  env.thrusters.applyVelocity(setmetatable({ x = 24 }, V2), 0.8)
  return loaded, armed
end
local ld, ar = geared(MC.SOFT_LAUNCH)
check('gear, warm engine: loaded once with the launch wrapper', #ld == 3 and ld[1] == 'beamngEarth_trafficstyles_launchGear'
  and ld[2] == 'beamngEarth_trafficstyles_warmEngine' and ld[3] == 'beamngEarth_trafficstyles_topSpeed', #ld)
check('gear: armed by each push with its time (0.5 at least)', #ar == 2 and ar[1] == 0.5 and ar[2] == 0.8)
local ld2, ar2 = geared(MC.NO_LAUNCH)
check('gear: a mod car too, and its push on', #ld2 == 4 and ld2[4] == 'beamngEarth_trafficstyles_modPush' and #ar2 == 2)
local _, n0b = capped(MC.SOFT_LAUNCH, 0)
check('gear: no push (cap 0), still nothing pushed', n0b == 0)

-- the push on after it (modPush.lua): to the speed asked for, never over the push cap; and a post-crash brake's softer push
do
  local function asked(code, cap, x)
    local got = 'none'
    local env = setmetatable({ _tdsPushCap = cap, thrusters = { applyVelocity = function() end },
      beamngEarth_trafficstyles_modPush = { start = function(ms, wait, ms2) got = { ms, wait, ms2 } end } }, { __index = _G })
    assert(load(code, 'w', 't', env))()
    env.thrusters.applyVelocity(setmetatable({ x = x or 24 }, V2))
    return got
  end
  local a = asked(MC.NO_LAUNCH, nil)
  check('mod car: on to the speed asked for after its push', a[1] == 24 and a[2] == 0.5 and a[3] == 4, a[1])
  check('... no faster than the car ahead lets it', asked(MC.NO_LAUNCH, 20)[1] == 20)
  check('... under a cap below its push, or asked for less: nothing more', asked(MC.NO_LAUNCH, 9)[1] == nil and asked(MC.NO_LAUNCH, nil, 10)[1] == nil)
  check('a semi: softer', asked(MC.SEMI_LAUNCH, nil, 26)[1] == 26 and asked(MC.SEMI_LAUNCH, nil, 26)[3] == 2)
  check('a stock car: only the push', asked(MC.SOFT_LAUNCH, nil) == 'none')
  local dt
  local env = setmetatable({ thrusters = { applyVelocity = function(_, d) dt = d end },
    controller = { getControllersByType = function() return { {} } end } }, { __index = _G })
  assert(load(MC.SOFT_LAUNCH, 'w', 't', env))()
  env.thrusters.applyVelocity(setmetatable({ x = 40 }, V2), 0.5)
  check('a post-crash brake: 40 m/s over 2 s, not half a second', dt == 2, dt)
  env.controller = { getControllersByType = function() return {} end }
  env.thrusters.applyVelocity(setmetatable({ x = 40 }, V2), 0.5)
  check('... none: half a second', dt == 0.5, dt)

  package.path = (((arg and arg[0]) or ''):match('^(.*)[/\\]') or '.') .. '/../beamng_earth/lua/vehicle/extensions/?.lua;' .. package.path
  local MP = require('beamngEarth/trafficstyles/modPush')
  local e = { throttle = 0.5, brake = 0, parkingbrake = 0, gearIndex = 2, rpm = 3000, maxrpm = 6000 }
  check('push on: on the throttle, in gear, within its revs', MP.more(14, 24, e) and not MP.more(24, 24, e))
  local function with(k, x) local c = {} for a1, b1 in pairs(e) do c[a1] = b1 end c[k] = x return MP.more(14, 24, c) end
  check('... not braking, off the throttle, in neutral or at its revs', not with('brake', 0.2) and not with('throttle', 0)
    and not with('gearIndex', 0) and not with('rpm', 5500) and not with('parkingbrake', 1))
  local U = {} U.__index = U
  U.__mul = function(q, k) return setmetatable({ x = q.x * k, y = q.y * k }, U) end
  function U:dot(o) return self.x * o.x + self.y * o.y end
  local function vec2(x, y) return setmetatable({ x = x, y = y }, U) end
  local dir, vel, pushes = vec2(1, 0), vec2(14, 0), {}
  obj = { getDirectionVector = function() return dir end, getVelocity = function() return vel end }
  electrics = { values = e }
  thrusters = { getAccelDt = function() return 0 end, applyAccel = function(d) pushes[#pushes + 1] = d.x end }
  MP.start(24, 0.5, 4)
  MP.updateGFX(0.3) MP.updateGFX(0.3)
  check('waits for the first push', #pushes == 0)
  MP.updateGFX(0.02)
  check('then on at 4 m/s2', pushes[1] == 4)
  vel = vec2(24, 0) MP.updateGFX(0.02)
  check('done at the speed asked for', not MP.going() and #pushes == 1)
  vel = vec2(14, 0) MP.start(24, 0, 4) MP.updateGFX(0.02)
  dir = vec2(0.9, 0.43) MP.updateGFX(0.02)
  check('done once it turns', not MP.going())
  MP.start(nil) check('nothing asked for: nothing', not MP.going())
  obj, electrics, thrusters = nil, nil, nil
end

-- BeamNG.Earth's adaptive traffic: the same share of the most
check('adaptive: no status, the window\'s most', MC.adaptiveMax(3, nil, 10) == 3)
check('adaptive: off, the most', MC.adaptiveMax(3, { enabled = false, base = 10, applied = 2 }, 10) == 3)
check('adaptive: paused (traffic toggled off), the most', MC.adaptiveMax(3, { enabled = true, paused = true, base = 10, applied = 0 }, 10) == 3)
check('adaptive: 4 of 10 -> 1 of 3', MC.adaptiveMax(3, { enabled = true, base = 10, applied = 4 }, 10) == 1)
check('adaptive: 5 of 10 -> 2 of 3 (rounded)', MC.adaptiveMax(3, { enabled = true, base = 10, applied = 5 }, 10) == 2)
check('adaptive: the full amount in a city, the most', MC.adaptiveMax(3, { enabled = true, base = 10, applied = 10 }, 10) == 3)
check('adaptive: not applied yet, its target', MC.adaptiveMax(4, { enabled = true, base = 8, target = 2 }, 8) == 1)
check('adaptive: a ceiling of math.huge, the game\'s cars', MC.adaptiveMax(3, { enabled = true, base = math.huge, applied = 3 }, 6) == 2)
check('adaptive: 0 of 10, none', MC.adaptiveMax(3, { enabled = true, base = 10, applied = 0 }, 10) == 0)
check('adaptive: never over the most', MC.adaptiveMax(3, { enabled = true, base = 4, applied = 9 }, 4) == 3)
check('adaptive: no base yet, the most', MC.adaptiveMax(3, { enabled = true, target = 2 }, nil) == 3
  and MC.adaptiveMax(3, { enabled = true, base = math.huge, applied = 2 }, nil) == 3)
check('adaptive status: no Earth, nil', MC.adaptiveStatus() == nil)
package.loaded['beamngEarth/navgraph'] = { trafficStatus = function() return { enabled = true, base = 6, applied = 3 } end }
check('adaptive status: read from navgraph', MC.adaptiveStatus().applied == 3)
package.loaded['beamngEarth/navgraph'] = { trafficStatus = function() error('boom') end }
check('adaptive status: an error, nil', MC.adaptiveStatus() == nil)
package.loaded['beamngEarth/navgraph'] = nil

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

-- hwTraffic's semis: only what the installed mod has, roads for them, the push, the tail
do
  local files = {}
  local function has(p) return files[p] end
  check('semi: none without hwTraffic', MC.semiConfig(has) == nil and MC.semiConfig(function() error('fs') end) == nil)
  files['/vehicles/us_semi/hwt_articulated.pc'], files['/vehicles/us_semi/hwt_articulated_dv.pc'] = true, true
  check('semi: the plain one while the dry van meshes are not made', MC.semiConfig(has) == 'hwt_articulated')
  files['/vehicles/us_semi/hwt_dryvan.dae'] = true
  check('semi: the dry van one once they are', MC.semiConfig(has) == 'hwt_articulated_dv')
  check('semi roads', MC.semiRoad({ speedLimit = 27.8, lanes = '-+' }) and MC.semiRoad({ speedLimit = 16.7, lanes = '-+' })
    and MC.semiRoad({ speedLimit = 13.9, oneWay = true, lanes = '++' }) and not MC.semiRoad({ speedLimit = 13.9, lanes = '--++' })
    and not MC.semiRoad({ speedLimit = 5.6, oneWay = true, lanes = '+' }) and not MC.semiRoad(nil))
  local function r0() return 0 end
  check('next kind', MC.nextKind(0, 3, 0, 2, r0) == 'semi' and MC.nextKind(0, 3, 1, 2, r0) == 'car' and MC.nextKind(3, 3, 1, 2, r0) == 'semi'
    and MC.nextKind(2, 3, 2, 2, r0) == 'car' and MC.nextKind(3, 3, 2, 2, r0) == nil and MC.nextKind(0, 0, 0, 2, r0) == 'semi'
    and MC.nextKind(0, 3, 0, 0, r0) == 'car')
  check('push: a semi to 80, a mod car to 50, their code', MC.SEMI_PUSH_MS == 22 and MC.PUSH_MAX_MS == 14
    and MC.launchCode({ semi = true }) == MC.SEMI_LAUNCH and MC.launchCode({}) == MC.NO_LAUNCH and MC.launchCode(nil) == MC.SOFT_LAUNCH)
  local got
  local env = setmetatable({ thrusters = { applyVelocity = function(v, dt) got = { v.x, dt } end } }, { __index = _G })
  assert((loadstring or load)(MC.SEMI_LAUNCH, 'semi', 't', env))
  local fn = loadstring and loadstring(MC.SEMI_LAUNCH) or load(MC.SEMI_LAUNCH, 's', 't', env)
  if setfenv then setfenv(fn, env) end
  fn()
  local V = {}
  V.__index = { length = function(s) return math.abs(s.x) end }
  V.__mul = function(a, k) return setmetatable({ x = a.x * k }, V) end
  env.thrusters.applyVelocity(setmetatable({ x = 30 }, V))
  check('push: spread over 1.5 s, at 22 m/s', got and math.abs(got[1] - 22) < 1e-6 and got[2] == 1.5, got and got[1] .. ' ' .. tostring(got[2]))
  check('tail: a semi only', MC.tail('us_semi', 21) == 18.5 and MC.tail('us_semi', 8) == 0 and MC.tail('citybus', 18) == 0 and MC.tail('us_semi', nil) == 0)
end

print(string.format('%d passed, %d failed', passed, failed))
os.exit(failed == 0 and 0 or 1)
