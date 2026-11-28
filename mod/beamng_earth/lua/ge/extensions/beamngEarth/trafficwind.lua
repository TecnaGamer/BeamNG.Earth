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

local wind = nil            -- { x, y }: the ground wind our weather wrote last (nil: none, or weather off)
local pending = {}          -- id -> true: spawned / reset since the last write
local anyPending = false
M.writes = 0

local function carOf(id)
  local veh = id and getObjectByID and getObjectByID(id)
  if not veh then return nil end
  local ok, jb = pcall(function() return veh:getJBeamFilename() end)
  if not ok or jb ~= 'simple_traffic' then return nil end
  local okc, cfg = pcall(function() return veh.partConfig end)
  return { id = id, jbeam = jb, config = okc and cfg or nil, veh = veh }
end

local function send(car)
  local f = M.factorFor(car.jbeam, car.config)
  if f == 1 or not wind then return end
  car.veh:queueLuaCommand(M.command(wind.x, wind.y, f))
  M.writes = M.writes + 1
end

-- weather.lua, after each ground wind write of its own (x, y; nil: the weather has none: back to the game's).
-- Enumerates the vehicles only here (a 4 Hz write that changed the wind).
function M.refresh(x, y)
  if not x or math.sqrt(x * x + y * y) < M.MIN_WIND_MS then
    wind = nil
    pending, anyPending = {}, false
    return
  end
  wind = { x = x, y = y }
  pending, anyPending = {}, false
  if M.FACTORS == nil or (next(M.FACTORS) == nil and M.DEFAULT == 1) then return end
  for _, veh in ipairs(getAllVehicles and getAllVehicles() or {}) do
    local car = carOf(veh:getID())
    if car then send(car) end
  end
end

-- environment.lua pushes the plain wind to every car at a spawn / reset: ours again next frame.
function M.onVehicleSpawned(id) if wind then pending[id], anyPending = true, true end end
M.onVehicleResetted = M.onVehicleSpawned

-- weather.lua's update, every frame: nothing unless a car was spawned / reset while our wind blows.
function M.update()
  if not anyPending then return end
  local ids = pending
  pending, anyPending = {}, false
  for id in pairs(ids) do
    local car = carOf(id)
    if car then send(car) end
  end
end

function M.reset() wind, pending, anyPending = nil, {}, false end
function M._wind() return wind end

return M
