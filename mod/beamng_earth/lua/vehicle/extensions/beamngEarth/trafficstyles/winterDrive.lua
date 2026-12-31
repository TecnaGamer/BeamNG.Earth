-- Traffic Driver Styles, in the car (a traffic car's own Lua): the friction its AI plans with on a slippery road.
-- The AI takes staticFrictionCoefMult times obj:getStaticFrictionCoef(). BeamNG.Earth sets the multiplier to the
-- road's grip, for a game whose getStaticFrictionCoef did not follow its slippery ground; in 0.41 it was seen to
-- (0.47 on asphalt at -11 C, 2026-12-17), and the AI got the grip twice: 0.20 there, ~0.07 on packed snow. So the
-- multiplier is worked out here from what the game says now, for the product to be the friction wanted (set's mu)
-- either way; looked at every CHECK_S, Earth's own being sent again every 8 s.
local M = {}

M.CHECK_S = 0.5
M.STOCK = 0.95               -- the AI's own multiplier
M.MIN, M.MAX = 0.05, 1.5
M.STEP = 0.05                -- a change of less than this share is not written

local mu, timer = nil, 0

-- Pure: the multiplier for friction want where the game says stat; nil: not known (no wheel on the ground).
function M.mult(want, stat)
  if not want or not stat or stat < 0.03 then return nil end
  return math.max(M.MIN, math.min(M.MAX, want / stat))
end

local function apply()
  local a = rawget(_G, 'ai')
  if not (mu and a and a.setParameters and a.getParameters and a.mode == 'traffic') then return end
  local m = M.mult(mu, obj:getStaticFrictionCoef())
  if not m then return end
  local now = tonumber((a.getParameters() or {}).staticFrictionCoefMult) or M.STOCK
  if math.abs(now - m) > M.STEP * m then a.setParameters({ staticFrictionCoefMult = m }) end
end

function M.set(want)
  local had = mu ~= nil
  mu = tonumber(want)
  if mu then apply()
  elseif had and rawget(_G, 'ai') and ai.setParameters then ai.setParameters({ staticFrictionCoefMult = M.STOCK }) end
end

function M.updateGFX(dt)
  timer = timer + (dt or 0)
  if timer < M.CHECK_S then return end
  timer = 0
  apply()
end

return M
