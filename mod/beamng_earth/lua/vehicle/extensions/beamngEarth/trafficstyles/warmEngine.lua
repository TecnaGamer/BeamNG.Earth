-- Traffic Driver Styles, in the car (a traffic car's own Lua): a warm engine, no vapour from the exhaust.
-- With the game's "start thermals preheated" off a full mod car starts cold, and every respawn resets it to cold
-- again. At 10 C outside or less the game (combustionEngineThermals.lua) puts condensation out of the exhaust while
-- that is at 150 C or less, so in winter such cars trailed a white cloud; the game's own preheated start (80 C) is
-- under that too. So while the traffic AI drives: after the load and every reset the engine is at least as warm as
-- a preheated one (WARM_C), and the exhaust is kept at EXHAUST_C or more while the engine runs. Never cooled down;
-- soot (the engine's particulates) and the steam of a damaged engine stay. The stock traffic cars have no thermals
-- (thermalsEnabled false): nothing to do there.
local M = {}

M.WARM_C = 80         -- (the game's own preheated start: the thermostat's 90 less 10)
M.EXHAUST_C = 200     -- (the vapour stops over 150)

local FLUIDS = { 'engineBlockTemperature', 'cylinderWallTemperature', 'oilTemperature', 'coolantTemperature' }
local cold = true     -- loaded or reset: to be warmed up

local function atLeast(th, key, c)
  local t = th[key]
  if type(t) == 'number' and t < c then th[key] = c end      -- (nil: an air cooled engine has no coolant)
end

function M.updateGFX()
  if not (ai and ai.mode == 'traffic') then return end
  for _, e in pairs(powertrain.getDevicesByCategory('engine') or {}) do
    local th = e.thermals
    if type(th) == 'table' then
      if cold then
        for _, key in ipairs(FLUIDS) do atLeast(th, key, M.WARM_C) end
      end
      if not (e.isDisabled or e.isStalled or (e.ignitionCoef or 1) < 1) then atLeast(th, 'exhaustTemperature', M.EXHAUST_C) end
    end
  end
  cold = false
end

function M.onReset() cold = true end

return M
