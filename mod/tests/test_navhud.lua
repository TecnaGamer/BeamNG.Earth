-- luajit mod/tests/test_navhud.lua  (turn-by-turn on screen and by ear: the view, the prompts of a drive, the maps' list)
local T = dofile((arg[0]:match('^(.*)[/\\]') or '.') .. '/testlib.lua')
-- the real catalogs (flat JSON: a text, or an object of plural forms), so the sentences are the ones heard
local LOCALES = (arg[0]:match('^(.*)[/\\]') or '.') .. '/../beamng_earth/ui/ui-vue/mods/beamngEarth/locales/'
local function catalog(name)
  local out, open = {}, nil
  local function plain(v) return (v:gsub('\\(.)', { ['"'] = '"', ['\\'] = '\\', n = '\n' })) end
  for line in assert(io.open(LOCALES .. name, 'rb')):lines() do
    local indent, k, v = line:match('^( +)"([^"]+)": (.-),?\r?$')
    if k and v == '{' then open = {}; out[k] = open
    elseif k then (#indent > 2 and open or out)[k] = plain(v:sub(2, -2)) end
  end
  return out
end
function jsonReadFile(path)
  local name = path:match('/locales/([%w-]+%.json)$')
  if name == 'catalogs.json' then return { en = { name = 'English' }, ['de-DE'] = { name = 'Deutsch' } } end
  return name and catalog(name) or nil
end
local H = require('beamngEarth/navhud')
local N = require('beamngEarth/guidance')

local function at(lat, lon) return { lat = lat, lon = lon } end
-- 9.5 km east, a right turn onto a short road, left again 100 m on, 5 km north ... then there
local pts = { { 0, 0 }, { 0, 0.09 }, { -0.0009, 0.09 }, { -0.0009, 0.13 } }
local along = N.along(pts)
local steps = {
  { type = 'depart', offset = 0, duration = 400, name = 'Elm St', location = at(0, 0) },
  { type = 'turn', modifier = 'right', offset = along[2], duration = 10, name = 'Main Street', ref = 'US 1', location = at(0, 0.09),
    lanes = { { indications = { 'left' }, valid = false }, { indications = { 'straight', 'right' }, valid = true } } },
  { type = 'turn', modifier = 'left', offset = along[3], duration = 300, name = 'Oak Road', location = at(-0.0009, 0.09) },
  { type = 'arrive', modifier = 'right', offset = along[4], duration = 0, name = 'Oak Road', location = at(-0.0009, 0.13) },
}
local g = N.prepare(pts, along, steps)
local s, speed, stop = 0, 14, nil
local gps = { metric = function() return true end }
function gps.guide()
  local nxt, after, on, i = N.at(g, s)
  return { version = 1, guide = g, index = i, next = nxt, after = after, dist = nxt and math.max(0, nxt.at - s),
    afterDist = nxt and after and after.at - nxt.at, on = g.steps[on], left = g.total - s, eta = N.timeLeft(g, s),
    off = 0, rerouting = false, stop = stop, speed = speed }
end
local limit = { ms = 50 / 3.6, mapped = true, unit = 'kmh' }
local looked = 0
local api = { speedLimit = function() looked = looked + 1 return limit end }
local sent, chimes = {}, 0
guihooks = { trigger = function(name, p) if name == H.HOOK then sent[#sent + 1] = p.text end end }
Engine = { Audio = { playOnce = function() chimes = chimes + 1 end } }
local player = { lat = 0, lon = 0, speed = 14 }

H._reset()
local clock = 0
H.update(clock, true, player, gps, api)
local v = H.current()
T.check(v.action == 'Turn right' and v.road == 'US 1 Main Street' and v.dist == '10 km' and v.on == 'Elm St', 'the next turn: ' .. v.dist .. ' ' .. v.action)
T.check(v.thenText == 'Then: Turn left' and v.thenArrow and not v.lanes, 'the left right after it; no lanes 10 km ahead')
T.check(v.time == '12 min' and v.left == '15 km' and v.arrival, 'time, distance and arrival')
T.check(v.limit.text == '50' and not v.limit.over and not v.limit.us and v.limit.sure, 'the 50 sign, driving 50')
local key = v.key
H.update(clock + 0.1, true, player, gps, api)
T.check(H.current() == v and looked == 1, 'nothing worked out again within SEND_S')

-- the drive to the first turn: what is said, and when
while s < along[2] + 60 do s = s + speed * 0.25; clock = clock + 0.25; H.update(clock, true, player, gps, api) end
T.check(table.concat(sent, ' | ') == 'In 800 metres, Turn right onto US 1 Main Street | '
  .. 'In 200 metres, Turn right onto US 1 Main Street, then Turn left | Turn right onto US 1 Main Street, then Turn left | '
  .. 'In 100 metres, Turn left onto Oak Road | Turn left onto Oak Road', 'said: ' .. table.concat(sent, ' | '))
T.check(H.current().action == 'Turn left' and H.current().key ~= key, 'and shown: the left turn')
do
  local n = #sent
  H.test(true); H.test(false)
  T.check(sent[n + 1] == 'In 400 metres, Turn right' and sent[n + 2] == 'In a quarter mile, Turn right', 'the Test button: '
    .. tostring(sent[n + 1]) .. ' | ' .. tostring(sent[n + 2]))
  H.voice = 'chime'
  local was = chimes
  H.test(true)
  T.check(chimes == was + 1 and #sent == n + 2, 'with the chime chosen: the chime')
  H.voice = 'voice'
  while #sent > n do sent[#sent] = nil end
end
s = along[2] - 300
H.update(clock + 1, true, player, gps, api)
v = H.current()
T.check(#v.lanes == 2 and not v.lanes[1].ok and v.lanes[2].ok and v.lanes[1].arrow ~= v.lanes[2].arrow, 'the lanes near the turn')
T.check(math.abs(looked - clock) < 5, 'the limit is looked up once a second (' .. looked .. ' times in ' .. clock .. ' s)')

-- the end, a stop on the way, arrival
sent, s = {}, along[4] - 40
H.update(clock + 2, true, player, gps, api)
T.check(sent[1] == 'Your destination is on the right', 'arriving: ' .. tostring(sent[1]))
stop = true
H.update(clock + 3, true, player, gps, api)
T.check(H.current().action == 'Your stop' and H.current().stop == 'to the next stop', 'a stop of the queue is no destination')
stop = nil

-- chime, off, standing still, off the route
H._reset(); H.voice, s, sent, chimes = 'chime', along[2] - 20, {}, 0
H.update(1, true, player, gps, api)
T.check(chimes == 1 and #sent == 0, 'a chime')
H._reset(); H.voice = 'off'
H.update(1, true, player, gps, api)
T.check(chimes == 1 and #sent == 0 and H.current(), 'silent, still shown')
H._reset(); speed = 0
H.update(1, true, player, gps, api)
T.check(#sent == 0, 'standing (paused): nothing said')
speed = 14
H._reset(); H.enabled = false
H.update(1, true, player, gps, api)
T.check(H.current() == nil and #sent == 1, 'not shown, still said')

-- nothing without a route, and no lookups; the sign always, if asked for
H._reset(); looked = 0
local none = { guide = function() end, metric = gps.metric }
H.update(1, true, player, none, api)
T.check(H.current() == nil and looked == 0, 'no route: nothing shown, no lookups')
H.limit = 'always'
H.update(2, true, player, none, api)
T.check(H.current().limit.text == '50' and H.current().left == nil and H.current().key, 'the sign alone')
H.update(3, false, player, none, api)
T.check(H.current() == nil, 'another level: nothing')

-- a bus line, an add-on's route through waypoints: every stop but the last is a stop
do
  H._reset(); sent = {}
  local via = N.prepare(pts, along, { steps[1], { type = 'arrive', modifier = 'right', offset = 5000, duration = 0 },
    { type = 'depart', offset = 5000, duration = 100 }, steps[4] })
  local function there(at)
    local nxt, after, on, i = N.at(via, at)
    return { version = 1, guide = via, index = i, next = nxt, after = after, dist = nxt.at - at, afterDist = after and after.at - nxt.at, left = via.total - at, speed = 14 }
  end
  T.check(H.sentence(there(4900), 'now', true) == 'Your stop' and H.sentence(there(14000), 'now', true) == 'Your destination is on the right',
    'said at a stop, and at the end')
  local l = H.list(there(0)).steps
  T.check(l[1].text == 'Your stop' and l[2].text == 'Your destination is on the right', 'and listed so')
end
-- off the route with no plan coming, beside it, driving against it: quiet, and not "finding a new route"
for key, value in pairs({ lost = true, unsure = true, pace = -10 }) do
  H._reset(); sent, s = {}, along[2] - 20
  H.update(1, true, player, { metric = gps.metric, guide = function() local x = gps.guide(); x[key] = value; return x end }, api)
  T.check(#sent == 0 and H.current().rerouting == nil and H.current().action, key .. ': nothing said')
end
H.update(2, true, player, gps, api)
T.check(#sent == 1, 'and said once it drives along it')
H._reset()

-- the sign
T.check(H.sign({ ms = 65 / 2.236936, mapped = true, unit = 'mph' }, 31, -75).text == '65' and H.sign({ ms = 65 / 2.236936, mapped = true, unit = 'mph' }, 31, -75).over
  and H.sign({ ms = 65 / 2.236936, mapped = true, unit = 'mph' }, 29, -75).us, '65 mph in America, over it at 31 m/s')
T.check(not H.sign({ ms = 30 / 2.236936, mapped = true, unit = 'mph' }, 0, -1).us, 'a round sign in Britain')
local guess = H.sign({ ms = 50 / 3.6, mapped = false, unit = 'kmh' }, 40, 10)
T.check(guess and not guess.sure and not guess.over, "the road class's usual limit: faded, never red")
T.check(H.sign({ ms = 10, unit = 'kmh' }, 0, 0) == nil and H.sign(nil) == nil, 'not known: no sign')
T.check(H.clock(os.time({ year = 2026, month = 5, day = 1, hour = 0, min = 5 }), true) == '12:05 AM'
  and H.clock(os.time({ year = 2026, month = 5, day = 1, hour = 15, min = 7 }), true) == '3:07 PM'
  and H.clock(os.time({ year = 2026, month = 5, day = 1, hour = 15, min = 7 })) == '15:07', 'the clock')
T.check(H.duration(20) == '1 min' and H.duration(3590) == '1 h 0 min' and H.duration(5400) == '1 h 30 min', 'durations')

-- the maps' list and state
s = 100
local list = H.list(gps.guide())
T.check(list.version == 1 and #list.steps == 3 and list.steps[1].text == 'Turn right' and list.steps[1].lat == 0
  and list.steps[3].text == 'Your destination is on the right' and list.steps[2].at == g.steps[3].at, 'the list of the turns')
local st = H.mapState({ eta = 60, metric = true }, gps.guide())
T.check(st.guided and st.arrival and not st.ferry and not st.rerouting, 'the state the maps poll')
T.check(H.mapState(nil, nil) == nil and H.list(nil) == nil and not H.mapState({}, nil).guided, 'no GPS, no steps')
steps[3].mode = 'ferry'
T.check(H.mapState({}, gps.guide()).ferry, 'a ferry on the way')
steps[3].mode = nil

-- without the app: the card, and an error in it turns it off once
H._reset(); s = 0
H.update(1, true, player, gps, api)
local draws, texts = 0, {}
local function vec(x, y) return { x = x, y = y } end
ui_imgui = setmetatable({ ImVec2 = vec, ImVec4 = vec, GetColorU322 = function() return 1 end, CalcTextSize = function() return vec(20, 12) end,
  GetMainViewport = function() return { Pos = vec(0, 0), Size = vec(1920, 1080) } end, GetBackgroundDrawList1 = function() return {} end,
  ImDrawList_AddText1 = function(_, _, _, t) texts[#texts + 1] = t end }, { __index = function() return function() draws = draws + 1 end end })
T.check(H.draw(false) and draws > 5 and texts[1]:find('Turn right', 1, true), 'the card drawn')
T.check(not H.draw(true), 'hidden in menus')
ui_imgui.CalcTextSize = function(t) return vec(7 * select(2, t:gsub('[^\128-\191]', '')), 12) end
steps[2].name = 'Straße des 17. Juni und noch viel längerer Name, der auf keine Karte passt'
H._reset(); texts = {}
local right = 0
ui_imgui.ImDrawList_AddRectFilled = function(_, a, b) right = b.x - a.x end
H.update(1, true, player, gps, api); H.draw(false)
T.check(right > H.CARD.w and right <= H.CARD.wMax and texts[2]:find('…', 1, true) and 7 * select(2, texts[2]:gsub('[^\128-\191]', '')) <= H.CARD.wMax - 78,
  'a long name: the card grows, then the name is cut: ' .. texts[2])
ui_imgui.GetMainViewport = function() error('x') end
T.check(not H.draw(false), 'an error: off')
ui_imgui.GetMainViewport = function() return { Pos = vec(0, 0), Size = vec(1920, 1080) } end
T.check(not H.draw(false), '... for the session')
T.done('test_navhud')
