-- Traffic Driver Styles: the traffic logger (to find out why traffic brakes hard, turns round or stops across the
-- road). JSON lines in the user folder, trafficDriverStyles/log_<date>_<time>.jsonl:
--   {"k":"start", ...}                          the session: the mod's settings, the level
--   {"k":"p", "t", "x", "y", "v"}               the player, once a second
--   {"k":"c", "t", "id", "x", "y", "v", "hd", "n1", "n2", "al", "on", "role", "act", "rst", "st", "sty", "cap",
--    "lim", "dmg", "ours"}                       every traffic car, once a second
--   {"k":"ev", "t", "ev", "id", ...}            an event: brake (hard braking), uturn, across (stopped across the
--                                               road or off it), crash, role (the traffic's role or action changed),
--                                               reload (the road graph rebuilt: map.reset, e.g. BeamNG.Earth's window)
--   {"k":"ai", "t", "id", "tag", ...}           the car's own AI state, asked at an event: mode, speedMode,
--                                               routeSpeed, throttle, brake, gear
local L = {}

L.ON = true
L.SAMPLE_S = 0.5            -- every car looked at this often (events), ...
L.TRACE_EVERY = 2           -- ... written down every this many looks (1 s)
L.FLUSH_S = 2               -- the file written this often
L.BRAKE_MS = 6              -- a speed drop of this much (m/s) in a second: hard braking
L.BRAKE_FROM_MS = 8         -- ... from at least this fast
L.UTURN_DOT = -0.57         -- the car's way now and UTURN_S ago (cos): this or less: it turned round (> 125 deg)
L.UTURN_S = 6
L.ACROSS_S = 4              -- stopped this long ...
L.ACROSS_AL = 0.6           -- ... at a road with |cos| of the angle under this (or off any road): across the road
L.EVENT_GAP_S = 5           -- the same event of a car not logged again within this
L.JUMP_M = 30               -- moved this much more than its speed explains between two looks: respawned
L.STATS_S = 10              -- BeamNG.Earth's traffic counters written this often

local file, buf, flushAt, clock, sampleAt, sampleN = nil, {}, 0, 0, 0, 0
local hist = {}             -- id -> { samples (newest last: { t, v, dx, dy }), stopSince, last = { ev -> t }, role, act, dmg }
local lastReload = nil
local okIo = true

local function r1(x) return x and math.floor(x * 10 + 0.5) / 10 or nil end
local function r2(x) return x and math.floor(x * 100 + 0.5) / 100 or nil end

local function out(t)
  local ok, s = pcall(jsonEncode, t)
  if ok and s then buf[#buf + 1] = s end
end

local all = {}              -- (without io.open: the whole log, written anew with writeFile at each flush)
local function flush()
  if #buf == 0 or not file then return end
  local data = table.concat(buf, '\n') .. '\n'
  buf = {}
  if okIo then
    local okO, f = pcall(io.open, file, 'a')
    if okO and f then f:write(data) f:close() return end
    okIo = false
    log('W', 'trafficDriverStyles', 'logger: io.open failed, writing the whole file each time: ' .. tostring(file))
  end
  all[#all + 1] = data
  while #all > 3000 do table.remove(all, 1) end
  if writeFile then pcall(writeFile, file, table.concat(all)) end
end

function L.start(settings)
  file = string.format('trafficDriverStyles/log_%s.jsonl', os.date('%Y%m%d_%H%M%S'))
  if FS and FS.directoryCreate then pcall(FS.directoryCreate, FS, 'trafficDriverStyles', true) end
  hist, lastReload, buf = {}, nil, {}
  out({ k = 'start', t = r1(clock), date = os.date('%Y-%m-%d %H:%M:%S'), level = getCurrentLevelIdentifier and getCurrentLevelIdentifier() or nil,
        settings = settings })
  flush()
  log('I', 'trafficDriverStyles', 'logger: writing ' .. file)
  return file
end

function L.file() return file end

-- The car's own AI state (asked at an event), back from its vehicle Lua.
function L.onAi(id, tag, s)
  if type(s) ~= 'table' then return end
  s.k, s.t, s.id, s.tag = 'ai', r1(clock), id, tag
  out(s)
end

local AI_ASK = [[
local s = { mode = ai.mode, speedMode = ai.speedMode, routeSpeed = ai.routeSpeed,
  driving = ai.isDriving and ai.isDriving() or nil, aggr = ai.extAggression }
local e = electrics and electrics.values or {}
s.throttle, s.brake, s.gear, s.pbrake = e.throttle, e.brake, e.gear, e.parkingbrake
obj:queueGameEngineLua('if beamngEarth_trafficstyles then beamngEarth_trafficstyles.onAiReport(%d, %q, ' .. serialize(s) .. ') end')
]]

local function askAi(id, tag)
  local obj = getObjectByID(id)
  if obj then pcall(obj.queueLuaCommand, obj, string.format(AI_ASK, id, tag)) end
end

local function event(id, name, extra, t)
  local h = hist[id]
  if h then
    if h.last[name] and t - h.last[name] < L.EVENT_GAP_S then return end
    h.last[name] = t
  end
  local e = extra or {}
  e.k, e.t, e.ev, e.id = 'ev', r1(t), name, id
  e.sinceReload = lastReload and r1(t - lastReload) or nil
  out(e)
  if id and id > 0 then askAi(id, name .. '@' .. r1(t)) end
end

-- Something the mod did (kept a seen car from a respawn, launched one).
function L.note(id, name, extra)
  if L.ON and file then event(id, name, extra, clock) end
end

-- The road graph was rebuilt (onNavgraphReloaded): which cars' roads are still on it.
function L.onReload(data)
  lastReload = clock
  local okM, m = pcall(map.getMap)
  local nodes = okM and m and m.nodes or {}
  local n = 0
  for _ in pairs(nodes) do n = n + 1 end
  local lost, kept = {}, 0
  for id, v in pairs(data or {}) do
    local tr = v.tracking
    if tr and tr.n1 ~= '' then
      if nodes[tr.n1] and nodes[tr.n2] then kept = kept + 1 else lost[#lost + 1] = id end
    end
  end
  event(0, 'reload', { nodes = n, kept = kept, lost = lost }, clock)
  flush()
end

function L.onTrafficAction(id, name, d)
  event(id, 'action', { name = tostring(name), role = d and d.name, prev = d and d.prevName }, clock)
end

function L.onCrash(id, d)
  event(id, 'crash', { speed = d and r1(d.speed), dmg = d and r1(d.damage) }, clock)
end

-- Each frame: data (gameplay_traffic.getTrafficData()), cars (the mod's drivers: id -> { d, cap, limit }).
function L.update(dt, data, cars, playerId)
  clock = clock + (dt or 0)
  if not L.ON or not file then return end
  if clock >= flushAt then flushAt = clock + L.FLUSH_S flush() end
  if clock < sampleAt then return end
  sampleAt = clock + L.SAMPLE_S
  sampleN = sampleN + 1
  local trace = sampleN % L.TRACE_EVERY == 0
  local t = clock
  local ppos = nil
  local pv = playerId and getObjectByID(playerId)
  if pv then
    local okP, p = pcall(pv.getPosition, pv)
    if okP and p then
      ppos = p
      if trace then
        local okV, vel = pcall(pv.getVelocity, pv)
        out({ k = 'p', t = r1(t), x = r1(p.x), y = r1(p.y), v = okV and vel and r1(vel:length()) or nil })
      end
    end
  end
  -- BeamNG.Earth's traffic counters (respawns for cuts, ahead, oncoming; launches), every STATS_S
  if t >= (L._statsAt or 0) then
    L._statsAt = t + L.STATS_S
    local ng = package.loaded['beamngEarth/navgraph']
    if ng and ng.status then
      local okS, s = pcall(ng.status)
      if okS and type(s) == 'table' then
        out({ k = 'earth', t = r1(t), nodes = s.nodes, applies = s.applies, cuts = s.cuts, cutRespawns = s.cutRespawns,
              cutStopRespawns = s.cutStopRespawns, aheadRespawns = s.aheadRespawns, oncomingRespawns = s.oncomingRespawns,
              launches = s.launches, halo = ng.HALO_M, fastHalo = ng.FAST_HALO_M })
      end
    end
  end
  for id in pairs(hist) do if not data[id] then hist[id] = nil end end
  for id, v in pairs(data) do
    local tr = v.tracking or {}
    local pos = v.pos or tr.pos
    local vel = tr.vel
    local speed = tonumber(v.speed) or (vel and vel:length()) or 0
    local dx, dy = 0, 0
    if tr.dirVec then dx, dy = tr.dirVec.x, tr.dirVec.y end
    local dl = math.sqrt(dx * dx + dy * dy)
    if dl > 0.01 then dx, dy = dx / dl, dy / dl end
    local h = hist[id]
    if not h then h = { samples = {}, last = {}, role = v.role and v.role.name, act = v.role and v.role.actionName } hist[id] = h end
    local s = h.samples
    local dPlayer = (pos and ppos) and r1(math.sqrt((pos.x - ppos.x) ^ 2 + (pos.y - ppos.y) ^ 2)) or nil
    -- a jump the speed does not explain: respawned (a new start: no braking or turning read across it)
    local prev = s[#s]
    if prev and pos and prev.x then
      local jump = math.sqrt((pos.x - prev.x) ^ 2 + (pos.y - prev.y) ^ 2)
      if jump > math.max(prev.v, speed) * (t - prev.t) * 1.5 + L.JUMP_M then
        local c0 = cars[id]
        out({ k = 'ev', t = r1(t), ev = 'respawn', id = id, jump = r1(jump), dPlayer = dPlayer, v = r1(speed),
              sty = c0 and c0.d and c0.d.style, sinceReload = lastReload and r1(t - lastReload) or nil })
        for i = #s, 1, -1 do s[i] = nil end
        h.stopSince = nil
      end
    end
    s[#s + 1] = { t = t, v = speed, dx = dx, dy = dy, x = pos and pos.x, y = pos and pos.y }
    while #s > 1 and t - s[1].t > L.UTURN_S + 0.6 do table.remove(s, 1) end
    local c = cars[id]
    local role, act = v.role and v.role.name, v.role and v.role.actionName
    local ctx = { v = r1(speed), al = r2(tr.alignment), on = tr.isOnRoad, n1 = tr.n1, n2 = tr.n2, role = role, act = act,
                  st = v.state, sty = c and c.d and c.d.style, cap = c and r1(c.cap), lim = c and r1(c.limit),
                  dmg = r1(v.damage), ai = v.isAi, dPlayer = dPlayer }
    -- hard braking: the speed a second ago vs now
    for i = #s - 1, 1, -1 do
      if t - s[i].t >= 0.95 then
        if s[i].v >= L.BRAKE_FROM_MS and s[i].v - speed >= L.BRAKE_MS then
          ctx.from = r1(s[i].v)
          event(id, 'brake', ctx, t)
        end
        break
      end
    end
    -- turned round: the car's way now vs UTURN_S ago (both moving)
    local old = s[1]
    if old and t - old.t >= L.UTURN_S - 0.6 and speed > 1.5 and old.v > 1.5 and (dx ~= 0 or dy ~= 0)
        and old.dx * dx + old.dy * dy <= L.UTURN_DOT then
      event(id, 'uturn', ctx, t)
    end
    -- stopped across the road (or off it)
    if speed < 0.8 then
      h.stopSince = h.stopSince or t
      if t - h.stopSince >= L.ACROSS_S and (tr.isOnRoad == false or math.abs(tonumber(tr.alignment) or 1) < L.ACROSS_AL) then
        ctx.stoppedS = r1(t - h.stopSince)
        event(id, 'across', ctx, t)
      end
    else
      h.stopSince = nil
    end
    -- switched off: the stock traffic fading the car out (its own respawn: tryRespawn) or the pool hiding it
    -- (queued): where, from the player and the camera, at once
    if (v.state == 'fadeOut' or v.state == 'queued') and h.st == 'active' then
      local cam = core_camera and core_camera.getPosition and core_camera.getPosition()
      local dCam = (cam and pos) and r1(math.sqrt((pos.x - cam.x) ^ 2 + (pos.y - cam.y) ^ 2)) or nil
      event(id, v.state == 'fadeOut' and 'fadeOut' or 'switchedOff', { dPlayer = dPlayer, dCam = dCam, v = r1(speed),
        sty = c and c.d and c.d.style }, t)
    end
    h.st = v.state
    -- the role or action changed
    if role ~= h.role or act ~= h.act then
      event(id, 'role', { role = role, act = act, prevRole = h.role, prevAct = h.act, v = r1(speed) }, t)
      h.role, h.act = role, act
    end
    if trace then
      out({ k = 'c', t = r1(t), id = id, x = pos and r1(pos.x), y = pos and r1(pos.y), v = r1(speed),
            hd = (dx ~= 0 or dy ~= 0) and math.floor(math.deg(math.atan2(dx, dy)) % 360) or nil,
            n1 = tr.n1, n2 = tr.n2, al = r2(tr.alignment), on = tr.isOnRoad, role = role, act = act, rst = v.role and v.role.state,
            st = v.state, sty = c and c.d and c.d.style, cap = c and r1(c.cap), lim = c and r1(c.limit),
            dmg = r1(v.damage), ours = c ~= nil, cam = c and c.cam and r1(c.cam) })
    end
  end
end

function L.stop()
  flush()
  file = nil
end

return L
