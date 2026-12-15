-- luajit mod/tests/test_plumes.lua  (power plants' steam plumes, plumes.lua; its maths ported from devo343's Earth Power
-- Plants add-on, used with their permission): the path against wind, cold and humidity, the spring, the wind history,
-- one plume per id across owners, owner replace / drop, rebase, the per-frame budget, active(), closed plants.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')

scenetree.MissionGroup = S.newObject('SimGroup')
log = function() end
-- the stock datablocks the near steam uses (content/art_shapes.zip, art/datablocks): present in the stub world
for _, n in ipairs({ 'BNGP_60', 'BNGP_waterfallsteam', 'lightExampleEmitterNodeData1' }) do
  local d = S.newObject('ParticleEmitterData'); d:registerObject(n)
end
local tod = 0                  -- noon
core_environment = { getGroundWind = function() return vec3(0, 0, 0) end,
  getTimeOfDay = function() return { time = tod } end }

local P = require('beamngEarth/plumes')

------------------------------------------------------------------------------------------
-- pure maths

-- the path: a calm day rises tall and short downwind; a gale lays it low and long
local calm = P.plumePath(0, 150, 36, 1100, 7, 12, 1)
local gale = P.plumePath(15, 150, 36, 1100, 7, 12, 1)
T.check(#calm == 12 and #gale == 12, 'K slots')
T.check(calm[12][2] > 700 and calm[12][1] < 200, ('calm: a tall column (%.0f up, %.0f along)'):format(calm[12][2], calm[12][1]))
T.check(gale[12][1] > 3 * gale[12][2], ('gale: laid over (%.0f along, %.0f up)'):format(gale[12][1], gale[12][2]))
for i = 2, 12 do
  T.check(calm[i][4] > calm[i - 1][4] and calm[i][3] >= calm[i - 1][3] - 1e-9, 'slots along the path, growing ' .. i)
end
local mid = P.plumePath(6, 150, 36, 1100, 7, 12, 1)
T.check(mid[12][1] > calm[12][1] and mid[12][1] < gale[12][1], 'a stronger wind bends it further')
-- the shear: the wind aloft is stronger than at the mouth, never more than 2.4 times
T.check(P.windAt(5, 300) > P.windAt(5, 20) and P.windAt(5, 1e6) <= 12 + 1e-9, 'wind profile: sheared, held')

-- the cold factor (EPP's table) and the humidity factor
T.near(P.coldFactor(10), 1, 1e-12, 'cold factor 1 at 10 C')
T.near(P.coldFactor(-10), 1.9, 1e-12, 'cold factor -10 C')
T.near(P.coldFactor(-50), 2.9, 1e-12, 'cold factor held below -30 C')
T.near(P.coldFactor(40), 0.45, 1e-12, 'cold factor held above 35 C')
T.near(P.coldFactor(nil), 1, 1e-12, 'no temperature: 10 C')
T.near(P.humidFactor(70), 1, 1e-12, 'humidity neutral at 70 %')
T.check(P.humidFactor(30) < 1 and P.humidFactor(95) > 1, 'dry air shorter, humid air longer')
T.near(P.humidFactor(5), 0.7, 1e-12, 'humidity factor clamped dry')
T.near(P.humidFactor(100), 1.3, 1e-12, 'humidity factor clamped wet')
T.near(P.humidFactor(nil), 1, 1e-12, 'no humidity: neutral')
T.near(P.relHumidity(20, 20), 100, 1e-9, 'dew point at the temperature: saturated')
local rh = P.relHumidity(20, 10)
T.check(rh > 50 and rh < 56, ('20 C, dew point 10 C: about 52 %% (%.1f)'):format(rh))
T.check(P.relHumidity(20, nil) == nil, 'no dew point: no humidity')

-- the plume's size: colder and more humid longer and wider; flue gas grows less; cold-only vapour fades when warm
local L10 = P.plumeSize(1000, 1, 1, false, 10, 70)
local Lcold, gcold = P.plumeSize(1000, 1, 1, false, -10, 70)
local Ldry = P.plumeSize(1000, 1, 1, false, 10, 25)
local Lwet = P.plumeSize(1000, 1, 1, false, 10, 98)
T.near(L10, 1000, 1e-9, 'neutral: its base length')
T.check(Lcold > 1.8 * L10 and gcold > 1, 'cold: longer and wider')
T.check(Ldry < L10 and Lwet > L10, 'dry shorter, humid longer')
local Lflue = P.plumeSize(1000, 0.5, 1, false, -10, 70)
T.check(Lflue < Lcold and Lflue > L10, 'flue gas grows less in the cold')
local Lhot = P.plumeSize(1000, 1, 1, false, 40, 10)
T.check(Lhot >= 300 - 1e-9, 'never below 0.3 of its base')
T.check(P.plumeSize(1000, 1, 1, true, 20, 70) < P.plumeSize(1000, 1, 1, true, -5, 70) / 3, 'vapour short when warm')
T.near(P.coldVis(12), 0, 1e-12, 'vapour invisible above 8 C')
T.near(P.coldVis(-5), 1, 1e-12, 'vapour full below -2 C')

-- the stretch: more downwind and in a stronger wind
local s0 = P.stretch(0, 1)
local s1, f1 = P.stretch(12, 1)
T.check(s0 == 1 and s1 > 1.8 and f1 < 0.8, 'stretch with wind and distance')

-- the spring converges, without overshoot from rest, and keeps its speed continuous
local x, v = 0, 0
for _ = 1, 1200 do x, v = P.spring(x, v, 10, 2 / 3, 1 / 60) end
T.near(x, 10, 1e-3, 'spring reaches its target')
local x2, mx = 0, 0
v = 0
for _ = 1, 600 do x2, v = P.spring(x2, v, 10, 2 / 3, 1 / 60); mx = math.max(mx, x2) end
T.check(mx <= 10 + 1e-9, 'critically damped: no overshoot')
local xa, va = P.spring(0, 0, 10, 1, 0.5)
local xb, vb = P.spring(0, 0, 10, 1, 0.25)
xb, vb = P.spring(xb, vb, 10, 1, 0.25)
T.near(xa, xb, 1e-12, 'exact over dt (two half steps = one step)')
T.near(va, vb, 1e-12, 'its speed too')

-- the wind history
local hist = { { 0, 1, 0 }, { 10, 0, 1 }, { 20, -1, 0 } }
local hx, hy = P.windAgo(hist, 20, 5)
T.near(hx, -0.5, 1e-12, 'windAgo interpolates x')
T.near(hy, 0.5, 1e-12, 'windAgo interpolates y')
hx = P.windAgo(hist, 20, 100)
T.near(hx, 1, 1e-12, 'older than the history: the oldest')
hx = P.windAgo(hist, 25, 0)
T.near(hx, -1, 1e-12, 'now: the newest')
T.check(P.windAgo({}, 0, 0) == nil, 'no history: nil')

-- the streak: a steady wind lays it straight downwind; a turn bends the fresh steam first
local per = P.slotPeriods(mid)
local east = P.streakPoints(mid, per, function() return 5, 0 end, 0)
T.check(math.abs(east[#east][2]) < 1e-6 and east[#east][1] > 0, 'steady east wind: straight east')
local turned = P.streakPoints(mid, per, function(ago) if ago < 5 then return 0, 5 end return 5, 0 end, 0)
T.check(turned[1][2] > 0 and math.abs(turned[1][2]) > math.abs(turned[1][1]) * 0.5, 'a turn bends the mouth first')
T.check(math.abs(turned[#turned][2]) < 0.2 * turned[#turned][1], 'the old steam keeps its line')
local calmStreak = P.streakPoints(mid, per, function() return nil end, 90)
T.check(calmStreak[3][2] > 0 and math.abs(calmStreak[3][1]) < 1e-6, 'calm: the fallback heading')

-- billows hand over: two per slot half a phase apart, their alphas summing to a near-steady whole
for f = 0, 0.95, 0.05 do
  local _, _, a1 = P.billowShape(mid, 3, f)
  local _, _, a2 = P.billowShape(mid, 3, (f + 0.5) % 1)
  T.check(a1 + a2 > 0.95 and a1 + a2 < 1.9, ('hand-over steady at %.2f: %.2f'):format(f, a1 + a2))
end
local _, _, aEnd = P.billowShape(mid, #mid, 0.95)
T.check(aEnd < 0.1, 'the last slot dissolves')

-- levels by distance with hysteresis
local m0, n0, l0 = P.plumeMode(12, 5000, 40000, nil)
local m2, n2, l2 = P.plumeMode(12, 50000, 40000, nil)
T.check(m0 == 'anim' and n0 == 12 and l0 == 0 and m2 == 'still' and n2 == 6 and l2 == 2, 'levels by distance')
local _, _, lh = P.plumeMode(12, 16000, 40000, 0)
T.check(lh == 0, 'hysteresis: 1 km past the line keeps the level')
T.check(P.billowAge(0) == 'y' and P.billowAge(0.3) == 'm' and P.billowAge(0.6) == 'o' and P.billowAge(0.9) == 't', 'ages')

-- steam by kind and fuel
T.check(P.steamOf('tower', 'N') == 'n' and P.steamOf('tower', 'C') == 'c' and P.steamOf('tower', 'T') == 't', 'towers')
T.check(P.steamOf('stack', 'C') == 'f' and P.steamOf('stack', 'G') == 'v' and P.steamOf('stack', 'N') == nil, 'stacks')
T.check(P.steamOf('cells', 'G') == 'g' and P.steamOf('cells', 'B') == 'c' and P.steamOf('cells', 'T') == 't', 'cells')
T.check(P.geometry('stack', 'G', 2).coldOnly == true and P.geometry('tower', 'N', 38).L > P.geometry('tower', 'C', 38).L,
  'gas stack vapour cold-only; nuclear the biggest')
T.check(P.dayShare(0) == 1 and P.dayShare(0.5) == 0, 'day share')

------------------------------------------------------------------------------------------
-- the module

local function statics() return S.liveOf('TSStatic') end
local function emitters() return S.liveOf('ParticleEmitterNode') end
local wx = { ms = 0, from = 270, tempC = 10, dewC = nil }
beamngEarth_weather = { current = function()
  return { wind = { ms = wx.ms, fromDeg = wx.from }, tempC = wx.tempC, dewC = wx.dewC }
end }
core_environment.getGroundWind = nil       -- (the message's wind)

T.check(not P.active(), 'no sources: not active')
local frames = 0
local function run(n, camX, dt)
  for _ = 1, n do
    if P.active() then P.update(dt or 1 / 60, camX or 0, 0, 0) end
    frames = frames + 1
    T.check(P.status().movesLastFrame <= P.status().budget, 'budget never exceeded')
  end
end

P.setQuality('low')
local TOWER = function(id, x) return { id = id, x = x, y = 0, z = 120, r = 30, kind = 'tower', fuel = 'N' } end
P.setSources('near', { TOWER('p1', 1000), TOWER('p2', 1300), { id = 'gone', x = 0, y = 500, z = 100, r = 30,
  kind = 'tower', fuel = 'C', closed = true } })
T.check(P.active(), 'sources: active')
T.check(P.status().plumes == 2, 'the closed plant: no plume')
run(3)
T.check(#statics() > 0, 'billows made')
run(240)
local st = P.status()
T.check(st.building == 0 and st.shown == 2, 'both plumes made within the budget')
T.check(st.billows == #statics(), 'every billow an object: ' .. st.billows)
T.check(st.maxMoves <= P.TIERS.low.budget, 'the low budget held: ' .. st.maxMoves)
for _, o in ipairs(statics()) do
  T.check(o.fields.collisionType == 'None' and o.fields.shapeName:find('/power_plants/plumes/bne_plume_n_', 1, true),
    'render only, a shipped nuclear billow: ' .. tostring(o.fields.shapeName))
end
T.check((S.calls.reloadCollision or 0) == 0, 'never a collision rebuild')
T.check((S.calls.loadJsonMaterialsFile or 0) == 1, 'the materials loaded once (not found: not a level start)')
T.check(#emitters() == 2 * P.TIERS.low.emitPerTower and emitters()[1].fields.emitter == 'BNGP_60', 'stock near steam: '
  .. #emitters())
T.check(#emitters() <= P.TIERS.low.maxEmitters, 'emitter cap')

-- the same id from another owner (a far copy): still one plume
local before = #statics()
P.setSources('far', { TOWER('p1', 1000), TOWER('p3', 30000) })
run(240)
T.check(P.status().plumes == 3, 'p1 deduped across owners: 3 plumes')
T.check(P.status().billows == #statics() and #statics() > before, 'p3 made, p1 once')
-- dropping the near owner keeps p1 (the far copy), drops p2
P.dropOwner('near')
run(60)
T.check(P.status().plumes == 2 and P._plume('p1') and not P._plume('p2'), 'owner dropped: p1 kept by far, p2 gone')
T.check(P.status().billows == #statics(), 'p2\'s objects deleted')
-- replace: far's list now only p3
P.setSources('far', { TOWER('p3', 30000) })
T.check(P.status().plumes == 1 and not P._plume('p1'), 'replace drops what the new list lacks')
run(30)
T.check(P.status().billows == #statics(), 'objects follow')

-- a repeat of the same list touches nothing (no emitter churn)
P.setSources('a', { TOWER('q1', 500) })
run(240)
local em = emitters()[1]
local made = P.status().built
P.setSources('a', { TOWER('q1', 500) })
run(10)
T.check(emitters()[1] == em and P.status().built == made, 'the same sources again: nothing made again')

-- moves: the plume moves frame to frame (it animates); the budget holds over many plumes
local q = P._plume('q1')
local o1 = scenetree.findObjectById(q.bill[3].id)
local z0 = o1.pos.z
run(30)
T.check(o1.pos.z ~= z0, 'billows move')
local many = {}
for i = 1, 20 do many[#many + 1] = TOWER('m' .. i, 2000 + i * 400) end
P.setSources('many', many)
run(600)
st = P.status()
T.check(st.shown <= P.TIERS.low.maxPlumes, 'at most maxPlumes shown: ' .. st.shown)
T.check(st.maxMoves <= P.TIERS.low.budget, 'budget held with many: ' .. st.maxMoves)
-- every shown plume gets moved (round robin: none starves)
local lastSeen = {}
for _ = 1, 60 do
  run(1)
  for i = 1, 20 do
    local p = P._plume('m' .. i)
    if p and p.shown and p.complete then lastSeen[i] = p.lastAnim end
  end
end
local newest, starving, seen = -math.huge, 0, 0
for _, t in pairs(lastSeen) do newest = math.max(newest, t) end
for i, t in pairs(lastSeen) do
  local p = P._plume('m' .. i)
  if p.mode == 'anim' then
    seen = seen + 1
    if newest - t > 0.6 then starving = starving + 1 end
  end
end
T.check(seen >= 4 and starving == 0, ('no moving plume starves (%d moving, %d behind)'):format(seen, starving))

-- weather: wind turns the plume downwind, cold lengthens it
wx.ms, wx.from = 8, 270            -- from the west: blows towards +x
run(1200, 0, 1 / 30)
q = P._plume('q1')
T.check(q.plan[#q.plan][1] > 300 and math.abs(q.plan[#q.plan][2]) < 0.3 * q.plan[#q.plan][1], 'west wind: east')
local lenWarm = q.cur[#q.cur][4]
wx.tempC = -15
run(2400, 0, 1 / 30)
T.check(q.cur[#q.cur][4] > 1.5 * lenWarm, ('cold lengthens: %.0f -> %.0f'):format(lenWarm, q.cur[#q.cur][4]))
local w = P._wind()
T.check(w.tempC < -10 and w.ms > 7, 'the wind and temperature followed')
-- the game's ground wind (gusts and veer) wins over the message's
core_environment.getGroundWind = function() return vec3(0, 6, 0) end
run(2400, 0, 1 / 30)
local fresh = q.plan[3]
T.check(fresh[2] > 0 and math.abs(fresh[1]) < 0.3 * fresh[2], 'ground wind north: the fresh steam goes north')
core_environment.getGroundWind = function() return nil end
local vx0 = P.readWeather()
T.check(vx0 == 8 or math.abs(vx0 - 8) < 1e-9, 'no ground wind: the message\'s')
core_environment.getGroundWind = nil
-- instanceColor written only when a billow's quantised alpha changed
T.check((S.calls.updateInstanceRenderData or 0) < 0.6 * (S.calls.setPosRot or 0),
  ('alpha writes %d of %d moves'):format(S.calls.updateInstanceRenderData or 0, S.calls.setPosRot or 0))

-- rebase: everything moved by xf, state kept
local xBefore = o1.pos.x
local phBefore = q.bill[3].ph
local cntBefore = #statics()
P.transform({ apply = function(_, x, y, z) return x - 1000, y + 50, z end })
T.check(math.abs(o1.pos.x - (xBefore - 1000)) < 1e-6, 'a rebase moves the billows')
T.check(q.bill[3].ph == phBefore and #statics() == cntBefore, 'state kept, nothing made again')
T.check(q.rec.x == -500 and q.rec.y == 50, 'its source moved')
-- a rotating rebase turns the streak and the wind with it
local px, py = q.plan[#q.plan][1], q.plan[#q.plan][2]
local hl = P._hist()[#P._hist()]
local hvx, hvy = hl[2], hl[3]
P.transform({ apply = function(_, x, y, z) return -y, x, z end })   -- (90 degrees counter-clockwise)
T.check(math.abs(q.plan[#q.plan][1] + py) < 1e-6 and math.abs(q.plan[#q.plan][2] - px) < 1e-6, 'streak turned')
T.check(math.abs(hl[2] + hvy) < 1e-9 and math.abs(hl[3] - hvx) < 1e-9, 'history turned too')

-- night: no near particle steam
tod = 0.5
run(120)
T.check(#emitters() == 0, 'no particle steam at night')
tod = 0

-- quality tiers: high allows more
P.setQuality('high')
run(600)
T.check(P.status().shown > P.TIERS.low.maxPlumes, 'high shows more plumes: ' .. P.status().shown)
T.check(P.status().maxMoves <= P.TIERS.high.budget, 'high budget held')

-- disabled: every object gone at once, not active; on again: made again
P.setEnabled(false)
T.check(#statics() == 0 and #emitters() == 0, 'off: every object gone')
T.check(not P.active(), 'off: not active')
local setPosRots = S.calls.setPosRot or 0
P.update(1 / 60, 0, 0, 0)
T.check((S.calls.setPosRot or 0) == setPosRots, 'off: update does nothing')
P.setEnabled(true)
run(120)
T.check(#statics() > 0, 'on again: made again')

-- reset: everything gone
P.reset()
T.check(#statics() == 0 and #emitters() == 0 and not P.active() and P.status().sources == 0, 'reset: all gone')

-- a gas stack's vapour: only in the cold
P.setQuality('medium')
P.setSources('g', { { id = 'gs', x = 100, y = 0, z = 60, r = 2, kind = 'stack', fuel = 'G' } })
wx.tempC = 20
run(120)
T.check(#statics() == 0, 'warm: no vapour from a gas stack')
wx.tempC = -5
run(2400, 0, 1 / 30)
T.check(#statics() > 0 and #emitters() == 0, 'cold: vapour (no particle steam on a stack)')
P.reset()

-- determinism: the same sources and frames give the same placements
local function trace()
  P.reset()
  wx.ms, wx.from, wx.tempC, wx.dewC = 5, 200, 4, 0
  P.setSources('x', { TOWER('d1', 800), { id = 'd2', x = 3000, y = 200, z = 30, r = 15, kind = 'cells', fuel = 'G' } })
  for _ = 1, 400 do P.update(1 / 60, 0, 0, 0) end
  local out = {}
  for _, id in ipairs({ 'd1', 'd2' }) do
    for _, b in ipairs(P._plume(id).bill) do
      local o = scenetree.findObjectById(b.id)
      -- (its scale too, as given to setScale: the stub copies it at the call, the engine's way)
      local sc = o.scale or { x = 0, y = 0, z = 0 }
      out[#out + 1] = ('%.9f %.9f %.9f %s %.9f %.9f %.9f'):format(o.pos.x, o.pos.y, o.pos.z, o.fields.instanceColor,
        sc.x, sc.y, sc.z)
    end
  end
  return table.concat(out, '\n')
end
local t1 = trace()
T.check(#t1 > 0 and t1 == trace(), 'deterministic placements')
-- the billows' scales differ (one scale for all, a constant or one kept vector read back, fails: Codex tq549 r1 P3)
do
  local seen, n = {}, 0
  for line in t1:gmatch('[^\n]+') do
    local sc = line:match('(%S+ %S+ %S+)$')
    if sc and not seen[sc] then seen[sc] = true; n = n + 1 end
  end
  T.check(n > 1, ('billow scales: %d different'):format(n))
end
-- golden: the trace (positions, colours, scales) as the code before tq549 placed them (aaf350584's plumes.lua, a new
-- vec3 a move). NOT RECORDED YET: red until recorded with RECORD=1 on aaf350584's plumes.lua, never this code's
local function fnv(str)
  local h = 2166136261
  for i = 1, #str do h = bit.bxor(h, str:byte(i)); h = bit.tobit(h * 16777619) end
  return h
end
local PLUME_GOLDEN = nil
if os.getenv('RECORD') == '1' then print(('GOLDEN plumes trace: %d bytes, hash %d'):format(#t1, fnv(t1))) end
T.check(PLUME_GOLDEN ~= nil and fnv(t1) == PLUME_GOLDEN, ('placements and scales as before tq549 (hash %d)')
  :format(fnv(t1)))

-- the live animation's garbage (tq549): a billow's move takes no new vec3 of plumes.lua's (the engine copies the scale
-- it is given, as trees.lua's itemVec), so a plume in view makes none a frame (the stub objects' own copies not counted)
do
  local realVec3, made = vec3, 0
  vec3 = function(...)
    if (debug.getinfo(2, 'S').source or ''):find('plumes.lua', 1, true) then made = made + 1 end
    return realVec3(...)
  end
  local moves0 = S.calls.setPosRot or 0
  for _ = 1, 120 do P.update(1 / 60, 0, 0, 0) end
  local moves = (S.calls.setPosRot or 0) - moves0
  vec3 = realVec3
  T.check(moves > 100 and made == 0, ('a plume in view: %d billow moves, %d vec3 made by plumes.lua'):format(moves, made))
  T.check(t1 == trace(), 'deterministic placements, the same as before the check')
end

T.done('test_plumes')
