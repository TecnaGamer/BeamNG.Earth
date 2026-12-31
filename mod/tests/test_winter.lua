-- luajit mod/tests/test_winter.lua (winter.lua: the snowstate's conditions as live ground-model values, winter W1)
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
dofile(dir .. '/stubs.lua')

-- the engine side: ground models by name (aliases share one cdata, as environment.lua submits them), setGroundModel
local calls = {}
be.setGroundModel = function(_, name, gm) calls[#calls + 1] = { name = name, gm = gm } end
be.getPlayerVehicleID = function() return 7 end
local FIELDS = { staticFrictionCoefficient = 0.96, slidingFrictionCoefficient = 0.67, roughnessCoefficient = 0,
  stribeckVelocity = 4.5, hydrodynamicFriction = 0, strength = 1, defaultDepth = 0, collisiontype = 10,
  fluidDensity = 200, flowConsistencyIndex = 10000, flowBehaviorIndex = 0.5, dragAnisotropy = 0, skidMarks = true,
  shearStrength = 0 }
function ground_model() return {} end
local function stock()
  local c = {}
  for k, v in pairs(FIELDS) do c[k] = v end
  return c
end
local function models()
  local gms = {}
  local asph, old = stock(), stock()
  gms.ASPHALT = { cdata = asph, isAlias = false, parent = 'none' }
  for _, a in ipairs({ 'GROUNDMODEL_ASPHALT1', 'GRID', 'CONCRETE', 'CONCRETE2' }) do
    gms[a] = { cdata = asph, isAlias = true, parent = 'ASPHALT' }
  end
  gms.ASPHALT_OLD = { cdata = old, isAlias = false, parent = 'none' }
  gms.GROUNDMODEL_ASPHALT_OLD = { cdata = old, isAlias = true, parent = 'ASPHALT_OLD' }
  for _, n in ipairs({ 'COBBLESTONE', 'GRASS', 'DIRT', 'DIRT_DUSTY', 'DIRT_DUSTY_LOOSE', 'SAND', 'MUD', 'SNOW', 'GRAVEL',
      'ROCK' }) do
    gms[n] = { cdata = stock(), isAlias = false, parent = 'none' }
  end
  return gms
end
core_environment = { groundModels = models() }
package.preload['particles'] = function()
  return { getMaterialsParticlesTable = function() return {} end,
    getOrAddMaterialIDByName = function(_, n) return ({ SNOW = 22, ICE = 21, ASPHALT_WET = 12 })[n] or 99 end }
end
local pos = { x = 0, y = 0, z = 0 }
function getObjectByID() return { getPosition = function() return pos end } end
local road = { drivability = 0.8, posted = 11.2, target = 11.2, distance = 2 }
package.loaded['beamngEarth/navgraph'] = { speedProfileAt = function() return road end }
local speeding = require('beamngEarth/speeding')
local statusbar = require('beamngEarth/statusbar')
local W = require('beamngEarth/winter')

local function byName()
  local out = {}
  for _, c in ipairs(calls) do out[c.name] = c.gm end
  return out
end

-- pure parts
T.check(W.classOf(1.0, 29.06) == 0 and W.classOf(1.0, 20.1) == 1 and W.classOf(0.9, 15) == 2
  and W.classOf(0.8, 11) == 3
  and W.classOf(0.4, 6.7) == 4 and W.classOf(nil) == 2,
  'plow class from drivability and posted speed')
local s, sl = W.iceFriction(-1)
T.near(s, 0.17, 1e-9, 'ice near 0 degC: the most slippery')
T.near(sl, 0.136, 1e-9, 'sliding 0.8x')
T.near((W.iceFriction(-30)), 0.27, 1e-9, 'cold ice (clamped at -15 degC)')
T.near((W.iceFriction(-8)), 0.22, 1e-9, 'ice at -8 degC')
-- the stops measured on snow and ice (winter.lua, SLOTS: mean friction by temperature); a slot gives ~0.9 of its static
local function stop(cond, tc) return 0.9 * W.roadValues({ cond, 0, tc, 'dry', 0, 0, 0 }, 0.12)[1] end
for _, tc in ipairs({ 0, -18, -30 }) do
  T.check(stop('packed', tc) >= 0.23 and stop('packed', tc) <= 0.38, 'packed snow at ' .. tc .. ' degC: as measured')
end
for _, c in ipairs({ 'ice', 'packed_icy', 'black_ice' }) do
  T.check(stop(c, 0) >= 0.15 and stop(c, 0) <= 0.20, c .. ' at 0 degC: as measured')
  T.check(stop(c, -18) >= 0.19 and stop(c, -18) <= 0.27, c .. ' in hard frost: as measured')
  T.check(stop(c, -8) > stop(c, 0) and stop(c, -8) < stop(c, -18) and stop(c, -40) == stop(c, -15),
    c .. ': grows with the frost, no further than -15 degC')
end
T.near(W.roadValues({ 'black_ice', 0, nil }, 0.12)[1], 0.21, 1e-9, 'no temperature: as near 0 degC')
T.near(W.roadValues({ 'black_ice', 0, -15 }, 0.12)[2], 0.245, 1e-9, 'the sliding friction grows too')
T.check(W.roadValues({ 'packed', 0, -15 }, 0.12)[1] == W.roadValues({ 'packed', 0, 0 }, 0.12)[1],
  'packed snow: one value at any temperature')
T.check(W.roadValues({ 'dry', 0, 1 }, 0.12) == nil, 'dry: stock')
local wi0 = W.roadValues({ 'wet_ice', 0, 0, 'dry', 0, 0, 0 }, 0.12)
local wi1 = W.roadValues({ 'wet_ice', 0, 0, 'dry', 0, 0, 1 }, 0.12)
T.near(wi0[1], 0.13, 1e-9, 'wet ice untracked static')
T.near(wi0[2], 0.10, 1e-9, 'wet ice untracked sliding')
T.check(wi0[3] == 0.2 and wi0[4] == 2.0 and wi0[6] == 'ICE', 'wet ice roughness, Stribeck and ICE collision')
T.near(wi1[1], 0.17, 1e-9, 'wet ice with full wheel tracks gains grip')
T.near(wi1[2], 0.13, 1e-9, 'wet ice tracked sliding')
local wiOver = W.roadValues({ 'wet_ice', 0, 0, 'dry', 0, 0, 2.5 }, 0.12)
T.near(wiOver[1], 0.17, 1e-9, 'wheel-track share clamped to 1')
local wiGrit = W.roadValues({ 'wet_ice', 0, 0, 'dry', 0, 1, 0 }, 0.12)
T.check(wiGrit[1] == 0.25 and wiGrit[2] == 0.22, 'gritted wet ice keeps grit minimum')
local frGrit = W.roadValues({ 'frost', 0, -2, 'dry', 0, 1, 0 }, 0.12)
T.check(frGrit[1] == 0.35 and frGrit[2] == 0.28, 'gritted frost keeps at least frost grip')
local ice1 = W.roadValues({ 'ice', 0, -8, 'dry', 0, 0, 1 }, 0.12)
T.near(ice1[1], 0.24, 1e-9, 'ice with full wheel tracks gains grip')
T.near(ice1[2], 0.196, 1e-9, 'ice tracked sliding')
local v = W.roadValues({ 'loose', 300, -4, 'loose', 300, 0, 0 }, 0.12)
T.check(v[1] == 0.38 and v[6] == 'SNOW' and v[7] == 0.12, 'loose 30 cm: depth capped at the mesh limit')
v = W.roadValues({ 'loose', 50, -4, 'loose', 50, 0, 0 }, 0.12)
T.near(v[7], 0.05, 1e-9, 'loose 5 cm: its depth')
T.check(W.roadValues({ 'packed', 30, -4 }, 0.2)[7] == 0, 'packed snow: no sinkage')
v = W.roadValues({ 'ice', 0, -1, 'dry', 0, 1, 1 }, 0.12)
T.check(v[1] == 0.25 and v[2] == 0.22 and v[6] == 'ICE', 'gritted ice')
T.check(W.groundValues({ 0, 0 }, 0.2) == nil, 'no snow: stock ground')
v = W.groundValues({ 400, 4, 8, 0, 0, 60, 10 }, 0.2)
T.near(v[7], 0.2, 1e-9, '40 cm of fresh snow on terrain: 80 % sinkage, capped at 0.20 m')
T.near(W.groundValues({ 100, 3, 8, 0, 1, 30, 10 }, 0.2)[7], 0.04, 1e-9, 'a crust halves the sinkage')
T.near(W.groundValues({ 400, 4, 8, 0, 0, 60, 10 }, 0.12)[7], 0.12, 1e-9, 'mesh models: 0.12 m at most')
T.check(W.groundValues({ 20, 2, 5, 0, 0, 3, 1 }, 0.2)[7] == 0, 'light cover: no depth')
T.check(W.composeReadout({ 'dry', 0, 5 }, { 'dry', 0, 4 }, { 0, 0 }) == '', 'dry, no snow: no readout')
T.check(W.composeReadout({ 'packed', 30, -6.2 }, { 'packed', 30, -7 }, { 50, 3 }) == 'Packed snow, -6\194\176C',
  'readout')
T.check(W.composeReadout({ 'wet', 0, 1 }, { 'black_ice', 0, -1 }, { 0, 0 }) == 'Wet road, 1\194\176C, bridges: black ice',
  'a worse deck is named')

-- nothing happens before a snowstate (core loads the module with the first one)
T.check(#calls == 0 and speeding.winter == nil and statusbar.extra == nil, 'nothing before a state')

local function state(road3, deck3, ground)
  local roads, bridges = {}, {}
  for i = 1, 5 do
    roads[i] = { 'dry', 0, 3, 'dry', 0, 0, 1 }
    bridges[i] = { 'dry', 0, 2, 'dry', 0, 0, 1 }
  end
  roads[4], bridges[4] = road3, deck3
  return { type = 'snowstate', v = 1, roads = roads, bridges = bridges, ground = ground or { 0, 0, 0, 0, 0, 0, 0 } }
end

-- a state: residential (P3, the default class 2 moves to 3 after the dwell) packed, its decks icy, ground 20 cm
W._setClass(3)
local asphStock = core_environment.groundModels.ASPHALT.cdata
W.onState(state({ 'packed', 40, -5, 'loose', 80, 0, 0.9 }, { 'black_ice', 0, -7, 'dusting', 10, 0, 0.9 },
  { 200, 4, 8, 0, 0, 30, 12 }))
local m = byName()
T.check(m.ASPHALT_OLD and m.ASPHALT_OLD.staticFrictionCoefficient == 0.31 and m.ASPHALT_OLD.collisiontype == 22,
  'terrain roads: packed snow (SNOW particles)')
T.check(m.GROUNDMODEL_ASPHALT_OLD and m.GROUNDMODEL_ASPHALT_OLD ~= m.ASPHALT_OLD, 'its alias set too, its own copy')
T.check(m.ASPHALT and m.ASPHALT.collisiontype == 21, 'decks: black ice')
T.near(m.ASPHALT.staticFrictionCoefficient, 0.21 * (1 + 0.4 * 6 / 14), 1e-9, 'decks: at -7 degC')
T.check(m.GRID and m.GROUNDMODEL_ASPHALT1, 'the deck aliases')
T.check(m.CONCRETE == nil and m.CONCRETE2 == nil, 'tunnel concrete (aliases of ASPHALT) keeps its grip')
T.check(asphStock.staticFrictionCoefficient == 0.96 and asphStock.collisiontype == 10, 'the stock cdata is never written')
T.check(m.SNOW.defaultDepth <= 0.2 + 1e-9 and m.SNOW.defaultDepth > 0.12, 'terrain-only snow layer: deep')
T.check(m.GRASS.defaultDepth <= 0.12 + 1e-9, 'grass (meshes use it too): 0.12 m at most')
T.check(m.ASPHALT.defaultDepth == 0, 'no depth on ice')
T.check(speeding.winter == W and W.speedFactor() == 0.8, 'the AI slows on packed snow')
T.check(statusbar.extra and statusbar.extra():find('Packed snow') and statusbar.extra():find('bridges: black ice'),
  'status bar readout')
local n = #calls
W.onState(state({ 'packed', 40, -5, 'loose', 80, 0, 0.9 }, { 'black_ice', 0, -7, 'dusting', 10, 0, 0.9 },
  { 200, 4, 8, 0, 0, 30, 12 }))
T.check(#calls == n, 'the same state again: no engine call')

-- the once-a-second check: nothing new, nothing called; a level load (new ground-model table) applies again
W.update(1.0)
T.check(#calls == n, 'steady: no calls')
core_environment.groundModels = models()
W.update(1.0)
T.check(#calls > n and byName().ASPHALT_OLD.staticFrictionCoefficient == 0.31, 'a reload: applied again')

-- the road under the car changes class: after the dwell the slots follow the new class's row
n = #calls
road.drivability, road.posted = 1.0, 29.06       -- a motorway: P0 dry
W.update(1.0)
T.check(#calls == n, 'not before the dwell')
road.drivability, road.posted = 0.8, 11.2        -- (a crossing: the own street again a second later)
W.update(1.0)
road.drivability, road.posted = 1.0, 29.06
W.update(1.0)
W.update(1.0)
T.check(#calls == n, 'a road crossed for a second counts for nothing: the dwell starts anew')
W.update(1.0)
T.check(#calls > n, 'the new road\'s grip 2 s after it was first seen, not 5')
T.check(byName().ASPHALT_OLD == core_environment.groundModels.ASPHALT_OLD.cdata, 'P0 dry: stock cdata back')
T.check(W.speedFactor() == 1, 'dry: full speed')

-- calibration forcing (untracked base condition)
W.force('wet_ice')
T.near(byName().ASPHALT_OLD.staticFrictionCoefficient, 0.13, 1e-9, 'forced wet ice uses untracked base grip')
W.force('ice')
T.check(byName().ASPHALT_OLD.collisiontype == 21 and byName().ASPHALT.collisiontype == 21, 'forced ice everywhere')
T.check(byName().GRASS == core_environment.groundModels.GRASS.cdata, 'forced: open ground stock')
W.force(nil)

-- a new server hello without winter: stock again after STALE_S
W.onHello()
for _ = 1, 70 do W.update(1.0) end
local gms = core_environment.groundModels
m = byName()
T.check(m.ASPHALT == gms.ASPHALT.cdata and m.SNOW == gms.SNOW.cdata and m.GRASS == gms.GRASS.cdata, 'stale: stock')
T.check(speeding.winter == nil and statusbar.extra == nil and W.readout() == '', 'hooks gone')

-- speeding: the factor multiplies the cap
local sent = {}
local obj = { queueLuaCommand = function(_, c) sent[#sent + 1] = c end }
function getObjectByID() return obj end
be.getPlayerVehicleID = function() return 99 end
gameplay_traffic = { getTrafficData = function()
  return { [5] = { isAi = true, state = 'active', role = { name = 'standard', state = 'none', actionName = 'none' },
    tracking = { speedLimit = 20 } } }
end }
speeding.winter = { speedFactor = function() return 0.65 end }
math.randomseed(3)
speeding.update(1.0, { rules = { country = 'US' } })
local cap = tonumber(sent[#sent]:match('ai.setSpeed%(([%d%.]+)%)'))
T.check(cap and cap < 20 * 1.2 * 0.65 + 0.01 and cap > 20 * 0.9 * 0.65, 'icy: the AI cap 0.65x')
speeding.winter = nil

-- the AI's winter margins: the stock AI reads obj:getStaticFrictionCoef(), which ignores live ground models
T.check(W.aiParamsFor({ 'dry', 0, 5 }) == nil and W.aiParamsFor({ 'damp', 0, 5 }) == nil, 'dry / damp: stock AI')
T.check(W.aiParamsFor({ 'wet', 0, 5 }).staticFrictionCoefMult > 0.55, 'wet: a little care')
local ap = W.aiParamsFor({ 'ice', 0, -8, 'dry', 0, 0, 0 })
T.near(ap.staticFrictionCoefMult, 0.95 * (0.22 / 0.96) * W.AI_MARGIN, 1e-9, 'ice: the AI told of the ice grip, with margin')
T.near(ap.lookAheadKv, 0.6 / math.sqrt(0.22 / 0.96), 1e-9, 'ice: a longer look-ahead')
T.near(W.aiParamsFor({ 'wet_ice', 0, 0, 'dry', 0, 0, 0 }).staticFrictionCoefMult,
  0.95 * (0.13 / 0.96) * W.AI_MARGIN, 1e-9, 'wet ice AI grip')
T.check(W.aiParamsFor({ 'packed', 30, -5 }).staticFrictionCoefMult < 0.31, 'packed snow')
T.check(speeding.gripCommand(nil) == 'ai.setParameters({staticFrictionCoefMult = 0.950, lookAheadKv = 0.60})',
  'stock command')
local vars = { baseAggression = 0.35 }
gameplay_traffic.getTrafficVars = function() return vars end
gameplay_traffic.setTrafficVars = function(v) for k, x in pairs(v) do vars[k] = x end end
sent = {}
speeding.winter = { aiParams = function() return ap end, speedFactor = function() return 0.65 end }
speeding.update(1.0, { rules = { country = 'US' } })
local wantMult = string.format('staticFrictionCoefMult = %.3f', ap.staticFrictionCoefMult)
local got = false
for _, c in ipairs(sent) do if c:find(wantMult, 1, true) then got = true end end
T.check(got, 'every AI car told the icy grip')
local n = #sent
speeding.update(1.0, { rules = { country = 'US' } })
T.check(#sent == n + 0 or not sent[#sent]:find('setParameters', 1, true), 'not again while unchanged')
speeding.winter = nil
speeding.update(1.0, { rules = { country = 'US' } })
got = false
for i = n + 1, #sent do if sent[i]:find('staticFrictionCoefMult = 0.950', 1, true) then got = true end end
T.check(got, 'winter gone: stock AI grip back')
-- the planning-horizon patch (stock ai.lua's getMinPlanLen floor) and its fallback cap
local stockText = 'local M = {}\n\n' .. W.AI_STOCK_FN .. '\n\nreturn M\n'
T.check(W.aiPatchLine(stockText) == 3, 'the stock function found: its line')
T.check(W.aiPatchLine(stockText:gsub('\n', '\r\n')) == 3, 'CRLF too')
T.check(W.aiPatchLine(stockText:gsub('max%(0%.2,', 'max(0.25,')) == nil, 'a changed line: not found')
T.check(W.aiPatchLine(nil) == nil, 'no file')
W._setAiText(stockText)
speeding.winter = W
W.force('ice')
local cmd = W.aiPatchCommand(true)
T.check(cmd and cmd:find('beamngEarth_winterAi.apply(3, 0.050)', 1, true), 'patch command with the line')
T.check(W.aiPatchCommand(false):find('apply(nil', 1, true), 'unpatch command')
local cap0 = W.aiSpeedCap(5)
T.near(cap0, math.sqrt(2 * 9.81 * W.aiParams().staticFrictionCoefMult * 20), 1e-9, 'unconfirmed: the fallback cap')
W.aiPatchResult(5, true, true)
T.check(W.aiSpeedCap(5) == nil and W.aiPatchedCar(5) == true, 'confirmed: no cap')
W.aiPatchResult(5, false, true)
T.check(W.aiSpeedCap(5) ~= nil, 'a failed patch: capped')
sent = {}
speeding.update(1.0, { rules = { country = 'US' } })
local sawPatch, sawCap = false, false
for _, c in ipairs(sent) do
  if c:find('beamngEarth_winterAi.apply(3', 1, true) then sawPatch = true end
  local v = tonumber(c:match('ai.setSpeed%(([%d%.]+)%)'))
  if v and v <= cap0 + 0.01 then sawCap = true end
end
T.check(sawPatch and sawCap, 'speeding: the patch sent, the unconfirmed car capped')
W._setAiText('local M = {} return M')
T.check(W.aiPatchCommand(true) == nil, 'pattern absent: no patch command')
W.aiPatchResult(5, nil, false)
T.check(W.aiSpeedCap(5) ~= nil, 'pattern absent: every car capped')
W.force(nil)
speeding.winter = nil
speeding.reset()
W._aggression(true)
T.check(vars.baseAggression == 0.25, 'slippery: traffic aggression 0.25')
W._aggression(false)
T.check(vars.baseAggression == 0.35, 'its own value back')

-- the weather shown (the user, 2026-11-26: "grip should follow the weather shown in game"): wetlook.lua's condition,
-- the wetter of it and the real road; snow and ice keep priority
T.check(W.mergeShown(nil, nil) == nil and W.mergeShown(nil, 'wet')[1] == 'wet' and W.mergeShown(nil, 'wet')[3] == nil,
  'no snowstate: the shown condition, no temperature')
local dryRow = { 'dry', 0, 12, 'dry', 0, 0, 1 }
T.check(W.mergeShown(dryRow, 'wet')[1] == 'wet' and W.mergeShown(dryRow, 'wet')[4] == 'wet'
  and W.mergeShown(dryRow, 'wet')[3] == 12 and dryRow[1] == 'dry', 'a dry real road under a shown storm: wet (a copy)')
T.check(W.mergeShown({ 'salt_wet', 0, 1 }, 'wet')[1] == 'salt_wet' and W.mergeShown({ 'wet', 0, 1 }, 'damp')[1] == 'wet',
  'the real road wetter: kept')
T.check(W.mergeShown({ 'packed', 30, -5 }, 'wet')[1] == 'packed' and W.mergeShown({ 'ice', 0, -2 }, 'wet')[1] == 'ice',
  'snow and ice keep priority')
T.check(W.composeReadout({ 'wet', 0, nil, 'wet', 0, 0, 1 }, nil, nil) == 'Wet road', 'readout without degrees')
-- the AI: margins on a wet road, but no planning-horizon patch and no fallback cap (the 0.2 g plan floor holds)
local wp = W.aiParamsFor({ 'wet', 0, 5 })
T.check(wp and wp.patch == false and W.aiParamsFor({ 'ice', 0, -5 }).patch == true
  and W.aiParamsFor({ 'packed', 30, -5 }).patch == true, 'the patch on snow and ice only')
W.reset()
core_environment.groundModels = models()
calls = {}
speeding.winter, statusbar.extra = nil, nil
W.setShown('wet')
m = byName()
T.check(m.ASPHALT_OLD and m.ASPHALT_OLD.staticFrictionCoefficient == 0.80 and m.ASPHALT_OLD.collisiontype == 12,
  'shown wet, no snowstate: terrain roads wet (ASPHALT_WET)')
T.check(m.ASPHALT and m.ASPHALT.staticFrictionCoefficient == 0.80, 'decks wet')
T.check(m.GRASS == nil and m.SNOW == nil, 'open ground never touched')
T.check(speeding.winter == W and W.speedFactor() == 0.95 and statusbar.extra() == 'Wet road', 'hooks: AI, readout')
T.check(W.aiSpeedCap(5) == nil, 'wet: no fallback cap')
n = #calls
W.update(1.0)
W.update(1.0)
T.check(#calls == n and not W.setShown('wet'), 'steady: no engine calls')
W.setShown('damp')
T.check(byName().ASPHALT_OLD.staticFrictionCoefficient == 0.90, 'damp')
W.setShown(nil)
gms = core_environment.groundModels
m = byName()
T.check(m.ASPHALT_OLD == gms.ASPHALT_OLD.cdata and m.ASPHALT == gms.ASPHALT.cdata, 'dry again: the stock cdata back')
T.check(speeding.winter == nil and statusbar.extra == nil, 'hooks gone')
n = #calls
for _ = 1, 5 do W.update(1.0) end
T.check(#calls == n, 'loaded and dry: nothing')
-- with a snowstate: a dry real road under the shown storm is wet, a snowy one stays snowy
W.setShown('wet')
W._setClass(3)
W.onState(state({ 'dry', 0, 8, 'dry', 0, 0, 1 }, { 'dry', 0, 7, 'dry', 0, 0, 1 }))
T.check(byName().ASPHALT_OLD.staticFrictionCoefficient == 0.80 and W.readout() == 'Wet road, 8\194\176C',
  'snowstate dry + shown wet: wet, the real temperature')
W.onState(state({ 'packed', 40, -5, 'loose', 80, 0, 0.9 }, { 'packed', 40, -5, 'loose', 80, 0, 0.9 }))
T.check(byName().ASPHALT_OLD.staticFrictionCoefficient == 0.31, 'snowstate packed + shown wet: packed')
-- the snowstate goes stale (a server without winter), the shown wet stays
obj.getPosition = function() return pos end
W.onHello()
for _ = 1, 70 do W.update(1.0) end
T.check(byName().ASPHALT_OLD.staticFrictionCoefficient == 0.80 and speeding.winter == W, 'stale: the shown wet stays')
W.reset()

-- Baltimore, 2026-11-28 ("the entire road randomly switches from wet to dry while driving"): an hour after rain the
-- kernel's busy classes are dry (P0-P2) and the side streets wet (P3-P4); the slots and the readout followed the class
-- under the car, so every turn onto another kind of street switched the whole terrain road (one layer). A wet film is
-- now the wettest class's on every class; snow and ice stay per class.
do
  local dryR, wetR = { 'dry', 0, 5, 'dry', 0, 0, 1 }, { 'wet', 0.4, 5, 'wet', 0, 0, 1 }
  local list = { dryR, dryR, dryR, wetR, wetR }
  T.check(W.stableRow(list, 0) == wetR and W.stableRow(list, 2) == wetR and W.stableRow(list, 4) == wetR,
    'a wet film: the wettest class\'s on every class')
  local packed = { 'packed', 40, -5, 'loose', 80, 0, 0.9 }
  local mixed = { wetR, dryR, dryR, packed, packed }
  T.check(W.stableRow(mixed, 3) == packed and W.stableRow(mixed, 1) == wetR and W.stableRow(mixed, 0) == wetR,
    'snow stays its class\'s own; a wet film the wettest film\'s')
  T.check(W.stableRow(nil, 2) == nil and W.stableRow({}, 2) == nil, 'no rows: none')
  local st = { type = 'snowstate', v = 1, lat = 39.28, lon = -76.59, roads = list, bridges = list,
    ground = { 0, 0, 0, 0, 0, 0, 0 } }
  local p0 = W.place()
  W._setClass(0)
  W.onState(st)
  T.check(W.place() == p0 + 1, 'a first state: a new place')
  local f0, r0 = byName().ASPHALT_OLD.staticFrictionCoefficient, W.readout()
  for _, c in ipairs({ 3, 1, 4, 0 }) do
    W._setClass(c)
    W.apply()
    T.check(byName().ASPHALT_OLD.staticFrictionCoefficient == 0.80 and byName().ASPHALT.staticFrictionCoefficient == 0.80
      and W.readout() == r0, 'class P' .. c .. ': the same wet road and readout')
  end
  T.check(f0 == 0.80 and r0 == 'Wet road, 5\194\176C', 'wet on the main road too (' .. tostring(r0) .. ')')
  W.onState({ type = 'snowstate', v = 1, lat = 39.29, lon = -76.60, roads = list, bridges = list, ground = st.ground })
  T.check(W.place() == p0 + 1, 'the next hour\'s state of the place: the same place')
  W.onState({ type = 'snowstate', v = 1, lat = 35.46, lon = -118.77, roads = list, bridges = list, ground = st.ground })
  T.check(W.place() == p0 + 2, 'a teleport\'s state: a new place')
  -- Codex on 17fb1d0e: a teleport drops the origin's state at once (the grip, the readout), and the first state after
  -- it is a new place however near (a 5-25 km teleport refetches without crossing PLACE_M)
  W.onTeleport()
  local gms = core_environment.groundModels
  T.check(select(1, W._state()) == nil and byName().ASPHALT_OLD == gms.ASPHALT_OLD.cdata and W.readout() == '',
    'a teleport: the origin\'s wet road off the grip and the readout')
  W.onState({ type = 'snowstate', v = 1, lat = 35.55, lon = -118.77, roads = list, bridges = list, ground = st.ground })
  T.check(W.place() == p0 + 3 and byName().ASPHALT_OLD.staticFrictionCoefficient == 0.80,
    'the destination\'s state, 10 km on: a new place, its own road')
  W.setShown('wet')
  W.onTeleport()
  T.check(byName().ASPHALT_OLD.staticFrictionCoefficient == 0.80, 'a teleport under the shown rain: wet from it')
  W.setShown(nil)
  W.reset()
end
-- every vehicle's grip helpers: the ABS fix on snow and ice, the wet speed loss on wet roads
local function flags(c, d) return { W.vehicleFlags({ c, 30, -5, c, 30, 0, 1 }, d and { d, 30, -5, d, 30, 0, 1 }, nil) } end
T.check(flags('packed')[1] and not flags('packed')[2], 'packed snow: the ABS fix, not wet')
T.check(flags('ice')[1] and flags('frost')[1] and flags('slush')[1], 'ice, frost, slush: the ABS fix')
T.check(not flags('wet')[1] and flags('wet')[2] and flags('damp')[2] and flags('salt_wet')[2], 'wet roads: the wet loss')
T.check(not flags('dry')[1] and not flags('dry')[2], 'dry: neither')
T.check(flags('dry', 'black_ice')[1], 'a dry road with an icy deck: the ABS fix')
T.check(W.vehicleFlags({ 'dry', 0, -5, 'dry', 0, 0, 1 }, nil, { 50, 2, 6, 0, 0, 10, 5 }), 'snow on the open ground: the fix')
local cmd = W.vehicleCommand(true, false)
T.check(cmd:find("extensions.load('beamngEarth_absFix')", 1, true) and cmd:find('absFix.set(true)', 1, true)
  and cmd:find('setWet(false)', 1, true), 'the command: both flags')
-- the sync: every own vehicle once at a change, again after VEH_RESEND_S, nothing while dry and never sent
local vsent = {}
local function car(id) return { getID = function() return id end, queueLuaCommand = function(_, c) vsent[#vsent + 1] = { id, c } end } end
local cars = { car(1), car(2) }
_G.getAllVehicles = function() return cars end
T.check(W.syncVehicles(0) == 0 and #vsent == 0, 'dry and nothing sent: no loop')
W.force('packed')
T.check(#vsent == 2 and vsent[1][2]:find('absFix.set(true)', 1, true), 'packed snow: both cars told')
local k = #vsent
W.update(1.0)
T.check(#vsent == k, 'unchanged within the resend time: nothing')
for _ = 1, 11 do W.update(1.0) end
T.check(#vsent == k + 2, 'after 10 s: again (a reloaded car)')
cars[3] = car(3)
W.update(1.0)
T.check(vsent[#vsent][1] == 3, 'a new car: told at once')
W.force('wet')
T.check(vsent[#vsent][2]:find('absFix.set(false)', 1, true) and vsent[#vsent][2]:find('setWet(true)', 1, true),
  'wet: the fix off, the wet loss on')
_G.MPVehicleGE = { isOwn = function(id) return id ~= 2 end }
W.force('ice')
local told2 = false
for i = #vsent - 1, #vsent do if vsent[i][1] == 2 then told2 = true end end
T.check(not told2, "BeamMP: another player's car is not told")
_G.MPVehicleGE = nil
W.reset()
T.check(vsent[#vsent][2]:find('absFix.set(false)', 1, true) and vsent[#vsent][2]:find('setWet(false)', 1, true),
  'reset: everything off')
k = #vsent
W.syncVehicles(100)
T.check(#vsent == k, 'all told off: idle')
_G.getAllVehicles = nil

-- tq279 (Codex P2): Weather -> Wet roads off (or a preset / Off shown) keeps the server's rain film off the grip;
-- Winter's snow, slush, frost and ice stay
do
  local wetR, packed = { 'wet', 0.4, 5, 'wet', 0, 0, 1 }, { 'packed', 40, -5, 'salt_wet', 80, 0, 0.9 }
  local d = W.dryFilm(wetR)
  T.check(d[1] == 'dry' and d[4] == 'dry' and wetR[1] == 'wet', 'a wet film dried (a copy)')
  local p = W.dryFilm(packed)
  T.check(p[1] == 'packed' and p[4] == 'dry', 'snow kept, its wet edge dried')
  T.check(W.dryFilm({ 'ice', 0, -5, 'frost', 0, 0, 1 })[1] == 'ice' and W.dryFilm(nil) == nil, 'ice kept; none: none')
  local wx = { WET_GRIP = true, real = true }
  wx.serverWetGrip = function() return wx.WET_GRIP and wx.real end
  local had = rawget(_G, 'beamngEarth_weather')
  _G.beamngEarth_weather = wx
  local roads = {}
  for i = 1, 5 do roads[i] = wetR end
  W.onState({ type = 'snowstate', v = 1, roads = roads, bridges = roads, ground = { 0, 0, 0, 0, 0, 0, 0 } })
  W.apply()
  local wetMu = byName().ASPHALT_OLD.staticFrictionCoefficient
  wx.WET_GRIP = false
  W.apply()
  local offMu = byName().ASPHALT_OLD.staticFrictionCoefficient
  T.check(offMu > wetMu, 'Wet roads off: the server\'s wet rows keep the dry grip (' .. tostring(wetMu) .. ' -> ' ..
    tostring(offMu) .. ')')
  wx.WET_GRIP, wx.real = true, false
  W.apply()
  T.check(byName().ASPHALT_OLD.staticFrictionCoefficient == offMu, 'a preset shown: no real rain film either')
  for i = 1, 5 do roads[i] = packed end
  W.onState({ type = 'snowstate', v = 1, roads = roads, bridges = roads, ground = { 0, 0, 0, 0, 0, 0, 0 } })
  W.apply()
  T.check(byName().ASPHALT_OLD.staticFrictionCoefficient < offMu, 'Winter\'s packed snow stays with it off')
  _G.beamngEarth_weather = had
  W.reset()
end

-- a big city's streets are treated too (wintercity.lua; #1641): its side streets' ice, on bridges as well, is a wet,
-- salted road, gritted where salt no longer works; not in a village, not where nobody salts, never the snow
do
  local C = require('beamngEarth/wintercity')
  local black = { 'black_ice', 0, -4, 'black_ice', 0, 0, 1 }
  local t = C.treat(black)
  T.check(t[1] == 'salt_wet' and t[3] == -4 and black[1] == 'black_ice', 'ice at -4 degC: salted (a copy)')
  t = C.treat({ 'ice', 1, -12, 'ice', 1, 0, 1 })
  T.check(t[1] == 'ice' and t[6] == 1 and C.treat({ 'packed_icy', 30, -4, 'loose', 60, 0, 1 })[6] == 1,
    'too cold for salt, or on packed snow: grit')
  for _, c in ipairs({ 'packed', 'loose', 'slush', 'dusting', 'wet', 'dry' }) do
    local r = { c, 30, -4, c, 30, 0, 1 }
    T.check(C.treat(r) == r, c .. ': as it was')
  end
  T.check(C.treat(nil) == nil, 'no row: none')
  local function town(pop, dist) return { { name = 'A', population = pop, dist = dist } } end
  T.check(C.inside(town(1000000, 10000)) and not C.inside(town(1000000, 11500)), 'a million: about 10.8 km')
  T.check(C.inside(town(1000000, 11500), true) and not C.inside(town(1000000, 12000), true), 'left 1 km further out')
  T.check(C.inside(town(13000000, 19900)) and not C.inside(town(13000000, 20100)), 'at most 20 km')
  T.check(not C.inside(town(99000, 10)) and not C.inside(town(0, 10)) and not C.inside({}) and not C.inside(nil),
    'a smaller town, one without a figure, none')

  local asks, answer = 0, nil
  local iced = W.roadValues(black, 0.12)[1]
  local hadApi, hadObj, hadId = rawget(_G, 'beamngEarth_api'), getObjectByID, be.getPlayerVehicleID
  _G.beamngEarth_api = { toGeo = function() return 55.7, 37.6 end,
    towns = function(_, _, _, fn) asks, answer = asks + 1, fn return asks end }
  local p = { x = 0, y = 0, z = 0 }
  getObjectByID = function() return { getPosition = function() return p end } end
  be.getPlayerVehicleID = function() return 7 end
  road.drivability, road.posted = 0.8, 11.2
  W.reset()
  W._setClass(3)
  local function put(regime, r, d)
    local st = state(r, d)
    st.regime = regime
    W.onState(st)
  end
  local function mu(n) return byName()[n].staticFrictionCoefficient end
  local dry = { 'dry', 0, 3, 'dry', 0, 0, 1 }
  put(3, { 'packed', 40, -5, 'packed', 40, 0, 1 }, dry)
  W.update(1.0)
  T.check(asks == 0, 'no ice on any street: no question')
  put(0, black, black)
  W.update(1.0)
  T.check(asks == 0 and math.abs(mu('ASPHALT') - iced) < 1e-9, 'a climate without salting: no question, the ice stays')
  put(1, black, black)
  W.update(1.0)
  T.check(asks == 0 and math.abs(mu('ASPHALT') - iced) < 1e-9, 'a mild climate (main roads salted only): the same')
  T.check(C.matters({ regime = 2, roads = { black } }) and not C.matters({ regime = 1, roads = { black } }),
    'crews for the side streets from regime 2')
  put(3, dry, black)
  W.update(1.0)
  T.check(asks == 1 and math.abs(mu('ASPHALT') - iced) < 1e-9, 'an iced bridge: the towns asked for, ice until the answer')
  answer({ towns = {}, complete = false })
  W.update(1.0)
  T.check(asks == 1, 'a partial answer: not again at once')
  for _ = 1, 30 do W.update(1.0) end
  T.check(asks == 2, '... but after RETRY_S')
  answer({ towns = town(1300000, 4000), complete = true })
  W.update(1.0)
  T.check(mu('ASPHALT') == 0.72 and mu('ASPHALT_OLD') == 0.96, 'the city: its bridge salted, the dry street dry')
  T.check(not W.readout():find('ice'), 'the readout names no ice (' .. W.readout() .. ')')
  for _ = 1, 60 do W.update(1.0) end
  T.check(asks == 2, 'known and not moved: not asked again')
  p.x = 1600
  W.update(1.0)
  T.check(asks == 3 and mu('ASPHALT') == 0.72, '1.6 km on: asked again, the city kept meanwhile')
  answer({ towns = town(1300000, 30000), complete = true })
  W.update(1.0)
  T.check(math.abs(mu('ASPHALT') - iced) < 1e-9, 'out of the city: ice')
  p.x = 3300
  W.update(1.0)
  local late = answer
  W.onTeleport()
  late({ towns = town(1300000, 10), complete = true })
  put(3, dry, black)
  T.check(math.abs(mu('ASPHALT') - iced) < 1e-9, 'an answer for the place left by a teleport: not taken')
  W.reset()
  _G.beamngEarth_api, getObjectByID, be.getPlayerVehicleID = hadApi, hadObj, hadId
end

T.done('test_winter')
