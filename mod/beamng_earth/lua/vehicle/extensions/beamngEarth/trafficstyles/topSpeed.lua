-- Traffic Driver Styles, in the car (a traffic car's own Lua): the game's simplified traffic cars kept pulling at speed.
-- simple_traffic (and the agent_traffic_* packs built on it) has one modest engine per body, whatever the trim, and a
-- coarse body with several times a real car's air resistance (in game 2026-12-27: a Covet's 1.17 N per (m/s)^2, an RS5
-- mod car's 0.45). In the traffic logs up to 2026-12-22 reckless ETK K-Series held full throttle and no longer gained
-- speed at 120-130 km/h.
-- With the full car's figures at hand (_tdsTopSpec: top speed m/s, hp; topspec.lua) both are put right past FROM_MS: the
-- engine gives the full car's power, and the air resistance beyond the full car's (what that power overcomes at its top
-- speed) is taken off by a push of the body along its way, never more than DRAG_MAX of what the air holds it back with.
-- Both fade out at the full car's top speed. Power alone would not do: 250 km/h against this body's air takes more push
-- than two tyres hold.
-- Without the figures (the agent_traffic_* packs): up to GAIN times the torque by FULL_MS, less again from FADE_MS on,
-- back to its own by END_MS; the electric ones left alone.
-- Town and highway starts are as before. Only while the traffic AI drives.
local M = {}

M.FROM_MS = 25        -- 90 km/h
M.FULL_MS = 36        -- 130
M.GAIN = 1.7
M.FADE_MS = 56        -- 200
M.END_MS = 64         -- 230
M.MODELS = { '^simple_traffic', '^agent_traffic' }
M.GAIN_MAX = 3        -- the engine, with the full car's figures
M.FADE_FROM = 0.95    -- of the full car's top speed
M.FADE_TO = 1.01
M.EFF = 0.35          -- the share of the engine's best power left for the air at top speed (gearing, tyres, gearbox); full
                      -- throttle on an empty map 2026-12-27: with 0.6 the weak ones stayed 15 % short (an ETK I 155 of
                      -- 192 km/h), with 0.35 a KC6 240 of 248, the I 180 of 192, a Covet 174 of 182
M.DRAG_MAX = 0.85
M.PUSH_S = 0.1        -- a push lasts this long unless renewed
M.DRAG_EVERY_S = 0.25 -- the air resistance measured this often
local HP_W, PS_W = 745.7, 735.5

local ours             -- a simplified car (looked up once)
local devs             -- its engines: { { d, last = the share we multiplied its output by, rating, map } }
local mass, dragK, dragIn, limited

-- Pure: the engine's output times this at v m/s, with no figures
function M.gain(v)
  v = tonumber(v) or 0
  if v <= M.FROM_MS or v >= M.END_MS then return 1 end
  local r = 1
  if v < M.FULL_MS then r = (v - M.FROM_MS) / (M.FULL_MS - M.FROM_MS)
  elseif v > M.FADE_MS then r = (M.END_MS - v) / (M.END_MS - M.FADE_MS) end
  return 1 + (M.GAIN - 1) * r
end

-- Pure: how much of the full car's figures at v m/s, 0..1; top: its top speed
function M.share(v, top)
  local up = (v - M.FROM_MS) / (M.FULL_MS - M.FROM_MS)
  local down = (M.FADE_TO * top - v) / ((M.FADE_TO - M.FADE_FROM) * top)
  return math.max(0, math.min(1, up, down))
end

-- Pure: the engine's output times this; ownW: its best power, fullW: the full car's
function M.specGain(v, top, ownW, fullW)
  if not (ownW > 0) then return 1 end
  return 1 + (math.max(1, math.min(M.GAIN_MAX, fullW / ownW)) - 1) * M.share(v, top)
end

-- Pure: the share of the air resistance k (N per (m/s)^2) taken off; powerW: the engine's best power with its gain
function M.dragShare(v, top, k, powerW)
  if not (k > 0) then return 0 end
  local full = M.EFF * powerW / top ^ 3
  return math.max(0, math.min(M.DRAG_MAX, 1 - full / k)) * M.share(v, top)
end

-- Pure: a simplified car, by its folder ("vehicles/simple_traffic/")?
function M.simplified(dir)
  local name = type(dir) == 'string' and dir:lower():match('([^/\\]+)[/\\]*$') or nil
  for _, p in ipairs(M.MODELS) do if name and name:match(p) then return true end end
  return false
end

local function engines()
  if devs then return devs end
  local list = {}
  if powertrain and type(powertrain.getDevicesByType) == 'function' then
    for _, t in ipairs({ 'combustionEngine', 'electricMotor' }) do
      for _, d in pairs(powertrain.getDevicesByType(t) or {}) do
        if type(d.outputTorqueState) == 'number' then list[#list + 1] = { d = d, last = 1, electric = t == 'electricMotor' } end
      end
    end
  end
  if list[1] then devs = list end
  return list
end

local function apply(e, g)
  if g == e.last then return end
  local d = e.d
  -- (what damage took off the output, a factor on the same field, stays off)
  d.outputTorqueState = d.outputTorqueState / e.last * g
  -- (over its rating an engine breaks within seconds: the rating goes up with the torque)
  if type(d.maxTorqueRating) == 'number' and d.maxTorqueRating > 0 then
    e.rating = e.rating or d.maxTorqueRating
    d.maxTorqueRating = e.rating * g
  end
  -- (an electric motor is held to its best power whatever its torque)
  if e.electric and type(d.maxPowerThrottleMap) == 'number' then
    e.map = e.map or d.maxPowerThrottleMap
    d.maxPowerThrottleMap = e.map * g
  end
  e.last = g
  if g == 1 then e.rating, e.map = nil, nil end
end

-- The electric ones' 160 km/h limiter moved to the full car's top speed (and back)
local function limiter(ms)
  if limited == ms then return end
  local vc = controller and controller.mainController
  if not (vc and vc.setTopSpeedLimitTemporary and vc.setTopSpeedLimitTemporaryActive) then return end
  vc.setTopSpeedLimitTemporary(ms)
  vc.setTopSpeedLimitTemporaryActive(ms ~= nil)
  limited = ms
end

-- The body pushed along its way by what the air holds it back with too much
local function push(v, spec, powerW, dt)
  local th = thrusters
  if not (th and th.applyAccel and th.getAccelDt and obj and obj.calcTotalAeroForces) then return end
  -- (somebody else's push, a launch: left to it)
  if th.getAccelDt() > M.PUSH_S then return end
  local vel = obj:getVelocity()
  local s = vel:length()
  if s < M.FROM_MS or vel:dot(obj:getDirectionVector()) < 0.98 * s then return end      -- (sliding or tumbling)
  dragIn = (dragIn or 0) - dt
  if not dragK or dragIn <= 0 then
    dragIn = M.DRAG_EVERY_S
    local k = -obj:calcTotalAeroForces():dot(vel) / (s * s * s)
    if k ~= k or k <= 0 then return end
    dragK = dragK and dragK + (k - dragK) * 0.3 or k
  end
  if not mass then
    local st = obj:calcBeamStats()
    mass = st and tonumber(st.total_weight) or 0
  end
  if mass < 300 then return end
  local share = M.dragShare(s, spec.ms, dragK, powerW)
  if share <= 0 then return end
  th.applyAccel(vel * (share * dragK * s / mass), M.PUSH_S)
end

function M.updateGFX(dt)
  if ours == nil then ours = M.simplified(v and v.data and v.data.vehicleDirectory) end
  if not ours then return end
  local list = engines()
  if not list[1] then return end
  local on = _tdsTopSpeed ~= false and ai and ai.mode == 'traffic'
  local ms = electrics and electrics.values and tonumber(electrics.values.wheelspeed) or 0
  -- (the car's own speed where its wheels spin: an electric Ardente's gain came on in its wheelspin at the start)
  if ms > M.FROM_MS and obj and obj.getVelocity then ms = math.min(ms, obj:getVelocity():length()) end
  local spec = on and type(_tdsTopSpec) == 'table' and tonumber(_tdsTopSpec.ms) and tonumber(_tdsTopSpec.hp) and _tdsTopSpec or nil
  local ownW, electric, dead = 0, false, false
  for _, e in ipairs(list) do
    ownW = ownW + (tonumber(e.d.maxPower) or 0) * PS_W
    electric = electric or e.electric
    dead = dead or e.d.outputTorqueState <= 0
  end
  for _, e in ipairs(list) do
    local g = 1
    if spec then g = M.specGain(ms, spec.ms, ownW, spec.hp * HP_W)
    elseif on and not e.electric then g = M.gain(ms) end
    apply(e, math.floor(g * 100 + 0.5) / 100)          -- (steps of 1 %: not a new figure every frame)
  end
  if electric then limiter(spec and spec.ms or nil) end
  if spec and not dead and ms > M.FROM_MS then
    push(ms, spec, math.max(ownW, math.min(ownW * M.GAIN_MAX, spec.hp * HP_W)), tonumber(dt) or 0)
  end
end

-- A reset gives the engine its own output back (1), not its rating
function M.onReset()
  for _, e in ipairs(devs or {}) do
    if e.rating then e.d.maxTorqueRating = e.rating end
    if e.map then e.d.maxPowerThrottleMap = e.map end
    e.d.outputTorqueState = 1
  end
  devs, mass, dragK, dragIn, limited = nil, nil, nil, nil, nil
end

function M.onExtensionUnloaded()
  for _, e in ipairs(devs or {}) do apply(e, 1) end
  limiter(nil)
end

return M
