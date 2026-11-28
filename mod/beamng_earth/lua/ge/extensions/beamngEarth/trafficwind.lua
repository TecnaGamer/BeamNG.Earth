-- Wind on the game's simple_traffic cars (the user, 2026-11-28: "traffic cars tend to be lighter than player cars. Wind
-- tends to blow them around more easily"). core_environment pushes the ground wind to every vehicle with
-- obj:setWind; simple_traffic is a box model with a few nodes and big drag values, so the same wind pushed it far
-- harder per kg than the full car it imitates (broker probe 2026-11-28, tools in docs: FACTORS' note). Here the wind
-- our weather wrote is handed to those cars again, scaled by a factor per imitated model, so the sideways push per
-- kg matches the twin's. Nothing runs while our weather wrote no wind or no simple_traffic car exists: the weather
-- calls refresh() after its own 4 Hz write (which already changed), and the spawn / reset hooks mark the cars the game
-- gave the plain wind again (environment.lua onVehicleSpawned / onVehicleResetted push it to EVERY car).
local M = {}

-- Pure data: the factor on the wind of the simple_traffic car imitating a model (the first word of its config's file
-- name: covet_base.pc -> covet). A model not listed takes DEFAULT. 1 = unchanged.
-- Measured in the game (broker probe 2026-11-28, Windows, a flat straight road, 30 mph, no steering, a 15 m/s side wind,
-- 3 s): the sideways drift of the simple_traffic car over the drift of the full car it imitates (both about the same
-- mass: 1.0-1.1 t for the covet, 1.45 t midsize, 2.2 t pickup): covet 2.9x, midsize 10.8x, pickup 1.8x, bastion 2.4x,
-- etk800 2.3x, etkc 2.6x, pessima 2.3x, sunburst2 4.4x, van 2.4x; the factors were set from that and tuned on a
-- second run (15 and 20 m/s). Left at 1: fullsize (0.5x), bx (1.0x),
-- etki (1.1x), and lansdale, legran, roamer, vivace, whose simple car drifted the other way (a few cm to 20 cm upwind),
-- so no scaling of the same wind helps; and the models not measured.
M.FACTORS = { covet = 0.53, midsize = 0.125, pickup = 0.70, bastion = 0.54, etk800 = 0.51, etkc = 0.36, pessima = 0.56,
  sunburst2 = 0.285, van = 0.42 }
M.DEFAULT = 1
M.MIN_WIND_MS = 0.05      -- a ground wind weaker than this is "no wind": cars keep the game's own

-- Pure: 'covet' from 'vehicles/simple_traffic/covet_base.pc' (or 'covet_base'), nil if there is none.
function M.modelKey(partConfig)
  if type(partConfig) ~= 'string' then return nil end
  local name = partConfig:match('([^/\\]+)$') or partConfig
  name = name:gsub('%.pc$', '')
  local key = name:match('^(%w+)')
  return key and key:lower() or nil
end

-- Pure: the factor for a car of the jbeam jbeamName and part config partConfig (1 for every car but simple_traffic).
function M.factorFor(jbeamName, partConfig)
  if jbeamName ~= 'simple_traffic' then return 1 end
  local key = M.modelKey(partConfig)
  local f = key and M.FACTORS[key]
  if f == nil then f = M.DEFAULT end
  return f
end

-- Pure: the cars to hand a scaled wind to: { { id, jbeam, config } } -> { { id, f } } for those whose factor is not 1.
function M.targets(cars)
  local out = {}
  for _, c in ipairs(cars) do
    local f = M.factorFor(c.jbeam, c.config)
    if f ~= 1 then out[#out + 1] = { id = c.id, f = f } end
  end
  return out
end

-- Pure: the Lua line for the vehicle.
function M.command(x, y, f)
  return string.format('obj:setWind(%.4f,%.4f,0)', x * f, y * f)
end

local wind = nil            -- { x, y }: the ground wind our weather wrote last, while it owns the ground wind (nil: none)
local cars = {}             -- id -> true: the cars that got a scaled wind (factor ~= 1) from us
local fac = {}              -- id -> factor (false: 1 / not simple_traffic): read once per car, forgotten at its spawn / reset
local scan = true           -- the vehicle list must be read again (a car came, went or was reset)
local dirty = false         -- a spawn / reset happened: the stock broadcast gave EVERY car the plain wind
M.writes, M.scans = 0, 0

local function factorOf(veh)
  local id = veh:getID()
  local f = fac[id]
  if f ~= nil then return f end
  local ok, jb = pcall(veh.getJBeamFilename, veh)
  f = false
  if ok and jb == 'simple_traffic' then
    local g = M.factorFor(jb, veh.partConfig)
    if g ~= 1 then f = g end
  end
  fac[id] = f
  return f
end

local function sendTo(veh, x, y)
  veh:queueLuaCommand(M.command(x, y, 1))
  M.writes = M.writes + 1
end

local function rescan()
  scan = false
  M.scans = M.scans + 1
  cars = {}
  if next(M.FACTORS) == nil and M.DEFAULT == 1 then return end
  for _, veh in ipairs(getAllVehicles and getAllVehicles() or {}) do
    if factorOf(veh) then cars[veh:getID()] = true end
  end
end

local function sendAll()
  if scan then rescan() end
  for id in pairs(cars) do
    local veh = getObjectByID and getObjectByID(id)
    local f = veh and fac[id]
    if f then sendTo(veh, wind.x * f, wind.y * f) else cars[id], scan = nil, true end
  end
end

-- weather.lua, after each ground wind write of its own (x, y): the plain wind went to every car, ours scaled follows to
-- the simple_traffic ones. A wind weaker than MIN_WIND_MS is none (the plain write reaches everyone).
function M.refresh(x, y)
  if not x or math.sqrt(x * x + y * y) < M.MIN_WIND_MS then
    wind, cars, dirty, scan = nil, {}, false, true
    return
  end
  wind = { x = x, y = y }
  dirty = false
  sendAll()
end

-- weather.lua, when its write was skipped (the engine already has this wind): reconcile only if we do not hold it yet
-- (the weather took the wind over again, or the first one after a level start)
function M.ensure(x, y)
  if not wind then M.refresh(x, y) end
end

-- environment.lua pushes the plain wind to EVERY car at any spawn / reset (its onVehicleSpawned / onVehicleResetted
-- run applyGroundWind: be:queueAllObjectLua): so any of them marks all of our cars for one repair next frame.
function M.onVehicleSpawned(id)
  if id then fac[id] = nil end
  scan = true
  if wind then dirty = true end
end
M.onVehicleResetted = M.onVehicleSpawned
function M.onVehicleDestroyed(id)
  if id then fac[id], cars[id] = nil, nil end
  scan = true
end
function M.mark() if wind then dirty, scan = true, true end end

-- Plain wind (gx, gy) back to the cars that hold a scaled one, and forget the wind: the weather gives the wind up (Off,
-- a mission, someone else's change).
function M.release(gx, gy)
  if gx and next(cars) then
    for id in pairs(cars) do
      local veh = getObjectByID and getObjectByID(id)
      if veh then sendTo(veh, gx, gy) end
    end
  end
  wind, cars, dirty, scan = nil, {}, false, true
end
-- Forget without writing (the other party's own ground wind write follows and reaches every car).
function M.forget() wind, cars, dirty, scan = nil, {}, false, true end

-- weather.lua's update, every frame: nothing unless a spawn / reset happened while our wind blows. owns(x, y) -> bool,
-- gx, gy: does the weather still own the current ground wind (x, y), and what is it now. Not owned: the plain one back.
function M.update(owns)
  if not dirty then return end
  dirty = false
  if not wind then return end
  local ok, gx, gy = owns(wind.x, wind.y)
  if not ok then M.release(gx, gy) return end
  scan = true
  sendAll()
end

function M.active() return wind ~= nil end
function M._wind() return wind end

return M
