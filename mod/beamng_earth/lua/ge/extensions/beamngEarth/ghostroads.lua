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

function M.rebind(old, roads, brain, xf)
  brain.nearCache, brain.edgeLists = nil, nil
  for i = #brain.ghosts, 1, -1 do
    local g = brain.ghosts[i]
    local e = edgeFor(old, roads, g.e)
    if not e then
      brain.removeGhost(i) -- return the visual car to its pool; never touch a promoted vehicle
    else
      g.s = g.s * (e.len / g.e.len)
      g.e, g.prev = e, edgeFor(old, roads, g.prev)
      g.li = math.min(g.li, #e.lanes)
      if g.liFrom then g.liFrom = math.min(g.liFrom, #e.lanes) end
      for k = 1, #g.plan do
        local nextEdge = edgeFor(old, roads, g.plan[k])
        if not nextEdge then
          for j = #g.plan, k, -1 do g.plan[j] = nil end
          break
        end
        g.plan[k] = nextEdge
      end
      if not g.plan[1] then g.plan[1] = continuation(roads, e) end
      g.next = g.plan[1]
      if g.next then g.deadEnd = nil end
      -- Reservations and cached stop lines refer to the old junction objects.
      if g.resJ then g.resJ.holders[g] = nil end
      g.resJ, g.resEntry, g.resPath, g.boxGo, g.signDone, g.signWait = nil, nil, nil, nil, nil, nil
      if xf and g.x then
        local x, y, z = xf:apply(g.x, g.y, g.z)
        if g.gz then g.gz = g.gz + (z - g.z) end
        g.x, g.y, g.z, g.rayX, g.sObj = x, y, z, nil, nil
      end
    end
  end
end

function M.refresh(xf)
  local gt = rawget(_G, 'ghostTraffic')
  if not gt or gt.onNavgraphReloaded or type(gt.stats) ~= 'function' then return end
  local roads, brain = package.loaded['ghosttraffic/roads'], package.loaded['ghosttraffic/brain']
  if not (roads and brain and roads.index and roads.build and brain.ghosts and brain.removeGhost) then return end
  local state = gt.stats().state
  if state ~= 'run' and state ~= 'objects' and state ~= 'pool' then return end
  local old = roads.nodes
  roads.build()
  -- An empty clip has no drivable roads. Retire the old ghosts too, so no car can
  -- index a node of the next clip until the road grid is populated again.
  if old ~= roads.nodes then M.rebind(old, roads, brain, xf) end
end

return M
