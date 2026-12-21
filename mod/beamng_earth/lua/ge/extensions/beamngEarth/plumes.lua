-- BeamNG.Earth: power plants' steam plumes (a plain module, required by core; not an extension).
-- Ported from devo343's "Earth Power Plants" add-on (earthPowerPlants.lua: the plume maths, plumePath, streakPoints,
-- windAgo, spring, the cold factor, stretch, billow ageing and the fade hand-over), used with their written permission
-- (confirmed by the user 2026-11-27).
--
-- Each plume is a chain of billow clouds (TSStatics of the pre-built shapes in
-- /levels/beamng_earth/art/shapes/beamngEarth/power_plants/plumes/, tools/build_plume_assets.py; render only, no
-- collision) laid along a path worked out from the live wind: the buoyant steam rises from the mouth and slows as it
-- mixes while the wind carries it off (a calm day: a column a kilometre tall; a gale lays it low and long), the wind is
-- stronger higher up (the upper plume sheared further downwind), downwind billows are stretched along the wind. The
-- plume moves in real time: billows pour out of the mouth and travel along the path at the parcel's own speed, grow,
-- meander, turn, swell and settle ("boil"), fade into each other (two per slot, half a period apart: instanceColor
-- alpha) and dissolve at the end. A turn of the wind bends the fresh steam at the mouth first; older steam keeps its
-- line (a streak from the wind history). Every shape change eases on critically damped springs.
--
-- Weather (beamngEarth_weather and core_environment): the ground wind as the game blows it (its gusts and veer
-- included) for the drift, followed over WIND_TAU_S; the air temperature for the cold factor (colder air: the steam
-- lasts longer, the plume grows longer and fatter); the relative humidity (from the message's temperature and dew
-- point) for a modest humidity factor (dry air evaporates it sooner: shorter; humid air: longer). Without weather:
-- calm, 10 C, neutral humidity. Lighting is the engine's own (the billows' normals point mostly up: white by day, grey
-- at dusk, dark at night); the near particle steam (stock emitters) is only shown by day.
--
-- Near steam: within the tier's nearSteamM, the stock particle emitters BNGP_60 (towers; ParticleData
-- BNG_volcano_smoke) and BNGP_waterfallsteam (cooling cells) on stock ParticleEmitterNodes (lightExampleEmitterNodeData1),
-- as the stock levels place them (content/art_shapes.zip art/shapes/particles/managedParticleEmitterData.json, loaded by
-- lua/ge/server/server.lua at every level start). No custom datablocks, no PNG puffs.
--
-- Cost: nothing per frame while no plume exists or the module is off (core calls update only while M.active(), O(1)).
-- Per frame at most the tier's budget of billow moves (a setPosRot each, and an instanceColor write only when its
-- quantised alpha changed), building and re-laying included; near plumes are due every frame, farther ones less often,
-- still beyond animM (with fewer billows); over the budget the next frame starts where this one stopped. Deleting
-- (a plume going out of range or changing its level, off, reset) is done at once, outside the budget.
--
-- Interface (core and the plant stream):
--   plumes.setSources(owner, list)   list: { {id, x, y, z (the mouth centre, game m), r (mouth radius m),
--                                     kind = 'tower'|'stack'|'cells', fuel = 'C'|'N'|'G'|'O'|'B'|'T', closed = bool,
--                                     h = optional mouth height over the ground (m), prio = optional (higher wins)} };
--                                     replaces that owner's; one plume per id across owners (highest prio, then the
--                                     smallest owner key); closed: none
--   plumes.dropOwner(owner)   plumes.transform(xf)   plumes.update(dtReal, camX, camY, camZ)   plumes.active()
--   plumes.setEnabled(on)     plumes.setQuality('low'|'medium'|'high')   plumes.reset()   plumes.status()
local M = {}

M.DIR = '/levels/beamng_earth/art/shapes/beamngEarth/power_plants/plumes/'
M.MATERIALS = M.DIR .. 'plumes.materials.json'
M.MATERIAL_PROBE = 'bne_plume_n'
M.POOL = 4                 -- shapes per steam kind and age (tools/build_plume_assets.py POOL)
M.AGES = { 'y', 'm', 'o', 't' }

-- Quality tiers: budget (billow moves a frame), maxPlumes (the nearest shown), rangeM (none beyond), kScale (slots
-- vs the full plume), animM (still beyond), nearSteamM / maxEmitters / emitPerTower (stock particle steam).
M.TIERS = {
  low = { budget = 60, maxPlumes = 8, rangeM = 40000, kScale = 0.6, animM = 15000, nearSteamM = 2000,
    maxEmitters = 3, emitPerTower = 1 },          -- the Steam Deck's Handheld preset
  medium = { budget = 160, maxPlumes = 16, rangeM = 60000, kScale = 0.8, animM = 25000, nearSteamM = 3500,
    maxEmitters = 8, emitPerTower = 2 },
  high = { budget = 320, maxPlumes = 30, rangeM = 80000, kScale = 1.0, animM = 40000, nearSteamM = 5000,
    maxEmitters = 16, emitPerTower = 3 },
}
M.BUILD_COST = 4           -- a billow made counts as this many moves (createObject + registerObject + its place)
M.TICK_S = 0.25            -- the slow work (wind, distances, targets, emitters) at most this often
M.WIND_S = 1.0             -- the weather read this often ...
M.WIND_TAU_S = 8.0         -- ... the wind followed with this time constant (the plumes sway, never jump)
M.TEMP_TAU_S = 30.0        -- temperature and humidity followed over this
M.SELECT_S = 1.0           -- distances, levels, targets and emitters this often
M.STILL_S = 4.0            -- a still (far) plume re-laid this often
M.PATH_TAU_S = 3.0         -- a plume eases into a new shape over this
M.HIST_S = 600             -- wind history kept (s): a segment takes the wind its steam left the mouth in
M.HIST_DT = 0.5
M.RANGE_HYST_M = 3000
M.NIGHT_DAY = 0.25         -- the near particle steam only while the daylight share is at least this

M.EMITTER_NODE = 'lightExampleEmitterNodeData1'
M.EMITTERS = { tower = { emitter = 'BNGP_60', velocity = 4, lift = 2 },
  cells = { emitter = 'BNGP_waterfallsteam', velocity = 3, lift = 1 } }

------------------------------------------------------------------------------------------
-- pure helpers (mod/tests/test_plumes.lua)

local rad = math.pi / 180
local function clamp(x, a, b) return math.max(a, math.min(b, x)) end
M.clamp = clamp

-- EPP's djb2 string hash and Park-Miller stream (tools/build_plume_assets.py has the same).
function M.hash(s)
  local h = 5381
  for i = 1, #s do h = (h * 33 + s:byte(i)) % 4294967296 end
  return h
end

function M.rng(seed)
  local s = seed % 2147483647
  if s <= 0 then s = s + 2147483646 end
  return function(a, b)
    s = (s * 16807) % 2147483647
    local f = (s - 1) / 2147483646
    if a == nil then return f end
    return a + (b - a) * f
  end
end

-- Steam kinds (each a material bne_plume_<tag> and its billow shapes): L: visible length (x the plume's base length),
-- w0: exit speed (m/s), spread: how fast it widens, coldExp: how much cold and humidity grow it (flue gas is drier),
-- coldOnly: only seen in cold air (below 8 C, fully by -2 C).
M.STEAM = {
  n = { L = 1.2, w0 = 7, spread = 1.0, coldExp = 1.0 },       -- nuclear: bright, dense, the biggest
  c = { L = 1.0, w0 = 7, spread = 1.0, coldExp = 1.0 },       -- coal / oil / biomass towers: a shade warmer
  g = { L = 0.42, w0 = 9, spread = 1.1, coldExp = 0.9 },      -- gas cooling cells: thin, wispy, gone soon
  t = { L = 0.75, w0 = 8, spread = 1.25, coldExp = 1.0 },     -- geothermal: white wisps
  f = { L = 1.0, w0 = 12, spread = 0.8, coldExp = 0.5 },      -- coal / oil / biomass chimney: grey-buff flue gas
  v = { L = 1.0, w0 = 14, spread = 1.1, coldExp = 1.0, coldOnly = true },   -- gas stacks: vapour in the cold
}

-- The steam of a source: its tag (M.STEAM) by kind and fuel (EPP's layouts), nil for none, and whether it gets the
-- near particle steam. Nuclear and geothermal stacks give none (a vent stack; no flue gas).
function M.steamOf(kind, fuel)
  if kind == 'tower' then
    return (fuel == 'N') and 'n' or (fuel == 'T') and 't' or 'c', true
  elseif kind == 'stack' then
    if fuel == 'C' or fuel == 'O' or fuel == 'B' then return 'f', false end
    if fuel == 'G' then return 'v', false end
    return nil, false
  elseif kind == 'cells' then
    return (fuel == 'G') and 'g' or (fuel == 'T') and 't' or (fuel == 'N') and 'n' or 'c', true
  end
  return nil, false
end

-- A source's plume geometry from its mouth radius r (EPP's shapes: a 150 m tower's mouth 38.1 m across its radius,
-- plume 1100 m; a 200 m chimney's 5.5 m, 500 m; a cell bank's fan stack 34 m at scale 1, 1100 m). h: the mouth's
-- height over the ground when known (the wind profile), else estimated from r.
-- Returns { tag, emit, r0, L (m at 10 C, neutral humidity), K (slots), mouthH, lift (m over the mouth), w0, spread,
-- coldExp, coldOnly } or nil (no steam).
function M.geometry(kind, fuel, r, h)
  local tag, emit = M.steamOf(kind, fuel)
  if not tag then return nil end
  local st = M.STEAM[tag]
  r = clamp(tonumber(r) or 0, 0.5, 120)
  local g
  if kind == 'tower' then
    local s = r / 38.1
    g = { r0 = 0.95 * r, L = clamp(1100 * s, 300, 1800), K = 12, mouthH = h or clamp(150 * s, 30, 260), lift = 1.5 * s }
  elseif kind == 'stack' then
    g = { r0 = 1.3 * r, L = clamp(91 * r, 220, 800), K = (tag == 'v') and 6 or 8, mouthH = h or clamp(36 * r, 30, 300),
      lift = 2.4 * clamp(r / 5.5, 0.3, 2) }
  else
    g = { r0 = r, L = clamp(32 * r, 250, 1100), K = 10, mouthH = h or 20, lift = 0.5 }
  end
  g.tag, g.emit, g.L = tag, emit, g.L * st.L
  g.w0, g.spread, g.coldExp, g.coldOnly = st.w0, st.spread, st.coldExp, st.coldOnly
  return g
end

-- The age class of a billow at frac (0 the mouth, 1 the plume's end).
function M.billowAge(frac)
  if frac < 0.18 then return 'y' elseif frac < 0.45 then return 'm' elseif frac < 0.75 then return 'o' end
  return 't'
end

-- The shape file of pool member k (1..POOL) of steam tag at age.
function M.shapePath(tag, age, k)
  return ('%sbne_plume_%s_%s%d.dae'):format(M.DIR, tag, age, k)
end

-- How visible a cold-only vapour is (gas stacks): none above 8 C, fully from -2 C.
function M.coldVis(tempC)
  return clamp((8 - (tempC or 10)) / 10, 0, 1)
end

-- Piecewise linear through { {x, y}, ... } (ascending x), held at the ends.
local function piecewise(c, x)
  if x <= c[1][1] then return c[1][2] end
  for i = 1, #c - 1 do
    local a, b = c[i], c[i + 1]
    if x <= b[1] then return a[2] + (b[2] - a[2]) * (x - a[1]) / (b[1] - a[1]) end
  end
  return c[#c][2]
end

-- Cold: how much longer the visible plume is than at 10 C (the steam lasts longer before it evaporates in cold air,
-- and evaporates quickly in warm air).
M.COLD = { { -30, 2.9 }, { -20, 2.4 }, { -10, 1.9 }, { 0, 1.4 }, { 10, 1.0 }, { 20, 0.75 }, { 35, 0.45 } }
function M.coldFactor(tempC) return piecewise(M.COLD, tempC or 10) end

-- Humidity (added here, not EPP's): a plume's visible length is set by how fast its droplets evaporate into the air
-- around it, so drier air shortens it and humid air lengthens it. Kept modest on top of the cold factor (which already
-- carries most of the saturation effect): 1 at 70 % relative humidity, 0.7 at 20 % or below, 1.3 at saturation (fog,
-- rain). Missing humidity: 1.
M.HUMID = { { 20, 0.7 }, { 50, 0.85 }, { 70, 1.0 }, { 90, 1.15 }, { 100, 1.3 } }
function M.humidFactor(rh)
  if type(rh) ~= 'number' or rh ~= rh then return 1 end
  return piecewise(M.HUMID, rh)
end

-- Relative humidity (%) from the air temperature and dew point (C): the Magnus formula (Alduchov & Eskridge 1996).
-- nil when either is missing.
function M.relHumidity(tC, dewC)
  tC, dewC = tonumber(tC), tonumber(dewC)
  if not tC or not dewC then return nil end
  local function es(t) return math.exp(17.625 * t / (243.04 + t)) end
  return clamp(100 * es(math.min(dewC, tC)) / es(tC), 1, 100)
end

-- A plume's visible length and widening for the weather: L0 its base length; the cold and humidity factors raised to
-- coldExp; a cold-only vapour shortened as it fades out. Returns L, grow (the width's factor).
M.SIZE_MAX = 3.2
function M.plumeSize(L0, coldExp, spread, coldOnly, tempC, rh)
  local e = coldExp or 1
  local k = clamp((M.coldFactor(tempC) * M.humidFactor(rh)) ^ e, 0.3, M.SIZE_MAX)
  local L = L0 * k
  if coldOnly then L = L * (0.3 + 0.7 * M.coldVis(tempC)) end
  return L, k ^ 0.25 * (spread or 1)
end

-- Wind at height h (m over the ground) from the 10 m wind: the power law of a neutral surface layer, so the plume's
-- top is pushed harder than its foot (the shear). Held to 2.4 times the surface wind.
function M.windAt(u10, h)
  return u10 * clamp((math.max(h, 10) / 10) ^ 0.2, 1, 2.4)
end

-- The plume's centre line and slots. A parcel leaves the mouth at w0 m/s and slows as it mixes
-- (w = w0 / (1 + t / 25)^0.6) while the wind at its height carries it downwind. The visible plume ends after L m of
-- path. K slots are spaced closer near the mouth and grow as the plume entrains air (radius r0 + 0.28 grow s).
-- Returns { {dx, dz, r, s, v}, ... } (dx downwind, dz up, from the mouth; v the parcel's speed there) and the length.
function M.plumePath(u10, mouthH, r0, L, w0, K, grow)
  K, grow = K or 12, grow or 1
  local pts = { { 0, 0, 0, w0 + M.windAt(u10, mouthH) } }
  local x, z, s, t, dt = 0, 0, 0, 0, 1
  local tau = 25
  while s < L and t < 1800 do
    local w = w0 / (1 + t / tau) ^ 0.6
    local u = M.windAt(u10, mouthH + z) + 0.1          -- (a little drift even in a calm)
    x, z, t = x + u * dt, z + w * dt, t + dt
    s = s + math.sqrt(u * u + w * w) * dt
    pts[#pts + 1] = { x, z, s, math.sqrt(u * u + w * w) }
    if s > L then break end
    if t > 400 then dt = 4 elseif t > 100 then dt = 2 end
  end
  local total = math.min(s, L)
  local g = 1.22
  local denom = g ^ K - 1
  local out, j = {}, 1
  for i = 1, K do
    local si = total * (g ^ (i - 0.5) - 1) / denom
    while j < #pts - 1 and pts[j + 1][3] < si do j = j + 1 end
    local p, q = pts[j], pts[j + 1] or pts[j]
    local f = (q[3] > p[3]) and clamp((si - p[3]) / (q[3] - p[3]), 0, 1) or 0
    out[i] = { p[1] + (q[1] - p[1]) * f, p[2] + (q[2] - p[2]) * f, r0 + 0.28 * grow * si, si,
      p[4] + (q[4] - p[4]) * f }
  end
  for i = 1, K - 1 do                                    -- (no gaps: each at least the step to the next)
    local gap = out[i + 1][4] - out[i][4]
    if out[i][3] < gap then out[i][3] = gap end
  end
  return out, total
end

-- A billow's stretch along the wind: the farther down the plume and the stronger the wind, the longer and flatter.
function M.stretch(u10, frac)
  local k = clamp(u10 / 12, 0, 1) * clamp(frac * 1.5, 0, 1)
  return 1 + 0.9 * k, 1 - 0.3 * k
end

-- How a plume is drawn at distance d (m): level 0 moving with K slots (within min(15 km, animM)), 1 moving with 60 % of
-- them (within animM), 2 still with half of them. cur: its level now; a change needs HYST_M past the line.
-- Returns mode ('anim' | 'still'), slots, level.
M.HYST_M = 3000
function M.plumeMode(K, d, animM, cur)
  local t1 = math.min(15000, animM)
  local function level(x) return (x < t1) and 0 or ((x < animM) and 1 or 2) end
  local lvl = level(d)
  if cur then
    if lvl > cur then lvl = math.max(cur, level(d - M.HYST_M))
    elseif lvl < cur then lvl = math.min(cur, level(d + M.HYST_M)) end
  end
  if lvl == 0 then return 'anim', K, 0 end
  if lvl == 1 then return 'anim', math.max(3, math.ceil(K * 0.6)), 1 end
  return 'still', math.max(3, math.ceil(K / 2)), 2
end

-- How often a moving plume is moved (s): every frame within 6 km, then less often (a step there is under a pixel).
function M.animEvery(d)
  return clamp(((d or 0) - 6000) / 80000, 0, 0.5)
end

-- Each slot's period (s): the time a parcel takes to travel from it to the next at its own speed.
function M.slotPeriods(path)
  local K, per = #path, {}
  for i = 1, K do
    local gap
    if i < K then gap = path[i + 1][4] - path[i][4]
    else gap = (path[K][4] - (K > 1 and path[K - 1][4] or 0)) * 1.22 end
    per[i] = clamp(gap / math.max(0.5, path[i][5] or 5), 2.0, 150)
  end
  return per
end

-- A moving billow of slot i at phase f (0..1 between slot i and the next): its height, size and opacity. Two billows
-- per slot, half a phase apart: as one fades out at the next slot, its twin is at its fullest. The last slot's billows
-- dissolve as they go.
function M.billowShape(path, i, f)
  local K = #path
  local a, b = path[i], path[i + 1]
  local dz, r
  if b then
    dz, r = a[2] + (b[2] - a[2]) * f, a[3] + (b[3] - a[3]) * f
  else
    local p = path[i - 1] or { 0, 0, a[3] * 0.8 }
    dz, r = a[2] + (a[2] - p[2]) * f, a[3] * (1 + 0.25 * f)
  end
  local env = math.sin(math.pi * f) ^ 0.8
  local alpha = env
  if i == K then alpha = env * (1 - f) end
  r = r * (0.78 + 0.22 * env)                 -- (a little breathing: the hand-over is hidden even without the alpha)
  return dz, r, alpha
end

-- The same at time t for a billow of phase offset off with the slot's period fixed (tests, previews). In game each
-- billow carries its own phase and advances it frame by frame (a change of period changes its speed, never its place).
function M.billowAt(path, per, i, t, off)
  local f = (t / per[i] + off) % 1
  local dz, r, alpha = M.billowShape(path, i, f)
  local a, b = path[i], path[i + 1]
  local dx
  if b then dx = a[1] + (b[1] - a[1]) * f
  else local p = path[i - 1] or { 0 }; dx = a[1] + (a[1] - p[1]) * f end
  return dx, dz, r, alpha, f
end

-- The plume in plan, as a streak: the steam now at slot i left the mouth T_i seconds ago and was carried each leg of
-- its way by the wind of that moment. windAgo(s) -> vx, vy (the wind s seconds ago; nil or calm: fallbackYaw, degrees
-- counter-clockwise from +x). Returns {x, y} for slots 1 .. K + 1 (K + 1: the end of the last slot), from the mouth.
function M.streakPoints(path, per, windAgo, fallbackYaw)
  local K = #path
  local dx, T = {}, {}
  for i = 1, K do dx[i] = path[i][1] end
  dx[K + 1] = path[K][1] + (path[K][1] - (K > 1 and path[K - 1][1] or 0))
  T[1] = 0
  for i = 2, K + 1 do T[i] = T[i - 1] + per[i - 1] end
  local fy = (fallbackYaw or 0) * rad
  local function dir(ago)
    local vx, vy = windAgo(ago)
    if not vx or vx * vx + vy * vy < 0.04 then return math.cos(fy), math.sin(fy) end
    local l = math.sqrt(vx * vx + vy * vy)
    return vx / l, vy / l
  end
  local pts = {}
  for i = 1, K + 1 do
    local cx, cy = dir(T[i])
    local x, y = dx[1] * cx, dx[1] * cy          -- (mouth to slot 1: when it left)
    for j = 1, i - 1 do
      local ux, uy = dir(T[i] - T[j] - per[j] * 0.5)
      local L = dx[j + 1] - dx[j]
      x, y = x + L * ux, y + L * uy
    end
    pts[i] = { x, y }
  end
  return pts
end

-- The wind T seconds ago from a history { {t, vx, vy}, ... } (oldest first); the oldest when it does not reach back.
function M.windAgo(hist, now, T)
  local n = #hist
  if n == 0 then return nil end
  local at = now - T
  if at >= hist[n][1] then return hist[n][2], hist[n][3] end
  if at <= hist[1][1] then return hist[1][2], hist[1][3] end
  local lo, hi = 1, n
  while hi - lo > 1 do
    local mid = math.floor((lo + hi) / 2)
    if hist[mid][1] <= at then lo = mid else hi = mid end
  end
  local a, b = hist[lo], hist[hi]
  local f = (at - a[1]) / math.max(1e-6, b[1] - a[1])
  return a[2] + (b[2] - a[2]) * f, a[3] + (b[3] - a[3]) * f
end

-- A critically damped spring towards a target (exact over dt): the position and its speed both stay continuous when
-- the target steps, so the plume glides instead of pulsing with each new target.
function M.spring(x, v, target, omega, dt)
  local d = x - target
  local e = math.exp(-omega * dt)
  local tmp = (v + omega * d) * dt
  return target + (d + tmp) * e, (v - omega * tmp) * e
end

-- The daylight share (0 night .. 1 day) of core_environment's time of day (0 noon, 0.5 midnight): weather.dayShare.
function M.dayShare(tod)
  tod = tonumber(tod)
  if not tod then return 1 end
  return clamp(0.5 + 1.5 * math.cos(2 * math.pi * tod), 0, 1)
end

-- Ground wind: meteorological "from" direction and speed -> the vector the air moves along (+x east, +y north):
-- weather.windVec.
function M.windVec(ms, fromDeg)
  local t = (tonumber(fromDeg) or 0) * rad
  ms = tonumber(ms) or 0
  return -ms * math.sin(t), -ms * math.cos(t)
end

-- An alpha quantised to 1/64 (instanceColor writes only when this changes).
function M.quantAlpha(a)
  return math.floor(clamp(a, 0, 1) * 64 + 0.5) / 64
end

------------------------------------------------------------------------------------------
-- state

local enabled = true
local tierName, tier = 'medium', M.TIERS.medium
local owners = {}          -- owner -> { [id] = rec }
local index = {}           -- id -> { [owner] = rec }
local plumes = {}          -- id -> plume (one per id: near and far copies deduped)
local nLive = 0            -- plumes (closed and steamless sources make none)
local order = {}           -- the plumes, nearest first (each SELECT_S)
local cursor = 1           -- where the next frame's moves start (round robin over the budget)
local clock, acc, nextTick, nextWind, nextSelect, nextHist = 0, 0, 0, 0, 0, 0
local cam = { x = 0, y = 0, z = 0 }
local wind = { vx = 0, vy = 0, ms = 0, yaw = 0, tempC = 10, rh = nil }
local windT = { vx = 0, vy = 0, tempC = 10, rh = nil, set = false }
local windHist = {}
local day = 1
local materialsLoaded = false
local emitWarned = false
local stats = { moves = 0, maxMoves = 0, built = 0, deleted = 0, frames = 0, alphaWrites = 0 }
M._stats = stats

local function logW(msg) if log then log('W', 'beamngEarth', 'plumes: ' .. msg) end end

local function del(id)
  local o = id and scenetree.findObjectById(id)
  if o then o:delete(); stats.deleted = stats.deleted + 1 end
end

local function delBillows(p)
  for _, b in ipairs(p.bill or {}) do del(b.id) end
  p.bill, p.complete, p.cur, p.tgt, p.todo = {}, false, nil, nil, nil
end

local function delEmitters(p)
  for _, id in ipairs(p.emit or {}) do del(id) end
  p.emit = nil
end

local function dropPlume(id)
  local p = plumes[id]
  if not p then return end
  delBillows(p)
  delEmitters(p)
  plumes[id] = nil
  nLive = nLive - 1
  for i, q in ipairs(order) do if q == p then table.remove(order, i); break end end
end

------------------------------------------------------------------------------------------
-- sources

local KINDS = { tower = true, stack = true, cells = true }

local function record(owner, s)
  if type(s) ~= 'table' then return nil end
  local id, x, y, z = s.id, tonumber(s.x), tonumber(s.y), tonumber(s.z)
  if (type(id) ~= 'string' and type(id) ~= 'number') or not (x and y and z) or x ~= x or y ~= y or z ~= z then
    return nil
  end
  if not KINDS[s.kind] then return nil end
  return { id = tostring(id), owner = owner, x = x, y = y, z = z, r = tonumber(s.r) or 10, h = tonumber(s.h),
    kind = s.kind, fuel = tostring(s.fuel or 'C'), closed = s.closed == true, prio = tonumber(s.prio) or 0 }
end

-- The record a plume follows among its owners': the highest prio, then the smallest owner key (deterministic, never
-- the delivery order).
local function preferred(id)
  local best
  for owner, r in pairs(index[id] or {}) do
    if not best or r.prio > best.prio or (r.prio == best.prio and owner < best.owner) then best = r end
  end
  return best
end

local function newPlume(rec, g)
  local p = { id = rec.id, rec = rec, g = g, bill = {}, complete = false, d = math.huge, shown = false,
    pool = M.hash(rec.id) % M.POOL, lastAnim = clock, nextAnim = 0 }
  plumes[rec.id] = p
  nLive = nLive + 1
  order[#order + 1] = p
  return p
end

M.MOVE_EPS_M = 0.05       -- m: a source moved less than this is the same one (plantstream.reanchor after transform)
local function reconcile(id)
  local rec = preferred(id)
  local g = rec and not rec.closed and M.geometry(rec.kind, rec.fuel, rec.r, rec.h) or nil
  local p = plumes[id]
  if not g then
    if p then dropPlume(id) end
    return
  end
  if not p then newPlume(rec, g); return end
  local old, oldRec = p.g, p.rec
  p.rec, p.g = rec, g
  if old.tag ~= g.tag or old.K ~= g.K or old.r0 ~= g.r0 or old.L ~= g.L or old.mouthH ~= g.mouthH then
    delBillows(p)              -- (another kind of steam or size: made again, within the budget)
    delEmitters(p)
    p.lvl, p.mode, p.n = nil, nil, nil
  elseif math.abs(oldRec.x - rec.x) > M.MOVE_EPS_M or math.abs(oldRec.y - rec.y) > M.MOVE_EPS_M
      or math.abs(oldRec.z - rec.z) > M.MOVE_EPS_M then   -- (a rebase's re-placed sources agree to float noise)
    p.needPlace = true         -- (moved: re-laid in the next frames, within the budget)
    if p.emit then delEmitters(p) end
  end                          -- (the same again, a stream's repeat: nothing)
end

-- Replace one owner's sources (an empty list or nil drops them).
function M.setSources(owner, list)
  owner = tostring(owner)
  local old = owners[owner] or {}
  local new = {}
  for _, s in ipairs(type(list) == 'table' and list or {}) do
    local r = record(owner, s)
    if r and not new[r.id] then new[r.id] = r end
  end
  owners[owner] = next(new) and new or nil
  local touched = {}
  for id in pairs(old) do touched[id] = true end
  for id in pairs(new) do touched[id] = true end
  local ids = {}
  for id in pairs(touched) do ids[#ids + 1] = id end
  table.sort(ids)
  for _, id in ipairs(ids) do
    local e = index[id] or {}
    e[owner] = new[id]
    index[id] = next(e) and e or nil
    reconcile(id)
  end
end

function M.dropOwner(owner) M.setSources(owner, {}) end

------------------------------------------------------------------------------------------
-- objects

local function ensureMaterials()
  if materialsLoaded then return end
  materialsLoaded = true
  -- (the level loader loads every *materials.json under the level folder; elsewhere, tests and other levels: here)
  if scenetree.findObject(M.MATERIAL_PROBE) then return end
  local ok, err = pcall(loadJsonMaterialsFile, M.MATERIALS)
  if not ok then logW('could not load ' .. M.MATERIALS .. ': ' .. tostring(err)) end
end

-- BeamNG's setPosRot takes the rotation's conjugate (as windturbines.lua): yaw degrees counter-clockwise about +z.
-- (one scale vector for every move: the engine copies it, as trees.lua's itemVec; a new vec3 a billow a frame was
-- the live animation's garbage, tq549)
local scaleVec = nil
local function place(o, x, y, z, yawDeg, sx, sy, sz)
  local h = (yawDeg or 0) * rad / 2
  if not scaleVec then scaleVec = vec3(0, 0, 0) end
  scaleVec:set(sx, sy, sz)
  o:setScale(scaleVec)
  o:setPosRot(x, y, z, 0, 0, -math.sin(h), math.cos(h))
end

local function makeBillow(path)
  local o = createObject('TSStatic')
  o.useInstanceRenderData = true             -- (instanceColor alpha x the material's opacity: trafficvisuals.lua)
  o:setField('instanceColor', 0, '1 1 1 0')
  o:setField('shapeName', 0, path)
  o:setField('collisionType', 0, 'None')     -- (render only: never a collision rebuild)
  o:setField('decalType', 0, 'None')
  o:setField('castShadows', 0, 'false')
  o:setField('dynamic', 0, 'true')           -- (no static shadow-map redraw when added: farfield.lua)
  o:setField('meshCulling', 0, '0')
  o.canSave = false
  o:registerObject('')
  if scenetree.MissionGroup then scenetree.MissionGroup:addObject(o) end
  return o
end

local function setAlpha(o, b, alpha)
  local a = M.quantAlpha(alpha)
  if b.alpha == a then return end
  b.alpha = a
  o:setField('instanceColor', 0, ('1 1 1 %.4f'):format(a))
  if o.updateInstanceRenderData then o:updateInstanceRenderData() end
  stats.alphaWrites = stats.alphaWrites + 1
end

local pathCache = {}

-- The plume's target shape: its path for the followed wind, cold and humidity, its periods, its streak in plan.
local function plumeTargets(p)
  local g = p.g
  local L, grow = M.plumeSize(g.L, g.coldExp, g.spread, g.coldOnly, wind.tempC, wind.rh)
  local key = ('%.1f|%.0f|%.1f|%d|%.0f|%.2f|%.2f'):format(g.r0, L, g.w0, p.n, g.mouthH, grow, wind.ms)
  local e = pathCache[key]
  if not e then
    local path = M.plumePath(wind.ms, g.mouthH, g.r0, L, g.w0, p.n, grow)
    e = { path = path, per = M.slotPeriods(path) }
    pathCache[key] = e
  end
  p.tgt, p.perT = e.path, e.per
  p.planT = M.streakPoints(e.path, e.per, function(ago) return M.windAgo(windHist, clock, ago) end, wind.yaw)
end

local function copyPath(t)
  local o = {}
  for i, e in ipairs(t) do o[i] = { e[1], e[2], e[3], e[4], e[5] } end
  return o
end

-- Ease the plume's shape, periods and streak towards their targets over dt (springs; periods: first order).
local function easePlume(p, dt)
  if not p.cur or #p.cur ~= #p.tgt then
    p.cur, p.curV, p.per, p.plan, p.planV = copyPath(p.tgt), {}, {}, {}, {}
    for i, v in ipairs(p.perT) do p.per[i] = v end
    for i in ipairs(p.tgt) do p.curV[i] = { 0, 0, 0 } end
    for i, v in ipairs(p.planT) do p.plan[i], p.planV[i] = { v[1], v[2] }, { 0, 0 } end
    return
  end
  if dt <= 0 then return end
  local w = 2 / M.PATH_TAU_S
  local k = 1 - math.exp(-dt / M.PATH_TAU_S)
  local spring = M.spring
  for i, e in ipairs(p.cur) do
    local t, v = p.tgt[i], p.curV[i]
    for j = 1, 3 do e[j], v[j] = spring(e[j], v[j], t[j], w, dt) end
    e[4] = e[4] + (t[4] - e[4]) * k
    e[5] = e[5] + (t[5] - e[5]) * k
    p.per[i] = p.per[i] + (p.perT[i] - p.per[i]) * k
  end
  for i, q in ipairs(p.plan) do
    local t, v = p.planT[i], p.planV[i]
    q[1], v[1] = spring(q[1], v[1], t[1], w, dt)
    q[2], v[2] = spring(q[2], v[2], t[2], w, dt)
  end
end

-- One billow placed (its slot, phase, meander, boil, stretch, fade). yaws: each slot's heading.
local function placeBillow(p, b, o, mx, my, mz, yaws, vis)
  local path, plan, n, t = p.cur, p.plan, #p.cur, clock
  local px, py, dz, r, alpha, frac, yaw
  if b.slot == 0 then                                       -- the core over the mouth: always there
    px, py, dz, r, alpha, frac, yaw = 0, 0, path[1][2] * 0.5, p.g.r0 * 1.05, 1, 0, yaws[1]
  elseif p.mode == 'still' then
    local q = path[b.slot]
    px, py = plan[b.slot][1], plan[b.slot][2]
    dz, r, alpha, frac, yaw = q[2], q[3], 1, b.slot / n, yaws[b.slot]
  else
    local f = b.ph
    dz, r, alpha = M.billowShape(path, b.slot, f)
    local p0, p1 = plan[b.slot], plan[b.slot + 1]
    px, py = p0[1] + (p1[1] - p0[1]) * f, p0[2] + (p1[2] - p0[2]) * f
    local y0, y1 = yaws[b.slot], yaws[math.min(b.slot + 1, n)]
    yaw = y0 + (((y1 - y0 + 180) % 360) - 180) * f
    frac = (b.slot - 1 + f) / n
  end
  -- meander: a slow sideways and vertical wander, bigger downstream; and a slow turn of the lobes
  local wob = r * 0.10 * frac
  local yr = yaw * rad
  local side = wob * math.sin(t * b.w1 + b.p1)
  local lift = wob * 0.5 * math.sin(t * b.w2 + b.p2)
  local st, fl = M.stretch(wind.ms, frac)
  -- boiling: a slow swell and settle, strongest where the steam is youngest and most buoyant
  local boil = 1 + b.boil * (1 - 0.6 * frac) * math.sin(t * b.w4 + b.p4)
  place(o, mx + px - math.sin(yr) * side, my + py + math.cos(yr) * side, mz + dz + lift,
    yaw + b.turn * math.sin(t * b.w3 + b.p3), r * st * boil, r * boil, r * fl * (2 - boil))
  setAlpha(o, b, alpha * (1 - 0.8 * frac ^ 2.2) * vis)    -- (dense to the last third, then evaporating away)
end

local function slotYaws(p)
  local plan, n = p.plan, #p.cur
  local yaws = p.yaws or {}
  p.yaws = yaws
  for i = 1, n do
    local ex, ey = plan[i + 1][1] - plan[i][1], plan[i + 1][2] - plan[i][2]
    yaws[i] = (ex * ex + ey * ey > 1) and (math.atan2(ey, ex) / rad) or wind.yaw
  end
  return yaws
end

local function mouthOf(p)
  return p.rec.x, p.rec.y, p.rec.z + p.g.lift
end

-- Move every made billow of the plume over dt (0: only lay them out). Returns the moves made.
local function placePlume(p, dt)
  if not p.tgt then plumeTargets(p) end
  dt = clamp(dt or 0, 0, (p.mode == 'still') and M.STILL_S or 1)
  easePlume(p, dt)
  local mx, my, mz = mouthOf(p)
  local vis = p.g.coldOnly and M.coldVis(wind.tempC) or 1
  local yaws = slotYaws(p)
  local moves = 0
  for _, b in ipairs(p.bill) do
    local o = scenetree.findObjectById(b.id)
    if o then
      if b.slot > 0 and p.mode ~= 'still' then b.ph = (b.ph + dt / p.per[b.slot]) % 1 end
      placeBillow(p, b, o, mx, my, mz, yaws, vis)
      moves = moves + 1
    end
  end
  return moves
end

-- The plume's billows to make: { slot, phase offset } (the core, then two per slot half a period apart; one per slot
-- when still), with their random wander.
local function billowPlan(p)
  local r = M.rng(M.hash(p.id .. '|' .. p.g.tag))
  local list = {}
  local function add(slot, off)
    local n = p.n
    local age = M.billowAge(n > 0 and math.max(slot - 0.5, 0) / n or 0)
    local k = (p.pool + #list) % M.POOL + 1
    list[#list + 1] = { shape = M.shapePath(p.g.tag, age, k), slot = slot, ph = off, turn = r(4, 12),
      w1 = r(0.03, 0.07), w2 = r(0.04, 0.08), w3 = r(0.02, 0.05), p1 = r(0, 6.28), p2 = r(0, 6.28), p3 = r(0, 6.28),
      boil = r(0.04, 0.08), w4 = r(0.35, 0.7), p4 = r(0, 6.28) }
  end
  add(0, 0)
  for i = 1, p.n do
    if p.mode == 'still' then add(i, 0)
    else
      local o0 = r(0, 1)
      add(i, o0)
      add(i, (o0 + 0.5) % 1)
    end
  end
  return list
end

-- Make the plume's next billows within `room` moves (BUILD_COST each); returns the moves used.
local function buildStep(p, room)
  if not p.todo then
    delBillows(p)
    p.todo, p.todoAt = billowPlan(p), 1
    plumeTargets(p)
    easePlume(p, 0)
  end
  ensureMaterials()
  local used = 0
  local mx, my, mz = mouthOf(p)
  local vis = p.g.coldOnly and M.coldVis(wind.tempC) or 1
  local yaws = slotYaws(p)
  while p.todoAt <= #p.todo and used + M.BUILD_COST <= room do
    local spec = p.todo[p.todoAt]
    p.todoAt = p.todoAt + 1
    used = used + M.BUILD_COST
    local ok, o = pcall(makeBillow, spec.shape)
    if ok and o then
      local b = spec
      b.id, b.shape = o:getID(), nil
      p.bill[#p.bill + 1] = b
      placeBillow(p, b, o, mx, my, mz, yaws, vis)
      stats.built = stats.built + 1
    else
      logW('billow failed: ' .. tostring(o))
    end
  end
  if p.todoAt > #p.todo then
    p.todo, p.complete, p.lastAnim, p.needPlace = nil, true, clock, false
  end
  return used
end

------------------------------------------------------------------------------------------
-- near particle steam (stock emitters)

local function emitterOk(name)
  if scenetree.findObject(name) and scenetree.findObject(M.EMITTER_NODE) then return true end
  if not emitWarned then
    emitWarned = true
    logW('stock emitter ' .. name .. ' or ' .. M.EMITTER_NODE .. ' missing: no near particle steam')
  end
  return false
end

local function makeEmitters(p)
  local spec = M.EMITTERS[p.rec.kind]
  if not spec or not emitterOk(spec.emitter) then return 0 end
  local n = (p.rec.kind == 'tower') and tier.emitPerTower or 1
  local ids = {}
  local a0 = (M.hash(p.id) % 360) * rad
  for i = 1, n do
    local ok, o = pcall(function()
      local e = createObject('ParticleEmitterNode')
      e:setField('dataBlock', 0, M.EMITTER_NODE)
      e:setField('emitter', 0, spec.emitter)
      e:setField('velocity', 0, tostring(spec.velocity))
      e:setField('active', 0, '1')
      e.canSave = false
      e:registerObject('')
      if scenetree.MissionGroup then scenetree.MissionGroup:addObject(e) end
      local rr = (n > 1) and p.rec.r * 0.5 or 0
      local a = a0 + (i - 1) * 2 * math.pi / n
      e:setPosRot(p.rec.x + rr * math.cos(a), p.rec.y + rr * math.sin(a), p.rec.z + spec.lift, 0, 0, 0, 1)
      return e
    end)
    if ok and o then ids[#ids + 1] = o:getID() else logW('emitter failed: ' .. tostring(o)) end
  end
  p.emit = ids
  return #ids
end

-- The emitters on the nearest plumes within nearSteamM (by day), at most maxEmitters nodes; two plumes' worth made a
-- tick at most.
local function syncEmitters()
  local nodes, made = 0, 0
  for _, p in ipairs(order) do
    local want = p.shown and p.g.emit and day >= M.NIGHT_DAY and p.d <= tier.nearSteamM
    if want then
      local need = (p.rec.kind == 'tower') and tier.emitPerTower or 1
      if p.emit and #p.emit ~= need then delEmitters(p) end
      if nodes + need > tier.maxEmitters then want = false end
      if want then
        if not p.emit and made < 2 then makeEmitters(p); made = made + 1 end
        nodes = nodes + (p.emit and #p.emit or 0)
      end
    end
    if not want and p.emit then delEmitters(p) end
  end
end

------------------------------------------------------------------------------------------
-- weather

-- The wind as the game blows it (core_environment's ground wind: our real wind with its gusts and veer), else the
-- weather message's speed and direction; the temperature (C) and relative humidity (%) of the message shown.
-- Without any: calm, 10 C, no humidity (neutral).
function M.readWeather()
  local vx, vy, tempC, rh
  local env = rawget(_G, 'core_environment')
  if type(env) == 'table' and type(env.getGroundWind) == 'function' then
    -- (the game's vec3 is cdata, not a table: read its fields inside the pcall)
    local ok, x, y = pcall(function() local w = env.getGroundWind(); return tonumber(w.x), tonumber(w.y) end)
    if ok and x and y and x == x and y == y then vx, vy = x, y end
  end
  local wx = rawget(_G, 'beamngEarth_weather')
  local msg
  if type(wx) == 'table' and type(wx.current) == 'function' then
    local ok, m = pcall(wx.current)
    if ok and type(m) == 'table' then msg = m end
  end
  if msg then
    if not vx and type(msg.wind) == 'table' then vx, vy = M.windVec(msg.wind.ms, msg.wind.fromDeg) end
    tempC = tonumber(msg.tempC) or tonumber(msg.slTempC)
    rh = M.relHumidity(tempC, msg.dewC)
  end
  return vx or 0, vy or 0, tempC or 10, rh
end

local function readDay()
  local env = rawget(_G, 'core_environment')
  if type(env) ~= 'table' or type(env.getTimeOfDay) ~= 'function' then return 1 end
  local ok, tod = pcall(env.getTimeOfDay)
  if not ok or type(tod) ~= 'table' then return 1 end
  return M.dayShare(tod.time)
end

local function followWind(dt)
  if not windT.set then return end
  local k = 1 - math.exp(-dt / M.WIND_TAU_S)
  local kt = 1 - math.exp(-dt / M.TEMP_TAU_S)
  wind.vx = wind.vx + (windT.vx - wind.vx) * k
  wind.vy = wind.vy + (windT.vy - wind.vy) * k
  wind.tempC = wind.tempC + (windT.tempC - wind.tempC) * kt
  if windT.rh and wind.rh then wind.rh = wind.rh + (windT.rh - wind.rh) * kt else wind.rh = windT.rh end
  wind.ms = math.sqrt(wind.vx ^ 2 + wind.vy ^ 2)
  if wind.ms > 0.05 then wind.yaw = math.atan2(wind.vy, wind.vx) / rad end
  if clock >= nextHist then
    nextHist = clock + M.HIST_DT
    windHist[#windHist + 1] = { clock, wind.vx, wind.vy }
    local keep = math.floor(M.HIST_S / M.HIST_DT)
    if #windHist > keep + 200 then           -- (compacted every 100 s, not every entry)
      local t = {}
      for i = #windHist - keep + 1, #windHist do t[#t + 1] = windHist[i] end
      windHist = t
    end
  end
end

------------------------------------------------------------------------------------------
-- the loop

local function selectPlumes()
  pathCache = {}
  for _, p in ipairs(order) do
    local x, y, z = mouthOf(p)
    p.d = math.sqrt((x - cam.x) ^ 2 + (y - cam.y) ^ 2 + (z - cam.z) ^ 2)
  end
  table.sort(order, function(a, b) if a.d ~= b.d then return a.d < b.d end return a.id < b.id end)
  local shown = 0
  for _, p in ipairs(order) do
    local g = p.g
    local inRange = p.d <= tier.rangeM + (p.shown and M.RANGE_HYST_M or 0)
    local visible = true
    if g.coldOnly then          -- (a vapour seen only in the cold: none at all when warm)
      visible = (p.shown and wind.tempC < 9) or wind.tempC < 8
    end
    local want = inRange and visible and shown < tier.maxPlumes
    if want then
      shown = shown + 1
      local K = math.max(3, math.floor(g.K * tier.kScale + 0.5))
      local mode, n, lvl = M.plumeMode(K, p.d, tier.animM, p.lvl)
      if mode ~= p.mode or n ~= p.n then
        p.todo = nil
        delBillows(p)
      end
      p.mode, p.n, p.lvl = mode, n, lvl
      p.every = M.animEvery(p.d)
      if p.complete then
        plumeTargets(p)
        if mode == 'still' and clock - (p.lastPlace or -1e9) >= M.STILL_S then p.needPlace = true end
      end
    elseif p.shown or #p.bill > 0 or p.todo then
      p.todo = nil
      delBillows(p)
      p.lvl, p.mode, p.n = nil, nil, nil
    end
    p.shown = want
  end
  syncEmitters()
end

local function tick(dt)
  if clock >= nextWind then
    nextWind = clock + M.WIND_S
    local vx, vy, tC, rh = M.readWeather()
    if not windT.set then
      wind.vx, wind.vy, wind.tempC, wind.rh = vx, vy, tC, rh
      wind.ms = math.sqrt(vx * vx + vy * vy)
      if wind.ms > 0.05 then wind.yaw = math.atan2(vy, vx) / rad end
    end
    windT.vx, windT.vy, windT.tempC, windT.rh, windT.set = vx, vy, tC, rh, true
    day = readDay()
  end
  followWind(dt)
  if clock >= nextSelect then
    nextSelect = clock + M.SELECT_S
    selectPlumes()
  end
end

-- One frame's billow work within the budget: at most one plume being made (nearest first), then the moves of the
-- plumes due, round robin from where the last frame stopped.
local function animate(budget)
  local used = 0
  for _, p in ipairs(order) do
    if p.shown and not p.complete then
      used = used + buildStep(p, budget - used)
      break
    end
  end
  local n = #order
  if n == 0 then return used end
  if cursor > n then cursor = 1 end
  local start, stopAt = cursor, nil
  for k = 0, n - 1 do
    local i = (start - 1 + k) % n + 1
    local p = order[i]
    if p.shown and p.complete and (p.needPlace or (p.mode == 'anim' and clock >= p.nextAnim)) then
      local cost = #p.bill
      if used + cost > budget then stopAt = i; break end
      used = used + placePlume(p, clock - p.lastAnim)
      p.lastAnim, p.lastPlace, p.needPlace = clock, clock, false
      p.nextAnim = clock + (p.every or 0)
    end
  end
  cursor = stopAt or (start % n + 1)
  return used
end

-- Per frame (core, only while M.active()): dtReal seconds, the camera's position.
function M.update(dtReal, camX, camY, camZ)
  if not enabled or nLive == 0 then return end
  dtReal = clamp(tonumber(dtReal) or 0, 0, 0.5)
  clock = clock + dtReal
  acc = acc + dtReal
  cam.x, cam.y, cam.z = tonumber(camX) or cam.x, tonumber(camY) or cam.y, tonumber(camZ) or cam.z
  if clock >= nextTick then
    nextTick = clock + M.TICK_S
    tick(acc)
    acc = 0
  end
  local used = animate(tier.budget)
  stats.moves, stats.frames = used, stats.frames + 1
  if used > stats.maxMoves then stats.maxMoves = used end
end

function M.active() return enabled and nLive > 0 end

local function deleteAll()
  for _, p in pairs(plumes) do
    p.todo = nil
    delBillows(p)
    delEmitters(p)
    p.shown, p.lvl, p.mode, p.n = false, nil, nil, nil
  end
end

function M.setEnabled(on)
  on = on and true or false
  if on == enabled then return end
  enabled = on
  if not on then deleteAll() else nextSelect = clock end
end

function M.setQuality(t)
  local nt = M.TIERS[t] and t or 'medium'
  if nt == tierName then return end
  tierName, tier = nt, M.TIERS[nt]
  for _, p in pairs(plumes) do p.lvl = nil; if p.emit then delEmitters(p) end end   -- (made again at the next select)
  nextSelect = clock
end

-- Level end / teleport: everything goes (objects, sources, wind history).
function M.reset()
  deleteAll()
  owners, index, plumes, order, nLive, cursor = {}, {}, {}, {}, 0, 1
  windHist, windT.set, pathCache = {}, false, {}
  wind.vx, wind.vy, wind.ms, wind.yaw, wind.tempC, wind.rh = 0, 0, 0, 0, 10, nil
  clock, acc, nextTick, nextWind, nextSelect, nextHist = 0, 0, 0, 0, 0, 0
end

-- After a rebase: every source and made object moved by xf (p_new = R p + t), its plume's state kept; the wind, its
-- history and every plume's streak turned by R's yaw. The near particle steam is made again (its particles in the air
-- would stay at the old place).
function M.transform(xf)
  local ox, oy = xf:apply(0, 0, 0)
  local ex, ey = xf:apply(1, 0, 0)
  local th = math.atan2(ey - oy, ex - ox)
  local c, s = math.cos(th), math.sin(th)
  local function rot(t, i, j) local x, y = t[i], t[j]; t[i], t[j] = c * x - s * y, s * x + c * y end
  for _, set in pairs(owners) do
    for _, r in pairs(set) do r.x, r.y, r.z = xf:apply(r.x, r.y, r.z) end
  end
  local w = { wind.vx, wind.vy }; rot(w, 1, 2); wind.vx, wind.vy = w[1], w[2]
  w = { windT.vx, windT.vy }; rot(w, 1, 2); windT.vx, windT.vy = w[1], w[2]
  wind.yaw = wind.yaw + th / rad
  for _, h in ipairs(windHist) do rot(h, 2, 3) end
  for _, p in pairs(plumes) do
    for _, t in ipairs({ p.plan or {}, p.planT or {}, p.planV or {} }) do
      for _, q in ipairs(t) do rot(q, 1, 2) end
    end
    if p.emit then delEmitters(p) end
    if p.complete and p.cur then
      local mx, my, mz = mouthOf(p)
      local vis = p.g.coldOnly and M.coldVis(wind.tempC) or 1
      local yaws = slotYaws(p)
      for _, b in ipairs(p.bill) do
        local o = scenetree.findObjectById(b.id)
        if o then placeBillow(p, b, o, mx, my, mz, yaws, vis) end
      end
    elseif p.todo then
      p.todo = nil
      delBillows(p)            -- (half made: made again in the new frame)
    end
  end
  nextSelect = clock
end

function M.status()
  local nSrc, shown, billows, emitters, building = 0, 0, 0, 0, 0
  for _, set in pairs(owners) do for _ in pairs(set) do nSrc = nSrc + 1 end end
  for _, p in pairs(plumes) do
    if p.shown then shown = shown + 1 end
    billows = billows + #p.bill
    emitters = emitters + (p.emit and #p.emit or 0)
    if p.shown and not p.complete then building = building + 1 end
  end
  return { enabled = enabled, quality = tierName, budget = tier.budget, sources = nSrc, plumes = nLive, shown = shown,
    building = building, billows = billows, emitters = emitters, movesLastFrame = stats.moves,
    maxMoves = stats.maxMoves, built = stats.built, alphaWrites = stats.alphaWrites,
    wind = { ms = wind.ms, yaw = wind.yaw, tempC = wind.tempC, rh = wind.rh }, day = day }
end

-- (tests) a plume's internals by id
M._plume = function(id) return plumes[id] end
M._wind = function() return wind end
M._hist = function() return windHist end

return M
