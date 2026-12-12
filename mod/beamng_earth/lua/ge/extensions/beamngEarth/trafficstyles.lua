-- Traffic Driver Styles (singleplayer): every traffic driver drives to its own style instead of exactly at the limit.
--   calm      at the limit, some a little under it
--   normal    a few km/h over it (up to +19 km/h)
--   reckless  as fast as its car goes
-- The limit is the road's posted one (BeamNG.Earth's map: OpenStreetMap maxspeed), else the road's speed limit in the
-- game's road graph (the one the traffic keeps to anyway). The game's AI still does the driving: it slows for bends,
-- junctions, traffic lights and the cars ahead; this mod only sets each car's speed cap (ai.setSpeedMode "limit",
-- "off" for the reckless) and its aggression (how hard it accelerates, brakes and corners), twice a second.
-- Only cars that just drive along are touched (role standard, no action: not the police, not a chase or a flight).
--
-- The window: Ctrl+Alt+D (the "traffic driver styles window" binding, Options > Controls, Gameplay; a combination
-- free in the stock keyboard map and BeamNG.Earth's, like the air traffic's Ctrl+Alt keys), or the console:
--   extensions.beamngEarth_trafficstyles.toggleWindow()
-- Settings are kept in settings/trafficDriverStyles.json in the user folder.
--
-- Built into BeamNG.Earth (extension beamngEarth_trafficstyles; it began as the add-on Traffic Driver Styles): OFF by
-- default, switched by the settings page's trafficStyles (settings.lua M.APPLY -> setEnabled); the window's own "On"
-- writes the same setting. Its other settings stay in its own file for now (the add-on's players keep theirs).
-- Off, it changes nothing: no per-frame hook (refreshHooks, as airtraffic.lua), no wrapper, no tuning, no in-car patch,
-- no mod car, no log, and the window key only says where to switch it on. Switched off (or unloaded), everything it
-- changed is put back at once (restoreAll).
local M = {}

local S = require('beamngEarth/trafficstyles/styles')
local LOG = require('beamngEarth/trafficstyles/logger')
local CAM = require('beamngEarth/trafficstyles/cameras')
local LN = require('beamngEarth/trafficstyles/lanes')
local SIG = require('beamngEarth/trafficstyles/sighook')
local SIG_HOOK, SIG_UNHOOK = SIG.HOOK, SIG.UNHOOK
local MC = require('beamngEarth/trafficstyles/modcars')
local OB = require('beamngEarth/trafficstyles/obstacles')
-- Mod cars in the traffic (modcars.lua): ids (id -> {model, config, tries, checkAt}), the one being spawned, when next
local modCars = { ids = {}, spawning = nil, nextAt = nil, list = nil }
local modCarsAt = 0
local im = ui_imgui

local SETTINGS_FILE = 'settings/trafficDriverStyles.json'
local TICK_S = 0.5           -- every car's cap checked this often ...
local RESEND_S = 4           -- ... and sent again this often even unchanged (a respawn or a role puts "legal" back)
local MIN_CHANGE = 0.4       -- m/s: a cap closer than this to the one sent is not sent again
local LABEL_M = 180          -- labels over the cars this close to the camera

local st = S.merge(nil)      -- the settings
local cars = {}              -- id -> { d (the driver), respawn, sent, sentMode, at, cap, limit }
local patched = {}           -- id -> true: the soft launch (MC.SOFT_LAUNCH / NO_LAUNCH) put into its vehicle Lua
local sigHooked = {}         -- id -> true: the traffic-light wrapper (sighook.lua) sent into its vehicle Lua; kept apart
                             -- from the driver records, so it is taken out whatever became of the record
local hooked = nil           -- the per-frame hook and the events in place (refreshHooks)
local restoreAll, refreshHooks
local hookFns = {}           -- the hooks refreshHooks puts in place while on
local timer, clock = 0, 0
local earthOff = false       -- (BeamNG.Earth's own speeding switched off by this mod)
local win = nil              -- imgui window state

local function loadSettings()
  local ok, saved = pcall(jsonReadFile, SETTINGS_FILE)
  st = S.merge(ok and saved or nil)
end

local function saveSettings()
  local out = {}
  for _, k in ipairs(S.SAVED_KEYS) do out[k] = st[k] end
  pcall(jsonWriteFile, SETTINGS_FILE, out, true)
end

------------------------------------------------------------------------------------------------------------------------
-- The road

local function edgeOf(nodes, a, b)
  local na, nb = nodes[a], nodes[b]
  return (na and na.links and na.links[b]) or (nb and nb.links and nb.links[a]) or nil
end

-- An edge's limit (m/s): its posted limit (BeamNG.Earth: > 0 the sign, < 0 the road class's default), else the
-- road graph's speed limit. nil: none known.
local function limitOf(e)
  if not e then return nil end
  local posted = tonumber(e.posted)
  if posted and posted ~= 0 then return math.abs(posted) end
  local v = tonumber(e.speedLimit)
  if v and v > 0 and v < 200 then return v end
  return nil
end

-- The lowest cap ahead along the road (n1 -> n2, the way the car goes), up to look metres: the straightest way on at
-- every junction (where no way goes on fairly straight the look stops: a turn the AI may or may not take).
-- -> the lowest cap, the metres to it | nil
local function lowestAhead(nodes, d, pos, n1, n2, look, wf)
  local a, b = nodes[n1], nodes[n2]
  if not (a and b and a.pos and b.pos) then return nil end
  local dist = math.sqrt((b.pos.x - pos.x) ^ 2 + (b.pos.y - pos.y) ^ 2)
  local dx, dy = b.pos.x - a.pos.x, b.pos.y - a.pos.y
  local l = math.sqrt(dx * dx + dy * dy)
  if l < 0.1 then return nil end
  dx, dy = dx / l, dy / l
  local prev, cur = n1, n2
  local best, bestAt = nil, nil
  for _ = 1, 40 do
    if dist >= look then break end
    local node = nodes[cur]
    if not (node and node.links and node.pos) then break end
    local nextId, nextDot, ndx, ndy, nl = nil, 0.6, 0, 0, 0
    for id, e in pairs(node.links) do
      local o = nodes[id]
      if id ~= prev and o and o.pos and not (e.oneWay and e.inNode == id) then
        local ex, ey = o.pos.x - node.pos.x, o.pos.y - node.pos.y
        local el = math.sqrt(ex * ex + ey * ey)
        if el > 0.1 then
          local dot = (ex * dx + ey * dy) / el
          if dot > nextDot then nextId, nextDot, ndx, ndy, nl = id, dot, ex / el, ey / el, el end
        end
      end
    end
    if not nextId then break end
    local cap = S.cap(d, limitOf(node.links[nextId]), wf)
    if cap and (not best or cap < best) then best, bestAt = cap, dist end
    prev, cur, dx, dy, dist = cur, nextId, ndx, ndy, dist + nl
  end
  return best, bestAt
end

------------------------------------------------------------------------------------------------------------------------
-- The cars

local function earthApi()
  local api = rawget(_G, 'beamngEarth_api')
  if api and api.version and api.version() == 1 then return api end
  return nil
end

-- The country (ISO code) of BeamNG.Earth's road graph round the player; nil off BeamNG.Earth.
local function earthCountry()
  local ng = package.loaded['beamngEarth/navgraph']
  local ok, g = pcall(function() return ng and ng.graph and ng.graph() end)
  local cc = ok and type(g) == 'table' and g.rules and g.rules.country or nil
  if type(cc) == 'string' and cc:match('^%a%a$') then return cc:upper() end
  return nil
end
M._earthCountry = earthCountry

local function weatherFactor()
  if not st.weather then return 1 end
  local api = earthApi()
  if not (api and api.weather) then return 1 end
  local ok, w = pcall(api.weather)
  if not ok or type(w) ~= 'table' then return 1 end
  return S.weatherFactor(w.rain, w.snow)
end

-- BeamNG.Earth's own speeding traffic (the same caps, a milder spread) is off while this mod drives, back on after.
local function earthSpeeding(wantOff)
  local sp = package.loaded['beamngEarth/speeding']
  if not sp then return end
  if wantOff and sp.ON ~= false then
    sp.ON = false
    earthOff = true
    for _, c in pairs(cars) do c.sent, c.sentMode = nil, nil end    -- (it puts its cars back to "legal": send again)
    return true                                                       -- (just switched: its release comes next frame)
  elseif not wantOff and earthOff then
    sp.ON = true
    earthOff = false
  end
end

-- BeamNG.Earth's own overtaking on multi-lane roads (overtake.lua: one lane shift when held behind a slower car) is off
-- while this mod keeps the lanes, back on after: both shifting one car add up (ai.laneChange moves the plan from where it
-- is), and its pass and this mod's keep move undid each other, a car swaying in its lane.
local earthOvtOff = false
local function earthOvertake(wantOff)
  local ov = package.loaded['beamngEarth/overtake']
  if not ov then return end
  if wantOff and ov.enabled ~= false then
    ov.enabled = false
    earthOvtOff = true
  elseif not wantOff and earthOvtOff then
    ov.enabled = true
    earthOvtOff = false
  end
end
M._earthOvertake = earthOvertake     -- (tests)

-- BeamNG.Earth's navgraph tuned (S.EARTH_TUNING) while wanted, its own values back when not.
local earthOrig = nil
local function earthTune(want)
  local ng = package.loaded['beamngEarth/navgraph']
  if not ng then return end
  if want then
    if not earthOrig then
      earthOrig = {}
      for k in pairs(S.EARTH_TUNING) do earthOrig[k] = ng[k] end
    end
    for k, v in pairs(S.EARTH_TUNING) do
      if k ~= 'AHEAD_M' and ng[k] ~= nil and type(ng[k]) == type(v) and ng[k] ~= v then ng[k] = v end
    end
    -- (how far ahead a car is put back: by how much faster than the traffic the player drives, S.aheadM)
    if type(ng.AHEAD_M) == 'table' then
      local ms = 0
      local pv = be and be.getPlayerVehicleID and getObjectByID(be:getPlayerVehicleID(0)) or nil
      if pv and pv.getVelocity then
        local okV, vel = pcall(pv.getVelocity, pv)
        if okV and vel then ms = math.sqrt(vel.x * vel.x + vel.y * vel.y) end
      end
      local a = S.aheadM(ms)
      if ng.AHEAD_M[1] ~= a[1] or ng.AHEAD_M[2] ~= a[2] then ng.AHEAD_M = a end
    end
  elseif earthOrig then
    for k, v in pairs(earthOrig) do ng[k] = v end
    earthOrig = nil
  end
end
M._earthTune = earthTune     -- (tests)

local function send(id, cmd)
  local obj = getObjectByID(id)
  if obj then obj:queueLuaCommand(cmd) return true end
  return false
end

------------------------------------------------------------------------------------------------------------------------
-- No pop-out: a car the player sees is not taken away. BeamNG.Earth respawns traffic through
-- gameplay_traffic.forceTeleport (cars heading for the end of its road graph, at the loaded ground's edge, or standing
-- still a long time); in the log of 2026-11-29 4 of 33 were 18-205 m in front of the player. Wrapped here: a seen car
-- (S.seen: near the camera, in front of it, no building between) is kept, at most S.POP.MAX_DEFER_S.

local popFirst = {}          -- id -> when its respawn was first held back
local origTeleport = nil
local guardedTeleport

local function seenByCamera(id)
  local cam = rawget(_G, 'core_camera')
  local obj = getObjectByID(id)
  if not (cam and cam.getPosition and cam.getForward and obj) then return false end
  local c, f, p = cam.getPosition(), cam.getForward(), obj:getPosition()
  if not (c and f and p) then return false end
  -- hidden only if rays to both its bottom and its roof hit something well short of it (a building, a hill)
  local occ = nil
  if castRayStatic then
    for _, up in ipairs({ 0.8, 2.2 }) do
      local tx, ty, tz = p.x - c.x, p.y - c.y, p.z + up - c.z
      local len = math.sqrt(tx * tx + ty * ty + tz * tz)
      if len <= 1 or len > S.POP.VIEW_M then occ = nil break end
      local ok, hit = pcall(castRayStatic, c, vec3(tx / len, ty / len, tz / len), len)
      if not (ok and type(hit) == 'number' and hit < len) then occ = nil break end
      occ = math.max(occ or 0, hit)
    end
  end
  -- (and how far it is from the player's car: right beside it, it is seen whatever the camera does)
  local playerD = nil
  local pv = getPlayerVehicle and getPlayerVehicle(0)
  if pv and pv.getPosition then
    local okP, pp = pcall(pv.getPosition, pv)
    if okP and pp then playerD = math.sqrt((p.x - pp.x) ^ 2 + (p.y - pp.y) ^ 2) end
  end
  return S.seen(c, f, p, occ, playerD)
end

-- How far the car is inside BeamNG.Earth's loaded ground (nil: not known).
local function groundEdge(id)
  local tp = package.loaded['beamngEarth/terrainpatch']
  local okB, b = pcall(function() return tp and tp.block and tp.block() end)
  local obj = getObjectByID(id)
  if not (okB and type(b) == 'table' and tonumber(b[1]) and tonumber(b[4]) and obj) then return nil end
  local p = obj:getPosition()
  return p and S.edgeDist(b, p.x, p.y) or nil
end

-- (the log: where a car let go to a respawn was from the camera, if near and in front of it)
local function noteTeleport(id, kind, seen)
  if not st.log then return end
  local cam = rawget(_G, 'core_camera')
  local obj = getObjectByID(id)
  if not (cam and cam.getPosition and cam.getForward and obj) then return end
  local c, f, p = cam.getPosition(), cam.getForward(), obj:getPosition()
  local dx, dy, dz = p.x - c.x, p.y - c.y, p.z - c.z
  local d = math.sqrt(dx * dx + dy * dy + dz * dz)
  if d > 450 or d < 1 then return end
  local cos = (dx * f.x + dy * f.y + dz * f.z) / d
  if cos < 0.2 then return end
  local okE, edge = pcall(groundEdge, id)
  pcall(LOG.note, id, kind, { dCam = math.floor(d), cos = math.floor(cos * 100) / 100, seen = seen == true,
                              edge = okE and edge and math.floor(edge) or nil })
end

-- (a car the traffic has already faded out is invisible: kept, it drove on unseen, a ghost the player and other cars
-- ran into — a mod car for 80 s, the player into it at 3.8 m, in game 2026-11-29 13:24. Such a one always goes.)
local function invisible(id)
  local gt = rawget(_G, 'gameplay_traffic')
  local td = gt and gt.getTrafficData and gt.getTrafficData()[id]
  if type(td) ~= 'table' then return false end
  return td.state == 'queued' or td.state == 'fadeOut' or (tonumber(td.alpha) or 1) < 1
end
M._invisible = invisible     -- (tests)

function guardedTeleport(id, ...)
  if st.noPopOut and id and not invisible(id) then
    local okS, seen, d = pcall(seenByCamera, id)
    if not (okS and seen) then pcall(noteTeleport, id, 'teleportGo', false) end
    if okS and seen then
      popFirst[id] = popFirst[id] or clock
      local okE, edge = pcall(groundEdge, id)
      if not okE then edge = nil end
      local held = clock - popFirst[id]
      if S.holdPop(true, edge, held) then
        if st.log then
          pcall(LOG.note, id, 'kept', { dCam = d and math.floor(d), heldS = math.floor(held * 10) / 10,
                                        edge = edge and math.floor(edge) })
        end
        return nil
      end
      if st.log then pcall(LOG.note, id, 'letGo', { dCam = d and math.floor(d), heldS = math.floor(held * 10) / 10,
                                                    edge = edge and math.floor(edge) }) end
    end
  end
  popFirst[id] = nil
  if origTeleport then return origTeleport(id, ...) end
end

local function wrapTeleport(want)
  local gt = rawget(_G, 'gameplay_traffic')
  if not gt then return end
  if want then
    if type(gt.forceTeleport) == 'function' and gt.forceTeleport ~= guardedTeleport then
      origTeleport = gt.forceTeleport
      gt.forceTeleport = guardedTeleport
    end
  elseif gt.forceTeleport == guardedTeleport then
    gt.forceTeleport = origTeleport
  end
end
M._wrapTeleport = wrapTeleport     -- (tests)

-- ... and where a respawned car is put across the road (trafficUtils.finalizeSpawnPoint, the respawns of the traffic
-- and of BeamNG.Earth both): on a one-way road of two lanes or more, in the lane of a style drawn by the shares
-- (LN.spawnLane), not at random (half of them landed in the left lane, the moves out of it worked for 4 in 10).
local origFinalize = nil
local function laneSpot(pos, dir, n1, n2, options)
  if not (st.on and st.lanes) then return nil end
  if type(options) == 'table' and options.roadLateralXnorm then return nil end
  if dir and not (type(options) == 'table' and options.legalDirection) then return nil end   -- (its own facing: as it is)
  local m = map and map.getMap and map.getMap()
  local nodes = m and m.nodes
  if not nodes then return nil end
  local a, b = n1, n2
  if not (a and b and nodes[a] and nodes[b]) then
    local x, y, dist = map.findClosestRoad(pos)
    if not x or (tonumber(dist) or 0) > 30 then return nil end
    a, b = x, y
  end
  local na, nb = nodes[a], nodes[b]
  local link = na and nb and (na.links[b] or nb.links[a])
  if not (link and link.oneWay) then return nil end
  local count
  if type(link.lanes) == 'string' and link.lanes:match('^[%+%-]+$') then count = #link.lanes
  else
    local width = ((tonumber(na.radius) or 0) + (tonumber(nb.radius) or 0))       -- (the game's own estimate)
    count = math.max(1, math.floor(width / (width >= 6.1 and 3.05 or 2.2)))
  end
  if count < 2 then return nil end
  local k = LN.spawnLane(count, st.shares, math.random(), S.KEEP_LEFT_SHARE, S.LANE_PREF)
  local okR, rules = pcall(map.getRoadRules)
  local leftHand = okR and type(rules) == 'table' and rules.rightHandDrive == true or false
  local roadDir = link.inNode == a and 1 or -1
  -- (the spot in that lane free of other cars: the game looked at the road's middle only, and with every car put in the
  -- right lane one landed on a car there, broke and stood in the lane; the cars behind piled up, in game 2026-11-30 17:00.
  -- Its lane taken: the next free one; all taken: the game's own pick)
  local dx, dy = nb.pos.x - na.pos.x, nb.pos.y - na.pos.y
  local dl = math.sqrt(dx * dx + dy * dy)
  if dl < 0.1 then return nil end
  dx, dy = dx / dl, dy / dl
  local radius = ((tonumber(na.radius) or 0) + (tonumber(nb.radius) or 0)) * 0.5
  local objs = map.objects or {}
  local laneW = 2 * radius / count
  for _, kk in ipairs(LN.spawnOrder(k, count)) do
    local xn = LN.spawnXnorm(count, kk, roadDir, leftHand)
    local sx, sy = pos.x + dy * radius * xn, pos.y - dx * radius * xn      -- (dir x up: right of the road's way)
    local free = true
    for _, ob in pairs(objs) do
      local p = ob and ob.pos
      if p then
        local rx, ry = p.x - sx, p.y - sy
        local vel = ob.vel
        local va = vel and (vel.x * dx + vel.y * dy) or 0
        if LN.spotTaken(rx * dx + ry * dy, rx * dy - ry * dx, laneW, va) then
          free = false
          break
        end
      end
    end
    if free then return xn, a, b end
  end
  return nil
end
local function laneFinalize(pos, dir, n1, n2, options, ...)
  local ok, xn, a, b = pcall(laneSpot, pos, dir, n1, n2, options)
  if ok and xn then
    options = type(options) == 'table' and options or {}
    options.roadLateralXnorm = xn
    return origFinalize(pos, dir, a, b, options, ...)
  end
  return origFinalize(pos, dir, n1, n2, options, ...)
end
local function wrapSpawnLane(want)
  local tu = rawget(_G, 'gameplay_traffic_trafficUtils')
  if not tu then return end
  if want then
    if type(tu.finalizeSpawnPoint) == 'function' and tu.finalizeSpawnPoint ~= laneFinalize then
      origFinalize, tu.finalizeSpawnPoint = tu.finalizeSpawnPoint, laneFinalize
    end
  elseif tu.finalizeSpawnPoint == laneFinalize then
    tu.finalizeSpawnPoint = origFinalize
  end
end

-- ... and the stock traffic's own respawn (vehicle.lua C:tryRespawn: a car past its "active radius", ~250-330 m
-- straight ahead, less when the game's own raycast thinks it unseen, fades out and comes back elsewhere). In the log
-- of 2026-11-29 9:02 three cars 137-272 m in front of the player went that way, past the forceTeleport guard. The
-- method lives in the traffic vehicles' class table: wrapped there, same rule as above.
local stockFirst = {}
local stockClass, stockOrig, stockTry = nil, nil, nil
function stockTry(self, ...)
  local r = self.respawn
  local wouldGo = r and r.finalRadius and self.focusDist and r.finalRadius < self.focusDist
  if wouldGo and st.noPopOut and self.id and self.id ~= (be and be.getPlayerVehicleID and be:getPlayerVehicleID(0)) then
    local okS, seen, d = pcall(seenByCamera, self.id)
    if okS and seen then
      stockFirst[self.id] = stockFirst[self.id] or clock
      local okE, edge = pcall(groundEdge, self.id)
      if not okE then edge = nil end
      local held = clock - stockFirst[self.id]
      if S.holdPop(true, edge, held) then
        if st.log then
          pcall(LOG.note, self.id, 'keptStock', { dCam = d and math.floor(d), heldS = math.floor(held * 10) / 10,
                                                  edge = edge and math.floor(edge) })
        end
        return
      end
    end
  end
  if not wouldGo then stockFirst[self.id or 0] = nil
  elseif self.id then pcall(noteTeleport, self.id, 'stockGo', false) end
  return stockOrig(self, ...)
end

local function wrapStock(want)
  local gt = rawget(_G, 'gameplay_traffic')
  if want and not stockClass and gt and gt.getTrafficData then
    for _, v in pairs(gt.getTrafficData() or {}) do
      local mt = type(v) == 'table' and getmetatable(v)
      local cls = mt and type(mt.__index) == 'table' and mt.__index or nil
      if cls and type(cls.tryRespawn) == 'function' then
        if cls.tryRespawn ~= stockTry then stockOrig, cls.tryRespawn = cls.tryRespawn, stockTry end
        stockClass = cls
        break
      end
    end
  elseif not want and stockClass then
    if stockClass.tryRespawn == stockTry then stockClass.tryRespawn = stockOrig end
    stockClass, stockOrig = nil, nil
  end
end
M._wrapStock = wrapStock     -- (tests)

-- ... and the traffic's vehicle pool when the number of active cars goes down (BeamNG.Earth's adaptive traffic lowers
-- it now and then): core_vehicleActivePooling's setMaxActiveAmount hides the first cars of its active list, the ones
-- activated longest ago, wherever they are; cars 11 m and 37 m from the player, one in the next lane, went that way
-- (in game 2026-11-29 11:17, state "queued"). Wrapped on the pool itself: the list is put in order first, the unseen
-- and the far ones first, so those are hidden; a seen one only if there is no other, the farthest of them.
local function poolOrder(pool)
  local cam = rawget(_G, 'core_camera')
  local c = cam and cam.getPosition and cam.getPosition()
  local keyed = {}
  for i, vid in ipairs(pool.activeVehs or {}) do
    local okS, seen = pcall(seenByCamera, vid)
    local obj = getObjectByID(vid)
    local p = obj and obj:getPosition()
    local d = (c and p) and math.sqrt((p.x - c.x) ^ 2 + (p.y - c.y) ^ 2) or 0
    keyed[#keyed + 1] = { vid = vid, seen = okS and seen == true, d = d, i = i }
  end
  table.sort(keyed, function(a, b)
    if a.seen ~= b.seen then return not a.seen end          -- (the unseen first)
    if a.d ~= b.d then return a.d > b.d end                 -- (then the far ones)
    return a.i < b.i
  end)
  for i, k in ipairs(keyed) do pool.activeVehs[i] = k.vid end
  return keyed
end
M._poolOrder = poolOrder     -- (tests)

local poolWrapped = nil
local function wrapPool(want)
  local vp = rawget(_G, 'core_vehicleActivePooling')
  local pool = vp and vp.getPool and vp.getPool('autoTraffic') or nil
  if want and pool and pool ~= poolWrapped and type(pool.setMaxActiveAmount) == 'function' then
    local orig = pool.setMaxActiveAmount
    pool.setMaxActiveAmount = function(self, amount)
      local n = #(self.activeVehs or {})
      local goes = n - (amount or self.maxActiveAmount or n)
      if goes > 0 then
        local okO, keyed = pcall(poolOrder, self)
        if okO and st.log then
          for i = 1, math.min(goes, #keyed) do
            pcall(LOG.note, keyed[i].vid, 'poolHide', { dCam = math.floor(keyed[i].d), seen = keyed[i].seen, amount = amount })
          end
        end
      end
      return orig(self, amount)
    end
    poolWrapped = pool
  elseif not want and poolWrapped then
    poolWrapped.setMaxActiveAmount = nil        -- (the class's own again)
    poolWrapped = nil
  end
end
M._wrapPool = wrapPool     -- (tests)

------------------------------------------------------------------------------------------------------------------------
-- The launch: a respawned car (its respawn count up) is pushed on to its style's speed once the game has placed it
-- (as BeamNG.Earth's own launch, which pushes it to 90 % of the road's AI speed only: a reckless one crawled up from
-- 70 km/h): along its road, not near a junction, not while paused, only when slower than that.

local LAUNCH_AFTER_S = 0.6       -- after the car is placed (BeamNG.Earth launches at 0.4 s)
local RESET_RESEND_S = 2         -- after an ai.reset the speed mode is sent again every tick this long
local LAUNCH_GIVE_UP_S = 6

-- The push alone, spread over LAUNCH_PUSH_S (thrusters.applyVelocity's dt), for every car: BeamNG.Earth's own command
-- (navgraph.spawnVelocityCommand: the push in one frame, no dt, and beamngEarth_spawnMotion's one-step spin of the
-- tyres) broke full mod cars, and on a stock coupe already launched by BeamNG.Earth a second one-frame push of +12-14 m/s
-- set it swaying until it crashed (two ETK coupes, in game 2026-11-30 22:48 and 23:08).
local LAUNCH_PUSH_S = 0.5
local function launchCommand(v)
  return string.format('local _d=obj:getDirectionVector(); local _v=obj:getVelocity(); local _f=_v:dot(_d); '
    .. 'if _f>=-1 and _f<%.3f and thrusters and type(thrusters.applyVelocity)=="function" then '
    .. 'pcall(thrusters.applyVelocity,_d*%.3f,%.2f) end', math.max(0, v - 1), v, LAUNCH_PUSH_S)
end

local function nearJunction(nodes, tr)
  for _, nid in ipairs({ tr.n1, tr.n2 }) do
    local n = nodes[nid]
    if n and n.pos and tr.pos then
      local k = 0
      for _ in pairs(n.links or {}) do k = k + 1 end
      if k >= 3 and math.sqrt((n.pos.x - tr.pos.x) ^ 2 + (n.pos.y - tr.pos.y) ^ 2) < S.LAUNCH_JUNCTION_M then return true end
    end
  end
  return false
end

-- The sharpest turn (degrees) of the road within dist m ahead of pos on n1 -> n2 (the straightest way on at each
-- junction, as lowestAhead). nil: the road not known.
local function bendAhead(nodes, pos, n1, n2, dist)
  local a, b = nodes[n1], nodes[n2]
  if not (a and b and a.pos and b.pos) then return nil end
  local dx, dy = b.pos.x - a.pos.x, b.pos.y - a.pos.y
  local l = math.sqrt(dx * dx + dy * dy)
  if l < 0.1 then return nil end
  local fx, fy = dx / l, dy / l            -- (the car's road's way)
  local cx, cy = fx, fy
  local went = math.sqrt((b.pos.x - pos.x) ^ 2 + (b.pos.y - pos.y) ^ 2)
  local prev, cur, worst = n1, n2, 0
  for _ = 1, 30 do
    if went >= dist then break end
    local node = nodes[cur]
    if not (node and node.links and node.pos) then break end
    local nextId, best, nx, ny, nl = nil, -2, 0, 0, 0
    for nid in pairs(node.links) do
      local o = nodes[nid]
      if nid ~= prev and o and o.pos then
        local ex, ey = o.pos.x - node.pos.x, o.pos.y - node.pos.y
        local el = math.sqrt(ex * ex + ey * ey)
        if el > 0.1 then
          local dot = (ex * cx + ey * cy) / el
          if dot > best then nextId, best, nx, ny, nl = nid, dot, ex / el, ey / el, el end
        end
      end
    end
    if not nextId then break end
    worst = math.max(worst, math.deg(math.acos(math.max(-1, math.min(1, nx * fx + ny * fy)))))
    prev, cur, cx, cy, went = cur, nextId, nx, ny, went + nl
  end
  return worst
end
M._bendAhead = bendAhead     -- (tests)

-- The speed of the slowest traffic car in the same lane ahead of car id within m (nil: none).
local function carAhead(data, id, tr, m)
  if not (tr and tr.pos and tr.dirVec) then return nil end
  local fx, fy = tr.dirVec.x, tr.dirVec.y
  local fl = math.sqrt(fx * fx + fy * fy)
  if fl < 0.01 then return nil end
  fx, fy = fx / fl, fy / fl
  local slowest = nil
  for oid, o in pairs(data) do
    local p = oid ~= id and (o.pos or (o.tracking and o.tracking.pos)) or nil
    if p then
      local rx, ry = p.x - tr.pos.x, p.y - tr.pos.y
      local along, side = rx * fx + ry * fy, math.abs(rx * fy - ry * fx)
      if along > 0 and along <= m and side <= 4 then
        local sp = tonumber(o.speed) or 0
        if not slowest or sp < slowest then slowest = sp end
      end
    end
  end
  return slowest
end

-- The fastest car coming up behind in its lane that reaches it within S.FLEE_S (closing): its speed | nil. A car put
-- back on a road right in front of one just launched there: the one behind hit it 0.6 s later, still standing (in game
-- 2026-12-01 19:56, Earth respawns 1 s apart, 26 m between them, 85 km/h closing).
local function carBehind(data, id, tr, myV)
  if not (tr and tr.pos and tr.dirVec) then return nil end
  local fx, fy = tr.dirVec.x, tr.dirVec.y
  local fl = math.sqrt(fx * fx + fy * fy)
  if fl < 0.01 then return nil end
  fx, fy = fx / fl, fy / fl
  local fastest = nil
  for oid, o in pairs(data) do
    local p = oid ~= id and (o.pos or (o.tracking and o.tracking.pos)) or nil
    local vel = o.vel
    if p then
      local rx, ry = p.x - tr.pos.x, p.y - tr.pos.y
      local along, side = rx * fx + ry * fy, math.abs(rx * fy - ry * fx)
      local va = vel and (vel.x * fx + vel.y * fy) or (tonumber(o.speed) or 0)
      if along < 0 and side <= S.FLEE_SIDE_M and S.fleeFrom(-along, va, myV) then
        if not fastest or va > fastest then fastest = va end
      end
    end
  end
  return fastest
end

-- The push cap of a car just respawned (S.pushCap): BeamNG.Earth launches it 0.4 s after it is placed, looking at no
-- car ahead. Every frame while PUSHCAP_WATCH_S from its placing: the cap by the car ahead in its lane, sent to its
-- vehicle Lua when it changes (_tdsPushCap, read by the soft push, modcars.lua); taken off PUSHCAP_KEEP_S after placing.
local PUSHCAP_WATCH_S = 1.0
local PUSHCAP_KEEP_S = 3
local capSeen, capWatch = {}, {}
local function placedNow(v)
  return v.state == 'fadeIn' or (v.state == 'active' and v.respawnActive ~= true)
end
-- The speed a car just respawned itself will be pushed to, as far as known now: its own launch's target (tryLaunch,
-- c.launched, this life), else its cap of the frame before (prevCap: never the one worked out in this pass, so the
-- order the cars come in does not matter), a mod car at most MC.PUSH_MAX_MS; nil: not known yet.
local function launchKnown(oid, rc, prevCap)
  local k = nil
  local c = cars[oid]
  if c and c.respawn == rc and c.launched then k = c.launched end
  local pc = prevCap[oid]
  if pc and (not k or pc < k) then k = pc end
  if modCars.ids[oid] then k = math.min(k or MC.PUSH_MAX_MS, MC.PUSH_MAX_MS) end
  return k
end
-- -> the cap (m/s) for car id from the cars ahead in its lane | nil (none). justRespawned: id -> true for the cars
-- being watched (snapshot taken before any cap is worked out); prevCap: their caps of the frame before.
local function pushCapFor(data, id, v, justRespawned, prevCap)
  local p = v.pos or (v.tracking and v.tracking.pos)
  local dv = v.dirVec or (v.tracking and v.tracking.dirVec)
  if not (p and dv) then return nil end
  local fl = math.sqrt(dv.x * dv.x + dv.y * dv.y)
  if fl < 0.01 then return nil end
  local fx, fy = dv.x / fl, dv.y / fl
  local cap = nil
  for oid, o in pairs(data) do
    local q = oid ~= id and type(o) == 'table' and (o.pos or (o.tracking and o.tracking.pos)) or nil
    if q then
      local rx, ry = q.x - p.x, q.y - p.y
      local along, side = rx * fx + ry * fy, math.abs(rx * fy - ry * fx)
      local od = o.dirVec or (o.tracking and o.tracking.dirVec)
      local same = not od or (od.x * fx + od.y * fy) > 0.5 * math.max(0.01, math.sqrt(od.x * od.x + od.y * od.y))
      if along > 0 and along <= S.PUSHCAP_AHEAD_M and side <= S.PUSHCAP_SIDE_M and same then
        -- (its measured speed; one just respawned itself and not launched yet: what it is known to get, else still its
        -- measured speed, standing, until its launch is known: never "nothing to cap")
        local vAhead = tonumber(o.speed) or 0
        if vAhead ~= vAhead or vAhead > S.PUSHCAP_SANE_MS then vAhead = justRespawned[oid] and 0 or nil end
        if vAhead and justRespawned[oid] and vAhead < S.PUSHCAP_MIN_MS then
          local k = launchKnown(oid, tonumber(o.respawnCount), prevCap)
          if k then vAhead = k end
        end
        if vAhead then
          local c = S.pushCap(along, vAhead)
          if not cap or c < cap then cap = c end
        end
      end
    end
  end
  return cap
end
local function pushCapUpdate()
  local gt = rawget(_G, 'gameplay_traffic')
  if not (st.on and gt and gt.getTrafficData) then return end
  local data = gt.getTrafficData() or {}
  -- first every car's respawn state (new respawns, placings), then the caps from that snapshot: no car's cap depends on
  -- whether another came before it in pairs()
  local ids = {}
  for id, v in pairs(data) do
    if type(v) == 'table' and v.isAi ~= false then
      local rc = tonumber(v.respawnCount)
      if rc and capSeen[id] and rc > capSeen[id] then
        if capWatch[id] and capWatch[id].cap then send(id, '_tdsPushCap = nil') end
        capWatch[id] = { at = clock }
      end
      capSeen[id] = rc
      local w = capWatch[id]
      if w and not w.placedAt and placedNow(v) then w.placedAt = clock end
      if w then ids[#ids + 1] = id end
    end
  end
  table.sort(ids, function(a, b) return tostring(a) < tostring(b) end)
  local justRespawned, prevCap = {}, {}
  for _, id in ipairs(ids) do justRespawned[id], prevCap[id] = true, capWatch[id].cap end
  for _, id in ipairs(ids) do
    local w, v = capWatch[id], data[id]
    local since = w.placedAt and clock - w.placedAt or 0
    if w.placedAt and since <= PUSHCAP_WATCH_S then
      local cap = pushCapFor(data, id, v, justRespawned, prevCap)
      if modCars.ids[id] and cap and cap >= MC.PUSH_MAX_MS then cap = nil end   -- (its own cap does it)
      if (cap == nil) ~= (w.cap == nil) or (cap and math.abs(cap - w.cap) >= 1) then
        send(id, cap and string.format('_tdsPushCap = %.1f', cap) or '_tdsPushCap = nil')
        if cap and st.log then
          pcall(LOG.note, id, 'pushCap', { kmh = math.floor(cap * 36) / 10 })
        end
        w.cap = cap
      end
    elseif since > PUSHCAP_KEEP_S or (not w.placedAt and clock - w.at > LAUNCH_GIVE_UP_S) then
      if w.cap then send(id, '_tdsPushCap = nil') end
      capWatch[id] = nil
    end
  end
  for id in pairs(capSeen) do
    if data[id] == nil then capSeen[id], capWatch[id] = nil, nil end
  end
end
M._pushCapUpdate = pushCapUpdate     -- (tests)
-- Every push cap taken off (switched off, unloaded)
local function pushCapClear()
  for id, w in pairs(capWatch) do if w.cap then send(id, '_tdsPushCap = nil') end end
  capSeen, capWatch = {}, {}
end
function M._setModCar(id, on) modCars.ids[id] = on or nil end   -- (tests)

------------------------------------------------------------------------------------------------------------------------
-- Lanes (lanes.lua): calm and normal drivers keep to the outer lane of a road with two or more lanes their way,
-- reckless ones to the inner one (and pass a slower car on the other side); on a road with one lane each way a reckless
-- driver passes a slow car on the oncoming lane when it is clear. The moves: ai.laneChange (the AI keeps the lane it is
-- moved to: its lane choice follows the plan's last node); a pass on the oncoming lane: ai.driveInLane("off") and
-- ai.reset() first (in its lane the AI's plan never leaves the lanes going its way), back with "on" and ai.reset().

-- A junction (3+ roads) within m ahead along the straightest way on?
local function junctionAhead(nodes, tr, m)
  local a, b = nodes[tr.n1], nodes[tr.n2]
  if not (a and b and a.pos and b.pos and tr.pos) then return true end
  local cx, cy = b.pos.x - a.pos.x, b.pos.y - a.pos.y
  local l = math.sqrt(cx * cx + cy * cy)
  if l < 0.1 then return true end
  cx, cy = cx / l, cy / l
  local went = math.sqrt((b.pos.x - tr.pos.x) ^ 2 + (b.pos.y - tr.pos.y) ^ 2)
  local prev, cur = tr.n1, tr.n2
  for _ = 1, 40 do
    if went > m then return false end
    local node = nodes[cur]
    if not (node and node.links and node.pos) then return false end
    local k, nextId, best, nx, ny, nl = 0, nil, -2, 0, 0, 0
    for nid in pairs(node.links) do
      k = k + 1
      local o = nodes[nid]
      if nid ~= prev and o and o.pos then
        local ex, ey = o.pos.x - node.pos.x, o.pos.y - node.pos.y
        local el = math.sqrt(ex * ex + ey * ey)
        if el > 0.1 and (ex * cx + ey * cy) / el > best then nextId, best, nx, ny, nl = nid, (ex * cx + ey * cy) / el, ex / el, ey / el, el end
      end
    end
    if k >= 3 then return true end
    if not nextId then return false end
    prev, cur, cx, cy, went = cur, nextId, nx, ny, went + nl
  end
  return false
end
M._junctionAhead = junctionAhead     -- (tests)

-- The car's road frame: its lanes (oriented its way), its lane, and its way / right in the plane.
local trafficLeft = false     -- (traffic on the left: map rules.rightHandDrive, set every tick)
local graphReloadAt = -1e9    -- (when the road graph was last rebuilt: M.onNavgraphReloaded)
local function roadFrame(nodes, tr)
  if not (tr and tr.n1 and tr.n1 ~= '' and tr.pos) then return nil end
  local n1, n2 = tr.n1, tr.n2
  local a, b = nodes[n1], nodes[n2]
  local e = edgeOf(nodes, n1, n2)
  if not (a and b and e and a.pos and b.pos) then return nil end
  -- (the frame along the car's own heading: the traffic's road tracking swaps n1 / n2 to the car's way only on two-way
  -- edges and only at its refresh; turned against it, "ahead" and "behind" and the two sides were swapped: a reckless car
  -- had its passed car still "ahead" 36 m behind it, went on passing a slow queue in its own lane taken for the oncoming
  -- one, aborted into it and started a pile-up, in game 2026-12-01 03:30)
  local hv = tr.dirVec
  if hv and ((b.pos.x - a.pos.x) * hv.x + (b.pos.y - a.pos.y) * hv.y) < 0 then
    a, b, n1, n2 = b, a, n2, n1
  end
  local dx, dy = b.pos.x - a.pos.x, b.pos.y - a.pos.y
  local l = math.sqrt(dx * dx + dy * dy)
  if l < 0.1 then return nil end
  dx, dy = dx / l, dy / l
  local rx, ry = dy, -dx
  local along = e.inNode == nil or e.inNode == n1
  local radius = math.min(tonumber(a.radius) or 0, tonumber(b.radius) or 0)
  if radius <= 0 then radius = tonumber(e.inRadius) or tonumber(a.radius) or 0 end
  -- (no lanes listed: guessed from the road's width, LN.guessLanes)
  local o = LN.orient(e.lanes ~= nil and e.lanes ~= '' and e.lanes or LN.guessLanes(e.oneWay, radius, trafficLeft), along)
  local lat = (tr.pos.x - a.pos.x) * rx + (tr.pos.y - a.pos.y) * ry
  local f = LN.frame(o, lat, radius)
  if f then f.dx, f.dy, f.rx, f.ry, f.lat, f.ax, f.ay, f.o = dx, dy, rx, ry, lat, a.pos.x, a.pos.y, o end
  return f
end
M._roadFrame = roadFrame     -- (tests)

-- The other vehicles round a car in its road frame: { id, ahead, lat (m right of the centre line), v (along) }.
local function othersIn(f, id, pos, objs)
  local out = {}
  local me = be and be.getPlayerVehicleID and be:getPlayerVehicleID(0) or nil
  for oid, ob in pairs(objs or {}) do
    local p = oid ~= id and ob and ob.pos or nil
    if p then
      local ox, oy = p.x - pos.x, p.y - pos.y
      local ahead = ox * f.dx + oy * f.dy
      local side = ox * f.rx + oy * f.ry
      if math.abs(ahead) < 600 and math.abs(side) < 25 then
        local vel = ob.vel
        out[#out + 1] = { id = oid, ahead = ahead, lat = side + f.lat,
                          v = vel and (vel.x * f.dx + vel.y * f.dy) or 0, parked = ob.parked or nil,
                          player = (oid == me) or nil }
      end
    end
  end
  return out
end

-- Lane moves made lately (no two cars into the same lane near each other at once: they met there in game).
local recentMoves = {}
local function noteMove(pos, lane)
  recentMoves[#recentMoves + 1] = { x = pos.x, y = pos.y, lane = lane, t = clock }
end
local function recentMoveNear(pos, lane)
  for i = #recentMoves, 1, -1 do
    local m = recentMoves[i]
    if clock - m.t > 5 then table.remove(recentMoves, i)
    elseif m.lane == lane and (m.x - pos.x) ^ 2 + (m.y - pos.y) ^ 2 < 80 * 80 then return true end
  end
  return false
end

-- Why a reckless driver held on a road with one lane each way did not pass (in the log, once in 8 s a car).
local function noPass(id, c, why, extra)
  if not st.log or clock - (c.noPassAt or -1e9) < 8 then return end
  c.noPassAt = clock
  local e = extra or {}
  e.why = why
  pcall(LOG.note, id, 'passNo', e)
end

-- (A wrapper of the AI's own lane choice, getBestLane, put into each car's Lua went: BeamNG's vehicle Lua sandbox
-- refuses debug.setupvalue, "function not allowed by sandbox", in game 2026-11-29 9:46.)

-- (the move spread over 4 s of driving, at least 60 m: over 2.5 s a car at 112 km/h swung and ran off the road)
-- Turn signals for the mod's own moves (LN.signal*): on toward the shift (not over hazard lights), off by the tick once
-- c.sigOff is past; off only the one the mod put on (the AI's own signals at junctions left alone). (ai.reset turns
-- them off: vehicle ai.lua resetInternalStates -> electrics.set_warn_signal(false); a signal goes after it.)
-- (off first, then on: set_X_signal(true) alone left a traffic car's signal dark in game, its electrics value 0 from the
-- first frame on, while off-then-on lit it and it stayed lit, 2026-12-02. Already on for this move: not sent again, the
-- blink not restarted.)
local function signalOn(id, c, shift, forS)
  local side = c and LN.signalSide(shift)
  if not side then return nil end
  if c.sig ~= side or clock >= (c.sigOff or 0) then
    send(id, string.format('local h = electrics.values.hazard_enabled if h ~= true and h ~= 1 then '
      .. 'electrics.set_%s_signal(false) electrics.set_%s_signal(true) end', side, side))
  end
  c.sig, c.sigOff = side, math.max(c.sig == side and c.sigOff or 0, clock + forS)
  return side
end

local function signalOff(id, c)
  c.sigPend = nil
  if not c.sig then return end
  send(id, string.format('electrics.set_%s_signal(false)', c.sig))
  c.sig, c.sigOff = nil, nil
end
M._signalOff = signalOff     -- (tests)

-- A keep or pass move signalled first, LN.signalLead by style (from, to: lanes; shift: m): true when it goes now. Asked
-- again at each look while the move still stands; a pending one not asked again is dropped by the tick (c.sigPend.seen).
local function signalFirst(id, c, from, to, shift)
  local lead = LN.signalLead(c.d.style)
  local p = c.sigPend
  if p and p.from == from and p.to == to and clock - p.at <= lead + LN.SIGNAL_WAIT_S then
    p.seen = clock
    if clock - p.at >= lead then c.sigPend = nil return true end
    return false
  end
  if lead <= 0 or not LN.signalSide(shift) then c.sigPend = nil return true end
  signalOn(id, c, shift, lead + LN.SIGNAL_WAIT_S)
  c.sigPend = { from = from, to = to, at = clock, seen = clock }
  if st.log then pcall(LOG.note, id, 'signal', { from = from, to = to, side = c.sig, leadS = lead }) end
  return false
end

-- The player's horn and high beams (core_vehicleBridge's change notifications from the player's car, looked at every
-- frame so a short flash is not missed): a press of the horn or the high beams coming on -> cue.at (LN.YIELD_*)
local cue = { at = -1e9, veh = nil, horn = 0, high = 0 }
local function cueUpdate()
  local vb = rawget(_G, 'core_vehicleBridge')
  local pid = be and be.getPlayerVehicleID and be:getPlayerVehicleID(0) or -1
  if not (vb and vb.getCachedVehicleData) or not pid or pid < 0 then return end
  if cue.veh ~= pid or not (vb.vehicleData and vb.vehicleData[pid]) then
    local veh = getObjectByID(pid)
    if not (veh and veh.getId) then return end
    vb.registerValueChangeNotification(veh, 'horn')
    vb.registerValueChangeNotification(veh, 'highbeam')
    cue.veh, cue.horn, cue.high = pid, 0, 0
  end
  local h = tonumber(vb.getCachedVehicleData(pid, 'horn')) or 0
  local b = tonumber(vb.getCachedVehicleData(pid, 'highbeam')) or 0
  if (h > 0 and cue.horn <= 0) or (b > 0 and cue.high <= 0) then
    cue.at = clock
    if st.log then pcall(LOG.note, pid, 'playerCue', { horn = h > 0 or nil, flash = b > 0 or nil }) end
  end
  cue.horn, cue.high = h, b
end
M._cue = function() return cue end     -- (tests)

-- c given: the turn signal on for the move (none for a correction under LN.SIGNAL_MIN_M)
local function laneShift(id, v, shift, c)
  local dist = LN.moveDist(v.speed)
  signalOn(id, c, shift, LN.signalFor(v.speed))
  return send(id, string.format('ai.laneChange(nil, %.1f, %.2f)', dist, shift))
end

-- The pass over: its own lane on again and the plan reset (the car back in its lane by then, or an abort).
local function finishPass(id, c)
  send(id, 'ai.driveInLane("on") ai.reset()')
  c.sig, c.sigOff = nil, nil           -- (the reset turned it off)
  local cd = c.pass and c.pass.cd or LN.PASS_COOLDOWN_S      -- (a stuck pass: its long rest from back in its lane)
  c.pass = nil
  c.laneCd = math.max(c.laneCd or 0, clock + cd)
  c.sent, c.sentMode = nil, nil       -- (the reset: the speed cap sent again)
  c.resendUntil = clock + RESET_RESEND_S
end

-- The pass ended (why): back in over LN.returnDist of driving (stage 'back', finishPass once there); an abort or a lost
-- road frame at once.
local function endPass(id, c, why, v, f)
  local p = c.pass
  if st.log then pcall(LOG.note, id, why == 'abort' and 'passAbort' or 'passEnd', { why = why, s = math.floor((clock - p.at) * 10) / 10 }) end
  if why == 'abort' then
    c.aborts = (c.aborts or 0) + 1
  elseif why == 'past' then
    c.aborts = 0
  end
  if (why == 'stuck' or why == 'time') and v and f and p.home and p.yieldFrom == nil then
    -- (beside the car it meant to pass: stays out, slowed, until that car is LN.YIELD_M ahead; then back in)
    p.stage, p.yieldFrom = 'yield', clock
    return
  end
  if why ~= 'abort' and why ~= 'road' and v and f and p.home then
    local spd = math.max(1, tonumber(v.speed) or 0)
    local dist = LN.returnDist(spd)
    local back = LN.center(f, p.home) - f.lat
    signalOn(id, c, back, math.min(LN.SIGNAL_MAX_S, dist / spd + LN.SIGNAL_TAIL_S))
    send(id, string.format('ai.laneChange(nil, %.1f, %.2f)', dist, back))
    p.stage, p.backAt = 'back', clock + dist / spd + 0.5
    c.laneCd = clock + LN.PASS_COOLDOWN_S
    return
  end
  local outSide = p.outSide
  finishPass(id, c)
  if why == 'abort' then
    c.laneCd = math.max(c.laneCd or 0, clock + LN.abortBackoff(c.aborts))
    -- (back in at once, the AI's own lane on again: signalled toward it, after the reset)
    if outSide then signalOn(id, c, outSide == 'left' and LN.SIGNAL_MIN_M or -LN.SIGNAL_MIN_M, LN.SIGNAL_TAIL_S + 2) end
  end
end

-- A pass on the oncoming lane (one lane each way) checked, behind lead gap m ahead: -> { lane, last (the queue's last
-- car), lastAhead, cars, qV, t, need } | nil, why, extra (for the log). Asked when the pass is to start, and again on
-- the tick it pulls out after the signal: a car coming the other way, the queue, the road ahead may have changed in
-- those seconds, and a pass is only begun on what holds then.
local function oncomingPlan(c, f, others, tr, nodes, leftHand, limit, myV, lead, gap)
  local normal = c.d.style == 'normal'
  local lane = LN.passLane(f, leftHand)
  if not lane then return nil, 'no oncoming lane', { lanes = f.n, mine = #f.mine } end
  if not (lead and gap) then return nil, 'lead gone' end
  local slowTo = limit and (normal and limit or limit * LN.NOT_SLOW_SHARE + 2)
  if not (slowTo and lead.v < slowTo) then return nil, 'not slow', { leadKmh = math.floor(lead.v * 3.6) } end
  -- (the whole queue ahead passed: its last car is the one to get past, at the fastest of the two)
  local last, lastAhead, cars = LN.platoon(f, others, f.idx, lead)
  local qV = math.max(lead.v, last.v)
  -- (by the car's power per tonne: a weak one's margin smaller, its speeding up counted, LN.passPower)
  local over, accel = LN.passPower(c.hp, c.kg, normal and LN.NORMAL_PASS_OVER_MS or LN.PASS_OVER_MS)
  local t, need = LN.passPlan(gap + (lastAhead - lead.ahead), qV, 5, limit, over, normal and LN.NORMAL_ROOM_M or nil, accel)
  if not t then return nil, 'too long', { gap = math.floor(gap), leadKmh = math.floor(lead.v * 3.6), cars = cars } end
  local bend = bendAhead(nodes, tr.pos, tr.n1, tr.n2, need)
  if not bend or bend > LN.STRAIGHT_DEG then return nil, 'bend', { deg = bend and math.floor(bend), need = math.floor(need) } end
  if junctionAhead(nodes, tr, need) then return nil, 'junction', { need = math.floor(need) } end
  local busy = LN.passLaneBusy(f, others, lane, myV)
  if busy then return nil, 'pass lane busy', { other = busy.id, ahead = math.floor(busy.ahead) } end
  if not LN.oncomingClear(f, others, lane, need) then return nil, 'oncoming', { need = math.floor(need) } end
  local fb = LN.fastBehind(f, others, f.idx, myV)
  if fb then return nil, 'fast behind', { other = fb.id } end
  return { lane = lane, last = last, lastAhead = lastAhead, cars = cars, qV = qV, t = t, need = need }
end

-- One look at a car's lanes (every second, every half second during a pass). want: the speed it wants (m/s).
local function laneControl(id, v, c, tr, nodes, objs, leftHand, limit)
  local f = roadFrame(nodes, tr)
  if not f then
    if c.pass then endPass(id, c, 'road') end
    if c.d.style == 'reckless' then
      local e = tr and tr.n1 ~= '' and edgeOf(nodes, tr.n1, tr.n2) or nil
      noPass(id, c, 'no lanes on the road', { lanes = e and tostring(e.lanes) or nil })
    end
    return
  end
  local others = othersIn(f, id, tr.pos, objs)
  local myV = tonumber(v.speed) or 0
  -- (not speeding up or braking hard; braking behind a slower car as hard as LN.STEADY_BRAKE_MS still counts: a reckless one
  -- slowing from 144 to 52 km/h behind one put in front of it was "not steady" for 10 s and never moved out, 2026-12-02)
  local steady = c.laneV ~= nil and LN.steady(myV, c.laneV)
  c.laneV = myV
  -- a reckless one pushed from behind in its lane, its lane free ahead, the road straight: drives harder a while (LN.PUSH_*;
  -- the tick sends the aggression)
  if c.d.style == 'reckless' and not c.pass then
    local pu = myV >= LN.MIN_MS and LN.pusher(f, others, f.idx, myV) or nil
    if pu and LN.pushRoom(f, others, f.idx, myV) then
      local b = bendAhead(nodes, tr.pos, tr.n1, tr.n2, LN.moveLook(myV))
      if b and b <= LN.MOVE_STRAIGHT_DEG then
        c.pushSince = c.pushSince or clock
        if clock - c.pushSince >= LN.PUSH_S then
          if not (c.pushUntil and clock < c.pushUntil) and st.log then
            pcall(LOG.note, id, 'pushed', { by = pu.id, player = pu.player, back = math.floor(-pu.ahead),
              kmh = math.floor(myV * 3.6), byKmh = math.floor((pu.v or 0) * 3.6) })
          end
          c.pushUntil = clock + LN.PUSH_HOLD_S
        end
      else
        c.pushSince = nil
      end
    else
      c.pushSince = nil
      -- (a car ahead in its lane now: no harder driving into it)
      if c.pushUntil and not LN.pushRoom(f, others, f.idx, myV) then c.pushUntil = nil end
    end
  end
  -- a pass on the oncoming lane under way
  if c.pass then
    local p = c.pass
    local lead
    for _, o in ipairs(others) do if o.id == p.lead then lead = o end end
    -- (p.lead: the last car of the queue passed; p.first: its first one, behind which it falls back on an abort)
    local first
    for _, o in ipairs(others) do if o.id == p.first then first = o end end
    if p.stage == 'back' then
      -- (going back in: its lane on again once there, or at once with an oncoming car near)
      if clock >= p.backAt or LN.mustAbort(f, others, p.lane, myV) then finishPass(id, c) end
      return
    end
    if p.stage == 'yield' then
      -- (a pass given up: the car it meant to pass let by first, LN.YIELD_M ahead; an oncoming car near: back in at once)
      local leadNow
      for _, o in ipairs(others) do if o.id == p.lead then leadNow = o end end
      if LN.mustAbort(f, others, p.lane, myV) then
        finishPass(id, c)
      elseif not leadNow or leadNow.ahead >= LN.YIELD_M or clock - p.yieldFrom > LN.YIELD_MAX_S then
        endPass(id, c, 'yielded', v, f)
      else
        c.abortCap, c.abortUntil = math.max(3, leadNow.v - 3), clock + 1
      end
      return
    end
    if p.stage == 'setup' then
      -- (signalled at the start: a calm or normal driver waits LN.signalLead before pulling out, a reckless one 0.4 s)
      if clock - p.at >= math.max(0.4, LN.signalLead(c.d.style)) then
        -- (checked again now, on the tick it pulls out: all of it as at the start, on the cars and the road as they are
        -- after the signal; anything no longer clear, and it stays in its lane: its lane on again, the plan reset)
        local lead0, gap0 = LN.leadIn(f, others, f.idx, LN.HELD_GAP_M)
        local plan, why, extra
        if f.idx ~= p.home then why = 'left its lane'
        else plan, why, extra = oncomingPlan(c, f, others, tr, nodes, leftHand, limit, myV, lead0, gap0) end
        if plan and plan.lane ~= p.lane then plan, why = nil, 'other lane' end
        if not plan then
          if st.log then
            local e = extra or {}
            e.why, e.s = why, math.floor((clock - p.at) * 10) / 10
            pcall(LOG.note, id, 'passCancel', e)
          end
          finishPass(id, c)                 -- (the reset turns its signal off)
          return
        end
        p.lead, p.first, p.qV = plan.last.id, lead0.id, plan.qV
        lead = plan.last
        laneShift(id, v, LN.center(f, p.lane) - f.lat, c)
        p.stage, p.shiftAt, p.outAt = 'out', clock, clock
        p.startAhead = lead and lead.ahead or nil
      end
    elseif not lead or lead.ahead < -LN.PAST_M or clock - p.at > LN.PASS_GIVE_UP_S then
      endPass(id, c, lead and (lead.ahead < -LN.PAST_M and 'past' or 'time') or 'lead gone', v, f)
    elseif LN.mustAbort(f, others, p.lane, myV) then
      -- (back in ahead when already past the queue's last car; behind it when past its first car only; else behind the
      -- first car, as before: LN.abortCap)
      local cap = LN.abortCap(first and first.ahead, first and first.v, lead.ahead, lead.v)
      if cap then c.abortCap, c.abortUntil = cap, clock + 4 else c.abortCap, c.abortUntil = nil, nil end
      endPass(id, c, 'abort')
    elseif p.startAhead and clock - p.outAt > LN.STUCK_S and lead.ahead > p.startAhead - LN.STUCK_GAIN_M then
      c.abortCap, c.abortUntil = math.max(3, (first or lead).v - 2), clock + 3
      endPass(id, c, 'stuck', v, f)
      c.laneCd = clock + LN.STUCK_COOLDOWN_S
      if c.pass then c.pass.cd = LN.STUCK_COOLDOWN_S end
    elseif clock - p.shiftAt >= LN.PASS_RESHIFT_S and math.abs(f.lat - LN.center(f, p.lane)) > LN.PASS_LAT_TOL_M then
      laneShift(id, v, LN.center(f, p.lane) - f.lat)       -- (kept on the oncoming lane: the AI drifts to the centre)
      p.reshifts, p.shiftAt = (p.reshifts or 0) + 1, clock
    end
    return
  end
  -- a move under way (keep or pass): a car alongside in the lane moved into, or coming up fast behind in it, and this
  -- one not over yet (still nearer its old lane's centre): back to its old lane (LN.moveThreat)
  local mv = c.moving
  -- (the road graph rebuilt part way through the move: the AI drops its route then (ai.lua: mapData changed ->
  -- currentRoute = nil) and plans afresh from where the car is, in the lane nearest to it: a car not half way over went
  -- back, a swerve out and in. 57 % of the keep moves with a rebuild in them did nothing, 30 % of the others. The rest
  -- of the move sent again once the AI has its new route, LN.RELOAD_FIX_S after the rebuild.)
  -- (ai.laneChange moves the AI's plan, not the car: every shift after the first is reckoned from where the plan is
  -- (mv.plan), not from where the car is. An abort reckoned from the car, still in its old lane, sent next to nothing
  -- and the plan stayed in the lane moved into: a reckless one went on into a Golf there and hit it, in game
  -- 2026-12-02 09:09. After a rebuild the plan is in the lane nearest the car.)
  local function planLat()
    if not mv.planAt or graphReloadAt > mv.planAt then return LN.center(f, f.idx) end
    return mv.plan
  end
  if mv and clock < mv.untilT + LN.RELOAD_FIX_S and graphReloadAt > (mv.at or 0) and mv.fixedFor ~= graphReloadAt
      and clock - graphReloadAt >= LN.RELOAD_FIX_S then
    mv.fixedFor = graphReloadAt
    mv.plan, mv.planAt = LN.center(f, f.idx), clock
    if f.idx ~= mv.to then
      -- (sent again only into a lane still clear: in the Golf's case the lane had filled in the 3.6 s since the move
      -- began, and the rest was sent blind; a lane no longer clear: the move dropped, the AI's own lane kept)
      local clear = LN.laneClear(f, others, mv.to, myV, LN.PASS_CLEAR_BACK_M, LN.PASS_CLEAR_AHEAD_M)
        and not LN.moveThreat(f, others, mv.to, myV) and not LN.playerNear(f, others, f.idx, mv.to, myV)
      local shift = LN.center(f, mv.to) - mv.plan
      if clear then
        laneShift(id, v, shift, c)
        mv.plan, mv.planAt = LN.center(f, mv.to), clock
        mv.untilT = clock + LN.MOVE_S
        if c.keepCheck then c.keepCheck.at = math.max(c.keepCheck.at, clock + LN.checkAfter(myV)) end
      else
        c.moving, c.keepCheck = nil, nil
        c.keepNext = clock + LN.KEEP_AGAIN_S
      end
      if st.log then pcall(LOG.note, id, 'laneReload', { from = mv.from, to = mv.to, now = f.idx, sent = clear or nil,
        dropped = (not clear) or nil, shift = clear and math.floor(shift * 100) / 100 or nil,
        afterS = math.floor((graphReloadAt - mv.at) * 10) / 10 }) end
      if not clear then mv = nil end
    end
  end
  if mv and clock < mv.untilT then
    local th = LN.moveThreat(f, others, mv.to, myV)
    if th and math.abs(f.lat - LN.center(f, mv.from)) < math.abs(f.lat - LN.center(f, mv.to)) + f.w * 0.25 then
      laneShift(id, v, LN.center(f, mv.from) - planLat(), c)
      c.moving, c.keepCheck = nil, nil
      c.keepNext = clock + LN.KEEP_AGAIN_S
      c.laneCd = math.max(c.laneCd or 0, clock + LN.PASS_COOLDOWN_S)
      if st.log then pcall(LOG.note, id, 'laneAbort', { from = mv.from, to = mv.to, other = th.id,
        otherAhead = math.floor(th.ahead), closingKmh = math.floor(((th.v or 0) - myV) * 3.6) }) end
      return
    end
  elseif mv then
    c.moving = nil
  end
  -- a keep move looked at CHECK_S later: did the car change lane?
  -- (settled: within a quarter lane of its centre; half way over: one more shift to the nearer lane's centre, looked at
  -- again; a keep move with no effect: the wait doubles each time, LN.noEffectWait)
  local kc = c.keepCheck
  if kc and clock >= kc.at then
    c.keepCheck = nil
    local where, nearer = LN.settled(f, kc.from, kc.to)
    if where == 'to' then
      if kc.kind ~= 'pass' then c.keepOk = { at = clock, lane = kc.to, from = kc.from } end
      c.noEffects = 0
      if st.log then pcall(LOG.note, id, 'laneOk', { lane = kc.to, lat = math.floor(f.lat * 100) / 100, fixed = kc.fixed }) end
    elseif where == 'between' and not kc.fixed then
      laneShift(id, v, LN.center(f, nearer) - f.lat, c)
      c.keepCheck = { at = clock + LN.checkAfter(myV), from = kc.from, to = kc.to, lat = f.lat, kind = kc.kind, fixed = true }
      if st.log then pcall(LOG.note, id, 'laneSettle', { from = kc.from, to = kc.to, into = nearer,
        lat = math.floor(f.lat * 100) / 100, w = math.floor(f.w * 100) / 100 }) end
    elseif kc.kind ~= 'pass' then
      c.noEffects = (c.noEffects or 0) + 1
      c.keepNext = clock + LN.noEffectWait(c.noEffects)
      if st.log then
        pcall(LOG.note, id, 'laneNoEffect', { from = kc.from, to = kc.to, now = f.idx, latBefore = math.floor(kc.lat * 100) / 100,
          lat = math.floor(f.lat * 100) / 100, w = math.floor(f.w * 100) / 100, r = math.floor(f.r * 100) / 100, lanes = f.o,
          n = c.noEffects, waitS = math.floor(LN.noEffectWait(c.noEffects)) })
      end
    end
  end
  -- the player right behind it in its lane sounded the horn or flashed: over to the outer lane, when it is clear and the
  -- road straight; any style, cooldowns or not (LN.YIELD_*)
  if st.lanes and clock - cue.at <= LN.YIELD_CUE_S and (c.yieldedFor or -1e9) < cue.at and not (mv and clock < mv.untilT)
      and myV >= LN.MIN_MS then
    local pl = LN.playerBehind(f, others, f.idx, LN.YIELD_BACK_M)
    local out = pl and LN.outerOf(f, f.idx, leftHand)
    local why = (pl and not out) and 'no lane to the right' or nil
    if out then
      local b = bendAhead(nodes, tr.pos, tr.n1, tr.n2, LN.moveLook(myV))
      if not (b and b <= LN.MOVE_STRAIGHT_DEG) then
        why = 'bend'
      elseif not LN.laneClear(f, others, out, myV, LN.YIELD_CLEAR_BACK_M, LN.KEEP_CLEAR_AHEAD_M) then
        why = 'lane busy'
      elseif recentMoveNear(tr.pos, out) then
        why = 'a move there just now'
      end
    end
    -- (why it did not move over, in the log once a cue)
    if why and c.yieldNoFor ~= cue.at and st.log then
      c.yieldNoFor = cue.at
      pcall(LOG.note, id, 'yieldNo', { why = why, back = math.floor(-pl.ahead), sty = c.d.style })
    end
    if out and not why then
      c.yieldedFor, c.sigPend = cue.at, nil
      laneShift(id, v, LN.center(f, out) - f.lat, c)
      noteMove(tr.pos, out)
      c.moving = { from = f.idx, to = out, untilT = clock + LN.MOVE_S, at = clock, plan = LN.center(f, out), planAt = clock }
      c.keepCheck = { at = clock + LN.checkAfter(myV), from = f.idx, to = out, lat = f.lat, kind = 'pass' }
      c.keepNext = math.max(c.keepNext or 0, clock + LN.YIELD_STAY_S)
      c.laneCd = math.max(c.laneCd or 0, clock + LN.YIELD_STAY_S)
      c.heldSince, c.slowSince = nil, nil
      if st.log then pcall(LOG.note, id, 'yield', { from = f.idx, to = out, back = math.floor(-pl.ahead), sty = c.d.style }) end
      return
    end
  end
  if myV < LN.MIN_MS or clock < (c.laneCd or 0) then c.heldSince = nil return end
  local want = c.cap or (limit and (c.d.style == 'reckless' and LN.recklessWant(limit) or limit * 1.3)) or (myV + 5)
  local lead, gap = LN.leadIn(f, others, f.idx, LN.HELD_GAP_M)
  if lead and lead.v < want - LN.HELD_SLOWER_MS and lead.v < myV + 1.5 then
    c.heldSince = c.heldSince or clock
  else
    c.heldSince = nil
  end
  local held = c.heldSince and clock - c.heldSince >= LN.HELD_S
  -- (calm and normal drivers: held behind one much slower than they want to go, a while longer: LN.SLOW_SHARE)
  if lead and lead.v < want * LN.SLOW_SHARE and lead.v < myV + 1.5 then
    c.slowSince = c.slowSince or clock
  else
    c.slowSince = nil
  end
  -- (a normal driver on a road of one lane each way: held well under what it wants, NORMAL_ONC_*)
  if lead and c.d.style == 'normal' and lead.v < want * LN.NORMAL_ONC_SHARE and lead.v < myV + 1.5 then
    c.oncSince = c.oncSince or clock
  else
    c.oncSince = nil
  end
  local passHeld
  if c.d.style == 'reckless' then
    passHeld = held
  else
    passHeld = c.slowSince ~= nil and clock - c.slowSince >= (c.d.style == 'calm' and LN.CALM_HELD_S or LN.SLOW_HELD_S)
  end
  -- (lane moves on a straight road only: a bend ahead within 4 s at its speed, no move)
  local bendM = bendAhead(nodes, tr.pos, tr.n1, tr.n2, LN.moveLook(myV))
  local straight = bendM ~= nil and bendM <= LN.MOVE_STRAIGHT_DEG and steady
  -- Two lanes or more its way: each style keeps to its lane by speed, and a reckless driver held by a slower car passes
  -- it on the inner side; every move on a straight road only. (In game 2026-11-29 9:17 a car was "moved" into the same lane
  -- ten times, every 6 s: either the AI went back each time or the lane read for it was wrong; now each move is checked
  -- CHECK_S later, at most one every KEEP_AGAIN_S, and none for NO_EFFECT_S after one that changed nothing.)
  if #f.mine >= 2 then
    -- side by side with one in the next lane at the same speed: the outer one eases off, the inner one speeds up
    local ab = st.lanes and LN.abreastOf(f, others, myV) or nil
    if ab then c.abreastSince = c.abreastSince or clock else c.abreastSince = nil end
    if c.abreastSince and clock - c.abreastSince >= LN.ABREAST_S and clock >= (c.abreastUntil or 0) then
      local iAmOuter = (f.lat > ab.lat) ~= (leftHand == true)
      c.abreastAdj = (iAmOuter and -1 or 1) * LN.ABREAST_KMH / 3.6
      c.abreastBase = myV          -- (a reckless one has no cap of its own: eased off from its speed now, once)
      c.abreastUntil, c.abreastSince = clock + LN.ABREAST_HOLD_S, nil
      if st.log then pcall(LOG.note, id, 'abreast', { other = ab.id, kmh = math.floor(myV * 3.6), outer = iAmOuter }) end
    end
    -- keeping to the style's lane, by speed (LN.keepLane): one lane at a time, when it is clear, no junction near (the
    -- AI's own moves for a turn), checked CHECK_S later (keepCheck above)
    -- (moved there and gone back by itself soon after: its route wants this lane; left alone a while, longer each time)
    local ok = c.keepOk
    if ok and f.idx == ok.from and clock - ok.at < LN.REVERT_S then
      c.reverts = (c.reverts or 0) + 1
      c.keepNext = clock + LN.revertBackoff(c.reverts)
      c.keepOk = nil
      if st.log then pcall(LOG.note, id, 'laneBack', { after = math.floor(clock - ok.at), n = c.reverts,
        leaveS = math.floor(LN.revertBackoff(c.reverts)) }) end
    elseif ok and f.idx == ok.lane and clock - ok.at >= LN.REVERT_S then
      c.keepOk = nil                                -- (it stayed: fine)
    end
    if st.lanes and straight and not held and not c.keepCheck and clock >= (c.keepNext or 0) then
      local target = LN.keepLane(f, c.d.style, leftHand, c.d.keepLeft, c.d.lanePref)
      local step = LN.stepTowards(f, f.idx, target)
      if step and not junctionAhead(nodes, tr, LN.KEEP_JUNCTION_M)
          and LN.laneClear(f, others, step, myV, LN.PASS_CLEAR_BACK_M, LN.KEEP_CLEAR_AHEAD_M)
          and not LN.fastBehind(f, others, f.idx, myV)
          and not LN.playerNear(f, others, f.idx, step, myV, true)
          and not recentMoveNear(tr.pos, step) then
        -- (calm / normal: not in front of a slower car in that lane: it would only have to pass it again)
        local l3 = LN.leadIn(f, others, step, 60)
        if c.d.style == 'reckless' or not (l3 and l3.v < myV - 2) then
          -- (signalling first: the move at a later look, if it still stands then)
          if not signalFirst(id, c, f.idx, step, LN.center(f, step) - f.lat) then return end
          laneShift(id, v, LN.center(f, step) - f.lat, c)
          noteMove(tr.pos, step)
          c.moving = { from = f.idx, to = step, untilT = clock + LN.MOVE_S, at = clock, plan = LN.center(f, step), planAt = clock }
          c.keepCheck = { at = clock + LN.checkAfter(myV), from = f.idx, to = step, lat = f.lat, kind = 'keep' }
          c.keepNext = clock + LN.KEEP_AGAIN_S
          if st.log then
            pcall(LOG.note, id, 'lane', { why = 'keep', from = f.idx, to = step, target = target, lanes = f.o,
              lat = math.floor(f.lat * 100) / 100, w = math.floor(f.w * 100) / 100, sty = c.d.style })
          end
          return
        end
      end
    end
    if not st.lanes or not straight or not passHeld or junctionAhead(nodes, tr, LN.JUNCTION_M) then
      return
    end
    -- (on a straight road only: a pass on the outer side at 112 km/h in a right-hand bend swung the car off the road in
    -- front of the player, in game 2026-11-29 11:00)
    -- The inner side first; else the outer one, when it is no slower there (LN.outerFree): held in the inner lane, with no
    -- lane further in, a reckless DC5 sat 17 s behind a calm car put in front of it, the outer lane going faster beside it
    -- ("they floor it, then move over and dawdle behind the traffic", the user, 2026-12-02).
    local inner = leftHand and f.idx + 1 or f.idx - 1
    local outer = leftHand and f.idx - 1 or f.idx + 1
    for _, side in ipairs({ inner, outer }) do
      local mine = false
      for _, i in ipairs(f.mine) do if i == side then mine = true end end
      -- (and not with one coming up fast behind it in its own lane: that one is about to pull out to pass, LN.fastBehind)
      if mine and LN.laneClear(f, others, side, myV, LN.passBack(c.d.style), LN.PASS_CLEAR_AHEAD_M)
          and (side == inner or LN.outerFree(f, others, side, lead))
          and not LN.fastBehind(f, others, f.idx, myV) and not LN.playerNear(f, others, f.idx, side, myV, true)
          and not recentMoveNear(tr.pos, side) then
        if not signalFirst(id, c, f.idx, side, LN.center(f, side) - f.lat) then return end
        laneShift(id, v, LN.center(f, side) - f.lat, c)
        noteMove(tr.pos, side)
        c.moving = { from = f.idx, to = side, untilT = clock + LN.MOVE_S, at = clock, plan = LN.center(f, side), planAt = clock }
        c.keepCheck = { at = clock + LN.checkAfter(myV), from = f.idx, to = side, lat = f.lat, kind = 'pass' }
        c.laneCd = clock + LN.MULTI_PASS_COOLDOWN_S
        c.heldSince, c.slowSince = nil, nil
        if st.log then pcall(LOG.note, id, 'lane', { to = side, from = f.idx, why = 'pass', sty = c.d.style,
          outer = side == outer or nil }) end
        return
      end
    end
    return
  end
  -- one lane each way: a reckless driver passes the one dawdling ahead on the oncoming lane; a normal one, more carefully,
  -- one well under what it wants (NORMAL_ONC_*); a calm one never
  local normal = c.d.style == 'normal'
  if not st.overtake or c.d.style == 'calm' then return end
  if normal then
    if not (c.oncSince and clock - c.oncSince >= LN.NORMAL_ONC_HELD_S) then return end
  elseif not held then return end
  local plan, why, extra = oncomingPlan(c, f, others, tr, nodes, leftHand, limit, myV, lead, gap)
  if not plan then return noPass(id, c, why, extra) end
  local lane, last, cars, qV, t, need = plan.lane, plan.last, plan.cars, plan.qV, plan.t, plan.need
  -- (ai.reset first: in traffic mode it runs setMode, which turns driveInLane back on and the speed mode to "legal"
  -- (vehicle ai.lua); sent after "off", as it was until 2026-12-01, it undid both, and every pass stayed in its own lane
  -- at the road's limit until given up as stuck)
  send(id, 'ai.reset() ai.driveInLane("off") ai.setSpeedMode("off")')
  c.pass = { lead = last.id, first = lead.id, lane = lane, at = clock, stage = 'setup', home = f.idx, qV = qV }
  c.sig, c.sigOff = nil, nil           -- (the reset turned any off)
  c.pass.outSide = signalOn(id, c, LN.center(f, lane) - f.lat, math.max(0.4, LN.signalLead(c.d.style)) + LN.signalFor(myV))
  c.sent, c.sentMode = nil, nil
  c.resendUntil = clock + RESET_RESEND_S
  c.heldSince, c.oncSince = nil, nil
  if st.log then pcall(LOG.note, id, 'passStart', { sty = c.d.style, lead = lead.id, last = last.id, cars = cars, gap = math.floor(gap),
    leadKmh = math.floor(lead.v * 3.6), need = math.floor(need), t = math.floor(t * 10) / 10 }) end
end

-- -> true when done with it (launched or not to be)
local function tryLaunch(id, v, c, nodes, wf, data)
  local w = c.launch
  if v.state == 'fadeIn' or (v.state == 'active' and v.respawnActive ~= true) then
    w.since = w.since or clock
    -- (one coming up fast behind: away at once, at its speed, not after LAUNCH_AFTER_S)
    if not w.flee and clock - w.since >= S.FLEE_AFTER_S and not modCars.ids[id] then
      local okB, bv = pcall(carBehind, data or {}, id, v.tracking, tonumber(v.speed) or 0)
      if okB and bv then w.flee = bv end
    end
    if not w.flee and clock - w.since < LAUNCH_AFTER_S then return false end
  else
    return clock > w.expires
  end
  if simTimeAuthority and simTimeAuthority.getPause and simTimeAuthority.getPause() then return false end
  if modCars.ids[id] then return true end      -- (a mod car: Earth's push only, made soft in it: MC.NO_LAUNCH)
  local tr = v.tracking
  if not (tr and tr.n1 ~= '' and tr.pos) then return clock > w.expires end
  if math.abs(tonumber(tr.alignment) or 0) < S.LAUNCH_ALIGN or tr.isOnRoad == false then return true end
  -- (near a junction: no push at all, as BeamNG.Earth's own launch: a red light, a stop line, a crossing blocked by
  -- other cars are not looked at; it starts from standing)
  if nearJunction(nodes, tr) then
    if st.log then pcall(LOG.note, id, 'launchNo', { why = 'junction' }) end
    return true
  end
  local bend = bendAhead(nodes, tr.pos, tr.n1, tr.n2, S.LAUNCH_BEND_M)
  if not bend then return true end                                  -- (the road not known: as placed)
  local limit = limitOf(edgeOf(nodes, tr.n1, tr.n2)) or tonumber(tr.speedLimit)
  local target = S.launchSpeed(c.d, limit, S.cap(c.d, limit, wf))
  if w.flee then target = S.fleeTarget(target, w.flee, c.hp, c.kg) end
  -- (before a bend: softly, S.softLaunch, not left standing)
  local soft = S.softLaunch(bend)
  if target and soft and soft < target then target = soft else soft = nil end
  local ahead = carAhead(data or {}, id, tr, S.LAUNCH_AHEAD_M)
  if target and ahead then target = math.min(target, ahead) end
  -- (and the push cap by the car ahead, here before the push is queued, not only in the car: S.pushCap; 0: none)
  local w2 = capWatch[id]
  if target and w2 and w2.cap then target = math.min(target, w2.cap) end
  if not target or target < 5 or (tonumber(v.speed) or 0) >= target - 2 then return true end
  send(id, launchCommand(target))
  c.launched = target
  if st.log then pcall(LOG.note, id, 'launch', { target = math.floor(target * 36) / 10, from = math.floor((v.speed or 0) * 36) / 10,
    flee = w.flee and math.floor(w.flee * 36) / 10 or nil, soft = soft and 'bend' or nil,
    bend = soft and math.floor(bend) or nil }) end
  return true
end

-- A car given back to the game: the legal speed and the aggression its own personality gives it.
local function release(id, v)
  if cars[id] and cars[id].pass then send(id, 'ai.driveInLane("on") ai.reset()') end
  if cars[id] then signalOff(id, cars[id]) end
  if sigHooked[id] then send(id, SIG_UNHOOK) sigHooked[id] = nil end    -- (the game's own lights again)
  if patched[id] then send(id, MC.UNPATCH) patched[id] = nil end     -- (its own launch again, no push cap left)
  if cars[id] and cars[id].sentMode then
    send(id, 'ai.setSpeedMode("legal")')
    if v and v.role and v.role.setAggression then pcall(v.role.setAggression, v.role) end
  end
  cars[id] = nil
end

local function releaseAll()
  local gt = rawget(_G, 'gameplay_traffic')
  local data = gt and gt.getTrafficData and gt.getTrafficData() or {}
  for id in pairs(cars) do release(id, data[id]) end
  cars = {}
end

-- The game's data of a car's configuration (Power, Weight, 0-100 km/h ...), by its model and config file, cached.
-- -> info, model, config | nil
local carInfoCache = {}
local function carInfo(id)
  local obj = getObjectByID(id)
  if not obj then return nil end
  local model = obj.jbeam
  local pc = obj.partConfig
  if type(model) ~= 'string' then return nil end
  local key = type(pc) == 'string' and pc:match('([^/\\]+)%.pc$') or nil
  local ck = model .. '|' .. tostring(key)
  if carInfoCache[ck] == nil then
    local info = false
    local cv = rawget(_G, 'core_vehicles')
    local function configsOf(mname)
      local ok, m = pcall(cv.getModel, mname)
      return ok and type(m) == 'table' and type(m.configs) == 'table' and next(m.configs) and m.configs or nil
    end
    if cv and cv.getModel and key then
      local cfgs = configsOf(model)
      local c = cfgs and cfgs[key] or nil
      if type(c) == 'table' and (c.Power or c['0-100 km/h']) then
        info = { Power = c.Power, Weight = c.Weight, ['0-100 km/h'] = c['0-100 km/h'] }
      else
        -- a stand-in with no data of its own (BeamNG.Earth's traffic: simple_traffic's "bastion_sport", "etkc_kc6"):
        -- the real model it is named after and that model's configuration with the most words of the rest
        local real, rest = nil, nil
        for i = #key, 2, -1 do
          if key:sub(i, i) == '_' and configsOf(key:sub(1, i - 1)) then real, rest = key:sub(1, i - 1), key:sub(i + 1) break end
        end
        -- (a mod car whose configuration has no figures: its model's configuration nearest by name that has them)
        if not real and cfgs then real, rest = model, key end
        local rc = real and configsOf(real)
        if rc then
          local words = {}
          for w in rest:lower():gmatch('[^_]+') do if w ~= 'eu' and w ~= 'us' and w ~= 'parked' then words[#words + 1] = w end end
          local best, bestScore = nil, -1
          for ckey, cd in pairs(rc) do
            if type(cd) == 'table' and (cd.Power or cd['0-100 km/h']) then
              local name = (ckey .. ' ' .. tostring(cd.Configuration or '')):lower()
              local score = 0
              for _, w in ipairs(words) do if name:find(w, 1, true) then score = score + 1 end end
              -- (a tie: the stronger for a sporty name, the weaker otherwise)
              local sporty = S.sportyName(rest)
              local pw = tonumber(cd.Power) or 0
              local better = score > bestScore or (score == bestScore and best and
                ((sporty and pw > (tonumber(best.Power) or 0)) or (not sporty and pw < (tonumber(best.Power) or 0))))
              if better then best, bestScore = cd, score end
            end
          end
          if best then info = { Power = best.Power, Weight = best.Weight, ['0-100 km/h'] = best['0-100 km/h'], from = real } end
        end
        if not info and S.sportyName(key) then info = { ['0-100 km/h'] = 6 } end      -- (by the name alone)
        if not info then                                    -- (... or the model's name and brand: a mod's info.json)
          local okM, md = pcall(cv.getModel, model)
          local mm = okM and type(md) == 'table' and md.model or nil
          local c0 = cfgs and cfgs[key] or nil
          if mm and (S.sportyName(tostring(mm.Name or '') .. ' ' .. tostring(mm.Brand or '') .. ' ' .. model)
              or (type(c0) == 'table' and S.sportyName(c0.Configuration))) then
            info = { ['0-100 km/h'] = 6 }
          end
        end
      end
    end
    carInfoCache[ck] = info
  end
  return carInfoCache[ck] or nil, model, key
end
M._carInfo = carInfo     -- (tests)

local function isFree(id, v, player)
  local role = v.role
  return v.isAi and id ~= player and role and role.name == 'standard' and role.state == 'none'
    and role.actionName == 'none' and v.state == 'active'
end

------------------------------------------------------------------------------------------------------------------------
-- BeamMP: the traffic local to each player. BeamMP sends every car its game spawns to the server (MPVehicleGE
-- onVehicleSpawned -> sendVehicleSpawn), the traffic and the parked cars too; the other players then drive copies of
-- them, steered by its input packets and pulled towards its positions (positionVE: 0.3 s of prediction at most, teleport
-- past a threshold), and at traffic speeds the copies ran onto the oncoming lane and crashed while the car itself drove
-- on fine (the user, 2026-12-01). The server's MaxCars (6 then) also deleted traffic cars the game had just spawned, and
-- the stock traffic.lua stopped on the missing car: no traffic at all, only the parked cars.
-- So while a group of traffic or parked cars spawns (core_multiSpawn.spawnGroup, its name autoTraffic*, autoParking or
-- this mod's mod cars: MPLOCAL_GROUPS), BeamMP's onVehicleSpawned is not called for its cars: they stay this game's own
-- (BeamMP keeps lists of the cars it knows and leaves the others alone). The groups spawn one after another (multiSpawn's
-- queue), each ending with onVehicleGroupSpawned: a FIFO of the groups asked for says which one spawns now. Cars the
-- player spawns are synced as before.
local MPLOCAL_GROUPS = { '^autoTraffic', '^autoParking', '^' .. MC.GROUP .. '$' }
local mp = { groups = {}, wrapSpawned = nil, origSpawned = nil, wrapGroup = nil, origGroup = nil, skipped = 0 }

local function mpLocalName(name)
  if type(name) ~= 'string' then return false end
  for _, pat in ipairs(MPLOCAL_GROUPS) do if name:find(pat) then return true end end
  return false
end
M._mpLocalName = mpLocalName

local function mpGroupDone(name)
  local head = mp.groups[1]
  if head and (head.name == name or not name) then table.remove(mp.groups, 1) end
end

local function mpSession()
  local core = rawget(_G, 'MPCoreNetwork')
  if not (core and core.isMPSession) then return false end
  local ok, on = pcall(core.isMPSession)
  return ok and on == true
end

local function wrapMpLocal(want)
  local ms, mv = rawget(_G, 'core_multiSpawn'), rawget(_G, 'MPVehicleGE')
  local ext = rawget(_G, 'extensions')
  want = want and mpSession() and ms and type(ms.spawnGroup) == 'function' and mv and type(mv.onVehicleSpawned) == 'function'
  if want then
    if ms.spawnGroup ~= mp.wrapGroup then
      local orig = ms.spawnGroup
      mp.origGroup = orig
      mp.wrapGroup = function(group, amount, options)
        if amount and amount > 0 then
          mp.groups[#mp.groups + 1] = { name = options and options.name, isLocal = mpLocalName(options and options.name) }
        end
        return orig(group, amount, options)
      end
      ms.spawnGroup = mp.wrapGroup
    end
    if mv.onVehicleSpawned ~= mp.wrapSpawned then
      local orig = mv.onVehicleSpawned
      mp.origSpawned = orig
      mp.wrapSpawned = function(id, ...)
        local head = mp.groups[1]
        if head and head.isLocal then
          mp.skipped = mp.skipped + 1
          return                                    -- (a traffic or parked car: kept out of BeamMP)
        end
        return orig(id, ...)
      end
      mv.onVehicleSpawned = mp.wrapSpawned
      if ext and ext.hookUpdate then pcall(ext.hookUpdate, 'onVehicleSpawned') end   -- (the hook's cached list rebuilt)
    end
  else
    if ms and mp.wrapGroup and ms.spawnGroup == mp.wrapGroup then ms.spawnGroup = mp.origGroup end
    if mv and mp.wrapSpawned and mv.onVehicleSpawned == mp.wrapSpawned then
      mv.onVehicleSpawned = mp.origSpawned
      if ext and ext.hookUpdate then pcall(ext.hookUpdate, 'onVehicleSpawned') end
    end
    mp.wrapGroup, mp.wrapSpawned, mp.groups = nil, nil, {}
  end
end
M._mp = function() return mp end

------------------------------------------------------------------------------------------------------------------------
-- Invisible obstacles on the road (obstacles.lua): BeamNG.Earth's tree collision where no tree is drawn.

local obstAt, obstAskAt = -1e9, -1e9
-- BeamNG.Earth's tree items' positions, read once each (getPosition on thousands of items each look was what made the
-- looks wait a second for each other: a car at 195 km/h saw its obstacle 7.6 m ahead, in game 21:43)
local itemPos = setmetatable({}, { __mode = 'k' })
local probes = {}             -- obstacles seen, looked at again after the next collision rebuild

local function rayStatic(o, d, len)
  if not castRayStatic then return nil end
  local ok, hit = pcall(castRayStatic, o, d, len)
  if ok and type(hit) == 'number' and hit < len then return hit end
  return nil
end
local function groundZ(x, y, z)
  local hit = rayStatic(vec3(x, y, z + 2.5), vec3(0, 0, -1), 8)
  return hit and (z + 2.5 - hit) or nil
end

-- What a ray from o along d hits within len: "Class:name" (Engine.castRay names the object: a TerrainBlock, a TSStatic
-- of BeamNG.Earth's roads, a Forest; nil: not known)
local function rayObject(o, d, len)
  local eng = rawget(_G, 'Engine')
  if not (eng and eng.castRay) then return nil end
  local ok, r = pcall(eng.castRay, o, vec3(o.x + d.x * len, o.y + d.y * len, o.z + d.z * len), true, false)
  local obj = ok and type(r) == 'table' and r.obj or nil
  if not obj then return nil end
  local okC, cls = pcall(function() return obj:getClassName() end)
  local okN, name = pcall(function() return obj:getName() end)
  -- (and a TSStatic's shape file: BeamNG.Earth's are unnamed, "TSStatic:" told nothing of a box on the road, 2026-12-02)
  local okS, shape = pcall(function() return obj.shapeName end)
  shape = okS and type(shape) == 'string' and shape ~= '' and shape:match('[^/]+$') or nil
  return string.format('%s:%s%s', okC and tostring(cls) or '?', okN and tostring(name) or '?', shape and (' ' .. shape) or '')
end

local function earthRoads()
  local r = package.loaded['beamngEarth/roads']
  return type(r) == 'table' and r or nil
end

-- BeamNG.Earth's tree items within ITEM_M of (x, y): { x, y, shape, solid, ghost, moved } (their own positions:
-- where their collision is; a ghost or moved tile's Forest draws them elsewhere)
local function treeItemsNear(x, y, r)
  r = r or OB.ITEM_M
  local tr = package.loaded['beamngEarth/trees']
  if not (tr and tr.debugTiles) then return {} end
  local okT, tiles = pcall(tr.debugTiles)
  if not okT or type(tiles) ~= 'table' then return {} end
  -- (nil: the items' positions could not be read at all, so nothing can be told about them)
  local out, looked, read = {}, 0, 0
  for _, t in pairs(tiles) do
    local h = (t.half or 128) + r
    if t.made and t.cx and math.abs(t.cx - x) <= h and math.abs(t.cy - y) <= h then
      for i, it in pairs(t.made) do
        looked = looked + 1
        if looked > 60000 then return out end
        local p = itemPos[it]
        if not p then
          local okP, pp = pcall(function() return it:getPosition() end)
          if okP and pp then p = { x = pp.x, y = pp.y } itemPos[it] = p end
        end
        if p then read = read + 1 end
        if looked >= 20 and read == 0 then return nil end
        if p and math.abs(p.x - x) <= r and math.abs(p.y - y) <= r then
          out[#out + 1] = { x = p.x, y = p.y, shape = t.madeShape and t.madeShape[i] and tostring(t.madeShape[i]):match('[^/]+$'),
            solid = t.solid and t.solid[i] == true, ghost = t.ghost == true, moved = t.moved ~= nil }
        end
      end
    end
  end
  if looked > 0 and read == 0 then return nil end
  return out
end

-- The road segments round a car (its edge and the ones joining it): { ax, ay, bx, by, halfWidth }
local function roadSegs(nodes, tr)
  local segs = {}
  local function add(a, b)
    local na, nb = nodes[a], nodes[b]
    if na and nb and na.pos and nb.pos then
      segs[#segs + 1] = { na.pos.x, na.pos.y, nb.pos.x, nb.pos.y, ((na.radius or 0) + (nb.radius or 0)) * 0.5 }
    end
  end
  add(tr.n1, tr.n2)
  -- (two edges on from each end: a hit is in a car's way only on a segment's own stretch, OB.inPath, and 150 m ahead
  -- lies past the next edge as often as not)
  local seen = { [tr.n1] = true, [tr.n2] = true }
  local ring = { tr.n1, tr.n2 }
  for _ = 1, 2 do
    local nextRing = {}
    for _, n in ipairs(ring) do
      local nn = nodes[n]
      for other in pairs(nn and nn.links or {}) do
        if not seen[other] then
          add(n, other)
          seen[other] = true
          nextRing[#nextRing + 1] = other
        end
      end
    end
    ring = nextRing
  end
  return segs
end

local function askRebuild(x, y)
  local roads = earthRoads()
  if not (roads and roads.requestCollision) or clock - obstAskAt < OB.REQUEST_GAP_S then return false end
  obstAskAt = clock
  return pcall(roads.requestCollision, { x - 5, y - 5, 0, x + 5, y + 5, 0 }) == true
end

-- Pits ahead (obstacles.lua PIT_*): the ground every PIT_STEP_M along the car's way within len, while in its way along
-- the road. -> { d (m from the car), x, y (the edge), bx, by (past it), z (the ground at the edge), depth } | nil
local function groundBelow(x, y, fromZ)
  local hit = rayStatic(vec3(x, y, fromZ), vec3(0, 0, -1), OB.PIT_RAY_M)
  return hit and (fromZ - hit) or false
end
local function pitAhead(pos, d, gz, len, segs)
  local hl = math.sqrt(d.x * d.x + d.y * d.y)
  if hl < 0.01 then return nil end
  local hx, hy = d.x / hl, d.y / hl
  local samples = { { d = 0, z = gz, x = pos.x, y = pos.y } }
  local dist = OB.RAY_FWD_M
  while dist <= len do
    local x, y = pos.x + hx * dist, pos.y + hy * dist
    if not OB.inPath(x, y, pos.x, pos.y, hx, hy, segs) then break end
    local prev = samples[#samples]
    samples[#samples + 1] = { d = dist, x = x, y = y, z = groundBelow(x, y, prev.z + OB.PIT_UP_M) }
    if not samples[#samples].z then break end
    dist = dist + OB.PIT_STEP_M
  end
  local i, depth = OB.pitEdge(samples)
  if not i then return nil end
  local a, b = samples[i], samples[i + 1]
  return { d = a.d, x = a.x, y = a.y, bx = b.x, by = b.y, z = a.z, depth = depth }
end
-- still a pit there (a hold's or a probe's: { bx, by, z })?
local function pitStill(p)
  local z = groundBelow(p.bx, p.by, p.z + OB.PIT_UP_M)
  return not z or p.z - z >= OB.PIT_DROP_M
end
M._pitAhead = pitAhead       -- (tests)

-- A car the player sees, an obstacle in its lane ahead: into the next lane its way when that one is free of cars and of
-- the obstacle, and there is room (obstacles.lua MOVE_ROOM, PASS_S). -> the lane moved to | nil (stopped instead)
local function obstacleDodge(id, v, c, tr, nodes, objs, o, d, hit, spd)
  if not st.lanes or c.pass or (c.moving and clock < c.moving.untilT) then return nil end
  if hit < LN.moveDist(spd) * OB.MOVE_ROOM then return nil end
  local f = roadFrame(nodes, tr)
  if not f or f.n < 2 then return nil end
  local others = othersIn(f, id, tr.pos, objs)
  for _, side in ipairs(OB.sideLanes(f.idx, f.mine, f.n)) do
    local shift = LN.center(f, side) - f.lat
    local free = not rayStatic(vec3(o.x + f.rx * shift, o.y + f.ry * shift, o.z), d, hit + 15)
    if free and LN.laneClear(f, others, side, spd, LN.PASS_CLEAR_BACK_M, LN.PASS_CLEAR_AHEAD_M)
        and not LN.playerNear(f, others, f.idx, side, spd, true) and not recentMoveNear(tr.pos, side) then
      laneShift(id, v, shift, c)
      noteMove(tr.pos, side)
      c.moving = { from = f.idx, to = side, untilT = clock + LN.MOVE_S, at = clock, plan = LN.center(f, side), planAt = clock,
        dodge = true }
      c.keepCheck = nil
      c.keepNext = math.max(c.keepNext or 0, clock + hit / math.max(spd, 1) + OB.PASS_S)
      return side
    end
  end
  return nil
end

-- The rays across the car and at two heights (OB.RAYS) from its front along d within len: the nearest hit standing up
-- out of the ground -> o (its ray's origin), hit (m), hz (its height), bz (the ground short of it), hx, hy | nil
local function castAhead(pos, d, gz, len)
  local hl = math.sqrt(d.x * d.x + d.y * d.y)
  local rx, ry = 0, 0
  if hl > 0.01 then rx, ry = d.y / hl, -d.x / hl end
  local o, hit, hz, bz, hx, hy
  for _, ray in ipairs(OB.RAYS) do
    local side, up = ray[1], ray[2]
    local oo = vec3(pos.x + d.x * OB.RAY_FWD_M + rx * side, pos.y + d.y * OB.RAY_FWD_M + ry * side,
      gz + up + d.z * OB.RAY_FWD_M)
    local hh = rayStatic(oo, d, len)
    if hh and (not hit or hh < hit) then
      local back = math.max(0, hh - 0.4)
      local bzz = groundZ(oo.x + d.x * back, oo.y + d.y * back, oo.z + d.z * back)
      local hzz = oo.z + d.z * hh
      if OB.standing(hzz, bzz) then
        o, hit, hz, bz, hx, hy = oo, hh, hzz, bzz, oo.x + d.x * hh, oo.y + d.y * hh
      end
    end
  end
  return o, hit, hz, bz, hx, hy
end

local function obstacleScan(data, nodes, playerPos, objs)
  if clock - obstAt < OB.SCAN_S or not castRayStatic or not playerPos then return end
  obstAt = clock
  local roads = earthRoads()
  local reloads = roads and roads.reloads and select(2, pcall(roads.reloads)) or nil
  -- the ones seen before: after a rebuild, gone or still there?
  for i = #probes, 1, -1 do
    local p = probes[i]
    if type(reloads) == 'number' and p.reloads and reloads > p.reloads then
      local still
      if p.pit then still = pitStill(p) or nil else still = rayStatic(p.o, p.d, p.len + 2) end
      if st.log then pcall(LOG.note, p.id, 'obstacleAfterRebuild', { kind = p.kind, gone = still == nil,
        s = math.floor((clock - p.t) * 10) / 10 }) end
      table.remove(probes, i)
    elseif clock - p.t > OB.PROBE_MAX_S then
      table.remove(probes, i)
    end
  end
  local gt = rawget(_G, 'gameplay_traffic')
  local function away(id)
    local tp = gt and ((gt.forceTeleport == guardedTeleport and origTeleport) or gt.forceTeleport)
    if tp then pcall(tp, id) end
  end
  for id, c in pairs(cars) do
    local v = data[id]
    local tr = v and v.tracking
    local obj = getObjectByID(id)
    local spd = v and tonumber(v.speed) or 0
    local hold = c.obstHold
    if hold then
      -- stopping short of an obstacle: put elsewhere once the player looks away, or HOLD_S on (let go then, it drove into
      -- the thing still standing there); let go once it is gone
      local okS, seen = pcall(seenByCamera, id)
      local still
      if hold.pit then still = pitStill(hold) else still = rayStatic(hold.o, hold.d, hold.len + 2) ~= nil end
      if not still then
        c.obstHold, c.abortCap, c.abortUntil = nil, nil, nil
        if st.log then pcall(LOG.note, id, 'obstacleLetGo', { s = math.floor((clock - hold.at) * 10) / 10 }) end
      elseif not (okS and seen) or clock > hold.untilT then
        c.obstHold, c.abortCap, c.abortUntil = nil, nil, nil
        away(id)
        if st.log then pcall(LOG.note, id, 'obstacleAway', { s = math.floor((clock - hold.at) * 10) / 10,
          seen = (okS and seen) or nil }) end
      else
        -- (the cap by how far its front is from the thing now: OB.stopCap)
        local rem = hold.len
        local okP, pos = pcall(function() return obj and obj:getPosition() end)
        if okP and pos and hold.x then
          rem = math.sqrt((hold.x - pos.x) ^ 2 + (hold.y - pos.y) ^ 2) - OB.RAY_FWD_M
        end
        -- (and anything nearer in its way now: stopping for a lamp 94 m off it crept into the ground standing over the
        -- road nearer than that, in game 2026-12-02; then that one is the one it stops for)
        local okD, dir = pcall(function() return obj and obj:getDirectionVector() end)
        if okP and pos and okD and dir and tr and tr.n1 and tr.n1 ~= '' and rem > 0 then
          local dl = math.sqrt(dir.x * dir.x + dir.y * dir.y + dir.z * dir.z)
          if dl > 0.1 then
            local d = vec3(dir.x / dl, dir.y / dl, dir.z / dl)
            local gz = groundZ(pos.x, pos.y, pos.z) or (pos.z - 0.4)
            local o, hit, _, _, hx, hy = castAhead(pos, d, gz, rem)
            if hit and hit < rem and OB.inPath(hx, hy, pos.x, pos.y, d.x, d.y, roadSegs(nodes, tr)) then
              rem = hit
              hold.o, hold.d, hold.len, hold.x, hold.y, hold.pit = o, d, hit, hx, hy, nil
              if st.log then pcall(LOG.note, id, 'obstacleNearer', { dist = math.floor(hit * 10) / 10,
                obj = rayObject(o, d, hit + 0.5) }) end
            end
          end
        end
        c.abortCap, c.abortUntil = OB.stopCap(rem), clock + 1
      end
    elseif obj and tr and tr.pos and tr.n1 and tr.n1 ~= '' and spd >= OB.MIN_MS
        and (tr.pos.x - playerPos.x) ^ 2 + (tr.pos.y - playerPos.y) ^ 2 <= OB.NEAR_M * OB.NEAR_M then
      local okD, dir = pcall(obj.getDirectionVector, obj)
      local okP, pos = pcall(obj.getPosition, obj)
      if okD and dir and okP and pos then
        local dl = math.sqrt(dir.x * dir.x + dir.y * dir.y + dir.z * dir.z)
        if dl > 0.1 then
          local d = vec3(dir.x / dl, dir.y / dl, dir.z / dl)
          local gz = groundZ(pos.x, pos.y, pos.z) or (pos.z - 0.4)
          local len = OB.rayLen(spd)
          -- rays across the car and at two heights (OB.RAYS): the nearest hit standing up out of the ground
          local acted = false
          local o, hit, hz, bz, hx, hy = castAhead(pos, d, gz, len)
          if hit then
            local segs = roadSegs(nodes, tr)
            local on, lat = OB.onRoad(hx, hy, segs)
            local inPath, across = OB.inPath(hx, hy, pos.x, pos.y, d.x, d.y, segs)
            -- (one already watched: what it was taken for, and only the car's own action, no new entry or log: the cars
            -- after the first one went on into a known one)
            local known = (on or inPath) and OB.known(probes, hx, hy) or nil
            local kind, item, dItem, near, dNear, objName
            if known then
              kind = known.kind
            elseif on or inPath then
              local items = treeItemsNear(hx, hy, OB.LOG_ITEM_M)
              item, dItem = OB.nearestItem(items, hx, hy)
              near, dNear = OB.nearestItem(items, hx, hy, OB.LOG_ITEM_M)
              objName = rayObject(o, d, hit + 0.5)
              kind = OB.kind(item, near, objName)
              if not items and kind ~= 'ground' then kind = 'unknown' end
            end
            local seen, act, moved = false, nil, nil
            if kind then
              local okS, sv = pcall(seenByCamera, id)
              seen = okS and sv == true
              act = OB.act(kind, hit, spd, seen, inPath)
              acted = act ~= nil
              if act == 'slow' and inPath then
                -- (moving round it already: still seen in the old lane until over)
                local mv = c.moving
                if mv and mv.dodge and clock < mv.untilT then moved = mv.to
                else moved = obstacleDodge(id, v, c, tr, nodes, objs, o, d, hit, spd) end
              end
              if act == 'away' then
                away(id)
              elseif act == 'slow' and not moved then
                c.obstHold = { at = clock, untilT = clock + OB.HOLD_S, o = o, d = d, len = hit, x = hx, y = hy }
                c.abortCap, c.abortUntil = OB.stopCap(hit), clock + 1
              end
              if known and act and st.log and clock - (c.obstNoteAt or -1e9) >= 2 then
                c.obstNoteAt = clock
                pcall(LOG.note, id, 'obstacleAgain', { kind = kind, dist = math.floor(hit * 10) / 10,
                  kmh = math.floor(spd * 3.6), act = act, moved = moved, inPath = inPath or nil })
              end
            end
            if kind and not known then
              local asked = kind ~= 'tree' and askRebuild(hx, hy) or false
              probes[#probes + 1] = { x = hx, y = hy, o = o, d = d, len = hit, t = clock, id = id, kind = kind,
                reloads = type(reloads) == 'number' and reloads or nil }
              -- (the terrain there: over the road just past the hit, it is the ground itself standing up, not a thing)
              local terr = nil
              local ct = rawget(_G, 'core_terrain')
              if ct and ct.getTerrainHeight and bz then
                local okT, th = pcall(ct.getTerrainHeight, vec3(hx + d.x * 0.3, hy + d.y * 0.3, hz))
                if okT and tonumber(th) then terr = math.floor((th - bz) * 100) / 100 end
              end
              if st.log then
                pcall(LOG.note, id, 'obstacle', { kind = kind, dist = math.floor(hit * 10) / 10, kmh = math.floor(spd * 3.6),
                  h = bz and math.floor((hz - bz) * 100) / 100 or nil, lat = lat and math.floor(lat * 10) / 10 or nil,
                  terrain = terr, up = math.floor((o.z - (gz + d.z * OB.RAY_FWD_M)) * 100) / 100,
                  near = near and near.shape or nil, dNear = dNear and math.floor(dNear * 10) / 10 or nil,
                  obj = objName,
                  shape = item and item.shape or nil, solid = item and item.solid or nil, dItem = dItem and math.floor(dItem * 10) / 10 or nil,
                  dPlayer = math.floor(math.sqrt((hx - playerPos.x) ^ 2 + (hy - playerPos.y) ^ 2)), seen = seen,
                  act = act, asked = asked, inPath = inPath or nil, across = across and math.floor(across * 10) / 10 or nil,
                  moved = moved })
              end
            end
          end
          -- a pit in its way (obstacles.lua PIT_*): stopped short of it, or put elsewhere unseen; never driven round
          if not acted then
            local pit = pitAhead(pos, d, gz, len, roadSegs(nodes, tr))
            if pit then
              local okS, sv = pcall(seenByCamera, id)
              local seen = okS and sv == true
              local act = OB.act('pit', pit.d, spd, seen, true)
              if act == 'away' then
                away(id)
              elseif act == 'slow' then
                c.obstHold = { at = clock, untilT = clock + OB.HOLD_S, pit = true, x = pit.x, y = pit.y, bx = pit.bx,
                  by = pit.by, z = pit.z, len = pit.d }
                c.abortCap, c.abortUntil = OB.stopCap(pit.d - OB.RAY_FWD_M), clock + 1
              end
              local known = OB.known(probes, pit.bx, pit.by)
              if not known then
                local asked = askRebuild(pit.bx, pit.by)
                probes[#probes + 1] = { x = pit.bx, y = pit.by, bx = pit.bx, by = pit.by, z = pit.z, pit = true, t = clock,
                  id = id, kind = 'pit', reloads = type(reloads) == 'number' and reloads or nil }
                if st.log then
                  pcall(LOG.note, id, 'pit', { dist = math.floor(pit.d * 10) / 10, depth = pit.depth and math.floor(pit.depth * 10) / 10,
                    kmh = math.floor(spd * 3.6), seen = seen, act = act, asked = asked,
                    dPlayer = math.floor(math.sqrt((pit.bx - playerPos.x) ^ 2 + (pit.by - playerPos.y) ^ 2)) })
                end
              elseif act and st.log and clock - (c.obstNoteAt or -1e9) >= 2 then
                c.obstNoteAt = clock
                pcall(LOG.note, id, 'obstacleAgain', { kind = 'pit', dist = math.floor(pit.d * 10) / 10,
                  kmh = math.floor(spd * 3.6), act = act })
              end
            end
          end
        end
      end
    end
  end
end
M._obstacleScan = obstacleScan       -- (tests)
M._probes = function() return probes end

-- BeamNG.Earth's solid trees removed but still colliding: a rebuild sooner (obstacles.lua, STALE_*)
local stale = { prev = nil, at = -1e9, pending = false }

-- BeamNG.Earth's far clumps never collide (obstacles.lua clumpGroups): the groups this mod put into its NO_COLLIDE
local clumpsSet = nil
local function clumpFix(want)
  local trees = package.loaded['beamngEarth/trees']
  if not (trees and type(trees.NO_COLLIDE) == 'table' and type(trees.FAR_ONLY) == 'table') then return end
  if want then
    local add = OB.clumpGroups(trees.FAR_ONLY, trees.NO_COLLIDE)
    if #add == 0 then return end
    clumpsSet = clumpsSet or {}
    for _, g in ipairs(add) do trees.NO_COLLIDE[g] = true clumpsSet[g] = true end
    if trees.refresh then pcall(trees.refresh) end          -- (every tile looked at again: solid fillers made anew)
    if st.log then pcall(LOG.note, 0, 'clumpsNonSolid', { groups = table.concat(add, ',') }) end
  elseif clumpsSet then
    for g in pairs(clumpsSet) do trees.NO_COLLIDE[g] = nil end
    clumpsSet = nil
    if trees.refresh then pcall(trees.refresh) end
  end
end
M._clumpFix = clumpFix

local function staleRestore()
  pcall(clumpFix, false)
  local roads = earthRoads()
  if roads then
    if stale.wrapper and roads.deferWhileRolling == stale.wrapper then roads.deferWhileRolling = stale.origDefer end
    if stale.origEvery and roads.RELOAD_EVERY_S == OB.STALE_GAP_S then roads.RELOAD_EVERY_S = stale.origEvery end
  end
  stale.wrapper, stale.origDefer, stale.origEvery, stale.pending, stale.prev = nil, nil, nil, false, nil
end
M._staleRestore = staleRestore

local function staleScan(playerPos)
  if clock - stale.at < OB.STALE_SCAN_S or not playerPos then return end
  stale.at = clock
  pcall(clumpFix, true)
  local trees, roads = package.loaded['beamngEarth/trees'], earthRoads()
  if not (trees and trees.debugTiles and roads and roads.requestCollision and roads.reloads
      and type(roads.deferWhileRolling) == 'function' and tonumber(roads.RELOAD_EVERY_S)) then return end
  if not stale.wrapper then
    local orig = roads.deferWhileRolling
    stale.origDefer = orig
    stale.wrapper = function(speed, sinceMs) return OB.deferStale(orig, stale.pending, speed, sinceMs) end
    roads.deferWhileRolling = stale.wrapper
  end
  local okR, rl = pcall(roads.reloads)
  rl = okR and tonumber(rl) or nil
  if not rl then return end                 -- (no rebuild count: nothing would ever put Earth's own values back)
  if stale.pending and stale.reloads and rl > stale.reloads then
    stale.pending = false
    if stale.origEvery and roads.RELOAD_EVERY_S == OB.STALE_GAP_S then roads.RELOAD_EVERY_S = stale.origEvery end
    if st.log then pcall(LOG.note, 0, 'staleRebuilt', { s = math.floor((clock - stale.since) * 10) / 10 }) end
  end
  local okT, tiles = pcall(trees.debugTiles)
  if not okT or type(tiles) ~= 'table' then return end
  local cur = {}
  for _, t in pairs(tiles) do
    if t.made and t.solid then
      for i, it in pairs(t.made) do if t.solid[i] then cur[it] = true end end
    end
  end
  if stale.prev then
    local n, nearest = OB.goneNear(stale.prev, cur, playerPos.x, playerPos.y, OB.STALE_M)
    if n > 0 then
      if not stale.pending then
        stale.pending, stale.since, stale.reloads = true, clock, rl
        stale.origEvery = stale.origEvery or roads.RELOAD_EVERY_S
        roads.RELOAD_EVERY_S = OB.STALE_GAP_S
      end
      pcall(roads.requestCollision)
      if st.log and clock - (stale.noteAt or -1e9) >= 2 then
        stale.noteAt = clock
        pcall(LOG.note, 0, 'staleTrees', { n = n, nearest = nearest and math.floor(nearest) or nil })
      end
    end
  end
  local nextPrev = {}
  for it in pairs(cur) do
    local p = (stale.prev and stale.prev[it]) or itemPos[it]
    if not p then
      local okP, pp = pcall(function() return it:getPosition() end)
      if okP and pp then p = { x = pp.x, y = pp.y } itemPos[it] = p end
    end
    nextPrev[it] = p or true
  end
  stale.prev = nextPrev
end
M._staleScan = staleScan

-- A traffic car crashed: static things round it (rays all round, a little over the ground), and BeamNG.Earth's trees
-- there, in the log (invisible obstacles: obstacles.lua)
local function crashLook(id)
  local obj = getObjectByID(id)
  if not (obj and castRayStatic) then return end
  local okP, pos = pcall(obj.getPosition, obj)
  if not (okP and pos) then return end
  local gz = groundZ(pos.x, pos.y, pos.z) or (pos.z - 0.4)
  local hits, best = 0, nil
  for k = 0, 7 do
    local a = k * math.pi / 4
    local d = vec3(math.cos(a), math.sin(a), 0)
    local o = vec3(pos.x, pos.y, gz + OB.RAY_UP_M)
    local hit = rayStatic(o, d, 4)
    if hit then
      local bz = groundZ(o.x + d.x * math.max(0, hit - 0.4), o.y + d.y * math.max(0, hit - 0.4), o.z)
      if OB.standing(o.z, bz) then
        hits = hits + 1
        if not best or hit < best.hit then best = { hit = hit, x = o.x + d.x * hit, y = o.y + d.y * hit, o = o, d = d } end
      end
    end
  end
  local e = { hits = hits }
  if best then
    local items = treeItemsNear(best.x, best.y, OB.LOG_ITEM_M)
    local item, dItem = OB.nearestItem(items, best.x, best.y)
    local near, dNear = OB.nearestItem(items, best.x, best.y, OB.LOG_ITEM_M)
    e.obj = rayObject(best.o, best.d, best.hit + 0.5)
    e.kind = OB.kind(item, near, e.obj)
    if not items and e.kind ~= 'ground' then e.kind = 'unknown' end
    e.near, e.dNear = near and near.shape, dNear and math.floor(dNear * 10) / 10
    e.shape, e.dItem, e.dist = item and item.shape, dItem and math.floor(dItem * 10) / 10, math.floor(best.hit * 10) / 10
  end
  pcall(LOG.note, id, 'crashLook', e)
end

-- Every frame, not every TICK_S: a car just put back with one closing fast behind it (carBehind) launched at once. The
-- tick saw a respawn up to 0.5 s late and launched 0.6 s after that, and the hit came 0.6 s after the respawn.
local fleeSeen = {}       -- id -> { n = its respawnCount, at = when that changed, done }
local function fleeScan()
  local gt = rawget(_G, 'gameplay_traffic')
  local data = gt and gt.getTrafficData and gt.getTrafficData()
  if type(data) ~= 'table' then return end
  for id in pairs(fleeSeen) do if not data[id] then fleeSeen[id] = nil end end
  local nodes
  for id, v in pairs(data) do
    local fs = fleeSeen[id]
    if not fs then
      fleeSeen[id] = { n = v.respawnCount, at = -1e9 }                  -- (first seen: not a respawn)
    else
      if fs.n ~= v.respawnCount then fs.n, fs.at, fs.done = v.respawnCount, clock, nil end
      local age = clock - fs.at
      local c = cars[id]
      if c and not fs.done and age >= S.FLEE_AFTER_S and age < LAUNCH_GIVE_UP_S and v.isAi and not modCars.ids[id]
          and (v.state == 'fadeIn' or v.state == 'active') then
        local bv = carBehind(data, id, v.tracking, tonumber(v.speed) or 0)
        if bv then
          fs.done = true
          if not nodes then
            local m = map and map.getMap and map.getMap()
            nodes = m and m.nodes or {}
          end
          local w = c.launch or { expires = clock + LAUNCH_GIVE_UP_S }
          w.flee, w.since = bv, w.since or clock
          c.launch = w
          local ok, done = pcall(tryLaunch, id, v, c, nodes, weatherFactor(), data)
          if ok and done then c.launch = nil end
        end
      end
    end
  end
end
M._fleeScan = fleeScan

-- The API for another traffic mod (the add-on's API.md, version 1): the same drivers in traffic it draws and drives itself
-- (hwTraffic: its model cars at every distance, its physics cars near the player). It never takes such a car over: no
-- speed, no route, no respawn; only the driver, and in the car the stop line and the yellow light (sighook.lua).
-- (In a block: the main chunk is near Lua's 200 locals.)
do
local guests = {}            -- vid -> driver: cars of another mod with our helpers in them (equip)
local API = { version = 1 }

-- Are the styles on (BeamNG.Earth's trafficStyles setting)?
function API.enabled() return st.on == true end

-- A new driver: rnd() -> [0, 1) the caller's (a seeded one keeps its runs repeatable), info the car's configuration
-- data (Power, Weight ...) or nil. -> S.driver's table
function API.driver(rnd, info)
  if type(rnd) ~= 'function' and not (type(rnd) == 'table' and getmetatable(rnd) and getmetatable(rnd).__call) then
    rnd = math.random
  end
  return S.driver(st, rnd, type(info) == 'table' and info or nil)
end

-- The driver in a car-following model's terms (styles.lua S.model): { v0f, T, politeness, keepRight }
function API.model(d) return S.model(d) end

-- Our helpers into a car another mod drives (d: its driver from API.driver; nil: a normal one). -> true when sent
function API.equip(vid, d)
  vid = tonumber(vid)
  if not vid or not st.on then return false end
  if cars[vid] then return false end                               -- (one of ours already)
  d = type(d) == 'table' and d or { style = 'normal' }
  local runYellow = st.runYellow and d.style == 'reckless'
  local ok = send(vid, SIG_HOOK .. '\n_tdsRunYellow = ' .. tostring(runYellow == true) .. '\n_tdsStopBack = '
    .. tostring(tonumber(S.STOP_BACK_M) or 0))
  if ok then
    guests[vid] = d
    sigHooked[vid] = true
    if st.log then pcall(LOG.note, vid, 'guestOn', { sty = d.style }) end
  end
  return ok
end

-- ... and out again (the car parked, deleted or given back to its mod's own driving)
function API.unequip(vid)
  vid = tonumber(vid)
  if not vid or not guests[vid] then return false end
  guests[vid] = nil
  send(vid, SIG_UNHOOK)
  sigHooked[vid] = nil
  if st.log then pcall(LOG.note, vid, 'guestOff', {}) end
  return true
end

function API.guests() return guests end

-- How much traffic the adaptive amount wants here: { enabled, share } (share of the player's own amount, 0..1; 1 with
-- it off)
function API.amount()
  local ng = package.loaded['beamngEarth/navgraph']
  local okS, status = false, nil
  if type(ng) == 'table' and type(ng.trafficStatus) == 'function' then okS, status = pcall(ng.trafficStatus) end
  if not okS or type(status) ~= 'table' or not status.enabled or status.paused then return { enabled = false, share = 1 } end
  local base, amount = tonumber(status.base), tonumber(status.applied) or tonumber(status.target)
  if base == math.huge then base = tonumber(status.numGame) or amount end
  if not base or base <= 0 or base ~= base or not amount or amount ~= amount then return { enabled = true, share = 1 } end
  return { enabled = true, share = math.max(0, math.min(1, amount / base)) }
end

-- Every guest's helpers out (the styles switched off or unloaded)
function M._unequipAll()
  for vid in pairs(guests) do pcall(API.unequip, vid) end
  guests = {}
end

M.api = API
end

local function tick()
  local gt = rawget(_G, 'gameplay_traffic')
  if not (gt and gt.getTrafficData) then return end
  local data = gt.getTrafficData() or {}
  pcall(earthOvertake, st.takeOverEarth and st.lanes)
  if earthSpeeding(st.takeOverEarth) then return end   -- (BeamNG.Earth puts its cars back to "legal" first)
  local okM, m = pcall(map.getMap)
  local nodes = okM and m and m.nodes or {}
  local player = be and be.getPlayerVehicleID and be:getPlayerVehicleID(0) or -1
  local wf = weatherFactor()
  -- BeamNG.Earth's loaded ground (its box) and the player's speed, for the cars near its edge
  local ground = nil
  local tp = package.loaded['beamngEarth/terrainpatch']
  if tp and tp.block then
    local okB, b = pcall(tp.block)
    if okB and type(b) == 'table' and tonumber(b[1]) and tonumber(b[4]) then ground = b end
  end
  -- (the parked cars too: the game's parking keeps them out of map.objects, and a pass on the oncoming lane ran into one
  -- standing at its edge, in game 2026-12-01)
  local objs = map and map.objects or {}
  local gp = rawget(_G, 'gameplay_parking')
  local okP, parked = pcall(function() return gp and gp.getParkedCarsList and gp.getParkedCarsList() end)
  if okP and type(parked) == 'table' and next(parked) then
    local all = {}
    for k, ob in pairs(objs) do all[k] = ob end
    for _, pid in pairs(parked) do
      if type(pid) == 'number' and not all[pid] then
        local po = getObjectByID(pid)
        local okPos, pp = pcall(function() return po and po:getPosition() end)
        if okPos and pp then all[pid] = { pos = pp, vel = { x = 0, y = 0, z = 0 }, parked = true } end
      end
    end
    objs = all
  end
  local okR, rules = pcall(map.getRoadRules)
  local leftHand = okR and type(rules) == 'table' and rules.rightHandDrive == true or false
  trafficLeft = leftHand
  local playerMs = 0
  local pveh = player >= 0 and getObjectByID(player) or nil
  local playerPos = nil
  if pveh and pveh.getVelocity then
    local okV, pv = pcall(pveh.getVelocity, pveh)
    if okV and pv then playerMs = math.sqrt(pv.x * pv.x + pv.y * pv.y) end
    local okP, pp = pcall(pveh.getPosition, pveh)
    if okP and pp then playerPos = pp end
  end
  for id in pairs(cars) do
    if not data[id] then cars[id] = nil end                          -- (gone)
  end
  for id, v in pairs(data) do
    if not isFree(id, v, player) then
      if cars[id] then                                              -- (its role sets its own speed now)
        if cars[id].pass then send(id, 'ai.driveInLane("on")') end  -- (not left on the oncoming lane)
        signalOff(id, cars[id])
        if sigHooked[id] then send(id, SIG_UNHOOK) sigHooked[id] = nil end  -- (its role's own way with lights now)
        cars[id] = nil
      end
    else
      local c = cars[id]
      if not c or c.respawn ~= v.respawnCount then                   -- (new, or respawned: a new driver)
        local respawned = c ~= nil
        if c and c.pass then send(id, 'ai.driveInLane("on")') end
        if c then signalOff(id, c) end                              -- (no signal left on for the new driver)
        local okI, info, model, cfgKey = pcall(carInfo, id)
        if not okI then info, model, cfgKey = nil, nil, nil end
        c = { d = S.driver(st, math.random, info), respawn = v.respawnCount, at = -1e9, model = model, config = cfgKey, bornAt = clock }
        if info then
          local hot = S.carScore(info)
          c.hot = hot and math.floor(hot * 100 + 0.5) / 100
          c.hp, c.kg = tonumber(info.Power), tonumber(info.Weight)
        end
        if st.log then
          pcall(LOG.note, id, 'driver', { sty = c.d.style, left = c.d.keepLeft or nil, model = model, config = cfgKey, hot = c.hot, hp = c.hp, kg = c.kg })
        end
        -- reckless drivers run yellow lights when they could not stop in comfort, and every car stops short of the
        -- line (sighook.lua: the wrapper goes in once, the flags every new driver)
        local runYellow = st.runYellow and c.d.style == 'reckless'
        if send(id, SIG_HOOK .. '\n_tdsRunYellow = ' .. tostring(runYellow == true) .. '\n_tdsStopBack = ' .. tostring(tonumber(S.STOP_BACK_M) or 0)) then
          sigHooked[id] = true
        end
        -- (every car, not only the mod cars: BeamNG.Earth's own launch made soft too (thrusters.applyVelocity over 0.5 s at
        -- least, no one-step spin of the tyres), its one-frame push set stock ETK coupes swaying, in game 2026-11-30; a mod
        -- car's push capped at MC.PUSH_MAX_MS as well)
        if send(id, modCars.ids[id] and MC.NO_LAUNCH or MC.SOFT_LAUNCH) then patched[id] = true end
        if respawned and st.launch then c.launch = { expires = clock + LAUNCH_GIVE_UP_S } end
        c.laneAt = clock + LN.SETTLE_S                                -- (no lane moves until it has settled)
        cars[id] = c
      end
      if c.launch then
        local okL, done = pcall(tryLaunch, id, v, c, nodes, wf, data)
        if not okL or done then c.launch = nil end
      end
      local tr = v.tracking
      local e = tr and tr.n1 ~= '' and edgeOf(nodes, tr.n1, tr.n2) or nil
      local limit = limitOf(e) or (tr and tonumber(tr.speedLimit))
      c.limit = limit
      local cmd
      -- a speed camera ahead (or being passed): the style's cap there, braked down to in time
      local camCap, camDist = nil, nil
      if st.cameras and tr and tr.pos and tr.dirVec then
        local dx, dy = tr.dirVec.x, tr.dirVec.y
        local dl = math.sqrt(dx * dx + dy * dy)
        if dl > 0.01 then
          local cam, dist = CAM.ahead(CAM.near(), tr.pos.x, tr.pos.y, dx / dl, dy / dl, S.lookDist(v.speed) + 60)
          if cam then camCap, camDist = CAM.capAt(c.d.style, cam.ms, limit), dist end
        end
      end
      c.cam = camCap and camDist or nil
      -- a seen car near BeamNG.Earth's ground edge, heading out: slower than the player, so it is not taken away
      local edgeV = nil
      if st.noPopOut and ground and tr and tr.pos and tr.dirVec then
        local edge = S.edgeDist(ground, tr.pos.x, tr.pos.y)
        if edge <= S.POP.EDGE_SLOW_M then
          local ox, oy = S.outOf(ground, tr.pos.x, tr.pos.y)
          local dx, dy = tr.dirVec.x, tr.dirVec.y
          local dl = math.sqrt(dx * dx + dy * dy)
          local okS, seen = pcall(seenByCamera, id)
          local dPl = playerPos and math.sqrt((tr.pos.x - playerPos.x) ^ 2 + (tr.pos.y - playerPos.y) ^ 2) or nil
          if dl > 0.01 and okS and seen then edgeV = S.edgeCap(edge, (dx * ox + dy * oy) / dl, playerMs, dPl, limit) end
        end
      end
      c.edgeCap = edgeV
      -- lanes: keeping to its side, passing (every second; every half second during a pass)
      if (st.lanes or st.overtake or c.pass) and tr and tr.pos and clock >= (c.laneAt or 0) then
        c.laneAt = clock + ((c.pass or c.moving) and 0.45 or 0.95)
        local okL, errL = pcall(laneControl, id, v, c, tr, nodes, objs, leftHand, limit)
        if not okL then log('E', 'trafficDriverStyles', 'lanes: ' .. tostring(errL)) end
        -- (a move signalled first and no longer standing at this look: the signal off, LN.SIGNAL_*)
        if c.sigPend and c.sigPend.seen ~= clock then
          if st.log then pcall(LOG.note, id, 'signalDrop', { from = c.sigPend.from, to = c.sigPend.to }) end
          signalOff(id, c)
        end
      end
      if c.sig and clock >= (c.sigOff or 0) then signalOff(id, c) end   -- (the move over)
      if c.abortCap and clock < (c.abortUntil or 0) then
        edgeV = math.min(edgeV or math.huge, c.abortCap)           -- (fell back behind the car it meant to pass)
      end
      -- side by side (laneControl): eased off or sped up a little for a while
      local adj = c.abreastAdj and clock < (c.abreastUntil or 0) and c.abreastAdj or nil
      if not adj then c.abreastAdj = nil end
      -- (from its speed when it began, not its speed now: taken from the speed now, the cap went 7 km/h under it every
      -- half second, and a reckless one beside the player slid from 93 to 22 km/h on an empty road, in game 17:33)
      if adj and adj < 0 and c.d.style == 'reckless' then
        edgeV = math.min(edgeV or math.huge, math.max(5, (c.abreastBase or tonumber(v.speed) or 0) + adj))
      end
      -- (after an ai.reset, and all through a pass on the oncoming lane: the speed mode sent every tick; the traffic's own
      -- role put "legal" back after the reset, and a reckless Phaeton passed at the road's 70 km/h a car doing 83, 6 s
      -- without gaining a metre, in game 2026-12-01 00:05)
      local resend = c.pass ~= nil or (c.resendUntil ~= nil and clock < c.resendUntil)
      if c.d.style == 'reckless' then
        local cap = camCap and S.brakeCap('reckless', math.huge, camCap, math.max(0, camDist)) or nil
        if cap and cap >= 70 then cap = nil end
        if edgeV then cap = math.min(cap or math.huge, edgeV) end
        c.cap = cap
        -- (pushed from behind, laneControl: harder, LN.pushAggr; its caps kept)
        local aggr = (c.pushUntil and clock < c.pushUntil) and LN.pushAggr(c.d.aggression) or c.d.aggression
        local aggrNew = math.abs(aggr - (c.sentAggr or c.d.aggression)) > 0.005
        if cap then
          if resend or aggrNew or c.sentMode ~= 'limit' or not c.sent or math.abs(cap - c.sent) >= MIN_CHANGE or clock - c.at >= RESEND_S then
            cmd = string.format('ai.setSpeedMode("limit") ai.setSpeed(%.2f) ai.setAggression(%.3f)', cap, aggr)
            c.sentMode, c.sent, c.sentAggr = 'limit', cap, aggr
          end
        elseif resend or aggrNew or c.sentMode ~= 'off' or clock - c.at >= RESEND_S then
          cmd = string.format('ai.setSpeedMode("off") ai.setAggression(%.3f)', aggr)
          c.sentMode, c.sent, c.sentAggr = 'off', nil, aggr
        end
      else
        local cap = S.cap(c.d, limit, wf)
        if cap and st.lookahead and tr and tr.n1 ~= '' and tr.pos then
          local ahead, at = lowestAhead(nodes, c.d, tr.pos, tr.n1, tr.n2, S.lookDist(v.speed), wf)
          cap = S.brakeCap(c.d.style, cap, ahead, at or 0)
        end
        if cap and camCap then cap = S.brakeCap(c.d.style, cap, camCap, math.max(0, camDist)) end
        if cap and adj then cap = math.max(4, cap + adj) end
        -- (passing: faster than the car passed, LN.passCap; not while going back in)
        if cap and c.pass and (c.pass.stage == 'setup' or c.pass.stage == 'out') and c.pass.qV then cap = LN.passCap(cap, c.pass.qV, limit) end
        if edgeV then cap = cap and math.min(cap, edgeV) or edgeV end
        c.cap = cap
        if cap and (resend or c.sentMode ~= 'limit' or not c.sent or math.abs(cap - c.sent) >= MIN_CHANGE
            or clock - c.at >= RESEND_S) then
          cmd = string.format('ai.setSpeedMode("limit") ai.setSpeed(%.2f) ai.setAggression(%.3f)', cap, c.d.aggression)
          c.sentMode, c.sent = 'limit', cap
        end
      end
      if cmd then cmd = cmd .. S.WAIT_CMD end
      if cmd and send(id, cmd) then c.at = clock end
    end
  end
  if st.obstacles then
    local okO, errO = pcall(obstacleScan, data, nodes, playerPos, objs)
    if not okO then log('E', 'trafficDriverStyles', 'obstacles: ' .. tostring(errO)) end
    local okS, errS = pcall(staleScan, playerPos)
    if not okS then log('E', 'trafficDriverStyles', 'stale trees: ' .. tostring(errS)) end
  elseif stale.wrapper then
    pcall(staleRestore)
  end
end

------------------------------------------------------------------------------------------------------------------------
-- Labels and the window

local COLORS = { calm = { 0.45, 0.85, 1 }, normal = { 0.6, 1, 0.5 }, reckless = { 1, 0.4, 0.3 } }

local function drawLabels()
  local gt = rawget(_G, 'gameplay_traffic')
  if not (gt and gt.getTrafficData and debugDrawer) then return end
  local data = gt.getTrafficData() or {}
  local cam = core_camera and core_camera.getPosition and core_camera.getPosition()
  -- the speed cameras near (their height: the camera's, BeamNG.Earth gives no ground height for them)
  if st.cameras and cam then
    for _, k in ipairs(CAM.near()) do
      local d = math.sqrt((k.x - cam.x) ^ 2 + (k.y - cam.y) ^ 2)
      if d <= 600 then
        pcall(debugDrawer.drawTextAdvanced, debugDrawer, vec3(k.x, k.y, cam.z + 1),
          String(k.ms and string.format('CAMERA %d', math.floor(k.ms * 3.6 + 0.5)) or 'CAMERA'),
          ColorF(1, 0.85, 0.2, 1), true, false, ColorI(0, 0, 0, 170))
      end
    end
  end
  for id, c in pairs(cars) do
    local v = data[id]
    local p = v and v.pos
    if p and (not cam or p:distance(cam) <= LABEL_M) then
      local col = COLORS[c.d.style] or { 1, 1, 1 }
      pcall(debugDrawer.drawTextAdvanced, debugDrawer, p + vec3(0, 0, 2.2),
        String(S.label(c.d, c.cap, c.limit, v.speed) .. (c.hp and string.format('  %d hp', c.hp) or '')
          .. (c.pass and '  PASSING' or '')),
        ColorF(col[1], col[2], col[3], 1), true, false,
        ColorI(0, 0, 0, 170))
    end
  end
end

local ptr = nil
local function ptrs()
  if ptr then return ptr end
  ptr = { on = im.BoolPtr(st.on), labels = im.BoolPtr(st.labels), lookahead = im.BoolPtr(st.lookahead),
          weather = im.BoolPtr(st.weather), earth = im.BoolPtr(st.takeOverEarth), log = im.BoolPtr(st.log),
          earthTuning = im.BoolPtr(st.earthTuning), noPopOut = im.BoolPtr(st.noPopOut), launch = im.BoolPtr(st.launch),
          cameras = im.BoolPtr(st.cameras), cameraWarn = im.BoolPtr(st.cameraWarn), matchCars = im.BoolPtr(st.matchCars),
          lanes = im.BoolPtr(st.lanes), overtake = im.BoolPtr(st.overtake), hud = im.BoolPtr(st.hud),
          runYellow = im.BoolPtr(st.runYellow), modCars = im.BoolPtr(st.modCars), modCarsMax = im.IntPtr(st.modCarsMax),
          obstacles = im.BoolPtr(st.obstacles), mpLocal = im.BoolPtr(st.mpLocalTraffic),
          calm = im.IntPtr(st.shares.calm), normal = im.IntPtr(st.shares.normal), reckless = im.IntPtr(st.shares.reckless) }
  return ptr
end

local camNote = nil          -- (the window: what the last camera button did)
local function drawWindow()
  local p = ptrs()
  im.SetNextWindowSize(im.ImVec2(380, 0), im.Cond_FirstUseEver)
  if im.Begin('Traffic driver styles##tds', win, im.WindowFlags_AlwaysAutoResize) then
    local changed, reassign = false, false
    if im.Checkbox('On##tds_on', p.on) then
      M.setEnabled(p.on[0], true)
      -- (switched off: nothing below runs this frame, so no setting, slider or button turns anything back on;
      -- review of PR #1620)
      if not st.on then im.End() return end
    end
    im.Separator()
    im.Text('Share of drivers (%%):')
    for _, k in ipairs(S.ORDER) do
      if im.SliderInt(k .. '##tds_' .. k, p[k], 0, 100) then st.shares[k], changed, reassign = p[k][0], true, true end
    end
    im.TextDisabled('calm: at the limit or a little under it; normal: +3..19 km/h;')
    im.TextDisabled('reckless: as fast as the car goes.')
    if im.Checkbox('Pick the style by the car (hot cars: reckless)##tds_match', p.matchCars) then
      st.matchCars, changed, reassign = p.matchCars[0], true, true
    end
    if im.Checkbox('Two lanes one way: reckless pass slow cars on either side##tds_lanes', p.lanes) then st.lanes, changed = p.lanes[0], true end
    if im.Checkbox('One lane each way: reckless pass on the oncoming lane##tds_ovt', p.overtake) then
      st.overtake, changed = p.overtake[0], true
    end
    if im.Checkbox('Reckless drivers run yellow lights##tds_yellow', p.runYellow) then
      st.runYellow, changed, reassign = p.runYellow[0], true, true
    end
    if im.Checkbox('Mod cars in traffic (each one loading: a short hitch)##tds_modc', p.modCars) then
      st.modCars, changed = p.modCars[0], true
    end
    if st.modCars then
      if im.SliderInt('Mod cars at most##tds_modn', p.modCarsMax, 1, 8) then st.modCarsMax, changed = p.modCarsMax[0], true end
      if st.modCarsBad and next(st.modCarsBad) then
        local bad = {}
        for model in pairs(st.modCarsBad) do bad[#bad + 1] = model end
        table.sort(bad)
        im.TextDisabled('  left out (crash at every spawn): ' .. table.concat(bad, ', '))
        if im.Button('Allow them again##tds_modbad') then
          st.modCarsBad, modCars.spawnCrashes, changed = {}, {}, true
        end
      end
      local n = 0
      for _ in pairs(modCars.ids) do n = n + 1 end
      im.TextDisabled(string.format('on the road: %d; to draw from: %s configurations', n,
        modCars.list and tostring(#modCars.list) or '?'))
    end
    if im.Button('New drivers for every car##tds_new') then cars = {} end
    im.Separator()
    if im.Checkbox('Slow down before a lower limit ahead##tds_la', p.lookahead) then st.lookahead, changed = p.lookahead[0], true end
    if im.Checkbox('Slower in rain and snow (BeamNG.Earth)##tds_w', p.weather) then st.weather, changed = p.weather[0], true end
    if im.Checkbox('Switch BeamNG.Earth\'s own speeding off##tds_e', p.earth) then
      st.takeOverEarth, changed = p.earth[0], true
      if not st.takeOverEarth then earthSpeeding(false) pcall(earthOvertake, false) end
    end
    if im.Checkbox('BeamNG.Earth: longer AI road graph, respawns farther##tds_et', p.earthTuning) then
      st.earthTuning, changed = p.earthTuning[0], true
    end
    im.TextDisabled('  fewer dead-end U-turns and pop-ins; costs a few FPS')
    if im.Checkbox('Don\'t take away cars I can see##tds_pop', p.noPopOut) then st.noPopOut, changed = p.noPopOut[0], true end
    if im.Checkbox('Invisible obstacles on the road: rebuild, keep traffic off them##tds_obst', p.obstacles) then
      st.obstacles, changed = p.obstacles[0], true
    end
    im.TextDisabled('  BeamNG.Earth\'s trees that are gone but still collide')
    if im.Checkbox('BeamMP: my traffic and parked cars only on my screen##tds_mp', p.mpLocal) then
      st.mpLocalTraffic, changed = p.mpLocal[0], true
    end
    im.TextDisabled('  others get no jumpy copies of it; for cars spawned after')
    if im.Checkbox('Respawned cars start at their speed##tds_launch', p.launch) then st.launch, changed = p.launch[0], true end
    if im.Checkbox('Real speed cameras (OpenStreetMap): traffic slows for them##tds_cam', p.cameras) then
      st.cameras, changed = p.cameras[0], true
    end
    if im.Checkbox('Tell me of a camera ahead##tds_camw', p.cameraWarn) then st.cameraWarn, changed = p.cameraWarn[0], true end
    if im.Checkbox('Speed limit sign on the screen##tds_hud', p.hud) then st.hud, changed = p.hud[0], true end
    if st.cameras then
      local cs = CAM.stats
      im.TextDisabled(string.format('  %d cameras in the data, %d near you', cs.bundled or 0, cs.cameras or 0))
      if cs.loading then im.TextDisabled('  reading the camera files ...') end
      im.TextDisabled('  camera data: (c) OpenStreetMap contributors, ODbL')
      if cs.skipped > 0 then im.TextDisabled(string.format('  %d file(s) left out; last: %s', cs.skipped, tostring(cs.lastSkip):sub(1, 50))) end
      -- (offline: the mod fetches nothing; more cameras are CSV files the player puts in the folder, in the format of
      -- the bundled data, which the maintainer tool tools/update_cameras.py makes from OpenStreetMap, ODbL)
      if im.Button('Open the cameras folder##tds_camdir') then
        pcall(function() FS:directoryCreate(CAM.USER_DIR, true) end)
        pcall(function() Engine.Platform.exploreFolder(CAM.USER_DIR) end)
      end
      im.SameLine()
      if im.Button('Reload##tds_camrl') then
        CAM.reload()
        camNote = 'cameras being read again'
      end
      im.TextDisabled('  more cameras: tab-separated CSV files (lat, lon, maxspeed, direction) in that folder')
      if camNote then im.TextDisabled('  ' .. camNote) end
    end
    if im.Checkbox('Labels over the cars##tds_lb', p.labels) then st.labels, changed = p.labels[0], true end
    if im.Checkbox('Traffic log##tds_log', p.log) then
      st.log, changed = p.log[0], true
      if st.log and not LOG.file() then LOG.start(st) end
    end
    if st.log and LOG.file() then im.TextDisabled('  ' .. tostring(LOG.file())) end
    im.Separator()
    local n = { calm = 0, normal = 0, reckless = 0 }
    for _, c in pairs(cars) do n[c.d.style] = (n[c.d.style] or 0) + 1 end
    im.Text(string.format('Now driving: %d calm, %d normal, %d reckless', n.calm, n.normal, n.reckless))
    if changed then saveSettings() end
    if reassign then cars = {} end
  end
  im.End()
end

------------------------------------------------------------------------------------------------------------------------

-- BeamNG.Earth's settings (beamngEarth/settings: get / set), or nil outside it (the tests).
local function earthSetting(key, default)
  local ok, s = pcall(require, 'beamngEarth/settings')
  if not (ok and type(s) == 'table' and s.get) then return default end
  local okG, v = pcall(s.get, key)
  if okG and v ~= nil then return v end
  return default
end

-- On or off (settings.lua's trafficStyles; fromWindow: the window's checkbox, which writes the setting back).
function M.setEnabled(on, fromWindow)
  on = on == true
  if on == st.on and hooked == on and not fromWindow then return end
  st.on = on
  if on then
    if st.log and not LOG.file() then pcall(LOG.start, st) end
  else
    restoreAll('off')
    pcall(M._unequipAll)
    if win then win[0] = false end
  end
  refreshHooks()
  saveSettings()
  if fromWindow then
    local ok, s = pcall(require, 'beamngEarth/settings')
    if ok and type(s) == 'table' and s.set then pcall(s.set, 'trafficStyles', on) end
  end
end
M.enabled = function() return st.on == true end

function M.toggleWindow()
  if not st.on then          -- (off: nothing opened, nothing changed; where to switch it on)
    if win then win[0] = false end
    if ui_message then pcall(ui_message, 'Traffic driver styles are off: turn them on in BeamNG.Earth settings, Traffic', 6, 'trafficDriverStyles') end
    return
  end
  if not win then win = im.BoolPtr(false) end
  ptr = nil
  win[0] = not win[0]
end

function M.reassign() cars = {} end
function M.getCars() return cars end
function M.getClock() return clock end
function M.getSettings() return st end

-- The player told of a speed camera ahead (the game's own on-screen messages).
local warnAt = 0
local function notifyPlayer(text)
  local api = earthApi()
  if api and api.notify and api.notify(text, 6) then return end
  if ui_message then ui_message(text, 6, 'trafficDriverStyles') end
end

local function warnPlayer()
  local veh = getPlayerVehicle and getPlayerVehicle(0)
  if not veh then return end
  local p, vel = veh:getPosition(), veh:getVelocity()
  local sp = math.sqrt(vel.x * vel.x + vel.y * vel.y)
  if sp < 3 then return end
  CAM.warnPlayer(p.x, p.y, vel.x / sp, vel.y / sp, notifyPlayer)
end

-- A car's report that the yellow-light wrapper went in (sighook.lua).
local sigHooks = { ok = 0, failed = 0 }
function M.onSigHook(id, ok)
  if ok then sigHooks.ok = sigHooks.ok + 1 else sigHooks.failed = sigHooks.failed + 1 end
  if st.log then pcall(LOG.note, id, 'sigHook', { ok = ok == true }) end
end
function M.getSigHooks() return sigHooks end

-- Each reading of the camera files completed: in the game's log and ours.
local camReads = 0
local function noteCameras()
  local cs = CAM.stats
  if cs.reads > camReads then
    camReads = cs.reads
    log('I', 'trafficDriverStyles', string.format('speed cameras: %d from %d file(s), %d left out%s', cs.bundled, cs.files,
      cs.skipped, cs.lastSkip and (' (last: ' .. cs.lastSkip .. ')') or ''))
    if st.log then pcall(LOG.note, 0, 'cameras', { n = cs.bundled, files = cs.files, skipped = cs.skipped, lastSkip = cs.lastSkip }) end
  end
end

------------------------------------------------------------------------------------------------------------------------
-- The sign on the screen: the limit of the road the player drives (the same limit the traffic keeps to: the posted
-- one, else the road graph's), and under it the distance to a speed camera ahead. A small window with no frame and no
-- background (drag it where it suits; imgui keeps the place).

local hud = { num = nil, cam = nil, at = -1e9, lostAt = nil, mph = false, style = 'vienna', country = nil }
local camStatAt = nil
local HUD_R = 44

local function hudUpdate()
  if clock - hud.at < 0.5 then return end
  hud.at = clock
  local veh = getPlayerVehicle and getPlayerVehicle(0)
  if not veh then hud.num, hud.cam = nil, nil return end
  local p, vel = veh:getPosition(), veh:getVelocity()
  local sp = math.sqrt(vel.x * vel.x + vel.y * vel.y)
  local dx, dy
  if sp > 2 then dx, dy = vel.x / sp, vel.y / sp
  else
    local d = veh:getDirectionVector()
    local dl = math.sqrt(d.x * d.x + d.y * d.y)
    if dl < 0.01 then return end
    dx, dy = d.x / dl, d.y / dl
  end
  local okM, m = pcall(map.getMap)
  local nodes = okM and m and m.nodes or {}
  local okR, n1, n2 = pcall(map.findBestRoad, p, vec3(dx, dy, 0))
  local e = okR and n1 and n2 and edgeOf(nodes, n1, n2) or nil
  local lim = limitOf(e)
  if lim then
    local api = earthApi()
    local okU, sl = false, nil
    if api and api.speedLimit then okU, sl = pcall(api.speedLimit) end
    hud.mph = okU and type(sl) == 'table' and sl.unit == 'mph' or false
    hud.num, hud.lostAt = S.signNumber(lim, hud.mph), nil
    -- (the country of BeamNG.Earth's road graph: the sign drawn as its own, S.signStyle)
    hud.country = earthCountry() or hud.country
    hud.style = S.signStyle(hud.country)
  else
    hud.lostAt = hud.lostAt or clock                     -- (off the road a moment: the last sign kept 3 s)
    if clock - hud.lostAt > 3 then hud.num = nil end
  end
  hud.cam = nil
  if st.cameras then
    local _, dist = CAM.ahead(CAM.near(), p.x, p.y, dx, dy, 1500)
    if dist and dist > 0 then hud.cam = dist end
  end
end

M._hud = function() return hud end     -- (tests)

local function col(r, g, b, a) return im.GetColorU322(im.ImVec4(r, g, b, a or 1)) end

local function drawHud()
  if not hud.num then return end
  local vp = im.GetMainViewport()
  if vp and vp.Pos and vp.Size then
    im.SetNextWindowPos(im.ImVec2(vp.Pos.x + vp.Size.x - 150, vp.Pos.y + 160), im.Cond_FirstUseEver)
  end
  im.SetNextWindowSize(im.ImVec2(2 * HUD_R + 24, 2 * HUD_R + 52), im.Cond_Always)
  local flags = 0                       -- (distinct bits: a sum is their "or")
  for _, n in ipairs({ 'NoTitleBar', 'NoResize', 'NoScrollbar', 'NoCollapse', 'NoBackground', 'NoFocusOnAppearing', 'NoNav' }) do
    flags = flags + (tonumber(im['WindowFlags_' .. n]) or 0)
  end
  if im.Begin('##tdsSpeedSign', nil, flags) then
    local dl = im.GetWindowDrawList()
    local o = im.GetCursorScreenPos()
    local cx, cy = o.x + HUD_R + 4, o.y + HUD_R + 4
    -- (the text's size by the window's font scale: BeamNG's im.GetFont takes other arguments, it failed in game)
    local text = tostring(hud.num)
    local okB, fs = pcall(im.GetFontSize)
    local base = okB and tonumber(fs) or 13
    local function textAt(t, size, x, y, c)
      im.SetWindowFontScale(size / math.max(1, base))
      local ts = im.CalcTextSize(t)
      im.ImDrawList_AddText1(dl, im.ImVec2(x - ts.x / 2, y - ts.y / 2), c, t)
    end
    local style = hud.style or 'vienna'
    if style == 'us' or style == 'ca' then
      -- (a white board, a black edge: "SPEED LIMIT" over the figure in the US, "MAXIMUM" in Canada)
      local w, h = HUD_R * 0.82, HUD_R
      im.ImDrawList_AddRectFilled(dl, im.ImVec2(cx - w, cy - h), im.ImVec2(cx + w, cy + h), col(0, 0, 0, 1), 6)
      im.ImDrawList_AddRectFilled(dl, im.ImVec2(cx - w + 3, cy - h + 3), im.ImVec2(cx + w - 3, cy + h - 3), col(1, 1, 1, 1), 4)
      if style == 'us' then
        textAt('SPEED', HUD_R * 0.3, cx, cy - h * 0.68, col(0, 0, 0, 1))
        textAt('LIMIT', HUD_R * 0.3, cx, cy - h * 0.38, col(0, 0, 0, 1))
        textAt(text, (#text >= 3) and HUD_R * 0.62 or HUD_R * 0.78, cx, cy + h * 0.3, col(0, 0, 0, 1))
      else
        textAt('MAXIMUM', HUD_R * 0.25, cx, cy - h * 0.6, col(0, 0, 0, 1))
        textAt(text, (#text >= 3) and HUD_R * 0.62 or HUD_R * 0.78, cx, cy + h * 0.15, col(0, 0, 0, 1))
      end
    else
      -- (a ring: white with black figures; Japan's figures blue; Sweden's, Finland's and Iceland's disc yellow)
      local fill = style == 'yellow' and col(1, 0.82, 0.1, 1) or col(1, 1, 1, 1)
      local ink = style == 'jp' and col(0.1, 0.2, 0.75, 1) or col(0, 0, 0, 1)
      im.ImDrawList_AddCircleFilled(dl, im.ImVec2(cx, cy), HUD_R, fill, 48)
      im.ImDrawList_AddCircle(dl, im.ImVec2(cx, cy), HUD_R - 4, col(0.85, 0.05, 0.05, 1), 48, 8)
      textAt(text, (#text >= 3) and HUD_R * 0.72 or HUD_R * 0.9, cx, cy, ink)
    end
    local line = S.cameraLine(hud.cam)
    if line then
      im.SetWindowFontScale(18 / math.max(1, base))
      local ls = im.CalcTextSize(line)
      local ty = cy + HUD_R + 8
      im.ImDrawList_AddRectFilled(dl, im.ImVec2(cx - ls.x / 2 - 6, ty - 2), im.ImVec2(cx + ls.x / 2 + 6, ty + ls.y + 2),
        col(0, 0, 0, 0.6), 4)
      im.ImDrawList_AddText1(dl, im.ImVec2(cx - ls.x / 2, ty), col(1, 0.85, 0.2, 1), line)
    end
    im.SetWindowFontScale(1)
    im.Dummy(im.ImVec2(2 * HUD_R + 8, 2 * HUD_R + 36))
  end
  im.End()
end

local function trafficData()
  local gt = rawget(_G, 'gameplay_traffic')
  return gt and gt.getTrafficData and gt.getTrafficData() or {}
end


local function modCarList()
  if modCars.list then return modCars.list end
  local cv = rawget(_G, 'core_vehicles')
  if not (cv and cv.getModelList and cv.getModel) then return {} end
  local ok, ml = pcall(cv.getModelList)
  modCars.list = MC.candidates(ok and type(ml) == 'table' and ml.models or {}, cv.getModel)
  log('I', 'trafficDriverStyles', string.format('mod cars: %d configurations to draw from', #modCars.list))
  return modCars.list
end

local function dropModCar(id, why)
  local gt = rawget(_G, 'gameplay_traffic')
  if gt and gt.removeTraffic then pcall(gt.removeTraffic, id) end
  local obj = getObjectByID(id)
  if obj then pcall(function() obj:delete() end) end
  if st.log then pcall(LOG.note, id, 'modCarGone', { why = why }) end
  modCars.ids[id], cars[id] = nil, nil
end

local function removeModCars(why)
  for id in pairs(modCars.ids) do dropModCar(id, why) end
  modCars.ids, modCars.nextAt = {}, nil
end

local function refPos()
  local pv = be and be.getPlayerVehicle and be:getPlayerVehicle(0) or nil
  if pv then return pv:getPosition() end
  return core_camera and core_camera.getPosition and core_camera.getPosition() or nil
end

local function modCarsUpdate()
  local gt = rawget(_G, 'gameplay_traffic')
  if not st.modCars then
    if next(modCars.ids) then removeModCars('off') end
    modCars.nextAt = nil
    return
  end
  if not (gt and gt.getState and gt.getState() == 'on' and gt.insertTraffic) then modCars.nextAt = nil return end
  local n, have = 0, {}
  local ref = refPos()
  for id, m in pairs(modCars.ids) do
    local obj = getObjectByID(id)
    if not obj then
      modCars.ids[id] = nil                               -- (gone with the traffic set up again, or by the user)
    else
      n = n + 1
      have[m.model or ''] = true
      -- faded out (invisible) and not taken away: sent elsewhere, and if that does not happen, made visible again
      local td = gt.getTrafficData and gt.getTrafficData()[id]
      if type(td) == 'table' and td.state == 'queued' then
        m.hiddenSince = m.hiddenSince or clock
        local hid = clock - m.hiddenSince
        if hid >= MC.HIDDEN_S * 2 then
          td.state, td.alpha = 'active', 1
          pcall(function() obj:setMeshAlpha(1, '') end)
          m.hiddenSince = nil
          if st.log then pcall(LOG.note, id, 'modCarShown', { hidS = math.floor(hid) }) end
        elseif hid >= MC.HIDDEN_S and not m.hiddenTried then
          m.hiddenTried = true
          pcall((gt.forceTeleport == guardedTeleport and origTeleport) or gt.forceTeleport, id)
        end
      else
        m.hiddenSince, m.hiddenTried = nil, nil
      end
      -- standing still on its own with the road free ahead and no junction near: broken, taken away (MC.STUCK_S)
      local still = type(td) == 'table' and td.state == 'active' and (tonumber(td.speed) or 99) < MC.STUCK_MS
        and td.role and td.role.actionName == 'none' and td.tracking and td.tracking.pos
      if still then
        local nodesM = map and map.getMap and map.getMap().nodes or {}
        local okA, ahead = pcall(carAhead, gt.getTrafficData() or {}, id, td.tracking, MC.STUCK_AHEAD_M)
        local okJ, nearJ = pcall(nearJunction, nodesM, td.tracking)
        if (okA and ahead ~= nil) or (okJ and nearJ) then still = false end
      end
      if still then
        m.stillSince = m.stillSince or clock
        if clock - m.stillSince >= MC.STUCK_S then
          m.stillSince = nil
          pcall((gt.forceTeleport == guardedTeleport and origTeleport) or gt.forceTeleport, id)
          if st.log then pcall(LOG.note, id, 'modCarStuck', { model = m.model }) end
        end
      else
        m.stillSince = nil
      end
      if m.checkAt and clock >= m.checkAt then        -- still up in the air: no spot found for it
        local p = obj:getPosition()
        if ref and p and p.z > ref.z + MC.UP_M then
          m.tries = m.tries + 1
          if m.tries >= MC.TRIES then dropModCar(id, 'no spot') n = n - 1
          else
            pcall((gt.forceTeleport == guardedTeleport and origTeleport) or gt.forceTeleport, id)
            m.checkAt = clock + MC.CHECK_S
          end
        else
          m.checkAt = nil
        end
      end
    end
  end
  for id in pairs(modCars.ids) do                      -- (fewer wanted now)
    if n <= st.modCarsMax then break end
    dropModCar(id, 'fewer') n = n - 1
  end
  if modCars.spawning and clock - modCars.spawning.at > 60 then modCars.spawning = nil end
  if n >= st.modCarsMax or modCars.spawning then return end
  modCars.nextAt = modCars.nextAt or clock + MC.FIRST_S
  if clock < modCars.nextAt then return end
  modCars.nextAt = clock + MC.EVERY_S
  local e = MC.pick(MC.withoutBad(modCarList(), st.modCarsBad), have, math.random)
  if not e or not ref then return end
  if not rawget(_G, 'core_multiSpawn') and extensions and extensions.load then pcall(extensions.load, 'core_multiSpawn') end
  local ms = rawget(_G, 'core_multiSpawn')
  if not (ms and ms.spawnGroup) then return end
  modCars.spawning = { entry = e, at = clock }
  local ok, err = pcall(ms.spawnGroup, { { model = e.model, config = e.config } }, 1, { name = MC.GROUP,
    customTransforms = { { pos = vec3(ref.x, ref.y, ref.z + MC.ABOVE_M), rot = quat(0, 0, 0, 1) } } })
  if not ok then
    modCars.spawning = nil
    log('W', 'trafficDriverStyles', 'mod car spawn: ' .. tostring(err))
  end
  if st.log then pcall(LOG.note, 0, 'modCarSpawn', { model = e.model, config = e.config, ok = ok }) end
end

function M.onVehicleGroupSpawned(vehIds, groupId, name)
  pcall(mpGroupDone, name)
  if name ~= MC.GROUP then return end
  local e = modCars.spawning and modCars.spawning.entry
  modCars.spawning = nil
  local gt = rawget(_G, 'gameplay_traffic')
  for _, id in ipairs(vehIds or {}) do
    if not (st.on and st.modCars and gt and gt.insertTraffic) then
      local obj = getObjectByID(id)
      if obj then pcall(function() obj:delete() end) end
    else
      -- (into the traffic, never hidden by its active pool; then sent to a spot out of sight like a respawn)
      local objN = getObjectByID(id)
      if objN and objN.queueLuaCommand and pcall(objN.queueLuaCommand, objN, MC.NO_LAUNCH) then patched[id] = true end   -- (before any launch)
      pcall(gt.insertTraffic, id, false, true)
      -- (out of the pool, so not cycled through it either: a pool swap with a car it does not hold left it faded out,
      -- invisible, driving on for a minute and more)
      local td = gt.getTrafficData and gt.getTrafficData()[id]
      if type(td) == 'table' then td.enableAutoPooling = false end
      local tp =(gt.forceTeleport == guardedTeleport and origTeleport) or gt.forceTeleport   -- (not "seen": up in the sky)
      if tp then pcall(tp, id) end
      modCars.ids[id] = { model = e and e.model, config = e and e.config, tries = 0, checkAt = clock + MC.CHECK_S }
      if st.log then pcall(LOG.note, id, 'modCar', { model = e and e.model, config = e and e.config }) end
    end
  end
end
function M.getModCars() return modCars end

-- Paused (the game's pause, or the physics standing: dtSim 0): the mod's clock stands too and nothing is sent. In a log
-- of 2026-11-30 every car stood still for 110 minutes while the clock ran on, and a reckless Phaeton "started a pass" of
-- the car ahead and gave it up as stuck 197 times.
local function paused(dtSim)
  if dtSim ~= nil and dtSim <= 0 then return true end
  local sta = rawget(_G, 'simTimeAuthority')
  if sta and sta.getPause then
    local ok, p = pcall(sta.getPause)
    return ok and p == true
  end
  return false
end
M._paused = paused     -- (tests)

local function update(dtReal, dtSim)
  local still = paused(dtSim)
  if not still then
    clock = clock + (dtReal or 0)
    pcall(cueUpdate)
    local okP, errP = pcall(pushCapUpdate)
    if not okP then log('E', 'trafficDriverStyles', 'push cap: ' .. tostring(errP)) end
  end
  modCarsAt = (modCarsAt or 0) - (dtReal or 0)
  if modCarsAt <= 0 and not still then
    modCarsAt = 1
    local okM, errM = pcall(modCarsUpdate)
    if not okM then log('E', 'trafficDriverStyles', 'mod cars: ' .. tostring(errM)) end
  end
  if win and win[0] then
    local ok, err = pcall(drawWindow)
    if not ok then log('E', 'trafficDriverStyles', 'window: ' .. tostring(err)) win[0] = false end
    -- switched off in the window: setEnabled(false) put everything back, so nothing below (the tuning, the
    -- wrappers) goes in again this frame (review of PR #1620)
    if not st.on then return end
  end
  if st.log and still then
    LOG.ON = true                       -- (nothing logged while paused: the cars stand)
  elseif st.log then
    LOG.ON = true
    local player = be and be.getPlayerVehicleID and be:getPlayerVehicleID(0) or nil
    local ok, err = pcall(LOG.update, dtReal, trafficData(), cars, player)
    if not ok then log('E', 'trafficDriverStyles', 'logger: ' .. tostring(err)) end
  else
    LOG.ON = false
  end
  if st.hud then
    pcall(hudUpdate)
    local okH, errH = pcall(drawHud)
    if not okH then
      log('E', 'trafficDriverStyles', 'speed sign: ' .. tostring(errH))
      st.hud = false                    -- (not every frame: off until switched on again)
    end
  end
  -- the speed cameras in the log, every 10 s: loaded, near, the nearest ahead of the player
  if st.log and clock - (camStatAt or -1e9) >= 10 then
    camStatAt = clock
    pcall(LOG.note, 0, 'camStat', { data = CAM.stats.bundled, near = CAM.stats.cameras,
                                    ahead = hud.cam and math.floor(hud.cam) or nil, sign = hud.num })
  end
  pcall(earthTune, st.earthTuning)
  pcall(wrapTeleport, st.noPopOut)
  pcall(wrapStock, st.noPopOut)
  pcall(wrapPool, st.noPopOut)
  pcall(wrapSpawnLane, st.on and st.lanes)
  pcall(wrapMpLocal, st.mpLocalTraffic)
  if st.cameras then
    local okC, errC = pcall(CAM.update, dtReal, earthApi())
    if not okC then log('E', 'trafficDriverStyles', 'cameras: ' .. tostring(errC)) end
    pcall(noteCameras)
    warnAt = (warnAt or 0) - (dtReal or 0)
    if st.cameraWarn and warnAt <= 0 then
      warnAt = 0.5
      pcall(warnPlayer)
    end
  end
  if not st.on or still then
    if st.on and st.labels then pcall(drawLabels) end
    return
  end
  if st.launch then
    local okF, errF = pcall(fleeScan)
    if not okF then log('E', 'trafficDriverStyles', 'flee: ' .. tostring(errF)) end
  end
  timer = timer - (dtReal or 0)
  if timer <= 0 then
    timer = TICK_S
    local ok, err = pcall(tick)
    if not ok then log('E', 'trafficDriverStyles', 'tick: ' .. tostring(err)) end
  end
  if st.labels then pcall(drawLabels) end
end

function M.onTrafficStopped()
  pcall(removeModCars, 'traffic off')
  cars = {}
  pcall(wrapStock, false)     -- (the traffic's vehicles go: wrapped again on the next start)
end
function M.onClientEndMission() cars = {} modCars.ids, modCars.spawning, modCars.nextAt = {}, nil, nil end

-- the logger's hooks
function hookFns.onNavgraphReloaded()
  graphReloadAt = clock
  if st.log then pcall(LOG.onReload, trafficData()) end
end
function hookFns.onTrafficAction(id, name, data) if st.log then pcall(LOG.onTrafficAction, id, name, data) end end
function hookFns.onTrafficVehicleCrashed(id, data)
  if st.log then
    pcall(LOG.onCrash, id, data)
    pcall(crashLook, id)
  end
  -- (a mod car "crashing" standing right after its spawn: twice, its model left out for good, MC.SPAWN_CRASH_*)
  local c = cars[id]
  if modCars.ids[id] and c and c.model and MC.spawnCrash(data and data.speed, clock - (c.bornAt or -1e9)) then
    modCars.spawnCrashes = modCars.spawnCrashes or {}
    local n = (modCars.spawnCrashes[c.model] or 0) + 1
    modCars.spawnCrashes[c.model] = n
    if st.log then pcall(LOG.note, id, 'modCarSpawnCrash', { model = c.model, n = n }) end
    if n >= MC.BAD_AFTER then
      st.modCarsBad = st.modCarsBad or {}
      st.modCarsBad[c.model] = true
      pcall(saveSettings)
      if st.log then pcall(LOG.note, id, 'modCarBad', { model = c.model }) end
      log('W', 'trafficDriverStyles', 'mod car left out of the traffic (crashes at every spawn): ' .. tostring(c.model))
      dropModCar(id, 'crashes at spawn')
    end
  end
end
function hookFns.onAiReport(id, tag, s) pcall(LOG.onAi, id, tag, s) end

-- Everything this module changed put back: its cars given back to the game (their own launch, no push cap, legal
-- speed, signals off), the mod cars it added removed, BeamNG.Earth's speeding / overtaking / navgraph values / roads
-- back, every wrapper taken off, the log closed.
function restoreAll(why)
  pcall(removeModCars, why or 'off')
  pcall(releaseAll)
  for id in pairs(patched) do send(id, MC.UNPATCH) end
  patched = {}
  for id in pairs(sigHooked) do send(id, SIG_UNHOOK) end
  sigHooked = {}
  pcall(pushCapClear)
  pcall(earthSpeeding, false)
  pcall(earthOvertake, false)
  pcall(staleRestore)
  pcall(earthTune, false)
  pcall(wrapTeleport, false)
  pcall(wrapStock, false)
  pcall(wrapPool, false)
  pcall(wrapSpawnLane, false)
  pcall(wrapMpLocal, false)
  LOG.ON = false
  pcall(LOG.stop)
  pcall(CAM._reset)
end
M._restoreAll = function(why) return restoreAll(why) end     -- (tests)
M._sigHooked = function() return sigHooked end               -- (tests)

-- The per-frame hook and the game events only while on (as airtraffic.lua): off, the extension costs nothing a frame.
local HOOKS = { 'onUpdate', 'onNavgraphReloaded', 'onTrafficAction', 'onTrafficVehicleCrashed', 'onAiReport' }
function refreshHooks()
  local want = st.on == true
  if want == hooked then return end
  hooked = want
  for _, name in ipairs(HOOKS) do M[name] = want and hookFns[name] or nil end
  local ext = rawget(_G, 'extensions')
  if ext and type(ext.hookUpdate) == 'function' then
    for _, name in ipairs(HOOKS) do pcall(ext.hookUpdate, name) end
  end
end
M._hooked = function() return hooked end

hookFns.onUpdate = update
M._update = update     -- (tests: one frame, hooked or not)

function M.onExtensionLoaded()
  loadSettings()
  st.on = earthSetting('trafficStyles', st.on) == true     -- (BeamNG.Earth's switch decides)
  if st.on and st.log then pcall(LOG.start, st) end
  hooked = nil
  refreshHooks()
  log('I', 'trafficDriverStyles', string.format('loaded: calm %d%%, normal %d%%, reckless %d%%', st.shares.calm,
    st.shares.normal, st.shares.reckless))
end

function M.onExtensionUnloaded()
  restoreAll('unloaded')
  pcall(M._unequipAll)
end

return M
