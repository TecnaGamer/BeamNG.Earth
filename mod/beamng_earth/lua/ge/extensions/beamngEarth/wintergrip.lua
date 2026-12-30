-- Winter road details: what a snowy road is like under each wheel, on top of the live grip of winter.lua.
--   1. Grip by tyre. A preset (winter tyres, studs: measured stops, wintergrip/tune.lua) and a multiplier over winter.lua's
--      slots, and a dry road in the cold (pavement <= 3 degC) that is no summer asphalt any more.
--   2. Spots. Drifts blown in from the shoulder, ice in sags, bare tracks on a snowy street, sand on an icy one
--      (wintergrip/patches.lua): a grip of their own for each tyre on them (vehicle extension beamngEarth/wintergrip/spotGrip).
--   3. Wheel ruts: tracks and ridges with their own grip, pull, sound and force feedback, by the snow and the weather.
--   4. All of it drawn on the road where it is (wintergrip/decals.lua, on bridges too: wintergrip/bridges.lua), even snow on
--      the snowy decks (snowdeck.lua), cleared roads dark on the stand-in photo (asphalt.lua), and the spot ahead in the
--      status bar.
-- Built into BeamNG.Earth (extension beamngEarth_wintergrip; it was the add-on Winter Road Grip): OFF by default, the settings
-- page's winterGrip (settings.lua M.APPLY). Off, it is not loaded. Without Winter (or on a road without snow, ice or cold) it
-- draws and changes nothing. Switched off, all it changed is put back.
--
-- The window: Ctrl+Alt+G (Options > Controls > Gameplay), or extensions.beamngEarth_wintergrip.toggleWindow() in the console.
-- Its own settings: settings/winterRoadGrip.json in the user folder (the add-on's file: its players keep theirs).
local M = {}

local tune = require('beamngEarth/wintergrip/tune')
local patches = require('beamngEarth/wintergrip/patches')
local decals = require('beamngEarth/wintergrip/decals')
local snowdeck = require('beamngEarth/wintergrip/snowdeck')
local asphalt = require('beamngEarth/wintergrip/asphalt')
local city = require('beamngEarth/wintergrip/city')
local bridges = require('beamngEarth/wintergrip/bridges')
local im = ui_imgui

local SETTINGS_FILE = 'settings/winterRoadGrip.json'
-- The sliders' 100 %: this much of the presets' grip and of the grooves' own depth. A settings file without `scale`
-- has the pull on the old scale (100 % = the depth itself), converted as it is read. The grip: scale 3's 100 % is the
-- real road (tune.lua), scale 2's was 60 % of higher tables: an older file's multiplier means nothing on them, back to 100.
M.GRIP_BASE = 100            -- %
M.PULL_BASE = 200            -- %
M.SCALE = 3
M.DEFAULTS = {
  scale = M.SCALE,
  preset = 'winter', multPct = 100, coldDry = true, coldLossPct = 100, coldSnow = true,
  spots = true, densityPct = 100, visuals = true, ruts = true, rutByType = true, rutGrip = true, rutPullPct = 100, rutFeelPct = 100, weatherRuts = true, rutSound = true, evenSnow = true, clearAsphalt = true, cityRoads = true, bridges = true, traffic = false, hud = true, test = false, bucketH = 6,
}
M.SAVED = { 'scale', 'preset', 'multPct', 'coldDry', 'coldLossPct', 'coldSnow', 'spots', 'densityPct', 'visuals', 'ruts', 'rutByType', 'rutGrip', 'rutPullPct', 'rutFeelPct', 'weatherRuts', 'rutSound', 'evenSnow', 'clearAsphalt', 'cityRoads', 'bridges', 'traffic', 'hud', 'test',
  'bucketH' }
M.DECK_S = 3                 -- s: Earth's deck materials checked (evenSnow)
M.BRIDGES_S = 2              -- s: new bridge decks looked for (bridges.lua)
M.RUT_COVER = 0.3            -- Earth's deck snow cover from which a street gets ruts
M.RADIUS = 250               -- m: spots round the player
M.RUT_RADIUS = 480           -- m: ruts drawn round the player (past decals' fade, 420 m: a new one shows ~1.4 s late)
M.REBUILD_M = 30             -- rebuilt when the player moved this far ...
M.REBUILD_S = 3              -- ... or this long passed
M.RESEND_S = 5               -- the vehicles' list sent again this often (a reloaded car)
M.AHEAD_M = 120              -- the status bar names a spot this far ahead
M.TICK_S = 0.5

local st = {}
local timer, clock = 0, 0
local deckAt = -1e9
local bridgesAt = -1e9
local lastBuild = { x = nil, y = nil, at = -1e9, cat = nil, bucket = nil, dirty = true }
local spots = {}             -- the current spots (patches.build + grip factors)
local info = { cond = nil, tc = nil, cat = nil, base = nil, earth = false, ahead = nil, aheadD = nil, rut = nil, rutFill = 0 }
local sent = {}              -- vehicle id -> { sig, at }
local sig = ''               -- the current list's signature
local cmd = nil              -- the current list's vehicle command
local win, ptr = nil, nil
local enabled = true         -- (loaded only while the setting is on: settings.lua)
local offAsked = false
local addonSaid = false
local hudText = ''
local sbOrig, sbMine, sbHooked = nil, nil, nil

------------------------------------------------------------------------------------------------------------------------
-- settings

local function merge(saved)
  local out = {}
  for k, v in pairs(M.DEFAULTS) do out[k] = v end
  if type(saved) == 'table' then
    for _, k in ipairs(M.SAVED) do
      if saved[k] ~= nil and type(saved[k]) == type(M.DEFAULTS[k]) then out[k] = saved[k] end
    end
  end
  if type(saved) == 'table' and saved.scale ~= M.SCALE then
    out.multPct = M.DEFAULTS.multPct
    if saved.scale ~= 2 and type(saved.rutPullPct) == 'number' then out.rutPullPct = saved.rutPullPct * 100 / M.PULL_BASE + 0.5 end
  end
  out.scale = M.SCALE
  if out.preset ~= 'earth' and not tune.PRESETS[out.preset] then out.preset = M.DEFAULTS.preset end
  out.multPct = math.max(60, math.min(250, math.floor(out.multPct)))
  out.densityPct = math.max(0, math.min(300, math.floor(out.densityPct)))
  out.coldLossPct = math.max(0, math.min(250, math.floor(out.coldLossPct)))
  out.rutPullPct = math.max(0, math.min(150, math.floor(out.rutPullPct)))
  out.rutFeelPct = math.max(-300, math.min(300, math.floor(out.rutFeelPct)))
  out.bucketH = math.max(1, math.min(48, math.floor(out.bucketH)))
  return out
end
M._merge = merge

-- Pure: what the sliders' values (%) multiply the presets' grip and the grooves' depth by.
function M.gripMult(pct) return pct * M.GRIP_BASE / 10000 end
function M.pullMult(pct) return pct * M.PULL_BASE / 10000 end

local function loadSettings()
  local ok, saved = pcall(jsonReadFile, SETTINGS_FILE)
  st = merge(ok and saved or nil)
end

local function saveSettings()
  local out = {}
  for _, k in ipairs(M.SAVED) do out[k] = st[k] end
  pcall(jsonWriteFile, SETTINGS_FILE, out, true)
end

------------------------------------------------------------------------------------------------------------------------
-- the player, the frame

local function playerVehicle()
  local id = be and be.getPlayerVehicleID and be:getPlayerVehicleID(0) or -1
  return id and id >= 0 and getObjectByID(id) or nil, id
end

-- Stable metres from the game's coordinates and back (patches.lua's seed grid), linear round (px, py): BeamNG.Earth's
-- geodesy through its API; elsewhere the game's own coordinates.
local function frameAt(px, py)
  local api = rawget(_G, 'beamngEarth_api')
  if not (api and api.toGeo and api.toGame) then return nil, nil end
  local ok, lat, lon = pcall(api.toGeo, px, py, 0)
  if not ok or not lat or not lon then return nil, nil end
  local mlat = 110574
  local mlon = 111320 * math.cos(math.rad(math.floor(lat + 0.5)))     -- (fixed per degree: the grid stays put)
  local D = 100
  local g0x, g0y = api.toGame(lat, lon, 0)
  local gex, gey = api.toGame(lat, lon + D / mlon, 0)
  local gnx, gny = api.toGame(lat + D / mlat, lon, 0)
  if not (g0x and gex and gnx) then return nil, nil end
  local ex, ey = (gex - g0x) / D, (gey - g0y) / D      -- game metres per metric metre east
  local nx, ny = (gnx - g0x) / D, (gny - g0y) / D      -- ... north
  local det = ex * ny - nx * ey
  if math.abs(det) < 1e-6 then return nil, nil end
  local Xp, Yp = lon * mlon, lat * mlat
  local function toM(x, y)
    local dx, dy = x - g0x, y - g0y
    return Xp + (dx * ny - dy * nx) / det, Yp + (ex * dy - ey * dx) / det
  end
  local function fromM(X, Y)
    local a, b = X - Xp, Y - Yp
    return g0x + ex * a + nx * b, g0y + ey * a + ny * b
  end
  return toM, fromM
end

------------------------------------------------------------------------------------------------------------------------
-- the spots' grip

local function winterModule() return package.loaded['beamngEarth/winter'] end

-- The { static, sliding } of a slot at pavement temperature tc: Earth's (as this add-on set it), else the preset's; with
-- the frost gain the road itself has (without it a rut or a spot at -35 C was as slippery as at 0: half the road's grip).
local function pairOf(name, W, tc)
  local s = W and W.SLOTS and W.SLOTS[name]
  if type(s) == 'table' then return tune.inFrost(s[1], s[2], name, tc) end
  local p = tune.PRESETS[st.preset] or tune.PRESETS.winter
  local q = p.slots[name]
  return tune.inFrost(q[1], q[2], name, tc)
end

-- Pure-ish: the grip { static, sliding } a spot kind stands for, on a road of category cat at
-- pavement temperature tc.
function M.kindGrip(kind, cat, W, tc)
  if kind == 'drift' then return pairOf(cat == 'snow' and 'loose' or 'dusting', W, tc) end
  if kind == 'ice' then return pairOf('black_ice', W, tc) end
  if kind == 'slush' then return pairOf('slush', W, tc) end
  -- (worn through to the asphalt: wet; in hard frost nothing is wet, there is frost on it)
  if kind == 'bare' then return pairOf(tc and tc <= M.BARE_FROST_C and 'frost' or 'salt_wet', W, tc) end
  if kind == 'sand' then
    local g = W and W.GRIT
    if type(g) == 'table' then
      local s, l = pairOf('black_ice', W, tc)
      return math.max(g[1], s), math.max(g[2], l)      -- (never under the ice it lies on: in hard frost that grips too)
    end
    local p = tune.PRESETS[st.preset] or tune.PRESETS.winter
    return p.grit[1], p.grit[2]
  end
  return nil
end

-- Pure: the tyre factors of a spot of grip (ts, tl) on a road of grip (bs, bl).
function M.factors(ts, tl, bs, bl)
  local function c(x) return math.max(0.15, math.min(2.5, x)) end
  return c(ts / math.max(0.05, bs)), c(tl / math.max(0.05, bl))
end

local KIND_TEXT = { drift = 'snow drift', ice = 'ice', slush = 'slush', bare = 'bare tracks', sand = 'sand' }

-- Pure-ish: what one street class's road is: { cat, bs, bl, cond, tc, row, cover, rut } (cat nil: no spots there;
-- cover: Earth's deck snow cover 0..1; rut: the ruts' look, 'snow' / 'slush' / 'clear' / nil: snow or slush under the
-- tyres or Earth drawing the deck snowy; a cleared road with snow on the land round it). Test mode
-- without Earth's winter: main roads cleared, the smaller streets snowy (spots and ruts to look at).
local function classRoad(W, cls)
  local row, state = nil, nil
  if W then row, state = tune.currentRow(W, cls) end
  local cond = type(row) == 'table' and row[1] or nil
  local tc = type(row) == 'table' and tonumber(row[3]) or nil
  local ground = type(state) == 'table' and state.ground or nil
  local snowy = type(ground) == 'table' and (tonumber(ground[2]) or 0) >= 1
  local winterish = (tc ~= nil and tc <= tune.COLD_C) or snowy
  local cat = patches.category(cond, winterish)
  local bs, bl = tune.DRY[1], tune.DRY[2]
  if W and row then bs, bl = tune.valuesOf(W, row) end
  if not cat and st.test then
    cat = (cls or 2) <= 2 and 'clear' or 'snow'
    if cat == 'snow' then bs, bl = pairOf('packed', W) end
  end
  local look = type(state) == 'table' and type(state.look) == 'table' and state.look or nil
  local cover = cls and look and type(look.deck) == 'table' and tonumber(look.deck[cls + 1]) or 0
  if type(row) == 'table' and row.city and cond == 'salt_wet' then cover = 0 end      -- (Earth's look is still its ice's)
  local rut = nil
  if cat == 'slush' then rut = 'slush'
  elseif cat == 'snow' or cover >= M.RUT_COVER then rut = 'snow'
  elseif cat and snowy then rut = 'clear' end      -- (a cleared road in a snowy land: Earth's photo of it is white)
  return { cat = cat, bs = bs, bl = bl, cond = cond, tc = tc, row = row, cover = cover, rut = rut, snowy = snowy }
end

-- Pure: the street class (0..4) of an edge (Earth's own classOf: drivability, posted speed; without it the same rule).
function M.edgeClass(e, W)
  local d, posted = e[11], e[12]
  if W and W.classOf then return W.classOf(d, posted) end
  d = tonumber(d)
  if not d then return 2 end
  if d >= 1.0 then return (tonumber(posted) or 0) >= 24.5 and 0 or 1 end
  if d >= 0.85 then return 2 end
  if d >= 0.5 then return 3 end
  return 4
end

-- The roads now: every class's (classes[0..4]), the one under the car (info). Returns classes and a signature of
-- their categories (a change rebuilds the spots).
local function readRoads(W)
  info.earth = W ~= nil and tune.attached() == W
  local wx = st.weatherRuts and M.weatherNow() or nil
  local function ruts(road)
    if st.weatherRuts then
      road.rut, road.rutDepth, road.rutFill, road.rutFrozen, road.rutGlazed = M.rutWeather(road.rut, road.row, wx)
    else
      road.rutDepth, road.rutFill, road.rutFrozen = M.RUT_DEPTH[road.rut or ''] or 0, 0, false
    end
  end
  local classes, sigs = {}, {}
  for c = 0, 4 do
    classes[c] = classRoad(W, c)
    ruts(classes[c])
    sigs[#sigs + 1] = tostring(classes[c].cat) .. tostring(classes[c].rut) .. string.format('%.2f', classes[c].bs)
      .. string.format(':%.3f:%s', classes[c].rutDepth, tostring(classes[c].rutFrozen))
  end
  local car = classRoad(W, nil)
  ruts(car)
  info.rut = car.rut and { look = car.rut, depth = car.rutDepth, fill = car.rutFill, frozen = car.rutFrozen } or nil
  info.rutFill = st.weatherRuts and wx and M.rutWeatherFill(wx) or 0
  info.cond, info.tc, info.cat, info.base = car.cond, car.tc, car.cat, { car.bs, car.bl }
  info.coldDry = st.coldDry and st.preset ~= 'earth' and tune.isColdDry(car.row)
  info.bridgeSnow = bridges.snowCover(car.cover, car.rut)
  info.clear = car.snowy and asphalt.CLEAR[car.cat or ''] and car.cover < M.RUT_COVER or false
  return classes, table.concat(sigs, ',')
end

-- The ruts' grip: in a track (the tyres' path) and on the ridge between and beside the tracks, by the ruts' look:
--   clear  a cleared road under a snowy land: the tracks bare (the road's own grip), the ridge a dusting of snow
--   slush  the tracks wet asphalt worn through, the ridge the slush (the road's own)
--   snow   the tracks packed (the road's own), the ridge loose snow
-- (slot names: Earth's SLOTS; nil: the road's own grip)
M.RUT_GRIP = {
  clear = { ridge = 'dusting', ridgeMax = 1 },
  slush = { track = 'wet' },
  snow = { ridge = 'loose' },
}

-- Pure-ish: a rut's factors (track static, sliding, ridge static, sliding) on a road of grip (bs, bl) at pavement
-- temperature tc; glazed (freezing rain): a snowy road's tracks under ice.
function M.rutFactors(look, bs, bl, W, glazed, tc)
  local g = M.RUT_GRIP[look]
  if not g then return 1, 1, 1, 1 end
  if glazed and look == 'snow' then g = { track = 'packed_icy', trackMax = 1, ridge = g.ridge } end
  local function f(slot, cap)
    if not slot then return 1, 1 end
    local s, l = pairOf(slot, W, tc)
    local fs, fl = M.factors(s, l, bs, bl)
    if cap then fs, fl = math.min(cap, fs), math.min(cap, fl) end
    return fs, fl
  end
  local ts, tl = f(g.track, g.trackMax)
  local rs, rl = f(g.ridge, g.ridgeMax)
  return ts, tl, rs, rl
end

-- The grooves' depth (m) by look, times the 'rut pull' setting: compacted snow on a cleared road is shallow.
M.RUT_DEPTH = { clear = 0.02, slush = 0.04, snow = 0.05 }
-- How strong the ruts are by the road (the 'rutByType' setting): of their depth, and under 1 of their grip and sound too;
-- 0: none at all, not drawn either. By the plow class (0 motorways and trunks, 1 primary / secondary, 2 tertiary, 3 residential, 4 service):
-- a cleared main road has no snow left to be rutted, a yard's is trodden flat. A road under snow or slush, a motorway too,
-- has them whole until it is cleared.
M.RUT_CLASS = {
  clear = { [0] = 0, [1] = 0, [2] = 1 / 3, [3] = 1 / 3, [4] = 1 / 3 },
  snow = { [0] = 1, [1] = 1, [2] = 1, [3] = 1, [4] = 0.5 },
}
M.RUT_ROUGH = { clear = 1, snow = 1.3 }      -- a road mapped as rough

-- Pure: the strength of the ruts of look on a road of class cls.
function M.rutStrength(look, cls, rough)
  local l = look == 'clear' and 'clear' or 'snow'
  if rough then return M.RUT_ROUGH[l] end
  return M.RUT_CLASS[l][cls or 2] or 1
end

M.RUT_SEND_M = 150           -- m: ruts sent to the cars (their grip)
-- The ridge's sound by look (the 'rutSound' setting): the game's loose-roll texture (snow 0.375, mud 0.225: slush),
-- its volume (a cleared road's ridge: a dusting)
M.RUT_SOUND = { snow = { 0.375, 1.0 }, clear = { 0.375, 0.5 }, slush = { 0.225, 0.8 } }

-- The ruts by the weather (the 'weatherRuts' setting):
--   depth   from the snow on the road (Earth's road row: its depthMm): a groove is at most the layer it is pressed in,
--           RUT_DEPTH_K of it plus a centimetre, within RUT_DEPTH_MIN..MAX (the pull: the walls' slope, from the depth)
--   thaw    above THAW_C, or rain while not freezing: a snowy road's ruts turn to slush, softer and deeper
--   frozen  at FROZEN_C or below, or freezing rain: hard ruts. Their grip is the road's own (Earth's row says packed or
--           icy by itself; until 2026-12-22 every track was ice in the frost: half the grip the traffic planned with)
--   glazed  freezing rain: a snowy road's tracks under ice (rutFactors)
--   fill    falling snow fills the grooves: shallower by FILL_PER_CMH a cm/h up to FILL_MAX, the decals paler
M.RUT_DEPTH_K = 0.8
M.RUT_DEPTH_MIN = 0.015
M.RUT_DEPTH_MAX = 0.10
M.THAW_C = 0.5
M.FREEZING_RAIN_C = -1
M.FROZEN_C = -10
M.BARE_FROST_C = -10
M.SLUSH_DEEPER = 1.2
M.FILL_PER_CMH = 0.3
M.FILL_MAX = 0.6
M.FILL_STEP = 0.2            -- (fill quantised: the decals' materials are written on a change only)

-- The weather now: Earth's shown message (the real one with its weather off): { snow cm/h, rain mm/h, tempC }; nil
-- without Earth's weather.
function M.weatherNow()
  local wx = package.loaded['beamngEarth/weather']
  if type(wx) ~= 'table' or type(wx.current) ~= 'function' then return nil end
  local ok, m = pcall(wx.current)
  if not ok or type(m) ~= 'table' then return nil end
  return { snow = tonumber(m.snowCmH) or 0, rain = tonumber(m.rainMmH) or 0, tempC = tonumber(m.tempC) }
end

-- Pure: the snow in the grooves (0..FILL_MAX, in steps of FILL_STEP) by the weather wx.
function M.rutWeatherFill(wx)
  local f = math.min(M.FILL_MAX, math.max(0, (wx and wx.snow or 0) * M.FILL_PER_CMH))
  return math.floor(f / M.FILL_STEP + 0.5) * M.FILL_STEP
end

-- Pure: a road's ruts by the weather: look (classRoad's), its row { cond, depthMm, tempC, ... }, the weather wx (nil:
-- none known) -> look, depth (m), fill, frozen,
-- glazed.
function M.rutWeather(look, row, wx)
  if not look then return nil, 0, 0, false end
  local depth = M.RUT_DEPTH[look] or 0
  local mm = type(row) == 'table' and tonumber(row[2]) or nil
  if look ~= 'clear' and mm and mm > 0 then
    depth = math.max(M.RUT_DEPTH_MIN, math.min(M.RUT_DEPTH_MAX, 0.01 + M.RUT_DEPTH_K * mm / 1000))
  end
  local t = wx and wx.tempC or (type(row) == 'table' and tonumber(row[3]) or nil)
  local rain = wx and wx.rain or 0
  local frozen, glazed = false, false
  if look == 'snow' and ((t and t >= M.THAW_C) or (rain > 0 and (not t or t > M.FREEZING_RAIN_C))) then
    look, depth = 'slush', depth * M.SLUSH_DEEPER
  elseif look ~= 'slush' and t and (t <= M.FROZEN_C or (rain > 0 and t <= M.FREEZING_RAIN_C)) then
    frozen, glazed = true, rain > 0
  end
  local fill = look == 'slush' and 0 or M.rutWeatherFill(wx)
  depth = math.max(0, depth * (1 - fill))
  return look, math.floor(depth / 0.005 + 0.5) * 0.005, fill, frozen, glazed
end

local function vehicleCommand(list, ruts)
  local parts = {}
  for _, s in ipairs(list) do
    parts[#parts + 1] = string.format('%.2f,%.2f,%.2f,%.4f,%.4f,%.2f,%.2f,%.3f,%.3f', s.x, s.y, s.z, s.ux, s.uy, s.hl,
      s.hw, s.fs, s.fl)
  end
  local rparts = {}
  for _, r in ipairs(ruts or {}) do
    if r.fs and r.d2 <= M.RUT_SEND_M * M.RUT_SEND_M then
      local snd = st.rutSound and M.RUT_SOUND[r.cat] or nil
      for _, p in ipairs(patches.pieces(r)) do
        local len = math.max(0.01, p.len)
        rparts[#rparts + 1] = string.format('%.2f,%.2f,%.2f,%.4f,%.4f,%.2f,%.4f,%.2f,%d,%.3f,%.3f,%.3f,%.3f,%.4f,%.3f,%.2f,%.1f,%.1f',
          p.ax, p.ay, p.az, (p.bx - p.ax) / len, (p.by - p.ay) / len, len, (p.bz - p.az) / len, r.hw, r.lanes, r.fs, r.fl,
          r.rfs, r.rfl, r.depth or 0, snd and snd[1] or 0, snd and snd[2] * math.min(1, r.k or 1) or 0, p.s0, p.s1)
      end
    end
  end
  return "if not beamngEarth_wintergrip_spotGrip then extensions.load('beamngEarth_wintergrip_spotGrip') end "
    .. 'if beamngEarth_wintergrip_spotGrip then beamngEarth_wintergrip_spotGrip.set({' .. table.concat(parts, ',') .. '},{'
    .. table.concat(rparts, ',') .. '},' .. string.format('%.2f', st.rutFeelPct / 100) .. ') end'
end

-- The ruts drawn reach far (RUT_RADIUS): found again only every RUT_REBUILD_M, or when a class's look changes (a
-- search that far is ~2 ms; the spots and the ruts sent to the cars come from the near edges every rebuild).
M.RUT_REBUILD_M = 120
M.RUT_REBUILD_S = 10         -- ... and this often (roads Earth streams in meanwhile)
local rutCache = { x = nil, y = nil, sig = nil, at = 0, list = {} }

M.DECK_M = 0.6               -- m: a road this far over the ground (a bridge's deck) gets its ruts laid over objects

-- Is a rut's road over the ground (a bridge): through one of Earth's bridge decks (a low one too, its deck a few
-- decimetres over the ground under it), or its graph height over the terrain's at a few points within the block.
function M.onDeck(r)
  if bridges.segmentOn(bridges.boxes(), r.ax, r.ay, r.az or 0, r.bx, r.by, r.bz or r.az or 0) then return true end
  local ct = rawget(_G, 'core_terrain')
  if not (ct and ct.getTerrainHeight and ct.getTerrain) then return false end
  local tb = ct.getTerrain()
  if not tb then return false end
  local b = tb:getWorldBox()
  for _, t in ipairs({ 0.1, 0.5, 0.9 }) do
    local x, y = r.ax + (r.bx - r.ax) * t, r.ay + (r.by - r.ay) * t
    if x > b.minExtents.x and x < b.maxExtents.x and y > b.minExtents.y and y < b.maxExtents.y then
      local z = r.az + (r.bz - r.az) * t
      local th = ct.getTerrainHeight(vec3(x, y, z))
      if th and z - th > M.DECK_M then return true end
    end
  end
  return false
end

-- The ruts' strength of an edge for patches.ruts (nil: the same on every road).
local function strengthOf(W)
  if not st.rutByType then return nil end
  return function(e, look) return M.rutStrength(look, M.edgeClass(e, W), e[14]) end
end

local function rutsDrawn(mp, px, py, classes, W)
  local sig = tostring(st.rutByType)
  for c = 0, 4 do sig = sig .. tostring(classes[c] and classes[c].rut) .. ',' end
  local c = rutCache
  if c.x and c.sig == sig and clock - c.at < M.RUT_REBUILD_S and (px - c.x) ^ 2 + (py - c.y) ^ 2 < M.RUT_REBUILD_M ^ 2 then
    return c.list
  end
  local edges = patches.edgesNear(mp and mp.nodes, px, py, M.RUT_RADIUS + 30)
  c.list = patches.ruts({ edges = edges, px = px, py = py, radius = M.RUT_RADIUS,
    strength = strengthOf(W), drawn = true,
    category = function(e) return classes[M.edgeClass(e, W) or 2].rut end })
  for _, r in ipairs(c.list) do
    if M.onDeck(r) then r.deck = true; r.key = r.key .. ':deck' end
    r.under = decals.bedOf(r, M.edgeClass(edges[r.edge], W))
  end
  c.x, c.y, c.sig, c.at = px, py, sig, clock
  return c.list
end

-- Pure: the spots without the ice ones on a treated city's cleared streets.
function M.cityspots(list)
  local out = {}
  for _, s in ipairs(list) do
    if s.kind ~= 'ice' or s.cat == 'snow' then out[#out + 1] = s end
  end
  return out
end

local function rebuild(px, py, classes, W)
  local list, ruts = {}, {}
  local mp = map and map.getMap and map.getMap()
  local edges = patches.edgesNear(mp and mp.nodes, px, py, M.RADIUS + 30)
  local clsOf = {}
  for i, e in ipairs(edges) do clsOf[e] = M.edgeClass(e, W) end
  local function catOf(e) return classes[clsOf[e] or 2].cat end
  if st.spots and st.densityPct > 0 then
    local toM, fromM = frameAt(px, py)
    list = patches.build({ edges = edges, px = px, py = py, radius = M.RADIUS, toMetric = toM, fromMetric = fromM,
      category = catOf, density = st.densityPct / 100, bucket = math.floor(os.time() / (st.bucketH * 3600)) })
    if info.city then list = M.cityspots(list) end
    for _, s in ipairs(list) do
      local road = classes[clsOf[edges[s.edge]] or 2]
      local ts, tl = M.kindGrip(s.kind, s.cat, W, road.tc)
      s.fs, s.fl = M.factors(ts or road.bs, tl or road.bl, road.bs, road.bl)
      s.key = s.key .. ':' .. string.format('%.2f', s.fs)
      if M.onDeck({ ax = s.x - s.ux * s.hl, ay = s.y - s.uy * s.hl, az = s.z, bx = s.x + s.ux * s.hl, by = s.y + s.uy * s.hl, bz = s.z }) then
        s.deck = true; s.key = s.key .. ':deck'
      end
    end
  end
  local drawRuts = {}
  if st.ruts then
    ruts = patches.ruts({ edges = edges, px = px, py = py, radius = M.RUT_SEND_M,
      strength = strengthOf(W),
      category = function(e) return classes[clsOf[e] or 2].rut end })
    if st.visuals then drawRuts = rutsDrawn(mp, px, py, classes, W) end
  end
  -- the road the car is on: its ruts' strength (the window)
  local onD
  info.rutK = nil
  for _, e in ipairs(edges) do
    local t = math.max(0, math.min(e[7], (px - e[1]) * e[8] + (py - e[2]) * e[9]))
    local d = math.sqrt((e[1] + e[8] * t - px) ^ 2 + (e[2] + e[9] * t - py) ^ 2)
    if d <= e[10] + 1 and (not onD or d < onD) then
      local look = classes[clsOf[e] or 2].rut
      onD, info.rutK = d, look and (st.rutByType and M.rutStrength(look, clsOf[e], e[14]) or 1) or nil
    end
  end
  local gripRuts = {}
  for _, r in ipairs(ruts) do
    local road = classes[clsOf[edges[r.edge]] or 2]
    if st.rutGrip then
      r.fs, r.fl, r.rfs, r.rfl = M.rutFactors(r.cat, road.bs, road.bl, W, road.rutGlazed, road.tc)
      local k = math.min(1, r.k or 1)
      r.fs, r.fl, r.rfs, r.rfl = 1 + (r.fs - 1) * k, 1 + (r.fl - 1) * k, 1 + (r.rfs - 1) * k, 1 + (r.rfl - 1) * k
    else
      r.fs, r.fl, r.rfs, r.rfl = 1, 1, 1, 1
    end
    r.depth = (road.rut == r.cat and road.rutDepth or M.RUT_DEPTH[r.cat] or 0) * M.pullMult(st.rutPullPct) * (r.k or 1)
    if r.fs ~= 1 or r.fl ~= 1 or r.rfs ~= 1 or r.rfl ~= 1 or r.depth > 0 or (st.rutSound and M.RUT_SOUND[r.cat]) then gripRuts[#gripRuts + 1] = r end
  end
  spots = list
  local keys = {}
  for _, s in ipairs(list) do keys[#keys + 1] = s.key end
  for _, r in ipairs(gripRuts) do
    keys[#keys + 1] = r.key .. string.format(':%d:%.2f:%.2f:%.3f:%s', r.fade or 0, r.fs, r.rfs, r.depth, tostring(st.rutSound))
  end
  if #gripRuts > 0 then keys[#keys + 1] = tostring(st.rutFeelPct) end
  sig = table.concat(keys, ';')
  cmd = (#list > 0 or #gripRuts > 0) and vehicleCommand(list, gripRuts) or nil
  local draw = {}
  if st.visuals then
    for _, s in ipairs(list) do draw[#draw + 1] = s end
    for _, r in ipairs(drawRuts) do
      if r.under then draw[#draw + 1] = r.under end      -- (made with its rut, not after all of them)
      draw[#draw + 1] = r
    end
  end
  M._ruts = drawRuts
  decals.set(draw)
end

-- Which vehicles get the spots: the player's car; with 'traffic' every own car within the radius. BeamMP's isOwn is
-- asked only in a BeamMP session (outside one, with the BeamMP mod installed, it says no to every car, the player's too).
local function ownVehicle(id, pid)
  if id == pid then return true end
  local net = rawget(_G, 'MPCoreNetwork')
  local inSession = false
  if type(net) == 'table' and type(net.isMPSession) == 'function' then
    local ok, v = pcall(net.isMPSession)
    inSession = ok and v == true
  end
  local mp = rawget(_G, 'MPVehicleGE')
  if inSession and type(mp) == 'table' and type(mp.isOwn) == 'function' then
    local ok, v = pcall(mp.isOwn, id)
    return ok and v == true
  end
  return true
end

local function sendVehicles(px, py)
  local _, pid = playerVehicle()
  local seen = {}
  local all = rawget(_G, 'getAllVehicles')
  for _, veh in ipairs(type(all) == 'function' and (all() or {}) or {}) do
    local ok, id = pcall(veh.getID, veh)
    if ok and id then
      local want = false
      if cmd and ownVehicle(id, pid) then
        if id == pid then want = true
        elseif st.traffic and px then
          local p = veh:getPosition()
          want = (p.x - px) ^ 2 + (p.y - py) ^ 2 < M.RADIUS * M.RADIUS
        end
      end
      local s = sent[id]
      seen[id] = true
      if want then
        if not s or s.sig ~= sig or clock - s.at >= M.RESEND_S then
          pcall(veh.queueLuaCommand, veh, cmd)
          sent[id] = { sig = sig, at = clock }
        end
      elseif s then
        pcall(veh.queueLuaCommand, veh, 'if beamngEarth_wintergrip_spotGrip then beamngEarth_wintergrip_spotGrip.set({}) end')
        sent[id] = nil
      end
    end
  end
  for id in pairs(sent) do if not seen[id] then sent[id] = nil end end     -- (cars that are gone)
end

local function clearSpots(levelGone)
  spots, sig, cmd = {}, '', nil
  decals.clear(levelGone)
  if not levelGone then pcall(sendVehicles, nil, nil) end
  sent = levelGone and {} or sent
  lastBuild.dirty = true
  rutCache.x = nil
  info.ahead, info.aheadD = nil, nil
end

------------------------------------------------------------------------------------------------------------------------
-- Earth's status bar: our part after its road condition

local function statusbar() return package.loaded['beamngEarth/statusbar'] end

local function hookStatusbar(on)
  local sb = statusbar()
  if not sb then return end
  if on then
    if not sbMine then
      sbMine = function()
        local base = ''
        if sbOrig then
          local ok, s = pcall(sbOrig)
          base = ok and type(s) == 'string' and s or ''
        end
        if hudText == '' then return base end
        if base == '' then return hudText end
        return base .. '  |  ' .. hudText
      end
    end
    if sb.extra ~= sbMine then sbOrig, sb.extra = sb.extra, sbMine end
    sbHooked = sb
  elseif sbHooked then
    if sbHooked.extra == sbMine then sbHooked.extra = sbOrig end
    sbOrig, sbHooked = nil, nil
  end
end

local function composeHud()
  local parts = {}
  if info.coldDry then parts[#parts + 1] = 'Cold road' end
  if info.ahead then
    parts[#parts + 1] = string.format('ahead: %s %d m', KIND_TEXT[info.ahead.kind] or info.ahead.kind,
      math.floor(info.aheadD / 5 + 0.5) * 5)
  end
  return table.concat(parts, ', ')
end

------------------------------------------------------------------------------------------------------------------------
-- the tick

-- The add-on this came from, installed and on: it does all of this already, so nothing is done here (twice the pull, two
-- sets of decals); said once.
local function addonOn()
  local a = rawget(_G, 'winterRoadGrip')
  if type(a) ~= 'table' then return false end
  if not addonSaid then
    addonSaid = true
    log('W', 'winterGrip', 'the add-on Winter Road Grip is on: the built-in one waits for it to be switched off')
  end
  return true
end

local function tick()
  local W = winterModule()
  local on = enabled and not addonOn()
  if on then
    if W then tune.attach(W) end
    tune.setBridges(st.bridges)
    tune.setColdSnow(st.coldSnow)
    tune.configure(st.preset, M.gripMult(st.multPct), st.coldDry, nil, false, st.coldLossPct)
  else
    tune.detach()
  end
  if on and st.evenSnow then
    if clock - deckAt >= M.DECK_S then deckAt = clock pcall(snowdeck.apply) end
  elseif snowdeck.active() then
    pcall(snowdeck.restore)
  end
  local veh = playerVehicle()
  if not on or not veh then
    if sig ~= '' or decals.count() > 0 then clearSpots(false) end
    if bridges.active() then pcall(bridges.restore) end
    pcall(asphalt.restore)
    hudText = ''
    hookStatusbar(false)
    return
  end
  local p = veh:getPosition()
  info.city = st.cityRoads and city.update(p.x, p.y, clock) or nil
  tune.setCity(info.city)
  local classes, catSig = readRoads(W)
  catSig = catSig .. tostring(info.city ~= nil)
  if st.clearAsphalt then pcall(asphalt.set, info.clear) else pcall(asphalt.restore) end
  local bucket = math.floor(os.time() / (st.bucketH * 3600))
  local moved = not lastBuild.x or (p.x - lastBuild.x) ^ 2 + (p.y - lastBuild.y) ^ 2 > M.REBUILD_M ^ 2
  if lastBuild.dirty or moved or catSig ~= lastBuild.cat or bucket ~= lastBuild.bucket
      or clock - lastBuild.at >= M.REBUILD_S then
    local ok, err = pcall(rebuild, p.x, p.y, classes, W)
    if not ok and log then log('E', 'winterGrip', 'spots: ' .. tostring(err)) end
    lastBuild.x, lastBuild.y, lastBuild.at, lastBuild.cat, lastBuild.bucket, lastBuild.dirty =
      p.x, p.y, clock, catSig, bucket, false
  end
  pcall(sendVehicles, p.x, p.y)
  -- Earth's bridges take the decals (also while nothing is drawn yet: ready when it snows)
  if st.visuals and clock - bridgesAt >= M.BRIDGES_S then
    bridgesAt = clock
    local okB, boxes = pcall(bridges.find)
    for _, b in ipairs(okB and boxes or {}) do decals.relay(b) end
    if okB and #boxes > 0 then lastBuild.dirty, rutCache.at = true, -1e9 end   -- (what is on a deck: found again)
    pcall(bridges.setSnow, st.bridges and info.bridgeSnow or 0)
  elseif not st.visuals and bridges.active() then
    pcall(bridges.restore)
  end
  if st.visuals then pcall(decals.setFill, info.rutFill) end
  -- the spot ahead (the car's motion, else its facing)
  local v = veh:getVelocity()
  local sp = math.sqrt(v.x * v.x + v.y * v.y)
  local dx, dy
  if sp > 2 then dx, dy = v.x / sp, v.y / sp else
    local d = veh:getDirectionVector()
    local l = math.sqrt(d.x * d.x + d.y * d.y)
    if l > 0 then dx, dy = d.x / l, d.y / l end
  end
  if dx then info.ahead, info.aheadD = patches.ahead(spots, p.x, p.y, dx, dy, M.AHEAD_M, 2.5) end
  hudText = st.hud and composeHud() or ''
  hookStatusbar(st.hud)
end

------------------------------------------------------------------------------------------------------------------------
-- the window

local function ptrs()
  if ptr then return ptr end
  ptr = { on = im.BoolPtr(true), coldDry = im.BoolPtr(st.coldDry), coldSnow = im.BoolPtr(st.coldSnow), coldLoss = im.IntPtr(st.coldLossPct),
    spots = im.BoolPtr(st.spots), visuals = im.BoolPtr(st.visuals), ruts = im.BoolPtr(st.ruts), rutByType = im.BoolPtr(st.rutByType), rutGrip = im.BoolPtr(st.rutGrip), rutPullPct = im.IntPtr(st.rutPullPct), rutWheel = im.IntPtr(st.rutFeelPct), weatherRuts = im.BoolPtr(st.weatherRuts), rutSound = im.BoolPtr(st.rutSound), evenSnow = im.BoolPtr(st.evenSnow), clearAsphalt = im.BoolPtr(st.clearAsphalt), cityRoads = im.BoolPtr(st.cityRoads), bridges = im.BoolPtr(st.bridges), traffic = im.BoolPtr(st.traffic),
    hud = im.BoolPtr(st.hud), test = im.BoolPtr(st.test), mult = im.IntPtr(st.multPct),
    density = im.IntPtr(st.densityPct), bucket = im.IntPtr(st.bucketH) }
  return ptr
end

local SLOT_ORDER = { 'damp', 'wet', 'salt_wet', 'frost', 'slush', 'dusting', 'loose', 'packed', 'packed_icy',
  'black_ice', 'wet_ice' }

local function drawWindow()
  local p = ptrs()
  im.SetNextWindowSize(im.ImVec2(420, 0), im.Cond_FirstUseEver)
  if im.Begin('Winter road grip##wrg', win, im.WindowFlags_AlwaysAutoResize) then
    local changed = false
    if im.Checkbox('On##wrg_on', p.on) and not p.on[0] then offAsked = true end
    im.Separator()
    im.Text('Grip of the roads:')
    for _, k in ipairs(tune.ORDER) do
      local label = (st.preset == k and '> ' or '  ') .. tune.LABEL[k] .. '##wrg_p_' .. k
      if im.Button(label) then st.preset, changed = k, true end
      if k ~= tune.ORDER[#tune.ORDER] then im.SameLine() end
    end
    if im.SliderInt('Grip multiplier (%)##wrg_mult', p.mult, 60, 250) then st.multPct, changed = p.mult[0], true end
    im.TextDisabled('100: as on real roads. Multiplies every winter / wet value (never above dry asphalt).')
    if im.Checkbox('Cold dry road has less grip (pavement <= 3 C)##wrg_cold', p.coldDry) then
      st.coldDry, changed = p.coldDry[0], true
    end
    if im.SliderInt('Cold road grip loss (%)##wrg_coldloss', p.coldLoss, 0, 250) then
      st.coldLossPct, changed = p.coldLoss[0], true
    end
    im.TextDisabled('100: -4 C gives ~0.83 (dry summer road 0.96); colder is worse, down to -20 C.')
    if im.Checkbox('Snow and ice grip better in hard frost (from -3 C, most at -15 C)##wrg_coldsnow', p.coldSnow) then
      st.coldSnow, changed = p.coldSnow[0], true
    end
    im.Separator()
    if im.Checkbox('Icy and snowy spots on winter roads##wrg_spots', p.spots) then st.spots, changed = p.spots[0], true end
    if im.SliderInt('How many (%)##wrg_dens', p.density, 0, 300) then st.densityPct, changed = p.density[0], true end
    if im.Checkbox('Draw them on the road##wrg_vis', p.visuals) then st.visuals, changed = p.visuals[0], true end
    if im.Checkbox('Wheel ruts on winter roads##wrg_ruts', p.ruts) then st.ruts, changed = p.ruts[0], true end
    if im.Checkbox('Ruts by the type of road (none on cleared main roads, gaps at junctions)##wrg_rutbytype', p.rutByType) then
      st.rutByType, changed = p.rutByType[0], true
    end
    if im.Checkbox('Ruts change the grip (tracks / ridge between)##wrg_rutgrip', p.rutGrip) then
      st.rutGrip, changed = p.rutGrip[0], true
    end
    if im.SliderInt('Rut pull (%)##wrg_rutpull', p.rutPullPct, 0, 150) then st.rutPullPct, changed = p.rutPullPct[0], true end
    if im.SliderInt('Ruts in the steering wheel (%)##wrg_rutwheel', p.rutWheel, -300, 300) then
      st.rutFeelPct, changed = p.rutWheel[0], true
    end
    im.TextDisabled('Force feedback only: free in the middle of the ruts, held on the way out. 0: none; below 0: the other way.')
    if im.Checkbox('Snow sound off the tracks (between and beside the ruts)##wrg_rutsound', p.rutSound) then
      st.rutSound, changed = p.rutSound[0], true
    end
    if im.Checkbox('Ruts follow the weather (depth from the snow, thaw, frost, fresh snow)##wrg_wxruts', p.weatherRuts) then
      st.weatherRuts, changed = p.weatherRuts[0], true
    end
    if im.Checkbox('Even snow on Earth\'s snowy roads (no streaks across the lanes)##wrg_deck', p.evenSnow) then
      st.evenSnow, changed = p.evenSnow[0], true
    end
    if im.Checkbox('Cleared roads stay asphalt (not white while Earth paints its photo)##wrg_clear', p.clearAsphalt) then
      st.clearAsphalt, changed = p.clearAsphalt[0], true
    end
    if im.Checkbox('Big cities salt their side streets too (no black ice there)##wrg_city', p.cityRoads) then
      st.cityRoads, changed = p.cityRoads[0], true
    end
    if im.Checkbox('Bridges like the road (no ice of their own)##wrg_bridges', p.bridges) then
      st.bridges, changed = p.bridges[0], true
    end
    if im.Checkbox('Name the spot ahead in the status bar##wrg_hud', p.hud) then st.hud, changed = p.hud[0], true end
    if im.Checkbox('Traffic cars feel them too##wrg_traffic', p.traffic) then st.traffic, changed = p.traffic[0], true end
    if im.SliderInt('Spots change every (hours)##wrg_bucket', p.bucket, 1, 48) then st.bucketH, changed = p.bucket[0], true end
    if im.Checkbox('Test: main roads cleared, small streets snowy, without winter##wrg_test', p.test) then st.test, changed = p.test[0], true end
    im.Separator()
    -- what is going on
    im.Text(info.earth and "BeamNG.Earth's winter grip: retuned" or "BeamNG.Earth's winter grip: not running")
    if info.cond then
      im.Text(string.format('Road: %s%s, grip %.2f / %.2f%s', info.cond,
        info.tc and string.format(', %d C', math.floor(info.tc + 0.5)) or '', info.base[1], info.base[2],
        info.coldDry and ' (cold)' or ''))
    end
    if info.city then im.Text('In ' .. tostring(info.city) .. ': salted and gritted streets') end
    local n, q = decals.count()
    im.Text(string.format('Spots round you: %d, ruts on %d road pieces (decals %d%s)', #spots, #(M._ruts or {}), n,
      q > 0 and string.format(', %d to come', q) or ''))
    if info.rut and info.rutK == 0 then
      im.Text('Ruts here: none (a cleared main road)')
    elseif info.rut then
      im.Text(string.format('Ruts here: %s, %.1f cm deep%s%s', info.rut.look, info.rut.depth * 100 * (info.rutK or 1),
        info.rut.frozen and ', frozen' or '', (info.rut.fill or 0) > 0 and ', filling with snow' or ''))
    end
    if info.ahead then
      im.Text(string.format('Ahead: %s in %d m, tyre grip x%.2f', KIND_TEXT[info.ahead.kind] or info.ahead.kind,
        math.floor(info.aheadD + 0.5), info.ahead.fs))
    end
    -- the values: Earth's and now
    local W, orig = tune.attached(), tune.original()
    if W and orig then
      im.Separator()
      im.TextDisabled('Static / sliding friction: Earth -> now (dry asphalt 0.96 / 0.67)')
      for _, k in ipairs(SLOT_ORDER) do
        local o, c = orig.slots[k], W.SLOTS[k]
        if o and c then
          im.TextDisabled(string.format('%-11s %.2f / %.2f  ->  %.2f / %.2f', k, o[1], o[2], c[1], c[2]))
        end
      end
      local ow, cw = orig.iceWarm, W.ICE_WARM
      local oc, cc = orig.iceCold, W.ICE_COLD
      if ow and cw and oc and cc then
        im.TextDisabled(string.format('ice         %.2f..%.2f  ->  %.2f..%.2f (-1 C .. -15 C)', ow[2], oc[2], cw[2], cc[2]))
      end
      local cd = tune.coldDryValues(st.preset, M.gripMult(st.multPct), info.tc, st.coldLossPct)
      if cd and st.coldDry then
        im.TextDisabled(string.format('cold dry    0.96 / 0.67  ->  %.2f / %.2f%s', cd[1], cd[2],
          info.tc and string.format(' (at %d C)', math.floor(info.tc + 0.5)) or ''))
      end
    end
    if changed then
      saveSettings()
      lastBuild.dirty = true
      if not st.visuals then decals.set(nil) end
    end
  end
  im.End()
  if offAsked then          -- (the page's setting: it unloads this extension, so not in the middle of the window)
    offAsked = false
    local ok, s = pcall(require, 'beamngEarth/settings')
    if ok and type(s) == 'table' and s.set then pcall(s.set, 'winterGrip', false) else M.setEnabled(false) end
  end
end

function M.toggleWindow()
  if not win then win = im.BoolPtr(false) end
  ptr = nil
  win[0] = not win[0]
end

------------------------------------------------------------------------------------------------------------------------
-- hooks

function M.onUpdate(dtReal, dtSim)
  local dt = tonumber(dtReal) or 0
  clock = clock + dt
  timer = timer + dt
  if timer >= M.TICK_S then
    timer = 0
    local ok, err = pcall(tick)
    if not ok and log then log('E', 'winterGrip', tostring(err)) end
  end
  if st.visuals then
    pcall(decals.update, dtSim)
  end
  if win and win[0] then pcall(drawWindow) end
end

-- BeamNG.Earth's origin moved or a teleport: the decals' positions are the old frame's.
function M.onBeamNGEarthRebased() clearSpots(false) end
function M.onBeamNGEarthTeleported() clearSpots(false) end
function M.onBeamNGEarthContentChanged(i)
  if type(i) == 'table' and type(i.kinds) == 'table' and i.kinds.graph then lastBuild.dirty = true end
end
function M.onNavgraphReloaded() lastBuild.dirty = true end

-- A reloaded car (a new vehicle, a part change) has lost the extension: send again.
-- Its entry stays, with no signature: a reset car still has its ruts, and switching off must still take them back.
local function sendAgain(id) if sent[id] then sent[id] = { sig = '', at = -math.huge } end end
function M.onVehicleSpawned(id) sendAgain(id) end
function M.onVehicleResetted(id) sendAgain(id) end
function M.onVehicleDestroyed(id) sent[id] = nil end

function M.onClientEndMission()
  city.reset()
  clearSpots(true)
  snowdeck.forget()
  bridges.forget()
  hookStatusbar(false)
end

function M.onExtensionLoaded()
  loadSettings()
  log('I', 'winterGrip', string.format('loaded: %s, grip x%.2f, spots %s', st.preset, M.gripMult(st.multPct),
    tostring(st.spots)))
end

function M.onExtensionUnloaded()
  pcall(clearSpots, false)
  pcall(hookStatusbar, false)
  pcall(tune.detach)
  pcall(snowdeck.restore)
  pcall(asphalt.restore)
  pcall(bridges.restore)
end

-- settings.lua M.APPLY.winterGrip: on after it is loaded; off before it is unloaded, everything put back at once.
function M.setEnabled(on)
  enabled = on == true
  if not enabled and win then win[0] = false end
  local ok, err = pcall(tick)
  if not ok and log then log('E', 'winterGrip', tostring(err)) end
end

-- (console and tests)
function M.getSpots() return spots end
function M.getInfo() return info end
function M.getSettings() st.on = enabled return st end      -- (on: trafficstyles/winter.lua asks)
function M.status()
  local n, q = decals.count()
  return string.format('on=%s earth=%s cond=%s cat=%s spots=%d ruts=%d decals=%d/%d made=%d deleted=%d failed=%s hud=%q',
    tostring(enabled), tostring(info.earth), tostring(info.cond), tostring(info.cat), #spots, #(M._ruts or {}), n, q,
    decals.created, decals.deleted, tostring(decals.failed),
    hudText)
end

return M
