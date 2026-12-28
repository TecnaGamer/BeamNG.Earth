-- Turn-by-turn guidance along the GPS's planned route: which maneuver comes next and how far it is, the time left, the
-- words and the arrow for it, and when a prompt is due. Pure (no game calls): gps.lua keeps the route and where the car
-- is on it, navhud.lua puts the result on screen and speaks it, settings.uiGpsSteps lists it on the maps.
-- The route's steps are OSRM's maneuvers (server routing.py _steps; Valhalla's are given the same names there).
local M = {}

M.PASSED_M = 5          -- a maneuver this far behind the car is done
M.SNAP_M = 400          -- a step's place is looked for on the route this far either side of its own distance ...
M.SNAP_SHARE = 0.02     -- ... and this share of it (the drawn line is simplified: a bendy stretch is a little short)
M.THEN_M = 250          -- the maneuver after the next one is shown too when it follows this closely
M.THEN_SAY_M = 120      -- ... and said with it

local EARTH_R = 6371008.8

-- m between two places (haversine).
function M.metres(lat1, lon1, lat2, lon2)
  local p1, p2 = math.rad(lat1), math.rad(lat2)
  local dp, dl = p2 - p1, math.rad(lon2 - lon1)
  local h = math.sin(dp / 2) ^ 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ^ 2
  return 2 * EARTH_R * math.asin(math.min(1, math.sqrt(h)))
end

-- The distance along the route at each of its points { {lat, lon}... }, ending at dist (the planner's length; nil: the
-- points' own). Measured on the globe: gps.lua's own sums are made in the flat frame round the car, where the far end of
-- a long route is drawn too short (New York to Los Angeles came out 232 km short, 5.8 %, and its time with it).
function M.along(points, dist)
  local out, s = { 0 }, 0
  for i = 2, #points do
    local a, b = points[i - 1], points[i]
    s = s + M.metres(a[1], a[2], b[1], b[2])
    out[i] = s
  end
  dist = tonumber(dist)
  if dist and dist > 0 and s > 0 then
    local k = dist / s
    for i = 2, #out do out[i] = out[i] * k end
  end
  return out
end

M.SAME_M = 8            -- places this near the closest one are as good: the drawn line is simplified (routing.simplify: 4 m)

-- The distance along the route of (lat, lon), about at, looked for between the distances from and to only, on segments
-- from index i0 on: the distance, the segment's index and the m between. A road driven twice passes it twice: of the
-- places about as near, the one closest to at (the nearer by a hair put a turn on the way out onto the way back, and the
-- U-turn after it with it).
local function snap(points, along, lat, lon, at, from, to, i0)
  local kx, ky = 111320 * math.cos(math.rad(lat)), 111320
  local best, found = math.huge, {}
  for i = i0, #points - 1 do
    if along[i] > to then break end
    if along[i + 1] >= from then
      local a, b = points[i], points[i + 1]
      local function dlon(x) return (x - lon + 540) % 360 - 180 end
      local ax, ay = dlon(a[2]) * kx, (a[1] - lat) * ky
      local dx, dy = dlon(b[2]) * kx - ax, (b[1] - lat) * ky - ay
      local L2 = dx * dx + dy * dy
      local t = L2 > 0 and math.max(0, math.min(1, -(ax * dx + ay * dy) / L2)) or 0
      local d = math.sqrt((ax + t * dx) ^ 2 + (ay + t * dy) ^ 2)
      if d < best + M.SAME_M then
        best = math.min(best, d)
        found[#found + 1] = { along[i] + t * (along[i + 1] - along[i]), i, d }
      end
    end
  end
  local pick, gap = nil, math.huge
  for _, f in ipairs(found) do
    -- (its own offset from the line counts too: beside a corner both roads are near)
    local g = math.abs(f[1] - at) + 4 * (f[3] - best)
    if f[3] < best + M.SAME_M and g < gap then pick, gap = f, g end
  end
  if not pick then return nil end
  return pick[1], pick[2], pick[3]
end

-- Steps that only say the road goes on (its name changes, the way out of a roundabout already announced on entering
-- it): the road's name is taken from them, nothing is announced.
local SILENT = { depart = true, notification = true, ['use lane'] = true, ['exit roundabout'] = true, ['exit rotary'] = true }
local GOES_ON = { ['new name'] = true, continue = true, suppressed = true }
local STRAIGHT = { straight = true, ['slight left'] = true, ['slight right'] = true }
function M.announced(step)
  if step.mode == 'ferry' then return true end
  if SILENT[step.type] then return false end
  if GOES_ON[step.type] then return step.modifier ~= nil and not STRAIGHT[step.modifier] end
  if step.type == 'turn' and step.modifier == 'straight' then return false end
  return true
end

-- The route's steps with their places on it: { steps = { {at, dur, step, say, final}... }, turns = { index... } },
-- or nil without steps. at: m from the route's start; say: announced; final: the arrival at the route's end (a route
-- through waypoints, a bus line's, arrives at each of them).
function M.prepare(points, along, steps)
  if type(steps) ~= 'table' or #steps == 0 or type(points) ~= 'table' or #points < 2 then return nil end
  local total = along[#along]
  local list, turns, last, seg = {}, {}, 0, 1
  for i, st in ipairs(steps) do
    local at = tonumber(st.offset)
    if at then at = math.max(last, math.min(total, at)) end
    local p = st.location
    if at and type(p) == 'table' and tonumber(p.lat) and tonumber(p.lon) then
      local reach = M.SNAP_M + M.SNAP_SHARE * at
      local s, k, d = snap(points, along, p.lat, p.lon, at, math.max(last, at - reach), at + reach, seg)
      if s and d <= 100 then at, seg = math.max(last, s), k end
    end
    if at then
      if st.type == 'arrive' and i == #steps then at = total end
      last = at
      local out = steps[i + 1]          -- (a roundabout: the bearing it is left at, for its arrow)
      out = (st.type == 'roundabout' or st.type == 'rotary') and type(out) == 'table'
        and (out.type == 'exit roundabout' or out.type == 'exit rotary') and tonumber(out.bearingAfter) or nil
      list[#list + 1] = { at = at, dur = tonumber(st.duration) or 0, step = st, say = M.announced(st), out = out }
      if list[#list].say then turns[#turns + 1] = #list end
    end
  end
  if #list == 0 then return nil end
  list[#list].final = list[#list].step.type == 'arrive' or nil
  return { steps = list, turns = turns, total = total }
end

-- The maneuvers at distance s along the route: the next announced one (its entry, nil past the last), the one after it,
-- and the index of the step being driven (0 before the first).
function M.at(g, s)
  local on, lo, hi = 0, 1, #g.steps
  while lo <= hi do
    local mid = math.floor((lo + hi) / 2)
    if g.steps[mid].at <= s then on, lo = mid, mid + 1 else hi = mid - 1 end
  end
  local a, b = 1, #g.turns
  while a <= b do
    local mid = math.floor((a + b) / 2)
    if g.steps[g.turns[mid]].at < s - M.PASSED_M then a = mid + 1 else b = mid - 1 end
  end
  local n, m = g.turns[a], g.turns[a + 1]
  return n and g.steps[n] or nil, m and g.steps[m] or nil, on, n
end

-- Is there a ferry from the maneuver at index i on? (None sails in the game.)
function M.ferryAhead(g, i)
  for k = i or math.huge, #g.steps do if g.steps[k].step.mode == 'ferry' then return true end end
  return false
end

-- s left from distance s: the steps still ahead by their own times (a route of 20 min in town and 2 h of motorway is not
-- the same speed all along), the one being driven by its share; nil without times.
function M.timeLeft(g, s)
  local sum, any = 0, false
  for i, e in ipairs(g.steps) do
    local stop = g.steps[i + 1] and g.steps[i + 1].at or g.total
    if e.dur > 0 then any = true end
    if e.at >= s then sum = sum + e.dur
    elseif stop > s then sum = sum + e.dur * (stop - s) / (stop - e.at) end
  end
  return any and sum or nil
end

-- A road's name as signs give it: "I 95" beside "Main Street" ("Main Street (US 1)" is too long for a sign: the number
-- first, as sat navs do); nil without one.
function M.road(step)
  if not step then return nil end
  local ref = type(step.ref) == 'string' and step.ref:match('^%s*([^;]*[^;%s])') or nil      -- ("I 95; US 1": the first)
  local name = type(step.name) == 'string' and step.name ~= '' and step.name or nil
  if ref and name and name ~= ref then return ref .. ' ' .. name end
  return ref or name
end

-- The road the maneuver at index i leads onto (a roundabout: the road out of it), and where the signs say it goes.
function M.onto(g, i)
  local e = g.steps[i]
  if not e then return nil end
  local st = e.step
  local road = M.road(st)
  if st.type == 'roundabout' or st.type == 'rotary' then
    local out = g.steps[i + 1]
    if out and (out.step.type == 'exit roundabout' or out.step.type == 'exit rotary') then
      road = M.road(out.step) or road
      st = out.step.destinations and out.step or st
    end
  end
  local to = type(st.destinations) == 'string' and st.destinations or nil
  if to then                          -- ("A 8, A 81: Karlsruhe, Heilbronn, Leonberg": the first two places)
    to = to:match(':%s*(.+)$') or to
    local a, b = to:match('^%s*([^,]+),%s*([^,]+)')
    to = a and (a .. ', ' .. b) or to
  end
  return road, to
end

local TURN = { left = 'left', right = 'right', ['slight left'] = 'slightLeft', ['slight right'] = 'slightRight',
  ['sharp left'] = 'sharpLeft', ['sharp right'] = 'sharpRight', uturn = 'uturn', straight = 'straight' }
local function side(modifier)
  modifier = modifier or ''
  return modifier:find('left', 1, true) and 'Left' or (modifier:find('right', 1, true) and 'Right' or '')
end

-- What to say at a step: the message's key under navigation.turn and its parameters (locales/*.json).
function M.phrase(step, last)
  local t, m = step.type, step.modifier
  if step.mode == 'ferry' then return 'ferry' end
  if t == 'arrive' then
    if last == false then return 'stop' end
    return 'arrive' .. side(m)
  elseif t == 'roundabout' or t == 'rotary' then
    if step.exit then return 'roundaboutExit', { exit = tostring(step.exit) } end
    return 'roundabout'
  elseif t == 'off ramp' then
    if type(step.exits) == 'string' and step.exits ~= '' then return 'exitNumber', { exit = (step.exits:gsub(';', ', ')) } end
    return 'exit' .. side(m)
  elseif t == 'on ramp' then return 'ramp' .. side(m)
  elseif t == 'merge' then return 'merge'
  elseif t == 'fork' then return 'keep' .. (side(m) ~= '' and side(m) or 'Straight') end
  return TURN[m] or 'straight'
end

------------------------------------------------------------------------------------------
-- the arrows: strokes (lists of x, y) on a 24 x 24 grid, the car coming from below. One description for the HUD app and
-- the maps (as an SVG path, M.svg) and the imgui HUD (as lines).

local ANGLE = { straight = 0, ['slight right'] = 40, right = 90, ['sharp right'] = 135, ['slight left'] = -40, left = -90,
  ['sharp left'] = -135 }
local function head(x, y, deg, size)
  local a, b = math.rad(deg + 145), math.rad(deg - 145)
  return { x + size * math.sin(a), y - size * math.cos(a), x, y, x + size * math.sin(b), y - size * math.cos(b) }
end
local function arrow(deg)
  if deg == 0 then return { { 12, 21, 12, 4 }, head(12, 4, 0, 6) } end
  local r, turn, k = math.rad(deg), math.abs(deg), deg > 0 and 1 or -1
  local cy = turn > 90 and 5 or turn == 90 and 9 or 12          -- (where the way in ends: high enough to turn back down)
  local cx, len = 12 - k * (turn > 90 and 5 or turn == 90 and 5 or 3), turn == 90 and 12 or 10.5
  local x, y = cx + len * math.sin(r), cy - len * math.cos(r)
  return { { cx, 21, cx, cy, x, y }, head(x, y, deg, 5.5) }
end

-- out: the compass bearing a roundabout is left at, where known (M.prepare's).
function M.strokes(step, out)
  local t, m = step.type, step.modifier
  if step.mode == 'ferry' then
    return { { 4, 14, 20, 14, 17, 19, 7, 19, 4, 14 }, { 8, 14, 8, 9, 16, 9, 16, 14 }, { 12, 9, 12, 5 } }
  elseif t == 'arrive' then
    return { { 7, 21, 7, 4, 18, 4, 15, 8, 18, 12, 7, 12 } }
  elseif t == 'roundabout' or t == 'rotary' then
    -- the way out at its real bearing where known, else by the modifier
    local deg = ANGLE[m] or 0
    if step.bearingBefore and out then deg = (out - step.bearingBefore + 540) % 360 - 180 end
    local ring, cy, r = {}, 11, 4.5
    for k = 0, 12 do
      local a = math.rad(k * 30)
      ring[#ring + 1], ring[#ring + 2] = 12 + r * math.sin(a), cy - r * math.cos(a)
    end
    local a = math.rad(deg)
    local x, y = 12 + 10 * math.sin(a), cy - 10 * math.cos(a)
    if math.abs(deg) > 150 then x, y = x + (deg > 0 and 4 or -4), 20 end        -- (back beside the way in)
    return { ring, { 12, 22, 12, cy + r }, { 12 + r * math.sin(a), cy - r * math.cos(a), x, y },
             head(x, y, math.abs(deg) > 150 and 180 or deg, 4.5) }
  elseif m == 'uturn' then
    local s = step.driving_side == 'left' and -1 or 1               -- (driving on the left: turned round to the right)
    return { { 12 + 5 * s, 21, 12 + 5 * s, 9, 12 + 3.5 * s, 5.5, 12, 4, 12 - 3.5 * s, 5.5, 12 - 5 * s, 9, 12 - 5 * s, 16 },
             head(12 - 5 * s, 16, 180, 5.5) }
  elseif t == 'merge' then
    local s = side(m) == 'Left' and 1 or -1
    return { { 12, 21, 12, 4 }, head(12, 4, 0, 6), { 12 + 7 * s, 21, 12 + 7 * s, 17, 12, 11 } }
  elseif t == 'fork' or t == 'off ramp' or t == 'on ramp' then
    local s = side(m)
    if s == '' then return arrow(0) end
    local k = s == 'Right' and 1 or -1
    return { { 12, 21, 12, 14, 12 + 6 * k, 5 }, head(12 + 6 * k, 5, 34 * k, 6), { 12, 14, 12 - 5 * k, 7 } }
  end
  return arrow(ANGLE[m] or 0)
end

-- One lane's arrows from its indications ({ 'straight', 'right' }...): each way it may go, from one stem. drivingSide:
-- the step's (a U-turn's way).
function M.laneStrokes(indications, drivingSide)
  local out = {}
  for _, ind in ipairs(indications or {}) do
    if ind == 'uturn' then for _, s in ipairs(M.strokes({ type = 'turn', modifier = 'uturn', driving_side = drivingSide })) do out[#out + 1] = s end
    elseif ANGLE[ind] then
      local deg = ANGLE[ind]
      if deg == 0 then
        out[#out + 1] = { 12, 21, 12, 4 }
        out[#out + 1] = head(12, 4, 0, 5)
      else
        local r = math.rad(deg)
        local x, y = 12 + 9 * math.sin(r), 10 - 9 * math.cos(r)
        out[#out + 1] = { 12, 21, 12, 10, x, y }
        out[#out + 1] = head(x, y, deg, 5)
      end
    end
  end
  if #out == 0 then return { { 12, 21, 12, 4 } } end    -- ('none': a plain lane)
  return out
end

function M.svg(strokes)
  local out = {}
  for _, s in ipairs(strokes) do
    for k = 1, #s, 2 do out[#out + 1] = string.format('%s%.1f %.1f', k == 1 and 'M' or 'L', s[k], s[k + 1]) end
  end
  return table.concat(out)
end

------------------------------------------------------------------------------------------
-- distances and times as a sat nav shows them

-- m rounded as shown: the number, its decimals and the unit. Never 0 (a turn 3 m ahead shows 10).
function M.round(m, metric)
  m = math.max(0, m)
  if metric then
    if m < 950 then
      local step = m < 200 and 10 or 50
      return math.max(10, math.floor(m / step + 0.5) * step), 0, 'm'
    end
    local km = m / 1000
    if km < 9.95 then return math.floor(km * 10 + 0.5) / 10, 1, 'km' end
    return math.floor(km + 0.5), 0, 'km'
  end
  local ft, mi = m * 3.28084, m / 1609.344
  if ft < 950 then
    local step = ft < 200 and 10 or 50
    return math.max(10, math.floor(ft / step + 0.5) * step), 0, 'ft'
  end
  if mi < 9.95 then return math.max(0.2, math.floor(mi * 10 + 0.5) / 10), 1, 'mi' end
  return math.floor(mi + 0.5), 0, 'mi'
end

-- The languages that write 1.5 with a comma (locales/catalogs.json's; the others use a point).
local COMMA = { cs = true, de = true, fr = true, pl = true, pt = true, ru = true, uk = true }
function M.number(n, decimals, language)
  local s = string.format('%.' .. (decimals or 0) .. 'f', n)
  language = tostring(language or ''):lower()
  if COMMA[language:match('^%a+') or ''] or language == 'es-es' then s = s:gsub('%.', ',') end
  return s
end
function M.distance(m, metric, language)
  local n, d, unit = M.round(m, metric)
  return M.number(n, d, language) .. ' ' .. unit
end

-- A distance as it is said: the key under navigation.say and its count. Whole numbers a driver can picture.
local SAY_M = { 50, 100, 150, 200, 300, 400, 500, 600, 800 }
local SAY_FT = { 100, 200, 300, 500, 800, 1000 }
local function nearest(list, v)
  local best = list[1]
  for _, x in ipairs(list) do if math.abs(x - v) < math.abs(best - v) then best = x end end
  return best
end
function M.spoken(m, metric)
  if metric then
    if m < 900 then return 'metres', nearest(SAY_M, m) end
    return 'kilometres', math.max(1, math.floor(m / 1000 + 0.5))
  end
  if m < 340 then return 'feet', nearest(SAY_FT, m * 3.28084) end
  if m < 600 then return 'quarterMile' end
  if m < 1200 then return 'halfMile' end
  return 'miles', math.max(1, math.floor(m / 1609.344 + 0.5))
end

local METRES = { metres = 1, kilometres = 1000, feet = 0.3048, quarterMile = 402.3, halfMile = 804.7, miles = 1609.344 }
M.SPOKEN_SHARE = 0.15
-- Is the distance as it would be said about right? ("In 2 kilometres" 1.5 km ahead is not.)
function M.spokenFits(m, metric)
  local key, count = M.spoken(m, metric)
  return math.abs((count or 1) * METRES[key] - m) <= M.SPOKEN_SHARE * m
end

------------------------------------------------------------------------------------------
-- when a prompt is due

M.FAR = { { mps = 22, m = 2000, mi = 1609.344 }, { mps = 13, m = 800, mi = 804.672 } }   -- first word, by speed (~80, ~47 km/h)
M.NEAR_S, M.NEAR_M = 13, 150        -- second word: this many s ahead, at least this far
M.NOW_S, M.NOW_M = 4, 35            -- at the turn
M.AGAIN = 0.6                       -- the second word: at this share of the first one's distance, at most

-- mem: what was said for the maneuver ahead ({ key, far, farAt, near, now }: kept by the caller, changed here). key: the
-- maneuver (its index and the route's version). dist m to it at speed m/s. -> 'far', 'near', 'now' or nil. Each is said
-- once; a later one leaves the earlier ones out (a route that starts 100 m before a turn says only "turn right").
function M.due(mem, key, dist, speed, metric)
  if mem.key ~= key then mem.key, mem.far, mem.farAt, mem.near, mem.now = key, nil, nil, nil, nil end
  local nowAt = math.max(M.NOW_M, speed * M.NOW_S)
  if dist <= nowAt then
    if mem.now then return nil end
    mem.far, mem.near, mem.now = true, true, true
    return 'now'
  end
  local nearAt = math.max(M.NEAR_M, speed * M.NEAR_S)
  if dist <= nearAt then
    if mem.near then return nil end
    mem.far = true
    -- (just before "turn right": "in 50 m, turn right" would run into it)
    if dist < nowAt * 1.5 then mem.near = true return nil end
    -- (a little later: at a distance that can be said, and well past the first word: a car that sped up after "in 300
    -- metres" heard it twice)
    if not M.spokenFits(dist, metric) or (mem.farAt and dist > M.AGAIN * mem.farAt) then return nil end
    mem.near = true
    return 'near'
  end
  for _, f in ipairs(M.FAR) do
    if speed >= f.mps then
      local at = metric and f.m or f.mi
      if mem.far then return nil end
      if dist <= at and dist < nearAt * 1.4 then mem.far = true
      elseif dist <= at and M.spokenFits(dist, metric) then       -- (else a little later, at a distance that can be said)
        mem.far, mem.farAt = true, dist
        return 'far'
      end
      return nil
    end
  end
  return nil
end

return M
