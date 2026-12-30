-- Traffic Driver Styles: driving by the road's grip (pure but for grip() and spots(), which ask the other mods).
--
-- BeamNG.Earth's own slowing on snow and ice is in its speeding.lua, which this mod switches off; and a cold dry road
-- (Winter Road Grip) is 'dry' to it at full speed. So the grip itself is asked here: g, the road's static friction as
-- a share of dry asphalt's (1: dry; ~0.8 wet, ~0.45 cold asphalt at -10 C or packed snow on winter tyres, 0.1-0.3 ice).
--
-- What the drivers do with it:
--   speed       the calm and normal ones' cap times speedFactor(g); a reckless one still has none (the user's choice)
--   planning    every one brakes and corners within PLAN's share of the real grip (winterDrive.lua, in the car)
--   throttle    softer (aggression)
--   launches    a respawned car starts at speedFactor(g) of its speed, reckless ones too
--   passing     none on the oncoming lane under PASS_MIN_G, with less speeding up over it
--   ice ahead   slowed before an icy or snowy spot of Winter Road Grip in its way, reckless ones too
local W = {}

W.DRY = 0.96                 -- dry asphalt's static friction (Earth's reference)
W.DRY_G = 0.9                -- from this share up: a dry road, nothing changed
W.PLAN = { calm = 0.5, normal = 0.55, reckless = 0.7 }       -- the share of the grip planned with
W.AGGRESSION = { calm = 0.25, normal = 0.3, reckless = 0.45 } -- at most, on a slippery road
W.PASS_MIN_G = 0.42
W.SPOT_FS = 0.8              -- a spot with less than this of the road's own grip is slowed for ...
W.SPOT_BAD_FS = 0.6          -- ... more under this
W.SPOT_SLOW, W.SPOT_BAD_SLOW = 0.85, 0.7
W.SPOT_SIDE_M = 1.2          -- m beside a spot's edge a car (its middle) still touches it
W.SPOT_Z_M = 3
W.SPOT_MIN_MS = 6

-- The road's grip now, 0..1 (1: dry, or not known).
function W.grip()
  local w = package.loaded['beamngEarth/winter']
  if type(w) ~= 'table' or type(w.aiParams) ~= 'function' then return 1 end
  local ok, p = pcall(w.aiParams)
  local m = ok and type(p) == 'table' and tonumber(p.staticFrictionCoefMult) or nil
  if not m then return 1 end
  return math.max(0.05, math.min(1, m / (0.95 * (tonumber(w.AI_MARGIN) or 1))))
end

function W.slippery(g) return (g or 1) < W.DRY_G end

-- Pure: the speed on a road of grip g against a dry one.
function W.speedFactor(g)
  if not W.slippery(g) then return 1 end
  return math.max(0.5, math.min(1, 0.5 + 0.65 * g))
end

-- Pure: the friction the car's AI is to plan with (winterDrive.lua), nil: its own.
function W.plan(style, g)
  if not W.slippery(g) then return nil end
  return (W.PLAN[style] or W.PLAN.normal) * g * W.DRY
end

-- Pure: an aggression a on a road of grip g.
function W.aggression(style, a, g)
  if not W.slippery(g) then return a end
  return math.min(a, W.AGGRESSION[style] or W.AGGRESSION.normal)
end

-- Pure: the braking / speeding up (m/s^2) of a wanted a that the grip gives with PLAN's share.
function W.accel(style, a, g)
  local p = W.plan(style, g)
  return p and math.min(a, p * 9.81) or a
end

-- The winter road details' spots (wintergrip.lua, or the add-on it came from), when the traffic feels them; nil: none.
function W.spots()
  local e = rawget(_G, 'extensions')
  local wrg = rawget(_G, 'winterRoadGrip') or (type(e) == 'table' and rawget(e, 'winterRoadGrip'))
    or rawget(_G, 'beamngEarth_wintergrip')
  if not (type(wrg) == 'table' and wrg.getSpots and wrg.getSettings) then return nil end
  local ok, st = pcall(wrg.getSettings)
  if not ok or type(st) ~= 'table' or not st.on or not st.traffic then return nil end
  local ok2, l = pcall(wrg.getSpots)
  return ok2 and type(l) == 'table' and l[1] and l or nil
end

-- Pure: the nearest slippery spot in the way of a car at (x, y, z) heading (dx, dy) (unit) within reach m.
-- -> its speed factor, the metres to its start (0: on it) | nil
function W.spotAhead(list, x, y, z, dx, dy, reach)
  local best, f = nil, nil
  for _, s in ipairs(list or {}) do
    if (s.fs or 1) < W.SPOT_FS and math.abs((z or s.z) - s.z) <= W.SPOT_Z_M then
      local rx, ry = s.x - x, s.y - y
      local along = rx * dx + ry * dy
      -- (along the car's way only: a spot of a crossing road, or beside a bend, is not in it)
      if math.abs(s.ux * dx + s.uy * dy) > 0.8 and math.abs(rx * dy - ry * dx) <= s.hw + W.SPOT_SIDE_M
          and along > -s.hl and along - s.hl < reach then
        local d = math.max(0, along - s.hl)
        if not best or d < best then best, f = d, s.fs < W.SPOT_BAD_FS and W.SPOT_BAD_SLOW or W.SPOT_SLOW end
      end
    end
  end
  return f, best
end

-- The commands of the in-car part.
function W.command(mu)
  return string.format(' extensions.load("beamngEarth_trafficstyles_winterDrive") if beamngEarth_trafficstyles_winterDrive then '
    .. 'beamngEarth_trafficstyles_winterDrive.set(%.3f) end', mu)
end
W.OFF = ' if beamngEarth_trafficstyles_winterDrive then beamngEarth_trafficstyles_winterDrive.set(nil) '
  .. 'extensions.unload("beamngEarth_trafficstyles_winterDrive") end'

return W
