-- What the 3D map shows besides its towns and borders, as the 2D map's Layers panel: street names, places, gas stations,
-- EV chargers, aircraft and the other players of a BeamMP session, each with a switch (EarthMap3d.vue's Layers panel says
-- them, setLayers). The stations are the 2D map's (finder.lua, server stationindex.py: the downloaded map cells round the
-- view), asked again as the view moves; the labels' own gas stations and chargers (server maplabels.py, a few surest ones)
-- give way to them once they have come.
local M = {}

M.NAMES = { 'streets', 'places', 'fuel', 'ev', 'air', 'players' }
M.STATION_MIN_Z = 12          -- the 2D map's (mapstations.js ICON_Z)
M.STATION_R_KM = 25           -- the server's farthest (stationindex.R_KM_MAX)
M.PARTIAL_S = 2               -- asked again this long after an answer still missing cells
M.ERROR_S = 10                -- asked again this long after an answer that was an error
M.ANSWER_S = 21               -- a question without an answer this long is asked again
M.ROWS_S = 0.2                -- the other players' places this often

local on = {}
for _, k in ipairs(M.NAMES) do on[k] = true end
local rev = 0                 -- counts what changes the rows (a switch, new stations)
local st = { rows = nil, byId = {}, last = nil, id = nil, again = nil }
local cache = { rows = nil }
local playerZ = { a = nil }     -- by pid: the ground last found under a player, in anchor a's frame

function M.get(name) return on[name] end

function M.set(t)
  if type(t) ~= 'table' then return end
  for _, k in ipairs(M.NAMES) do
    if type(t[k]) == 'boolean' and t[k] ~= on[k] then
      on[k] = t[k]
      rev = rev + 1
      if k == 'fuel' or k == 'ev' then st.last, st.id, st.again = nil, nil, nil end      -- (other kinds: asked again)
    end
  end
end

function M.reset()
  st = { rows = nil, byId = {}, last = nil, id = nil, again = nil }
  cache = { rows = nil }
  playerZ = { a = nil }
  rev = rev + 1
end

local function finder() return rawget(_G, 'beamngEarth_finder') end

-- Pure: a stations answer's items as label rows; old: the rows by id already on the map, kept (they stand on the ground).
function M.stationRows(items, old, nameOf)
  local rows, byId = {}, {}
  for _, i in ipairs(items or {}) do
    local lat, lon = tonumber(i.lat), tonumber(i.lon)
    if lat and lon then
      local kind = i.kind == 'ev' and 'ev' or 'fuel'
      local id = string.format('st:%s:%.5f,%.5f', kind, lat, lon)
      if not byId[id] then
        local r = old and old[id] or { id = id, k = 'poi', e = kind, station = true, lat = lat, lon = lon,
          mz = M.STATION_MIN_Z, xz = 99, r = 69 }
        r.t = (type(i.name) == 'string' and i.name ~= '') and i.name or nameOf(kind)
        byId[id] = r
        rows[#rows + 1] = r
      end
    end
  end
  return rows, byId
end

local function nameOf(kind)
  local i18n = require('beamngEarth/i18n')
  if kind == 'ev' then return i18n.t('navigation.evCharger', nil, 'EV charger') end
  return i18n.t('navigation.fuelStation', nil, 'Gas station')
end

-- Every frame while the map is open: the stations round the view (lat, lon, radius m, zoom), now in s.
function M.update(now, lat, lon, radius, zoom)
  local f = finder()
  if not f or not f.send or not f.take then return end
  if st.id then
    local res = f.take(st.id)
    if res then
      st.id = nil
      st.again = res.error and now + M.ERROR_S or res.partial and now + M.PARTIAL_S or nil
      if not res.error then
        st.rows, st.byId = M.stationRows(res.items, st.byId, nameOf)
        rev = rev + 1
      end
    elseif now - st.last.t > M.ANSWER_S then
      st.id, st.again = nil, now
    end
    return
  end
  if not (on.fuel or on.ev) or zoom < M.STATION_MIN_Z then return end
  local L = st.last
  if L and now - L.t < 0.5 then return end
  local rKm = math.min(M.STATION_R_KM, radius / 1000)
  if L and not (st.again and now >= st.again) and rKm < L.r * 1.5 and rKm > L.r / 3 then
    local dy, dx = (lat - L.lat) * 111.32, (lon - L.lon) * 111.32 * math.cos(math.rad(lat))
    if dx * dx + dy * dy < (L.r / 4) ^ 2 then return end
  end
  local kinds = {}
  if on.fuel then kinds[#kinds + 1] = 'fuel' end
  if on.ev then kinds[#kinds + 1] = 'ev' end
  st.last, st.again = { t = now, lat = lat, lon = lon, r = rKm }, nil
  st.id = f.send(lat, lon, rKm, kinds, 'map')
  if not st.id then st.again = now + M.PARTIAL_S end
end

-- The stations' rows, for map3d to put on the ground (nil: none yet), and a number that changes with them.
function M.stations() return st.rows, rev end

local function others()
  local okB, inMP = pcall(function() return require('beamngEarth/beammp').inSession() end)
  if not okB or not inMP then return nil end
  local ok, list = pcall(function() return require('beamngEarth/mpsession').others() end)
  return ok and type(list) == 'table' and list or nil
end
M._others = others

-- A player's place in the anchor's frame, on the ground as it is drawn (sea level until some was found there: p.h is
-- the way they face, not a height).
local function playerAt(a, p)
  local x, y, z = a:geodeticToEnu(p.lat, p.lon, 0)
  if playerZ.a ~= a then playerZ = { a = a } end
  local b = rawget(_G, 'be')
  local g = b and b:getSurfaceHeightBelow(vec3(x, y, z + 9000))
  if g and g == g and g ~= 0 and g > z - 600 and g < z + 9000 then playerZ[p.pid or p.name] = g end
  return x, y, playerZ[p.pid or p.name] or z
end

-- Pure: is a label row shown with these switches? stationsCame: the finder's stations are there. The labels' own gas
-- stations and chargers are one kind, so they stand in only while both are wanted.
function M.shows(row, sw, stationsCame)
  if row.k == 'street' then return sw.streets end
  if row.k ~= 'poi' or tostring(row.id):sub(1, 4) == 'air:' then return true end
  if row.e == 'fuel' then return sw.fuel and sw.ev and not stationsCame end
  return sw.places
end

-- The rows to draw: base (map3d's labels, the aircraft among them) without what is switched off, the stations and the
-- other players. a: the anchor, now in s. The same table until something changed.
function M.rows(base, a, now)
  local c = cache
  if c.rows and c.base == base and c.rev == rev and c.a == a and now - c.t < M.ROWS_S then return c.rows end
  local out, came = {}, st.rows ~= nil and #st.rows > 0
  for _, r in ipairs(base) do
    if M.shows(r, on, came) then out[#out + 1] = r end
  end
  for _, r in ipairs(st.rows or {}) do
    if r.x and on[r.e] then out[#out + 1] = r end
  end
  if on.players then
    for _, p in ipairs(M._others() or {}) do
      local x, y, z = playerAt(a, p)
      out[#out + 1] = { id = 'mp:' .. tostring(p.pid), k = 'player', t = p.name, x = x, y = y, z = z + 2, mz = -10, xz = 99,
        r = 5, e = '' }
    end
  end
  cache = { rows = out, base = base, rev = rev, a = a, t = now }
  return out
end

return M
