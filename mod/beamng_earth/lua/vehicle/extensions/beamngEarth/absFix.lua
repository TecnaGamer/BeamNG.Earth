-- The stock ABS on snow and ice (winter.lua: the user, 2026-11-27, "Patch the ABS"). wheels.lua's 'realistic' ABS
-- takes the car's speed from its own estimate (updateVirtualAirspeed: the wheels' speed plus the accelerometer), which
-- under heavy braking is pulled halfway to the wheels' speed whenever it has read them 30 % slower for 0.3 s. On
-- grip under ~0.3 a released wheel cannot spin back up within that, so the estimate sinks with the locking wheels,
-- the ABS stops releasing, and the car brakes on locked wheels: on packed snow from 30 mph 0.07-0.17 g and a spin in 6
-- of 7 runs, against 0.22 g straight with the true speed (grip pass 2, broker runs on Windows and the Deck).
--
-- Each wheel's ABS brake function goes through wheels.setWheelBrakeUpdate (the stock API controllers use) wrapped:
-- while any of the car's tyres is on snow or ice (contact collision types SNOW / ICE: winter's snow and ice slots) and
-- the brake is on, the speed the ABS works from is at least the car's ground speed (what a good accelerometer-aided
-- estimate gives on uniform snow; the stock 'arcade' mode uses the same). The ABS's own logic, its frequency and slip
-- target, and the player's ABS setting ('realistic', 'arcade', 'off') are untouched: 'arcade' already has the true
-- speed, 'off' never calls the ABS function. The game side (winter.lua absSync) loads this and turns it on only while a
-- road or deck slot is snow or ice; off, every wheel gets its own function back.
local M = {}

M.LOW_GRIP_IDS = { [21] = true, [22] = true }     -- particles.json collision types ICE, SNOW
M.ICE_ID = 21
-- On ice the stock slip target (absSlipRatioTarget 0.18 + 2 / speed: 33 % at 30 mph) holds every tyre far past
-- the ice slots' grip peak (their Stribeck velocity 1 m/s: ~7 % slip at 30 mph), where a tyre has almost no side
-- force left: with the true speed the stops still spun on ice, wet ice and black ice (yaw 35-180 deg, grip pass 2b;
-- a softer Stribeck 2-3 m/s did not help). Real ABS brakes ice near its peak, ~5-10 % slip. A wheel whose own contact
-- is ice gets ICE_SLIP_BASE + ICE_SLIP_SPEED / speed (a slip speed under the peak's): 30 mph 9 %, 60 mph 6 %.
M.ICE_SLIP_BASE = 0.03
M.ICE_SLIP_SPEED = 0.8
-- (Pass 2c, 30 mph, 'realistic' ABS: the FWD Covet stops straight on every icy slot with this, yaw within 5 deg: ice
-- -5 degC 268-274 ft, -1 degC 397 ft, wet ice 481 ft, black ice 185 ft. The stock pickup d15_4wd_A, whose transfer case
-- is locked (its only mode: front and rear propshafts tied, no 2WD), still yaws 10-180 deg on ice at -1 / -5 degC and
-- wet ice, on the road and on the flat salt of Bonneville alike (no crossfall): its axles cannot be braked apart.
-- Tried and dropped there: select-low on the rear axle, a 0.7 rear torque scale, a lower target (0.02 + 0.5 / speed).)

local on = false
local engaged = false        -- a tyre on snow / ice now (updateGFX)
local stock = {}             -- wheel name -> its ABS brake function before the wrap
local mine = {}              -- wheel name -> the wrapper installed
M.engagedFrames = 0

-- Pure: the speed (and its inverse, the cut-off flag) the ABS should work from: the estimate, raised to the ground
-- speed while engaged and braking.
function M.reference(airspeed, invAirspeed, cutOff, brake, ground, isEngaged)
  if isEngaged and brake > 0 and ground and ground > airspeed then
    return ground, 1 / (ground + 1e-30), ground > 5
  end
  return airspeed, invAirspeed, cutOff
end

-- Pure: the slip target the stock ABS should be given on ice (its own adds 2 / speed): the total ICE_SLIP_BASE +
-- ICE_SLIP_SPEED / speed.
function M.iceTarget(invAirspeed)
  return M.ICE_SLIP_BASE + (M.ICE_SLIP_SPEED - 2) * invAirspeed
end

-- Pure: does a wheel brake by the ice slip target? Its own contact only (wd.contactMaterialID1, as wheels.lua reads it
-- each frame): in a split-grip stop (one side on an icy shoulder) the tyres on asphalt keep the stock target and
-- their braking (Codex on 8421743b: a car-wide flag let the dry tyres release early). A rotator without a contact
-- (a driveline brake) keeps the stock target.
function M.iceWheel(wd)
  return wd ~= nil and wd.contactMaterialID1 == M.ICE_ID
end

-- (The speed reference stays car-wide while any tyre is on snow or ice: the stock estimate is one per car, so in a
-- split-grip stop the tyres on ice drag it down for the dry ones too; the true speed is right for every wheel.)
local function wrap(fn)
  return function(wd, brake, invAirspeed, airspeed, cutOff, dt)
    if engaged and brake > 0 then
      airspeed, invAirspeed, cutOff = M.reference(airspeed, invAirspeed, cutOff, brake, obj:getGroundSpeed(), true)
      if wd.slipRatioTarget and M.iceWheel(wd) then
        local keep = wd.slipRatioTarget
        wd.slipRatioTarget = M.iceTarget(invAirspeed)
        local r = fn(wd, brake, invAirspeed, airspeed, cutOff, dt)
        wd.slipRatioTarget = keep
        return r
      end
    end
    return fn(wd, brake, invAirspeed, airspeed, cutOff, dt)
  end
end

local function install()
  if not (wheels and wheels.wheelRotators and wheels.setWheelBrakeUpdate) then return 0 end
  local n = 0
  for i = 0, (wheels.wheelRotatorCount or 0) - 1 do
    local wd = wheels.wheelRotators[i]
    if wd and wd.name and wd.updateBrakeABS and not stock[wd.name] then
      local w = wrap(wd.updateBrakeABS)
      stock[wd.name], mine[wd.name] = wd.updateBrakeABS, w
      wheels.setWheelBrakeUpdate(wd.name, wd.updateBrakeNoABS, w)
      n = n + 1
    end
  end
  return n
end

-- Each wheel its function back, only where our wrapper still holds the slot: a vehicle controller or another mod that
-- set its own through setWheelBrakeUpdate meanwhile keeps it (Codex on 8421743b).
local function uninstall()
  if wheels and wheels.wheelRotators and wheels.setWheelBrakeUpdate then
    for i = 0, (wheels.wheelRotatorCount or 0) - 1 do
      local wd = wheels.wheelRotators[i]
      local name = wd and wd.name
      local fn = name and stock[name]
      if fn and wd.updateBrakeABS == mine[name] then wheels.setWheelBrakeUpdate(name, wd.updateBrakeNoABS, fn) end
    end
  end
  stock, mine, engaged = {}, {}, false
end

-- The game side: on (true / false). Idempotent.
function M.set(want)
  want = want == true
  if want and not on then
    install()
  elseif not want and on then
    uninstall()
  end
  on = want
end

function M.updateGFX(dt)
  if not on then return end
  local e = false
  local ws = wheels and wheels.wheels
  if ws then
    for i = 0, (wheels.wheelCount or 0) - 1 do
      local wd = ws[i]
      if wd and M.LOW_GRIP_IDS[wd.contactMaterialID1] then e = true break end
    end
  end
  engaged = e
  if e then M.engagedFrames = M.engagedFrames + 1 end
end

-- A vehicle reset keeps this Lua and the wheels' functions; a reload (a new vehicle) starts without both: the game side
-- sends again.
function M.onReset()
  engaged = false
end

function M.status()
  local n, ice = 0, 0
  for _ in pairs(stock) do n = n + 1 end
  local ws = wheels and wheels.wheels
  for i = 0, ws and (wheels.wheelCount or 0) - 1 or -1 do
    if M.iceWheel(ws[i]) then ice = ice + 1 end
  end
  return string.format('on=%s engaged=%s ice=%d wrapped=%d frames=%d', tostring(on), tostring(engaged), ice, n,
    M.engagedFrames)
end

return M
