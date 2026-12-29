-- Ghost Traffic 1.7 indexes the map once, while loading its vehicle pool. Earth replaces the
-- roads under that pool. Rebuild only the spatial index and reattach surviving routes by the
-- directed pair of map IDs: the private array indices change even on an overlapping clip.
local M = {}

local function edgeFor(old, roads, edge)
  if not edge then return end
  local a, b = old[edge.a], old[edge.b]
  local from = a and roads.nodes[roads.index[a.id]]
  local to = b and roads.index[b.id]
  if from and to then
    for _, e in ipairs(from.out) do if e.b == to then return e end end
  end
end

-- A route that used to end at the clip boundary can now have an exit. Only supply
-- the first link; Ghost Traffic plans the rest when it enters that link.
local function continuation(roads, e)
  local best, score = nil, -math.huge
  for _, nextEdge in ipairs(roads.nodes[e.b].out) do
    local dot = e.dx * nextEdge.dx + e.dy * nextEdge.dy
    if nextEdge.b ~= e.a and dot > score then best, score = nextEdge, dot end
  end
  return best
end

local function goodLen(x)
  return type(x) == 'number' and x > 0 and x < math.huge -- NaN fails x > 0
end

-- Rebind one ghost. Every lookup happens before the first write, so a throw leaves the
-- ghost as it was (the caller then retires it). Returns false when the ghost must retire.
local function rebindOne(old, roads, g, xf)
  local e = edgeFor(old, roads, g.e)
  -- A zero or broken length would turn progress into inf/NaN: retire instead.
  if not e or not goodLen(g.e.len) or not goodLen(e.len) then return false end
  local s = g.s * (e.len / g.e.len)
  local prev = edgeFor(old, roads, g.prev)
  local li = math.min(g.li, #e.lanes)
  local liFrom = g.liFrom and math.min(g.liFrom, #e.lanes)
  local plan = {}
  for k = 1, #g.plan do
    local nextEdge = edgeFor(old, roads, g.plan[k])
    if not nextEdge then break end
    plan[k] = nextEdge
  end
  if not plan[1] then plan[1] = continuation(roads, e) end
  local holders = g.resJ and g.resJ.holders
  if g.resJ and type(holders) ~= 'table' then error('reservation without holders') end
  local x, y, z, gz
  if xf and g.x then
    x, y, z = xf:apply(g.x, g.y, g.z)
    if g.gz then gz = g.gz + (z - g.z) end
  end
  -- Commit: plain assignments only from here on.
  g.s, g.e, g.prev, g.li = s, e, prev, li
  if liFrom then g.liFrom = liFrom end
  for j = #g.plan, 1, -1 do g.plan[j] = nil end
  for k = 1, #plan do g.plan[k] = plan[k] end
  g.next = g.plan[1]
  if g.next then g.deadEnd = nil end
  -- Reservations and cached stop lines refer to the old junction objects.
  if holders then holders[g] = nil end
  g.resJ, g.resEntry, g.resPath, g.boxGo, g.signDone, g.signWait = nil, nil, nil, nil, nil, nil
  if x then
    if gz then g.gz = gz end
    g.x, g.y, g.z, g.rayX, g.sObj = x, y, z, nil, nil
  end
  return true
end

local warned = false
local function warn(msg)
  if not warned and type(log) == 'function' then log('W', 'beamngEarth', 'ghostroads: ' .. msg) end
  warned = true
end

function M.rebind(old, roads, brain, xf)
  brain.nearCache, brain.edgeLists = nil, nil
  for i = #brain.ghosts, 1, -1 do
    local ok, keep = pcall(rebindOne, old, roads, brain.ghosts[i], xf)
    -- Return the visual car to its pool; never touch a promoted vehicle. A ghost whose
    -- rebind threw still points at the old graph, so it retires too.
    if (not ok or not keep) and not pcall(brain.removeGhost, i) then
      warn('Ghost Traffic could not remove a ghost from the old road graph')
    end
  end
end

-- Ghost Traffic's ghost fields are private. Check every field rebind reads or writes
-- before roads.build() replaces the index: a different GT version is left alone.
local function isNum(v) return type(v) == 'number' end
local function optional(v, kind) return v == nil or type(v) == kind end
local function isEdge(e) return type(e) == 'table' and isNum(e.a) and isNum(e.b) end

local function validGhost(g)
  if type(g) ~= 'table' or not isEdge(g.e) or not isNum(g.e.len) then return false end
  if type(g.plan) ~= 'table' or not isNum(g.s) or not isNum(g.li) then return false end
  for k = 1, #g.plan do if not isEdge(g.plan[k]) then return false end end
  if g.prev ~= nil and not isEdge(g.prev) then return false end
  if not optional(g.liFrom, 'number') or not optional(g.gz, 'number') then return false end
  if g.resJ ~= nil and not (type(g.resJ) == 'table' and type(g.resJ.holders) == 'table') then return false end
  if g.x ~= nil and not (isNum(g.x) and isNum(g.y) and isNum(g.z)) then return false end
  return true
end

local function skip(why) warn('Ghost Traffic left as is: ' .. why) end

function M.refresh(xf)
  local gt = rawget(_G, 'ghostTraffic')
  if not gt or gt.onNavgraphReloaded or type(gt.stats) ~= 'function' then return end
  local roads, brain = package.loaded['ghosttraffic/roads'], package.loaded['ghosttraffic/brain']
  if not (type(roads) == 'table' and type(brain) == 'table') then return end
  local state = gt.stats().state
  if state ~= 'run' and state ~= 'objects' and state ~= 'pool' then return end
  if not (type(roads.index) == 'table' and type(roads.nodes) == 'table' and type(roads.build) == 'function'
      and type(brain.ghosts) == 'table' and type(brain.removeGhost) == 'function') then
    return skip('unknown roads/brain interface')
  end
  for i = 1, #brain.ghosts do
    if not validGhost(brain.ghosts[i]) then return skip('unknown ghost fields') end
  end
  local old = roads.nodes
  roads.build()
  -- An empty clip has no drivable roads. Retire the old ghosts too, so no car can
  -- index a node of the next clip until the road grid is populated again.
  if old ~= roads.nodes then M.rebind(old, roads, brain, xf) end
end

return M
