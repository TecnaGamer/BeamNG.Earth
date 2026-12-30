-- Winter road details (wintergrip.lua): the grip values BeamNG.Earth's winter.lua puts on the roads (its M.SLOTS, M.GRIT, M.ICE_WARM /
-- M.ICE_COLD, M.GROUND), retuned in place, and a "cold dry" slot for a cleared winter road.
--
-- The presets are real roads: 100 % is what cars reach on them. A slot's static value gives ~0.9 of itself in g in a
-- full stop (Earth's own calibration runs, winter.lua CALIBRATION), so a slot is the measured friction / 0.9. Measured:
--   packed snow  0.29-0.38 studless, 0.24-0.33 studded, 0.23-0.27 all-season; hardly any difference 0 / -29 degC
--                (Lu 1994, 1995, Fairbanks, stops from 25 mph; in Scheibe 2002, WSDOT WA-RD 551.1)
--   icy          0.25 studless, 0.24 studded, 0.19 all-season at -12..-29 degC (the same)
--   smooth ice   0.09-0.11 at 0 degC, 0.14-0.21 with studs; 0.09-0.25 and 0.14-0.26 at -1..-14 (VTI 1988, the same);
--                a road's ice is rough, not a rink: since 2026-12-30 the upper half of that range (Earth adds 0.02 on tracks)
--   black ice    (a film on asphalt, whose grain still reaches the tyre) 0.15-0.30, wet 0.05-0.10 (VTI meddelande 911A, 2001);
--                until 2026-12-28 it had smooth ice's values here, under Earth's own
--   slush        0.35-0.40 (Japanese J. Forensic Sci. Tech.); loose snow ~0.2, sanded packed snow 0.30-0.38 (Russian
--                road guides)
-- Wet and cold dry asphalt and frost: no table found, estimates (winter tyres ~10 % under all-season ones there).
-- Nothing of Earth's file is changed: its tables are written while this is on and put back when it is off.
local M = {}

M.DRY = { 0.96, 0.67 }       -- the stock ASPHALT_OLD (static, sliding): no slot goes above it
M.COLD_C = 3                 -- pavement at or under this (degC): a dry road is a "cold dry" one

-- Per preset: slots { static, sliding } (the rest of each slot: roughness, Stribeck, collision type, depth stays
-- Earth's), the gritted floor (ice; gritSnow: packed snow), ice by temperature ({degC, static} near 0 and at -15), the open ground's depth bins,
-- the cold dry road.
M.PRESETS = {
  winter = {
    label = 'Winter tyres',
    slots = {
      damp = { 0.84, 0.61 }, wet = { 0.78, 0.54 }, salt_wet = { 0.72, 0.50 },
      frost = { 0.40, 0.33 }, black_ice = { 0.21, 0.175 }, wet_ice = { 0.11, 0.085 },
      slush = { 0.39, 0.32 }, dusting = { 0.45, 0.38 }, loose = { 0.30, 0.26 },
      packed = { 0.31, 0.27 }, packed_icy = { 0.21, 0.175 },
    },
    grit = { 0.30, 0.255 }, gritSnow = { 0.37, 0.32 },
    iceWarm = { -1, 0.17 }, iceCold = { -15, 0.27 },
    ground = { { 0.42, 0.36 }, { 0.36, 0.31 }, { 0.33, 0.29 }, { 0.32, 0.28 }, { 0.31, 0.27 }, { 0.30, 0.26 } },
    coldDry = { warm = { 3, 0.86, 0.62 }, cold = { -20, 0.76, 0.56 } },
    coldGain = { packed = 1.12, packed_icy = 1.25, black_ice = 1.4, frost = 1.15, loose = 1.1, dusting = 1.1 },
  },
  studded = {
    label = 'Studded tyres',
    slots = {
      damp = { 0.81, 0.59 }, wet = { 0.75, 0.52 }, salt_wet = { 0.69, 0.48 },
      frost = { 0.43, 0.36 }, black_ice = { 0.25, 0.22 }, wet_ice = { 0.16, 0.14 },
      slush = { 0.39, 0.32 }, dusting = { 0.45, 0.38 }, loose = { 0.31, 0.27 },
      packed = { 0.33, 0.29 }, packed_icy = { 0.24, 0.21 },
    },
    grit = { 0.30, 0.255 }, gritSnow = { 0.37, 0.32 },
    iceWarm = { -1, 0.21 }, iceCold = { -15, 0.27 },
    ground = { { 0.42, 0.36 }, { 0.37, 0.32 }, { 0.34, 0.30 }, { 0.33, 0.29 }, { 0.32, 0.28 }, { 0.31, 0.27 } },
    coldDry = { warm = { 3, 0.83, 0.60 }, cold = { -20, 0.73, 0.54 } },   -- (studs cost grip on bare asphalt)
    -- (studs bite worse in hard ice: they lose in the frost what the rubber gains)
    coldGain = { packed = 1.03, packed_icy = 1.08, black_ice = 1.12, frost = 1.1, loose = 1.08, dusting = 1.08 },
  },
}
-- Snow and ice in hard frost: Earth's slots are one value at any temperature (only its bare ice changes with it). Near 0
-- a film of meltwater lubricates the contact, in hard frost there is none: ice gains a lot, packed snow little.
-- coldGain: a slot's gain at COLD_FULL_C and under, from 1 at COLD_FROM_C (pavement temperature), never above dry.
M.COLD_FROM_C, M.COLD_FULL_C = -3, -15

-- Pure: the frost gain of a road condition at pavement temperature tc (degC): 1 when warmer, unknown or not snow / ice.
function M.coldGain(cond, tc, preset)
  local p = M.PRESETS[preset or 'winter']
  local g, t = p and p.coldGain[cond], tonumber(tc)
  if not g or not t or t >= M.COLD_FROM_C then return 1 end
  local k = math.min(1, (M.COLD_FROM_C - t) / (M.COLD_FROM_C - M.COLD_FULL_C))
  return 1 + (g - 1) * k
end

M.ORDER = { 'earth', 'winter', 'studded' }
M.LABEL = { earth = 'BeamNG.Earth as is', winter = 'Winter tyres', studded = 'Studded tyres' }

local function clamp(x, a, b) return math.max(a, math.min(b, x)) end

-- Pure: a { static, sliding } pair scaled by mult, never above the dry road.
function M.scaled(pair, mult)
  mult = tonumber(mult) or 1
  return { clamp(pair[1] * mult, 0.02, M.DRY[1]), clamp(pair[2] * mult, 0.02, M.DRY[2]) }
end

-- Pure: the cold dry road's values (Earth's slot format: static, sliding, roughness, Stribeck, hydrodynamic, collision
-- type, depth) for a preset at pavement temperature tc (degC; nil: the warm end), or nil (preset 'earth' or none).
-- A cleared winter road is no summer road: cold rubber, road salt and grit, a film of moisture, worn polished asphalt.
-- The loss grows from the warm end (3 degC) to the cold one (-20 degC and under); lossPct scales the loss (100: as
-- the preset; 200: twice as much), mult the result.
function M.coldDryValues(preset, mult, tc, lossPct)
  local p = M.PRESETS[preset]
  local cd = p and p.coldDry
  if not cd then return nil end
  local w, c = cd.warm, cd.cold
  local t = tonumber(tc) or w[1]
  local k = clamp((w[1] - t) / (w[1] - c[1]), 0, 1)
  local loss = (tonumber(lossPct) or 100) / 100
  local s = M.DRY[1] - (M.DRY[1] - (w[2] + (c[2] - w[2]) * k)) * loss
  local l = M.DRY[2] - (M.DRY[2] - (w[3] + (c[3] - w[3]) * k)) * loss
  local v = M.scaled({ s, l }, mult)
  return { v[1], v[2], 0.05, 4.5, 0, 'ASPHALT', 0 }
end

-- Pure: is a road row {cond, depthMm, tempC, ...} a dry road in the cold?
function M.isColdDry(row)
  if type(row) ~= 'table' or row[1] ~= 'dry' then return false end
  local tc = tonumber(row[3])
  return tc ~= nil and tc <= M.COLD_C
end

------------------------------------------------------------------------------------------------------------------------
-- attaching to Earth's winter.lua (a module table: package.loaded['beamngEarth/winter'])

local W = nil                -- the winter module written to
local saved = nil            -- its values before: { slots = {k = {s, l}}, grit, iceWarm, iceCold, ground, dwell }
local origRoadValues, myRoadValues = nil, nil
local origStableRow, myStableRow = nil, nil
local treated = {}           -- a road row -> the same street in a treated city (cityRow), kept while Earth keeps the row
setmetatable(treated, { __mode = 'k' })
local cur = { preset = 'earth', mult = 1, coldDry = false, dwell = nil, coldLoss = 100, bridges = false, coldSnow = false }

local function copyPair(t) return t and { t[1], t[2] } or nil end

local function snapshot(w)
  local s = { slots = {}, ground = {} }
  for k, v in pairs(type(w.SLOTS) == 'table' and w.SLOTS or {}) do
    if type(v) == 'table' then s.slots[k] = { v[1], v[2] } end
  end
  s.grit = copyPair(w.GRIT)
  s.iceWarm, s.iceCold = copyPair(w.ICE_WARM), copyPair(w.ICE_COLD)
  for i, g in ipairs(type(w.GROUND) == 'table' and w.GROUND or {}) do s.ground[i] = { g[1], g[2] } end
  s.dwell = w.CLASS_DWELL_S
  s.coldGain = w.COLD_GAIN
  return s
end

local function setPair(t, v) if type(t) == 'table' and v then t[1], t[2] = v[1], v[2] end end

-- Earth's own values back on its tables.
local function putBack(w, s)
  for k, v in pairs(s.slots) do setPair(w.SLOTS[k], v) end
  setPair(w.GRIT, s.grit)
  setPair(w.ICE_WARM, s.iceWarm)
  setPair(w.ICE_COLD, s.iceCold)
  for i, g in ipairs(s.ground) do setPair(w.GROUND[i], g) end
  if s.dwell then w.CLASS_DWELL_S = s.dwell end
  w.COLD_GAIN = s.coldGain
end

local function writePreset(w, s, preset, mult)
  putBack(w, s)
  local p = M.PRESETS[preset]
  if not p then return end
  if s.coldGain then w.COLD_GAIN = {} end      -- (ice in hard frost: the preset's own gain, inFrost; not both)
  for k, v in pairs(p.slots) do
    if type(w.SLOTS[k]) == 'table' then setPair(w.SLOTS[k], M.scaled(v, mult)) end
  end
  if p.grit then setPair(w.GRIT, M.scaled(p.grit, mult)) end
  if p.iceWarm and type(w.ICE_WARM) == 'table' then
    w.ICE_WARM[1], w.ICE_WARM[2] = p.iceWarm[1], M.scaled({ p.iceWarm[2], p.iceWarm[2] }, mult)[1]
  end
  if p.iceCold and type(w.ICE_COLD) == 'table' then
    w.ICE_COLD[1], w.ICE_COLD[2] = p.iceCold[1], M.scaled({ p.iceCold[2], p.iceCold[2] }, mult)[1]
  end
  for i, g in ipairs(p.ground or {}) do
    if type(w.GROUND) == 'table' and type(w.GROUND[i]) == 'table' then setPair(w.GROUND[i], M.scaled(g, mult)) end
  end
end

-- Take hold of winter module w (or let go with w nil). Returns true when it is ours.
function M.attach(w)
  if w == W then return W ~= nil end
  M.detach()
  if type(w) ~= 'table' or type(w.SLOTS) ~= 'table' or type(w.roadValues) ~= 'function' then return false end
  W, saved = w, snapshot(w)
  origRoadValues = w.roadValues
  myRoadValues = function(row, cap)
    local p = type(row) == 'table' and M.PRESETS[cur.preset] or nil
    local gritted = p and row[6] == 1 and type(w.GRIT_COND) == 'table' and w.GRIT_COND[row[1]]
    local r = row
    if gritted then r = { row[1], row[2], row[3], row[4], row[5], 0, row[7] } end      -- (the grit's floor: below)
    local v = origRoadValues(r, cap)
    if v == nil and cur.coldDry and M.isColdDry(row) then return M.coldDryValues(cur.preset, cur.mult, row[3], cur.coldLoss) end
    if v and p and type(v[1]) == 'number' and type(v[2]) == 'number' then
      v[1], v[2] = M.inFrost(v[1], v[2], row[1], row[3])
      if gritted then      -- (sand on ice is little, on packed snow it bites; not multiplied by the frost)
        local f = M.scaled(row[1] == 'packed' and p.gritSnow or p.grit, cur.mult)
        v[1], v[2] = math.max(v[1], f[1]), math.max(v[2], f[2])
      end
    end
    return v
  end
  w.roadValues = myRoadValues
  -- (the bridges' rows, black ice on a dry road's: asked for by winter.lua's rows() through stableRow; the road's given)
  origStableRow = w.stableRow
  if type(origStableRow) == 'function' then
    myStableRow = function(list, c)
      if cur.bridges and type(w._state) == 'function' then
        local ok, state = pcall(w._state)
        if ok and type(state) == 'table' and list ~= nil and list == state.bridges and type(state.roads) == 'table' then
          list = state.roads
        end
      end
      local row = origStableRow(list, c)
      return cur.city and M.cityRow(row) or row
    end
    w.stableRow = myStableRow
  end
  M.configure(cur.preset, cur.mult, cur.coldDry, cur.dwell, true, cur.coldLoss)
  return true
end

-- Everything of Earth's back, its ground models set again from its own values.
function M.detach()
  if not W then return end
  if saved then putBack(W, saved) end
  if W.roadValues == myRoadValues then W.roadValues = origRoadValues end
  if myStableRow and W.stableRow == myStableRow then W.stableRow = origStableRow end
  local w = W
  W, saved, origRoadValues, myRoadValues, origStableRow, myStableRow = nil, nil, nil, nil, nil, nil
  if w.apply then pcall(w.apply) end
end

-- The settings: preset name, multiplier, the cold dry slot on, the class dwell (s, nil: Earth's), the cold dry loss
-- (%). force: write even when unchanged. Earth's ground models follow at once (winter.apply only calls the engine for changed values).
function M.configure(preset, mult, coldDry, dwell, force, coldLoss)
  coldLoss = tonumber(coldLoss) or cur.coldLoss
  local changed = force or preset ~= cur.preset or mult ~= cur.mult or coldDry ~= cur.coldDry or dwell ~= cur.dwell
    or coldLoss ~= cur.coldLoss
  cur.preset, cur.mult, cur.coldDry, cur.dwell = preset, tonumber(mult) or 1, coldDry and true or false, dwell
  cur.coldLoss = coldLoss
  if not (W and saved and changed) then return false end
  writePreset(W, saved, cur.preset, cur.mult)
  if dwell then W.CLASS_DWELL_S = dwell end
  if W.apply then pcall(W.apply) end
  return true
end

-- Bridges as the road (true), or with BeamNG.Earth's own conditions: theirs freeze first.
function M.setBridges(asRoad)
  asRoad = asRoad and true or false
  if cur.bridges == asRoad then return false end
  cur.bridges = asRoad
  if W and W.apply then pcall(W.apply) end
  return true
end

-- A big city's streets (city.lua): salted, side streets too, while the salt works; colder, gritted.
M.SALT_MIN_C = -15
M.CITY_ICE = { black_ice = true, wet_ice = true, ice = true }

-- Pure: a road row as a treated city has it: the ice a wet, salted road; in hard frost, and packed snow and its ice,
-- under grit. The same row when nothing changes (and the same new one for the same row).
function M.cityRow(row)
  if type(row) ~= 'table' then return row end
  local ice = M.CITY_ICE[row[1]]
  if not ice and row[1] ~= 'packed_icy' and row[1] ~= 'packed' then return row end
  if treated[row] then return treated[row] end
  local out = {}
  for i = 1, 7 do out[i] = row[i] end
  if ice and (tonumber(row[3]) or 0) >= M.SALT_MIN_C then out[1] = 'salt_wet' else out[6] = 1 end
  out.city = true
  treated[row] = out
  return out
end

function M.setCity(on)
  on = on and true or false
  if (cur.city or false) == on then return false end
  cur.city = on
  if W and W.apply then pcall(W.apply) end
  return true
end

-- Snow and ice grippier in hard frost (on / off); true when it changed.
function M.setColdSnow(on)
  on = on and true or false
  if cur.coldSnow == on then return false end
  cur.coldSnow = on
  if W and W.apply then pcall(W.apply) end
  return true
end

-- Pure-ish: the pair { static, sliding } of the condition cond at pavement temperature tc, with the frost gain as set.
function M.inFrost(s, l, cond, tc)
  local g = cur.coldSnow and M.PRESETS[cur.preset] and M.coldGain(cond, tc, cur.preset) or 1
  return math.min(M.DRY[1], s * g), math.min(M.DRY[2], l * g)
end

function M.attached() return W end
function M.original() return saved end

-- The road row the grip follows now (winter.lua's rows(), from its public functions), or nil; cls: the row of that
-- street class (0..4) instead of the one under the car. Returns row, the snowstate.
function M.currentRow(w, cls)
  w = w or W
  if type(w) ~= 'table' or type(w._state) ~= 'function' then return nil end
  local ok, state, carCls = pcall(w._state)
  if not ok then return nil end
  local row = nil
  if type(state) == 'table' and type(state.roads) == 'table' and w.stableRow then
    row = w.stableRow(state.roads, cls or carCls)
    if row and w.serverWet and w.dryFilm and not w.serverWet() then row = w.dryFilm(row) end
  end
  local sh = w.shown and w.shown() or nil
  if sh and w.mergeShown then row = w.mergeShown(row, sh) end
  return row, state
end

-- Pure: the grip values {static, sliding} of a row with the current settings (the stock dry road for a plain dry one).
function M.valuesOf(w, row)
  local v = w and w.roadValues and w.roadValues(row, 0)
  if v then return v[1], v[2] end
  return M.DRY[1], M.DRY[2]
end

return M
