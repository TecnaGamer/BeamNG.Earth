-- luajit mod/tests/test_busline.lua  (driving a real bus line: busline.lua's stops served, missed and skipped, the line
-- on the city bus's signs; the user, 2026-11-17: "yes start the bus lines")
local T = dofile((arg[0]:match('^(.*)[/\\]') or '.') .. '/testlib.lua')
local dir = arg[0]:match('^(.*)[/\\]') or '.'
dofile(dir .. '/stubs.lua')

local B = require('beamngEarth/busline')
B.log = function() end

-- a world where lat/lon are metres (lat * 1000 = y), a bus the test moves, and what the bus and the player hear
local pos, vel, jbeam, cmds, said, routed, cleared = { x = 0, y = 0, z = 5 }, { x = 0, y = 0, z = 0 }, 'citybus', {}, {}, {}, 0
serialize = function() return '{}' end
local veh = { getPosition = function() return pos end, getVelocity = function() return vel end,
  getJBeamFilename = function() return jbeam end, getID = function() return 7 end,
  queueLuaCommand = function(_, s) cmds[#cmds + 1] = s end }
B.vehicle = function() return veh end
B.api = function() return { toGame = function(lat, lon) return lon * 1000, lat * 1000, 0 end,
  position = function() return 0, 0 end } end
B.gps = function() return { setRoute = function(p, profile) routed[#routed + 1] = p; routed.profile = profile end,
  profile = function() return routed.profile end, metric = function() return true end,
  clear = function() cleared = cleared + 1; routed.profile = nil end } end
local hookUpdates = 0
extensions = { hookUpdate = function(name) if name == 'onUpdate' then hookUpdates = hookUpdates + 1 end end }
B.say = function(t) said[#said + 1] = t end
local function lastSaid() return said[#said] or '' end
local function heard(event) local n = 0 for _, c in ipairs(cmds) do if c:find(event, 1, true) then n = n + 1 end end return n end

local function line()
  return { id = 42, ref = '64', from = 'Vasaplatsen', to = 'Fyrktorget', colour = '#007f52', near_i = 0, stops = {
    { name = 'Vasaplatsen', lat = 0, lon = 0, on_road = true },
    { name = 'Kapellplatsen', lat = 0.2, lon = 0, on_road = true },
    { name = 'Chalmers', lat = 0.4, lon = 0, on_road = false },
    { name = 'Wavrinskys Plats', lat = 0.6, lon = 0, on_road = true },
    { name = 'Fyrktorget', lat = 0.8, lon = 0, on_road = true } } }
end
local function at(y, moving) pos = { x = 0, y = y, z = 5 }; vel = { x = 0, y = moving and 10 or 0, z = 0 } end
local function wait(s) for _ = 1, math.floor(s / B.TICK_S + 0.5) do B.step(B.TICK_S) end end
local function doors(open) B.onBusUpdate({ event = 'onTriggerTick', triggerName = B.triggerName(B.running().line,
  B.running().idx), bus_dooropen = open }) end

-- off (window shut, no lookup, no line): no per-frame hook at all
T.check(B.onUpdate == nil and hookUpdates == 0, 'off: no per-frame hook')

-- the line on the signs: destination folded to ASCII, the next stops in order
T.check(B.ascii('Östra Sjukhuset') == 'Ostra Sjukhuset', 'the destination sign has no Ö')
T.check(B.start(line()), 'start')
T.check(type(B.onUpdate) == 'function' and hookUpdates == 1, 'a line driven: the hook is on')
T.check(heard('bus_setLineInfo') == 1, 'the line went to the bus')
local info = B.lineInfo(B.running(), 5)
T.check(info.routeID == '64' and info.direction == 'Fyrktorget' and info.routeColor == '#007f52', 'route, sign, colour')
T.check(#info.tasklist == 5 and info.tasklist[2][2] == 'Kapellplatsen' and info.tasklist[2][3][2] == 200,
  'stops in order, at their places')
T.check(#routed[1] == 5 and routed[1][1].name == 'Vasaplatsen', 'the GPS through the stops')
T.check(routed.profile == 'bus', 'routed as a bus drives')

-- a bus standing at the stop with the doors shut: not yet; doors open DWELL_S: served
at(5, false) wait(1)
T.check(B.running().served == 0, 'doors shut: not served')
doors(true) wait(B.DWELL_S)
T.check(B.running().served == 1 and heard('bus_onAtStop') == 1, 'doors open, standing: served')
T.check(lastSaid():find('Vasaplatsen', 1, true), 'said the stop')
at(B.STOP_RADIUS_M + B.LEAVE_M + 1, true) wait(0.25)
T.check(B.running().idx == 2 and heard('bus_onDepartedStop') == 1, 'left it: next stop')
T.check(heard('bus_setLineInfo') == 2 and #B.lineInfo(B.running(), 5).tasklist == 4, 'the signs from the next stop on')

-- on the way to the sign: the bus passes the stop's point and stops 24 m beyond it (Västtrafik's point for
-- Grönsakstorget B is 24 m from OpenStreetMap's stop); just outside the radius it has not left yet
at(200 - B.STOP_RADIUS_M + 1, true) wait(0.25)
at(200 + B.STOP_RADIUS_M + B.LEAVE_M - 1, true) wait(0.25)
T.check(B.running().idx == 2 and B.running().missed == 0, 'within the margin: the stop is still ahead')

-- driving through a stop without stopping: missed
at(200, true) wait(0.5) at(200 + B.STOP_RADIUS_M + B.LEAVE_M + 1, true) wait(0.25)
T.check(B.running().missed == 1 and B.running().idx == 3 and lastSaid():find('Missed stop: Kapellplatsen', 1, true),
  'drove through: missed')

-- at a later stop without reaching this one (a platform-only stop, its wider radius): the ones before are missed
at(600, true) wait(0.25)
T.check(B.running().idx == 4 and B.running().missed == 2, 'at the next stop: Chalmers missed')
T.check(B.PLATFORM_RADIUS_M > B.STOP_RADIUS_M, 'a platform-only stop counts from farther')

-- the last stop: done, the GPS cleared
at(600, false) doors(true) wait(B.DWELL_S) at(700, true) wait(0.25)
at(800, false) doors(true) wait(B.DWELL_S)
at(900, true) wait(0.25)
T.check(B.running() == nil and cleared == 1, 'line done')
T.check(B.onUpdate == nil, 'line done: the hook is gone')
T.check(lastSaid():find('Served: 3 of 5, missed: 2', 1, true), 'the summary: ' .. lastSaid())

-- any other car: standing is enough
jbeam = 'etk800'
T.check(B.start(line(), 1), 'start in a car')
at(0, false) wait(B.DWELL_S)
T.check(B.running().served == 1, 'a car: standing serves the stop')
B.stop()
T.check(B.running() == nil, 'stopped')

-- the player's own GPS destination, set while a line is driven, is left alone: no re-route over it, not cleared
jbeam = 'citybus'
B.start(line(), 1)
local n, c = #routed, cleared
routed.profile = nil            -- (gps.setDestination: gps.profile() is no longer 'bus')
at(0, false) doors(true) wait(B.DWELL_S) at(100, true) wait(0.25)
T.check(B.running().idx == 2 and #routed == n, 'the next stop: the player\'s own route stays')
B.stop()
T.check(cleared == c, 'the line stopped: the player\'s own route stays')

-- a mission has the bus to itself
B.start(line(), 1)
B.onAnyMissionChanged('stopped')
T.check(B.running() ~= nil, 'a mission ended: nothing')
B.onAnyMissionChanged('started')
T.check(B.running() == nil and B.onUpdate == nil, 'a mission started: the line is over')

-- public map text on the bus's screen, which takes the number and the destination as HTML
local evil = line()
evil.ref, evil.to = '6<img src=x onerror=alert(1)>', '[AIR]<b>Östra</b> & "co"'
B.start(evil, 1)
local signs = B.lineInfo(B.running(), 5)
T.check(not (signs.routeID .. signs.direction):find('[<>&"%[%]]'), 'no markup on the signs: ' .. signs.direction)
T.check(signs.direction:find('Ostra', 1, true), 'the destination itself is there')
T.check(not lastSaid():find('<', 1, true), 'none in the toast')
evil.ref = '東京'
T.check(B.lineInfo(B.running(), 5).routeID == '?', 'a number the sign has no letters for')
evil.to = 'Красная площадь'
T.check(B.lineInfo(B.running(), 5).direction == '-', 'a destination the sign has no letters for: never empty')
B.stop()

-- the lines' answer: only the one asked for
B._reset()
local asked = {}
at(0, false)
B.core = function() return { requestBusLines = function(id, la, lo) asked[#asked + 1] = id return true end } end
B.open()
T.check(#asked == 0 and type(B.onUpdate) == 'function', 'opening the window asks nothing')
at(0, true)
T.check(not B.request() and #asked == 0 and select(2, B.lines()):find('Stop the car', 1, true), 'driving: not asked, said why')
at(0, false)
T.check(B.request(), 'asked')
T.check(not B.request() and #asked == 1, 'repeated clicks keep the pending lookup')
B.onLines({ id = 999, lines = { line() } })
T.check(B.lines() == nil, 'another answer: ignored')
B.onLines({ id = asked[1], lines = { line() }, attribution = 'x' })
T.check(#B.lines() == 1, 'the answer')
for reason, words in pairs({ offline = 'No internet', limited = 'Too many', busy = 'busy or down', failed = 'could not', other = 'could not' }) do
  B.request()
  B.onLines({ id = asked[#asked], lines = {}, error = 'FetchFailed: raw', reason = reason })
  local said_ = select(2, B.lines())
  T.check(said_:find(words, 1, true) and not said_:find('raw', 1, true), reason .. ': ' .. said_)
end
B.toggle()
T.check(B.onUpdate == nil, 'the window shut again: no hook')
B.core = function() return { requestBusLines = function() return false end } end
T.check(not B.request() and select(2, B.lines()):find('not connected', 1, true), 'not connected: said')

-- a lookup that is never answered must not leave the window stuck (2026-11-18: asked an older server without bus
-- lines, then the server restarted: "Finding bus lines" for good, and Find lines here did nothing), nor be sent again
-- without the button
B._reset()
local session = 's1'
asked = {}
B.core = function() return { requestBusLines = function(id) asked[#asked + 1] = id return true end,
  _state = function() return { sessionId = session, inOurLevel = true } end } end
T.check(B.request() and type(B.onUpdate) == 'function', 'asked the first server')
B.onUpdate(B.REQUEST_TIMEOUT_S - 1)
T.check(select(3, B.lines()) and not B.request() and #asked == 1, 'still waiting: no second lookup')
T.check(B.REQUEST_TIMEOUT_S > 4 + 30, 'the wait covers the server\'s one request')
B.onUpdate(1)
local _, err, busy = B.lines()
T.check(not busy and err and err:find('No answer', 1, true) and B.onUpdate == nil, 'no answer in time: given up, said')
T.check(B.request() and #asked == 2, 'Find lines here works again')
B.open()
session = 's2'
B.onUpdate(0.1)
T.check(not select(3, B.lines()) and #asked == 2, 'the server restarted, window open: not asked again by itself')
T.check(B.request() and #asked == 3, 'the button asks the new server')
B.onLines({ id = asked[2], lines = { line() } })
T.check(B.lines() == nil, "the old server's answer: ignored")
B.onLines({ id = asked[3], lines = { line() } })
T.check(#B.lines() == 1 and not select(3, B.lines()), "the new server's answer")
B._reset()

-- the window: drawn from what there is, its buttons
local texts, press = {}, nil
ui_imgui = { BoolPtr = function(v) return { [0] = v } end, ImVec2 = function() end, SetNextWindowSize = function() end,
  Begin = function() return true end, End = function() end, SameLine = function() end, Separator = function() end,
  TextUnformatted = function(s) texts[#texts + 1] = s end, Button = function(s) return press and s:find(press, 1, true) ~= nil end }
B.open()
press = '###busFind'
B.onUpdate(0.01)
T.check(#asked == 4, 'the button asks')
press = nil
B.onLines({ id = asked[4], lines = { line() }, attribution = 'credit' })
press = '###busDrive1'
texts = {}
B.onUpdate(0.01)
T.check(B.running() ~= nil and table.concat(texts, '|'):find('credit', 1, true), 'Drive starts the line; the credit is shown')
press = '###busStop'
B.onUpdate(0.01)
T.check(B.running() == nil, 'Stop driving the line')
ui_imgui, press = nil, nil
B._reset()

-- other buses: the Cycjos Capsule by name; any vehicle whose controller answers the trigger tick
B._reset()
jbeam = 'capsule'
T.check(B.start(line(), 1) and B.running().bus, 'the Capsule is a bus')
B.stop()
jbeam = 'somebus'
T.check(B.start(line(), 1) and not B.running().bus, 'an unknown model: not a bus yet')
at(0, false) doors(false)
T.check(B.running().bus and not B.running().doors, 'it answered with its doors: a bus, doors shut')
wait(B.DWELL_S)
T.check(B.running().served == 0, 'a bus that answered: standing is not enough, the doors must open')
B.stop()
jbeam = 'citybus'
B._reset()

-- leaving the level ends the run, forgets the lines and the pending lookup, and keeps the old line off the next
-- level's vehicles (review of PR #1483: the extension stays loaded across levels)
local level = true
asked = {}
B.core = function() return { requestBusLines = function(id) asked[#asked + 1] = id return true end,
  _state = function() return { sessionId = 's', inOurLevel = level } end } end
T.check(B.request() and B.start(line(), 1), 'a run and a lookup under way')
local sent = heard('bus_setLineInfo')
B.onClientEndMission()
T.check(B.running() == nil and B.lines() == nil and not select(3, B.lines()), 'mission end: run, lines, lookup gone')
B.onLines({ id = asked[1], lines = { line() } })
T.check(B.lines() == nil, 'the late answer to the old lookup: ignored')
level = false
B.start(line(), 1)
sent = heard('bus_setLineInfo')
B.onVehicleSwitched()
B.onVehicleSpawned(7)
T.check(heard('bus_setLineInfo') == sent, 'another level: no line sent to its vehicles')
local idx = B.running().idx
B.onUpdate(B.TICK_S * 4)
T.check(B.running().idx == idx and B.running().time == 0, 'another level: the run does not tick')
level = true
B.onVehicleSwitched()
T.check(heard('bus_setLineInfo') == sent + 1, 'back in the level: the line goes to the bus')
B._reset()

T.done('test_busline')
