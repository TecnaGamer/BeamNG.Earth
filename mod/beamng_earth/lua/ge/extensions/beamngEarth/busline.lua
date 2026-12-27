-- Drive a real bus line (GE extension beamngEarth_busline; GitHub #1363 "Bus routes missions in city"; the user,
-- 2026-11-17: "yes start the bus lines"). The lines near the player come from OpenStreetMap through the server
-- (buslines.py: number, colour, destination, stops in order). Picking one puts it on the city bus's own displays (the
-- stock citybus controller's bus_setLineInfo: the destination sign, the next-stops screen) and routes the GPS through
-- the stops ahead. A stop counts as served when the bus stands at it with its doors open for DWELL_S (any other car:
-- standing); driving past it is a missed stop. The bus hears the stock stop events (bus_onAtStop,
-- bus_onDepartedStop), so its stop screen moves on as in the game's own bus routes.
--
-- Open: the radial menu's Other ring ("Bus lines"), the input action beamngEarth_busLines, or
-- beamngEarth_busline.open() in the console. While the window is shut, nothing is looked up and no line is driven there is
-- no per-frame hook at all (refreshHooks). OpenStreetMap's public server is asked only by the Find lines here button, with
-- the car standing (docs/ARCHITECTURE.md): never by opening the window, by itself again, or while driving.
local i18n = require('beamngEarth/i18n')
local M = {}

M.STOP_RADIUS_M = 30        -- m (level) from a stop on the road the bus is at the stop: Västtrafik's points are 1-24 m
                            -- from OpenStreetMap's stop (where the sign stands; Göteborg, 2026-11-18), and the bus is 12 m
M.PLATFORM_RADIUS_M = 35    -- ... from a stop mapped only by its platform, which is beside the road
M.LEAVE_M = 20              -- m beyond that radius the bus has left the stop (served or missed); with 18 m and no margin
                            -- a stop cleared on the way to its sign (the user, 2026-11-18)
M.STANDING_MS = 0.5         -- m/s: standing still
M.DWELL_S = 3               -- s standing (doors open, on a bus) for a stop to count
M.TICK_S = 0.25             -- s between two checks while a line is driven
M.SKIP_AHEAD = 3            -- at one of this many later stops: the ones before it were missed
M.ROUTE_AHEAD = 8           -- stops after the next the GPS routes through: 9 and the bus's place, Valhalla's
                            -- most (routing.VALHALLA_MAX_LOCATIONS: "Exceeded max locations: 10", 2026-11-17)
M.REQUEST_TIMEOUT_S = 50    -- s: the server's one request (4 s connect + 30 s read: netfetch's overpass-api.de#bus) and more
M.LOOKUP_MAX_MPS = 1        -- m/s: faster than this is driving: no lookup
M.BUSES = { citybus = true,  -- vehicles with a bus controller (signs, doors): the stock Wentward DT40L
  capsule = true }           -- the Cycjos Capsule (repo mod), its own controller with the stock events
                            -- (any other vehicle that answers bus_onTriggerTick with its doors counts too)
M.TRIGGER = 'bne_bus_'      -- the stops' names on the bus's line (tasklist[i][1])

-- Replaceable for the tests
M.core = function() return rawget(_G, 'beamngEarth_core') end
M.api = function() return rawget(_G, 'beamngEarth_api') end
M.gps = function() return require('beamngEarth/gps') end
M.say = function(text, seconds)
  if ui_message then pcall(ui_message, text, seconds or 6, 'beamngEarthBus') end
end
M.log = function(text) if log then pcall(log, 'I', 'beamngEarth.busline', text) end end
M.vehicle = function() return rawget(_G, 'getPlayerVehicle') and getPlayerVehicle(0) or nil end

local lines, linesError, attribution, pending, nextId = nil, nil, nil, nil, 0
local pendingAge, pendingSession = 0, nil  -- the pending lookup's age (s) and the server session it went to
local run = nil             -- the line being driven: { line, idx, served, missed, inside, dwell, here, time, bus, doors }
local tick = 0
local winOpen = false
local refreshHooks          -- (below: the per-frame hook only while something here needs it)

-- text in the player's language; english: the same with its {parameters}, for a missing catalog
local function tr(key, params, english)
  return i18n.t(key, params, (english:gsub('{(%w+)}', function(k) return tostring((params or {})[k] or '') end)))
end
-- a toast (the game reads them as markup: map names shown as written)
local function say(text, seconds) M.say(i18n.literal(text), seconds) end

-- The destination sign draws from a sprite atlas of ASCII letters (citybusDestinationDisplay.html): å ä ö é ... as
-- their base letters there; the stop screen is HTML and keeps the names as they are.
local FOLD = { ['å'] = 'a', ['ä'] = 'a', ['ö'] = 'o', ['Å'] = 'A', ['Ä'] = 'A', ['Ö'] = 'O', ['é'] = 'e', ['É'] = 'E',
  ['ü'] = 'u', ['Ü'] = 'U', ['ø'] = 'o', ['Ø'] = 'O', ['æ'] = 'ae', ['Æ'] = 'AE', ['ß'] = 'ss' }
function M.ascii(s)
  s = tostring(s or '')
  for k, v in pairs(FOLD) do s = s:gsub(k, v) end
  return (s:gsub('[\128-\255]+', ''))
end
-- A line's number or destination for the signs. The bus's stop screen puts both into its page as HTML
-- (citybusStopDisplay.js trustAsHtml, with [AIR] and the like as pictures), and they are public map text: no markup.
function M.sign(s) return (M.ascii(s):gsub('[<>&"\'`%[%]]', '')) end

local function stopName(st) return (st.name ~= nil and st.name ~= '') and st.name or tr('bus.unnamed', nil, 'Stop') end
function M.triggerName(line, i) return M.TRIGGER .. tostring(line.id) .. '_' .. i end

------------------------------------------------------------------------------------------
-- the lines near the player

local function sessionId()
  local core = M.core()
  local ok, st = pcall(function() return core and core._state and core._state() end)
  return ok and st and st.sessionId or nil
end

-- A pending lookup that will never be answered: the server restarted (a new session: a server without bus lines
-- ignored it, or it was lost with the old one) or no answer within REQUEST_TIMEOUT_S. Then the window was stuck on
-- "Finding bus lines" and Find lines here did nothing until Lua reloaded (2026-11-18).
function M.stale()
  if not pending then return false end
  return sessionId() ~= pendingSession or pendingAge >= M.REQUEST_TIMEOUT_S
end

-- The Find lines here button. True when the server was asked.
function M.request()
  if pending and not M.stale() then return false end -- repeated clicks must not start more lookups
  pending = nil
  local function no(text) linesError = text M.log(text) return false end
  local api, core = M.api(), M.core()
  local lat, lon
  if api and api.position then lat, lon = api.position() end
  if not lat or not M.inOurLevel() then return no(tr('bus.notReady', nil, 'Not in the BeamNG.Earth world yet')) end
  local _, _, _, speed = M.busPos()
  if (speed or 0) > M.LOOKUP_MAX_MPS then return no(tr('bus.standStill', nil, 'Stop the car first, then find lines')) end
  nextId = nextId + 1
  if not (core and core.requestBusLines and core.requestBusLines(nextId, lat, lon)) then
    return no(tr('bus.noServer', nil, 'The BeamNG.Earth server is not connected'))
  end
  M.log(string.format('lookup %d (session %s)', nextId, tostring(sessionId())))
  pending, linesError, lines = nextId, nil, nil
  pendingAge, pendingSession = 0, sessionId()
  refreshHooks()
  return true
end

-- Why the server had no lines (buslines.LookupFailed's reason), in the player's language
local function reasonText(reason)
  if reason == 'offline' then return tr('bus.offline', nil, 'No internet connection: the bus lines could not be looked up') end
  if reason == 'limited' then return tr('bus.limited', nil, 'Too many lookups for now: try again later') end
  if reason == 'busy' then return tr('bus.busy', nil, "OpenStreetMap's server is busy or down: try again in a few minutes") end
  return tr('bus.failed', nil, 'The bus lines could not be looked up')
end

function M.onLines(msg)
  if type(msg) ~= 'table' then return end
  M.log(string.format('answer %s: %d lines%s%s', tostring(msg.id), type(msg.lines) == 'table' and #msg.lines or -1,
    msg.error and (', error ' .. tostring(msg.error)) or '', msg.id ~= pending and ' (not the pending one: ignored)' or ''))
  if msg.id ~= pending then return end
  pending = nil
  lines = type(msg.lines) == 'table' and msg.lines or {}
  linesError = msg.error and reasonText(msg.reason) or nil
  attribution = msg.attribution
  refreshHooks()
end

function M.lines() return lines, linesError, pending ~= nil end

------------------------------------------------------------------------------------------
-- driving a line

-- The stop's x, y in the game (nil before the world is there); z: the bus's own, for the bus's 75 m approach check
local function gamePos(st, z)
  local api = M.api()
  if not (api and api.toGame) then return nil end
  local x, y = api.toGame(st.lat, st.lon, 0)      -- (not 'api and api.toGame(...)': that keeps only x)
  if not x then return nil end
  return x, y, z
end

function M.busPos()
  local veh = M.vehicle()
  if not veh then return nil end
  local p = veh:getPosition()
  local v = veh.getVelocity and veh:getVelocity() or nil
  local speed = v and math.sqrt(v.x * v.x + v.y * v.y + v.z * v.z) or 0
  return p.x, p.y, p.z, speed, veh
end

local function vehCommand(veh, event, data)
  if veh and veh.queueLuaCommand and serialize then
    veh:queueLuaCommand('controller.onGameplayEvent(' .. string.format('%q', event) .. ',' .. serialize(data) .. ')')
  end
end

-- The line on the bus's displays, from the next stop on (the stock bus_setLineInfo resets its stop count: the list
-- it gets always starts at the next stop)
function M.lineInfo(r, z)
  local tasks = {}
  for i = r.idx, #r.line.stops do
    local st = r.line.stops[i]
    local x, y = gamePos(st, z)
    tasks[#tasks + 1] = { M.triggerName(r.line, i), stopName(st), { x or 0, y or 0, z or 0 } }
  end
  local ref, to = M.sign(r.line.ref), M.sign(r.line.to)
  -- (never an empty direction: the stop screen would keep the line's before it, or "Not in Service")
  return { routeID = ref ~= '' and ref or '?', direction = to:find('%S') and to or '-', routeColor = r.line.colour,
           variance = tostring(r.line.id), tasklist = tasks }
end

local function sendLine()
  if not run then return end
  local _, _, z, _, veh = M.busPos()
  vehCommand(veh, 'bus_setLineInfo', M.lineInfo(run, z))
end

local function route()
  if not run then return end
  local pts = {}
  for i = run.idx, math.min(#run.line.stops, run.idx + M.ROUTE_AHEAD) do
    local st = run.line.stops[i]
    pts[#pts + 1] = { lat = st.lat, lon = st.lon, name = stopName(st) }
  end
  local gps = M.gps()
  if gps and #pts > 0 then
    gps.setRoute(pts, 'bus')                     -- (Valhalla's bus route: the bus-only streets a car may not use)
  end
end

-- Whether the GPS still has this line's route: the player's own destination, or none, set since is left alone
local function gpsOurs()
  local gps = M.gps()
  return gps and gps.profile and gps.profile() == 'bus' and gps or nil
end

local function isBus()
  local veh = M.vehicle()
  return M.BUSES[veh and veh.getJBeamFilename and veh:getJBeamFilename() or ''] == true
end

function M.start(line, from)
  if type(line) ~= 'table' or type(line.stops) ~= 'table' or #line.stops < 2 then return false end
  run = { line = line, idx = math.max(1, math.min(#line.stops, from or line.near_i and line.near_i + 1 or 1)),
          served = 0, missed = 0, inside = false, dwell = 0, here = false, time = 0, bus = isBus(), doors = false }
  tick = 0
  sendLine()
  route()
  refreshHooks()
  local text = tr('bus.started', { line = line.ref, destination = line.to, name = stopName(line.stops[run.idx]) },
    'Line {line} to {destination}. First stop: {name}')
  if not run.bus then text = text .. '\n' .. tr('bus.needsBus', nil, 'A city bus shows the line on its signs') end
  say(text, 8)
  return true
end

local function ended()
  run = nil
  local gps = gpsOurs()
  if gps then gps.clear() end
  refreshHooks()
end

function M.stop() if run then ended() end end

function M.running() return run end

local function finish()
  local r = run
  ended()
  say(tr('bus.done', { line = r.line.ref, destination = r.line.to, served = r.served, total = r.served + r.missed,
    missed = r.missed, time = string.format('%d:%02d', math.floor(r.time / 60), math.floor(r.time % 60)) },
    'Line {line} to {destination} done. Served: {served} of {total}, missed: {missed}, time: {time}'), 12)
end

-- Leave stop idx (served or missed), on to the next
local function advance(veh, missed)
  local st = run.line.stops[run.idx]
  vehCommand(veh, 'bus_onDepartedStop', { triggerName = M.triggerName(run.line, run.idx) })
  if missed then
    run.missed = run.missed + 1
    say(tr('bus.missed', { name = stopName(st) }, 'Missed stop: {name}'), 5)
  end
  run.idx, run.inside, run.dwell, run.here, run.doors = run.idx + 1, false, 0, false, false
  if run.idx > #run.line.stops then finish() return end
  sendLine()
  if gpsOurs() then route() end
end

local function radius(st) return st.on_road == false and M.PLATFORM_RADIUS_M or M.STOP_RADIUS_M end

-- One check (every TICK_S while a line is driven): at the stop, standing, doors; past it; at a later one
function M.step(dt)
  if not run then return end
  run.time = run.time + dt
  local x, y, z, speed, veh = M.busPos()
  if not x then return end
  local st = run.line.stops[run.idx]
  local sx, sy = gamePos(st, z)
  if not sx then return end
  local d = math.sqrt((sx - x) ^ 2 + (sy - y) ^ 2)
  if d <= radius(st) then
    run.inside = true
    local name = M.triggerName(run.line, run.idx)
    vehCommand(veh, 'bus_onTriggerTick', { triggerName = name })     -- the bus answers with its doors (onBusUpdate)
    if not run.here and speed < M.STANDING_MS and (run.doors or not run.bus) then
      run.dwell = run.dwell + dt
      if run.dwell >= M.DWELL_S then
        run.here, run.served = true, run.served + 1
        vehCommand(veh, 'bus_onAtStop', { triggerName = name })
        say(tr('bus.served', { name = stopName(st), index = run.idx, total = #run.line.stops },
          '{name}: stop {index} of {total}'), 4)
      end
    elseif not run.here then
      run.dwell = 0
    end
    return
  end
  if run.inside and d <= radius(st) + M.LEAVE_M then return end      -- just outside: not left yet
  if run.inside then advance(veh, not run.here) return end
  for k = run.idx + 1, math.min(#run.line.stops, run.idx + M.SKIP_AHEAD) do
    local s2 = run.line.stops[k]
    local kx, ky = gamePos(s2, z)
    if kx and math.sqrt((kx - x) ^ 2 + (ky - y) ^ 2) <= radius(s2) then
      while run and run.idx < k do advance(veh, true) end
      return
    end
  end
end

-- The bus's answer to bus_onTriggerTick (the stock citybus controller: extensions.hook('onBusUpdate', ...))
function M.onBusUpdate(state)
  if run and type(state) == 'table' and state.event == 'onTriggerTick'
     and state.triggerName == M.triggerName(run.line, run.idx) then
    run.bus = true                  -- it answered: a bus controller, whatever the model (from now on its doors count)
    run.doors = state.bus_dooropen == true
  end
end

-- Whether the BeamNG.Earth level is the one loaded (core's state; true where core does not say: a test's stub)
function M.inOurLevel()
  local core = M.core()
  local ok, st = pcall(function() return core and core._state and core._state() end)
  if not (ok and type(st) == 'table') then return true end
  return st.inOurLevel ~= false
end

-- The world moved (a rebase) or the player took another car: the stops' places on the bus again
function M.onBeamNGEarthRebased() sendLine() end
function M.onVehicleSwitched() if run and M.inOurLevel() then run.bus = isBus() sendLine() end end
function M.onVehicleSpawned(vid)
  local veh = M.vehicle()
  if run and M.inOurLevel() and veh and veh.getID and veh:getID() == vid then run.bus = isBus() sendLine() end
end

-- Leaving the level: the extension stays loaded across levels (manual mode) and core resets the GPS at mission end,
-- so the run, the lines found and the pending lookup go too; a late answer to that lookup is then no one's (onLines
-- ignores an id that is not pending) and no vehicle of the next level gets the old line (review of PR #1483)
function M.onClientEndMission()
  pcall(M.stop)
  M._reset()
end
-- A mission (the game's own bus routes among them) has the bus's signs and stops to itself
function M.onAnyMissionChanged(state) if state == 'started' then M.stop() end end

-- A city bus in place of the player's car (the stock replaceVehicle), the line on its signs once it is there
function M.getBus()
  local cv = rawget(_G, 'core_vehicles')
  if cv and cv.replaceVehicle then pcall(cv.replaceVehicle, 'citybus', {}) end
end

------------------------------------------------------------------------------------------
-- the window

function M.open() winOpen = true refreshHooks() end
function M.toggle() winOpen = not winOpen refreshHooks() end

local function distance(m)
  local gps = M.gps()
  if gps and gps.metric and not gps.metric() then return string.format('%d ft', math.floor(m / 0.3048 + 0.5)) end
  return string.format('%d m', math.floor(m + 0.5))
end
local function lineText(l) return tr('bus.line', { line = l.ref, destination = l.to }, 'Line {line} to {destination}') end

local function draw()
  local im = rawget(_G, 'ui_imgui')
  if not im then return end
  local function text(s) im.TextUnformatted(s) end
  local p = im.BoolPtr(true)
  im.SetNextWindowSize(im.ImVec2(460, 420), im.Cond_FirstUseEver)
  if im.Begin(tr('bus.title', nil, 'Bus lines') .. '###beamngEarthBus', p) then
    if run then
      text(lineText(run.line))
      text(tr('bus.nextStop', { name = stopName(run.line.stops[run.idx]), index = run.idx, total = #run.line.stops },
        'Next stop: {name} ({index} of {total})'))
      text(tr('bus.tally', { served = run.served, missed = run.missed }, 'Served: {served}, missed: {missed}'))
      if im.Button(tr('bus.stopLine', nil, 'Stop driving the line') .. '###busStop') then M.stop() end
      im.Separator()
    end
    if im.Button(tr('bus.find', nil, 'Find lines here') .. '###busFind') then M.request() end
    im.SameLine()
    if im.Button(tr('bus.getBus', nil, 'Get a city bus') .. '###busGet') then M.getBus() end
    if pending then text(tr('bus.finding', nil, 'Finding bus lines ...'))
    elseif linesError then text(linesError)
    elseif not lines then text(tr('bus.findHelp', nil, 'Asks OpenStreetMap once for the bus lines near you. Stop the car first.'))
    elseif #lines == 0 then text(tr('bus.none', nil, 'No bus lines mapped here')) end
    if lines and lines[1] and lines[1].saved then        -- (buslines._nearby: an earlier lookup's)
      text(tr('bus.saved', nil, 'OpenStreetMap could not be asked: lines from an earlier lookup near here'))
    end
    for i, l in ipairs(lines or {}) do
      local st = l.stops[(l.near_i or 0) + 1]
      if im.Button(tr('bus.drive', nil, 'Drive') .. '###busDrive' .. i) then M.start(l) end
      im.SameLine()
      local head = l.mode == 'trolleybus' and tr('bus.trolleybus', { line = l.ref }, 'Trolleybus {line}') or l.ref
      text(head .. '  ' .. l.from .. ' - ' .. l.to)
      text('      ' .. tr('bus.nearest', { stops = #l.stops, name = st and stopName(st) or '-', distance = distance(l.near_m or 0) },
        'Stops: {stops}, nearest: {name} ({distance})'))
    end
    if attribution then im.Separator() text(attribution) end
  end
  im.End()
  if not p[0] then winOpen = false end
end

local function update(dtReal)
  local dt = dtReal or 0
  if pending then
    pendingAge = pendingAge + dt
    if M.stale() then           -- (never asked again by itself)
      M.log('lookup ' .. tostring(pending) .. ' given up')
      pending = nil
      linesError = tr('bus.noAnswer', nil, 'No answer from the BeamNG.Earth server: try again')
    end
  end
  if winOpen then draw() end
  if run and M.inOurLevel() then
    tick = tick + dt
    if tick >= M.TICK_S then
      local d = tick
      tick = 0
      M.step(d)
    end
  end
  refreshHooks()
end

-- The per-frame hook only while the window is open, a lookup is under way or a line is driven (as airtraffic.lua's)
function refreshHooks()
  local want = (winOpen or pending ~= nil or run ~= nil) and update or nil
  if want == M.onUpdate then return end
  M.onUpdate = want
  local ext = rawget(_G, 'extensions')
  if ext and type(ext.hookUpdate) == 'function' then pcall(ext.hookUpdate, 'onUpdate') end
end

-- The radial menu's entry: beside Nearest station in the stock "Other" ring (finder.lua)
function M.onQuickAccessLoaded()
  local qa = rawget(_G, 'core_quickAccess')
  if not (qa and qa.addEntry) then return end
  qa.addEntry({ level = '/root/sandbox/other/', uniqueID = 'beamngEarthBusLines', generator = function(entries)
    local core = M.core()
    local ok, st = pcall(function() return core and core._state and core._state() end)
    if not (ok and st and st.inOurLevel) then return end
    table.insert(entries, { title = tr('bus.title', nil, 'Bus lines'), icon = 'road', uniqueID = 'beamngEarthBusLinesOpen',
      desc = tr('bus.help', nil, "Drive a real bus line from here: its stops in order, shown on the city bus's signs"),
      onSelect = function() M.open() return { 'hide' } end })
  end })
end
M.onExtensionLoaded = function() M.onQuickAccessLoaded() end

function M._reset()
  lines, linesError, attribution, pending, run, tick, winOpen = nil, nil, nil, nil, nil, 0, false
  pendingAge, pendingSession = 0, nil
  refreshHooks()
end

return M
