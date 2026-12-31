-- Traffic Driver Styles, in the car (a traffic car's own Lua): no backing up into the car behind.
-- The stock three-point turn (ai.lua, its "twt") backs up at 0.3 m/s at least, whatever its rays see, and does not
-- reckon with a car behind moving up: at a Moscow junction (2026-12-04) a Bastion turning round backed into the car
-- that had just set off behind it. While the car backs up (the turn's reverse leg, or rolling back) and another one is
-- within GAP_M of its rear (plus what that one closes in LOOK_S), its brakes are held on. The mod (GE) is told when
-- that starts and ends (beamngEarth_trafficstyles._revHold); it sends the car forward (front) or elsewhere if it lasts.
local M = {}

M.GAP_M = 4        -- clear behind the rear bumper while backing up
M.LOOK_S = 2       -- plus what the car behind closes in this long
M.LAT_M = 2        -- beside the car's own half width
M.BACK_MS = 0.3    -- rolling back faster than this counts as backing up too
-- No backing up on a junction at all (the user, 2026-12-04: cars turning round in three moves on the Konenkova
-- junction): within a junction node's radius plus JUNCTION_M the turn's reverse leg gets the brakes and the car is sent
-- out of the turn forward (the stock way out), again every REPLAN_S while it comes back to it.
M.JUNCTION_M = 6
M.REPLAN_S = 3
-- No turning round on a fast road at all (the user, 2026-12-05: traffic turning round in the middle of the highway again;
-- the logs: 79 such turns in 106 min, a car slowing from 20-30 m/s, swinging across the lanes, then backing): a one-way
-- road, two lanes or more one way, or a limit of FAST_MS or more. From the turn's start (its first swing too, under
-- TURN_MS) the brakes go on and the AI plans its route again from where the car stands, facing its way (its plan's own
-- reRoute flag: the sandbox lets no AI local be set, a table field it does), again every REPLAN_S; the mod (GE) puts it
-- elsewhere if it lasts.
M.FAST_MS = 16.6      -- (60 km/h)
M.TURN_MS = 3
M.ROAD_LOOK_M = 15    -- the car's road: the nearest edge within this
M.HOLD_MS = 0.5       -- the foot brake above this, the parking brake below (stay)

local twt, inner, hold
M.err = nil

local function upv(f, name)
  if type(f) ~= 'function' then return nil end
  for i = 1, 200 do
    local n, v = debug.getupvalue(f, i)
    if not n then return nil end
    if n == name then return v end
  end
end

-- the stock AI's three-point turn state: through the debug-draw binder (ai.lua hands it its locals)
-- (and with BeamNG.Earth's winter AI swapped in or out, the binder may hold the other one's: first the `ai` that drives)
local function findTwt(own)
  local seen, q, n = {}, {}, 0
  local function push(f, depth)
    if type(f) == 'function' and not seen[f] and f ~= own then seen[f] = true n = n + 1 q[n] = { f, depth } end
  end
  for _, f in pairs(ai) do push(f, 0) end
  push(inner, 0)
  local at = 0
  while at < n do
    at = at + 1
    local f, depth = q[at][1], q[at][2]
    for i = 1, 200 do
      local name, v = debug.getupvalue(f, i)
      if not name then break end
      if name == 'twt' and type(v) == 'table' then return v end
      if depth < 3 then push(v, depth + 1) end
    end
  end
  local dd = package.loaded.aiDebugDraw
  local binder = dd and upv(dd.setContextBinder, 'bindContext')
  local t = binder and upv(binder, 'twt')
  return type(t) == 'table' and t or nil
end

local function report(on, who, gap, why)
  obj:queueGameEngineLua(string.format(
    'if beamngEarth_trafficstyles and beamngEarth_trafficstyles._revHold then beamngEarth_trafficstyles._revHold(%d, %s, %d, %.1f, %q) end',
    objectId, on and 'true' or 'false', who or 0, gap or 0, why or ''))
end

-- Within a junction (a node with 3 roads or more, its radius plus JUNCTION_M)? Looked again every 0.5 s or 1 m.
local juncAt, juncPos, juncWas = -1e9, nil, false
local function atJunction(c)
  local now = obj:getSimTime()
  if juncPos and now - juncAt < 0.5 and (juncPos.x - c.x) ^ 2 + (juncPos.y - c.y) ^ 2 < 1 then return juncWas end
  juncAt, juncPos, juncWas = now, { x = c.x, y = c.y }, false
  local md = mapmgr.mapData
  if not (md and md.graph and md.positions) then return false end
  for id, links in pairs(md.graph) do
    local p = md.positions[id]
    if p then
      local r = ((md.radius and md.radius[id]) or 3) + M.JUNCTION_M
      if (p.x - c.x) ^ 2 + (p.y - c.y) ^ 2 < r * r then
        local n = 0
        for _ in pairs(links) do n = n + 1 if n >= 3 then break end end
        if n >= 3 then juncWas = true return true end
      end
    end
  end
  return false
end
M._atJunction = atJunction

-- On a fast road (M.FAST_MS)? Looked again every 0.5 s or 1 m.
local roadAt, roadPos, roadWas = -1e9, nil, false
local function fastRoad(c)
  local now = obj:getSimTime()
  if roadPos and now - roadAt < 0.5 and (roadPos.x - c.x) ^ 2 + (roadPos.y - c.y) ^ 2 < 1 then return roadWas end
  roadAt, roadPos, roadWas = now, { x = c.x, y = c.y }, false
  local md = mapmgr.mapData
  if not (md and md.graph and mapmgr.findClosestRoad) then return false end
  local a, b, d = mapmgr.findClosestRoad(c)
  if not a or (d and d > M.ROAD_LOOK_M) then return false end
  local e = (md.graph[a] and md.graph[a][b]) or (md.graph[b] and md.graph[b][a])
  if type(e) ~= 'table' then return false end
  local plus, minus = 0, 0
  if type(e.lanes) == 'string' then
    for i = 1, #e.lanes do
      local ch = e.lanes:byte(i)
      if ch == 43 then plus = plus + 1 elseif ch == 45 then minus = minus + 1 end
    end
  end
  roadWas = e.oneWay == true or (tonumber(e.speedLimit) or 0) >= M.FAST_MS or math.max(plus, minus) >= 2
  return roadWas
end
M._fastRoad = fastRoad

-- The car backing up (or turning round on a fast road)? Then the nearest one behind in its way: id, gap (m) | nil;
-- or 0, 0, why (junction / road)
function M.behind()
  if ai.mode ~= 'traffic' then return nil end
  twt = twt or findTwt(M._wrapped)
  local dir = obj:getDirectionVector()
  local vel = obj:getVelocity()
  local own = vel:dot(dir)
  local back = (twt and twt.state == 1 and twt.dirState and twt.dirState[1] == -1) or own < -M.BACK_MS
  local turning = twt and (twt.state == 1 or ((tonumber(twt.sampleCounter) or 0) > 0 and math.abs(own) < M.TURN_MS))
  if not (back or turning) then return nil end
  local c = obj:getObjectCenterPosition(objectId)
  if back and atJunction(c) then return 0, 0, 'junction' end
  if fastRoad(c) then return 0, 0, 'road' end
  if not back then return nil end
  local right = dir:cross(obj:getDirectionVectorUp())
  local halfL = obj:getObjectInitialLength(objectId) * 0.5
  local halfW = obj:getObjectInitialWidth(objectId) * 0.5
  local who, gap
  for id, o in pairs(mapmgr.getObjects()) do
    if id ~= objectId and o.active ~= false then
      local rel = obj:getObjectCenterPosition(id) - c
      local along = -rel:dot(dir)
      if along > 0 and math.abs(rel:dot(right)) < halfW + M.LAT_M then
        local g = along - halfL - obj:getObjectInitialLength(id) * 0.5
        local closing = math.max(0, (o.vel and o.vel:dot(dir) or 0) - own)
        if g < M.GAP_M + closing * M.LOOK_S and (not gap or g < gap) then who, gap = id, g end
      end
    end
  end
  return who, gap
end

-- On a junction: forward, the stock way out of the turn (front); again every REPLAN_S while the AI comes back to it.
-- (The car's sandbox lets no AI local be set, so the route cannot be dropped and planned again from here.)
local fixAt, fixes = -1e9, 0
local function unstick()
  local now = obj:getSimTime()
  if now - fixAt < M.REPLAN_S then return end
  fixAt, fixes = now, fixes + 1
  M.front()
end

-- On a fast road: the route planned again from here, facing the car's way (again every REPLAN_S)
local reAt = -1e9
local function replanForward()
  local now = obj:getSimTime()
  if now - reAt < M.REPLAN_S then return end
  reAt = now
  M.replan()
end

-- Held where it is. With the AI's gearbox mode (arcade) the brake pedal of a car that stands or rolls back is its reverse
-- throttle: held on that one it drove off backwards, up to 25 km/h, and swung round across the road (2026-12-29).
local function stay()
  local rolling = obj:getVelocity():dot(obj:getDirectionVector()) > M.HOLD_MS
  input.event('throttle', 0, 'FILTER_AI', nil, nil, nil, 'ai')
  input.event('brake', rolling and 1 or 0, 'FILTER_AI', nil, nil, nil, 'ai')
  input.event('parkingbrake', rolling and 0 or 1, 'FILTER_AI', nil, nil, nil, 'ai')
end

local function after()
  local who, gap, why = M.behind()
  if who then
    stay()
    if not hold then hold = true report(true, who, gap, why) end
    if why == 'junction' then unstick() elseif why == 'road' then replanForward() end
  elseif hold then
    hold = nil
    report(false)
  elseif fixes > 0 and obj:getSimTime() - fixAt > 2 * M.REPLAN_S then
    fixes = 0
  end
end

-- (the turn lanes, lua/vehicle/extensions/beamngEarth/trafficstyles/turnLanes.lua, set the plan here too: one wrapper)
local function wrapped(dt)
  inner(dt)
  local ok, err = pcall(after)
  if not ok then M.err = err end
  local tl = rawget(_G, 'beamngEarth_trafficstyles_turnLanes')
  if tl and tl.apply then
    local ok2, err2 = pcall(tl.apply)
    if not ok2 then tl.err = err2 end
  end
end

M._wrapped = wrapped

-- ai.updateGFX runs before the input is read (main.lua): wrapped, the brakes go on in the same frame. The AI sets its
-- own updateGFX again on a mode change: wrapped again on the next frame.
local onAi
function M.updateGFX()
  if ai ~= onAi then           -- (another ai.lua swapped in or back: BeamNG.Earth's winterAi.lua)
    if onAi and onAi.updateGFX == wrapped and inner then onAi.updateGFX = inner end
    onAi, twt = ai, nil
  end
  if ai.updateGFX ~= wrapped then
    inner = ai.updateGFX
    ai.updateGFX = wrapped
  end
end

-- A new route from where the car stands, facing its way: the AI's own route flagged for planning again (ai.lua
-- trafficPlan: plan.reRoute), its blocked timer cleared (else it plans the other way) and the turn ended.
function M.replan()
  twt = twt or findTwt(M._wrapped)
  local r
  if type(ai.dumpCurrentRoute) == 'function' then
    r = upv(ai.dumpCurrentRoute, 'currentRoute')
  else
    local dd = package.loaded.aiDebugDraw
    local binder = dd and upv(dd.setContextBinder, 'bindContext')
    r = binder and upv(binder, 'currentRoute')
  end
  if not (type(r) == 'table' and type(r.plan) == 'table') then return false end
  r.plan.reRoute = true
  local ts = upv(upv(ai.reset, 'resetInternalStates'), 'trafficStates')
  if type(ts) == 'table' and type(ts.block) == 'table' then ts.block.timer = 0 end
  if twt and type(twt.reset) == 'function' then twt.reset() end
  M.replans = (M.replans or 0) + 1
  return true
end

-- Out of it forward: the stock way out of a three-point turn that cannot move (ai.lua: egoForceGoFrontTime)
function M.front()
  twt = twt or findTwt(M._wrapped)
  local st = upv(upv(ai.reset, 'resetInternalStates'), 'internalState')
  if not (twt and type(st) == 'table') then return false end
  twt.state = 0
  st.egoCannotMoveTime = 0
  st.egoForceGoFrontTime = 2
  return true
end

function M.onExtensionUnloaded()
  if ai.updateGFX == wrapped and inner then ai.updateGFX = inner end
  if hold then hold = nil report(false) end
end

M.isHolding = function() return hold == true end

return M
