-- Winter grip in a big city (winter.lua): its side streets and their bridges are treated against ice too.
-- The server's snow kernel salts by street class and climate alone (snow.rs salted()), the same in a village and in a
-- city of millions: in a cold climate the streets below the main roads get none anywhere, and their bridge decks stay
-- black ice for most of a spell of thaws by day and frost at night (#1641). Here the ice of such a street is a wet,
-- salted road while salt works, gritted when it is colder. Snow stays snow, and so does what is drawn.
-- The towns are the app's own (api.towns: name, population, distance), asked for only while there is such ice.
local M = {}

M.MIN_REGIME = 2             -- the plow regime (snow.rs regime_of_koppen) from which a city has crews for them
M.MIN_POP = 100000           -- a town of at least this many people treats all its streets
M.R_M, M.R_EXP = 680, 0.4    -- its radius: R_M * (population / 1000) ^ R_EXP, the server's (placenames.py REACH_R_KM)
M.R_MAX_M = 20000
M.HOLD_M = 1000              -- m past the edge before the city is left again
M.SEARCH_M = 25000
M.MOVE_M = 1500              -- the towns are asked for again after this far
M.RETRY_S = 30               -- ... or this long after no answer or a partial one
M.SALT_MIN_C = -9            -- pavement: salt works above it (snow.rs brine)
M.ICE = { black_ice = true, wet_ice = true, ice = true, frost = true }

-- Pure: a road row as a treated city has it (a new row), or the same one where nothing changes.
function M.treat(row)
  if type(row) ~= 'table' or not (M.ICE[row[1]] or row[1] == 'packed_icy') then return row end
  local out = {}
  for i = 1, 7 do out[i] = row[i] end
  if M.ICE[row[1]] and (tonumber(row[3]) or 0) > M.SALT_MIN_C then out[1] = 'salt_wet' else out[6] = 1 end
  return out
end

-- Pure: would any road or deck of the snowstate change in a city? None without a fleet (regime 0: no salt there), nor
-- in a mild climate (regime 1: snow.rs salts only its two highest road classes, no crews for the side streets).
function M.matters(state)
  if type(state) ~= 'table' or (tonumber(state.regime) or 0) < M.MIN_REGIME then return false end
  for _, list in ipairs({ state.roads or {}, state.bridges or {} }) do
    for _, row in ipairs(list) do if M.treat(row) ~= row then return true end end
  end
  return false
end

-- Pure: is the point these towns (api.towns' rows) were asked for in a big one? was: it was so far (HOLD_M).
function M.inside(towns, was)
  for _, t in ipairs(towns or {}) do
    local pop, d = tonumber(t.population) or 0, tonumber(t.dist)
    local r = math.min(M.R_MAX_M, M.R_M * (pop / 1000) ^ M.R_EXP) + (was and M.HOLD_M or 0)
    if pop >= M.MIN_POP and d and d <= r then return true end
  end
  return false
end

M.city = false               -- the answer now
local asked = nil            -- { x, y, t, done } the last question

function M.reset() M.city, asked = false, nil end

-- winter.lua's once-a-second check: the snowstate, the car's position (game m) and the clock (s). Returns M.city.
function M.update(state, x, y, now)
  local api = rawget(_G, 'beamngEarth_api')
  if not M.matters(state) or not (api and api.towns and api.toGeo) then
    M.reset()
    return false
  end
  local moved = not asked or (x - asked.x) ^ 2 + (y - asked.y) ^ 2 > M.MOVE_M ^ 2
  if not moved and (asked.done or now - asked.t < M.RETRY_S) then return M.city end
  local lat, lon = api.toGeo(x, y, 0)
  if not lat then return M.city end
  local q = { x = x, y = y, t = now }
  asked = q
  api.towns(lat, lon, { radius = M.SEARCH_M }, function(r)
    if asked ~= q or r.error then return end           -- (another question since, or a reset)
    q.done = r.complete
    local is = M.inside(r.towns, M.city)
    if is or r.complete then M.city = is end           -- (a partial answer without a city says nothing)
  end)
  return M.city
end

return M
