-- Winter road details (wintergrip.lua): is the player in a big city? Its streets are treated against ice.
-- Earth salts by street class alone, the same in a village and in Moscow: with the snow melting by day and freezing by
-- night every street of Moscow but the motorways and main roads was black ice, ungritted (its own road model on the real
-- weather, 2026-12-28: P2-P4 a third of the hours of ten days). A big city's services salt the side streets and yards too.
-- The towns come from Earth's api (api.towns, 1.12: names, population, distance; from the map data on disk).
local M = {}

M.MIN_POP = 100000           -- from this many people on the whole city is treated
M.CLASS_POP = { megacity = 5000000, city = 300000 }     -- (a population the map does not have)
M.REF_POP, M.REF_M, M.EXP = 13000000, 20000, 0.25       -- a city's reach: Moscow's 20 km (the MKAD is 13..19 km out), Kazan's 11
M.HOLD_M = 1000              -- m further out before it is left again
M.SEARCH_M = 30000
M.MOVE_M = 1500              -- asked again after this far
M.RETRY_S = 30               -- ... or this long after no (or a partial) answer

-- Pure: how far a town of pop people reaches (m), 0: not a big city.
function M.reach(pop, class)
  pop = tonumber(pop) or 0
  if pop <= 0 then pop = M.CLASS_POP[class or ''] or 0 end
  if pop < M.MIN_POP then return 0 end
  return M.REF_M * math.min(1, (pop / M.REF_POP) ^ M.EXP)
end

-- Pure: the name of the big city among towns (api.towns' rows) the point is in, or nil; cur: the one it was in.
function M.pick(towns, cur)
  local best, bestK = nil, nil
  for _, t in ipairs(towns or {}) do
    local r, d = M.reach(t.population, t.class), tonumber(t.dist)
    if r > 0 and d and d <= r + (t.name == cur and M.HOLD_M or 0) then
      local k = d / r
      if not bestK or k < bestK then best, bestK = t.name, k end
    end
  end
  return best
end

M.name = nil                 -- the city now
local asked = nil            -- { x, y, t, ok } the last question
local round = 0

function M.reset() M.name, asked = nil, nil; round = round + 1 end

-- Called every tick with the player's position and the clock (s). Returns the city's name or nil.
function M.update(x, y, now)
  local api = rawget(_G, 'beamngEarth_api')
  if not (api and type(api.towns) == 'function' and type(api.toGeo) == 'function') then M.name = nil return nil end
  local moved = not asked or (x - asked.x) ^ 2 + (y - asked.y) ^ 2 > M.MOVE_M ^ 2
  if not moved and (asked.ok or now - asked.t < M.RETRY_S) then return M.name end
  local ok, lat, lon = pcall(api.toGeo, x, y, 0)
  if not ok or not tonumber(lat) or not tonumber(lon) then return M.name end
  local q = { x = x, y = y, t = now, ok = false }
  asked = q
  local mine = round
  pcall(api.towns, lat, lon, { radius = M.SEARCH_M, limit = 60 }, function(r)
    if mine ~= round or asked ~= q or type(r) ~= 'table' or r.error then return end
    q.ok = r.complete == true
    local n = M.pick(r.towns, M.name)
    if n or q.ok then M.name = n end      -- (a partial answer without a city: the last known stays)
  end)
  return M.name
end

return M
