-- Winter road details (wintergrip.lua), vehicle side: a tyre on a spot (a drift, ice, bare tracks, sand: the game side's spots.lua) gets
-- the spot's grip. Each tyre's contact point is looked up in the spots near the car every frame, and its tread nodes'
-- friction scaled (obj:setNodeFrictionSlidingCoefs, the call the stock tyre deflation and BeamNG.Earth's aquaplaning
-- make), at a change of the quantised factor only. Per tyre, not per car: one wheel on an icy edge pulls the car.
--
-- Ruts (the game side's ruts: a road piece each, two wheel tracks a lane at 27 % and 73 % of the lane): a tyre in a
-- track gets the track's factor, between the tracks (the ridge, the edges) the ridge's, blended over the track's
-- edge. A spot under the tyre wins over the ruts.
-- The ruts are grooves (depth from the game side, a cosine profile TRACK_OUT lane units each side of a track's middle):
-- a tyre on a groove's wall is pushed down the slope, toward the track's middle, by its load times the slope (a force
-- across the road on the wheel's hub, obj:applyForceVectorTime over the frame). In a track the car is held there;
-- leaving, the wall pushes back until the tyre is over the edge: the pull and the jerk of real ruts.
-- The ruts in the steering wheel: an addition to the game's force feedback (hydros.setExternalForce, the stock hook:
-- torque at the wheel, nothing on the car) by where the front axle's middle is over its pair of tracks: nothing near
-- the middle, toward it on the way out, let go past the edge. Set's third argument is its strength (the 'Ruts in the
-- steering wheel' slider, 1 = 100 %, below 0 the other way). Two things it must not be:
--   by position alone: a spring without a damper, the car weaves wider and wider and leaves the ruts, with either sign.
--     The offset FFB_AHEAD_S from now is used (the car's speed across the ruts), so it lets go on the way back;
--   the sum of the tyres' pushes: a car narrower than the tracks has each tyre on its inner wall, and the difference
--     of two big pushes pulled the wheel with the car almost in the middle.
--
-- A tyre off the tracks, on the ridge of snow (or slush) between and beside them, sounds of it: its own loop of the
-- game's loose-surface roll (the stock tyre's, event:>Surfaces>roll_loose_v2, its surface texture snow or mud) by
-- the ridge's share under it and the wheel's speed, and now and then the game's snow kick-up, as on a snowy field.
--
-- BeamNG.Earth's aquaplaning (beamngEarth_aquaplane) writes the same nodes: its factor (its .last) is multiplied in,
-- and our tyres are written again after each of its writes.
local M = {}

M.STRIDE = 9                 -- a spot: x, y, z, ux, uy, half length, half width, static factor, sliding factor
M.STEPS = 20                 -- factors in steps of 1 / STEPS
M.Z_TOL = 1.5                -- m: a spot counts within this of the tyre's contact height (not a road under a bridge)
M.NEAR_M = 60                -- spots this close to the car are searched each frame (the list filtered every NEAR_S)
M.NEAR_S = 0.25
M.RSTRIDE = 18               -- a rut: ax, ay, az, ux, uy, length, dz/m, half width, lanes, track fs, fl, ridge fs, fl,
                             -- groove depth (m), ridge sound texture (0: none; the game's loose roll: snow 0.375,
                             -- mud 0.225), ridge sound volume, m from its start and from its end to where
                             -- the rut stops before a junction (99: it does not)
M.END_M = 6                  -- m: there the groove runs out over this (no jerk into or out of it)
M.MAX_SLOPE = 0.35           -- the walls' slope at most (a deep groove on a narrow lane)
M.TRACKS = { 0.27, 0.73 }    -- track middles across a lane (lane units: decals' rut textures)
M.TRACK_IN = 0.085           -- lane units from a track's middle: fully the track's grip ...
M.TRACK_OUT = 0.14           -- ... up to here blending to the ridge's

M.FFB_FULL_N = 600           -- N: the front tyres' steepest pushes in this groove (load, depth) summed for all of ...
M.FFB_MAX = 1.2              -- ... this much of the force feedback's 10 at 100 % (hydros' external force times its
                             -- force coef, the user's strength setting: stock 100; divided by it)
M.FFB_TAU = 0.02             -- s: eased over this (the game smooths its force feedback itself)
M.FFB_AHEAD_S = 0.6          -- s: the offset this far ahead
M.FFB_VLAT_TAU = 0.1         -- s: the speed across the ruts eased over this
M.FFB_DEAD_M, M.FFB_RISE_M = 0.08, 0.28  -- m off the middle: nothing up to here, all of it from here
M.FFB_LET, M.FFB_GONE = 0.10, 0.17       -- lane units off the middle: letting go from here, nothing from here
M.FFB_V0, M.FFB_V1 = 1, 5    -- m/s along the ruts: nothing under, all of it over (none standing or in reverse)
M.BEND_M = 12                -- m: a rut's direction turns into the next piece's over this at most (its pieces are
                             -- straight: a jump of 2 deg at 30 m/s would be 1 m/s across)
M.FRONT_M = 0.3              -- m: a wheel this far ahead of the wheels' middle is a front wheel

local abs, floor, max, min = math.abs, math.floor, math.max, math.min

M.SOUND_EVENT = 'event:>Surfaces>roll_loose_v2'
M.KICKUP_EVENT = 'event:>Surfaces>kickup_snow'
M.SOUND_VOL = 1.0            -- the loop's volume at full ridge share (times the stock tyre's own scale)
M.SOUND_RISE = 8             -- /s: the volume's follow rate (no clicks at a track's edge)
local sounds_ = {}           -- wheel index -> { obj, vol, kick } (obj false: none could be made)

local spots, nSpots = {}, 0
local near, nNear, nearT = {}, 0, 0
local ruts, nRuts = {}, 0
local rnear, nRnear = {}, 0
local applied = {}           -- wheel index -> { fs, fl } written (combined with the aquaplaning's)
local mine = {}              -- wheel index -> { fs, fl } our own factor (absent: 1, 1)
local aqWrites, aqActive, aqT = -1, false, 0
local steerK = 0             -- the yaw torque on the front wheels (0: none)
local front = nil            -- wheel index -> true: a front wheel (found once)
M.writes = 0
M.pushed = 0
M.lastPush = {}              -- wheel index -> N across the road (probes)
M.last = {}                  -- wheel index -> { fs, fl } ours (probes)

-- Pure: q rounded to 1 / STEPS.
function M.quantise(f) return floor(f * M.STEPS + 0.5) / M.STEPS end

-- Pure: the factors (static, sliding) at (x, y, z) among spots s[1..n] (flat, STRIDE a spot): the lowest static of
-- the spots it is in; 1, 1 on none. Third: on a spot at all.
function M.factorAt(s, n, x, y, z)
  local fs, fl = 1, 1
  local hit = false
  for i = 1, n, M.STRIDE do
    if abs(z - s[i + 2]) <= M.Z_TOL then
      local dx, dy = x - s[i], y - s[i + 1]
      local ux, uy = s[i + 3], s[i + 4]
      if abs(dx * ux + dy * uy) <= s[i + 5] and abs(dx * uy - dy * ux) <= s[i + 6] then
        if not hit or s[i + 7] < fs then fs, fl = s[i + 7], s[i + 8] end
        hit = true
      end
    end
  end
  return fs, fl, hit
end

-- Pure: the share (0..1) of a track's grip at f (0..1 across a lane).
function M.trackShare(f)
  local d = 1
  for _, c in ipairs(M.TRACKS) do d = min(d, abs(f - c)) end
  if d <= M.TRACK_IN then return 1 end
  if d >= M.TRACK_OUT then return 0 end
  local t = (M.TRACK_OUT - d) / (M.TRACK_OUT - M.TRACK_IN)
  return t * t * (3 - 2 * t)
end

-- Pure: the rut under (x, y, z) among ruts r[1..n] (flat, RSTRIDE a rut): the one whose middle is nearest (relative
-- to its half width); its index, the point's offset across it (m, + along (uy, -ux)) and its way along it (m); nil off the ruts.
function M.rutAt(r, n, x, y, z)
  local best, bestD, best_perp, best_t = nil, 2, 0, 0
  for i = 1, n, M.RSTRIDE do
    local dx, dy = x - r[i], y - r[i + 1]
    local ux, uy = r[i + 3], r[i + 4]
    local t = dx * ux + dy * uy
    if t >= -0.5 and t <= r[i + 5] + 0.5 then
      local hw = r[i + 7]
      local perp = dx * uy - dy * ux
      local rel = abs(perp) / hw
      if rel < 1 and rel < bestD and abs(z - (r[i + 2] + r[i + 6] * t)) <= M.Z_TOL then
        best, bestD = i, rel
        best_perp, best_t = perp, t
      end
    end
  end
  return best, best_perp, best_t
end

-- Pure: the factors (static, sliding) of rut i at offset perp.
function M.rutFactors(r, i, perp)
  local u = (perp + r[i + 7]) / (2 * r[i + 7]) * r[i + 8]
  local w = M.trackShare(u - floor(u))
  return r[i + 11] + (r[i + 9] - r[i + 11]) * w, r[i + 12] + (r[i + 10] - r[i + 12]) * w
end

-- Pure: the ridge's share (0..1) at offset perp of rut i: 1 - the track's.
function M.ridgeShare(r, i, perp)
  local u = (perp + r[i + 7]) / (2 * r[i + 7]) * r[i + 8]
  return 1 - M.trackShare(u - floor(u))
end

local function lin(x, a, b, c, d) return c + (d - c) * max(0, min(1, (x - a) / (b - a))) end

-- The wheel's snow loop, made at its first need: the stock tyre's static parameters (sounds.lua's addWheelSounds).
local function soundOf(i, wd)
  local s = sounds_[i]
  if s then return s end
  s = { obj = false, vol = 0, kick = 0 }
  sounds_[i] = s
  local snd = rawget(_G, 'sounds')
  if not (snd and snd.createSoundObj) or (tonumber(wd.tireSoundVolumeCoef) or 0) <= 0 then return s end
  local ok, o = pcall(snd.createSoundObj, M.SOUND_EVENT, 'AudioDefaultLoop3D', 'wrgRidgeRoll' .. i, wd.node1)
  if not ok or type(o) ~= 'table' or not o.obj then return s end
  local r, w, hub = tonumber(wd.radius) or 0.3, tonumber(wd.tireWidth) or 0.2, tonumber(wd.hubRadius) or 0.2
  local patch = lin(r * w, 0, 0.17, 0, 1)
  local tread = tonumber(wd.treadCoef) or 0.5
  local soft = tonumber(wd.softnessCoef) or 0.5
  local air = tonumber(wd.tireVolume) or 0.1
  pcall(function()
    o:setParameter('c_tirPrpVolRol', patch * lin(tread, 0, 1, 0.75, 1.25) * lin(air, 0, 0.2, 0.8, 1.2) * lin(r - hub, 0, 0.3, 1.4, 0.6))
    o:setParameter('c_tirPrpPitch', 0.5 * lin(soft, 0, 1, 0.7, 1.3) * patch * lin(tread, 0, 1, 0.8, 1.2)
      + lin(r - hub, 0, 0.3, 0, 1) * lin(air, 0.01, 0.25, 0, 1))
    o:setParameter('c_tirPrpSizTrd', tread * patch)
  end)
  s.obj = o
  s.kickK = (patch + 0.5) * lin(soft, 0, 1, 0.75, 1.25)
  return s
end

-- The wheel's snow loop to volume target (0: silent), at the wheel's speed; a kick-up of snow now and then.
local function sound(i, wd, target, tex, depth, dt)
  local s = sounds_[i]
  if not s then
    if target <= 0 then return end
    s = soundOf(i, wd)
  end
  if not s.obj then return end
  local k = min(1, M.SOUND_RISE * (dt or 0))
  s.vol = s.vol + (target - s.vol) * k
  if s.vol < 0.005 then s.vol = 0 end
  local load = max(0, tonumber(wd.downForce) or 0)
  local coef = tonumber(wd.tireSoundVolumeCoef) or 1
  pcall(s.obj.setVolumePitch, s.obj, s.vol * coef, math.sqrt(load * 0.00002), depth, tex)
  if s.vol > 0.2 and tex > 0.3 then
    local speed = abs((tonumber(wd.angularVelocity) or 0) * (tonumber(wd.radius) or 0.3))
    local rate = speed * (s.kickK or 1) * 4
    s.kick = s.kick - (dt or 0) * rate
    if s.kick <= 0 and rate > 2 then
      local snd = rawget(_G, 'sounds')
      if snd and snd.playSoundOnceAtNode then
        pcall(snd.playSoundOnceAtNode, M.KICKUP_EVENT, wd.node1, min(1, rate * 0.001 * (s.kickK or 1)) * s.vol * coef, 1, 1, 1)
      end
      s.kick = (1 + math.random() * 2) * 4 / (s.kickK or 1)
    end
  end
end

local function silenceAll()
  for i, s in pairs(sounds_) do
    if s.obj and s.vol > 0 then pcall(s.obj.setVolumePitch, s.obj, 0, 0, 0, 0) end
    s.vol = 0
  end
end

-- Pure: the factors at (x, y, z) among ruts (nil off the ruts).
function M.rutFactorAt(r, n, x, y, z)
  local i, perp = M.rutAt(r, n, x, y, z)
  if not i then return nil end
  return M.rutFactors(r, i, perp)
end

-- Pure: the share (0..1) of rut i's depth t m along it: running out at the ends before a junction.
function M.endShare(r, i, t)
  return max(0, min(1, ((r[i + 16] or 99) + t) / M.END_M, ((r[i + 17] or 99) + r[i + 5] - t) / M.END_M))
end

-- Pure: the groove's slope at offset perp of rut i (+: the ground rises along +perp), 0 outside the grooves; t: m
-- along it (nil: its full depth).
function M.rutSlope(r, i, perp, t)
  local depth = (r[i + 13] or 0) * (t and M.endShare(r, i, t) or 1)
  if depth <= 0 then return 0 end
  local laneW = 2 * r[i + 7] / r[i + 8]
  local u = (perp + r[i + 7]) / laneW
  local f = u - floor(u)
  local s, best = 0, 1
  for _, c in ipairs(M.TRACKS) do
    if abs(f - c) < best then best, s = abs(f - c), f - c end
  end
  local R = M.TRACK_OUT * laneW               -- (m: the groove's half width)
  local sm = s * laneW
  if abs(sm) >= R then return 0 end
  local slope = depth * math.pi / (2 * R) * math.sin(math.pi * sm / R)
  return max(-M.MAX_SLOPE, min(M.MAX_SLOPE, slope))
end

local function aquaplane() return rawget(_G, 'beamngEarth_aquaplane') end

-- The aquaplaning's own factor on wheel i now (1, 1 when it is off or has none there).
local function aqFactor(i)
  if not aqActive then return 1, 1 end
  local aq = aquaplane()
  local l = aq and aq.last and aq.last[i]
  if type(l) ~= 'table' then return 1, 1 end
  return tonumber(l[2]) or 1, tonumber(l[3]) or tonumber(l[2]) or 1
end

local function writeWheel(i, wd, fs, fl)
  local nodes = v and v.data and v.data.nodes
  if not nodes then return end
  for _, cid in pairs(wd.treadNodes) do
    local n = nodes[cid]
    local fc = n and n.frictionCoef
    if fc then obj:setNodeFrictionSlidingCoefs(cid, fc * fs, (n.slidingFrictionCoef or fc) * fl) end
  end
  applied[i] = (fs ~= 1 or fl ~= 1) and { fs, fl } or nil
  M.writes = M.writes + 1
end

-- Wheels we changed: their factor back to the aquaplaning's alone (or stock).
local function restoreAll()
  if wheels and wheels.wheels then
    for i in pairs(mine) do
      local wd = wheels.wheels[i]
      if wd and wd.treadNodes and not wd.isTireDeflated then
        local as, al = aqFactor(i)
        writeWheel(i, wd, as, al)
      end
    end
  end
  mine, applied, M.last = {}, {}, {}
end

local function filterNear()
  near, nNear = {}, 0
  rnear, nRnear = {}, 0
  local p = obj:getPosition()
  for i = 1, nRuts, M.RSTRIDE do
    -- (the piece's nearest point to the car)
    local dx, dy = p.x - ruts[i], p.y - ruts[i + 1]
    local t = max(0, min(ruts[i + 5], dx * ruts[i + 3] + dy * ruts[i + 4]))
    local cx, cy = ruts[i] + ruts[i + 3] * t - p.x, ruts[i + 1] + ruts[i + 4] * t - p.y
    if cx * cx + cy * cy <= (20 + ruts[i + 7]) ^ 2 then
      for k = 0, M.RSTRIDE - 1 do rnear[nRnear + 1 + k] = ruts[i + k] end
      nRnear = nRnear + M.RSTRIDE
    end
  end
  local r2 = M.NEAR_M * M.NEAR_M
  for i = 1, nSpots, M.STRIDE do
    local dx, dy = spots[i] - p.x, spots[i + 1] - p.y
    local reach = M.NEAR_M + spots[i + 5]
    if dx * dx + dy * dy <= reach * reach or dx * dx + dy * dy <= r2 then
      for k = 0, M.STRIDE - 1 do near[nNear + 1 + k] = spots[i + k] end
      nNear = nNear + M.STRIDE
    end
  end
end

-- The game side: the spots (a flat list, STRIDE a spot, world coordinates) and the ruts (RSTRIDE a rut), {} or nil
-- for none.
-- Pure: offset perp over rut i: m from the nearest track's middle, that track's number across the rut (0, 1, 2 ...:
-- two a lane), the lane's width (m).
function M.trackOffset(r, i, perp)
  local laneW = 2 * r[i + 7] / r[i + 8]
  local u = (perp + r[i + 7]) / laneW
  local lane = floor(u)
  local f = u - lane
  local a, b = f - M.TRACKS[1], f - M.TRACKS[2]
  if abs(a) <= abs(b) then return a * laneW, lane * 2, laneW end
  return b * laneW, lane * 2 + 1, laneW
end

-- Pure: the front axle's offset (m) from the middle of its lane's pair of tracks, by its two wheels' offsets and track
-- numbers; nil when they are not in one lane's two tracks (straddling, changing lanes).
function M.axleOffset(s1, n1, s2, n2)
  if n1 == n2 or floor(n1 / 2) ~= floor(n2 / 2) then return nil end
  return (s1 + s2) * 0.5
end

-- Pure: the direction (unit) of rut i at t m along it, turned into the neighbour pieces' at its ends.
function M.tangentAt(r, n, i, t)
  local ux, uy, len = r[i + 3], r[i + 4], r[i + 5]
  local reach = min(len * 0.5, M.BEND_M)
  local atEnd = t > len * 0.5
  local d = atEnd and len - t or t
  if d >= reach then return ux, uy end
  local jx, jy = r[i] + (atEnd and ux * len or 0), r[i + 1] + (atEnd and uy * len or 0)
  local bx, by, best = nil, nil, 0.8            -- (the straightest neighbour, within ~35 deg)
  for k = 1, n, M.RSTRIDE do
    if k ~= i then
      local kx, ky, kl = r[k + 3], r[k + 4], r[k + 5]
      local dot = kx * ux + ky * uy
      local sg = dot < 0 and -1 or 1            -- (an edge the other way round)
      -- its end at this joint: the one it leaves from (at our end) or comes to (at our start), along our direction
      local far = (atEnd and sg < 0) or (not atEnd and sg > 0)
      local ex, ey = r[k] + (far and kx * kl or 0), r[k + 1] + (far and ky * kl or 0)
      if abs(ex - jx) < 0.3 and abs(ey - jy) < 0.3 and dot * sg > best then
        best, bx, by = dot * sg, kx * sg, ky * sg
      end
    end
  end
  if not bx then return ux, uy end
  local w = 0.5 * (1 - max(0, d) / reach)        -- (half of each at the joint)
  local x, y = ux * (1 - w) + bx * w, uy * (1 - w) + by * w
  local l = math.sqrt(x * x + y * y)
  return x / l, y / l
end

-- Pure: the feel, -1 .. 1 (+: the wheel to the left), of an axle d m right of its tracks' middle going right at vlat
-- m/s, in a lane laneW wide.
function M.feelOf(d, vlat, laneW)
  local p = d + vlat * M.FFB_AHEAD_S
  local rise = max(0, min(1, (abs(p) - M.FFB_DEAD_M) / (M.FFB_RISE_M - M.FFB_DEAD_M)))
  local let = max(0, min(1, (M.FFB_GONE * laneW - abs(d)) / ((M.FFB_GONE - M.FFB_LET) * laneW)))
  return (p < 0 and -1 or 1) * rise * let
end

-- The front wheels: their hubs ahead of the wheels' middle (along the car).
local function findFront(fwd)
  front = {}
  local sum, cnt, at = 0, 0, {}
  for i = 0, (wheels.wheelCount or 0) - 1 do
    local wd = wheels.wheels[i]
    if wd and wd.node1 and wd.node2 then
      local p1, p2 = obj:getNodePosition(wd.node1), obj:getNodePosition(wd.node2)
      at[i] = ((p1.x + p2.x) * fwd.x + (p1.y + p2.y) * fwd.y + (p1.z + p2.z) * fwd.z) * 0.5
      sum, cnt = sum + at[i], cnt + 1
    end
  end
  for i, a in pairs(at) do if cnt > 1 and a > sum / cnt + M.FRONT_M then front[i] = true end end
end

local feelOut, vLat = 0, 0
local fw = { {}, {} }        -- the front wheels on ruts this frame: { rut, offset across it, along it, tyre load }
local nfw = 0
local function noteFront(i, ri, perp, along, load)
  if steerK == 0 or nfw >= 2 then return end
  if not front then findFront(obj:getDirectionVector()) end
  if not front[i] then return end
  nfw = nfw + 1
  local w = fw[nfw]
  w[1], w[2], w[3], w[4] = ri, perp, along, load
end

-- The feel wanted now (of the force feedback's 10), from the front wheels noted.
local function feelNow(dt)
  if steerK == 0 or nfw < 2 then vLat = 0 return 0 end
  local r, a, b = rnear, fw[1], fw[2]
  local s1, n1, laneW = M.trackOffset(r, a[1], a[2])
  local s2, n2 = M.trackOffset(r, b[1], b[2])
  local d = M.axleOffset(s1, n1, s2, n2)
  local tx, ty = M.tangentAt(r, nRnear, a[1], a[3])
  local vel = obj:getVelocity()
  local along = vel.x * tx + vel.y * ty
  local side = along < 0 and -1 or 1             -- (against the rut's direction: its right is the car's left)
  local fwd = obj:getDirectionVector()
  if not d or r[a[1] + 3] * r[b[1] + 3] + r[a[1] + 4] * r[b[1] + 4] <= 0 or (fwd.x * tx + fwd.y * ty) * side <= 0 then
    vLat = 0
    return 0
  end
  vLat = vLat + ((vel.x * ty - vel.y * tx) * side - vLat) * min(1, (dt or 0) / M.FFB_VLAT_TAU)
  local push = 0
  for k = 1, 2 do
    local w = fw[k]
    push = push + w[4] * (r[w[1] + 13] or 0) * M.endShare(r, w[1], w[3]) * math.pi / (2 * M.TRACK_OUT * laneW)
  end
  local speed = max(0, min(1, (abs(along) - M.FFB_V0) / (M.FFB_V1 - M.FFB_V0)))
  M.axle, M.vLat = d * side, vLat
  return M.feelOf(d * side, vLat, laneW) * min(1, push / M.FFB_FULL_N) * speed * M.FFB_MAX * steerK
end

local function hydrosOf() return rawget(_G, 'hydros') end
-- The feel eased toward its target and written (nothing while it stays 0).
local function writeFeel(target, dt)
  feelOut = feelOut + (target - feelOut) * min(1, (dt or 0) / M.FFB_TAU)
  if abs(feelOut) < 1e-4 then
    if target == 0 and feelOut ~= 0 then feelOut = 0 else if feelOut == 0 then return end end
  end
  local h = hydrosOf()
  if h and h.setExternalForce then
    local coef = tonumber(h.wheelFFBForceCoefCurrent) or 100
    h.setExternalForce(feelOut / max(1, coef))
  end
  M.feel = feelOut
end

function M.set(list, rutList, contact)
  steerK = contact == true and 1 or tonumber(contact) or 0
  if steerK == 0 and feelOut ~= 0 then writeFeel(0, M.FFB_TAU) end
  spots = type(list) == 'table' and list or {}
  nSpots = #spots - (#spots % M.STRIDE)
  ruts = type(rutList) == 'table' and rutList or {}
  nRuts = #ruts - (#ruts % M.RSTRIDE)
  nearT = M.NEAR_S              -- (filtered at the next frame)
  if nSpots == 0 and nRuts == 0 then
    near, nNear, rnear, nRnear = {}, 0, {}, 0
    restoreAll()
    silenceAll()
  end
end

function M.updateGFX(dt)
  if (nSpots == 0 and nRuts == 0) or not (wheels and wheels.wheels) then
    if feelOut ~= 0 then writeFeel(0, dt) end
    return
  end
  nfw = 0
  nearT = nearT + (dt or 0)
  if nearT >= M.NEAR_S then nearT = 0; filterNear() end
  -- the aquaplaning: on or off (its status, a few times a second), and whether it wrote since (our wheels again)
  aqT = aqT + (dt or 0)
  local aq = aquaplane()
  local again = false
  if aq then
    if aqT >= 0.25 then
      aqT = 0
      local ok, s = pcall(aq.status)
      aqActive = ok and type(s) == 'string' and s:match('^active=true') ~= nil
    end
    local w = tonumber(aq.writes) or 0
    if w ~= aqWrites then again, aqWrites = true, w end
  else
    aqActive = false
  end
  local pos = obj:getPosition()
  for i = 0, (wheels.wheelCount or 0) - 1 do
    local wd = wheels.wheels[i]
    if wd and wd.treadNodes and wd.node1 and wd.node2 and not wd.isTireDeflated then
      local fs, fl = 1, 1
      if nNear > 0 or nRnear > 0 then
        local p1, p2 = obj:getNodePosition(wd.node1), obj:getNodePosition(wd.node2)
        local x = pos.x + (p1.x + p2.x) * 0.5
        local y = pos.y + (p1.y + p2.y) * 0.5
        local z = pos.z + (p1.z + p2.z) * 0.5 - (wd.radius or 0.3)
        local hit = false
        if nNear > 0 then fs, fl, hit = M.factorAt(near, nNear, x, y, z) end
        M.lastPush[i] = 0
        local snowVol, snowTex, snowDepth = 0, 0, 0
        if nRnear > 0 then
          local ri, perp, along = M.rutAt(rnear, nRnear, x, y, z)
          if ri then
            if not hit then fs, fl = M.rutFactors(rnear, ri, perp) end
            snowTex = rnear[ri + 14] or 0
            if snowTex > 0 and (tonumber(wd.downForce) or 0) > 0 then
              local speed = abs((tonumber(wd.angularVelocity) or 0) * (tonumber(wd.radius) or 0.3))
              snowVol = min(1, speed * 0.015) * M.ridgeShare(rnear, ri, perp) * (rnear[ri + 15] or 1) * M.SOUND_VOL
              snowDepth = rnear[ri + 13] or 0
            end
            -- the groove's wall: the tyre's load down its slope, across the road, on the hub
            local load = tonumber(wd.downForce) or 0
            local slope = M.rutSlope(rnear, ri, perp, along)
            noteFront(i, ri, perp, along, load)
            if load > 0 and slope ~= 0 and dt and dt > 0 then
              local F = -min(load, 30000) * slope * 0.5       -- (half on each hub node)
              local fv = vec3(rnear[ri + 4] * F, -rnear[ri + 3] * F, 0)
              obj:applyForceVectorTime(wd.node1, fv, dt)
              obj:applyForceVectorTime(wd.node2, fv, dt)
              M.pushed = M.pushed + 1
              M.lastPush[i] = F * 2
            end
          end
        end
        fs, fl = M.quantise(fs), M.quantise(fl)
        sound(i, wd, snowVol, snowTex, snowDepth, dt)
      elseif sounds_[i] then
        sound(i, wd, 0, 0, 0, dt)
      end
      local m = mine[i]
      local ms, ml = m and m[1] or 1, m and m[2] or 1
      if fs ~= ms or fl ~= ml or (again and m) then
        local as, al = aqFactor(i)
        writeWheel(i, wd, fs * as, fl * al)
        mine[i] = (fs ~= 1 or fl ~= 1) and { fs, fl } or nil
      end
      M.last[i] = { fs, fl }
    end
  end
  writeFeel(feelNow(dt), dt)
end

-- A reset puts the jbeam's friction back: nothing of ours is on the nodes.
function M.onReset()
  mine, applied, M.last, front = {}, {}, {}, nil
end

function M.onExtensionUnloaded()
  if feelOut ~= 0 then feelOut = 0; local h = hydrosOf() if h and h.setExternalForce then h.setExternalForce(0) end end
  restoreAll()
  silenceAll()
end

function M.status()
  local w = {}
  for i, f in pairs(mine) do w[#w + 1] = i .. '=' .. f[1] .. '/' .. f[2] end
  table.sort(w)
  local p = {}
  for i, f in pairs(M.lastPush) do if f ~= 0 then p[#p + 1] = string.format('%d=%.0fN', i, f) end end
  table.sort(p)
  local sn = {}
  for i, x in pairs(sounds_) do sn[#sn + 1] = string.format('%d=%s%.2f', i, x.obj and '' or 'none:', x.vol) end
  table.sort(sn)
  return string.format('spots=%d near=%d ruts=%d/%d writes=%d aq=%s mine=%s push=%s%s snow=%s', nSpots / M.STRIDE,
    nNear / M.STRIDE, nRuts / M.RSTRIDE, nRnear / M.RSTRIDE, M.writes, tostring(aqActive), table.concat(w, ','),
    table.concat(p, ','), string.format(' feel=%.2f/%.4f', steerK, feelOut), table.concat(sn, ','))
end

return M
