-- luajit mod/tests/test_wintergrip.lua  (winter road details: wintergrip.lua, its modules and the in-car part, against
-- stand-ins for the game and the mod's own winter.lua)
local dir = (((arg and arg[0]) or ''):match('^(.*)[/\\]') or '.')
package.path = dir .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. dir .. '/../beamng_earth/lua/vehicle/extensions/?.lua;' .. package.path

local passed, failed = 0, 0
local function check(name, ok, info)
  if ok then passed = passed + 1 else failed = failed + 1 print('FAIL ' .. name .. (info and (': ' .. tostring(info)) or '')) end
end
local function near(a, b, eps) return math.abs(a - b) <= (eps or 1e-6) end

function log() end

------------------------------------------------------------------------------------------------------------------------
-- tune: against Earth's winter.lua

package.preload['beamngEarth/i18n'] = function() return { revision = 0, critical = function(_, _, fallback) return fallback end } end
local W = require('beamngEarth/winter')
local applies = 0
W.apply = function() applies = applies + 1 return 0 end     -- (no engine here)
local tune = require('beamngEarth/wintergrip/tune')

local origPacked = { W.SLOTS.packed[1], W.SLOTS.packed[2] }
local origIce = { W.iceFriction(-5) }
local origDwell = W.CLASS_DWELL_S
check('earth packed as known', near(origPacked[1], 0.31))

tune.configure('winter', 1, true, 2)
check('attach', tune.attach(W))
check('packed retuned', near(W.SLOTS.packed[1], 0.31) and near(W.SLOTS.packed[2], 0.27), W.SLOTS.packed[1])
check('slot rest kept', W.SLOTS.packed[6] == 'SNOW' and near(W.SLOTS.packed[3], 0.55))
local s5 = W.iceFriction(-5)
check('ice near 0 as measured', s5 > 0.17 and s5 < 0.22, s5)
check('ice -15', near(W.iceFriction(-15), 0.27), W.iceFriction(-15))
check('dwell', W.CLASS_DWELL_S == 2)
check('apply called', applies > 0)

-- roadValues through Earth's own code: packed row, ice row, cold dry row, warm dry row
local v = W.roadValues({ 'packed', 0, -6, 'packed', 0, 0, 1 }, 0)
check('roadValues packed', v and near(v[1], 0.31), v and v[1])
v = W.roadValues({ 'dry', 0, -4, 'dry', 0, 0, 1 }, 0)
check('cold dry -4', v and near(v[1], 0.86 - 0.10 * 7 / 23, 1e-6) and v[6] == 'ASPHALT', v and v[1])
v = W.roadValues({ 'dry', 0, 3, 'dry', 0, 0, 1 }, 0)
check('cold dry warm end', v and near(v[1], 0.86) and near(v[2], 0.62), v and v[1])
v = W.roadValues({ 'dry', 0, -25, 'dry', 0, 0, 1 }, 0)
check('cold dry cold end', v and near(v[1], 0.76) and near(v[2], 0.56), v and v[1])
local cd2 = tune.coldDryValues('winter', 1, -4, 200)
check('cold loss 200', near(cd2[1], 0.96 - 2 * (0.96 - (0.86 - 0.10 * 7 / 23)), 1e-6), cd2[1])
check('cold loss 0', near(tune.coldDryValues('winter', 1, -4, 0)[1], 0.96))
check('warm dry stock', W.roadValues({ 'dry', 0, 12, 'dry', 0, 0, 1 }, 0) == nil)
check('dry without temperature stock', W.roadValues({ 'dry', 0, nil, 'dry', 0, 0, 1 }, 0) == nil)
-- Earth's AI margins follow (aiParamsFor uses M.roadValues)
local ai = W.aiParamsFor({ 'packed', 0, -6, 'packed', 0, 0, 1 })
check('ai margins follow', ai and near(ai.staticFrictionCoefMult, 0.95 * 0.31 / 0.96, 1e-3), ai and ai.staticFrictionCoefMult)
-- the gritted floor
v = W.roadValues({ 'ice', 0, -5, 'ice', 0, 1, 1 }, 0)
check('grit on ice', v and near(v[1], 0.30), v and v[1])
v = W.roadValues({ 'packed', 0, -30, 'packed', 0, 1, 1 }, 0)
check('grit on packed snow bites', v and near(v[1], 0.37), v and v[1])
-- snow and ice in hard frost
check('frost gain: none warm', tune.coldGain('packed', -2) == 1 and tune.coldGain('packed', nil) == 1)
check('frost gain: none on wet', tune.coldGain('wet', -12) == 1 and tune.coldGain('slush', -12) == 1)
check('frost gain: full at -15', near(tune.coldGain('packed_icy', -15), 1.25) and near(tune.coldGain('packed_icy', -30), 1.25))
check('frost gain: -9 halfway', near(tune.coldGain('packed', -9), 1.06), tune.coldGain('packed', -9))
tune.setColdSnow(true)
v = W.roadValues({ 'packed_icy', 0, -12, 'packed_icy', 0, 0, 1 }, 0)
check('icy packed snow at -12 grips better', v and near(v[1], 0.23 * 1.1875, 1e-6) and near(v[2], 0.195 * 1.1875, 1e-6), v and v[1])
v = W.roadValues({ 'packed_icy', 0, -1, 'packed_icy', 0, 0, 1 }, 0)
check('... near 0 as the slot', v and near(v[1], 0.23), v and v[1])
ai = W.aiParamsFor({ 'packed', 0, -15, 'packed', 0, 0, 1 })
check('... the AI\'s margins follow', ai and near(ai.staticFrictionCoefMult, 0.95 * 0.31 * 1.12 / 0.96, 1e-3), ai and ai.staticFrictionCoefMult)
v = W.roadValues({ 'packed_icy', 0, -5, 'packed_icy', 0, 1, 1 }, 0)
check('grit is not multiplied by the frost', v and near(v[1], 0.30), v and v[1])
v = W.roadValues({ 'black_ice', 0, -30, 'black_ice', 0, 1, 1 }, 0)
check('black ice in hard frost, gritted: at least the grit', v and near(v[1], 0.30), v and v[1])
-- in every condition and temperature: between ice and a dry road, never worse in deeper frost (dry asphalt aside)
for _, pre in ipairs({ 'winter', 'studded' }) do
  tune.configure(pre, 1, true, 2)
  for cond in pairs(W.SLOTS) do
    local last, ok = 0, true
    for tc = 0, -45, -1 do
      local x = W.roadValues({ cond, 5, tc, cond, 0, 0, 1 }, 0)
      if not (x and x[1] >= 0.1 and x[1] <= 0.96 and x[2] < x[1] and x[1] >= last - 1e-9) then ok = false end
      last = x and x[1] or 0
    end
    check('real range ' .. pre .. ' ' .. cond, ok, last)
  end
  local function at(c, tc) return W.roadValues({ c, 5, tc, c, 0, 0, 1 }, 0)[1] end
  for _, tc in ipairs({ -1, -10, -35 }) do
    check('order ' .. pre .. tc, at('wet_ice', tc) <= at('packed_icy', tc) and at('packed_icy', tc) < at('packed', tc)
      and at('packed', tc) < at('wet', tc) and at('wet', tc) < at('damp', tc))
  end
end
tune.configure('winter', 1, true, 2)
tune.setColdSnow(false)
v = W.roadValues({ 'packed_icy', 0, -12, 'packed_icy', 0, 0, 1 }, 0)
check('... off: no frost gain', v and near(v[1], 0.23), v and v[1])

-- a big city: salted streets
do
  local C = require('beamngEarth/wintergrip/city')
  check('city: Moscow to the MKAD', C.reach(13000000) == 20000 and C.reach(20000000) == 20000)
  check('city: a million one', C.reach(1250000) > 10000 and C.reach(1250000) < 12000, C.reach(1250000))
  check('city: a small town none', C.reach(60000) == 0 and C.reach(0, 'town') == 0 and C.reach(0, 'city') > 0)
  local T = { { name = 'Moscow', population = 13000000, dist = 18000 }, { name = 'Vidnoye', population = 60000, dist = 2000 } }
  check('city: in it at the edge', C.pick(T) == 'Moscow')
  T[1].dist = 20500
  check('city: out past it, held a little', C.pick(T) == nil and C.pick(T, 'Moscow') == 'Moscow')
  local r = { 'black_ice', 0.6, -1, 'dusting', 2, 0, 1 }
  local t = tune.cityRow(r)
  check('city: black ice salted', t[1] == 'salt_wet' and t[3] == -1 and t == tune.cityRow(r) and r[1] == 'black_ice')
  local f = tune.cityRow({ 'black_ice', 0.6, -20, 'dusting', 2, 0, 1 })
  check('city: in hard frost gritted', f[1] == 'black_ice' and f[6] == 1)
  local d = { 'dry', 0, -1, 'dry', 0, 0, 1 }
  check('city: a dry road as it is', tune.cityRow(d) == d)
  local roads = { d, d, r, r, r }
  check('city: off, Earth\'s ice', W.stableRow(roads, 2)[1] == 'black_ice')
  tune.setCity(true)
  check('city: the side street salted, the main road still dry', W.stableRow(roads, 2)[1] == 'salt_wet' and W.stableRow(roads, 0)[1] == 'dry')
  local x = W.roadValues(W.stableRow(roads, 2), 0)
  check('city: a wet road\'s grip', x and near(x[1], 0.72), x and x[1])
  tune.setCity(false)
  -- the question to Earth
  local ask, reply = 0, nil
  beamngEarth_api = { toGeo = function() return 55.6, 37.7 end, towns = function(_, _, _, cb) ask = ask + 1; reply = cb return 1 end }
  C.reset()
  check('city: unknown until answered', C.update(0, 0, 1) == nil and ask == 1)
  C.update(0, 0, 5)
  check('city: asked once', ask == 1)
  T[1].dist = 15000
  reply({ towns = T, complete = false })
  check('city: known', C.update(0, 0, 6) == 'Moscow')
  C.update(0, 0, 40)
  check('city: a partial answer asked again', ask == 2)
  reply({ towns = {}, complete = false })
  check('city: kept meanwhile', C.update(0, 0, 41) == 'Moscow')
  C.update(5000, 0, 42)
  reply({ towns = {}, complete = true })
  check('city: left', C.update(5000, 0, 43) == nil and ask == 3)
  C.reset(); beamngEarth_api = nil
end
check('black ice over smooth ice, under packed snow', W.SLOTS.black_ice[1] > W.iceFriction(-1) and W.SLOTS.black_ice[1] < W.SLOTS.packed[1])

-- multiplier, capped at dry
tune.configure('winter', 1.5, true, 2)
check('mult', near(W.SLOTS.packed[1], 0.465), W.SLOTS.packed[1])
check('mult cap', W.SLOTS.damp[1] <= 0.96 and W.SLOTS.damp[2] <= 0.67)
-- studded
tune.configure('studded', 1, true, 2)
check('studded packed', near(W.SLOTS.packed[1], 0.33))
-- earth preset: Earth's values, no cold dry
tune.configure('earth', 1, true, 2)
check('earth preset', near(W.SLOTS.packed[1], origPacked[1]))
check('earth no cold dry', W.roadValues({ 'dry', 0, -4, 'dry', 0, 0, 1 }, 0) == nil)
-- detach: everything back
tune.configure('winter', 1.2, true, 2)
tune.detach()
check('detach slots', near(W.SLOTS.packed[1], origPacked[1]) and near(W.SLOTS.packed[2], origPacked[2]))
check('detach ice', near(W.iceFriction(-5), origIce[1]))
check('detach roadValues', W.roadValues({ 'dry', 0, -4, 'dry', 0, 0, 1 }, 0) == nil)
check('detach dwell', W.CLASS_DWELL_S == origDwell)
-- winter.lua's own gain of ice in hard frost: off under a preset (which has its own), there without one
do
  local gain, icy = W.COLD_GAIN, { 'packed_icy', 0, -20, 'packed_icy', 0, 0, 1 }
  local own = W.roadValues(icy, 0)[1]
  tune.configure('winter', 1, true, 2)
  tune.setColdSnow(true)
  tune.attach(W)
  check('frost gain once, not twice', near(W.roadValues(icy, 0)[1], 0.23 * 1.25, 1e-6), W.roadValues(icy, 0)[1])
  tune.configure('earth', 1, true, 2)
  check('without a preset winter.lua\'s own', W.COLD_GAIN == gain and near(W.roadValues(icy, 0)[1], own), W.roadValues(icy, 0)[1])
  tune.configure('winter', 1, true, 2)
  tune.detach()
  check('detach: its gain back', W.COLD_GAIN == gain and near(W.roadValues(icy, 0)[1], own))
end
-- currentRow from Earth's public functions
tune.configure('winter', 1, true, 2)
tune.attach(W)
W.onState({ roads = { { 'dry', 0, -3, 'dry', 0, 0, 1 }, { 'dry', 0, -3, 'dry', 0, 0, 1 }, { 'packed', 20, -3, 'packed', 0, 0, 1 },
  { 'packed', 20, -3, 'packed', 0, 0, 1 }, { 'loose', 40, -3, 'loose', 0, 0, 1 } }, ground = { 50, 2 }, lat = 55, lon = 37 })
local row = tune.currentRow(W)
check('current row', type(row) == 'table' and row[1] == 'packed', row and row[1])
tune.detach()

------------------------------------------------------------------------------------------------------------------------
-- patches

local P = require('beamngEarth/wintergrip/patches')
check('category clear', P.category('dry', true) == 'clear' and P.category('dry', false) == nil)
check('category snow/ice', P.category('packed') == 'snow' and P.category('black_ice') == 'ice' and P.category('slush') == 'slush')

-- the hash: in range, deterministic, spread
local sum, n, lo, hi = 0, 0, 1, 0
for i = -50, 50 do for j = -50, 50 do
  local r = P.rnd(i * 7 + 1000000, j * 3 - 2000000, 4321, 1)
  sum, n = sum + r, n + 1
  lo, hi = math.min(lo, r), math.max(hi, r)
end end
check('rnd range', lo >= 0 and hi < 1)
check('rnd mean', math.abs(sum / n - 0.5) < 0.02, sum / n)
check('rnd deterministic', P.rnd(5, 6, 7, 2) == P.rnd(5, 6, 7, 2) and P.rnd(5, 6, 7, 2) ~= P.rnd(5, 6, 7, 3))
-- neighbouring cells not in lockstep
local same = 0
for i = 1, 200 do if (P.rnd(i, 0, 1, 1) < 0.5) == (P.rnd(i + 1, 0, 1, 1) < 0.5) then same = same + 1 end end
check('rnd neighbours independent', same > 70 and same < 130, same)

-- a straight road 2 km long along x, split into 20 m edges (nodes keep links one side only, like the game's map)
local function vec(x, y, z) return { x = x, y = y, z = z or 0 } end
local nodes = {}
for k = 0, 100 do nodes['n' .. k] = { pos = vec(-1000 + k * 20, 0, 5), radius = 4, links = {} } end
for k = 0, 99 do nodes['n' .. k].links['n' .. (k + 1)] = { drivability = 1, inRadius = 4, outRadius = 4 } end
local edges = P.edgesNear(nodes, 0, 0, 280)
check('edges near', #edges >= 27 and #edges <= 30, #edges)
local opts = { edges = edges, px = 0, py = 0, radius = 250, category = 'clear', density = 1, bucket = 10 }
local list = P.build(opts)
check('spots found', #list > 0, #list)
-- the expected count: 500 m of road / spacing 230, roughly (2.2); over many buckets the mean is near it
local total = 0
for b = 1, 200 do opts.bucket = b; total = total + #P.build(opts) end
local mean = total / 200
check('spot density', mean > 1.0 and mean < 4.5, mean)
opts.bucket = 10
-- every spot on the road and inside the radius
local okOn = true
for _, s in ipairs(list) do
  if math.abs(s.y) + s.hw > 4 + 1e-6 or math.abs(s.x) > 260 or s.hl * 2 < P.MIN_LEN - 1e-9 then okOn = false end
  if not P.KINDS.clear then okOn = false end
end
check('spots on the road', okOn)
-- the graph split differently: the same spots (merged up to tiny differences)
local nodes2 = {}
for k = 0, 40 do nodes2['m' .. k] = { pos = vec(-1000 + k * 50, 0, 5), radius = 4, links = {} } end
for k = 0, 39 do nodes2['m' .. k].links['m' .. (k + 1)] = { drivability = 1, inRadius = 4, outRadius = 4 } end
local list2 = P.build({ edges = P.edgesNear(nodes2, 0, 0, 280), px = 0, py = 0, radius = 250, category = 'clear',
  density = 1, bucket = 10 })
local function cover(l)   -- the x ranges covered, rounded
  local out = {}
  for _, s in ipairs(l) do
    for x = math.floor(s.x - s.hl + 0.5), math.floor(s.x + s.hl - 0.5) do out[x] = s.kind end
  end
  return out
end
local c1, c2 = cover(list), cover(list2)
local diff = 0
for x, k in pairs(c1) do if c2[x] ~= k then diff = diff + 1 end end
for x, k in pairs(c2) do if c1[x] ~= k then diff = diff + 1 end end
check('split independent', diff <= 4, diff)
-- no spots without a category, none at density 0
check('no category', #P.build({ edges = edges, px = 0, py = 0, category = nil }) == 0)
opts.density = 0
check('density 0', #P.build(opts) == 0)
opts.density = 1
-- a metric frame (rotated 90 degrees): spots stay on the road
local function toM(x, y) return -y + 5000, x end
local function fromM(X, Y) return Y, -(X - 5000) end
local list3 = P.build({ edges = edges, px = 0, py = 0, radius = 250, category = 'snow', density = 2, bucket = 3,
  toMetric = toM, fromMetric = fromM })
local ok3 = #list3 > 0
for _, s in ipairs(list3) do if math.abs(s.y) + s.hw > 4 + 1e-6 then ok3 = false end end
check('metric frame', ok3, #list3)
-- per edge categories: only the snowy half of the road gets spots, of the snowy kinds
local half = P.build({ edges = edges, px = 0, py = 0, radius = 250, density = 2, bucket = 7,
  category = function(e) return e[1] < 0 and 'snow' or nil end })
local okHalf = #half > 0
for _, s in ipairs(half) do
  if s.x > 0.5 or s.cat ~= 'snow' or (s.kind ~= 'ice' and s.kind ~= 'bare' and s.kind ~= 'drift') then okHalf = false end
end
check('per edge category', okHalf, #half)
check('edge keeps class data', edges[1][11] == 1)
-- ruts
check('lane string', P.laneCount('++') == 2 and P.laneCount('-+') == 2 and P.laneCount('--++') == 4 and P.laneCount('') == nil
  and P.laneCount(nil) == nil and P.laneCount(3) == 3)
local laneEdge = { { 0, 0, 0, 50, 0, 0, 50, 1, 0, 4, 1, 30, 3 } }
check('ruts lanes from the edge', P.ruts({ edges = laneEdge, px = 0, py = 0, radius = 100, category = 'snow' })[1].lanes == 3)
local SD = require('beamngEarth/wintergrip/snowdeck')
check('snowdeck names', #SD.names() == 8 and SD.names()[1] == 'bne_snow_deck_p0' and SD.names()[8] == 'bne_rs_deck_k3')
check('lanes', P.lanesOf(1.6) == 1 and P.lanesOf(3.5) == 2 and P.lanesOf(5.2) == 3 and P.lanesOf(12) == 4)
local ruts = P.ruts({ edges = edges, px = 0, py = 0, radius = 200, category = function(e) return e[1] < 0 and 'snow' or nil end })
local okR = #ruts > 0
for _, r in ipairs(ruts) do if r.ax >= 0 or r.lanes ~= 2 or r.kind ~= 'rut' or r.cat ~= 'snow' then okR = false end end
check('ruts on snowy edges only', okR, #ruts)
check('ruts none without a look', #P.ruts({ edges = edges, px = 0, py = 0, radius = 200, category = 'ice' }) == 0)
local ruts2 = P.ruts({ edges = edges, px = 30, py = 0, radius = 200, category = 'snow' })
local keys = {}
for _, r in ipairs(ruts) do keys[r.key] = true end
local shared = 0
for _, r in ipairs(ruts2) do if keys[r.key] then shared = shared + 1 end end
check('rut keys stable as the player moves', shared >= #ruts - 2, shared .. '/' .. #ruts)
-- inside / ahead
local s = { x = 50, y = 0, z = 5, ux = 1, uy = 0, hl = 5, hw = 2, kind = 'ice' }
check('inside', P.inside(s, 52, 1.5, 5.3) and not P.inside(s, 56, 0, 5) and not P.inside(s, 50, 2.5, 5)
  and not P.inside(s, 50, 0, 8))
local a, d = P.ahead({ s }, 0, 0, 1, 0, 120, 2.5)
check('ahead', a == s and near(d, 45), d)
check('not behind', P.ahead({ s }, 100, 0, 1, 0, 120, 2.5) == nil)
check('not beside', P.ahead({ s }, 0, 10, 1, 0, 120, 2.5) == nil)

------------------------------------------------------------------------------------------------------------------------
-- decals (pure parts)

local D = require('beamngEarth/wintergrip/decals')
check('rut priority: highway over ramp', tonumber(D.rutPriority({ hw = 3.8 })) < tonumber(D.rutPriority({ hw = 2.4 }))
  and tonumber(D.rutPriority({ hw = 2.4 })) < tonumber(D.rutPriority({ hw = 1.8 })))
check('rut on a deck over objects', (function()
  for _, f in ipairs(D.fieldsFor({ kind = 'rut', cat = 'snow', lanes = 2, hw = 3, deck = true })) do
    if f[1] == 'overObjects' then return f[2] == 'true' end
  end
end)())
local pts, w = D.nodesFor({ x = 0, y = 0, z = 1, ux = 1, uy = 0, hl = 9, hw = 1.5, kind = 'drift' })
check('decal nodes', #pts == 4 and near(pts[1][1], -9) and near(pts[4][1], 9) and near(w, 3))
local f = D.fieldsFor({ kind = 'ice', hl = 3, tex = 0.5 })
local mat
for _, x in ipairs(f) do if x[1] == 'material' then mat = x[2] end end
check('decal material', mat == 'wintergrip_ice')
local tl
for _, x in ipairs(f) do if x[1] == 'textureLength' then tl = tonumber(x[2]) end end
check('spot mask once', near(tl, 6))
local rf = D.fieldsFor({ kind = 'rut', lanes = 3 })
for _, x in ipairs(rf) do if x[1] == 'material' then mat = x[2] end end
check('rut material', mat == 'wintergrip_rut_3')
do
  local r = { kind = 'rut', cat = 'clear', lanes = 2, hw = 3.8, key = 'k', ax = 0, ay = 0, az = 0, bx = 50, by = 0, bz = 0, fade = 2 }
  local b = D.bedOf(r, 0)
  check('snow bed past a motorway\'s lanes', b and near(b.hw, 7.4) and b.key == 'bed:k' and r.hw == 3.8 and not r.bed)
  local f = {}
  for _, x in ipairs(D.fieldsFor(b)) do f[x[1]] = x[2] end
  check('... its own snow, under every rut', f.material == 'wintergrip_bed_clear' and tonumber(f.renderPriority) > tonumber(D.rutPriority({ hw = 1 })) and f.startEndFade == '0 5')
  check('... its line the rut\'s', select(2, D.nodesFor(b)) == 14.8)
  check('small streets: none', D.bedOf(r, 2) == nil and D.bedOf(r, 4) == nil)
  r.deck = true
  check('a bridge: not onto the parapet', near(D.bedOf(r, 0).hw, 4.8))
end
for _, x in ipairs(D.fieldsFor({ kind = 'rut', cat = 'slush', lanes = 2 })) do if x[1] == 'material' then mat = x[2] end end
check('rut material slush', mat == 'wintergrip_rutslush_2')
for _, x in ipairs(D.fieldsFor({ kind = 'rut', cat = 'clear', lanes = 4 })) do if x[1] == 'material' then mat = x[2] end end
check('rut material clear', mat == 'wintergrip_rutclear_4')
-- the game's snow maps (Snowy Mountain) over ours: only those there are
do
  local D = require('beamngEarth/wintergrip/decals')
  check('extra maps none', #D.extraMaps(function() return false end) == 0)
  local all = D.extraMaps(function() return true end)
  check('extra maps all', #all == 13)
  local by = {}
  for _, m in ipairs(all) do by[m[1]] = {} for _, f in ipairs(m[2]) do by[m[1]][f[1]] = f[2] end end
  check('prints one pair a lane', by.wintergrip_rut_3.detailScale == '3 2' and by.wintergrip_rutslush_1.detailScale == '1 2')
  check('drift own snow', by.wintergrip_drift.baseColorMap:find('t_snow_ground_b', 1, true) ~= nil and by.wintergrip_drift.detailNormalMap == nil)
  local some = D.extraMaps(function(p) return not p:find('tiretracks', 1, true) end)
  check('extra maps some', #some == 1 and some[1][1] == 'wintergrip_drift')
end
local rp, rw = D.nodesFor({ kind = 'rut', ax = 0, ay = 0, az = 1, bx = 20, by = 0, bz = 2, hw = 3.5 })
check('rut nodes', #rp == 2 and near(rp[2][1], 20) and near(rw, 7))

------------------------------------------------------------------------------------------------------------------------
-- vehicle side: the factor lookup

local V = require('beamngEarth/wintergrip/spotGrip')
local flat = { 50, 0, 5, 1, 0, 5, 2, 0.4, 0.35,   10, 0, 5, 1, 0, 5, 2, 1.8, 1.7,   52, 0, 5, 1, 0, 3, 2, 0.3, 0.25 }
local fs, fl = V.factorAt(flat, #flat, 47, 1, 5.2)
check('factor in spot', near(fs, 0.4) and near(fl, 0.35), fs)
fs = V.factorAt(flat, #flat, 52, 0, 5)
check('factor overlap lowest', near(fs, 0.3), fs)
fs, fl = V.factorAt(flat, #flat, 30, 0, 5)
check('factor none', fs == 1 and fl == 1)
fs = V.factorAt(flat, #flat, 50, 0, 9)
check('factor other height', fs == 1)
check('quantise', near(V.quantise(0.437), 0.45) and near(V.quantise(1.81), 1.8))
-- the ruts in the steering wheel
local function rutRow(ax, ay, deg, len, lanes)
  local a = math.rad(deg)
  return { ax, ay, 0, math.cos(a), math.sin(a), len, 0, 1.9 * (lanes or 2), lanes or 2, 1, 1, 1, 1, 0.03, 0, 0, 99, 99 }
end
local r2 = rutRow(0, 0, 0, 50)
local o1, t1, lw = V.trackOffset(r2, 1, 3.8 * 0.27 + 0.1)          -- (the right lane's left track, 0.1 m right of it)
local o2, t2 = V.trackOffset(r2, 1, 3.8 * 0.73 + 0.1)
check('track offset', near(o1, 0.1) and near(o2, 0.1) and t1 == 2 and t2 == 3 and near(lw, 3.8), t1 .. '/' .. t2)
-- a car narrower than the tracks, in the middle: each tyre on its inner wall, no offset
o1, t1 = V.trackOffset(r2, 1, 1.9 - 0.69) o2, t2 = V.trackOffset(r2, 1, 1.9 + 0.69)
check('narrow car in the middle: no pull', near(V.axleOffset(o1, t1, o2, t2), 0) and V.feelOf(0, 0, 3.8) == 0, o1)
check('straddling lanes: none', V.axleOffset(0, 1, 0, 2) == nil and V.axleOffset(0, 1, 0, 1) == nil)
check('feel: right of the middle, to the left', V.feelOf(0.3, 0, 3.8) == 1 and V.feelOf(-0.3, 0, 3.8) == -1)
check('feel: small offsets free', V.feelOf(0.07, 0, 3.8) == 0)
check('feel: lets go on the way back', V.feelOf(0.3, -0.45, 3.8) == 0 and V.feelOf(0.3, -0.9, 3.8) < 0)
check('feel: out of the ruts, none', V.feelOf(0.65, 0, 3.8) == 0 and V.feelOf(0.65, 1, 3.8) == 0)
-- the direction over a bend: continuous at the joint, also with the next piece the other way round
local e1 = rutRow(0, 0, 0, 20)
local function deg(x, y) return math.deg(math.atan(y / x)) end
for _, nxt in ipairs({ rutRow(20, 0, 4, 20), rutRow(20 + 20 * math.cos(math.rad(4)), 20 * math.sin(math.rad(4)), 184, 20) }) do
  local both = {}
  for _, v1 in ipairs(e1) do both[#both + 1] = v1 end
  for _, v1 in ipairs(nxt) do both[#both + 1] = v1 end
  check('bend: half way at the joint', near(deg(V.tangentAt(both, 36, 1, 20)), 2, 0.01), deg(V.tangentAt(both, 36, 1, 20)))
  check('bend: its own in the middle', near(deg(V.tangentAt(both, 36, 1, 10)), 0, 1e-6))
  local t0 = nxt[4] > 0 and 0 or 20
  check('bend: the same from the other piece', near(deg(V.tangentAt(both, 36, 19, t0)), 2, 0.01), deg(V.tangentAt(both, 36, 19, t0)))
end
-- the whole loop: a car, its wheel under the feel alone, 300 %, starting beside the middle: it must settle, not weave out
for _, v0 in ipairs({ 10, 18, 30 }) do
  local d, psi, sw, swd, q, worst = 0.25, 0, 0, 0, {}, 0
  for i = 1, 12500 do
    local vl = v0 * math.sin(psi)
    q[i] = -V.feelOf(d, vl, 3.8) * 3 * V.FFB_MAX
    swd = swd + ((q[i - 40] or 0) - 0.35 * swd - 9 * sw) / 0.05 * 0.002
    sw = sw + swd * 0.002
    psi = psi + v0 / 2.5 * (sw / 15) / (1 + 0.0035 * v0 * v0) * 0.002
    d = d + vl * 0.002
    if i > 10000 then worst = math.max(worst, math.abs(d)) end
  end
  check('hands off in the ruts at ' .. v0 .. ' m/s: settles', worst < 0.12, worst)
end

------------------------------------------------------------------------------------------------------------------------
-- the extension: settings and factors (stand-ins for the game's globals)

ui_imgui = setmetatable({}, { __index = function() return function() return false end end })
function jsonReadFile() return { preset = 'nonsense', multPct = 999, densityPct = -5, hud = 'yes' } end
function jsonWriteFile() return true end
-- vehicle side: ruts (one 2 lane piece along x from 0 to 40, 7 m wide: lanes 0..3.5 and 3.5..7 across)
check('track share', V.trackShare(0.27) == 1 and V.trackShare(0.73) == 1 and V.trackShare(0.5) == 0
  and V.trackShare(0.0) == 0 and V.trackShare(0.38) > 0 and V.trackShare(0.38) < 1)
local R = { 0, 0, 5, 1, 0, 40, 0, 3.5, 2, 1.0, 1.0, 0.7, 0.8, 0.05, 0.375, 1 }
-- perp = dx*uy - dy*ux = -y: y = -(u*7/2 - 3.5) for lane coordinate u
local function yAt(u) return -(u / 2 * 7 - 3.5) end
local a1, b1 = V.rutFactorAt(R, #R, 10, yAt(0.27), 5)
local a2, b2 = V.rutFactorAt(R, #R, 10, yAt(1.5), 5)
local a3 = V.rutFactorAt(R, #R, 10, yAt(1.73), 5)
check('rut track', near(a1, 1) and near(b1, 1) and near(a3, 1), a1)
check('rut ridge', near(a2, 0.7) and near(b2, 0.8), a2)
-- groove walls: 0 in a track's middle and outside the groove; toward the middle either side
local i1, p1 = V.rutAt(R, #R, 10, yAt(0.27), 5)
check('groove middle flat', i1 == 1 and math.abs(V.rutSlope(R, 1, p1)) < 1e-9)
local _, pa = V.rutAt(R, #R, 10, yAt(0.33), 5)
local _, pb = V.rutAt(R, #R, 10, yAt(0.21), 5)
local sa, sb = V.rutSlope(R, 1, pa), V.rutSlope(R, 1, pb)
check('groove walls opposite', sa * sb < 0 and math.abs(math.abs(sa) - math.abs(sb)) < 1e-6, sa)
-- (+perp grows with u here: a point at larger u has the ground rising toward larger u, the push back toward smaller u)
check('groove wall rises outward', sa > 0, sa)
local _, pr = V.rutAt(R, #R, 10, yAt(0.5), 5)
check('ridge flat', V.rutSlope(R, 1, pr) == 0)
check('rut off road / height', V.rutFactorAt(R, #R, 10, 5, 5) == nil and V.rutFactorAt(R, #R, 10, 0, 9) == nil
  and V.rutFactorAt(R, #R, 50, 0, 5) == nil)
local _, pt = V.rutAt(R, #R, 10, yAt(0.27), 5)
check('ridge share', near(V.ridgeShare(R, 1, pr), 1) and near(V.ridgeShare(R, 1, pt), 0))
local E = require('beamngEarth/wintergrip')
check('merge rut pull', E._merge({ rutPullPct = 999 }).rutPullPct == 150)
-- the sliders' scale: 100 % = the real road's grip / 200 % of the depth's pull; an older file's multiplier is reset
local d0 = E._merge(nil)
check('scale defaults', d0.multPct == 100 and d0.rutPullPct == 100 and near(E.gripMult(100), 1) and near(E.pullMult(100), 2))
local s1 = E._merge({ multPct = 60, rutPullPct = 200 })
check('scale converts old', s1.multPct == 100 and s1.rutPullPct == 100 and s1.scale == E.SCALE, s1.multPct)
local s2 = E._merge(s1)
check('scale converts once', s2.multPct == 100 and s2.rutPullPct == 100)
local s3 = E._merge({ multPct = 150, rutPullPct = 300 })
check('scale old maxima', s3.multPct == 100 and near(E.pullMult(s3.rutPullPct), 3))
local s5 = E._merge({ scale = 2, multPct = 140, rutPullPct = 80 })
check('scale 2: grip reset, pull kept', s5.multPct == 100 and s5.rutPullPct == 80, s5.rutPullPct)
local s4 = E._merge({ scale = E.SCALE, multPct = 60, rutPullPct = 150 })
check('scale new kept', s4.multPct == 60 and s4.rutPullPct == 150)
local m = E._merge({ preset = 'nonsense', multPct = 999, densityPct = -5, hud = 'yes', bucketH = 0.5 })
check('merge', m.preset == 'winter' and m.multPct == 100 and E._merge({ scale = E.SCALE, multPct = 999 }).multPct == 250 and m.densityPct == 0 and m.hud == true and m.bucketH == 1)
local a1, a2 = E.factors(0.32, 0.25, 0.86, 0.62)
check('factors', near(a1, 0.32 / 0.86) and near(a2, 0.25 / 0.62))
a1 = E.factors(0.9, 0.6, 0.1, 0.1)
check('factors cap', near(a1, 2.5))
E.onExtensionLoaded()
local g1 = E.kindGrip('ice', 'clear', nil)
check('kind grip no earth', near(g1, 0.21), g1)
check('edge class', E.edgeClass({ 0, 0, 0, 0, 0, 0, 1, 1, 0, 3, 1.0, 30 }) == 0
  and E.edgeClass({ 0, 0, 0, 0, 0, 0, 1, 1, 0, 3, 1.0, 15 }) == 1 and E.edgeClass({ 0, 0, 0, 0, 0, 0, 1, 1, 0, 3, 0.6 }) == 3
  and E.edgeClass({ 0, 0, 0, 0, 0, 0, 1, 1, 0, 3, 0.6 }, W) == W.classOf(0.6))
tune.configure('winter', 1, true, 2)
tune.attach(W)
check('kind grip drift on snow', near(E.kindGrip('drift', 'snow', W), 0.30) and near(E.kindGrip('drift', 'clear', W), 0.45))
check('kind grip sand', near(E.kindGrip('sand', 'ice', W), 0.30))
tune.setColdSnow(true)
check('spots have the frost gain', near(E.kindGrip('ice', 'clear', W, -30), 0.294) and E.kindGrip('sand', 'ice', W, -30) >= E.kindGrip('ice', 'ice', W, -30) and near(E.kindGrip('bare', 'snow', W, -30), 0.46)
  and near(E.kindGrip('bare', 'snow', W, -4), 0.72))
tune.setColdSnow(false)
-- ruts' grip
local rts, rtl, rrs, rrl = E.rutFactors('clear', 0.78, 0.57, W)
check('rut grip clear', rts == 1 and rtl == 1 and near(rrs, 0.45 / 0.78) and near(rrl, 0.38 / 0.57), rrs)
rts, rtl, rrs = E.rutFactors('slush', 0.52, 0.42, W)
check('rut grip slush', near(rts, 0.78 / 0.52) and rrs == 1, rts)
check('rut grip clear capped', select(3, E.rutFactors('clear', 0.40, 0.30, W)) == 1)
check('rut grip none', E.rutFactors(nil, 0.5, 0.4, W) == 1)
-- ruts by the weather
local l, d, f, fr = E.rutWeather('snow', { 'packed', 30, -5 }, { snow = 0, rain = 0, tempC = -5 })
check('rut depth from snow', l == 'snow' and near(d, 0.035) and f == 0 and not fr, d)
l, d = E.rutWeather('snow', { 'packed', 300, -5 }, { snow = 0, rain = 0, tempC = -5 })
check('rut depth capped', near(d, E.RUT_DEPTH_MAX), d)
l, d = E.rutWeather('snow', { 'packed', 50, -5 }, { snow = 0, rain = 0, tempC = 2 })
check('rut thaw to slush', l == 'slush' and near(d, 0.06), d)
l, d = E.rutWeather('snow', { 'packed', 50, -5 }, { snow = 0, rain = 1, tempC = -0.5 })
check('rut rain to slush', l == 'slush')
l, d, f, fr = E.rutWeather('snow', { 'packed', 50, -5 }, { snow = 0, rain = 1, tempC = -4 })
check('rut freezing rain', l == 'snow' and fr)
l, d, f, fr = E.rutWeather('snow', { 'packed', 50, -12 }, { snow = 0, rain = 0, tempC = -12 })
check('rut frozen hard frost', fr and near(d, 0.05))
l, d, f = E.rutWeather('snow', { 'packed', 50, -5 }, { snow = 1, rain = 0, tempC = -5 })
check('rut fill by snowfall', near(f, 0.2) and near(d, 0.04), f)
check('rut fill capped', near(E.rutWeatherFill({ snow = 10 }), 0.6))
l, d = E.rutWeather('clear', { 'dry', 0, -3 }, nil)
check('rut clear no weather', l == 'clear' and near(d, 0.02), d)
check('rut none', E.rutWeather(nil, nil, nil) == nil)
tune.configure('winter', 1, true, 2)
tune.attach(W)
local fts = E.rutFactors('snow', 0.31, 0.27, W, true, -2)
check('rut glazed track icy', near(fts, 0.21 / 0.31) and E.rutFactors('snow', 0.31, 0.27, W, false, -2) == 1, fts)
check('rut in hard frost: the road\'s own grip, not ice', select(5, E.rutWeather('snow', { 'packed', 20, -35 }, { tempC = -35, rain = 0, snow = 0 })) == false
  and select(5, E.rutWeather('snow', { 'packed', 20, -2 }, { tempC = -2, rain = 1, snow = 0 })) == true)
do
  tune.setColdSnow(true)
  local rv = W.roadValues({ 'packed', 20, -35, 'loose', 40, 0, 1 }, 0)
  local a, _, b = E.rutFactors('snow', rv[1], rv[2], W, false, -35)
  check('rut at -35: track and ridge near the road', a == 1 and b > 0.9 and b <= 1, b)
  tune.setColdSnow(false)
end
check('fill opacity', near(D.fillOpacity('snow', 0.5), 0.7) and near(D.fillOpacity('clear', 0), 0.92))
tune.detach()

-- ruts by the type of road
check('rut strength', E.rutStrength('clear', 0) == 0 and E.rutStrength('clear', 1) == 0 and near(E.rutStrength('clear', 2), 1 / 3)
  and E.rutStrength('snow', 0) == 1 and E.rutStrength('slush', 1) == 1 and E.rutStrength('snow', 4) == 0.5
  and E.rutStrength('snow', 4, true) == 1.3 and E.rutStrength('clear', 3, true) == 1)
check('rut by type saved', E._merge({ rutPullPct = 200 }).rutByType == true and E._merge({ rutByType = false }).rutByType == false)
-- a crossing at 0, 0: a street along x (to 103 in two pieces, 3 and 100 m), one along y, a driveway at 100 m
local jn = { o = { pos = vec(0, 0), links = {} }, w = { pos = vec(-100, 0), links = {} }, e1 = { pos = vec(3, 0), links = {} },
  e2 = { pos = vec(103, 0), links = {} }, e3 = { pos = vec(203, 0), links = {} }, n = { pos = vec(0, 100), links = {} },
  s = { pos = vec(0, -100), links = {} }, d = { pos = vec(103, 40), links = {} } }
local function link(a, b, drive, r, rough) jn[a].links[b] = { drivability = drive, inRadius = r, outRadius = r, rough = rough } end
link('o', 'w', 0.6, 3.5); link('o', 'e1', 0.6, 3.5); link('e1', 'e2', 0.6, 3.5); link('e2', 'e3', 0.6, 3.5)
link('o', 'n', 0.6, 3.5); link('o', 's', 0.6, 3.5); link('e2', 'd', 0.3, 2, true)
local je = P.edgesNear(jn, 0, 0, 400)
local function rutsOf(o)
  local by = {}
  o.edges, o.px, o.py, o.radius = je, 0, 0, 400
  local l = P.ruts(o)
  for _, r in ipairs(l) do
    local e = je[r.edge]
    by[e[15] < e[16] and e[15] .. e[16] or e[16] .. e[15]] = r
  end
  return by, #l
end
local full = function() return 1 end
local by, nby = rutsOf({ category = 'snow', strength = full })
check('junction: the short piece has none', nby == 6 and not by.e1o, nby)
check('junction gap', by.ow and near(by.ow.len, 92) and by.ow.fade > 0 and by.ow.fade < 3, by.ow and by.ow.len)
check('junction gap carried on', by.e1e2 and near(by.e1e2.len, 95) and near(math.min(by.e1e2.ax, by.e1e2.bx), 8), by.e1e2 and by.e1e2.len)
check('driveway does not break the street', by.e2e3 and near(by.e2e3.len, 100) and by.e2e3.fade == 0, by.e2e3 and by.e2e3.len)
check('driveway stops at the street', by.de2 and near(by.de2.len, 32), by.de2 and by.de2.len)
check('narrow road one pair', by.de2.lanes == 1 and near(by.de2.hw, 1.75) and by.ow.lanes == 2 and near(by.ow.hw, 3.5))
check('edge rough', (function() for _, e in ipairs(je) do if e[14] ~= (e[11] < 0.5) then return false end end return true end)())
local zero = function() return 0 end
check('no strength: not sent', select(2, rutsOf({ category = 'clear', strength = zero })) == 0)
check('no strength: not drawn either', select(2, rutsOf({ category = 'clear', strength = zero, drawn = true })) == 0)
by, nby = rutsOf({ category = 'clear', strength = function() return 1 / 3 end, drawn = true })
check('cleared, some strength: drawn whole', nby == 7 and near(by.ow.len, 100) and near(by.de2.hw, 1.75) and by.ow.fade == 0, nby)
by, nby = rutsOf({ category = 'snow' })
check('not by type: as before', nby == 7 and near(by.ow.len, 100) and near(by.de2.hw, 2), nby)
-- the lanes: the graph's unless far too wide (a 6.5 m one-way carriageway with one)
check('rut lanes', P.rutLanes(1, 3.25) == 2 and P.rutLanes(1, 2) == 1 and P.rutLanes(2, 3.25) == 2 and P.rutLanes(2, 3.75) == 2
  and P.rutLanes(1, 2.7) == 2 and P.rutLanes(2, 4.8) == 2 and P.rutLanes(4, 7.75) == 4 and P.rutLanes(2, 7) == 4
  and P.rutLanes(6, 12) == 6 and P.rutLanes(nil, 3.5) == 2)
local av = P.ruts({ edges = { { 0, 0, 0, 50, 0, 0, 50, 1, 0, 12, 1, 15, 6, false, 'a', 'b' } }, px = 0, py = 0, radius = 100,
  category = 'snow', strength = full })
check('six lanes: two ruts side by side', #av == 2 and av[1].lanes == 3 and av[2].lanes == 3 and near(av[1].hw, 6)
  and near(av[1].ay + av[2].ay, 0) and near(math.abs(av[1].ay), 6) and av[1].key ~= av[2].key)
-- the decals' ends, the groove running out
local function field(s, k) for _, x in ipairs(D.fieldsFor(s)) do if x[1] == k then return x[2] end end end
check('rut decal ends', field({ kind = 'rut', fade = 1 }, 'startEndFade') == '5 0' and field({ kind = 'rut', fade = 2 }, 'startEndFade') == '0 5'
  and field({ kind = 'rut' }, 'startEndFade') == '0 0' and field({ kind = 'ice', hl = 3 }, 'startEndFade') == '0 0')
local RF = { 0, 0, 5, 1, 0, 40, 0, 3.5, 2, 1, 1, 0.7, 0.8, 0.05, 0.375, 1, 0, 99 }
local _, pf, tf = V.rutAt(RF, #RF, 3, yAt(0.33), 5)
check('groove runs out', near(tf, 3) and near(V.rutSlope(RF, 1, pf, tf), V.rutSlope(RF, 1, pf) / 2)
  and V.rutSlope(RF, 1, pf, 0) == 0 and near(V.rutSlope(RF, 1, pf, 40), V.rutSlope(RF, 1, pf)))

-- the graph's bends rounded: 30 m edges turning 20 degrees at each node, then a right angle, an edge of no length in it
local bn, hd, bx, by_ = { b0 = { pos = vec(0, 0), links = {} } }, 0, 0, 0
for k = 1, 8 do
  bx, by_ = bx + 30 * math.cos(hd), by_ + 30 * math.sin(hd)
  bn['b' .. k] = { pos = vec(bx, by_), links = {} }
  bn['b' .. (k - 1)].links['b' .. k] = { drivability = 0.5, inRadius = 2.5, outRadius = 2.5, lanes = '-+' }
  hd = hd + math.rad(k == 5 and 90 or (k % 2 == 1 and 20 or -20))
end
bn.c8 = { pos = vec(bx + 0.1, by_), links = { c9 = { drivability = 0.5, inRadius = 2.5, outRadius = 2.5 } } }
bn.b8.links.c8 = { drivability = 0.5, inRadius = 2.5, outRadius = 2.5 }
bn.c9 = { pos = vec(bx + 0.1 + 30 * math.cos(hd), by_ + 30 * math.sin(hd)), links = {} }
local be2 = P.edgesNear(bn, 60, 0, 1000)
local bl = P.ruts({ edges = be2, px = 60, py = 0, radius = 1000, category = 'snow', strength = full })
check('bends: all edges', #bl == 9, #bl)
check('5 m street one pair', bl[1].lanes == 1 and near(bl[1].hw, 1.75))
local worst, seams = 0, 0
for _, r in ipairs(bl) do
  for k = 2, #r.pts - 1 do
    local a, b, c = r.pts[k - 1], r.pts[k], r.pts[k + 1]
    local t = math.abs((math.atan2 or math.atan)((b[1] - a[1]) * (c[2] - b[2]) - (b[2] - a[2]) * (c[1] - b[1]),
      (b[1] - a[1]) * (c[1] - b[1]) + (b[2] - a[2]) * (c[2] - b[2])))
    worst = math.max(worst, math.deg(t))
  end
  for _, q in ipairs(bl) do
    if q ~= r then
      for _, p in ipairs({ r.pts[1], r.pts[#r.pts] }) do
        for _, o in ipairs({ q.pts[1], q.pts[#q.pts] }) do
          if math.abs(p[1] - o[1]) < 1e-6 and math.abs(p[2] - o[2]) < 1e-6 then seams = seams + 1 end
        end
      end
    end
  end
end
check('bends: no kink left', worst < 12, worst)
check('bends: ruts meet', seams == 16, seams)
-- a decal's nodes: evenly enough, the same line; a straight rut stays two
local ev = D.evened({ { 0, 0, 0 }, { 1, 0, 0 }, { 40, 0, 0 }, { 42, 0, 0 } })
local okE = true
for k = 2, #ev - 1 do
  local u, w2 = ev[k][1] - ev[k - 1][1], ev[k + 1][1] - ev[k][1]
  if u <= 0 or w2 <= 0 or u / w2 > 4 or w2 / u > 4 then okE = false end
end
check('decal nodes evened', okE and #ev > 5 and #D.evened({ { 0, 0, 0 }, { 40, 0, 0 } }) == 2, #ev)
-- the pieces know how far the rut's ends are
local pc = P.pieces({ fade = 2, pts = { { 0, 0, 0 }, { 10, 0, 0 }, { 14, 0, 0 } } })
check('pieces', #pc == 2 and pc[1].s0 == 99 and near(pc[1].s1, 4) and near(pc[2].s1, 0))

------------------------------------------------------------------------------------------------------------------------
-- bridges: the road's row for them, decals on them

tune.configure('winter', 1, true, 2)
tune.attach(W)
local bRoads = { { 'dry', 0, -12, 'dry', 0, 0, 1 }, { 'dry', 0, -12, 'dry', 0, 0, 1 }, { 'packed', 20, -12, 'packed', 0, 0, 1 },
  { 'dry', 0, -12, 'dry', 0, 0, 1 }, { 'dry', 0, -12, 'dry', 0, 0, 1 } }
local bIce = {}
for i = 1, 5 do bIce[i] = { 'black_ice', 0, -14, 'black_ice', 0, 0, 1 } end
W.onState({ roads = bRoads, bridges = bIce, ground = { 0, 0 }, lat = 55, lon = 37 })
local bState = W._state()
tune.setBridges(false)
check('bridges: Earth\'s own ice', W.stableRow(bState.bridges, 0)[1] == 'black_ice')
local ap0 = applies
tune.setBridges(true)
check('bridges: applied on the change', applies == ap0 + 1)
check('bridges: the road\'s row', W.stableRow(bState.bridges, 0) == W.stableRow(bState.roads, 0)
  and W.stableRow(bState.bridges, 2)[1] == 'packed')
check('roads: as before', W.stableRow(bState.roads, 0)[1] == 'dry')
tune.detach()
check('bridges: Earth\'s own again', W.stableRow(bState.bridges, 0)[1] == 'black_ice')
tune.setBridges(false)

local B = require('beamngEarth/wintergrip/bridges')
check('bridge by its materials', B.isBridge({ 'bne_bridge_concrete', 'bne_bridge_asphalt' }) and not B.isBridge({ 'line_white' })
  and not B.isBridge({}))
local many = {}
for i = 1, 100 do many[i] = 'bne_bridge_asphalt' end
check('not Earth\'s prewarm shape', not B.isBridge(many))
local objs = {}
local function obj(id, cls, mats, col, hid)
  local o = { f = { collisionType = col, decalType = 'None' }, hid = hid or false }
  function o:getId() return id end
  function o:getClassName() return cls end
  function o:getMaterialNames() return mats end
  function o:getField(k) return self.f[k] end
  function o:setField(k, _, v) self.f[k] = v end
  function o:isHidden() return self.hid end
  function o:getWorldBox() return o.box or { minExtents = { x = 0, y = -5 }, maxExtents = { x = 100, y = 5 } } end
  objs[#objs + 1] = o
  return o
end
local oldTree = scenetree
scenetree = {
  findObject = function(n)
    return n == 'bngEarthRoads' and { size = function() return #objs end, at = function(_, i)
      local o = objs[i + 1]      -- (a plain SimObject, as the engine's groups hand out)
      return { getId = o.getId, getClassName = o.getClassName }
    end } or nil
  end,
  findObjectById = function(id) for _, o in ipairs(objs) do if o:getId() == id then return o end end end,
}
local bm = { 'bne_bridge_concrete', 'bne_bridge_asphalt' }
local drawn, colO, road = obj(1, 'TSStatic', bm, 'None'), obj(2, 'TSStatic', bm, 'Collision Mesh'), obj(3, 'TSStatic', { 'line_white' }, 'None')
local staged = obj(4, 'TSStatic', bm, 'None', true)
obj(5, 'DecalRoad', nil, 'None')
local boxes = B.find()
check('decks take decals', drawn.f.decalType == B.TYPE and #boxes == 1 and boxes[1][3] == 100, #boxes)
check('not the copies, nor the rest', colO.f.decalType == 'None' and road.f.decalType == 'None' and staged.f.decalType == 'None')
check('once', #B.find() == 0)
staged.hid = false
check('a deck shown later', #B.find() == 1 and staged.f.decalType == B.TYPE)
staged.f.collisionType = 'Collision Mesh'
B.find()
check('... that was a collision copy', staged.f.decalType == 'None' and B.count == 1)
local skin = obj(6, 'TSStatic', { 'bne_rs_local_road_asphalt_2lane', 'bne_rs_local_line_white' }, 'None')
local farSkin = obj(7, 'TSStatic', { 'bne_rs_local_road_asphalt_2lane' }, 'None')
farSkin.box = { minExtents = { x = 500, y = 500 }, maxExtents = { x = 700, y = 700 } }
local walkO = obj(8, 'TSStatic', { 'bne_rs_local_bne_eu_curb', 'bne_rs_local_bne_eu_walk_concrete' }, 'None')
local sb = B.find()
check('the road skin over a deck takes decals', skin.f.decalType == B.TYPE and #sb == 1, #sb)
check('... not one far off, nor the sidewalk', farSkin.f.decalType == 'None' and walkO.f.decalType == 'None')
check('deck boxes', #B.boxes() == 1 and B.boxes()[1][4] == 100)
drawn.hid = true
B.find()
check('no deck under it: the skin back', skin.f.decalType == 'None' and drawn.f.decalType == 'None' and #B.boxes() == 0)
drawn.hid = false
B.find()
B.restore()
check('bridges put back', drawn.f.decalType == 'None' and skin.f.decalType == 'None' and not B.active())
check('kinds', B.kindOf({ 'bne_bridge_asphalt' }) == 'deck' and B.kindOf({ 'road_asphalt_2lane' }) == 'skin'
  and B.kindOf({ 'bne_snow_deck_p2' }) == 'skin' and B.kindOf({ 'bne_bld_marble' }) == false
  and B.kindOf({ 'line_white' }) == false)
local bx = { { 0, 0, 68, 20, 40, 71 } }
check('a low bridge: a road through its deck', B.segmentOn(bx, -10, 20, 69.5, 30, 20, 69.6))
check('... crossing it, ends outside', B.segmentOn(bx, 10, -50, 69, 10, 90, 70))
check('... not a road beside it', not B.segmentOn(bx, 30, -50, 69, 30, 90, 70))
check('... nor one far under it', not B.segmentOn(bx, -10, 20, 50, 30, 20, 50))
check('... a point in it', B.segmentOn(bx, 5, 5, 69, 5, 5, 69))
check('overlaps', B.overlaps({ 0, 0, 0, 10, 10, 1 }, { 10.5, 0, 0, 20, 10, 1 }, 1, 0)
  and not B.overlaps({ 0, 0, 0, 10, 10, 1 }, { 12, 0, 0, 20, 10, 1 }, 1, 0))
scenetree = oldTree

-- laid only with no car on it or about to be
local cars = {}
local oldBe = be
be = { getObjectCount = function() return #cars end, getObject = function(_, i) return cars[i + 1] end }
local function carAt(x, y, vx, vy)
  cars = { { getPosition = function() return { x = x, y = y } end, getVelocity = function() return { x = vx, y = vy } end } }
end
local dr = { ax = 0, ay = 0, bx = 50, by = 0, hw = 3 }
carAt(25, 2, 0, 0) check('deck: a car on it', D.carNear(dr))
carAt(-60, 0, 30, 0) check('deck: a car soon on it', D.carNear(dr))
carAt(-60, 0, -30, 0) check('deck: a car going away', not D.carNear(dr))
carAt(-100, 0, 10, 0) check('deck: a car far off', not D.carNear(dr))
carAt(25, 12, 0, 0) check('deck: the other carriageway', not D.carNear(dr))
carAt(52, 1, 0, 0) check('deck: a spot too', D.carNear({ x = 50, y = 0, ux = 1, uy = 0, hl = 4, hw = 1 }))
be = oldBe

-- decal nodes: none crowded, ends kept; over the ground, but not up on a hill over a cutting
local th = D.thinned({ { 0, 0, 0 }, { 0.1, 0, 0 }, { 0.2, 0, 0 }, { 2, 0, 0 }, { 2.1, 0, 0 }, { 6, 0, 0 }, { 6.2, 0, 0 } })
check('thinned', #th == 3 and th[1][1] == 0 and th[2][1] == 2 and th[3][1] == 6.2, #th)
check('thinned: short lines kept', #D.thinned({ { 0, 0, 0 }, { 0.1, 0, 0 } }) == 2)
local sn = D.nodesFor({ kind = 'rut', hw = 2, pts = { { 0, 0, 10 }, { 30, 0, 10 } } }, function(x) return x < 15 and 11 or 20 end)
check('nodes over the ground', near(sn[1][3], 11 + D.LIFT) and near(sn[2][3], 10 + D.LIFT), sn[2][3])
local sd = D.nodesFor({ kind = 'rut', hw = 2, deck = true, pts = { { 0, 0, 10 }, { 30, 0, 10 } } }, function() return 5 end)
check('deck nodes: the graph\'s', near(sd[1][3], 10 + D.LIFT))
check('bridge snow', near(B.snowCover(0, nil), 0) and near(B.snowCover(0, 'clear'), 0.3) and near(B.snowCover(0.62, 'snow'), 0.8)
  and near(B.snowCover(1, 'snow'), 1) and near(B.snowCover(0.5, nil), 0.5))

-- the bridges' snow layer written on a change, put back as it was
do
  local tree = scenetree
  local f = { [0] = { activeLayers = '1' }, [1] = { baseColorMap = '', opacityFactor = '1', normalMap = '', roughnessMap = '', roughnessFactor = '1' } }
  local writes = 0
  local mat = { getField = function(_, k, l) return f[l][k] end, setField = function(_, k, l, v) f[l][k] = v end,
    flush = function() writes = writes + 1 end, reload = function() end }
  scenetree = { findObject = function(n) return n == B.SNOW_MATERIAL and mat or nil end }
  B.forget()
  B.setSnow(0)
  check('bridge snow: nothing written while none', writes == 0)
  B.setSnow(0.8)
  check('bridge snow: the layer', f[0].activeLayers == '2' and f[1].baseColorMap == B.SNOW_MAPS.baseColorMap and f[1].opacityFactor == '0.80')
  B.setSnow(0.8)
  check('bridge snow: unchanged not written', writes == 1)
  f[1].baseColorMap = ''                -- (a fresh copy of the material)
  B.setSnow(0.8)
  check('bridge snow: written again', writes == 2 and f[1].baseColorMap == B.SNOW_MAPS.baseColorMap)
  B.restore()
  check('bridge snow: put back', f[0].activeLayers == '1' and f[1].baseColorMap == '' and f[1].opacityFactor == '1')
  scenetree = tree
end

-- a bridge that comes under a decal laid before: laid again, the others left
do
  local tree, co, lj, v3 = scenetree, createObject, loadJsonMaterialsFile, vec3
  local all, regen = {}, {}
  vec3 = vec3 or function(x, y, z) return { x = x, y = y, z = z } end
  loadJsonMaterialsFile = function() end
  createObject = function()
    local o = { id = #all + 1 }
    for _, k in ipairs({ 'registerObject', 'addObject', 'setField', 'insertNodeNoRegen', 'setHidden', 'delete', 'deleteNodeNoRegen' }) do o[k] = function() end end
    o.getId = function() return o.id end
    o.getNodeCount = function() return 0 end
    o.regenerate = function() regen[#regen + 1] = o.id end
    all[o.id] = o
    return o
  end
  local g = createObject()
  scenetree = { findObject = function() return g end, findObjectById = function(id) return all[id] end }
  cars = {}
  be = { getObjectCount = function() return #cars end, getObject = function(_, i) return cars[i + 1] end }
  local function rut(key, x, deck) return { key = key, kind = 'rut', cat = 'snow', lanes = 2, hw = 3, deck = deck,
    ax = x, ay = 0, az = 0, bx = x + 50, by = 0, bz = 0 } end
  D.clear(true)
  D.set({ rut('on the bridge', 0, true), rut('another bridge', 500, true), rut('the road', 0, false) })
  D.update(0.1)
  check('relay: three laid', #regen == 3, #regen)
  D.relay({ 10, -5, 40, 5 })
  D.update(0.1)
  check('relay: only the one on the bridge again', #regen == 4, #regen)
  check('relay: still three shown', D.count() == 3)
  D.clear(true)
  scenetree, createObject, loadJsonMaterialsFile, vec3, be = tree, co, lj, v3, oldBe
end

-- a whole rebuild in the extension (stand-ins for the game): what is sent on a cleared main road, on a snowed-in one
local sentCmd
local veh = { getPosition = function() return vec(50, 0) end, getVelocity = function() return vec(0, 0) end,
  getDirectionVector = function() return vec(1, 0) end, queueLuaCommand = function(_, c) sentCmd = c end, getID = function() return 1 end }
function getAllVehicles() return { veh } end
be = { getPlayerVehicleID = function() return 1 end, getObjectCount = function() return 0 end }
function getObjectByID() return veh end
map = { getMap = function() return { nodes = { a = { pos = vec(0, 0), links = { b = { drivability = 1, posted = 15, inRadius = 5, outRadius = 5 } } },
  b = { pos = vec(200, 0), links = {} } } } end }
package.loaded['beamngEarth/winter'] = W
local function run(cond, byType)
  W.onState({ roads = { { cond, 50, -5, cond, 0, 0, 1 }, { cond, 50, -5, cond, 0, 0, 1 }, { cond, 50, -5, cond, 0, 0, 1 },
    { cond, 50, -5, cond, 0, 0, 1 }, { cond, 50, -5, cond, 0, 0, 1 } }, ground = { 50, 2 }, lat = 55, lon = 37 })
  local set = E.getSettings()
  set.rutByType, set.spots, set.visuals, set.evenSnow, set.on = byType, false, false, false, true
  sentCmd = nil
  E.onNavgraphReloaded(); E.onVehicleSpawned(1)
  E.onUpdate(1, 1)
  local body = sentCmd and sentCmd:match('%.set%(%b{},(%b{}),[%d%.]+%)') or (sentCmd and sentCmd:match('{},({.-})%)'))
  return body and #body > 2 and body or nil
end
local rs = run('packed', true)
check('snowed-in main road: ruts sent', rs ~= nil, tostring(sentCmd))
check('... the steering wheel feel at 100 % by default', sentCmd and sentCmd:find('},1.00) end', 1, true) ~= nil, tostring(sentCmd))
check('rut fields as the vehicle reads them', rs and select(2, rs:gsub(',', '')) + 1 == V.RSTRIDE, rs)
check('cleared main road: none by type', run('dry', true) == nil, tostring(sentCmd))
check('cleared main road: some without', run('dry', false) ~= nil, tostring(sentCmd))

------------------------------------------------------------------------------------------------------------------------
-- asphalt: a cleared road's colour under Earth's stand-in photos

do
  local A = require('beamngEarth/wintergrip/asphalt')
  local Q, FULL = '/temp/beamngEarth/s/hm_2_0_0_base_q.jpg', '/temp/beamngEarth/s/hm_2_0_0_base_r1.jpg'
  check('asphalt: a stand-in on a clear road', A.mapFor(Q, 1024, true) == '/art/beamngEarth/wintergrip/asphalt_1024.png')
  check('asphalt: the full photo is its own', A.mapFor(FULL, 1024, true) == nil)
  check('asphalt: a snowed-in road is the photo\'s', A.mapFor(Q, 1024, false) == nil)
  check('asphalt: another photo size left alone', A.mapFor(Q, 512, true) == nil and A.mapFor(nil, 1024, true) == nil)
  for n in pairs(A.SIZES) do
    local f = io.open(dir .. '/../beamng_earth' .. string.format(A.TEX, n), 'rb')
    check('asphalt: file for ' .. n, f ~= nil)
    if f then f:close() end
  end
  local oldTree, tex, order = scenetree, nil, {}
  scenetree = { findObject = function() return { setField = function(_, _, _, v) tex = v; order[#order + 1] = 'tex' end } end }
  local calls = 0
  local T = { BASE_TEX_SIZE = 1024 }
  T.swap = function(ter, sq, maxHeight, x, y, z, layers, base)
    calls = calls + 1
    tex = base
    local text = tostring(maxHeight)
    order[#order + 1] = 'height ' .. text
    order[#order + 1] = 'file'
    return ter ~= 'bad'
  end
  T.setBase = function(path) tex = path return true end
  local swap0, base0 = T.swap, T.setBase
  package.loaded['beamngEarth/terrain'] = T
  A.set(false)
  check('asphalt: nothing hooked while unwanted', T.swap == swap0 and not A.active())
  A.set(true)
  local mine = T.swap
  A.set(true)
  check('asphalt: hooked once', mine ~= swap0 and T.swap == mine)
  check('asphalt: the swap goes through', T.swap('a', 2, 64, 0, 0, 0, nil, Q, 1024) == true and calls == 1)
  check('asphalt: set before the block\'s file', table.concat(order, ',') == 'tex,height 64,file' and tex == A.mapFor(Q, 1024, true), table.concat(order, ','))
  T.swap('a', 2, 64, 0, 0, 0, nil, FULL, 1024)
  check('asphalt: a full photo puts the road back', tex == FULL)
  T.setBase(Q, 1024)
  check('asphalt: a stand-in set later too', tex == A.mapFor(Q, 1024, true))
  A.set(false)
  T.swap('a', 2, 64, 0, 0, 0, nil, Q, 1024)
  check('asphalt: snow on the road again, the photo\'s own', tex == Q)
  A.restore()
  check('asphalt: Earth\'s own back', T.swap == swap0 and T.setBase == base0 and not A.active())
  -- an Earth whose swap never reads the height as text: the block still comes, once more its own way
  local n2, got = 0, nil
  T.swap = function(_, _, maxHeight) n2 = n2 + 1; got = maxHeight return type(maxHeight) == 'number' end
  A.set(true)
  check('asphalt: another Earth falls back', T.swap('a', 2, 64, 0, 0, 0, nil, Q, 1024) == true and got == 64 and A.failed == 1, n2)
  T.swap('a', 2, 64, 0, 0, 0, nil, Q, 1024)
  check('asphalt: ... and stays out of it', n2 == 3)
  A.restore(); A.failed = 0
  T.swap = function() return false end
  A.set(true)
  check('asphalt: a swap Earth refuses stays refused', T.swap('a', 2, 64, 0, 0, 0, nil, Q, 1024) == false and A.failed == 0)
  A.restore(); A.failed = 0
  package.loaded['beamngEarth/terrain'] = nil
  scenetree = oldTree
end

------------------------------------------------------------------------------------------------------------------------
-- the page's setting (settings.lua M.APPLY.winterGrip), and the add-on it came from

do
  local stock, gain = W.SLOTS.loose[1], nil
  E.setEnabled(false)
  stock, gain = W.SLOTS.loose[1], W.COLD_GAIN
  check('off: winter.lua\'s own values', tune.attached() == nil and next(gain) ~= nil)
  check('off: the car\'s ruts taken back', run('packed', true) == nil and E.getSettings().on == false)
  E.setEnabled(true)
  check('on again: ruts sent', run('packed', true) ~= nil)
  E.onVehicleResetted(1); sentCmd = nil
  E.setEnabled(false)
  check('off right after a reset: the car\'s ruts taken back too', sentCmd ~= nil and sentCmd:find('set({})', 1, true) ~= nil, tostring(sentCmd))
  E.setEnabled(true)
  check('on: at work', run('packed', true) ~= nil and tune.attached() == W and W.SLOTS.loose[1] ~= stock and E.getSettings().on == true)
  winterRoadGrip = {}
  E.onUpdate(1, 1)
  check('the add-on on: nothing done twice', tune.attached() == nil and W.SLOTS.loose[1] == stock and sentCmd:find('set({})', 1, true) ~= nil, sentCmd)
  winterRoadGrip = nil
  check('... and at work again without it', run('packed', true) ~= nil and tune.attached() == W)
  -- the window's own On: the page's setting, after the window is closed off
  local asked, ended, askedAt = nil, 0, nil
  package.loaded['beamngEarth/settings'] = { set = function(k, v) asked, askedAt = k .. '=' .. tostring(v), ended end }
  ui_imgui = setmetatable({}, { __index = function() return function() return false end end })
  local im = getmetatable(ui_imgui)
  im.__index = function(_, k)
    if k == 'BoolPtr' or k == 'IntPtr' then return function(v) return { [0] = v } end end
    if k == 'Begin' then return function() return true end end
    if k == 'End' then return function() ended = ended + 1 end end
    if k == 'Checkbox' then return function(label, p) if label == 'On##wrg_on' then p[0] = false return true end return false end end
    return function() return false end
  end
  package.loaded['beamngEarth/wintergrip'] = nil
  local E2 = require('beamngEarth/wintergrip')
  E2.onExtensionLoaded()
  E2.toggleWindow()
  E2.onUpdate(0.1, 0.1)
  check('window On unticked: the setting written, outside the window', asked == 'winterGrip=false' and askedAt == 1, tostring(asked))
  E2.setEnabled(false)
  asked = nil
  E2.onUpdate(0.1, 0.1)
  check('off: the window is closed', asked == nil and ended == 1)
  package.loaded['beamngEarth/settings'] = nil
  E.onExtensionUnloaded()
  check('unloaded: all of winter.lua back', tune.attached() == nil and W.SLOTS.loose[1] == stock and W.COLD_GAIN == gain)
end

print(string.format('%d passed, %d failed', passed, failed))
if failed > 0 then os.exit(1) end
