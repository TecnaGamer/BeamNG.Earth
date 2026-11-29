-- Aquaplaning (the user, 2026-11-26: "yes, plus deep-water aquaplaning"): standing water under a tyre cuts its grip as
-- the speed nears the hydroplaning speed. The game side (ge beamngEarth/aquaplane.lua) sends the player's own car the
-- puddles shown near it (the skins' puddle quads, server roadwear.puddle_spots, in world coordinates), how full they
-- are (wetlook's alpha threshold) and the rain's water film on the road (mm); here each frame every tyre's contact
-- point is looked up in them and its tread nodes' friction scaled (obj:setNodeFrictionSlidingCoefs, the call the stock
-- tyre deflation makes: beamstate.lua), at a change of the quantised factor only. Ground models are per material, not
-- per spot, and the puddles have no collision, so a per-tyre factor is the way (a separate collision mesh would cost
-- collision rebuilds and could not follow the speed).
--
-- Physics:
--   onset (full dynamic hydroplaning) in water deeper than the tread drains: Horne (NASA TN D-2056, 1963), for car
--   tyres v = 6.35 sqrt(p kPa) km/h = 10.35 sqrt(p psi) mph (35 psi: 61 mph); shallower water raises it as Gallaway
--   (1979) does, ~ depth^-0.06 (2 mm: +15 %, 70 mph);
--   below it the tyre's dry contact shrinks as the water wedge's lift grows with v^2: grip x (1 - (v / vp)^2), never
--   under F_MIN (a hydroplaning tyre keeps ~0.05-0.1 of its grip);
--   a film thinner than D_MIN (the wet tyre tests' own water: the wet slot has it) does nothing, the effect grows to
--   full at D_FULL.
-- Nothing runs while the game side sends no water (dry, the weather Off, the setting off: the extension not loaded).
local M = {}

M.D_MIN_MM = 1.0          -- water under this: no effect beyond the wet road's own grip (winter.lua's 'wet' slot is
                          -- calibrated to tyre wet-braking tests, run in 1.0 +- 0.5 mm of water: UNECE R117 / EU 2020/740
                          -- label test, ADAC; at 0.5 the film's loss counted that water twice: grip pass 2, 2026-11-27)
M.D_FULL_MM = 3.0         -- the full effect from this depth (about a summer tyre's groove capacity)
M.D_REF_MM = 20           -- Horne's speed at and beyond this depth
M.F_MIN = 0.1             -- the share of grip left when fully hydroplaning
M.STEPS = 20              -- the factor's quanta per unit (0.05): the nodes are written at its changes only
M.Z_TOL = 0.6             -- m: a puddle counts within this of the tyre's contact height (not the road under a bridge)
M.P_DEFAULT_KPA = 241     -- a tyre without a pressure group: 35 psi
-- the puddle atlas (native roadwear.rs puddle_atlas): per row (sag, gutter, rut, shallow rut) the depth peak's alpha
-- share and the water depth at full soak in the pool's middle (mm: a road sag holds ~1-2 cm, ruts a few mm)
M.PEAK = { 1.0, 0.85, 0.72, 0.6 }
M.DMAX_MM = { 15, 10, 6, 4 }
M.SHAPE = { { 0.80, 0.92 }, { 0.62, 0.95 }, { 0.88, 0.88 }, { 0.70, 0.95 } }   -- per column: (across, along) radii
M.RIM = 0.86              -- the pool's rim radius in its cell (the atlas's mean rim)
M.REF_FULL = 15           -- wetlook PUDDLE_REF soaked: the alpha threshold at which a pool is full
M.STRIDE = 8              -- a spot: x, y, z, ux, uy (along), a (half along), b (half across), atlas cell

-- The rear tyres in the front ones' track (the user, 2026-11-27: yes): the leading tyre pushes the water aside and
-- the trailing one, ~0.1 s later at highway speed, meets part of it come back; TRACK_CLEAR of the leader's depth is
-- taken off [an assumption: the direction is the tyre makers' and NASA's "the rear tyres run in the path the front ones
-- cleared", no measured share was found]. Behind by more than TRACK_MIN_M along the travel, within TRACK_W_M across.
M.TRACK_CLEAR = 0.5
M.TRACK_MIN_M = 1.0
M.TRACK_W_M = 0.25
-- Wet grip falls with speed (the user, 2026-11-27: yes). The IFI (ASTM E1960, PIARC 1995) friction-speed model, wet
-- pavement friction F(S) = F60 exp((60 - S) / Sp) at slip speed S (km/h), Sp = 14.2 + 89.7 MPD (mean profile depth,
-- mm): a typical dense asphalt's MPD 0.7 mm gives Sp 77 km/h (21.4 m/s); VTI rapport 980 measures the same fall from
-- 40 to 80 km/h, steeper on smooth surfaces. The slot is calibrated at 30 mph (V0); above it a locked tyre's slip speed
-- is the car's speed (the sliding coefficient), a braking or cornering tyre at its peak slips ~SLIP_SHARE of it (the
-- static coefficient). On tyres whose contact is the wet asphalt type (WET_ID: winter's damp / wet / salted slots and
-- the stock ASPHALT_WET), while the game side says the road is wet. The sliding factor stops at WET_SLIDE_MIN (the
-- model's fits end near 90 km/h).
M.WET_ID = 11
M.WET_V0 = 13.42          -- (30 mph)
M.WET_SP = 21.4
M.WET_SLIP_SHARE = 0.15
M.WET_SLIDE_MIN = 0.5

local abs, floor, max, min, sqrt = math.abs, math.floor, math.max, math.min, math.sqrt
local exp = math.exp

-- Pure: the wet speed factors (static, sliding) at speed (m/s).
function M.wetSpeedFactors(speed)
  local dv = max(0, (tonumber(speed) or 0) - M.WET_V0)
  return exp(-dv * M.WET_SLIP_SHARE / M.WET_SP), max(M.WET_SLIDE_MIN, exp(-dv / M.WET_SP))
end

-- Pure: the hydroplaning speed (m/s) in water depthMm deep, the tyre at pKpa (gauge).
function M.onsetSpeed(depthMm, pKpa)
  local p = max(20, tonumber(pKpa) or M.P_DEFAULT_KPA)
  local d = min(M.D_REF_MM, max(1, tonumber(depthMm) or 0))
  return 6.35 * sqrt(p) / 3.6 * (M.D_REF_MM / d) ^ 0.06
end

-- Pure: the grip factor (F_MIN..1) of a tyre at speed (m/s) in water depthMm deep at pKpa.
function M.gripFactor(speed, depthMm, pKpa)
  depthMm = tonumber(depthMm) or 0
  if depthMm <= M.D_MIN_MM then return 1 end
  local w = min(1, (depthMm - M.D_MIN_MM) / (M.D_FULL_MM - M.D_MIN_MM))
  local x = (tonumber(speed) or 0) / M.onsetSpeed(depthMm, pKpa)
  local mu = M.F_MIN + (1 - M.F_MIN) * max(0, 1 - x * x)
  return 1 - w * (1 - mu)
end

-- Pure: the factor rounded to 1 / STEPS.
function M.quantise(f)
  return floor(f * M.STEPS + 0.5) / M.STEPS
end

-- Pure: the water depth (mm) at (x, y, z) in the spot at index i of the flat list s, the pools filled to alpha
-- threshold ref (255: empty). The atlas's pool: an ellipse in its cell, the depth flat over its inner half, falling to
-- the rim.
function M.depthAt(s, i, ref, x, y, z)
  local cz = s[i + 2]
  if abs(z - cz) > M.Z_TOL then return 0 end
  local dx, dy = x - s[i], y - s[i + 1]
  local ux, uy = s[i + 3], s[i + 4]
  local al = (dx * ux + dy * uy) / s[i + 5]          -- (-1..1 along the pool, and across it)
  if abs(al) >= 1 then return 0 end
  local ac = (dy * ux - dx * uy) / s[i + 6]
  if abs(ac) >= 1 then return 0 end
  local cell = floor(s[i + 7] + 0.5)
  local row, col = min(3, max(0, floor(cell / 4))), cell % 4
  local sh = M.SHAPE[col + 1]
  local ax, ay = sh[1], sh[2]
  if col == 3 then ax = ax * (1 - 0.35 * (1 - min(1, abs(al * 2.2)))) end   -- (two pools: the waist between them)
  local r = sqrt((ac / ax) ^ 2 + (al / ay) ^ 2)
  local peak = M.PEAK[row + 1] * 255
  local alpha = peak * min(1, max(0, 1 - r / M.RIM) / 0.5)
  if alpha <= ref then return 0 end
  return M.DMAX_MM[row + 1] * (alpha - ref) / max(1, peak - M.REF_FULL)
end

-- Pure: the deepest water (mm) at a point: the film, or a pool's.
function M.waterAt(s, n, ref, film, x, y, z)
  local d = film or 0
  for i = 1, n, M.STRIDE do
    local w = M.depthAt(s, i, ref, x, y, z)
    if w > d then d = w end
  end
  return d
end

------------------------------------------------------------------------------------------
-- runtime (the player's car)

local spots, nSpots, fillRef, film = {}, 0, 255, 0
local active = false
local wetOn = false
local applied = {}          -- wheel index -> factor written (absent: stock)
M.writes = 0
M.last = {}                 -- wheel index -> { depth mm, factor } of the last frame (the probes)

local function tyrePressureKpa(wd)
  local id = wd.pressureGroupId
  if id and obj.getGroupPressure then
    local ok, p = pcall(obj.getGroupPressure, obj, id)
    if ok and type(p) == 'number' and p > 101325 then return (p - 101325) / 1000 end
  end
  return M.P_DEFAULT_KPA
end

-- Write wheel i's tread nodes at factor f (1: their own values).
-- Write wheel i's tread nodes at factors fs (static) and fl (sliding) (1, 1: their own values).
local function setWheel(i, wd, fs, fl)
  fl = fl or fs
  local nodes = v and v.data and v.data.nodes
  if not nodes then return end
  for _, cid in pairs(wd.treadNodes) do
    local n = nodes[cid]
    local fc = n and n.frictionCoef
    if fc then
      obj:setNodeFrictionSlidingCoefs(cid, fc * fs, (n.slidingFrictionCoef or fc) * fl)
    end
  end
  applied[i] = (fs < 1 or fl < 1) and { fs, fl } or nil
  M.writes = M.writes + 1
end

local function restoreAll()
  if not (wheels and wheels.wheels) then applied = {} return end
  for i, f in pairs(applied) do
    local wd = wheels.wheels[i]
    -- (a tyre deflated since keeps the stock deflation's values)
    if wd and wd.treadNodes and not wd.isTireDeflated and f then setWheel(i, wd, 1, 1) end
  end
  applied = {}
end

local function refreshActive()
  active = (nSpots > 0 and fillRef < 255) or film > M.D_MIN_MM or wetOn
  if not active then restoreAll() end
end

-- The game side: ref (the pools' alpha threshold, 255 none), filmMm, list (flat, STRIDE a spot, world coordinates).
function M.set(ref, filmMm, list)
  spots = type(list) == 'table' and list or {}
  nSpots = #spots - (#spots % M.STRIDE)
  fillRef, film = tonumber(ref) or 255, max(0, tonumber(filmMm) or 0)
  refreshActive()
end

-- The game side (winter.lua absSync): the road is wet (damp, wet, salted wet): the wet speed loss on tyres whose
-- contact is the wet asphalt type.
function M.setWet(on)
  wetOn = on == true
  refreshActive()
end

-- Pure: the depth (mm) under tyres in the track of a tyre ahead of them: pts { x, y, depth } per tyre, (ux, uy) the
-- direction of travel; a tyre behind another (along the travel by more than TRACK_MIN_M, across it within TRACK_W_M)
-- meets the leader's depth less TRACK_CLEAR of it. Returns a new list of depths.
function M.trackDepths(pts, ux, uy)
  local out = {}
  for i, p in ipairs(pts) do
    local d = p[3]
    for j, q in ipairs(pts) do
      if j ~= i and q[3] > 0 then
        local dx, dy = q[1] - p[1], q[2] - p[2]
        local along = dx * ux + dy * uy
        local across = abs(dx * uy - dy * ux)
        if along > M.TRACK_MIN_M and across < M.TRACK_W_M then
          d = max(0, d - M.TRACK_CLEAR * min(d, q[3]))
        end
      end
    end
    out[i] = d
  end
  return out
end

local pts, idx = {}, {}
function M.updateGFX(dt)
  if not active or not (wheels and wheels.wheels) then return end
  local vel = obj:getVelocity()
  local speed = vel:length()
  local n = fillRef < 255 and nSpots or 0
  local water = n > 0 or film > M.D_MIN_MM
  local pos = water and obj:getPosition() or nil
  local k = 0
  for i = 0, (wheels.wheelCount or 0) - 1 do
    local wd = wheels.wheels[i]
    if wd and wd.treadNodes and wd.node1 and wd.node2 and not wd.isTireDeflated then
      k = k + 1
      local pt = pts[k] or {}
      pts[k] = pt
      if water then       -- (the wet speed loss alone needs no positions: AI cars on a wet road)
        local p1, p2 = obj:getNodePosition(wd.node1), obj:getNodePosition(wd.node2)
        local x = pos.x + (p1.x + p2.x) * 0.5
        local y = pos.y + (p1.y + p2.y) * 0.5
        local z = pos.z + (p1.z + p2.z) * 0.5 - (wd.radius or 0.3)
        pt[1], pt[2], pt[3] = x, y, M.waterAt(spots, n, fillRef, film, x, y, z)
      else
        pt[1], pt[2], pt[3] = 0, 0, 0
      end
      idx[k] = i
    end
  end
  for j = k + 1, #pts do pts[j] = nil end
  local depths
  if water and speed > 2 then
    depths = M.trackDepths(pts, vel.x / speed, vel.y / speed)
  end
  for j = 1, k do
    local i = idx[j]
    local wd = wheels.wheels[i]
    local d = depths and depths[j] or pts[j][3]
    local f = d > M.D_MIN_MM and M.quantise(M.gripFactor(speed, d, tyrePressureKpa(wd))) or 1
    local fs, fl = f, f
    if wetOn and wd.contactMaterialID1 == M.WET_ID then
      local ws, wl = M.wetSpeedFactors(speed)
      fs, fl = M.quantise(f * ws), M.quantise(f * wl)
    end
    local a = applied[i]
    if fs ~= (a and a[1] or 1) or fl ~= (a and a[2] or 1) then setWheel(i, wd, fs, fl) end
    M.last[i] = { d, fs, fl }
  end
end

-- A reset or a new vehicle reloads this Lua (the jbeam's own friction back); the game side sends again.
function M.onReset()
  applied = {}
end

function M.status()
  local w = {}
  for i, f in pairs(applied) do w[#w + 1] = i .. '=' .. f[1] .. '/' .. f[2] end
  table.sort(w)
  return string.format('active=%s wet=%s spots=%d ref=%d film=%.2f writes=%d applied=%s', tostring(active),
    tostring(wetOn), nSpots / M.STRIDE, fillRef, film, M.writes, table.concat(w, ','))
end

return M
