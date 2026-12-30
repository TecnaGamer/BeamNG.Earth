-- Turn-by-turn on screen and by ear, along gps.lua's planned route (guidance.lua): the next turn with its arrow, road
-- and distance, the one right after it, the lanes to take, what is left of the drive and when it ends, the road being
-- driven and its speed limit. Shown by the UI app beamngEarthNavigation (ui/modules/apps/BeamNGEarthNavigation, through
-- hudapps.lua), or by a smaller imgui card while that app is not in the player's layout. Prompts are spoken by the
-- browser's voice (gpsVoice.js) or are a chime where it has none.
-- Worked out every SEND_S while a route is planned (or with the speed limit sign always on), nothing otherwise.
local guidance = require('beamngEarth/guidance')
local i18n = require('beamngEarth/i18n')
local M = {}

M.enabled = true         -- settings navHud
M.voice = 'voice'        -- settings navVoice: 'off' | 'chime' | 'voice'
M.voiceName = ''         -- settings navVoiceName: a voice of the system, '' picked for the language (gpsVoice.js)
M.voiceSpeed, M.voiceVolume = 100, 100     -- settings navVoiceSpeed, navVoiceVolume (%)
M.limit = 'route'        -- settings navLimit: 'off' | 'route' | 'always'
M.SEND_S = 0.25
M.LIMIT_S = 1.0          -- the road under the car is looked up this often
M.OVER_MPS = 1.4         -- the sign turns red this far over the limit (5 km/h, 3 mph)
M.LANES_M = 800          -- the lanes are shown from here on
M.LANES_MAX = 8
M.SAY_ROAD_MAX = 60      -- letters (a longer name is shown, not said)
M.CHIME = 'event:UI_Checkpoint'
M.HOOK = 'BeamNGEarthSay'

local view = nil         -- what is shown now (M.current)
local mem = {}           -- the prompts given for the maneuver ahead (guidance.due)
local nextAt, limitAt, limitNow = -math.huge, -math.huge, nil
local paths = setmetatable({}, { __mode = 'k' })   -- step entry -> its arrow, an SVG path

local function arrowOf(e)
  local p = paths[e]
  if not p then p = guidance.svg(guidance.strokes(e.step, e.out)); paths[e] = p end
  return p
end

-- guidance.phrase's and guidance.spoken's words in the catalogs (in full: tools/check_locales.py looks for them)
local TURN = {
  left = 'navigation.turn.left', right = 'navigation.turn.right', slightLeft = 'navigation.turn.slightLeft',
  slightRight = 'navigation.turn.slightRight', sharpLeft = 'navigation.turn.sharpLeft',
  sharpRight = 'navigation.turn.sharpRight', uturn = 'navigation.turn.uturn', straight = 'navigation.turn.straight',
  keepLeft = 'navigation.turn.keepLeft', keepRight = 'navigation.turn.keepRight',
  keepStraight = 'navigation.turn.keepStraight', ramp = 'navigation.turn.ramp', rampLeft = 'navigation.turn.rampLeft',
  rampRight = 'navigation.turn.rampRight', exit = 'navigation.turn.exit', exitLeft = 'navigation.turn.exitLeft',
  exitRight = 'navigation.turn.exitRight', exitNumber = 'navigation.turn.exitNumber', merge = 'navigation.turn.merge',
  roundabout = 'navigation.turn.roundabout', roundaboutExit = 'navigation.turn.roundaboutExit',
  ferry = 'navigation.turn.ferry', stop = 'navigation.turn.stop', arrive = 'navigation.turn.arrive',
  arriveLeft = 'navigation.turn.arriveLeft', arriveRight = 'navigation.turn.arriveRight',
}
local FAR = {
  metres = 'navigation.say.metres', kilometres = 'navigation.say.kilometres', feet = 'navigation.say.feet',
  miles = 'navigation.say.miles', quarterMile = 'navigation.say.quarterMile', halfMile = 'navigation.say.halfMile',
}

-- The words of a maneuver e (guidance.prepare's entry): "Turn right", "Take exit 12". stop: the route ends at a stop on
-- the way.
function M.words(e, stop)
  local key, params = guidance.phrase(e.step, e.final == true and not stop)
  return i18n.t(TURN[key], params)
end

-- "1 h 20 min" (the maps' form)
function M.duration(s)
  local m = math.floor(s / 60 + 0.5)
  if m < 60 then return math.max(1, m) .. ' min' end
  return string.format('%d h %d min', math.floor(m / 60), m % 60)
end

-- The clock on the wall when the drive ends: at the time now (os.time) + s. 12 hours where miles are driven in English.
function M.clock(at, twelve)
  local d = os.date('*t', math.floor(at))
  if not twelve then return string.format('%02d:%02d', d.hour, d.min) end
  return string.format('%d:%02d %s', (d.hour + 11) % 12 + 1, d.min, d.hour < 12 and 'AM' or 'PM')
end
function M.arrival(eta, metric, at)
  if not eta then return nil end
  return M.clock((at or os.time()) + eta, not metric and i18n.language():sub(1, 2) == 'en')
end

-- The speed limit sign: { text, over, sure, us } or nil. lim: api.speedLimit()'s, speed m/s, lon: the car's.
function M.sign(lim, speed, lon)
  if not lim or lim.mapped == nil or not lim.ms or lim.ms <= 0 then return nil end
  local mph = lim.unit == 'mph'
  local n = math.floor(lim.ms * (mph and 2.236936 or 3.6) + 0.5)
  if n < 5 or n > 160 then return nil end
  return { text = tostring(n), over = lim.mapped and (speed or 0) > lim.ms + M.OVER_MPS or false, sure = lim.mapped,
    us = mph and (lon or 0) < -30 }      -- (Britain has miles too, on round signs)
end

-- Everything shown, from gps.guide()'s table g (nil: no route) and the sign. metric: the game's length unit.
function M.build(g, sign, metric, at)
  if not g then
    if not sign then return nil end
    return { limit = sign, key = 'limit' .. sign.text .. tostring(sign.over) .. tostring(sign.sure) }
  end
  local lang = i18n.language()
  local v = { limit = sign, rerouting = g.rerouting and i18n.t('navigation.rerouting') or nil }
  local n = g.next
  if n then
    local road, to = guidance.onto(g.guide, g.index)
    v.arrow = arrowOf(n)
    v.dist = guidance.distance(g.dist, metric, lang)
    v.action = M.words(n, g.stop)
    v.road = road or (to and i18n.t('navigation.toward', { place = to })) or nil
    v.toward = road and to and i18n.t('navigation.toward', { place = to }) or nil
    if g.after and g.afterDist <= guidance.THEN_M then
      v.thenArrow = arrowOf(g.after)
      v.thenText = i18n.t('navigation.thenTurn', { turn = M.words(g.after, g.stop) })
    end
    local lanes = n.step.lanes
    if type(lanes) == 'table' and #lanes > 1 and #lanes <= M.LANES_MAX and g.dist <= M.LANES_M then
      v.lanes = {}
      for k, l in ipairs(lanes) do
        v.lanes[k] = { arrow = guidance.svg(guidance.laneStrokes(l.indications, n.step.driving_side)), ok = l.valid and true or false }
      end
    end
  end
  v.left = guidance.distance(g.left, metric, lang)
  v.time = g.eta and M.duration(g.eta) or nil
  v.arrival = M.arrival(g.eta, metric, at)
  v.stop = g.stop and i18n.t('map.stops.next') or nil
  v.on = g.on and guidance.road(g.on.step) or nil
  local lanesKey = ''
  for _, l in ipairs(v.lanes or {}) do lanesKey = lanesKey .. l.arrow .. (l.ok and '+' or '-') end
  v.key = table.concat({ v.arrow or '', v.dist or '', v.action or '', v.road or '', v.toward or '', v.thenText or '',
    lanesKey, v.left, v.time or '', v.arrival or '', v.stop or '', v.on or '', v.rerouting or '',
    sign and (sign.text .. tostring(sign.over) .. tostring(sign.sure)) or '' }, '|')
  return v
end

local function letters(s) return select(2, s:gsub('[^\128-\191]', '')) end      -- (UTF-8: not its bytes)

-- "In 400 metres, Turn right"
local function ahead(m, metric, action)
  local key, count = guidance.spoken(m, metric)
  return i18n.t('navigation.say.in', { distance = i18n.t(FAR[key], count and { count = count } or nil), action = action })
end

-- The sentence for a prompt: when = 'far' | 'near' | 'now' (guidance.due).
function M.sentence(g, when, metric)
  local n = g.next
  local text = M.words(n, g.stop)
  local arrive = n.step.type == 'arrive'
  if not arrive and n.step.mode ~= 'ferry' then
    local road, to = guidance.onto(g.guide, g.index)
    if road and letters(road) <= M.SAY_ROAD_MAX then text = i18n.t('navigation.say.onto', { action = text, road = road })
    elseif to and letters(to) <= M.SAY_ROAD_MAX then text = i18n.t('navigation.say.toward', { action = text, place = to }) end
  end
  if when ~= 'now' then text = ahead(g.dist, metric, text) end
  if g.after and g.afterDist <= guidance.THEN_SAY_M and when ~= 'far' then
    text = i18n.t('navigation.say.then', { action = text, next = M.words(g.after, g.stop) })
  end
  return text
end

-- The game's checkpoint sound (also where the browser has no voice for the language: gpsVoice.js).
function M.chime()
  local au = rawget(_G, 'Engine') and Engine.Audio
  if au and au.playOnce then pcall(au.playOnce, 'AudioGui', M.CHIME) end
end

function M.say(text)
  M.lastSaid = text
  if M.voice == 'chime' then return M.chime() end
  local gh = rawget(_G, 'guihooks')
  if gh and gh.trigger then gh.trigger(M.HOOK, { text = text, language = i18n.language(), voice = M.voiceName,
    speed = M.voiceSpeed, volume = M.voiceVolume }) end
end

-- An announcement now, as the next one would sound (the settings page's Test button).
M.TEST_M = 400
function M.test(metric)
  M.say(ahead(M.TEST_M, metric, i18n.t(TURN.right)))
end

-- Once per frame (core drawUi), with the work every SEND_S. shown: our world is on screen; player: core's { lat, lon };
-- gps, api: the modules (tests: stubs). now: os.clock's time, gps.lua's.
function M.update(now, shown, player, gps, api)
  if now < nextAt and nextAt - now <= M.SEND_S then return end
  nextAt = now + M.SEND_S
  if not shown or (not M.enabled and M.voice == 'off') then view = nil return end
  local g = gps.guide(now)
  if not g and not (M.enabled and M.limit == 'always') then
    view, limitNow, limitAt = nil, nil, -math.huge
    return
  end
  local metric = gps.metric()
  -- (nor while it drives against the route: back at a turn it has made, it was told to make it again)
  if g and g.next and M.voice ~= 'off' and not (g.rerouting or g.lost or g.unsure) and g.speed > 0.5 and (g.pace or 0) > -0.5 then
    local when = guidance.due(mem, g.version .. ':' .. g.index, g.dist, g.speed, metric)
    if when then M.say(M.sentence(g, when, metric)) end
  end
  if not M.enabled then view = nil return end
  if M.limit == 'off' then limitNow = nil
  elseif now - limitAt >= M.LIMIT_S or now < limitAt then
    limitAt = now
    local ok, lim = pcall(api.speedLimit)
    limitNow = ok and lim or nil
  end
  view = M.build(g, M.sign(limitNow, player and player.speed or (g and g.speed), player and player.lon), metric)
end

function M.current() return view end

------------------------------------------------------------------------------------------
-- without the app in the layout: a card of its own, above the minimap's place

M.CARD = { x = 312, w = 300, wMax = 440, h = 96, bottom = 92 }
local cols, broken = {}, false
local function u32(im, k, r, g, b, a)
  local c = cols[k]
  if not c then c = im.GetColorU322(im.ImVec4(r, g, b, a)); cols[k] = c end
  return c
end

local strokesOf = {}     -- (the card's: an arrow's lines by its path, one kept)
local function lines(path)
  if strokesOf.path ~= path then
    strokesOf = { path = path }
    for stroke in path:gmatch('M[^M]+') do
      local s = {}
      for n in stroke:gmatch('[%d.-]+') do s[#s + 1] = tonumber(n) end
      strokesOf[#strokesOf + 1] = s
    end
  end
  return strokesOf
end

-- A text cut to width w with "…" (measured once a text).
local fitted, nFitted = {}, 0
local function fit(im, s, w)
  if not s or s == '' then return nil, 0 end
  local k = s .. '\1' .. w
  local f = fitted[k]
  if not f then
    if nFitted > 200 then fitted, nFitted = {}, 0 end
    local t, tw = s, im.CalcTextSize(s).x
    while tw > w and #t > 0 do
      t = t:gsub('[^\128-\191][\128-\191]*$', '')
      tw = im.CalcTextSize(t .. '…').x
    end
    f = { t == s and s or t .. '…', tw }
    fitted[k], nFitted = f, nFitted + 1
  end
  return f[1], f[2]
end

local function drawCard(im, v)
  local vp = im.GetMainViewport()
  if not vp then return false end
  local C = M.CARD
  local h = v.arrow and C.h or 50
  -- as wide as its texts, up to wMax; past that they are cut
  local rows, w = {}, C.w
  if v.arrow then
    for k, s in pairs({ v.dist .. '   ' .. v.action, v.road or '', v.rerouting or v.thenText or v.toward or '' }) do
      local t, tw = fit(im, s, C.wMax - 78 - (k == 3 and v.limit and 48 or 0))
      rows[k], w = t, math.max(w, 78 + tw + (k == 3 and v.limit and 48 or 0))
    end
  end
  local x0, y0 = vp.Pos.x + math.min(C.x, math.max(0, vp.Size.x - w)), vp.Pos.y + vp.Size.y - C.bottom - h
  local dl = im.GetBackgroundDrawList1()
  local white, grey = u32(im, 'white', 1, 1, 1, 1), u32(im, 'grey', 0.78, 0.82, 0.87, 1)
  im.ImDrawList_AddRectFilled(dl, im.ImVec2(x0, y0), im.ImVec2(x0 + w, y0 + h), u32(im, 'back', 0.04, 0.05, 0.07, 0.72), 6)
  local function text(x, y, s, c) if s and s ~= '' then im.ImDrawList_AddText1(dl, im.ImVec2(x, y), c, s, nil) end end
  local y = y0 + 8
  if v.arrow then
    local k, ax, ay = 2, x0 + 8, y0 + 8
    for _, s in ipairs(lines(v.arrow)) do
      for i = 1, #s - 3, 2 do
        im.ImDrawList_AddLine(dl, im.ImVec2(ax + s[i] * k, ay + s[i + 1] * k), im.ImVec2(ax + s[i + 2] * k, ay + s[i + 3] * k),
          white, 4)
      end
    end
    text(x0 + 66, y, rows[1], white)
    text(x0 + 66, y + 18, rows[2], white)
    text(x0 + 66, y + 36, rows[3], grey)
    y = y + 60
  elseif v.rerouting then
    text(x0 + 10, y, v.rerouting, grey)
  end
  if v.left then
    text(x0 + 10, v.arrow and y or y + 18, v.left .. (v.time and '   ' .. v.time or '') .. (v.arrival and '   ' .. v.arrival or ''), grey)
  end
  if v.limit then
    local cx, cy = x0 + w - 24, y0 + h - 24
    im.ImDrawList_AddCircleFilled(dl, im.ImVec2(cx, cy), 20, v.limit.over and u32(im, 'red', 0.86, 0.1, 0.1, 1)
      or v.limit.us and u32(im, 'black', 0.1, 0.1, 0.1, 1) or u32(im, 'ring', 0.8, 0.12, 0.12, 1), 32)
    im.ImDrawList_AddCircleFilled(dl, im.ImVec2(cx, cy), 16, white, 32)
    local ts = im.CalcTextSize(v.limit.text)
    text(cx - ts.x / 2, cy - ts.y / 2, v.limit.text, v.limit.over and u32(im, 'red', 0.86, 0.1, 0.1, 1) or u32(im, 'black', 0.1, 0.1, 0.1, 1))
  end
  return true
end

-- Once per frame while the app is not on screen. hidden: the pause menu / a map.
function M.draw(hidden)
  if not view or hidden or broken then return false end
  local im = rawget(_G, 'ui_imgui')
  if not im or not im.GetMainViewport then return false end
  local ok, drawn = pcall(drawCard, im, view)
  if not ok then
    broken = true
    if log then log('E', 'beamngEarth.navhud', 'navigation card turned off: ' .. tostring(drawn)) end
    return false
  end
  return drawn
end

------------------------------------------------------------------------------------------
-- the maps

M.LIST_MAX = 5000      -- (Avoid highways across a continent: well over 1,000)
-- The planned route's directions for the maps' list: { version, steps = { { arrow, text, road, toward, at, lat, lon }... } }, at: m
-- from the route's start (the page has the car's own place on it from the GPS's state: the list is asked for once a
-- route). nil without guidance.
function M.list(g)
  if not g then return nil end
  local out, turns = {}, g.guide.turns
  for k = 1, math.min(#turns, M.LIST_MAX) do
    local e = g.guide.steps[turns[k]]
    local road, to = guidance.onto(g.guide, turns[k])
    out[k] = { arrow = arrowOf(e), text = M.words(e, g.stop), road = road,
      toward = to and i18n.t('navigation.toward', { place = to }) or nil, at = e.at,
      lat = e.step.location and e.step.location.lat, lon = e.step.location and e.step.location.lon }
  end
  return { version = g.version, steps = out }
end

-- The GPS state the maps poll (gps.status()'s table s, or nil) with what the page shows of the guidance.
function M.mapState(s, g)
  if not s then return nil end
  s.voice = M.voice ~= 'off'
  s.arrival = M.arrival(s.eta, s.metric)
  if g then
    s.guided, s.rerouting = true, g.rerouting or nil
    s.ferry = guidance.ferryAhead(g.guide, g.index) or nil
  end
  return s
end

function M._reset()
  view, mem, nextAt, limitAt, limitNow, broken, cols = nil, {}, -math.huge, -math.huge, nil, false, {}
  M.enabled, M.voice, M.limit, M.lastSaid = true, 'voice', 'route', nil
  M.voiceName, M.voiceSpeed, M.voiceVolume = '', 100, 100
  fitted, nFitted = {}, 0
end

return M
