-- Traffic Driver Styles: the full car a simplified traffic car stands in for (the pure part).
--
-- simple_traffic's configurations are named after the full cars ("etkc_kc6", "sunburst2_eu_sedan_base") but carry no
-- figures of their own. Here its factory model's top speed and power are looked up for topSpeed.lua in the car: with one
-- gain for all of them a KC6 (248 km/h in its data) got to 157 km/h in the logs of 2026-12-23..27, a Bastion Luxe (198)
-- to 189.
local T = {}

-- bodies whose full car sits in another model's folder
T.ALIAS = { ardente = 'vivace', tograc = 'vivace' }
T.SKIP = { eu = true, us = true, parked = true, ev = true }
T.SPORTY = { sport = true, kc6 = true, xc = false }
T.MIN_MS, T.MAX_MS = 25, 90

local function words(key)
  local w = {}
  for x in key:lower():gmatch('[^_]+') do w[#w + 1] = x end
  return w
end

-- Pure: the simplified car's figures, by its configuration's name. configsOf(model) -> { [key] = { Power (hp), 'Top Speed'
-- (m/s), 'Config Type', Propulsion, Configuration } } | nil. -> { ms, hp, ev, from } | nil
function T.find(key, configsOf)
  if type(key) ~= 'string' then return nil end
  local w = words(key)
  if not w[1] then return nil end
  local real = T.ALIAS[w[1]] or w[1]
  local cfgs = configsOf(real)
  if type(cfgs) ~= 'table' then return nil end
  local ev, sporty = false, false
  for _, x in ipairs(w) do
    if x == 'ev' then ev = true end
    if T.SPORTY[x] then sporty = true end
  end
  local best, bestScore, bestKey = nil, -1, nil
  for ckey, c in pairs(cfgs) do
    local ms, hp = type(c) == 'table' and tonumber(c['Top Speed']), type(c) == 'table' and tonumber(c.Power)
    if ms and hp and hp > 0 and ms >= T.MIN_MS and ms <= T.MAX_MS and (c['Config Type'] == 'Factory' or c['Config Type'] == 'Service')
      and (c.Propulsion == 'Electric') == ev then
      local name, score = (ckey .. ' ' .. tostring(c.Configuration or '')):lower(), 0
      for i, x in ipairs(w) do
        -- (its body's name tells an Ardente from a Vivace: before all the rest)
        if not T.SKIP[x] and name:find(x, 1, true) then score = score + (i == 1 and 10 or 1) end
      end
      local bhp = best and tonumber(best.Power)
      -- (a tie: the stronger for a sporty name, else the weaker; then by name, the same one every time)
      if score > bestScore or (score == bestScore and ((sporty and hp > bhp) or (not sporty and hp < bhp)
        or (hp == bhp and ckey < bestKey))) then best, bestScore, bestKey = c, score, ckey end
    end
  end
  if not best then return nil end
  return { ms = tonumber(best['Top Speed']), hp = tonumber(best.Power), ev = ev, from = real .. '/' .. bestKey }
end

-- Pure: the line for the car
function T.command(spec)
  -- (false, not nil: the game writes a warning with a traceback for every global that was nil, 1000 a drive in its log)
  if not spec then return '_tdsTopSpec = false' end
  return string.format('_tdsTopSpec = { ms = %.2f, hp = %.0f }', spec.ms, spec.hp)
end

return T
